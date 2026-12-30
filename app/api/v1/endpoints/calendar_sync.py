"""Merchant calendar sync (Google Calendar / Microsoft Outlook) and customer calendar invitations. See docs/calendar-sync-and-invitations.md."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.calendar_sync_schema import (
    CalendarChoice, CalendarConnectResponse, CalendarInviteList, CalendarPlatformOverview, CalendarProviderKey, CalendarResyncResult, CalendarSyncItemList,
    CalendarSyncRetryResult, CalendarSyncSettingsUpdate, CalendarSyncStatus,
)
from app.services import calendar_invites, calendar_sync, oauth_return
from app.services import service_booking_service as bookings

router = APIRouter(tags=["Calendar Sync"])


def _tenant(request: Request, db: Session, user: dict, *, write: bool, tenant_id: UUID | None = None) -> UUID:
    """The Enterprise Admin's business. A Super Admin may read any business (`tenant_id`) but not change it. Providers and customers: 403."""
    actor = bookings.actor_from(db, user, extract_access_token(request))
    if actor.role == "admin":
        return actor.tenant_id
    if actor.role == "super_admin" and not write:
        if tenant_id is None:
            raise HTTPException(status_code=422, detail="tenant_id is required")
        return tenant_id
    raise HTTPException(status_code=403, detail="Only the Enterprise Admin manages the business calendar" if actor.role != "super_admin" else "Super Admin is read only")


@router.get("/status", response_model=CalendarSyncStatus, summary="The business calendar connection and sync health",
            description="Enterprise Admin (a Super Admin may read with `tenant_id`). Which calendar is connected, whether it needs reconnecting, the chosen "
                        "calendar, whether customers get invitations, which providers the platform offers, and how many entries failed or were deleted externally.")
def calendar_status(request: Request, tenant_id: UUID | None = Query(None, description="Super Admin only"), db: Session = Depends(get_db),
                    user: dict = Depends(get_current_user)):
    return calendar_sync.status(db, _tenant(request, db, user, write=False, tenant_id=tenant_id))


@router.post("/connect/{provider}", response_model=CalendarConnectResponse, summary="Start connecting Google Calendar or Microsoft Outlook (OAuth)",
             description="Enterprise Admin. Returns the provider's sign-in address. After the admin allows access the provider redirects to "
                         "/api/v1/calendar-sync/oauth/callback/{provider}, which stores the connection (tokens encrypted, never returned) and sends the admin to "
                         "{FRONTEND_URL}{CALENDAR_OAUTH_RETURN_PATH} (default /admin/settings?tab=calendar) with &calendar_provider=…&calendar_connected=true|false[&reason=…]; "
                         "when started from another allowlisted frontend (Origin header, or `return_origin`), back to that one. One calendar account per business: "
                         "409 ALREADY_CONNECTED when the other provider is connected; 409 PROVIDER_NOT_SET_UP until the platform adds the app credentials.")
def connect_calendar(request: Request, provider: CalendarProviderKey = Path(...),
                     return_origin: str | None = Query(None, description="Frontend to return to; must be allowlisted. Default: the request's Origin if allowlisted."),
                     db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    origin = oauth_return.choose(request.headers.get("origin"), return_origin)
    return calendar_sync.start_connect(db, user, _tenant(request, db, user, write=True), provider, str(request.base_url), origin)


@router.get("/oauth/callback/{provider}", include_in_schema=False)
def calendar_oauth_callback(request: Request, provider: CalendarProviderKey = Path(...), code: str | None = Query(None), state: str | None = Query(None),
                            error: str | None = Query(None), db: Session = Depends(get_db)):
    result = calendar_sync.finish_connect(db, provider, code, state, error, str(request.base_url))
    query = {"calendar_provider": provider, "calendar_connected": "true" if result["ok"] else "false"}
    if not result["ok"]:
        query["reason"] = result["reason"] or "failed"
    return RedirectResponse(oauth_return.redirect_url(state, settings.CALENDAR_OAUTH_RETURN_PATH, query), status_code=302)


@router.get("/calendars", response_model=list[CalendarChoice], summary="The calendars of the connected account (choose one)",
            description="Enterprise Admin. Only calendars the account can write to. 409 RECONNECT_NEEDED when the authorization expired.")
def list_calendars(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return calendar_sync.calendars(db, _tenant(request, db, user, write=True))


@router.put("/settings", response_model=CalendarSyncStatus, summary="Choose the calendar, or switch customer invitations on / off",
            description="Enterprise Admin. Send only what you change. `calendar_id` from GET /calendar-sync/calendars (null = primary). New and changed entries "
                        "go to the chosen calendar; an existing entry moves there on its next change, or run POST /calendar-sync/resync to move the upcoming ones now.")
def save_calendar_settings(payload: CalendarSyncSettingsUpdate, request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return calendar_sync.save_settings(db, user, _tenant(request, db, user, write=True), payload.model_fields_set, payload.calendar_id, payload.customer_invitations)


@router.delete("/connection", response_model=CalendarSyncStatus, summary="Disconnect the calendar",
               description="Enterprise Admin. Synchronization stops. Platform bookings are not cancelled and the events already in the external calendar are "
                           "not deleted.")
def disconnect_calendar(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    tenant_id = _tenant(request, db, user, write=True)
    return calendar_sync.disconnect(db, tenant_id, bookings.actor_from(db, user, extract_access_token(request)).id)


@router.post("/resync", response_model=CalendarResyncResult, summary="Write every upcoming appointment and session to the calendar now",
             description="Enterprise Admin. After connecting, choosing another calendar or reconnecting: the next `days` (default 60) of confirmed appointments, "
                         "published event sessions and training live sessions (nothing already over). Safe to repeat: existing entries are updated.")
def resync_calendar(request: Request, days: int = Query(60, ge=1, le=366), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return calendar_sync.resync_upcoming(db, _tenant(request, db, user, write=True), days)


@router.get("/items", response_model=CalendarSyncItemList, summary="The calendar integration log",
            description="Every appointment / session written to the external calendar, with its external id, status (synced, failed, missing_externally, "
                        "removed), attempts and the last error. `status=failed` is what needs attention.")
def calendar_items(request: Request, status: str | None = Query(None, description="pending | synced | failed | removed | missing_externally"),
                   tenant_id: UUID | None = Query(None, description="Super Admin only"), page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                   db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return calendar_sync.items(db, _tenant(request, db, user, write=False, tenant_id=tenant_id), status=status, page=page, page_size=page_size)


@router.post("/items/{item_id}/retry", response_model=CalendarSyncRetryResult, summary="Sync one entry again (also recreates one deleted externally)",
             description="Enterprise Admin. The booking or session is written again as it is now. An entry deleted in the external calendar is recreated.")
def retry_calendar_item(request: Request, item_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return calendar_sync.retry_item(db, _tenant(request, db, user, write=True), item_id)


@router.get("/invites", response_model=CalendarInviteList, summary="Customer calendar invitations sent (and failed)",
            description="Each invitation e-mail: REQUEST (new or changed) or CANCEL, its SEQUENCE, sent / failed and why. Failed ones are retried automatically.")
def calendar_invite_log(request: Request, status: str | None = Query(None, description="sent | failed"), tenant_id: UUID | None = Query(None, description="Super Admin only"),
                        page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return calendar_invites.log(db, _tenant(request, db, user, write=False, tenant_id=tenant_id), status=status, page=page, page_size=page_size)


@router.get("/admin/overview", response_model=CalendarPlatformOverview, summary="Calendar integrations of every business (Super Admin)",
            description="Connections, those needing reconnection, and failed / externally deleted entries per business, worst first.")
def calendar_platform_overview(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    actor = bookings.actor_from(db, user, extract_access_token(request))
    if actor.role != "super_admin":
        raise HTTPException(status_code=403, detail="Super Admin only")
    return calendar_sync.platform_overview(db)
