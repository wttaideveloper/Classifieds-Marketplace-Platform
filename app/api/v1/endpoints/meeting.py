"""Virtual meeting providers (Zoom, Google Meet, Microsoft Teams). See docs/meetings-api.md."""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.dependencies import extract_access_token, get_current_user, require_roles
from app.db.database import get_db
from app.models.meeting_model import MeetingAudit
from app.repository.event_repo import build_event_viewer, get_event_by_id, viewer_owns_event
from app.schemas.meeting_schema import (
    ConnectionTestResult, ConnectResponse, CustomerMeeting, CustomerTrainingMeetings, DisconnectResponse, EventMeeting, EventMeetingUpdate, MeetingAuditList, MerchantProviderList,
    MerchantSettings, MerchantSettingsUpdate, PlatformProvider, PlatformProviderList, PlatformProviderUpdate, ProviderCapabilities, ProviderKey, ServiceMeetingSettings,
    ServiceMeetingUpdate, SessionMeeting, SessionMeetingList, SessionMeetingUpdate,
)
from app.services import oauth_return
from app.services import meeting_service as svc

router = APIRouter(tags=["Virtual Meetings"])


def _tenant(db: Session, user: dict, request: Request) -> UUID:
    from app.core.auth_context import resolve_auth_tenant_id_with_db

    try:
        raw = resolve_auth_tenant_id_with_db(db, user, access_token=extract_access_token(request))
        return UUID(str(raw))
    except Exception:
        raise HTTPException(status_code=403, detail="Your business could not be determined. Sign in again")


def _merchant_admin(user: dict = Depends(require_roles(["admin"]))) -> dict:
    return user


def _owned_event(db: Session, user: dict, request: Request, event_id: UUID, *, write: bool):
    """The event, for staff of the business that owns it. A Super Admin may read but not change. Anyone else: 404 like the event detail."""
    event = get_event_by_id(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    if user.get("role") not in ("admin", "provider", "super_admin"):
        raise HTTPException(status_code=403, detail="Only the business that owns the event can manage its meeting")
    viewer = build_event_viewer(db, user, access_token=extract_access_token(request))
    if not viewer_owns_event(event, viewer):
        raise HTTPException(status_code=404, detail="Event not found")
    if write and user.get("role") == "super_admin":
        raise HTTPException(status_code=403, detail="A Super Admin can see an event's meeting but only the business can change it")
    return event


def _owned_training(db: Session, user: dict, request: Request, training_id: UUID, *, write: bool):
    """The training, for staff of the business that owns it. A Super Admin may read but not change."""
    from app.repository.training_repo import require_training_owner

    if user.get("role") not in ("admin", "provider", "super_admin"):
        raise HTTPException(status_code=403, detail="Only the business that owns the training can manage its meetings")
    training = require_training_owner(db, training_id, user, access_token=extract_access_token(request))
    if write and user.get("role") == "super_admin":
        raise HTTPException(status_code=403, detail="A Super Admin can see a training's meetings but only the business can change them")
    return training


def _live_session(db: Session, training, session_id: UUID):
    from app.models.training_model import TrainingLiveSession

    live = db.query(TrainingLiveSession).filter(TrainingLiveSession.id == session_id, TrainingLiveSession.training_id == training.id).first()
    if live is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return live


# ---------------------------------------------------------------- Super Admin: which providers the platform offers

@router.get("/admin/providers", response_model=PlatformProviderList, summary="Providers and whether the platform offers them (Super Admin)")
def admin_providers(db: Session = Depends(get_db), user: dict = Depends(require_roles(["super_admin"]))):
    return {"items": svc.platform_providers(db)}


@router.put("/admin/providers/{provider}", response_model=PlatformProvider, summary="Switch a provider on or off for the whole platform (Super Admin)",
            description="Off: no business can connect it or create new links with it. Links that already exist keep working. Businesses that had it connected are told.")
def admin_set_provider(payload: PlatformProviderUpdate, provider: ProviderKey = Path(...), db: Session = Depends(get_db), user: dict = Depends(require_roles(["super_admin"]))):
    return svc.set_platform_provider(db, user, provider, payload.enabled)


# ---------------------------------------------------------------- merchant: connections

@router.get("/providers", response_model=MerchantProviderList, summary="My business's providers: Not connected, Connected or Reconnect needed",
            description="Enterprise Admin only. `can_connect` is false when the platform switched the provider off or has not set it up.")
def my_providers(request: Request, db: Session = Depends(get_db), user: dict = Depends(_merchant_admin)):
    return svc.list_providers(db, _tenant(db, user, request))


@router.post("/providers/{provider}/connect", response_model=ConnectResponse, summary="Start connecting a provider (OAuth)",
             description="Returns the provider's sign-in address. Redirect the browser to it. After the merchant agrees, the provider sends them to "
                         "`/api/v1/meetings/oauth/callback/{provider}`, which stores the connection (tokens encrypted) and sends them to "
                         "`{FRONTEND_URL}/settings/meetings?meeting_provider=…&meeting_connected=true|false`.")
def connect_provider(request: Request, provider: ProviderKey = Path(...),
                     return_origin: str | None = Query(None, description="Frontend to return to; must be allowlisted. Default: the request's Origin if allowlisted."),
                     db: Session = Depends(get_db), user: dict = Depends(_merchant_admin)):
    origin = oauth_return.choose(request.headers.get("origin"), return_origin)
    return svc.start_connect(db, user, _tenant(db, user, request), provider, str(request.base_url), origin)


@router.get("/oauth/callback/{provider}", include_in_schema=False)
def oauth_callback(request: Request, provider: ProviderKey = Path(...), code: str | None = Query(None), state: str | None = Query(None),
                   error: str | None = Query(None), db: Session = Depends(get_db)):
    """Called by the provider's redirect, not by the app. The signed `state` says which business and user started it."""
    result = svc.finish_connect(db, provider, code, state, error, str(request.base_url))
    query = {"meeting_provider": provider, "meeting_connected": "true" if result["ok"] else "false"}
    if not result["ok"]:
        query["reason"] = result["reason"] or "failed"
    return RedirectResponse(oauth_return.redirect_url(state, settings.MEETING_OAUTH_RETURN_PATH, query), status_code=302)


@router.delete("/providers/{provider}", response_model=DisconnectResponse, summary="Disconnect a provider",
               description="Deletes the stored tokens and revokes access at the provider where it supports that. Links already created keep their address.")
def disconnect_provider(request: Request, provider: ProviderKey = Path(...), db: Session = Depends(get_db), user: dict = Depends(_merchant_admin)):
    return svc.disconnect(db, user, _tenant(db, user, request), provider)


@router.get("/providers/{provider}/capabilities", response_model=ProviderCapabilities, summary="What my connected account can hold",
            description="Enterprise Admin. Participant and webinar limits as the provider reports them (Zoom; Google Meet and Teams report none: `limit_source: unknown`). "
                        "`refresh=true` asks the provider again.")
def provider_capabilities(request: Request, provider: ProviderKey = Path(...), refresh: bool = Query(False), db: Session = Depends(get_db), user: dict = Depends(_merchant_admin)):
    return svc.capabilities(db, _tenant(db, user, request), provider, refresh=refresh)


@router.post("/providers/{provider}/test", response_model=ConnectionTestResult, summary="Test my connection",
             description="Enterprise Admin. One harmless call with the saved access. 409 when not connected. A refused access marks the connection `reconnect_needed`.")
def test_provider(request: Request, provider: ProviderKey = Path(...), db: Session = Depends(get_db), user: dict = Depends(_merchant_admin)):
    return svc.test_connection(db, user, _tenant(db, user, request), provider)


@router.get("/settings", response_model=MerchantSettings, summary="My business's default provider and automatic-link switch")
def get_settings(request: Request, db: Session = Depends(get_db), user: dict = Depends(_merchant_admin)):
    row = svc.merchant_settings(db, _tenant(db, user, request))
    return {"default_provider": row.default_provider, "auto_generate": bool(row.auto_generate)}


@router.put("/settings", response_model=MerchantSettings, summary="Choose the default provider and the automatic-link switch",
            description="The default provider must be connected. Send only the fields you change.")
def put_settings(payload: MerchantSettingsUpdate, request: Request, db: Session = Depends(get_db), user: dict = Depends(_merchant_admin)):
    return svc.update_merchant_settings(db, user, _tenant(db, user, request), payload.default_provider, payload.auto_generate, payload.model_fields_set)


@router.get("/audit", response_model=MeetingAuditList, summary="Who connected, disconnected or changed a link, and when",
            description="Enterprise Admin: their own business. Super Admin: everything, optionally for one `tenant_id`. Newest first. Never contains a token.")
def audit_list(request: Request, tenant_id: UUID | None = Query(None), limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db),
               user: dict = Depends(require_roles(["admin", "super_admin"]))):
    query = db.query(MeetingAudit)
    if user.get("role") == "super_admin":
        if tenant_id:
            query = query.filter(MeetingAudit.tenant_id == tenant_id)
    else:
        query = query.filter(MeetingAudit.tenant_id == _tenant(db, user, request))
    rows = query.order_by(MeetingAudit.created_at.desc()).limit(limit).all()
    return {"total": query.count(), "items": [{"id": str(r.id), "action": r.action, "provider": r.provider, "actor_id": str(r.actor_id) if r.actor_id else None,
                                               "resource_type": r.resource_type, "resource_id": str(r.resource_id) if r.resource_id else None,
                                               "details": r.details, "created_at": r.created_at} for r in rows]}


def _synced(target, answer: dict) -> dict:
    """A meeting changed here: the business's calendar entries are rewritten in the background."""
    svc.calendar_changed(target)
    return answer


# ---------------------------------------------------------------- merchant: the meeting of one event

@router.get("/events/{event_id}", response_model=EventMeeting, summary="An event's meeting settings and link (the business)",
            description="Enterprise Admin or Provider of the business that owns the event (a Super Admin may read). `status: failed` means show \"Meeting link not created\" with Retry.")
def event_meeting(request: Request, event_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.state(db, _owned_event(db, user, request, event_id, write=False))


@router.put("/events/{event_id}", response_model=EventMeeting, summary="Choose the provider, switch automatic links on or off, or paste a link",
            description="Send only the fields you change. `manual_link` takes priority over a generated link; send null or \"\" to remove it. "
                        "An in-person event has no meeting settings (422). Customers registered for the event are told when the link changes.")
def put_event_meeting(payload: EventMeetingUpdate, request: Request, event_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    event = _owned_event(db, user, request, event_id, write=True)
    return _synced(svc.event_target(event), svc.save_event_settings(db, user, event, payload.model_fields_set, payload.provider, payload.auto_generate, payload.manual_link))


@router.post("/events/{event_id}/generate", response_model=EventMeeting, summary="Create the meeting link now (also the Retry button)",
             description="Creates the meeting at the chosen provider. 409 with a plain reason when no provider is chosen, it is switched off, or it is not connected (or needs reconnecting). "
                         "A provider error does not fail the call: the answer has `status: failed` and `last_error`. Does nothing when a pasted link is in use.")
def generate_event_meeting(request: Request, event_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    event = _owned_event(db, user, request, event_id, write=True)
    return _synced(svc.event_target(event), svc.generate_for_event(db, event, user, force=True))


@router.delete("/events/{event_id}/generated", response_model=EventMeeting, summary="Delete the generated meeting",
               description="Deletes the meeting at the provider and removes the generated link. A pasted link is left alone.")
def delete_event_meeting(request: Request, event_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    event = _owned_event(db, user, request, event_id, write=True)
    return _synced(svc.event_target(event), svc.remove_generated(db, event, user, reason="removed"))


# ---------------------------------------------------------------- merchant: one session of an event

@router.get("/events/{event_id}/sessions", response_model=SessionMeetingList, summary="The meeting of every session of an event (the business)",
            description="One entry per session of the event. A session has its own meeting only when the merchant chose a provider or pasted a link for it; the event's own meeting is separate.")
def event_session_meetings(request: Request, event_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return {"items": svc.event_session_states(db, _owned_event(db, user, request, event_id, write=False))}


@router.get("/events/{event_id}/sessions/{session_id}", response_model=SessionMeeting, summary="One session's meeting settings and link (the business)")
def event_session_meeting(request: Request, event_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.target_state(db, svc.event_session_target(_owned_event(db, user, request, event_id, write=False), session_id))


@router.put("/events/{event_id}/sessions/{session_id}", response_model=SessionMeeting, summary="Choose the provider, switch automatic links, or paste a link for one session",
            description="Same fields and rules as the event's own meeting. A session's link is kept on the session (`sessions[].meeting_link`).")
def put_event_session_meeting(payload: SessionMeetingUpdate, request: Request, event_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db),
                              user: dict = Depends(get_current_user)):
    event = _owned_event(db, user, request, event_id, write=True)
    t = svc.event_session_target(event, session_id)
    return _synced(t, svc.save_settings(db, user, t, payload.model_fields_set, payload.provider, payload.auto_generate, payload.manual_link, payload.participant_limit))


@router.post("/events/{event_id}/sessions/{session_id}/generate", response_model=SessionMeeting, summary="Create one session's meeting now (also Retry)",
             description="Needs the session's date and start time (422 otherwise). The end time defaults to one hour after the start.")
def generate_event_session_meeting(request: Request, event_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    event = _owned_event(db, user, request, event_id, write=True)
    t = svc.event_session_target(event, session_id)
    return _synced(t, svc.generate(db, t, user, force=True))


@router.delete("/events/{event_id}/sessions/{session_id}/generated", response_model=SessionMeeting, summary="Delete one session's generated meeting")
def delete_event_session_meeting(request: Request, event_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    event = _owned_event(db, user, request, event_id, write=True)
    t = svc.event_session_target(event, session_id)
    return _synced(t, svc.remove_generated_target(db, t, user))


# ---------------------------------------------------------------- merchant: live sessions of a training
# `session_id` is a curriculum Live lesson's id (`sections[].lessons[].id`) or a standalone live session's id (`GET /trainings/{id}/live-sessions`).

def _training_target(db: Session, training, session_id: str):
    from app.models.training_model import TrainingLiveSession
    from app.services import training_live_lessons

    try:
        live_id = UUID(str(session_id))
    except ValueError:
        live_id = None
    live = db.query(TrainingLiveSession).filter(TrainingLiveSession.id == live_id, TrainingLiveSession.training_id == training.id).first() if live_id else None
    if live is not None:
        return svc.training_session_target(training, live)
    if training_live_lessons.find(training, session_id) is not None:
        return training_live_lessons.target(db, training, str(session_id))
    if training_live_lessons.lesson_item(training, session_id) is not None:
        raise HTTPException(status_code=422, detail="Give the lesson type 'live' and a scheduled_at date and time first (a draft lesson has no meeting)")
    raise HTTPException(status_code=404, detail="Live session not found")


def _session_view(t, state: dict) -> dict:
    """`session_id` is always the id to put in the path."""
    state["session_id"] = t.scope or str(t.resource_id)
    return state


@router.get("/trainings/{training_id}/sessions", response_model=SessionMeetingList, summary="The meeting of every live session of a training (the business)",
            description="Every scheduled curriculum Live lesson and every standalone live session, soonest first. Use `session_id` in the paths below.")
def training_session_meetings(request: Request, training_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    from app.services import training_live_lessons

    training = _owned_training(db, user, request, training_id, write=False)
    targets = [svc.training_session_target(training, live) for live in svc._training_live_sessions(db, training.id)]
    targets += [training_live_lessons.target(db, training, lesson.id) for lesson in training_live_lessons.lessons(training)]
    targets.sort(key=lambda t: t.start() or datetime.max)
    return {"items": [_session_view(t, svc.target_state(db, t)) for t in targets]}


@router.get("/trainings/{training_id}/sessions/{session_id}", response_model=SessionMeeting, summary="One live session's meeting settings and link (the business)")
def training_session_meeting(request: Request, training_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    training = _owned_training(db, user, request, training_id, write=False)
    t = _training_target(db, training, session_id)
    return _session_view(t, svc.target_state(db, t))


@router.put("/trainings/{training_id}/sessions/{session_id}", response_model=SessionMeeting, summary="Choose the provider, switch automatic links, or paste a link for a live session",
            description="Same fields and rules as an event's meeting. The link is also written to the lesson's (or live session's) `meeting_link`, which enrolled learners already get.")
def put_training_session_meeting(payload: SessionMeetingUpdate, request: Request, training_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db),
                                 user: dict = Depends(get_current_user)):
    training = _owned_training(db, user, request, training_id, write=True)
    t = _training_target(db, training, session_id)
    state = svc.save_settings(db, user, t, payload.model_fields_set, payload.provider, payload.auto_generate, payload.manual_link, payload.participant_limit)
    return _synced(t, _session_view(t, state))


@router.post("/trainings/{training_id}/sessions/{session_id}/generate", response_model=SessionMeeting, summary="Create a live session's meeting now (also Retry)")
def generate_training_session_meeting(request: Request, training_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    training = _owned_training(db, user, request, training_id, write=True)
    t = _training_target(db, training, session_id)
    return _synced(t, _session_view(t, svc.generate(db, t, user, force=True)))


@router.delete("/trainings/{training_id}/sessions/{session_id}/generated", response_model=SessionMeeting, summary="Delete a live session's generated meeting")
def delete_training_session_meeting(request: Request, training_id: UUID = Path(...), session_id: str = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    training = _owned_training(db, user, request, training_id, write=True)
    t = _training_target(db, training, session_id)
    return _synced(t, _session_view(t, svc.remove_generated_target(db, t, user)))


# ---------------------------------------------------------------- customer

@router.get("/my/events/{event_id}", response_model=CustomerMeeting, summary="My meeting for an event I registered for",
            description="Only for the caller's own confirmed or attended registration of a published or completed event; anyone else gets 404. "
                        "The link is returned as soon as it exists so it can be copied; `can_join_now` says whether the Join button is active (from 15 minutes before the start until the end).")
def my_event_meeting(event_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    event = get_event_by_id(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Meeting not found")
    return svc.customer_join(db, event, user.get("email"))


@router.get("/my/trainings/{training_id}", response_model=CustomerTrainingMeetings, summary="The live-session links of a training I am enrolled in",
            description="Only for a learner with an active, unexpired enrolment in a published or completed training; anyone else gets 404. One entry per live session, soonest first. "
                        "The link is returned as soon as it exists; `can_join_now` is true from 15 minutes before the session until its end.")
def my_training_meetings(training_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    from app.repository.training_repo import get_training_by_id

    training = get_training_by_id(db, training_id)
    if training is None:
        raise HTTPException(status_code=404, detail="Meeting not found")
    return svc.customer_training(db, training, user.get("email"))


# ---------------------------------------------------------------- merchant: the meetings of a Service's appointments

def _owned_service(db: Session, user: dict, request: Request, service_id: UUID, *, write: bool):
    """The Service, for the Enterprise Admin of its business (read and write), its assigned Provider (read) and a Super Admin (read)."""
    from app.models.service_model import Service
    from app.services.service_booking_service import _service_tenant

    service = db.query(Service).filter(Service.id == service_id, Service.is_deleted.is_(False)).first()
    if service is None:
        raise HTTPException(status_code=404, detail="Service not found")
    role = user.get("role")
    if role == "super_admin":
        if write:
            raise HTTPException(status_code=403, detail="A Super Admin can see a service's meeting settings but only the business can change them")
        return service
    if role not in ("admin", "provider") or _service_tenant(db, service) != _tenant(db, user, request):
        raise HTTPException(status_code=404, detail="Service not found")
    if role == "provider":
        if write:
            raise HTTPException(status_code=403, detail="Only the Enterprise Admin can change a service's meeting settings")
        if str(service.provider_user_id or "") != str(user.get("id") or ""):
            raise HTTPException(status_code=404, detail="Service not found")
    return service


def _resync_upcoming_bookings(db: Session, service) -> None:
    from app.models.service_booking_model import ServiceBooking
    from app.services import scheduling_sync, service_meetings

    rows = db.query(ServiceBooking.id).filter(ServiceBooking.service_id == service.id, ServiceBooking.starts_at >= datetime.utcnow(),
                                              ServiceBooking.status.in_(service_meetings.ACTIVE)).order_by(ServiceBooking.starts_at).limit(100).all()
    for (booking_id,) in rows:
        scheduling_sync.booking_changed(booking_id)


def _service_meeting_view(db: Session, service) -> dict:
    from datetime import datetime as _dt

    from sqlalchemy import and_, or_

    from app.models.meeting_model import MeetingLink
    from app.models.service_booking_model import ServiceBooking
    from app.services import service_meetings

    t = service_meetings.service_target(db, service)
    state = svc.target_state(db, t)
    upcoming = [row[0] for row in db.query(ServiceBooking.id).filter(ServiceBooking.service_id == service.id, ServiceBooking.starts_at >= _dt.utcnow(),
                                                                       ServiceBooking.status.in_(service_meetings.ACTIVE)).all()]
    failed = 0
    if upcoming:
        failed = db.query(MeetingLink).filter(MeetingLink.status == "failed", or_(
            and_(MeetingLink.resource_type == "service_booking", MeetingLink.resource_id.in_(upcoming)),
            and_(MeetingLink.resource_type == "service_slot", MeetingLink.resource_id == service.id))).count()
    return {"service_id": str(service.id), "virtual": t.virtual, "provider": state["provider"], "provider_label": state["provider_label"],
            "auto_generate": state["auto_generate"], "connection_status": state["connection_status"], "manual_link": service.meeting_url,
            "manual_passcode": service.meeting_passcode, "manual_instructions": service.meeting_instructions,
            "shared_per_slot": service_meetings._shared(service), "failed_upcoming": failed, "capacity": state["capacity"]}


@router.get("/services/{service_id}", response_model=ServiceMeetingSettings, summary="A Service's meeting settings (the business)",
            description="Enterprise Admin; the assigned Provider and a Super Admin may read. The provider and automatic switch decide whether each confirmed online "
                        "appointment gets its own meeting (one per slot for group services); the pasted link is the fallback. Per-appointment links: "
                        "GET /service-bookings/{id}/meeting.")
def service_meeting_settings(request: Request, service_id: UUID = Path(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _service_meeting_view(db, _owned_service(db, user, request, service_id, write=False))


@router.put("/services/{service_id}", response_model=ServiceMeetingSettings, summary="Choose the provider, switch automatic links, or change the pasted link",
            description="Enterprise Admin. Send only the fields you change. Changing the pasted link, passcode or instructions tells the customers and Provider "
                        "of upcoming online appointments (service_booking_meeting_updated). An in-person-only Service has no meeting settings (422). Appointments "
                        "already confirmed keep their generated meeting; new ones follow the new settings.")
def put_service_meeting_settings(payload: ServiceMeetingUpdate, request: Request, service_id: UUID = Path(...), db: Session = Depends(get_db),
                                 user: dict = Depends(get_current_user)):
    from app.services import service_booking_notifications, service_meetings

    service = _owned_service(db, user, request, service_id, write=True)
    fields = payload.model_fields_set
    before = (service.meeting_url, service.meeting_passcode, service.meeting_instructions)
    target = service_meetings.service_target(db, service)
    if not target.virtual and "manual_link" not in fields:
        raise HTTPException(status_code=422, detail="An in-person service has no meeting. Add the virtual or hybrid delivery mode first")
    core = fields & {"provider", "auto_generate", "manual_link"}
    if core:
        if "manual_link" in core and not target.virtual:
            target.virtual = True                       # pasting a link is how a service starts offering online sessions
        svc.save_settings(db, user, target, core, payload.provider, payload.auto_generate, payload.manual_link)
    if "manual_passcode" in fields:
        service.meeting_passcode = (payload.manual_passcode or "").strip() or None
    if "manual_instructions" in fields:
        service.meeting_instructions = (payload.manual_instructions or "").strip() or None
    db.commit()
    db.refresh(service)
    if (service.meeting_url, service.meeting_passcode, service.meeting_instructions) != before:
        _resync_upcoming_bookings(db, service)
        try:
            service_booking_notifications.meeting_updated(db, service)
        except Exception:
            pass
    return _service_meeting_view(db, service)

