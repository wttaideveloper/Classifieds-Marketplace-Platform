"""Is the platform set up for the calendar and meeting integrations? For the Super Admin and whoever deploys staging.

For each of the five integrations (Google Calendar, Outlook Calendar, Zoom, Google Meet, Microsoft Teams) it says whether the platform's OAuth app
credentials are present, WHICH settings are missing, the exact redirect address the backend will send to the provider (this is what must be
registered in the provider's console, character for character), the scopes it asks for, and whether the platform switch is on. It also checks the
shared pieces: the token encryption key, the public redirect base, the frontend address the admin returns to, the SMTP sender of customer
invitations, and the database tables.

No secret, key or token is ever returned: only whether a setting is present and its NAME. "configured" means the client id and secret are present;
it does not prove the provider's consent screen, redirect registration or scopes are right (only a real connection does).
"""
from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services import calendar_providers, meeting_service

CALENDAR_TABLES = ("calendar_connections", "calendar_settings", "calendar_sync_items", "calendar_invites")
MEETING_TABLES = ("meeting_connections", "meeting_links", "meeting_merchant_settings", "meeting_provider_settings", "meeting_audit")

# (feature key, label, kind, provider key, the settings that must be set as a pair, the fallback pair, tenant setting)
CALENDARS = {
    "google_calendar": ("Google Calendar", "google", ("GOOGLE_CALENDAR_CLIENT_ID", "GOOGLE_CALENDAR_CLIENT_SECRET"), ("GOOGLE_MEET_CLIENT_ID", "GOOGLE_MEET_CLIENT_SECRET")),
    "outlook_calendar": ("Microsoft Outlook Calendar", "microsoft", ("MICROSOFT_CALENDAR_CLIENT_ID", "MICROSOFT_CALENDAR_CLIENT_SECRET"),
                         ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET")),
}
MEETINGS = {
    "zoom": ("Zoom", ("ZOOM_CLIENT_ID", "ZOOM_CLIENT_SECRET")),
    "google_meet": ("Google Meet", ("GOOGLE_MEET_CLIENT_ID", "GOOGLE_MEET_CLIENT_SECRET")),
    "teams": ("Microsoft Teams", ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET")),
}


def _set(name: str) -> bool:
    return bool(str(getattr(settings, name, "") or "").strip())


def _base(kind: str, request_base: str | None) -> tuple[str, str, bool]:
    """(base, which setting it came from, pinned). Pinned = an explicit public address; otherwise it is guessed from the request, which behind a
    reverse proxy is often an internal http address that the provider will not match."""
    names = ("CALENDAR_OAUTH_REDIRECT_BASE", "MEETING_OAUTH_REDIRECT_BASE", "PUBLIC_API_BASE_URL") if kind == "calendar" else ("MEETING_OAUTH_REDIRECT_BASE", "PUBLIC_API_BASE_URL")
    for name in names:
        if _set(name):
            return str(getattr(settings, name)).strip().rstrip("/"), name, True
    return (request_base or "").rstrip("/"), "request", False


def _tables(db: Session, wanted: tuple[str, ...]) -> list[str]:
    try:
        present = set(inspect(db.get_bind()).get_table_names())
    except Exception:
        return list(wanted)
    return [t for t in wanted if t not in present]


def report(db: Session, request_base: str | None) -> dict:
    items = []
    cal_base, cal_source, cal_pinned = _base("calendar", request_base)
    meet_base, meet_source, meet_pinned = _base("meeting", request_base)
    for key, (label, provider_key, own, shared) in CALENDARS.items():
        client_id, _secret, source = calendar_providers.credentials(provider_key)
        provider = calendar_providers.get_provider(provider_key)
        warnings, missing = [], []
        if source == "none":
            missing = list(own)
            warnings.append(f"Set {own[0]} and {own[1]} together, or {shared[0]} and {shared[1]} (the meeting app is then reused and needs the calendar scopes and redirect added).")
        elif source == "meeting_app":
            warnings.append(f"Using the meeting app ({shared[0]}). Register BOTH redirect addresses and grant the union of scopes there, or set {own[0]} and {own[1]} for a separate calendar app.")
        if (_set(own[0]) != _set(own[1])):
            warnings.append(f"Only one of {own[0]} / {own[1]} is set. They are used only as a pair, so this half-set pair is ignored.")
        if not cal_pinned:
            warnings.append("CALENDAR_OAUTH_REDIRECT_BASE is not set: the redirect address is guessed from the request and may not match what is registered.")
        items.append({"key": key, "label": label, "feature": "calendar", "provider": provider_key, "configured": provider.configured(), "credential_source": source,
                      "platform_enabled": None, "can_connect": provider.configured(), "missing_settings": missing,
                      "redirect_uri": f"{cal_base}/api/v1/calendar-sync/oauth/callback/{provider_key}", "redirect_base_source": cal_source,
                      "scopes": provider.scopes.split(), "connections": _count(db, "calendar", provider_key), "warnings": warnings})
    for key, (label, pair) in MEETINGS.items():
        provider = meeting_service.get_provider(key)
        enabled = meeting_service.platform_enabled(db, key)
        missing = [name for name in pair if not _set(name)]
        warnings = []
        if not meet_pinned:
            warnings.append("MEETING_OAUTH_REDIRECT_BASE (or PUBLIC_API_BASE_URL) is not set: the redirect address is guessed from the request and may not match what is registered.")
        if not enabled:
            warnings.append("Switched off by the Super Admin: PUT /api/v1/meetings/admin/providers/{provider} with {\"enabled\": true}.")
        items.append({"key": key, "label": label, "feature": "meeting", "provider": key, "configured": provider.configured(), "credential_source": "own" if not missing else "none",
                      "platform_enabled": enabled, "can_connect": enabled and provider.configured(), "missing_settings": missing,
                      "redirect_uri": f"{meet_base}/api/v1/meetings/oauth/callback/{key}", "redirect_base_source": meet_source,
                      "scopes": _meeting_scopes(key), "connections": _count(db, "meeting", key), "warnings": warnings})
    frontend = str(settings.FRONTEND_URL or "").strip()
    local = any(h in frontend for h in ("localhost", "127.0.0.1"))
    shared_warnings = []
    if not _set("MEETING_TOKEN_ENCRYPTION_KEY"):
        shared_warnings.append("MEETING_TOKEN_ENCRYPTION_KEY is not set: tokens are encrypted with a key derived from SECRET_KEY. Set a dedicated key BEFORE businesses connect "
                               "(changing it later forces every business to reconnect).")
    if local:
        shared_warnings.append("FRONTEND_URL points at localhost: after provider consent the admin is sent there. Set it to the Enterprise Admin web address.")
    if not (_set("email_user") and _set("email_pass")):
        shared_warnings.append("email_user / email_pass are not set: customer calendar invitations cannot be sent.")
    missing_tables = _tables(db, CALENDAR_TABLES + MEETING_TABLES)
    if missing_tables:
        shared_warnings.append(f"Database tables missing: {', '.join(missing_tables)}. Run `alembic upgrade heads`.")
    return {
        "items": items,
        "shared": {"token_encryption_key": "dedicated" if _set("MEETING_TOKEN_ENCRYPTION_KEY") else "derived_from_SECRET_KEY",
                   "frontend_url": frontend, "frontend_url_is_local": local,
                   "invitation_sender": (settings.CALENDAR_INVITE_FROM or settings.email_user or "").strip() or None, "smtp_configured": _set("email_user") and _set("email_pass"),
                   "smtp_host": settings.SMTP_HOST, "missing_tables": missing_tables, "warnings": shared_warnings},
        "note": "configured = client id and secret are present. It does not prove the provider console is right: a real connection (consent, a created meeting or event, "
                "a refresh, a disconnect) is the test. No secret is returned here.",
    }


def _meeting_scopes(key: str) -> list[str]:
    if key == "google_meet":
        from app.services.meeting_providers import google_meet

        return google_meet.SCOPES.split()
    if key == "teams":
        from app.services.meeting_providers import teams

        return teams.SCOPES.split()
    return ["(set on the Zoom app itself: read the user, create / update / delete meetings)"]


def _count(db: Session, kind: str, key: str) -> int:
    try:
        with db.begin_nested():
            if kind == "calendar":
                from app.models.calendar_sync_model import CalendarConnection

                return db.query(CalendarConnection).filter(CalendarConnection.provider == key).count()
            from app.models.meeting_model import MeetingConnection

            return db.query(MeetingConnection).filter(MeetingConnection.provider == key).count()
    except Exception:
        return 0
