"""Integrations a business adds itself. First release: CalDAV calendars (Apple iCloud and other servers).

    types      what can be added, with the form fields of each. All on by default; the Super Admin can switch one off for the whole platform
               (no new ones and no connecting; calendars already connected keep syncing).
    saved      a business may keep several; ONE calendar is connected at a time (Google, Outlook or one of these). Connecting one here creates the
               ordinary calendar connection with provider "caldav", so sync, resync, retry and history are the existing ones.
    secrets    encrypted (meeting_crypto), never returned or logged. Disconnect and delete wipe them. A saved password is never sent to a new address:
               changing the server or user name needs the password again.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.calendar_sync_model import CalendarConnection
from app.models.integration_model import CustomIntegration, IntegrationAudit, IntegrationTypeSetting
from app.services import meeting_crypto, safe_http
from app.services.caldav_calendar import KEY as CALDAV, CalDavCalendar
from app.services.meeting_providers.base import ProviderAuthError, ProviderError, Tokens

TYPES = {
    CALDAV: {
        "type": CALDAV, "kind": "calendar", "label": "CalDAV calendar (Apple and others)", "connect": "credentials",
        "presets": [
            {"key": "icloud", "label": "Apple Calendar (iCloud)", "values": {"server_url": "https://caldav.icloud.com"},
             "help_text": "User name: your Apple Account e-mail. Password: an app-specific password created at account.apple.com."},
            {"key": "other", "label": "Other CalDAV server", "values": {}, "help_text": "Ask your calendar provider for its CalDAV address."},
        ],
        "fields": [
            {"key": "server_url", "label": "Server address", "input": "url", "required": True, "secret": False,
             "validation": {"max_length": 500, "pattern": "^https://"}, "help_text": "Your calendar server's CalDAV address"},
            {"key": "username", "label": "User name", "input": "text", "required": True, "secret": False, "validation": {"max_length": 255}, "help_text": None},
            {"key": "password", "label": "App password", "input": "password", "required": True, "secret": True, "validation": {"max_length": 500},
             "help_text": "Use an app-specific password, not your normal one"},
        ],
        "capabilities": {"auth_methods": ["basic"], "meeting": None, "reconnect": True, "retry": True,
                         "calendar": {"list_calendars": True, "create": True, "update": True, "delete": True, "resync": True, "import_availability": False}},
    },
}
# what the test and connect calls report, from the adapter's own codes: (our code, HTTP status)
_FAILURES = {"reconnect_needed": ("AUTHENTICATION_FAILED", 422), "url_not_allowed": ("URL_NOT_ALLOWED", 422), "not_caldav": ("NOT_CALDAV", 422),
             "network_error": ("SERVER_UNREACHABLE", 502), "provider_timeout": ("SERVER_UNREACHABLE", 502), "provider_unavailable": ("SERVER_UNREACHABLE", 502),
             "no_writable_calendar": ("NO_WRITABLE_CALENDAR", 422)}


def _err(status: int, code: str, message: str, errors: list | None = None) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **({"errors": errors} if errors else {})})


def _invalid(field: str, message: str) -> HTTPException:
    return _err(422, "INVALID_CONFIGURATION", message, [{"field": field, "message": message}])


def _now() -> datetime:
    return datetime.utcnow()


def audit(db: Session, row: CustomIntegration, action: str, actor_id=None, details: dict | None = None) -> None:
    db.add(IntegrationAudit(tenant_id=row.tenant_id, integration_id=row.id, action=action, actor_id=actor_id, details=details))


# ---------------------------------------------------------------- types

def type_enabled(db: Session, key: str) -> bool:
    setting = db.get(IntegrationTypeSetting, key)
    return True if setting is None else bool(setting.enabled)


def provider_types(db: Session, *, include_disabled: bool) -> dict:
    items = [{**definition, "enabled": type_enabled(db, key)} for key, definition in TYPES.items()]
    return {"items": [item for item in items if include_disabled or item["enabled"]]}


def set_type_enabled(db: Session, actor_id, key: str, enabled: bool) -> dict:
    if key not in TYPES:
        raise _err(404, "UNKNOWN_PROVIDER_TYPE", "There is no such integration type")
    setting = db.get(IntegrationTypeSetting, key) or IntegrationTypeSetting(type=key)
    setting.enabled, setting.updated_by, setting.updated_at = enabled, actor_id, _now()
    db.add(setting)
    db.add(IntegrationAudit(action="type_enabled" if enabled else "type_disabled", actor_id=actor_id, details={"type": key}))
    db.commit()
    return {"type": key, "enabled": enabled}


def _require_type(db: Session, key: str) -> None:
    if key not in TYPES:
        raise _err(404, "UNKNOWN_PROVIDER_TYPE", "There is no such integration type")
    if not type_enabled(db, key):
        raise _err(409, "PROVIDER_TYPE_DISABLED", f"{TYPES[key]['label']} is switched off for the platform")


# ---------------------------------------------------------------- reading

def _get(db: Session, tenant_id, integration_id: UUID) -> CustomIntegration:
    row = db.get(CustomIntegration, integration_id)
    if row is None or row.tenant_id != tenant_id or row.archived_at is not None:
        raise _err(404, "INTEGRATION_NOT_FOUND", "Integration not found")
    return row


def _connection(db: Session, tenant_id) -> CalendarConnection | None:
    return db.query(CalendarConnection).filter(CalendarConnection.tenant_id == tenant_id).first()


def _live(db: Session, row: CustomIntegration) -> CalendarConnection | None:
    """The calendar connection that uses this integration, if it is the connected one."""
    conn = _connection(db, row.tenant_id)
    return conn if conn is not None and conn.provider == CALDAV and conn.id == row.calendar_connection_id else None


def view(db: Session, row: CustomIntegration) -> dict:
    conn = _live(db, row)
    config = dict(row.config or {})
    return {
        "integration_id": str(row.id), "type": row.type, "kind": row.kind, "provider": row.type, "name": row.name, "preset": row.preset,
        "status": conn.status if conn else "not_connected", "enabled": bool(row.enabled), "type_enabled": type_enabled(db, row.type),
        "secret_set": bool(row.secrets), "config": config,
        "account_email": conn.account_email if conn else None, "account_name": conn.account_name if conn else None,
        "calendar_id": conn.calendar_id if conn else None, "calendar_name": conn.calendar_name if conn else None,
        "connected_at": conn.connected_at if conn else None, "last_tested_at": row.last_tested_at, "last_error": conn.last_error if conn else row.last_error,
    }


def list_saved(db: Session, tenant_id) -> dict:
    rows = (db.query(CustomIntegration).filter(CustomIntegration.tenant_id == tenant_id, CustomIntegration.archived_at.is_(None))
            .order_by(CustomIntegration.created_at).all())
    return {"items": [view(db, row) for row in rows]}


def get_saved(db: Session, tenant_id, integration_id: UUID) -> dict:
    return view(db, _get(db, tenant_id, integration_id))


def activity(db: Session, tenant_id, integration_id: UUID, *, page: int, page_size: int) -> dict:
    row = db.get(CustomIntegration, integration_id)
    if row is None or row.tenant_id != tenant_id:                 # an archived one keeps its history
        raise _err(404, "INTEGRATION_NOT_FOUND", "Integration not found")
    query = db.query(IntegrationAudit).filter(IntegrationAudit.integration_id == row.id)
    rows = query.order_by(IntegrationAudit.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [{"action": r.action, "actor_id": str(r.actor_id) if r.actor_id else None, "details": r.details or {}, "created_at": r.created_at} for r in rows],
            "total": query.count()}


# ---------------------------------------------------------------- validating what was typed

def _name(db: Session, tenant_id, value, own_id=None) -> str:
    name = " ".join(str(value or "").split())
    if not 1 <= len(name) <= 80:
        raise _invalid("name", "Give the integration a name of 1 to 80 characters")
    taken = db.query(CustomIntegration).filter(CustomIntegration.tenant_id == tenant_id, CustomIntegration.archived_at.is_(None)).all()
    if any(r.id != own_id and r.name.casefold() == name.casefold() for r in taken):
        raise _err(409, "DUPLICATE_NAME", "You already have an integration with this name")
    return name


def _config(preset: str | None, given: dict) -> dict:
    definition = next((p for p in TYPES[CALDAV]["presets"] if p["key"] == preset), None)
    if definition is None:
        raise _invalid("preset", "Choose icloud or other")
    unknown = sorted(set(given) - {"server_url", "username"})
    if unknown:
        raise _invalid(unknown[0], "This field is not part of the settings")
    fixed = definition["values"].get("server_url")
    url = str(given.get("server_url") or fixed or "").strip()
    if fixed and url.rstrip("/") != fixed:
        raise _invalid("server_url", f"For this choice the address is {fixed}. Choose 'other' for another server")
    username = str(given.get("username") or "").strip()
    if not username or len(username) > 255 or ":" in username:
        raise _invalid("username", "Enter the user name (up to 255 characters, without a colon)")
    if not url or len(url) > 500:
        raise _invalid("server_url", "Enter the server address (up to 500 characters)")
    try:
        safe_http.check_url(url)
    except safe_http.AddressNotAllowed as exc:
        raise _err(422, "URL_NOT_ALLOWED", str(exc), [{"field": "server_url", "message": str(exc)}])
    except safe_http.Unreachable as exc:
        raise _invalid("server_url", str(exc))
    return {"server_url": url, "username": username}


def _password_in(secrets: dict | None) -> str | None:
    """The password in a request, or None when the request carries none."""
    secrets = secrets or {}
    if set(secrets) - {"password"}:
        raise _invalid("secrets", "Only a password is expected")
    value = secrets.get("password")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise _invalid("password", "Enter the app password (up to 500 characters)")
    return value.strip()


def _saved_password(row: CustomIntegration) -> str | None:
    text = meeting_crypto.decrypt(row.secrets)
    return json.loads(text).get("password") if text else None


def _store_password(row: CustomIntegration, password: str) -> None:
    row.secrets = meeting_crypto.encrypt(json.dumps({"password": password}))


def _provider(config: dict) -> CalDavCalendar:
    return CalDavCalendar(config["server_url"], config["username"])


def _try(config: dict, password: str) -> tuple[list[dict], dict | None]:
    """Signs in and looks for calendars. (calendars, None) or ([], why not). Changes nothing."""
    try:
        calendars = _provider(config).list_calendars(Tokens(access_token=password))
    except ProviderError as exc:
        code, _status = _FAILURES.get(exc.code, ("PROVIDER_ERROR", 502))
        message = "The server did not accept the user name and password" if exc.auth else exc.message
        return [], {"code": code, "message": message, "retryable": exc.retryable, "source": exc.code, "upstream": getattr(exc, "diagnostics", None)}
    if not calendars:
        return [], {"code": "NO_WRITABLE_CALENDAR", "message": "This account has no calendar that can be written to", "retryable": False,
                    "source": "no_writable_calendar"}
    return calendars, None


def _checked(config: dict, password: str) -> list[dict]:
    calendars, failure = _try(config, password)
    if failure:
        raise _err(_FAILURES.get(failure["source"], ("PROVIDER_ERROR", 502))[1], failure["code"], failure["message"])
    return calendars


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:                        # two connects at once: one calendar connection per business
        db.rollback()
        raise _err(409, "ALREADY_CONNECTED", "Another calendar was connected at the same time. Reload and try again")


# ---------------------------------------------------------------- changing

def create(db: Session, actor_id, tenant_id, *, type: str, name: str, preset: str | None, config: dict, secrets: dict) -> dict:
    _require_type(db, type)
    preset = preset or "other"
    password = _password_in(secrets)
    if password is None:
        raise _invalid("password", "Enter the app password")
    row = CustomIntegration(tenant_id=tenant_id, kind=TYPES[type]["kind"], type=type, name=_name(db, tenant_id, name), preset=preset,
                            config=_config(preset, config or {}), created_by=actor_id, enabled=True)
    _store_password(row, password)
    db.add(row)
    db.flush()
    audit(db, row, "created", actor_id)
    db.commit()
    return view(db, row)


def update(db: Session, actor_id, tenant_id, integration_id: UUID, *, name=None, config: dict | None = None, secrets: dict | None = None,
           enabled: bool | None = None) -> dict:
    row = _get(db, tenant_id, integration_id)
    changed = []
    password = _password_in(secrets)
    new_config, old_config = dict(row.config or {}), dict(row.config or {})
    if config is not None:
        new_config = _config(row.preset, {**old_config, **config})
    moved = new_config != old_config
    if moved and password is None:
        raise _err(422, "CREDENTIALS_REQUIRED", "Enter the password again when the server address or user name changes",
                   [{"field": "password", "message": "Required with a new server address or user name"}])
    if name is not None:
        new_name = _name(db, tenant_id, name, row.id)
        if new_name != row.name:
            row.name = new_name
            changed.append("name")
    conn = _live(db, row)
    if moved or password is not None:
        if conn is not None:
            calendars = _checked(new_config, password)                 # nothing is saved unless the new details work
            if moved:                                                  # another account: a new connection, so the sync writes its entries there
                db.delete(conn)
                db.flush()
                conn = _open(db, row, new_config, calendars, actor_id)
            else:
                conn.status, conn.last_error = "connected", None
        row.config, row.last_error = new_config, None
        if password is not None:
            _store_password(row, password)
            audit(db, row, "credentials_changed", actor_id)
        if moved:
            changed.append("config")
    if conn is not None:
        conn.account_name = row.name
    if enabled is not None and bool(enabled) != bool(row.enabled):
        row.enabled = bool(enabled)
        audit(db, row, "enabled" if row.enabled else "disabled", actor_id)
    if changed:
        audit(db, row, "updated", actor_id, {"fields": changed})
    _commit(db)
    return view(db, row)


def _diagnostics(row: CustomIntegration, password: str, source: str, failure: dict) -> dict:
    """What helps to tell a refused password from a wrong one having been sent. Never the password or the user name themselves."""
    out = {"password_source": source, "username_is_email": "@" in str(row.config.get("username") or ""), **(failure.get("upstream") or {})}
    if row.preset == "icloud":                              # Apple's app-specific passwords are four groups of four letters
        out["password_is_app_specific_format"] = bool(re.fullmatch(r"[a-z]{4}(-[a-z]{4}){3}", password))
    return out


def test(db: Session, actor_id, tenant_id, integration_id: UUID, *, secrets: dict | None = None) -> dict:
    row = _get(db, tenant_id, integration_id)
    _require_type(db, row.type)
    typed = _password_in(secrets)
    password = typed or _saved_password(row)
    diagnostics = None
    if password is None:
        calendars, failure = [], {"code": "CREDENTIALS_REQUIRED", "message": "Enter the app password", "retryable": False}
    else:
        calendars, failure = _try(row.config, password)
        if failure:
            diagnostics = _diagnostics(row, password, "request" if typed else "saved", failure)
    row.last_tested_at, row.last_error = _now(), None if failure is None else failure["message"][:500]
    audit(db, row, "tested", actor_id, {"ok": failure is None, **({"code": failure["code"]} if failure else {}), **(diagnostics or {})})
    db.commit()
    return {"ok": failure is None, "code": failure and failure["code"], "message": failure["message"] if failure else "Connected successfully",
            "retryable": bool(failure and failure["retryable"]), "calendars_found": len(calendars), "tested_at": row.last_tested_at,
            "diagnostics": diagnostics}


def _open(db: Session, row: CustomIntegration, config: dict, calendars: list[dict], actor_id) -> CalendarConnection:
    from app.services import calendar_sync

    before = calendar_sync.last_calendar(db, row.tenant_id, CALDAV)
    first, username = next((c for c in calendars if c["id"] == before), calendars[0]), config["username"]
    conn = CalendarConnection(tenant_id=row.tenant_id, provider=CALDAV, status="connected", account_name=row.name,
                              account_email=username if "@" in username else None, calendar_id=first["id"], calendar_name=first["name"][:255],
                              connected_by=actor_id, connected_at=_now())
    db.add(conn)
    db.flush()
    row.calendar_connection_id = conn.id
    return conn


def connect(db: Session, actor_id, tenant_id, integration_id: UUID, *, secrets: dict | None = None, replace_current: bool = False) -> dict:
    """Connect or reconnect. With another calendar connected, `replace_current` switches to this one (only after this one was checked)."""
    from app.services import calendar_sync

    row = _get(db, tenant_id, integration_id)
    _require_type(db, row.type)
    if not row.enabled:
        raise _err(409, "INTEGRATION_DISABLED", "Switch this integration on before connecting it")
    typed = _password_in(secrets)
    password = typed or _saved_password(row)
    if password is None:
        raise _err(422, "CREDENTIALS_REQUIRED", "Enter the app password", [{"field": "password", "message": "Required"}])
    existing = _connection(db, tenant_id)
    mine = _live(db, row)
    if existing is not None and mine is None and not replace_current:
        label = calendar_sync.label_of(db, existing)
        raise _err(409, "ALREADY_CONNECTED", f"{label} is connected. Disconnect it first, or send replace_current to switch")
    calendars = _checked(row.config, password)
    if mine is None:
        if existing is not None:
            calendar_sync.close_connection(db, existing, actor_id)
        _open(db, row, row.config, calendars, actor_id)
    else:
        chosen = next((c for c in calendars if c["id"] == mine.calendar_id), calendars[0])
        mine.status, mine.last_error, mine.calendar_id, mine.calendar_name = "connected", None, chosen["id"], chosen["name"][:255]
    if typed:
        _store_password(row, typed)
    row.last_error, row.last_tested_at = None, _now()
    audit(db, row, "connected", actor_id)
    _commit(db)
    return view(db, row)


def disconnect(db: Session, actor_id, tenant_id, integration_id: UUID) -> dict:
    """Stops syncing with it and wipes its password. Entries already in the calendar stay."""
    from app.services import calendar_sync

    row = _get(db, tenant_id, integration_id)
    conn = _live(db, row)
    if conn is not None:
        calendar_sync.close_connection(db, conn, actor_id)            # calls connection_closed below
    elif row.secrets:
        row.secrets = None
        audit(db, row, "disconnected", actor_id)
    else:
        raise _err(404, "NOT_CONNECTED", "This integration is not connected")
    db.commit()
    return view(db, row)


def delete(db: Session, actor_id, tenant_id, integration_id: UUID) -> dict:
    """Disconnects and archives. The record and its history are kept."""
    from app.services import calendar_sync

    row = _get(db, tenant_id, integration_id)
    conn = _live(db, row)
    if conn is not None:
        calendar_sync.close_connection(db, conn, actor_id)
    row.secrets, row.archived_at = None, _now()
    audit(db, row, "deleted", actor_id)
    db.commit()
    return {"integration_id": str(row.id), "deleted": True}


# ---------------------------------------------------------------- what the calendar sync asks for

def for_connection(db: Session, conn: CalendarConnection) -> CustomIntegration | None:
    return db.query(CustomIntegration).filter(CustomIntegration.tenant_id == conn.tenant_id, CustomIntegration.calendar_connection_id == conn.id).first()


def calendar_access(db: Session, conn: CalendarConnection) -> tuple[CalDavCalendar, Tokens]:
    row = for_connection(db, conn)
    password = _saved_password(row) if row is not None else None
    if password is None:
        raise ProviderAuthError("The calendar connection can no longer be read. Reconnect it")
    return _provider(row.config), Tokens(access_token=password)


def connection_closed(db: Session, conn: CalendarConnection, actor_id=None) -> None:
    """The calendar connection is being removed: forget the password. The caller commits."""
    row = for_connection(db, conn)
    if row is not None:
        row.secrets, row.calendar_connection_id = None, None
        audit(db, row, "disconnected", actor_id)
