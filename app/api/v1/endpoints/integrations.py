"""Platform readiness of the calendar and meeting integrations (Super Admin), and the integrations a business adds itself (CalDAV calendars)."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.custom_integration_schema import (
    CustomIntegration, CustomIntegrationActivityList, CustomIntegrationConnect, CustomIntegrationCreate, CustomIntegrationDeleted, CustomIntegrationList,
    CustomIntegrationTest, CustomIntegrationTestResult, CustomIntegrationUpdate, ProviderTypeList, ProviderTypeState, ProviderTypeSwitch,
)
from app.schemas.integration_schema import IntegrationReadiness
from app.services import custom_integrations, integration_readiness
from app.services import service_booking_service as bookings


class _NoEcho(APIRoute):
    """These bodies carry passwords: a validation error says what is wrong without repeating what was sent."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def checked(request: Request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                raise RequestValidationError([{k: v for k, v in error.items() if k not in ("input", "ctx")} for error in exc.errors()])

        return checked


router = APIRouter(tags=["Integrations"], route_class=_NoEcho)


@router.get("/readiness", response_model=IntegrationReadiness, summary="Are the calendar and meeting integrations set up on this server? (Super Admin)",
            description="For Google Calendar, Outlook Calendar, Zoom, Google Meet and Teams: whether the OAuth client id and secret are present, the NAMES of any missing "
                        "settings, the exact redirect URI to register at the provider, the scopes requested, the Super Admin switch, and how many businesses are "
                        "connected. Also the token encryption key, the frontend address, the SMTP sender for customer invitations and the database tables. "
                        "No secret or key is ever returned. `configured: true` does not prove the provider console is right: only a real connection does.")
def integration_readiness_report(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    actor = bookings.actor_from(db, user, extract_access_token(request))
    if actor.role != "super_admin":
        raise HTTPException(status_code=403, detail="Super Admin only")
    return integration_readiness.report(db, str(request.base_url))


# ---------------------------------------------------------------- integrations a business adds itself

def _actor(request: Request, db: Session, user: dict):
    return bookings.actor_from(db, user, extract_access_token(request))


def _owner(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    """The Enterprise Admin: the only one who changes their business's integrations."""
    actor = _actor(request, db, user)
    if actor.role != "admin":
        raise HTTPException(status_code=403, detail="Only the Enterprise Admin manages the business integrations")
    return actor


def _reader(request: Request, tenant_id: UUID | None = Query(None, description="Super Admin only"), db: Session = Depends(get_db),
            user: dict = Depends(get_current_user)) -> UUID:
    actor = _actor(request, db, user)
    if actor.role == "admin":
        return actor.tenant_id
    if actor.role == "super_admin":
        if tenant_id is None:
            raise HTTPException(status_code=422, detail="tenant_id is required")
        return tenant_id
    raise HTTPException(status_code=403, detail="Only the Enterprise Admin manages the business integrations")


@router.get("/provider-types", response_model=ProviderTypeList, summary="What a business can add, with the fields of each form",
            description="Enterprise Admin: the types switched on. Super Admin: all, with `enabled`. Build the form from `fields`; `presets` fill them in.")
def provider_types(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    role = _actor(request, db, user).role
    if role not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only the Enterprise Admin manages the business integrations")
    return custom_integrations.provider_types(db, include_disabled=role == "super_admin")


@router.put("/admin/provider-types/{type_key}", response_model=ProviderTypeState, summary="Switch a type on or off for the whole platform (Super Admin)",
            description="On by default. Off: no business can add or connect one. Calendars already connected keep syncing.")
def set_provider_type(type_key: str, payload: ProviderTypeSwitch, request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    actor = _actor(request, db, user)
    if actor.role != "super_admin":
        raise HTTPException(status_code=403, detail="Super Admin only")
    return custom_integrations.set_type_enabled(db, actor.id, type_key, payload.enabled)


@router.get("/custom", response_model=CustomIntegrationList, summary="The integrations the business added")
def list_custom(tenant_id: UUID = Depends(_reader), db: Session = Depends(get_db)):
    return custom_integrations.list_saved(db, tenant_id)


@router.post("/custom", response_model=CustomIntegration, status_code=201, summary="Add an integration (does not connect it)",
             description="Then POST /integrations/custom/{id}/connect. The password is stored encrypted and never returned.")
def create_custom(payload: CustomIntegrationCreate, actor=Depends(_owner), db: Session = Depends(get_db)):
    return custom_integrations.create(db, actor.id, actor.tenant_id, **payload.model_dump())


@router.get("/custom/{integration_id}", response_model=CustomIntegration, summary="One integration")
def get_custom(integration_id: UUID, tenant_id: UUID = Depends(_reader), db: Session = Depends(get_db)):
    return custom_integrations.get_saved(db, tenant_id, integration_id)


@router.patch("/custom/{integration_id}", response_model=CustomIntegration, summary="Rename, change settings or password, switch on / off",
              description="Send only what changes. A connected one is checked before new details are saved. A new server address or user name needs the "
                          "password again. `enabled: false`: entries already written are still updated and removed, nothing new is added.")
def update_custom(integration_id: UUID, payload: CustomIntegrationUpdate, actor=Depends(_owner), db: Session = Depends(get_db)):
    return custom_integrations.update(db, actor.id, actor.tenant_id, integration_id, **payload.model_dump())


@router.post("/custom/{integration_id}/test", response_model=CustomIntegrationTestResult, summary="Check the address and password (changes nothing)",
             description="200 either way: read `ok`, `code`, `message` and `retryable`.")
def test_custom(integration_id: UUID, payload: CustomIntegrationTest | None = None, actor=Depends(_owner), db: Session = Depends(get_db)):
    return custom_integrations.test(db, actor.id, actor.tenant_id, integration_id, secrets=payload.secrets if payload else None)


@router.post("/custom/{integration_id}/connect", response_model=CustomIntegration, summary="Connect (or reconnect) this calendar",
             description="The business has one connected calendar. With another one connected: 409 ALREADY_CONNECTED, or send `replace_current: true`. "
                         "Afterwards POST /calendar-sync/resync writes the upcoming entries.")
def connect_custom(integration_id: UUID, payload: CustomIntegrationConnect | None = None, actor=Depends(_owner), db: Session = Depends(get_db)):
    payload = payload or CustomIntegrationConnect()
    return custom_integrations.connect(db, actor.id, actor.tenant_id, integration_id, secrets=payload.secrets, replace_current=payload.replace_current)


@router.post("/custom/{integration_id}/disconnect", response_model=CustomIntegration, summary="Disconnect and wipe the saved password")
def disconnect_custom(integration_id: UUID, actor=Depends(_owner), db: Session = Depends(get_db)):
    return custom_integrations.disconnect(db, actor.id, actor.tenant_id, integration_id)


@router.delete("/custom/{integration_id}", response_model=CustomIntegrationDeleted, summary="Disconnect and remove (its history is kept)")
def delete_custom(integration_id: UUID, actor=Depends(_owner), db: Session = Depends(get_db)):
    return custom_integrations.delete(db, actor.id, actor.tenant_id, integration_id)


@router.get("/custom/{integration_id}/activity", response_model=CustomIntegrationActivityList, summary="Who connected, changed or removed it")
def custom_activity(integration_id: UUID, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200), tenant_id: UUID = Depends(_reader),
                    db: Session = Depends(get_db)):
    return custom_integrations.activity(db, tenant_id, integration_id, page=page, page_size=page_size)
