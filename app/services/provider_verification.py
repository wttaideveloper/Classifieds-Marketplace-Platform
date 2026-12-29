"""Advisory checks on an individual provider's application: AI document review, third-party credential verification and an AI online check.

Advisory means exactly that. A check never moves an application, never blocks submitting, requesting changes, rejecting or approving, and a check that
fails or times out is stored as "unavailable" so the reviewer simply carries on by hand. The decision stays with the Super Admin (`verify`, `approve`).

What each check needs from the applicant is recorded first (`provider_consents`): documents are sent to an AI provider only after `ai_document_review`, the
online check needs `online_verification` and a credential check needs `credential_verification`. Results are for Super Admins; the applicant sees only their
own consents and the fee.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from datetime import date, datetime
from difflib import SequenceMatcher
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.physician_model import PhysicianApplication, PhysicianApplicationEvent, ProviderConsent, ProviderVerificationCheck
from app.services import kyc_crypto, provider_ai, provider_documents

logger = logging.getLogger(__name__)

PURPOSES = {
    "ai_document_review": {"label": "Automated document review",
                           "description": "Your uploaded documents are read by an automated service to compare them with your form and to flag unclear or altered files. "
                                          "A person still makes the decision."},
    "credential_verification": {"label": "Credential verification with a registry or verification service",
                                "description": "Your name, registration and qualification details are checked with the issuing registry or a verification service."},
    "online_verification": {"label": "Online check of public information",
                            "description": "Your name, profession, country, issuing authority and, if you gave one, your LinkedIn address are used to look at public web pages."},
}
DOCUMENT_FIELDS = {"license_document_id": "license", "identity_document_id": "identity", "personal_id_document_id": "personal_id", "certificate_document_id": "certificate"}
CREDENTIAL_OUTCOMES = ("pending", "verified", "not_verified", "inconclusive")
MESSAGES = {
    "blurry": "The document is blurry", "low_resolution": "The resolution is too low to read reliably", "cropped": "Part of the document is cut off",
    "glare": "Glare covers part of the document", "partially_covered": "Part of the document is covered", "not_a_document": "The file does not look like this kind of document",
    "unreadable": "The document could not be read",
    "edited_text": "Text looks edited", "font_inconsistency": "Fonts are inconsistent", "pixel_artifacts": "Pixel artefacts around the text",
    "mismatched_layout": "The layout does not match this kind of document", "screen_capture": "Looks like a photo of a screen",
    "name_mismatch": "The name on the document differs from the form", "number_mismatch": "The number on the document differs from the form",
    "expiry_mismatch": "The expiry date on the document differs from the form", "authority_mismatch": "The issuing body differs from the form",
    "document_type_mismatch": "The document is not the kind it was uploaded as", "document_expired": "The document has expired",
}
TITLES = {"dr", "mr", "mrs", "ms", "miss", "prof", "md", "mbbs", "phd", "sir"}


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _now() -> datetime:
    return datetime.utcnow()


# ---------------------------------------------------------------- consents

def notice() -> dict:
    """What the applicant is asked to agree to. The wording is a draft: legal must approve it and bump PROVIDER_CONSENT_VERSION when it changes."""
    return {"version": settings.PROVIDER_CONSENT_VERSION, "purposes": [{"code": code, **meta} for code, meta in PURPOSES.items()]}


def _active(db: Session, application_id: UUID) -> dict[str, ProviderConsent]:
    rows = db.query(ProviderConsent).filter(ProviderConsent.application_id == application_id).all()
    return {r.purpose: r for r in rows}


def has_consent(db: Session, application_id: UUID, purpose: str) -> bool:
    row = _active(db, application_id).get(purpose)
    return row is not None and row.revoked_at is None


def consents(db: Session, application_id: UUID) -> list[dict]:
    rows = _active(db, application_id)
    return [{"purpose": code, "granted": code in rows and rows[code].revoked_at is None, "granted_at": rows[code].granted_at if code in rows else None,
             "revoked_at": rows[code].revoked_at if code in rows else None, "notice_version": rows[code].notice_version if code in rows else None} for code in PURPOSES]


def grant(db: Session, user: dict, app: PhysicianApplication, purposes: list[str], ip: str | None = None) -> list[dict]:
    unknown = [p for p in purposes if p not in PURPOSES]
    if unknown or not purposes:
        raise _err(422, "UNKNOWN_PURPOSE", f"purposes must be some of: {', '.join(PURPOSES)}")
    existing = _active(db, app.id)
    for purpose in dict.fromkeys(purposes):
        row = existing.get(purpose)
        if row is None:
            db.add(ProviderConsent(application_id=app.id, user_id=app.user_id, purpose=purpose, notice_version=settings.PROVIDER_CONSENT_VERSION, ip_address=(ip or "")[:64] or None))
        elif row.revoked_at is not None or row.notice_version != settings.PROVIDER_CONSENT_VERSION:
            row.granted_at, row.revoked_at, row.notice_version, row.ip_address = _now(), None, settings.PROVIDER_CONSENT_VERSION, (ip or "")[:64] or None
        _event(db, app, "consent_granted", user, purpose)
    db.commit()
    return consents(db, app.id)


def withdraw(db: Session, user: dict, app: PhysicianApplication, purpose: str) -> list[dict]:
    if purpose not in PURPOSES:
        raise _err(422, "UNKNOWN_PURPOSE", f"purpose must be one of: {', '.join(PURPOSES)}")
    row = _active(db, app.id).get(purpose)
    if row is not None and row.revoked_at is None:
        row.revoked_at = _now()
        _event(db, app, "consent_withdrawn", user, purpose)
        db.commit()
    return consents(db, app.id)


def _require_consent(db: Session, app: PhysicianApplication, purpose: str) -> None:
    if not has_consent(db, app.id, purpose):
        raise _err(409, "CONSENT_REQUIRED", f"The applicant has not agreed to: {PURPOSES[purpose]['label']}", purpose=purpose)


def _event(db: Session, app: PhysicianApplication, action: str, actor: dict | None, note: str | None = None) -> None:
    actor_id = None
    try:
        actor_id = UUID(str(actor["id"])) if actor and actor.get("id") else None
    except ValueError:
        pass
    db.add(PhysicianApplicationEvent(application_id=app.id, action=action, from_status=app.status, to_status=app.status, actor_id=actor_id,
                                     actor_role=(actor or {}).get("role") or "system", note=note))


# ---------------------------------------------------------------- comparing a document with the form (all local)

def _words(text: str | None) -> list[str]:
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().casefold()
    return [w for w in re.findall(r"[a-z0-9]+", folded) if w not in TITLES]


def names_match(form: str | None, printed: str | None) -> bool | None:
    a, b = _words(form), _words(printed)
    if not a or not b:
        return None
    small, large = (set(a), set(b)) if len(a) <= len(b) else (set(b), set(a))
    if small <= large and len(small) >= 2:
        return True
    return SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio() >= 0.85


def _key(text: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def authority_match(form: str | None, printed: str | None) -> bool | None:
    a, b = {w for w in _words(form) if len(w) >= 3}, {w for w in _words(printed) if len(w) >= 3}
    return None if not a or not b else bool(a & b)


def _personal_id(app: PhysicianApplication) -> str | None:
    try:
        return kyc_crypto.decrypt_text(app.personal_id_number_enc, f"personal-id:{app.id}") if app.personal_id_number_enc else None
    except HTTPException:
        return None


def compare(app: PhysicianApplication, kind: str, extracted: dict, today: date) -> tuple[dict, list[str]]:
    """({what was compared: true / false / None when it could not be}, mismatch flags). Form values stay on our side: this never calls the AI."""
    matches: dict = {"name": names_match(app.full_name, extracted.get("holder_name"))}
    form_expiry = {"license": app.registration_expires_on, "personal_id": app.personal_id_expires_on, "certificate": app.certification_expires_on}.get(kind)
    printed_expiry = extracted.get("expiry_date")
    if form_expiry and printed_expiry:
        matches["expiry"] = form_expiry.isoformat() == printed_expiry
    if kind == "license" and app.registration_number_key and extracted.get("document_number"):
        matches["number"] = _key(extracted["document_number"]) == app.registration_number_key
    if kind == "personal_id" and extracted.get("document_number"):
        number = _personal_id(app)
        if number:
            matches["number"] = _key(extracted["document_number"]) == _key(number)
    if kind == "license":
        matches["authority"] = authority_match(app.registration_authority, extracted.get("issuing_authority"))
    if kind == "certificate":
        matches["authority"] = authority_match(app.issuing_organization, extracted.get("issuing_authority"))
    flags = [f"{name}_mismatch" for name, ok in matches.items() if ok is False]
    declared = extracted.get("document_type")
    if declared not in (kind, "other", None) and kind in ("license", "identity", "personal_id", "certificate"):
        flags.append("document_type_mismatch")
    if printed_expiry and printed_expiry < today.isoformat():
        flags.append("document_expired")
    return matches, sorted(set(flags))


def score(extracted: dict, matches: dict, flags: list[str]) -> float:
    """0 - 1: how legible the document is, times the share of compared fields that agree with the form; halved by any sign of tampering. Not a verdict."""
    if {"unreadable", "not_a_document"} & set(extracted.get("quality_flags") or []):
        return 0.0
    compared = [v for v in matches.values() if v is not None]
    ratio = (sum(1 for v in compared if v) / len(compared)) if compared else 1.0
    value = float(extracted.get("legibility") or 0) * ratio
    if extracted.get("tamper_flags"):
        value *= 0.5
    return round(max(0.0, min(1.0, value)), 2)


def _flag_rows(extracted: dict, mismatches: list[str]) -> list[dict]:
    rows = [{"code": c, "category": "quality", "message": MESSAGES[c]} for c in extracted.get("quality_flags") or []]
    rows += [{"code": c, "category": "tamper", "message": MESSAGES[c]} for c in extracted.get("tamper_flags") or []]
    rows += [{"code": c, "category": "mismatch" if c.endswith("_mismatch") else "document", "message": MESSAGES[c]} for c in mismatches]
    return rows


def advice(entries: list[dict]) -> str:
    """ok | review | concern: how closely a person should look. concern = a name or number that does not match, or a sign of tampering."""
    flags = {f["code"] for e in entries for f in e.get("flags", [])}
    if {f for f in flags if f in provider_ai.TAMPER_FLAGS} or {"name_mismatch", "number_mismatch"} & flags:
        return "concern"
    if flags or any((e.get("confidence") or 0) < 0.7 for e in entries):
        return "review"
    return "ok"


# ---------------------------------------------------------------- AI document review

def _save(db: Session, app: PhysicianApplication, kind: str, status: str, *, requested_by=None, provider=None, reference_id=None, confidence=None, result=None,
          error: str | None = None) -> ProviderVerificationCheck:
    row = ProviderVerificationCheck(application_id=app.id, kind=kind, status=status, provider=provider, reference_id=reference_id, confidence=confidence, result=result,
                                    error=(error or None) and error[:255], requested_by=requested_by, completed_at=_now())
    db.add(row)
    db.flush()
    return row


def _unavailable(db: Session, app: PhysicianApplication, kind: str, why: str, requested_by) -> ProviderVerificationCheck:
    row = _save(db, app, kind, "unavailable", requested_by=requested_by, error=why, result={"advisory": True})
    _event(db, app, f"{kind}_check_unavailable", None, why[:200])
    db.commit()
    return row


def run_document_check(db: Session, app: PhysicianApplication, *, requested_by: UUID | None = None, today: date | None = None) -> ProviderVerificationCheck:
    """Read each private document with the AI service, compare it with the form here, store flags and a confidence. Never raises for an AI problem."""
    _require_consent(db, app, "ai_document_review")
    ai = provider_ai.backend()
    if ai is None:
        return _unavailable(db, app, "document_ai", "AI checks are not switched on", requested_by)
    today = today or _now().date()
    deadline = time.monotonic() + settings.PROVIDER_AI_TIMEOUT_SECONDS * 2
    entries: list[dict] = []
    for field, kind in DOCUMENT_FIELDS.items():
        document_id = getattr(app, field)
        if not document_id:
            continue
        entry = {"document_id": str(document_id), "kind": kind, "status": "unavailable", "extracted": None, "matches": {}, "flags": [], "confidence": None, "error": None}
        entries.append(entry)
        if time.monotonic() > deadline:
            entry["error"] = "The time set aside for the AI review ran out"
            continue
        try:
            data, row = provider_documents.read_for_review(db, document_id)
            extracted = ai.extract_document(data, row.content_type, kind)
        except provider_ai.AIUnavailable as exc:
            entry["error"] = str(exc)[:200]
            continue
        except HTTPException as exc:
            entry["error"] = "The stored file could not be read"
            logger.warning("document %s could not be read for review: %s", document_id, exc.detail)
            continue
        matches, mismatches = compare(app, kind, extracted, today)
        entry.update(status="completed", matches=matches, flags=_flag_rows(extracted, mismatches), confidence=score(extracted, matches, mismatches),
                     extracted={k: v for k, v in extracted.items() if k not in ("quality_flags", "tamper_flags")} | {"document_number": _mask(extracted.get("document_number"))})
    done = [e for e in entries if e["status"] == "completed"]
    if not entries:
        return _unavailable(db, app, "document_ai", "The application has no private documents to review", requested_by)
    if not done:
        return _unavailable(db, app, "document_ai", entries[0]["error"] or "No document could be reviewed", requested_by)
    row = _save(db, app, "document_ai", "completed", requested_by=requested_by, provider=settings.PROVIDER_AI_MODEL, confidence=min(e["confidence"] for e in done),
                result={"advisory": True, "advice": advice(done), "documents": entries})
    _event(db, app, "document_ai_check", None, f"advice={row.result['advice']} confidence={row.confidence}")
    db.commit()
    return row


def _mask(number: str | None) -> str | None:
    """Only the last four characters of a number read from a document are kept."""
    text = _key(number)
    return None if not text else ("*" * max(len(text) - 4, 0)) + text[-4:]


# ---------------------------------------------------------------- AI online check

def run_online_check(db: Session, app: PhysicianApplication, *, requested_by: UUID | None = None) -> ProviderVerificationCheck:
    _require_consent(db, app, "online_verification")
    ai = provider_ai.backend()
    if ai is None:
        return _unavailable(db, app, "online", "AI checks are not switched on", requested_by)
    from app.services import provider_professions

    profile = {"name": app.full_name, "profession": provider_professions.label(db, app.profession), "specialty": app.specialty, "country": app.country,
               "registration_authority": app.registration_authority, "linkedin_url": app.linkedin_url}
    try:
        found = ai.online_search(profile)
    except provider_ai.AIUnavailable as exc:
        return _unavailable(db, app, "online", str(exc), requested_by)
    row = _save(db, app, "online", "completed", requested_by=requested_by, provider=settings.PROVIDER_AI_MODEL, confidence=found["confidence"], result={"advisory": True, **found})
    _event(db, app, "online_check", None, f"flags={','.join(found['risk_flags']) or 'none'} sources={len(found['sources'])}")
    db.commit()
    return row


# ---------------------------------------------------------------- third-party credential verification

def credential_provider() -> str:
    return settings.PROVIDER_CREDENTIAL_PROVIDER


def record_credential_check(db: Session, actor: dict, app: PhysicianApplication, *, status: str, reference_id: str | None, source: str | None, note: str | None,
                            credential_type: str | None = None, credential_track: str | None = None) -> ProviderVerificationCheck:
    """With PROVIDER_CREDENTIAL_PROVIDER=manual a reviewer records what a registry / verification service (WES, a medical council ...) answered, with its reference.
    "none" means no service is connected: 409. A real integration would implement a client here and call it instead of reading `status` from the request."""
    if credential_provider() == "none":
        raise _err(409, "PROVIDER_NOT_CONFIGURED", "No credential verification service is connected. Set PROVIDER_CREDENTIAL_PROVIDER=manual to record results by hand")
    _require_consent(db, app, "credential_verification")
    if status not in CREDENTIAL_OUTCOMES:
        raise _err(422, "INVALID_STATUS", f"status must be one of: {', '.join(CREDENTIAL_OUTCOMES)}")
    consent = _active(db, app.id)["credential_verification"]
    row = _save(db, app, "credential", status, requested_by=UUID(str(actor["id"])), provider=(source or "manual")[:40], reference_id=(reference_id or "").strip()[:120] or None,
                result={"advisory": True, "note": (note or "").strip()[:500] or None, "consent_given_at": consent.granted_at.isoformat(), "consent_notice_version": consent.notice_version})
    row.credential_type, row.credential_track = credential_type, credential_track
    _event(db, app, "credential_check", actor, f"{status} ref={row.reference_id or '-'} via {row.provider}")
    db.commit()
    return row


# ---------------------------------------------------------------- reading them back

def check_view(row: ProviderVerificationCheck) -> dict:
    return {"id": row.id, "kind": row.kind, "status": row.status, "provider": row.provider, "reference_id": row.reference_id, "confidence": float(row.confidence) if row.confidence is not None else None,
            "result": row.result, "error": row.error, "requested_by": row.requested_by, "created_at": row.created_at, "completed_at": row.completed_at}


def latest(db: Session, application_id: UUID) -> dict[str, ProviderVerificationCheck]:
    rows = db.query(ProviderVerificationCheck).filter(ProviderVerificationCheck.application_id == application_id).order_by(ProviderVerificationCheck.created_at).all()
    return {r.kind: r for r in rows}


def summary(db: Session, app: PhysicianApplication) -> dict:
    """For a Super Admin: the latest of each kind of check (the history is `history`), the applicant's consents and the state of the fee."""
    from app.services import provider_verification_fee

    rows = latest(db, app.id)
    history = (db.query(ProviderVerificationCheck).filter(ProviderVerificationCheck.application_id == app.id, ProviderVerificationCheck.kind != "vendor_check")
               .order_by(ProviderVerificationCheck.created_at.desc()).limit(50).all())      # automated vendor checks have their own routes
    return {"application_id": app.id, "advisory": True, "ai_enabled": provider_ai.backend() is not None, "credential_provider": credential_provider(),
            "document_ai": check_view(rows["document_ai"]) if "document_ai" in rows else None, "credential": check_view(rows["credential"]) if "credential" in rows else None,
            "online": check_view(rows["online"]) if "online" in rows else None, "consents": consents(db, app.id), "fee": provider_verification_fee.state(db, app),
            "history": [check_view(r) for r in history]}


# ---------------------------------------------------------------- after submit

def _run_guarded(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:
        logger.exception("background provider check failed")


def _dispatch(fn, *args) -> None:
    threading.Thread(target=_run_guarded, args=(fn, *args), name="provider-ai-check", daemon=True).start()


def run_in_background(application_id: UUID) -> None:
    """Called after an application is submitted: the document review runs on its own thread and session, so submitting never waits for it."""
    if not (settings.PROVIDER_AI_ENABLED and settings.PROVIDER_DOCUMENT_AI_ON_SUBMIT):
        return

    def job(app_id: UUID) -> None:
        from app.db.database import SessionLocal

        with SessionLocal() as db:
            app = db.get(PhysicianApplication, app_id)
            if app is not None and app.status == "submitted" and has_consent(db, app.id, "ai_document_review"):
                run_document_check(db, app)

    _dispatch(job, application_id)
