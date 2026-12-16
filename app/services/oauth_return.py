"""Where the browser goes after a calendar / meeting OAuth sign-in: the configured frontend, or (when allowlisted) the one the connection was
started from. Only an exact origin from the settings is ever used; the path always comes from the settings, never from the caller."""
from __future__ import annotations

from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException

from app.core.config import settings
from app.services import meeting_crypto


def _origin(value: str | None) -> str | None:
    parts = urlsplit((value or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc or "@" in parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc.lower()}"


def allowed_origins() -> set[str]:
    listed = {_origin(item) for item in str(settings.OAUTH_RETURN_ORIGINS or "").split(",")}
    return {item for item in listed if item}


def choose(request_origin: str | None, asked: str | None) -> str | None:
    """The other frontend to return to, or None for FRONTEND_URL. `asked` (the query parameter) must be allowlisted; the browser's own Origin
    header is used when it is, and ignored when it is not."""
    main = _origin(settings.FRONTEND_URL)
    if asked:
        wanted = _origin(asked)
        if wanted is None or (wanted != main and wanted not in allowed_origins()):
            raise HTTPException(status_code=422, detail={"code": "RETURN_ORIGIN_NOT_ALLOWED", "message": "That return address is not allowed on this platform"})
    else:
        wanted = _origin(request_origin)
    return wanted if wanted != main and wanted in allowed_origins() else None


def redirect_url(state: str | None, path: str, query: dict) -> str:
    """The signed state says where the connection was started; it is checked against the allowlist again. An unreadable or expired state: FRONTEND_URL."""
    started_from = (meeting_crypto.read_state(state) or {}).get("r")
    base = started_from if started_from in allowed_origins() else settings.FRONTEND_URL.rstrip("/")
    return f"{base}{path}{'&' if '?' in path else '?'}{urlencode(query)}"
