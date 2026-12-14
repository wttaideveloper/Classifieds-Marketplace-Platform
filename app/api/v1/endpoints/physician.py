"""Individual physician onboarding, country registration rules and free consultations."""
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.database import get_db
from app.models.commerce_config_model import PlatformSetting
from app.models.enterprise_model import Enterprise
from app.models.service_model import Service
from app.schemas.physician_schema import (
    ApplicationDraft,
    ApplicationListItem,
    ApplicationPage,
    ApplicationResponse,
    ConsultationAllowance,
    ConsultationPolicy,
    DirectoryPage,
    DirectoryProvider,
    ProfessionIn,
    ProfessionResponse,
    VerifyBody,
    CountryRuleIn,
    CountryRuleResponse,
    ReviewNote,
    ReviewReason,
)
from app.services import physician_consultations as consultations
from app.services import provider_directory, provider_professions
from app.services import physician_service as svc

router = APIRouter()


def _respond(db: Session, app) -> ApplicationResponse:
    return ApplicationResponse.model_validate(svc.view(db, app))


# ---------------------------------------------------------------- countries (what the registration form asks for)

@router.get("/countries", response_model=list[CountryRuleResponse], summary="Countries a physician can register in, and what each asks for")
def countries(include_inactive: bool = Query(False, description="Super Admin only"), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    if include_inactive and user.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Not authorized")
    return [CountryRuleResponse.model_validate(r) for r in svc.list_rules(db, include_inactive=include_inactive)]


@router.put("/countries/{country}", response_model=CountryRuleResponse, summary="Create or change a country's registration rule (Super Admin)")
def save_country(country: str, body: CountryRuleIn = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return CountryRuleResponse.model_validate(svc.save_rule(db, user, country, body))


# ---------------------------------------------------------------- the public directory (the customer app's coaching section)

@router.get("/directory", response_model=DirectoryPage, summary="Approved individual providers (public)",
            description="The coaching section of the customer app. Only approved providers who are not suspended and have at least one active service. Filters: `profession`, `country` (ISO2), "
                        "`q` (name, specialty, bio), `min_rating`. Shows no licence number, document, email or phone. Ordered by name.")
def directory(profession: str | None = Query(None, max_length=30), country: str | None = Query(None, min_length=2, max_length=2), q: str | None = Query(None, max_length=100),
              min_rating: float | None = Query(None, ge=1, le=5), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    return provider_directory.listing(db, profession=profession, country=country, q=q, min_rating=min_rating, page=page, page_size=page_size)


@router.get("/directory/{enterprise_id}", response_model=DirectoryProvider, summary="One approved provider with their active services (public)")
def directory_detail(enterprise_id: UUID, db: Session = Depends(get_db)):
    return provider_directory.detail(db, enterprise_id)


# ---------------------------------------------------------------- professions (physician, dietitian, coach ...)

@router.get("/professions", response_model=list[ProfessionResponse], summary="The kinds of individual provider that can register",
            description="Build the first step of the registration form from this. A profession with `requires_credentials: false` (coach, trainer) is asked for an identity document instead of a licence. "
                        "`?include_inactive=true` is Super Admin only.")
def professions(include_inactive: bool = Query(False), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    if include_inactive and user.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Not authorized")
    return provider_professions.listing(db, include_inactive=include_inactive)


@router.put("/professions/{code}", response_model=ProfessionResponse, summary="Create or change a profession (Super Admin)")
def save_profession(code: str, body: ProfessionIn = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_professions.save(db, user, code, body)


# ---------------------------------------------------------------- the physician's own application

@router.get("/applications/me", response_model=ApplicationResponse, summary="My physician application")
def my_application(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    app = svc.get_mine(db, user)
    if app is None:
        raise HTTPException(status_code=404, detail={"code": "NO_APPLICATION", "message": "You have not started an application"})
    return _respond(db, app)


@router.put("/applications/me", response_model=ApplicationResponse, summary="Save my application (a draft, or a change after the reviewer asked for one)")
def save_my_application(body: ApplicationDraft = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.save_draft(db, user, body))


@router.post("/applications/me/submit", response_model=ApplicationResponse, summary="Send my application for review")
def submit_my_application(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.submit(db, user))


# ---------------------------------------------------------------- Super Admin review

@router.get("/applications", response_model=ApplicationPage, summary="Review queue (Super Admin)")
def applications(status: str | None = Query(None), country: str | None = Query(None), q: str | None = Query(None, description="Name, email or registration number"),
                 page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    rows, total = svc.list_applications(db, user, status=status, country=country, q=q, page=page, page_size=page_size)
    return ApplicationPage(items=[ApplicationListItem.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)


@router.get("/applications/{application_id}", response_model=ApplicationResponse, summary="One application with its history (Super Admin)")
def application(application_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    if user.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Only a Super Admin can review physician applications")
    return _respond(db, svc.get_application(db, application_id))


@router.post("/applications/{application_id}/approve", response_model=ApplicationResponse, summary="Approve: creates the physician's own business (Super Admin)")
def approve(application_id: UUID, body: ReviewNote = Body(default_factory=ReviewNote), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.approve(db, user, application_id, body.note))


@router.post("/applications/{application_id}/verify", response_model=ApplicationResponse, summary="Record the identity (KYC) and credential checks (Super Admin)",
             description="Ticks `identity_verified` / `credentials_verified` on a submitted application and writes it to the history. Approval only needs them when PROVIDER_APPROVAL_REQUIRES_VERIFICATION is on "
                         "(409 `VERIFICATION_REQUIRED` otherwise). Nothing is checked against an outside registry: a person looks at the documents.")
def verify(application_id: UUID, body: VerifyBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.verify(db, user, application_id, identity_verified=body.identity_verified, credentials_verified=body.credentials_verified, note=body.note))


@router.post("/applications/{application_id}/request-changes", response_model=ApplicationResponse, summary="Send it back to the physician with a reason (Super Admin)")
def request_changes(application_id: UUID, body: ReviewReason = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.request_changes(db, user, application_id, body.reason))


@router.post("/applications/{application_id}/reject", response_model=ApplicationResponse, summary="Reject with a reason (Super Admin)")
def reject(application_id: UUID, body: ReviewReason = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.reject(db, user, application_id, body.reason))


@router.post("/applications/{application_id}/suspend", response_model=ApplicationResponse, summary="Suspend an approved physician: no new bookings (Super Admin)")
def suspend(application_id: UUID, body: ReviewReason = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.suspend(db, user, application_id, body.reason))


@router.post("/applications/{application_id}/reinstate", response_model=ApplicationResponse, summary="Reinstate a suspended physician (Super Admin)")
def reinstate(application_id: UUID, body: ReviewNote = Body(default_factory=ReviewNote), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.reinstate(db, user, application_id, body.note))


# ---------------------------------------------------------------- free consultations

@router.get("/consultation-policy", response_model=ConsultationPolicy, summary="How many free consultations a patient gets with each physician")
def get_policy(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return ConsultationPolicy(**consultations.policy(db))


@router.put("/consultation-policy", response_model=ConsultationPolicy, summary="Change the free-consultation allowance (Super Admin)")
def save_policy(body: ConsultationPolicy = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    if user.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Only a Super Admin can change the free-consultation allowance")
    row = db.get(PlatformSetting, consultations.KEY)
    if row is None:
        row = PlatformSetting(key=consultations.KEY)
        db.add(row)
    row.value, row.updated_by = {"free_consultations": body.free_consultations}, str(user.get("id"))
    db.commit()
    return ConsultationPolicy(**consultations.policy(db))


@router.get("/consultation-allowance", response_model=ConsultationAllowance, summary="Will my next booking of this service be free?")
def allowance(service_id: UUID = Query(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    service = db.query(Service).filter(Service.id == service_id, Service.is_deleted.is_(False)).first()
    if service is None:
        raise HTTPException(status_code=404, detail="Service not found")
    enterprise = db.get(Enterprise, service.enterprise_id)
    state = consultations.allowance(db, service, enterprise, _user_uuid(user), user.get("email"))
    price = round(float(service.service_price or 0), 2)
    return ConsultationAllowance(service_id=service.id, **state, price=price, price_to_pay=0.0 if state["next_is_free"] else price, currency=service.currency)


def _user_uuid(user: dict):
    try:
        return UUID(str(user.get("id")))
    except (ValueError, TypeError):
        return None
