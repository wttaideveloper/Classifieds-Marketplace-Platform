"""Private storage of applicants' documents. Files are encrypted on disk under UPLOAD_DIR/private (which no route serves as files), and are only read
through a short-lived signed link issued to the applicant or a Super Admin. Every upload, link and read is logged in provider_document_access."""
from __future__ import annotations

import hashlib
import hmac
import time
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.physician_model import ProviderDocument, ProviderDocumentAccess
from app.services import individual_form_runtime, kyc_crypto, virus_scan
from app.services.training_form_media import detect_mime

KINDS = ("license", "identity", "personal_id", "certificate", "custom")       # custom: a field a Super Admin added to the onboarding form
_SIGNATURES = ((b"%PDF-", "application/pdf"), (b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))
MAX_PER_USER = 40


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _root() -> Path:
    root = settings.upload_dir_path / "private" / "provider_documents"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _log(db: Session, document_id: UUID, actor_id, actor_role: str | None, action: str, ip: str | None) -> None:
    db.add(ProviderDocumentAccess(document_id=document_id, actor_id=actor_id, actor_role=actor_role, action=action, ip_address=(ip or "")[:64] or None,
                                  created_at=datetime.utcnow()))


def upload(db: Session, user: dict, kind: str, filename: str | None, stream, ip: str | None = None, *, form_version_id=None,
           field_id: str | None = None) -> ProviderDocument:
    if user.get("role") == "super_admin":
        raise _err(403, "NOT_AN_APPLICANT", "Documents are uploaded by the applicant")
    if kind not in KINDS:
        raise _err(422, "INVALID_DOCUMENT_KIND", f"kind must be one of: {', '.join(KINDS)}")
    user_id = UUID(str(user.get("id")))
    if db.query(ProviderDocument.id).filter(ProviderDocument.user_id == user_id).count() >= MAX_PER_USER:
        raise _err(409, "TOO_MANY_DOCUMENTS", "Too many documents have been uploaded on this account. Contact support")
    field = individual_form_runtime.upload_field(db, form_version_id, field_id) if kind == "custom" else None
    limit = individual_form_runtime.max_bytes(field) if field else settings.PROVIDER_DOCUMENT_MAX_MB * 1024 * 1024
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise _err(413, "DOCUMENT_TOO_LARGE", f"The file is larger than {limit // (1024 * 1024)} MB")
    # by content, not by what the client calls it
    if field:
        content_type, allowed = detect_mime(data), individual_form_runtime.allowed_mimes(field)
        if content_type not in allowed:
            raise _err(422, "UNSUPPORTED_DOCUMENT_TYPE", f"This field takes: {', '.join(allowed)}")
        virus_scan.scan_or_refuse(data)
    else:
        content_type = next((mime for signature, mime in _SIGNATURES if data.startswith(signature)), None)
        if content_type is None:
            raise _err(422, "UNSUPPORTED_DOCUMENT_TYPE", "Upload a PDF, JPEG or PNG file")
    document_id = uuid4()
    encrypted = kyc_crypto.encrypt_bytes(data, f"provider-document:{document_id}")
    (_root() / document_id.hex).write_bytes(encrypted)
    name = Path((filename or "document").replace("\\", "/")).name[:200] or "document"
    row = ProviderDocument(id=document_id, user_id=user_id, kind=kind, original_name=name, content_type=content_type, size=len(data),
                           sha256=hashlib.sha256(data).hexdigest(), created_at=datetime.utcnow())
    db.add(row)
    db.flush()
    _log(db, document_id, user_id, user.get("role"), "uploaded", ip)
    db.commit()
    return row


def _visible(db: Session, user: dict, document_id: UUID) -> ProviderDocument:
    row = db.get(ProviderDocument, document_id)
    if row is None or (user.get("role") != "super_admin" and str(row.user_id) != str(user.get("id"))):
        raise _err(404, "DOCUMENT_NOT_FOUND", "Document not found")                      # another person's document does not exist for you
    return row


def _signature(document_id: UUID, actor_id: str, disposition: str, expires: int) -> str:
    text = f"provider-document:{document_id}:{actor_id}:{disposition}:{expires}"
    return hmac.new(settings.SECRET_KEY.encode(), text.encode(), hashlib.sha256).hexdigest()


def link(db: Session, user: dict, document_id: UUID, *, download: bool, ip: str | None = None) -> dict:
    row = _visible(db, user, document_id)
    expires = int(time.time()) + settings.PROVIDER_DOCUMENT_URL_SECONDS
    disposition = "attachment" if download else "inline"
    actor = UUID(str(user.get("id")))
    _log(db, row.id, actor, user.get("role"), "link_issued", ip)
    db.commit()
    signature = _signature(row.id, str(actor), disposition, expires)
    return {"url": f"/api/v1/physicians/documents/{row.id}/content?expires={expires}&actor={actor}&disposition={disposition}&signature={signature}",
            "expires_at": datetime.utcfromtimestamp(expires)}


def read(db: Session, document_id: UUID, *, actor: str, disposition: str, expires: int, signature: str, ip: str | None = None) -> tuple[bytes, ProviderDocument]:
    valid = (disposition in ("inline", "attachment") and expires > time.time()
             and hmac.compare_digest(signature.encode(), _signature(document_id, actor, disposition, expires).encode()))
    row = db.get(ProviderDocument, document_id) if valid else None
    path = _root() / document_id.hex
    if row is None or not path.is_file():
        raise _err(404, "DOCUMENT_NOT_FOUND", "This link is not valid or has expired")
    data = kyc_crypto.decrypt_bytes(path.read_bytes(), f"provider-document:{row.id}")
    _log(db, row.id, UUID(actor), None, "downloaded" if disposition == "attachment" else "viewed", ip)
    db.commit()
    return data, row


def read_for_review(db: Session, document_id: UUID) -> tuple[bytes, ProviderDocument]:
    """The decrypted file, for an automated review. Logged as "ai_review" so the access log shows every time a file left storage for a check."""
    row = db.get(ProviderDocument, document_id)
    path = _root() / document_id.hex
    if row is None or not path.is_file():
        raise _err(404, "DOCUMENT_NOT_FOUND", "Document not found")
    data = kyc_crypto.decrypt_bytes(path.read_bytes(), f"provider-document:{row.id}")
    _log(db, row.id, None, None, "ai_review", None)
    db.commit()
    return data, row


def access_log(db: Session, user: dict, document_id: UUID) -> list[ProviderDocumentAccess]:
    if user.get("role") != "super_admin":
        raise _err(403, "NOT_AUTHORIZED", "Only a Super Admin can read the access log")
    return db.query(ProviderDocumentAccess).filter(ProviderDocumentAccess.document_id == document_id).order_by(ProviderDocumentAccess.created_at).all()


def meta(row: ProviderDocument) -> dict:
    return {"id": row.id, "kind": row.kind, "name": row.original_name, "content_type": row.content_type, "size": row.size, "uploaded_at": row.created_at}
