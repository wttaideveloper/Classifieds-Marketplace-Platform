import mimetypes
import uuid
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.chat_model import ChatAttachment
from app.repository import chat_repo as chat_repo
from app.services import group_chat_access
from app.services.attachment_storage import (
    attachment_file_is_available,
    raise_attachment_file_unavailable,
    resolve_attachment_file_path,
    storage_relative_key,
)

ALLOWED_MIME_TYPES: dict[str, set[str]] = {
    "image": {"image/jpeg", "image/png", "image/gif", "image/webp"},
    "document": {
        "application/pdf",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "text/plain",
    },
    "audio": {
        "audio/mpeg",
        "audio/wav",
        "audio/ogg",
        "audio/mp4",
        "audio/webm",
        "audio/m4a",
        "audio/x-m4a",
        "audio/aac",
    },
    "video": {"video/mp4", "video/webm", "video/quicktime"},
}

MAX_SIZE_BYTES: dict[str, int] = {
    "image": settings.MAX_IMAGE_SIZE_MB * 1024 * 1024,
    "document": settings.MAX_DOCUMENT_SIZE_MB * 1024 * 1024,
    "audio": settings.MAX_AUDIO_SIZE_MB * 1024 * 1024,
    "video": settings.MAX_VIDEO_SIZE_MB * 1024 * 1024,
}


def _parse_user_id(current_user: dict) -> UUID:
    return UUID(str(current_user["id"]))


def _ensure_participant(db: Session, conversation_id: UUID, user_id: UUID) -> None:
    if not chat_repo.is_participant(db, conversation_id, user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a participant in this conversation",
        )


def _detect_attachment_type(mime_type: str) -> str | None:
    for att_type, mimes in ALLOWED_MIME_TYPES.items():
        if mime_type in mimes:
            return att_type
    return None


def _resolved_upload_subdir(conversation_id: UUID) -> Path:
    """Return a conversation upload path that stays under the configured upload root."""
    base = settings.upload_dir_path
    upload_dir = (base / str(conversation_id)).resolve()
    try:
        upload_dir.relative_to(base)
    except ValueError as exc:
        raise OSError("Resolved upload path escapes the configured UPLOAD_DIR") from exc
    return upload_dir


def _store_upload_file(conversation_id: UUID, file: UploadFile, content: bytes) -> tuple[str, Path]:
    """Create the upload directory and write the file. Raises OSError on filesystem failures."""
    upload_dir = _resolved_upload_subdir(conversation_id)
    upload_dir.mkdir(parents=True, exist_ok=True)

    # Basename only — strip any client-supplied directory components.
    safe_name = Path(file.filename or "upload").name or "upload"
    stored_name = f"{uuid.uuid4()}_{safe_name}"
    file_path = (upload_dir / stored_name).resolve()
    try:
        file_path.relative_to(upload_dir)
    except ValueError as exc:
        raise OSError("Resolved file path escapes the conversation upload directory") from exc

    with open(file_path, "wb") as f:
        f.write(content)

    return safe_name, storage_relative_key(conversation_id, stored_name)


def upload_attachment_service(
    db: Session,
    current_user: dict,
    *,
    conversation_id: UUID,
    file: UploadFile,
    attachment_type: str | None = None,
):
    user_id = _parse_user_id(current_user)
    conversation = chat_repo.get_conversation_by_id(db, conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")

    _ensure_participant(db, conversation_id, user_id)

    # Same rule as sending a message: archiving is a per-person view setting and does not block uploads
    # ("archived" is tolerated for chats archived the old way, before the archive migration).
    if conversation.status not in ("open", "archived"):
        raise HTTPException(status_code=400, detail="Cannot upload to a closed conversation")
    if conversation.is_read_only:
        raise HTTPException(status_code=400, detail="Conversation is read-only")

    content = file.file.read()
    file_size = len(content)
    mime_type = file.content_type or mimetypes.guess_type(file.filename or "")[0] or "application/octet-stream"

    detected_type = attachment_type or _detect_attachment_type(mime_type)
    if not detected_type:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {mime_type}")

    max_size = MAX_SIZE_BYTES.get(detected_type, MAX_SIZE_BYTES["document"])
    if file_size > max_size:
        raise HTTPException(
            status_code=400,
            detail=f"File exceeds maximum size of {max_size // (1024 * 1024)}MB for {detected_type}",
        )

    safe_name, storage_key = _store_upload_file(conversation_id, file, content)

    attachment = ChatAttachment(
        conversation_id=conversation_id,
        uploaded_by=user_id,
        file_name=safe_name,
        file_path=storage_key,
        mime_type=mime_type,
        file_size=file_size,
        attachment_type=detected_type,
    )
    attachment = chat_repo.create_attachment(db, attachment)

    return {
        "id": attachment.id,
        "conversation_id": attachment.conversation_id,
        "message_id": attachment.message_id,
        "uploaded_by": attachment.uploaded_by,
        "file_name": attachment.file_name,
        "mime_type": attachment.mime_type,
        "file_size": attachment.file_size,
        "attachment_type": attachment.attachment_type,
        "download_url": f"/api/v1/attachments/{attachment.id}",
        "file_available": True,
        "transcript": attachment.transcript,
        "transcribed_at": attachment.transcribed_at,
        "created_at": attachment.created_at,
    }


def get_attachment_service(db: Session, current_user: dict, attachment_id: UUID):
    user_id = _parse_user_id(current_user)
    attachment = chat_repo.get_attachment_by_id(db, attachment_id)
    if not attachment:
        raise HTTPException(status_code=404, detail="Attachment not found")

    if not group_chat_access.assert_attachment_access(db, current_user, attachment):
        _ensure_participant(db, attachment.conversation_id, user_id)

    return {
        "id": attachment.id,
        "conversation_id": attachment.conversation_id,
        "message_id": attachment.message_id,
        "uploaded_by": attachment.uploaded_by,
        "file_name": attachment.file_name,
        "mime_type": attachment.mime_type,
        "file_size": attachment.file_size,
        "attachment_type": attachment.attachment_type,
        "download_url": f"/api/v1/attachments/{attachment.id}",
        "file_available": attachment_file_is_available(attachment),
        "transcript": attachment.transcript,
        "transcribed_at": attachment.transcribed_at,
        "created_at": attachment.created_at,
    }


def download_attachment_service(db: Session, current_user: dict, attachment_id: UUID):
    user_id = _parse_user_id(current_user)
    attachment = chat_repo.get_attachment_by_id(db, attachment_id)
    if not attachment:
        raise HTTPException(status_code=404, detail="Attachment not found")

    if not group_chat_access.assert_attachment_access(db, current_user, attachment):
        _ensure_participant(db, attachment.conversation_id, user_id)

    file_path = resolve_attachment_file_path(attachment)
    if not file_path.is_file():
        raise_attachment_file_unavailable()

    return attachment, file_path


def delete_attachment_service(db: Session, current_user: dict, attachment_id: UUID):
    user_id = _parse_user_id(current_user)
    attachment = chat_repo.get_attachment_by_id(db, attachment_id)
    if not attachment:
        raise HTTPException(status_code=404, detail="Attachment not found")

    if attachment.uploaded_by != user_id and current_user.get("role") not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Not authorized to delete this attachment")

    chat_repo.soft_delete_attachment(db, attachment)
    return {
        "id": attachment.id,
        "is_deleted": True,
        "message": "Attachment deleted successfully",
    }
