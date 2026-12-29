"""Individual physician onboarding, country registration rules and free consultations."""
import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.core.payment_access import PayActor, require_super_admin
from app.db.database import get_db
from app.models.commerce_config_model import PlatformSetting
from app.models.enterprise_model import Enterprise
from app.models.service_model import Service
from app.schemas.physician_schema import (
    PortalAccessLink,
    ApplicationDraft,
    ApplicationListItem,
    ApplicationPage,
    ApplicationResponse,
    ConsentBody,
    ConsentNotice,
    ConsentState,
    ConsultationAllowance,
    ConsultationPolicy,
    CredentialCheckBody,
    DirectoryPage,
    DirectoryProvider,
    DocumentAccessEntry,
    DocumentLink,
    DocumentMeta,
    PersonalIdTypes,
    ProfessionIn,
    ProfessionResponse,
    ProviderAuditPage,
    ApplicationChecks,
    CredentialCheckView,
    StartCheckBody,
    Vendor,
    VendorAuditPage,
    VendorCatalog,
    VendorSettings,
    VendorTestResult,
    VerificationCheck,
    VerificationFee,
    VerificationFeeSettings,
    VerificationSummary,
    VerifyBody,
    WaiveBody,
    CountryRuleIn,
    CountryRuleResponse,
    ReviewNote,
    ReviewReason,
)
from app.services import provider_audit
from app.services import physician_consultations as consultations
from app.services import provider_portal_access
from app.services import personal_id, provider_directory, provider_documents, provider_professions, provider_verification, provider_verification_fee, verification_vendors
from app.schemas.individual_form_schema import RuntimeFormResponse
from app.services import individual_form_runtime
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


# ---------------------------------------------------------------- personal ID types by country

@router.get("/id-types", response_model=PersonalIdTypes, summary="The personal IDs an applicant of a country can give, with labels and number formats")
def id_types(country: str = Query(..., min_length=2, max_length=2, description="ISO 3166-1 alpha-2"), db: Session = Depends(get_db),
             user: dict = Depends(get_current_user)):
    code = country.upper()
    rule = next((r for r in svc.list_rules(db) if r.country == code), None)
    return PersonalIdTypes(country=code, required=bool(rule and rule.requires_personal_id), id_types=personal_id.types_for(rule, code))


# ---------------------------------------------------------------- private documents

@router.post("/documents", response_model=DocumentMeta, status_code=201, summary="Upload a document to private storage",
             description="license | identity | personal_id | certificate (PDF, JPEG or PNG): send the returned `id` as license_document_id, identity_document_id, "
                         "personal_id_document_id or certificate_document_id. kind=custom is for an image, file or video field of the onboarding form: send "
                         "form_configuration_version_id and field_id too, and put the returned `id` in that field's custom_values entry.")
def upload_document(request: Request, file: UploadFile = File(...), kind: str = Form(..., description="license | identity | personal_id | certificate | custom"),
                    form_configuration_version_id: UUID | None = Form(None, description="kind=custom"),
                    field_id: str | None = Form(None, description="kind=custom: the field's id or stable_key"),
                    db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    row = provider_documents.upload(db, user, kind, file.filename, file.file, request.client.host if request.client else None,
                                    form_version_id=form_configuration_version_id, field_id=field_id)
    return provider_documents.meta(row)


@router.get("/documents/{document_id}/link", response_model=DocumentLink, summary="A short-lived link to view or download a document",
            description="The applicant (their own documents) or a Super Admin. Logged.")
def document_link(request: Request, document_id: UUID, download: bool = Query(False), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_documents.link(db, user, document_id, download=download, ip=request.client.host if request.client else None)


@router.get("/documents/{document_id}/content", include_in_schema=False)
def document_content(request: Request, document_id: UUID, expires: int = Query(...), actor: str = Query(...), disposition: str = Query("inline"),
                     signature: str = Query(...), db: Session = Depends(get_db)):
    """Opened by the browser from the signed link: the signature is the authorisation."""
    data, row = provider_documents.read(db, document_id, actor=actor, disposition=disposition, expires=expires, signature=signature,
                                        ip=request.client.host if request.client else None)
    ascii_name = "".join(c for c in row.original_name if c.isascii() and (c.isalnum() or c in "._- ")) or "document"
    headers = {"Content-Disposition": f'{disposition}; filename="{ascii_name}"', "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
               "Referrer-Policy": "no-referrer", "Accept-Ranges": "bytes"}
    wanted = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("range", "").strip())        # a video player asks for parts
    if wanted and any(wanted.groups()):
        first, last = wanted.groups()
        start = int(first) if first else max(len(data) - int(last), 0)
        end = min(int(last), len(data) - 1) if first and last else len(data) - 1
        if start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{len(data)}"})
        headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
        return Response(content=data[start:end + 1], status_code=206, media_type=row.content_type, headers=headers)
    return Response(content=data, media_type=row.content_type, headers=headers)


@router.get("/documents/{document_id}/access-log", response_model=list[DocumentAccessEntry], summary="Who uploaded, viewed or downloaded a document (Super Admin)")
def document_access_log(document_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_documents.access_log(db, user, document_id)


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


# ---------------------------------------------------------------- the configurable onboarding form

@router.get("/form-configuration/active", response_model=RuntimeFormResponse, summary="The onboarding form an applicant fills in",
            description="The published form for the profession and country (and specialty / domain / pillar when a form is restricted to them), with what the "
                        "profession and country rules require added. `source` is `default` when nothing is published.")
def active_form_configuration(profession: str = Query(..., max_length=30), country: str | None = Query(None, min_length=2, max_length=2),
                              specialty: str | None = Query(None, max_length=150), domain: str | None = Query(None, max_length=100),
                              pillar: str | None = Query(None, max_length=100), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return individual_form_runtime.active_form(db, profession=profession, country=country, specialty=specialty, domain=domain, pillar=pillar)


@router.get("/applications/{application_id}/form-configuration", response_model=RuntimeFormResponse,
            summary="The form version an application was filled with (Super Admin, or the applicant)",
            description="As published, so a submitted or approved application can be shown exactly. The applicant does not get admin-only fields.")
def application_form_configuration(application_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    app = svc.get_application(db, application_id)
    is_admin = user.get("role") == "super_admin"
    if not is_admin and str(app.user_id) != str(user.get("id")):
        raise HTTPException(status_code=404, detail={"code": "APPLICATION_NOT_FOUND", "message": "Application not found"})
    return individual_form_runtime.form_of_application(db, app, is_admin=is_admin)


# ---------------------------------------------------------------- the physician's own application

@router.get("/applications/me", response_model=ApplicationResponse, summary="My physician application")
def my_application(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    app = svc.get_mine(db, user)
    if app is None:
        raise HTTPException(status_code=404, detail={"code": "NO_APPLICATION", "message": "You have not started an application"})
    return _respond(db, app).model_copy(update={"portal_access_error": None})      # the identity service's error text is for Super Admins


@router.put("/applications/me", response_model=ApplicationResponse, summary="Save my application (a draft, or a change after the reviewer asked for one)")
def save_my_application(body: ApplicationDraft = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.save_draft(db, user, body))


@router.post("/applications/me/submit", response_model=ApplicationResponse, summary="Send my application for review")
def submit_my_application(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.submit(db, user, extract_access_token(request)))


# ---------------------------------------------------------------- consent and the verification fee (applicant)

def _mine(db: Session, user: dict):
    app = svc.get_mine(db, user)
    if app is None:
        raise HTTPException(status_code=404, detail={"code": "NO_APPLICATION", "message": "Save your details first"})
    return app


@router.get("/consent-notice", response_model=ConsentNotice, summary="What an applicant is asked to agree to for the optional checks",
            description="The purposes and the wording version. Record the applicant's choice with POST /physicians/applications/me/consents. The wording is a draft until legal approves it.")
def consent_notice(user: dict = Depends(get_current_user)):
    return provider_verification.notice()


@router.get("/applications/me/consents", response_model=list[ConsentState], summary="What I have agreed to")
def my_consents(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_verification.consents(db, _mine(db, user).id)


@router.post("/applications/me/consents", response_model=list[ConsentState], summary="Agree to one or more checks",
             description="Stores the consent (who, when, which wording version, IP). A check that needs a purpose answers 409 `CONSENT_REQUIRED` until it is given: documents are sent to the AI service only after "
                         "`ai_document_review`, a credential check needs `credential_verification` and the online check needs `online_verification`.")
def give_consent(request: Request, body: ConsentBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_verification.grant(db, user, _mine(db, user), body.purposes, request.client.host if request.client else None)


@router.delete("/applications/me/consents/{purpose}", response_model=list[ConsentState], summary="Withdraw a consent",
               description="Stops later checks of that kind. Results already stored are kept for the review.")
def withdraw_consent(purpose: str, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_verification.withdraw(db, user, _mine(db, user), purpose)


@router.get("/applications/me/verification-fee", response_model=VerificationFee, summary="What I owe for the verification of my application",
            description="`state`: not_required | unpaid | paid | waived | refunded. When unpaid, send `checkout` (purchase_type provider_verification, purchase_id = the application) to POST /payments/quote and "
                        "POST /payments. Paid once, never again for the same application, however often it is sent back for changes and resubmitted.")
def my_verification_fee(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_verification_fee.state(db, _mine(db, user))


@router.get("/verification-fee", response_model=VerificationFeeSettings, summary="The verification fee settings (Super Admin)")
def verification_fee_settings(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    svc._require_super(user)
    return provider_verification_fee.read(db)


@router.put("/verification-fee", response_model=VerificationFeeSettings, summary="Turn the verification fee on or off and set it (Super Admin)",
            description="Off by default. `amount`, `currency` (empty = the base currency), `prices_include_tax`, `collect_before` (submit | approval) and who is waived (`waived_countries`, `waived_professions`). "
                        "Tax is worked out by the normal tax engine on the platform's own tax setup. Changes are written to the finance audit log.")
def save_verification_fee(body: VerificationFeeSettings = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return provider_verification_fee.save(db, actor, body)


# ---------------------------------------------------------------- Super Admin review

@router.get("/applications", response_model=ApplicationPage, summary="Review queue (Super Admin)")
def applications(status: str | None = Query(None), country: str | None = Query(None), q: str | None = Query(None, description="Name, email or registration number"),
                 profession: str | None = Query(None, max_length=30, description="A code from GET /physicians/professions"),
                 portal_access: Literal["not_set_up", "pending", "invited", "active", "failed"] | None = Query(None, description="Where Enterprise Admin access stands"),
                 page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    rows, total = svc.list_applications(db, user, status=status, country=country, q=q, profession=profession, portal_access=portal_access, page=page,
                                        page_size=page_size)
    return ApplicationPage(items=[ApplicationListItem.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)


@router.get("/applications/{application_id}", response_model=ApplicationResponse, summary="One application with its history (Super Admin)")
def application(application_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    if user.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Only a Super Admin can review physician applications")
    return _respond(db, svc.get_application(db, application_id))


@router.post("/applications/{application_id}/approve", response_model=ApplicationResponse, summary="Approve: creates the physician's own business (Super Admin)")
def approve(application_id: UUID, request: Request, body: ReviewNote = Body(default_factory=ReviewNote), db: Session = Depends(get_db),
            user: dict = Depends(get_current_user)):
    return _respond(db, svc.approve(db, user, application_id, body.note, access_token=extract_access_token(request)))


@router.post("/applications/{application_id}/portal-access", response_model=ApplicationResponse,
             summary="Set up, or retry, Enterprise Admin access for an approved provider (Super Admin)")
def retry_portal_access(application_id: UUID, request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, provider_portal_access.retry(db, user, application_id, extract_access_token(request)))


@router.post("/applications/{application_id}/portal-access/link", response_model=ApplicationResponse,
             summary="Link an organisation made by hand in the identity service (Super Admin)")
def link_portal_access(application_id: UUID, body: PortalAccessLink, request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, provider_portal_access.link(db, user, application_id, body.identity_tenant_id, extract_access_token(request)))


@router.post("/applications/{application_id}/verify", response_model=ApplicationResponse, summary="Record the identity (KYC) and credential checks (Super Admin)",
             description="Ticks `identity_verified` / `credentials_verified` on a submitted application and writes it to the history. Approval only needs them when PROVIDER_APPROVAL_REQUIRES_VERIFICATION is on "
                         "(409 `VERIFICATION_REQUIRED` otherwise). Nothing is checked against an outside registry: a person looks at the documents.")
def verify(application_id: UUID, body: VerifyBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.verify(db, user, application_id, identity_verified=body.identity_verified, credentials_verified=body.credentials_verified, note=body.note))


@router.post("/applications/{application_id}/request-changes", response_model=ApplicationResponse, summary="Send it back to the physician with a reason (Super Admin)")
def request_changes(application_id: UUID, body: ReviewReason = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.request_changes(db, user, application_id, body.reason, body.notification_reason))


@router.post("/applications/{application_id}/reject", response_model=ApplicationResponse, summary="Reject with a reason (Super Admin)")
def reject(application_id: UUID, body: ReviewReason = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.reject(db, user, application_id, body.reason, body.notification_reason))


@router.post("/applications/{application_id}/suspend", response_model=ApplicationResponse, summary="Suspend an approved physician: no new bookings (Super Admin)")
def suspend(application_id: UUID, body: ReviewReason = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.suspend(db, user, application_id, body.reason, body.notification_reason))


@router.post("/applications/{application_id}/reinstate", response_model=ApplicationResponse, summary="Reinstate a suspended physician (Super Admin)")
def reinstate(application_id: UUID, body: ReviewNote = Body(default_factory=ReviewNote), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return _respond(db, svc.reinstate(db, user, application_id, body.note))


@router.get("/applications/{application_id}/audit", response_model=ProviderAuditPage, summary="The application's audit trail (Super Admin)",
            description="Decisions, document views and downloads, verification-fee payment events and notification attempts, newest first. Read only.")
def audit_trail(application_id: UUID, source: Literal["application", "document", "payment", "notification"] | None = Query(None),
                page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    if user.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Only a Super Admin can read the audit trail")
    return provider_audit.timeline(db, svc.get_application(db, application_id), source=source, page=page, page_size=page_size)


# ---------------------------------------------------------------- advisory checks (Super Admin)

@router.get("/applications/{application_id}/verification", response_model=VerificationSummary, summary="The advisory checks, consents and fee of an application (Super Admin)",
            description="Latest AI document review, credential check and online check with their flags, confidence, sources and reference ids. Advisory only: nothing here blocks a manual review.")
def verification(application_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    svc._require_super(user)
    return provider_verification.summary(db, svc.get_application(db, application_id))


@router.post("/applications/{application_id}/ai-check", response_model=VerificationCheck, summary="Re-run the AI document check (Super Admin)",
             description="Reads each private document with the AI service, compares it with the form here, and stores flags (blur, tampering, mismatch) and a 0-1 confidence. Advisory: if the AI service is off, "
                         "slow or declines, the check is stored as `unavailable` and this still answers 200: review by hand. 409 `CONSENT_REQUIRED` until the applicant has agreed to `ai_document_review`.")
def rerun_ai_check(application_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    svc._require_super(user)
    app = svc.get_application(db, application_id)
    return provider_verification.check_view(provider_verification.run_document_check(db, app, requested_by=UUID(str(user["id"]))))


@router.post("/applications/{application_id}/online-check", response_model=VerificationCheck, summary="Check public information about the applicant (Super Admin)",
             description="A web search by the AI service: a short summary, findings with the pages that support them, and risk flags. Only pages the search really returned are cited. Needs the applicant's "
                         "`online_verification` consent (409 otherwise). Advisory; `unavailable` when the AI service is off or fails.")
def online_check(application_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    svc._require_super(user)
    app = svc.get_application(db, application_id)
    return provider_verification.check_view(provider_verification.run_online_check(db, app, requested_by=UUID(str(user["id"]))))


@router.post("/applications/{application_id}/credential-check", response_model=VerificationCheck, summary="Record a third-party credential check (Super Admin)",
             description="Stores the answer of a registry or verification service (WES, a medical council ...) with its external `reference_id` and the applicant's consent. 409 `PROVIDER_NOT_CONFIGURED` "
                         "until PROVIDER_CREDENTIAL_PROVIDER=manual; no registry is called automatically yet.")
def credential_check(application_id: UUID, body: CredentialCheckBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    svc._require_super(user)
    app = svc.get_application(db, application_id)
    return provider_verification.check_view(provider_verification.record_credential_check(
        db, user, app, status=body.status, reference_id=body.reference_id, source=body.source, note=body.note,
        credential_type=body.credential_type, credential_track=body.credential_track))


# ---------------------------------------------------------------- verification vendors and automated checks (Super Admin)

def _super(user: dict = Depends(get_current_user)) -> dict:
    svc._require_super(user)
    return user


@router.get("/verification-vendors", response_model=VendorCatalog, summary="Verification vendors and the integrations this server has (Super Admin)",
            description="`status`: ready | disabled | not_configured (no integration connected, or a required setting is missing). Credentials are never returned: `secrets_set` names the stored ones.")
def verification_vendor_list(db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.catalog(db)


@router.get("/verification-vendors/audit", response_model=VendorAuditPage, summary="Who configured, rotated or tested a vendor (Super Admin)")
def verification_vendor_audit(vendor: str | None = Query(None, max_length=40), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                              db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.audit_list(db, vendor, page=page, page_size=page_size)


@router.put("/verification-vendors/{vendor}", response_model=Vendor, summary="Create or change a vendor (Super Admin)",
            description="Send only what changes. `secrets` is write-only and merged: a new value rotates that credential, null removes it. Empty `countries` / `professions` / "
                        "`credential_types` / `credential_tracks` mean any.")
def save_verification_vendor(vendor: str, body: VendorSettings = Body(...), db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.save(db, user, vendor, body)


@router.post("/verification-vendors/{vendor}/test", response_model=VendorTestResult, summary="Test the vendor connection (Super Admin)")
def test_verification_vendor(vendor: str, db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.test_vendor(db, user, vendor)


@router.get("/applications/{application_id}/checks", response_model=ApplicationChecks, summary="Vendors that cover this application, and every credential check (Super Admin)",
            description="Automated (`source: automated`) and hand-recorded (`source: manual`) checks, newest first. Advisory only.")
def application_checks(application_id: UUID, db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.application_checks(db, svc.get_application(db, application_id))


@router.post("/applications/{application_id}/checks", response_model=CredentialCheckView, status_code=202, summary="Start a vendor check (Super Admin)",
             description="Returns 202 with `status: pending`; poll the check. Send an `Idempotency-Key` header: the same key returns the same check. 409 codes: VENDOR_DISABLED, "
                         "VENDOR_NOT_CONFIGURED, VENDOR_NOT_SUPPORTED, CONSENT_REQUIRED, CHECK_IN_PROGRESS, IDEMPOTENCY_KEY_REUSED.")
def start_check(application_id: UUID, body: StartCheckBody = Body(...), idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=80),
                db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.start(db, user, svc.get_application(db, application_id), vendor=body.vendor, credential_type=body.credential_type,
                                      credential_track=body.credential_track, idempotency_key=idempotency_key)


@router.get("/applications/{application_id}/checks/{check_id}", response_model=CredentialCheckView, summary="One check's status and result (Super Admin)")
def read_check(application_id: UUID, check_id: UUID, db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.check_view(verification_vendors.one_check(db, application_id, check_id))


@router.post("/applications/{application_id}/checks/{check_id}/retry", response_model=CredentialCheckView, status_code=202, summary="Retry a failed check (Super Admin)",
             description="Only for an automated check in `error` or `unable_to_verify`; a new check linked by `retry_of`. 409 NOT_RETRYABLE otherwise.")
def retry_check(application_id: UUID, check_id: UUID, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=80),
                db: Session = Depends(get_db), user: dict = Depends(_super)):
    return verification_vendors.retry(db, user, svc.get_application(db, application_id), check_id, idempotency_key=idempotency_key)


@router.post("/applications/{application_id}/verification-fee/waive", response_model=VerificationFee, summary="Waive the verification fee of one application (Super Admin)",
             description="Needs a reason, which is written to the application history. 409 once the fee has been paid.")
def waive_verification_fee(application_id: UUID, body: WaiveBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    app = svc.get_application(db, application_id)
    return provider_verification_fee.waive(db, user, app, body.reason)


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
