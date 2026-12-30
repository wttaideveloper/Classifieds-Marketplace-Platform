"""One-way sync of confirmed appointments and scheduled sessions into the business's Google or Outlook calendar.

    connect      OAuth (Enterprise Admin): Google Calendar or Microsoft Outlook, one connected account per business. Tokens are encrypted
                 (meeting_crypto) and never returned. The admin then picks the calendar (default: the account's primary one).
    sync         whenever a booking, an Event or a Training changes, its entries (schedule_entries) are compared with what was last written
                 (calendar_sync_items) and created, updated or deleted. Repeating it is harmless: nothing is duplicated (Google: our own event
                 id; Outlook: transactionId). External changes never touch a booking (one way).
    failures     never touch the booking. The item is `failed` with the reason, retried by the finance job up to CALENDAR_SYNC_MAX_ATTEMPTS,
                 and the Enterprise Admins are told once ("Calendar synchronization failed for …. The booking remains confirmed").
                 An expired authorization marks the connection reconnect_needed and asks them to reconnect. An event deleted in the
                 external calendar is flagged missing_externally (never recreated silently, but still looked for); retry or resync recreates it.
    moving       choosing another calendar of the same account moves an entry there on its next write (CalendarSyncItem.calendar_id).
    disconnect   stops syncing. Bookings are untouched and the events already in the external calendar are left there.
    switching    an event id belongs to the provider that issued it: after Google -> Outlook (or back) the entry is created anew, never "updated".
    custom       a CalDAV calendar (Apple iCloud and others, app/services/custom_integrations.py) is the same connection with provider "caldav":
                 it counts as the business's one calendar and everything above applies to it.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.calendar_sync_model import CalendarConnection, CalendarSettings, CalendarSyncItem
from app.services import custom_integrations, meeting_crypto
from app.services.caldav_calendar import KEY as CALDAV
from app.services.calendar_providers import LABELS, CalendarEntry, NotFoundExternally, get_provider
from app.services.meeting_providers.base import ProviderAuthError, ProviderError, Tokens
from app.services.schedule_entries import Entry

logger = logging.getLogger(__name__)
_REFRESH_MARGIN = timedelta(seconds=90)


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _now() -> datetime:
    return datetime.utcnow()


def _uuid(value) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


# ---------------------------------------------------------------- connection

def connection(db: Session, tenant_id) -> CalendarConnection | None:
    return db.query(CalendarConnection).filter(CalendarConnection.tenant_id == tenant_id).first() if tenant_id else None


def label_of(db: Session, conn: CalendarConnection) -> str:
    if conn.provider == CALDAV:
        row = custom_integrations.for_connection(db, conn)
        return row.name if row is not None else "CalDAV calendar"
    return LABELS.get(conn.provider, conn.provider)


def _adapter(db: Session, conn: CalendarConnection):
    """The provider object for this connection. A custom calendar's carries the business's own server and user name."""
    return custom_integrations.calendar_access(db, conn)[0] if conn.provider == CALDAV else get_provider(conn.provider)


def calendar_settings(db: Session, tenant_id) -> CalendarSettings | None:
    return db.get(CalendarSettings, tenant_id) if tenant_id else None


def invitations_enabled(db: Session, tenant_id) -> bool:
    row = calendar_settings(db, tenant_id)
    return bool(row.customer_invitations) if row is not None and row.customer_invitations is not None else bool(settings.CALENDAR_INVITES_DEFAULT)


def _redirect_uri(key: str, request_base: str | None) -> str:
    base = (settings.CALENDAR_OAUTH_REDIRECT_BASE.strip() or settings.MEETING_OAUTH_REDIRECT_BASE.strip() or settings.PUBLIC_API_BASE_URL.strip()
            or (request_base or "")).rstrip("/")
    return f"{base}/api/v1/calendar-sync/oauth/callback/{key}"


def status(db: Session, tenant_id) -> dict:
    conn = connection(db, tenant_id)
    counts = {s: db.query(CalendarSyncItem).filter(CalendarSyncItem.tenant_id == tenant_id, CalendarSyncItem.status == s).count()
              for s in ("synced", "failed", "missing_externally")} if tenant_id else {}
    providers = [{"provider": key, "label": label, "available": get_provider(key).configured()} for key, label in LABELS.items()]
    own = custom_integrations.for_connection(db, conn) if conn is not None and conn.provider == CALDAV else None
    return {
        "connected": conn is not None, "provider": conn.provider if conn else None, "provider_label": label_of(db, conn) if conn else None,
        "integration_id": str(own.id) if own is not None else None,
        "status": conn.status if conn else "not_connected", "account_email": conn.account_email if conn else None, "account_name": conn.account_name if conn else None,
        "calendar_id": conn.calendar_id if conn else None, "calendar_name": conn.calendar_name if conn else None, "last_error": conn.last_error if conn else None,
        "connected_at": conn.connected_at if conn else None, "customer_invitations": invitations_enabled(db, tenant_id), "providers": providers,
        "synced": counts.get("synced", 0), "failed": counts.get("failed", 0), "missing_externally": counts.get("missing_externally", 0),
    }


def start_connect(db: Session, user: dict, tenant_id, key: str, request_base: str | None, return_origin: str | None = None) -> dict:
    if key not in LABELS:
        raise _err(404, "UNKNOWN_PROVIDER", "Choose google or microsoft")
    provider = get_provider(key)
    if not provider.configured():
        raise _err(409, "PROVIDER_NOT_SET_UP", f"{LABELS[key]} is not set up on this platform yet. Ask the platform team to add its app credentials")
    existing = connection(db, tenant_id)
    if existing is not None and existing.provider != key:
        raise _err(409, "ALREADY_CONNECTED", f"{label_of(db, existing)} is connected. Disconnect it before connecting another calendar")
    state = meeting_crypto.sign_state({"t": str(tenant_id), "u": str(user.get("id")), "p": f"calendar:{key}", "n": uuid4().hex[:12],
                                       **({"r": return_origin} if return_origin else {})})
    return {"provider": key, "authorization_url": provider.authorize_url(state, _redirect_uri(key, request_base)), "expires_in_seconds": meeting_crypto.STATE_LIFETIME_SECONDS}


def finish_connect(db: Session, key: str, code: str | None, state: str | None, error: str | None, request_base: str | None) -> dict:
    data = meeting_crypto.read_state(state)
    if not data or data.get("p") != f"calendar:{key}":
        return {"ok": False, "provider": key, "reason": "invalid_state"}
    tenant_id, user_id = _uuid(data.get("t")), _uuid(data.get("u"))
    if error or not code:
        return {"ok": False, "provider": key, "reason": "denied" if error == "access_denied" else (error or "no_code")}
    try:
        tokens, account = get_provider(key).exchange_code(code, _redirect_uri(key, request_base))
    except ProviderError as exc:
        return {"ok": False, "provider": key, "reason": exc.code}
    except Exception:
        logger.exception("calendar provider %s code exchange failed", key)
        return {"ok": False, "provider": key, "reason": "provider_error"}
    needed = getattr(get_provider(key), "required_scopes", ())
    granted = set((tokens.scope or "").split())
    if granted and "https://www.googleapis.com/auth/calendar" not in granted and not set(needed) <= granted:
        return {"ok": False, "provider": key, "reason": "missing_permissions"}
    conn = connection(db, tenant_id)
    if conn is not None and conn.provider != key:
        return {"ok": False, "provider": key, "reason": "already_connected"}
    conn = conn or CalendarConnection(tenant_id=tenant_id, provider=key)
    if conn.account_email and conn.account_email != account.email:
        conn.calendar_id = conn.calendar_name = None                   # another account: its calendars differ
    conn.status, conn.last_error = "connected", None
    conn.account_email, conn.account_name = account.email, account.name
    conn.access_token, conn.refresh_token = meeting_crypto.encrypt(tokens.access_token), meeting_crypto.encrypt(tokens.refresh_token)
    conn.token_expires_at, conn.scope, conn.connected_by, conn.connected_at = tokens.expires_at, tokens.scope, user_id, _now()
    db.add(conn)
    db.commit()
    before = None if conn.calendar_id else last_calendar(db, tenant_id, key)
    if before:
        try:
            match = next((c for c in get_provider(key).list_calendars(tokens) if c["id"] == before), None)
        except ProviderError:
            match = None                                                # the primary calendar is used; it can be chosen again
        if match:
            conn.calendar_id, conn.calendar_name = match["id"], match["name"]
            db.commit()
    return {"ok": True, "provider": key, "reason": None}


def last_calendar(db: Session, tenant_id, provider: str) -> str | None:
    """The calendar this business's entries were last written to: picked again when the account is reconnected."""
    row = (db.query(CalendarSyncItem.calendar_id).filter(CalendarSyncItem.tenant_id == tenant_id, CalendarSyncItem.provider == provider,
                                                        CalendarSyncItem.calendar_id.isnot(None), CalendarSyncItem.calendar_id != "")
           .order_by(CalendarSyncItem.synced_at.desc()).first())
    return row[0] if row else None


def close_connection(db: Session, conn: CalendarConnection, actor_id=None) -> None:
    """Removes the connection (the caller commits). Entries still waiting to be written are closed."""
    tenant_id = conn.tenant_id
    db.query(CalendarSyncItem).filter(CalendarSyncItem.tenant_id == tenant_id, CalendarSyncItem.status.in_(("pending", "failed"))).update(
        {CalendarSyncItem.status: "removed", CalendarSyncItem.last_error: "The calendar was disconnected"}, synchronize_session=False)
    if conn.provider == CALDAV:
        custom_integrations.connection_closed(db, conn, actor_id)
    db.delete(conn)
    db.flush()                                       # one connection per business: gone before another is added


def disconnect(db: Session, tenant_id, actor_id=None) -> dict:
    """Stops syncing. Nothing is deleted in the external calendar and no booking changes."""
    conn = connection(db, tenant_id)
    if conn is None:
        raise _err(404, "NOT_CONNECTED", "No calendar is connected")
    close_connection(db, conn, actor_id)
    db.commit()
    return status(db, tenant_id)


def _usable_tokens(db: Session, conn: CalendarConnection) -> Tokens:
    if conn.provider == CALDAV:
        return custom_integrations.calendar_access(db, conn)[1]
    access, refresh = meeting_crypto.decrypt(conn.access_token), meeting_crypto.decrypt(conn.refresh_token)
    if not access:
        raise ProviderAuthError("The calendar connection can no longer be read. Reconnect it")
    tokens = Tokens(access, refresh, conn.token_expires_at, conn.scope)
    if conn.token_expires_at and conn.token_expires_at - _REFRESH_MARGIN <= _now():
        if not refresh:
            raise ProviderAuthError("The calendar connection expired. Reconnect it")
        tokens = get_provider(conn.provider).refresh(refresh)
        conn.access_token, conn.refresh_token = meeting_crypto.encrypt(tokens.access_token), meeting_crypto.encrypt(tokens.refresh_token or refresh)
        conn.token_expires_at = tokens.expires_at
        db.commit()
    return tokens


def _reconnect_needed(db: Session, conn: CalendarConnection, message: str) -> None:
    first = conn.status != "reconnect_needed"
    conn.status, conn.last_error = "reconnect_needed", message[:500]
    own = custom_integrations.for_connection(db, conn) if conn.provider == CALDAV else None
    if first and own is not None:
        custom_integrations.audit(db, own, "reconnect_needed")
    db.commit()
    if first:
        _notify_admins(conn.tenant_id, "calendar_reconnect_needed", "Reconnect your calendar",
                       f"Reconnect your {own.name if own is not None else LABELS.get(conn.provider, 'calendar')} to continue synchronization. Bookings continue, but calendar synchronization is paused.",
                       {"entity_type": "calendar_connection", "provider": conn.provider}, key=f"calendar_reconnect_needed:{conn.id}:{conn.updated_at:%Y%m%d%H}")


def calendars(db: Session, tenant_id) -> list[dict]:
    conn = connection(db, tenant_id)
    if conn is None:
        raise _err(404, "NOT_CONNECTED", "Connect a calendar first")
    try:
        items = _adapter(db, conn).list_calendars(_usable_tokens(db, conn))
    except ProviderAuthError as exc:
        _reconnect_needed(db, conn, exc.message)
        raise _err(409, "RECONNECT_NEEDED", "Reconnect your calendar")
    except ProviderError as exc:
        raise _err(502, "PROVIDER_ERROR", exc.message)
    return [{**c, "selected": (conn.calendar_id or None) == c["id"] or (not conn.calendar_id and c["primary"])} for c in items]


def save_settings(db: Session, user: dict, tenant_id, fields: set, calendar_id: str | None, customer_invitations: bool | None) -> dict:
    if "calendar_id" in fields:
        conn = connection(db, tenant_id)
        if conn is None:
            raise _err(404, "NOT_CONNECTED", "Connect a calendar before choosing one")
        db.query(CalendarSyncItem).filter(CalendarSyncItem.tenant_id == tenant_id, CalendarSyncItem.connection_id == conn.id,
                                          CalendarSyncItem.calendar_id.is_(None)).update(                 # written before this was recorded
            {CalendarSyncItem.calendar_id: _calendar_key(conn)}, synchronize_session=False)
        if calendar_id:
            match = next((c for c in calendars(db, tenant_id) if c["id"] == calendar_id), None)
            if match is None:
                raise _err(422, "UNKNOWN_CALENDAR", "That calendar is not in the connected account (or cannot be written to)")
            conn.calendar_id, conn.calendar_name = match["id"], match["name"]
        elif conn.provider == CALDAV:                       # there is no "primary" in CalDAV: the first writable calendar is kept by name
            first = calendars(db, tenant_id)[0]
            conn.calendar_id, conn.calendar_name = first["id"], first["name"]
        else:
            conn.calendar_id = conn.calendar_name = None
    if "customer_invitations" in fields:
        row = calendar_settings(db, tenant_id) or CalendarSettings(tenant_id=tenant_id)
        row.customer_invitations, row.updated_by = customer_invitations, _uuid(user.get("id"))
        db.add(row)
    db.commit()
    return status(db, tenant_id)


# ---------------------------------------------------------------- the sync itself

def _meeting_host(db: Session, conn: CalendarConnection, entry: Entry, row: CalendarSyncItem) -> str | None:
    """The Google Meet event that already stands for this entry in the very calendar being written, or None.

    Google Meet works by putting an event into the connected account's primary calendar. When calendar sync writes to that same calendar, a second
    event would show beside it, so the sync takes that one over instead. Another account, or another calendar, keeps its own entry."""
    from app.models.meeting_model import MeetingConnection, MeetingLink

    account = (conn.account_email or "").strip().lower()
    if conn.provider != "google" or entry.meeting_ref is None or not account or (conn.calendar_id or "primary").strip().lower() not in ("primary", account):
        return None
    kind, resource_id, scope = entry.meeting_ref
    link = db.query(MeetingLink).filter(MeetingLink.resource_type == kind, MeetingLink.resource_id == resource_id, MeetingLink.scope == scope,
                                        MeetingLink.provider == "google_meet", MeetingLink.status == "created").first()
    if link is None or not link.external_id:
        return None
    if row.meeting_hosted and row.external_id == link.external_id and row.connection_id == conn.id:
        return link.external_id                                    # already ours, even if the meeting account was disconnected since
    meet = db.get(MeetingConnection, link.connection_id) if link.connection_id else None
    return link.external_id if meet is not None and (meet.account_email or "").strip().lower() == account else None

def _item(db: Session, tenant_id, entry: Entry, create: bool = True) -> CalendarSyncItem | None:
    def find():
        return db.query(CalendarSyncItem).filter(CalendarSyncItem.tenant_id == tenant_id, CalendarSyncItem.resource_type == entry.resource_type,
                                                 CalendarSyncItem.resource_id == entry.resource_id, CalendarSyncItem.scope == entry.scope).first()

    row = find()
    if row is None and create:
        row = CalendarSyncItem(tenant_id=tenant_id, resource_type=entry.resource_type, resource_id=entry.resource_id, scope=entry.scope, status="pending", attempts=0)
        db.add(row)
        try:
            db.commit()
        except IntegrityError:                  # another worker added it at the same moment: use that one
            db.rollback()
            row = find()
    return row


def _calendar_key(conn: CalendarConnection) -> str:
    """The calendar entries are written to now; "" is the account's primary / default calendar."""
    chosen = conn.calendar_id or ""
    if conn.provider == "google" and chosen.strip().lower() in ("primary", (conn.account_email or "").strip().lower()):
        return ""
    return chosen


def _written_to(conn: CalendarConnection, row: CalendarSyncItem) -> str | None:
    """The calendar that holds the entry: where it was written, or the chosen one when that was not recorded."""
    return conn.calendar_id if row.calendar_id is None else row.calendar_id or None


def _write_existing(provider, tokens, conn: CalendarConnection, row: CalendarSyncItem, body: CalendarEntry, *, restore: bool) -> bool:
    """Update the entry already written. An entry that is not where expected is looked for before anyone concludes it is gone.
    True: updated. False: it was in another calendar and has been removed there, so it must be written into the chosen one."""
    try:
        row.external_id = provider.update(tokens, conn.calendar_id, row.external_id, body, restore=restore) or row.external_id
        return True
    except NotFoundExternally:
        locate = getattr(provider, "locate", None)
        found = None if locate is None or row.meeting_hosted else locate(tokens, conn.calendar_id, row.external_id)
        if not found:
            raise
    calendar, external_id = found
    if calendar.rstrip("/") == (conn.calendar_id or "").rstrip("/"):
        row.external_id = provider.update(tokens, conn.calendar_id, external_id, body, restore=restore) or external_id
        return True
    provider.delete(tokens, calendar, external_id)
    return False


def apply(db: Session, entries: list[Entry], *, force: bool = False, recreate: bool = False) -> dict:
    """Bring the external calendar in line with `entries` (all of one business). Never raises for a provider problem."""
    done = {"created": 0, "updated": 0, "removed": 0, "failed": 0, "skipped": 0}
    if not entries:
        return done
    tenant = entries[0].tenant_id
    conn = connection(db, tenant)
    if conn is None or conn.status != "connected":
        done["skipped"] = len(entries)
        return done
    paused = False                                          # the business switched its own integration off: update and remove, add nothing
    if conn.provider == CALDAV:
        own = custom_integrations.for_connection(db, conn)
        paused = own is not None and not own.enabled
    try:
        provider = _adapter(db, conn)
        tokens = _usable_tokens(db, conn)
    except ProviderAuthError as exc:
        _reconnect_needed(db, conn, exc.message)
        done["skipped"] = len(entries)
        return done
    for entry in entries:
        row = _item(db, tenant, entry, create=entry.active and not paused)
        if row is None or (paused and (not row.external_id or (entry.active and row.status == "removed"))):
            done["skipped"] += int(paused)
            continue
        # An entry flagged missing_externally is still looked for and updated: the flag may be out of date. It is only created anew on request.
        fp = entry.fingerprint("merchant")
        moved = row.connection_id is not None and row.connection_id != conn.id      # written through an earlier connection (perhaps another account)
        if row.external_id and row.provider and row.provider != conn.provider:
            # Issued by the other provider: it names nothing here, so it is never sent. The entry is created anew; the old event stays where it is.
            row.external_id, row.meeting_hosted = None, False
        host = _meeting_host(db, conn, entry, row) if entry.active else None
        rehost = entry.active and (bool(row.meeting_hosted) != bool(host) or bool(host and row.external_id != host))
        if not force and not moved and not rehost and row.fingerprint == fp and row.status in ("synced", "removed"):
            continue
        body = CalendarEntry(key=entry.key, title=entry.title[:250], start_utc=entry.start_utc, end_utc=entry.end_utc, description=entry.merchant_description,
                             location=entry.merchant_location or entry.location, generation=f"{row.synced_at:%Y%m%d%H%M%S}" if row.synced_at else None)
        try:
            if not entry.active:
                if row.meeting_hosted:                                  # the Meet event is the meeting service's to delete
                    row.external_id, row.meeting_hosted = None, False
                elif row.external_id and row.status != "removed":
                    try:
                        provider.delete(tokens, _written_to(conn, row), row.external_id)
                        done["removed"] += 1
                    except ProviderError:
                        if not moved:                           # another account may no longer reach the old calendar
                            raise
                row.status = "removed"
            else:
                if row.meeting_hosted and row.external_id != host:       # that meeting was removed or replaced, or another calendar was chosen
                    row.external_id, row.meeting_hosted, row.status = None, False, "pending"
                if host and (row.external_id != host or not row.meeting_hosted):
                    if row.external_id and row.external_id != host and row.status != "removed":
                        provider.delete(tokens, _written_to(conn, row), row.external_id)    # the second, linkless entry written earlier
                        done["removed"] += 1
                    row.external_id, row.meeting_hosted, row.status = host, True, "pending"
                written = False
                if (row.external_id and row.status != "removed" and not row.meeting_hosted and row.calendar_id is not None
                        and row.calendar_id != _calendar_key(conn)):
                    # another calendar was chosen since: the entry moves, so it is not left behind as a second copy
                    try:
                        provider.delete(tokens, row.calendar_id or None, row.external_id)
                    except ProviderError:
                        if not moved:                           # another account may no longer reach the old calendar
                            raise
                    row.external_id = None
                if row.external_id and row.status != "removed":
                    try:
                        written = _write_existing(provider, tokens, conn, row, body, restore=recreate or moved)
                        done["updated"] += int(written)
                    except NotFoundExternally:
                        if not (moved or recreate):
                            raise                                       # deleted in their calendar: flagged below
                    except ProviderError as exc:
                        if exc.code != "invalid_id":                    # an id this calendar never issued (left by a provider switch): create
                            raise
                if not written:                                         # new, removed by us earlier, or not in the newly connected account
                    row.external_id, row.meeting_hosted = None, False   # kept empty if the create fails, so the next attempt creates too
                    row.external_id = provider.create(tokens, conn.calendar_id, body)
                    done["created"] += 1
                row.status = "synced"
                row.calendar_id = "" if row.meeting_hosted else _calendar_key(conn)
            row.fingerprint, row.attempts, row.last_error, row.synced_at = fp, 0, None, _now()
            row.connection_id, row.provider, row.title, row.starts_at = conn.id, conn.provider, entry.title[:255], entry.start_utc
            db.commit()
        except NotFoundExternally:
            already = row.status == "missing_externally"
            row.status, row.last_error, row.title, row.starts_at = "missing_externally", "Deleted from the connected calendar", entry.title[:255], entry.start_utc
            db.commit()
            if already:
                continue
            _notify_admins(tenant, "calendar_event_missing", "Calendar event deleted externally",
                           f"The calendar event for {entry.label} was deleted from your calendar. The booking is unchanged. Recreate it from the calendar sync page if needed.",
                           {"entity_type": "calendar_sync_item", "item_id": str(row.id), "resource_type": entry.resource_type, "resource_id": str(entry.resource_id)},
                           key=f"calendar_event_missing:{row.id}")
        except ProviderAuthError as exc:
            _reconnect_needed(db, conn, exc.message)
            done["skipped"] += 1
            return done
        except ProviderError as exc:
            first = row.status != "failed"
            row.status, row.attempts, row.last_error = "failed", (row.attempts or 0) + 1, exc.message[:500]
            row.title, row.starts_at, row.connection_id, row.provider = entry.title[:255], entry.start_utc, conn.id, conn.provider
            db.commit()
            done["failed"] += 1
            if first or row.attempts >= settings.CALENDAR_SYNC_MAX_ATTEMPTS:
                _notify_admins(tenant, "calendar_sync_failed", "Calendar synchronization failed",
                               f"Calendar synchronization failed for {entry.label}. The booking remains confirmed. Please review the integration.",
                               {"entity_type": "calendar_sync_item", "item_id": str(row.id), "resource_type": entry.resource_type, "resource_id": str(entry.resource_id),
                                "error": exc.code}, key=f"calendar_sync_failed:{row.id}:{row.attempts >= settings.CALENDAR_SYNC_MAX_ATTEMPTS}")
    return done


def entries_for(db: Session, resource_type: str, resource_id) -> list[Entry]:
    """The current entries of a booking / event / training (and of any group slot a booking left)."""
    from app.services import schedule_entries as se

    if resource_type == "service_booking":
        from app.models.service_booking_model import ServiceBooking

        booking = db.get(ServiceBooking, resource_id)
        if booking is None:
            return []
        out = [se.booking_sync_entry(db, booking)]
        out += _stale_slots(db, booking, out[0])
        return out
    if resource_type == "event":
        from app.models.event_model import Event

        event = db.get(Event, resource_id)
        return _with_removed(db, event and se.event_entries(db, event), "event", resource_id) if event is not None else []
    if resource_type == "training":
        from app.models.training_model import Training

        training = db.get(Training, resource_id)
        return se.training_entries(db, training) if training is not None else []

    return []


def _with_removed(db: Session, entries: list[Entry], kind: str, event_id) -> list[Entry]:
    """Sessions deleted from an event, or the event switching between one entry and sessions: their old items are removed."""
    if not entries:
        return entries
    tenant = entries[0].tenant_id
    wanted = {(e.resource_type, e.scope) for e in entries}
    for row in db.query(CalendarSyncItem).filter(CalendarSyncItem.tenant_id == tenant, CalendarSyncItem.resource_id == event_id,
                                                 CalendarSyncItem.resource_type.in_(("event", "event_session")), CalendarSyncItem.status != "removed").all():
        if (row.resource_type, row.scope) not in wanted:
            entries.append(Entry(resource_type=row.resource_type, resource_id=row.resource_id, scope=row.scope, tenant_id=tenant, title=row.title or "Event",
                                 start_utc=row.starts_at or _now(), end_utc=(row.starts_at or _now()) + timedelta(hours=1), active=False, uid="", label=row.title or "Event"))
    return entries


def _stale_slots(db: Session, booking, current: Entry) -> list[Entry]:
    """A group booking that moved or was cancelled: any slot of the Service left with nobody active is removed."""
    from app.models.service_booking_model import ServiceBooking
    from app.services import schedule_entries as se

    if current.resource_type != "service_slot":
        return []
    out = []
    for row in db.query(CalendarSyncItem).filter(CalendarSyncItem.tenant_id == current.tenant_id, CalendarSyncItem.resource_type == "service_slot",
                                                 CalendarSyncItem.resource_id == current.resource_id, CalendarSyncItem.scope != current.scope,
                                                 CalendarSyncItem.status != "removed").all():
        try:
            when = datetime.fromisoformat(row.scope)
        except ValueError:
            continue
        other = db.query(ServiceBooking).filter(ServiceBooking.service_id == current.resource_id, ServiceBooking.starts_at == when).first()
        if other is not None:
            out.append(se.booking_sync_entry(db, other))
        else:                                                       # the only booking moved away: nothing is left at that time
            out.append(Entry(resource_type="service_slot", resource_id=row.resource_id, scope=row.scope, tenant_id=current.tenant_id,
                             title=row.title or current.title, start_utc=when, end_utc=when + (current.end_utc - current.start_utc), active=False,
                             uid="", label=row.title or current.label))
    return out


_LOCKS = [threading.RLock() for _ in range(64)]


def sync(db: Session, resource_type: str, resource_id, *, force: bool = False, recreate: bool = False,
         window: tuple[datetime, datetime] | None = None) -> dict:
    """`window`: (from, until) limits the scheduled entries written; removals are never held back."""
    with _LOCKS[hash((resource_type, str(resource_id))) % len(_LOCKS)]:
        entries = entries_for(db, resource_type, resource_id)
        if window is not None:
            entries = [e for e in entries if not e.active or (e.end_utc >= window[0] and e.start_utc < window[1])]
        return apply(db, entries, force=force, recreate=recreate)


def retry_item(db: Session, tenant_id, item_id: UUID) -> dict:
    row = db.get(CalendarSyncItem, item_id)
    if row is None or row.tenant_id != tenant_id:
        raise _err(404, "ITEM_NOT_FOUND", "Sync item not found")
    owner = {"service_booking": "service_booking", "event": "event", "event_session": "event", "training_session": "training", "training_lesson": "training",
             "service_slot": "service_slot"}[row.resource_type]
    if row.resource_type == "training_lesson":
        result = sync(db, "training", row.resource_id, force=True, recreate=True)
    elif owner == "training":
        from app.models.training_model import TrainingLiveSession

        live = db.get(TrainingLiveSession, row.resource_id)
        result = sync(db, "training", live.training_id, force=True, recreate=True) if live is not None else {}
    elif owner == "service_slot":
        from app.models.service_booking_model import ServiceBooking

        any_booking = db.query(ServiceBooking).filter(ServiceBooking.service_id == row.resource_id, ServiceBooking.starts_at == datetime.fromisoformat(row.scope)).first()
        result = sync(db, "service_booking", any_booking.id, force=True, recreate=True) if any_booking is not None else {}
    else:
        result = sync(db, owner, row.resource_id, force=True, recreate=True)
    db.refresh(row)
    return {"item": item_view(row), "result": result}


def resync_upcoming(db: Session, tenant_id, days: int = 60) -> dict:
    """After connecting (or reconnecting): write every upcoming confirmed appointment and scheduled session of the business."""
    from app.models.enterprise_model import Enterprise
    from app.models.event_model import Event
    from app.models.service_booking_model import ServiceBooking
    from app.models.training_model import Training, TrainingLiveSession
    from sqlalchemy import or_

    now, until = _now(), _now() + timedelta(days=days)
    totals = {"created": 0, "updated": 0, "removed": 0, "failed": 0, "skipped": 0}
    ents = [e for (e,) in db.query(Enterprise.id).filter(Enterprise.tenant_id == tenant_id).all()]

    def add(result):
        for k in totals:
            totals[k] += result.get(k, 0)

    # A resync is asked for by hand: every entry is written again even when it looks up to date, and one that has disappeared is put back
    # (an entry can read "synced" here while the external calendar no longer shows it).
    def rewrite(kind, resource_id):
        add(sync(db, kind, resource_id, force=True, recreate=True, window=(now, until)))      # nothing already over is written

    for (bid,) in db.query(ServiceBooking.id).filter(ServiceBooking.tenant_id == tenant_id, ServiceBooking.starts_at >= now, ServiceBooking.starts_at < until,
                                                     ServiceBooking.status.in_(("confirmed", "in_progress", "cancellation_requested"))).all():
        rewrite("service_booking", bid)
    for (eid,) in db.query(Event.id).filter(or_(Event.tenant_id == tenant_id, Event.enterprise_id.in_(ents or [UUID(int=0)])), Event.status == "published",
                                             Event.is_deleted.is_(False), Event.start_date < until).all():
        rewrite("event", eid)
    from app.services import training_live_lessons

    standalone = {tid for (tid,) in db.query(TrainingLiveSession.training_id).filter(TrainingLiveSession.scheduled_at >= now - timedelta(days=1)).distinct().all()}
    for training in db.query(Training).filter(or_(Training.tenant_id == tenant_id, Training.enterprise_id.in_(ents or [UUID(int=0)])), Training.status == "published",
                                              Training.is_deleted.is_(False)).all():
        dated = training_live_lessons.lessons(training) + training_live_lessons.venue_lessons(training)
        if training.id in standalone or any(lesson.end_utc >= now for lesson in dated):
            rewrite("training", training.id)
    return totals


def retry_failed(db: Session) -> dict:
    """The finance job: failed items are synced again (up to CALENDAR_SYNC_MAX_ATTEMPTS)."""
    done = {"retried": 0}
    rows = (db.query(CalendarSyncItem).filter(CalendarSyncItem.status == "failed", CalendarSyncItem.attempts < settings.CALENDAR_SYNC_MAX_ATTEMPTS,
                                              CalendarSyncItem.updated_at < _now() - timedelta(minutes=5)).order_by(CalendarSyncItem.updated_at).limit(50).all())
    for row in rows:
        try:
            retry_item(db, row.tenant_id, row.id)
            done["retried"] += 1
        except Exception:
            db.rollback()
            logger.exception("calendar sync retry of %s failed", row.id)
    return done


def item_view(row: CalendarSyncItem) -> dict:
    return {"id": str(row.id), "resource_type": row.resource_type, "resource_id": str(row.resource_id), "scope": row.scope or None, "title": row.title,
            "starts_at": row.starts_at, "provider": row.provider, "external_id": row.external_id, "status": row.status, "attempts": row.attempts,
            "last_error": row.last_error, "synced_at": row.synced_at, "updated_at": row.updated_at}


def items(db: Session, tenant_id, *, status: str | None, page: int, page_size: int) -> dict:
    query = db.query(CalendarSyncItem).filter(CalendarSyncItem.tenant_id == tenant_id)
    if status:
        query = query.filter(CalendarSyncItem.status == status)
    total = query.count()
    rows = query.order_by(CalendarSyncItem.updated_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [item_view(r) for r in rows], "total": total, "page": page, "page_size": page_size}


def platform_overview(db: Session) -> dict:
    """Super Admin monitoring: connections and integration exceptions per business."""
    from sqlalchemy import func

    conns = db.query(CalendarConnection).all()
    failed = dict(db.query(CalendarSyncItem.tenant_id, func.count(CalendarSyncItem.id)).filter(CalendarSyncItem.status == "failed").group_by(CalendarSyncItem.tenant_id).all())
    missing = dict(db.query(CalendarSyncItem.tenant_id, func.count(CalendarSyncItem.id)).filter(CalendarSyncItem.status == "missing_externally")
                   .group_by(CalendarSyncItem.tenant_id).all())
    tenants = {c.tenant_id for c in conns} | set(failed) | set(missing)
    by = {c.tenant_id: c for c in conns}
    rows = [{"tenant_id": str(t), "provider": by[t].provider if t in by else None, "status": by[t].status if t in by else "not_connected",
             "failed": int(failed.get(t, 0)), "missing_externally": int(missing.get(t, 0))} for t in tenants]
    return {"connections": len(conns), "reconnect_needed": sum(1 for c in conns if c.status == "reconnect_needed"),
            "failed_items": sum(r["failed"] for r in rows), "businesses": sorted(rows, key=lambda r: (-r["failed"], r["tenant_id"]))}


# ---------------------------------------------------------------- notifications (best effort)

def _notify_admins(tenant_id, category: str, title: str, message: str, metadata: dict, *, key: str) -> None:
    from app.services import payment_notifications

    def deliver():
        from app.db.database import SessionLocal

        with SessionLocal() as db:
            admins = payment_notifications._merchant_admins(db, tenant_id)
            payment_notifications._deliver(db, recipients=admins, category=category, title=title, message=message,
                                           metadata={**metadata, "tenant_id": str(tenant_id)}, dedupe_key=key, tenant_id=tenant_id)

    try:
        payment_notifications._dispatch(deliver)
    except Exception:
        logger.exception("calendar notification %s failed", category)
