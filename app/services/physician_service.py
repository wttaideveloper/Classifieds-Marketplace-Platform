"""Individual physician onboarding.

    draft --submit--> submitted --approve--> approved <--suspend / reinstate--> suspended
                         |  \\--request changes--> changes_requested --submit--> submitted
                         \\--reject--> rejected (the physician may start a new application)

Approval (Super Admin only) creates the physician's one-person Enterprise (business_category 'individual_practitioner', status approved, its own tenant), so
services, bookings, payments, invoices and settlements work unchanged. The licence is reviewed by a person: nothing here checks it against a registry.
"""
from __future__ import annotations

import re
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.enterprise_model import Enterprise
from app.core.config import settings
from app.models.physician_model import (
    EDITABLE, PHYSICIAN_CATEGORY, PhysicianApplication, PhysicianApplicationEvent, PhysicianCountryRule, ProviderDocument,
)
from app.services import individual_form_runtime, kyc_crypto, personal_id, provider_documents, provider_notifications, provider_portal_access, provider_professions, provider_verification, provider_verification_fee

UPLOAD_PREFIX = "/api/v1/uploads/"
REQUIRED = (("full_name", "Full name"), ("email", "Email"), ("phone", "Phone"), ("specialty", "Specialty"), ("qualification", "Qualification"),
            ("registration_authority", "Issuing authority"), ("registration_number", "Registration number"))
CREDENTIAL_FIELDS = ("registration_authority", "registration_number")
DOCUMENT_FIELDS = {"license_document_id": "license", "identity_document_id": "identity", "personal_id_document_id": "personal_id",
                   "certificate_document_id": "certificate"}
# what a recorded check was about: changing any of it clears the check, so it has to be made again
IDENTITY_EVIDENCE = ("full_name", "country", "identity_document_url", "identity_document_id", "personal_id_document_id", "personal_id_type",
                     "personal_id_hash", "personal_id_expires_on")
CREDENTIAL_EVIDENCE = ("full_name", "country", "profession", "qualification", "registration_authority", "registration_number", "registration_issued_on",
                       "registration_expires_on", "license_document_url", "license_document_id", "certification_name", "issuing_organization",
                       "certification_issued_on", "certification_expires_on", "certificate_document_id")


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"message": message, "code": code, **extra})


def _now() -> datetime:
    return datetime.utcnow()


def _clean(value) -> str | None:
    text = " ".join(str(value).split()) if value is not None else ""
    return text or None


def number_key(value) -> str | None:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper()) or None


def _uuid(value) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Invalid user identity")


# ---------------------------------------------------------------- country rules (Super Admin)

def list_rules(db: Session, *, include_inactive: bool = False) -> list[PhysicianCountryRule]:
    query = db.query(PhysicianCountryRule)
    if not include_inactive:
        query = query.filter(PhysicianCountryRule.active.is_(True))
    return query.order_by(PhysicianCountryRule.country_name).all()


def save_rule(db: Session, actor, country: str, body) -> PhysicianCountryRule:
    if actor.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Only a Super Admin can change country rules")
    code = (country or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", code):
        raise _err(422, "INVALID_COUNTRY", "Use a two-letter country code, e.g. IN")
    if body.number_pattern:
        try:
            re.compile(body.number_pattern)
        except re.error:
            raise _err(422, "INVALID_PATTERN", "number_pattern is not a valid regular expression")
    for item in body.id_types:
        if item.pattern:
            try:
                re.compile(item.pattern)
            except re.error:
                raise _err(422, "INVALID_PATTERN", f"The pattern of '{item.code}' is not a valid regular expression")
    if len({item.code for item in body.id_types}) != len(body.id_types):
        raise _err(422, "DUPLICATE_ID_TYPE", "Each ID type needs its own code")
    keys = [f.key for f in body.extra_fields]
    if len(set(keys)) != len(keys):
        raise _err(422, "DUPLICATE_EXTRA_FIELD", "Each extra field needs its own key")
    row = db.get(PhysicianCountryRule, code) or PhysicianCountryRule(country=code)
    for name in ("country_name", "authority_label", "number_label", "number_pattern", "requires_expiry", "requires_license_document", "requires_identity_document", "active"):
        setattr(row, name, getattr(body, name))
    row.extra_fields = [f.model_dump() for f in body.extra_fields]
    if "requires_personal_id" in body.model_fields_set or row.requires_personal_id is None:      # a form that does not know these leaves them alone
        row.requires_personal_id = body.requires_personal_id
    if "id_types" in body.model_fields_set:
        row.id_types = [item.model_dump() for item in body.id_types] or None
    row.updated_by = str(actor.get("id"))
    db.add(row)
    db.commit()
    return row


def _active_rule(db: Session, country: str | None) -> PhysicianCountryRule | None:
    rule = db.get(PhysicianCountryRule, country) if country else None
    return rule if rule is not None and rule.active else None


# ---------------------------------------------------------------- the physician's own application

def _live(db: Session, user_id: UUID) -> PhysicianApplication | None:
    return db.query(PhysicianApplication).filter(PhysicianApplication.user_id == user_id, PhysicianApplication.status != "rejected").first()


def get_mine(db: Session, user: dict) -> PhysicianApplication | None:
    user_id = _uuid(user.get("id"))
    return _live(db, user_id) or (db.query(PhysicianApplication).filter(PhysicianApplication.user_id == user_id)
                                  .order_by(PhysicianApplication.created_at.desc()).first())


def _event(db: Session, app: PhysicianApplication, action: str, actor: dict | None, *, from_status=None, note=None) -> None:
    db.add(PhysicianApplicationEvent(application_id=app.id, action=action, from_status=from_status, to_status=app.status,
                                     actor_id=_uuid(actor["id"]) if actor and actor.get("id") else None, actor_role=(actor or {}).get("role") or "system", note=note))


def _check_licence_free(db: Session, app: PhysicianApplication) -> None:
    if not (app.country and app.registration_number_key):
        return
    with db.no_autoflush:                       # the unique index would otherwise answer first, with a 500
        other = db.query(PhysicianApplication.id).filter(PhysicianApplication.country == app.country, PhysicianApplication.registration_number_key == app.registration_number_key,
                                                         PhysicianApplication.status != "rejected", PhysicianApplication.id != app.id).first()
    if other is not None:
        db.rollback()                           # nothing of this request is kept
        raise _err(409, "LICENSE_ALREADY_REGISTERED", "This registration number is already on another application")


def _check_id_free(db: Session, app: PhysicianApplication) -> None:
    if not app.personal_id_hash:
        return
    with db.no_autoflush:
        other = db.query(PhysicianApplication.id).filter(PhysicianApplication.personal_id_hash == app.personal_id_hash,
                                                         PhysicianApplication.status != "rejected", PhysicianApplication.id != app.id).first()
    if other is not None:
        db.rollback()
        raise _err(409, "ID_ALREADY_REGISTERED", "This ID number is already registered on another application")


def _clear_personal_id(app: PhysicianApplication) -> None:
    app.personal_id_type = app.personal_id_number_enc = app.personal_id_masked = app.personal_id_hash = None
    app.personal_id_expires_on = None


def _set_personal_id(db: Session, app: PhysicianApplication, data: dict, country_changed: bool) -> None:
    if country_changed and app.personal_id_hash and "personal_id_number" not in data:
        _clear_personal_id(app)                                     # an ID belongs to the country it was checked against
    if "personal_id_expires_on" in data:
        app.personal_id_expires_on = data["personal_id_expires_on"]
    if "personal_id_number" not in data:
        if "personal_id_type" in data and data["personal_id_type"] != app.personal_id_type:
            if app.personal_id_hash:
                raise _err(422, "ID_NUMBER_REQUIRED", "Enter the number again when you change the ID type")
            app.personal_id_type = data["personal_id_type"]
        return
    number = personal_id.normalise(data["personal_id_number"])
    if not number:
        _clear_personal_id(app)
        return
    code = data.get("personal_id_type") or app.personal_id_type
    if not app.country:
        raise _err(422, "COUNTRY_REQUIRED", "Choose the country before entering an ID")
    definition = personal_id.find(_active_rule(db, app.country), app.country, code)
    if definition is None:
        raise _err(422, "INVALID_ID_TYPE", "Choose an ID type offered for this country (GET /physicians/id-types)")
    if not personal_id.matches(definition, number):
        raise _err(422, "INVALID_ID_NUMBER", f"{definition['label']} is not in the expected format")
    app.personal_id_type, app.personal_id_masked = code, personal_id.mask(number)
    app.personal_id_number_enc = kyc_crypto.encrypt_text(number, f"personal-id:{app.id}")
    app.personal_id_hash = kyc_crypto.blind_index(f"{app.country}|{code}|{number}")


def _attach_documents(db: Session, app: PhysicianApplication, data: dict) -> None:
    for field, kind in DOCUMENT_FIELDS.items():
        if field not in data:
            continue
        document_id = data[field]
        if document_id is not None:
            row = db.get(ProviderDocument, document_id)
            if row is None or row.user_id != app.user_id or row.kind != kind:
                raise _err(422, "DOCUMENT_NOT_FOUND", f"{field}: upload the file with POST /physicians/documents (kind={kind}) and send its id")
            if field in ("license_document_id", "identity_document_id"):
                setattr(app, field.replace("_id", "_url"), None)    # the private file replaces the older public one
        setattr(app, field, document_id)


def save_draft(db: Session, user: dict, body) -> PhysicianApplication:
    if user.get("role") == "super_admin":
        raise HTTPException(status_code=403, detail="A Super Admin does not apply as a physician")
    user_id = _uuid(user.get("id"))
    app = _live(db, user_id)
    if app is None:
        app = PhysicianApplication(id=uuid4(), user_id=user_id, status="draft", full_name=_clean(user.get("name")) if "@" not in str(user.get("name") or "") else None,
                                   email=_clean(user.get("email")), created_at=_now(), updated_at=_now())
        db.add(app)
        db.flush()
        _event(db, app, "created", user)
    elif app.status not in EDITABLE:
        raise _err(409, "APPLICATION_NOT_EDITABLE", f"This application is {app.status} and cannot be edited")
    data = body.model_dump(exclude_unset=True)
    form_data = {key: data.pop(key) for key in ("form_configuration_version_id", "custom_values") if key in data}
    if data.get("profession"):
        provider_professions.require_active(db, data["profession"])
    for field in ("license_document_url", "identity_document_url"):
        url = data.get(field)
        if not url or url == getattr(app, field):
            continue
        if not str(url).startswith(UPLOAD_PREFIX) or ".." in str(url):
            raise _err(422, "DOCUMENT_NOT_UPLOADED", f"{field} must be an uploaded file, not an outside address")
        if not settings.PROVIDER_ALLOW_PUBLIC_DOCUMENT_URLS:
            raise _err(422, "DOCUMENT_UPLOAD_REQUIRED", f"{field} is no longer accepted: upload the file with POST /physicians/documents and send its id")
    before = {name: getattr(app, name) for name in set(IDENTITY_EVIDENCE) | set(CREDENTIAL_EVIDENCE)}
    country_before = app.country
    country = data.get("country", app.country)
    if country and country != app.country and _active_rule(db, country) is None:
        raise _err(422, "COUNTRY_NOT_SUPPORTED", "Registration in this country is not open yet")
    for field, value in data.items():
        if field in DOCUMENT_FIELDS or field.startswith("personal_id_"):
            continue                                                # handled below, with their own checks
        if field == "profession":
            app.profession = data["profession"] or "physician"
        elif field in ("registration_issued_on", "registration_expires_on", "certification_issued_on", "certification_expires_on", "years_experience",
                       "country", "extra", "linkedin_url"):
            setattr(app, field, value)
        elif field in ("license_document_url", "identity_document_url"):
            setattr(app, field, value or None)
        elif field == "bio":
            setattr(app, field, (str(value).strip() or None) if value is not None else None)
        else:
            setattr(app, field, _clean(value))
    if "extra" in data and data["extra"] is not None:
        rule = _active_rule(db, app.country)
        allowed = {f["key"] for f in (rule.extra_fields or [])} if rule else set()
        unknown = sorted(set(data["extra"]) - allowed)
        if unknown:
            raise _err(422, "UNKNOWN_EXTRA_FIELD", f"Not asked for in this country: {', '.join(unknown)}")
        app.extra = {k: _clean(v) for k, v in data["extra"].items() if _clean(v)}
    if "registration_number" in data or "country" in data:
        app.registration_number_key = number_key(app.registration_number)
    _attach_documents(db, app, data)
    _set_personal_id(db, app, data, bool(country_before) and app.country != country_before)
    _check_licence_free(db, app)
    _check_id_free(db, app)
    individual_form_runtime.save(db, app, form_data)                     # after profession, country and specialty: they decide the form
    if any(getattr(app, name) != before[name] for name in IDENTITY_EVIDENCE):
        app.identity_verified_at = None
    if any(getattr(app, name) != before[name] for name in CREDENTIAL_EVIDENCE):
        app.credentials_verified_at = None
    app.updated_at = _now()
    _event(db, app, "saved", user)
    db.commit()
    return app


def missing_fields(db: Session, app: PhysicianApplication) -> list[dict]:
    """Everything a submit would still refuse, as [{field, message}]: the platform's rules and then the published onboarding form's."""
    return individual_form_runtime.apply_to_missing(db, app, _platform_missing(db, app))


def _platform_missing(db: Session, app: PhysicianApplication) -> list[dict]:
    out: list[dict] = []
    if not app.country:
        return [{"field": "country", "message": "Choose the country you are registered in"}]
    rule = _active_rule(db, app.country)
    if rule is None:
        return [{"field": "country", "message": "Registration in this country is not open yet"}]
    credentials = provider_professions.requires_credentials(db, app.profession)
    for field, label in REQUIRED:
        if not credentials and field in CREDENTIAL_FIELDS:
            continue                                            # a coach or trainer has no licence to give; they are identified by an identity document
        if not _clean(getattr(app, field)):
            out.append({"field": field, "message": f"{label} is required"})
    if app.email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", app.email):
        out.append({"field": "email", "message": "Enter a valid email address"})
    if app.registration_number and rule.number_pattern:
        try:
            ok = re.fullmatch(rule.number_pattern, app.registration_number) is not None
        except re.error:
            ok = True
        if not ok:
            out.append({"field": "registration_number", "message": f"{rule.number_label} is not in the expected format"})
    today = _now().date()
    if credentials and rule.requires_expiry and not app.registration_expires_on:
        out.append({"field": "registration_expires_on", "message": "The registration's expiry date is required"})
    if app.registration_expires_on and app.registration_expires_on <= today:
        out.append({"field": "registration_expires_on", "message": "This registration has expired"})
    if app.registration_issued_on and app.registration_issued_on > today:
        out.append({"field": "registration_issued_on", "message": "The issue date is in the future"})
    if app.registration_issued_on and app.registration_expires_on and app.registration_expires_on < app.registration_issued_on:
        out.append({"field": "registration_expires_on", "message": "The expiry date is before the issue date"})
    if credentials and rule.requires_license_document and not (app.license_document_url or app.license_document_id):
        out.append({"field": "license_document_url", "message": "Upload your registration certificate"})
    if (rule.requires_identity_document or not credentials) and not (app.identity_document_url or app.identity_document_id or app.personal_id_document_id):
        out.append({"field": "identity_document_url", "message": "Upload an identity document"})       # the field name the forms already use
    if rule.requires_personal_id:
        for field, column, label in (("personal_id_type", "personal_id_type", "ID type"), ("personal_id_number", "personal_id_hash", "ID number")):
            if not getattr(app, column):
                out.append({"field": field, "message": f"{label} is required"})
    if app.personal_id_type:
        definition = personal_id.find(rule, app.country, app.personal_id_type)
        if definition is None:
            out.append({"field": "personal_id_type", "message": "This ID type is not accepted for this country"})
        else:
            if definition.get("document_required", True) and not app.personal_id_document_id:
                out.append({"field": "personal_id_document_id", "message": f"Upload your {definition['label']} document"})
            if definition.get("requires_expiry") and not app.personal_id_expires_on:
                out.append({"field": "personal_id_expires_on", "message": "The ID's expiry date is required"})
    if app.personal_id_expires_on and app.personal_id_expires_on <= today:
        out.append({"field": "personal_id_expires_on", "message": "This ID has expired"})
    if not credentials and settings.PROVIDER_CERTIFICATION_REQUIRED:       # identity alone is not enough to practise
        for field, message in (("certification_name", "Certification name is required"), ("issuing_organization", "Issuing organisation is required"),
                               ("certification_issued_on", "The certification's issue date is required"), ("certificate_document_id", "Upload your certificate")):
            if not getattr(app, field):
                out.append({"field": field, "message": message})
    if app.certification_issued_on and app.certification_issued_on > today:
        out.append({"field": "certification_issued_on", "message": "The issue date is in the future"})
    if app.certification_expires_on and app.certification_expires_on <= today:
        out.append({"field": "certification_expires_on", "message": "This certification has expired"})
    for extra in (rule.extra_fields or []) if credentials else []:           # the country's extra fields are registration details: a coach has none
        if extra.get("required") and not (app.extra or {}).get(extra["key"]):
            out.append({"field": f"extra.{extra['key']}", "message": f"{extra['label']} is required"})
    return out


def submit(db: Session, user: dict, access_token: str | None = None) -> PhysicianApplication:
    app = _live(db, _uuid(user.get("id")))
    if app is None:
        raise _err(404, "NO_APPLICATION", "Save your details first")
    app = db.query(PhysicianApplication).filter_by(id=app.id).with_for_update().first()
    if app.status not in EDITABLE:
        raise _err(409, "APPLICATION_NOT_EDITABLE", f"This application is {app.status}")
    missing = missing_fields(db, app)
    if missing:
        raise _err(422, "APPLICATION_INCOMPLETE", "The application is not complete", errors=missing)
    _check_licence_free(db, app)
    _check_id_free(db, app)
    provider_verification_fee.require_cleared(db, app, "submit")       # 402 until paid or waived; once paid it is never asked again, however often it is sent back
    individual_form_runtime.finalize(db, app)                          # fixes the form version; answers to hidden fields are dropped
    before = app.status
    app.status, app.submitted_at, app.updated_at = "submitted", _now(), _now()
    _event(db, app, "submitted", user, from_status=before)
    db.commit()
    provider_notifications.notify(app.id, "submitted", access_token=access_token)
    provider_verification.run_in_background(app.id)                    # advisory document review; never waited for
    return app


# ---------------------------------------------------------------- Super Admin review

def _require_super(actor: dict) -> None:
    if actor.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Only a Super Admin can review physician applications")


def get_application(db: Session, application_id: UUID, *, lock: bool = False) -> PhysicianApplication:
    query = db.query(PhysicianApplication).filter(PhysicianApplication.id == application_id)
    app = (query.with_for_update().first() if lock else query.first())
    if app is None:
        raise _err(404, "APPLICATION_NOT_FOUND", "Application not found")
    return app


def list_applications(db: Session, actor: dict, *, status: str | None, country: str | None, q: str | None, page: int, page_size: int,
                      profession: str | None = None, portal_access: str | None = None) -> tuple[list, int]:
    _require_super(actor)
    query = db.query(PhysicianApplication).filter(PhysicianApplication.status != "draft")          # a draft is the physician's own until submitted
    if status:
        query = query.filter(PhysicianApplication.status == status)
    if country:
        query = query.filter(PhysicianApplication.country == country.upper())
    if profession:
        query = query.filter(PhysicianApplication.profession == profession.strip().lower())
    if portal_access == "not_set_up":
        query = query.filter(PhysicianApplication.status.in_(("approved", "suspended")), PhysicianApplication.portal_access_status.is_(None))
    elif portal_access:
        query = query.filter(PhysicianApplication.portal_access_status == portal_access)
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(func.lower(PhysicianApplication.full_name).like(like), func.lower(PhysicianApplication.email).like(like),
                                 func.lower(PhysicianApplication.registration_number).like(like)))
    total = query.count()
    rows = query.order_by(PhysicianApplication.submitted_at.desc().nullslast(), PhysicianApplication.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return rows, total


def _move(db: Session, app: PhysicianApplication, actor: dict, to: str, action: str, note: str | None) -> None:
    before = app.status
    app.status, app.reviewed_by, app.reviewed_at, app.review_note, app.updated_at = to, _uuid(actor["id"]), _now(), note, _now()
    _event(db, app, action, actor, from_status=before, note=note)


def request_changes(db: Session, actor: dict, application_id: UUID, reason: str, notification_reason: str | None = None) -> PhysicianApplication:
    _require_super(actor)
    app = get_application(db, application_id, lock=True)
    if app.status != "submitted":
        raise _err(409, "NOT_UNDER_REVIEW", f"This application is {app.status}")
    told = _safe_reason(app, notification_reason)
    _move(db, app, actor, "changes_requested", "changes_requested", reason.strip())
    db.commit()
    provider_notifications.notify(app.id, "changes_requested", reason=told)
    return app


def reject(db: Session, actor: dict, application_id: UUID, reason: str, notification_reason: str | None = None) -> PhysicianApplication:
    _require_super(actor)
    app = get_application(db, application_id, lock=True)
    if app.status not in ("submitted", "changes_requested"):
        raise _err(409, "NOT_UNDER_REVIEW", f"This application is {app.status}")
    told = _safe_reason(app, notification_reason)
    _move(db, app, actor, "rejected", "rejected", reason.strip())
    db.commit()
    provider_notifications.notify(app.id, "rejected", reason=told)
    return app


def _safe_reason(app: PhysicianApplication, text: str | None) -> str | None:
    """The reviewer's text that is e-mailed to the applicant: no links, addresses, record ids, long numbers, or their licence / ID number."""
    text = _clean(text)
    if not text:
        return None
    digits = re.sub(r"(?<=\d)[\s\-./]+(?=\d)", "", re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text))        # "12 34 56" is one number; a date is not
    compact = number_key(text) or ""
    own = [key for key in (app.registration_number_key, number_key(provider_verification._personal_id(app))) if key and len(key) >= 4]
    if (re.search(r"https?:|www\.|://|/api/|/uploads/|@|\b[0-9a-f]{8}-[0-9a-f]{4}-", text, re.I) or re.search(r"\d{5,}", digits)
            or any(key in compact for key in own)):
        raise _err(422, "UNSAFE_NOTIFICATION_REASON", "notification_reason is e-mailed to the applicant: leave out ID and licence numbers, links and e-mail addresses")
    return text


def approve(db: Session, actor: dict, application_id: UUID, note: str | None, *, access_token: str | None = None) -> PhysicianApplication:
    _require_super(actor)
    app = get_application(db, application_id, lock=True)
    if app.status != "submitted":
        raise _err(409, "NOT_UNDER_REVIEW", f"This application is {app.status}")
    missing = missing_fields(db, app)                           # the licence may have expired, or the country closed, since it was submitted
    if missing:
        raise _err(409, "APPLICATION_NO_LONGER_VALID", "The application no longer meets the country's requirements", errors=missing)
    _check_licence_free(db, app)                                # again at approval, not only when saved and submitted
    _check_id_free(db, app)
    if settings.PROVIDER_APPROVAL_REQUIRES_VERIFICATION:
        pending = []
        has_identity = app.identity_document_url or app.identity_document_id or app.personal_id_document_id or app.personal_id_hash
        if not app.identity_verified_at and (has_identity or not provider_professions.requires_credentials(db, app.profession)):
            pending.append({"field": "identity_verified", "message": "Check the identity document and record it with POST .../verify"})
        if not app.credentials_verified_at and (provider_professions.requires_credentials(db, app.profession) or app.certificate_document_id):
            pending.append({"field": "credentials_verified", "message": "Check the registration and certificate and record it with POST .../verify"})
        if pending:
            raise _err(409, "VERIFICATION_REQUIRED", "The identity and credential checks have not been recorded", errors=pending)
    provider_verification_fee.require_cleared(db, app, "approval")      # only when the fee is collected before approval
    if db.query(Enterprise.id).filter(func.lower(Enterprise.business_email) == app.email.lower()).first() is not None:
        raise _err(409, "BUSINESS_EMAIL_IN_USE", "A business already uses this email address")
    enterprise = Enterprise(id=uuid4(), tenant_id=uuid4(), business_short_name=app.full_name[:100], business_legal_name=app.full_name, business_email=app.email,
                            business_phone=app.phone, business_description=app.bio, business_category=PHYSICIAN_CATEGORY, registration_number=app.registration_number,
                            primary_contact_name=app.full_name, primary_contact_title=(app.specialty or provider_professions.label(db, app.profession))[:100], status="active")
    db.add(enterprise)
    db.flush()
    app.tenant_id, app.enterprise_id = enterprise.tenant_id, enterprise.id
    _move(db, app, actor, "approved", "approved", (note or "").strip() or None)
    if provider_portal_access.enabled():
        app.portal_access_status, app.portal_access_next_attempt_at = provider_portal_access.PENDING, _now()    # committed with the approval: never lost
    db.commit()
    provider_notifications.notify(app.id, "approved")
    if provider_portal_access.enabled():
        provider_portal_access.start(app.id, access_token)
    return app


def verify(db: Session, actor: dict, application_id: UUID, *, identity_verified: bool | None, credentials_verified: bool | None, note: str | None) -> PhysicianApplication:
    """Record the reviewer's identity (KYC) and credential checks. Setting one false clears it. Only while the application is under review."""
    _require_super(actor)
    app = get_application(db, application_id, lock=True)
    if app.status != "submitted":
        raise _err(409, "NOT_UNDER_REVIEW", f"This application is {app.status}")
    if identity_verified is not None:
        app.identity_verified_at = _now() if identity_verified else None
    if credentials_verified is not None:
        app.credentials_verified_at = _now() if credentials_verified else None
    app.verified_by = _uuid(actor.get("id"))
    app.updated_at = _now()
    _event(db, app, "verified", actor, note=(note or "").strip() or f"identity={'yes' if app.identity_verified_at else 'no'}, credentials={'yes' if app.credentials_verified_at else 'no'}")
    db.commit()
    return app


def suspend(db: Session, actor: dict, application_id: UUID, reason: str, notification_reason: str | None = None) -> PhysicianApplication:
    _require_super(actor)
    app = get_application(db, application_id, lock=True)
    if app.status != "approved":
        raise _err(409, "NOT_APPROVED", f"This application is {app.status}")
    told = _safe_reason(app, notification_reason)
    _set_enterprise_status(db, app, "inactive")
    _move(db, app, actor, "suspended", "suspended", reason.strip())
    db.commit()
    provider_notifications.notify(app.id, "suspended", reason=told)
    return app


def reinstate(db: Session, actor: dict, application_id: UUID, note: str | None) -> PhysicianApplication:
    _require_super(actor)
    app = get_application(db, application_id, lock=True)
    if app.status != "suspended":
        raise _err(409, "NOT_SUSPENDED", f"This application is {app.status}")
    if app.registration_expires_on and app.registration_expires_on <= _now().date():
        raise _err(409, "LICENSE_EXPIRED", "The registration has expired. The physician must send a new one before they can be reinstated")
    if app.certification_expires_on and app.certification_expires_on <= _now().date():
        raise _err(409, "CERTIFICATION_EXPIRED", "The certification has expired. A renewed one is needed before reinstating")
    if app.personal_id_expires_on and app.personal_id_expires_on <= _now().date():
        raise _err(409, "PERSONAL_ID_EXPIRED", "The personal ID has expired. A renewed one is needed before reinstating")
    _set_enterprise_status(db, app, "active")
    _move(db, app, actor, "approved", "reinstated", (note or "").strip() or None)
    db.commit()
    provider_notifications.notify(app.id, "reinstated")
    return app


def _set_enterprise_status(db: Session, app: PhysicianApplication, status: str) -> None:
    enterprise = db.get(Enterprise, app.enterprise_id) if app.enterprise_id else None
    if enterprise is not None:
        enterprise.status = status


def tenant_for_user(db: Session, user_id) -> UUID | None:
    """The tenant of an APPROVED physician (the identity service does not know about it). A suspended physician still has theirs: what they may do is
    decided by their enterprise's status."""
    try:
        uid = UUID(str(user_id))
    except (ValueError, TypeError):
        return None
    row = db.query(PhysicianApplication.tenant_id).filter(PhysicianApplication.user_id == uid, PhysicianApplication.status.in_(("approved", "suspended")),
                                                          PhysicianApplication.tenant_id.isnot(None)).first()
    return row[0] if row else None


# ---------------------------------------------------------------- views

def view(db: Session, app: PhysicianApplication, *, history: bool = True) -> dict:
    editable = app.status in EDITABLE
    missing = missing_fields(db, app) if editable else []
    events = (db.query(PhysicianApplicationEvent).filter_by(application_id=app.id).order_by(PhysicianApplicationEvent.created_at).all() if history else [])
    hidden = ("personal_id_number_enc", "personal_id_hash", "personal_id_masked")
    columns = {c.name: getattr(app, c.name) for c in app.__table__.columns if c.name not in hidden}
    form_id, form_version_id, custom_values, custom_documents = individual_form_runtime.answers(db, app)
    ids = [value for value in (getattr(app, field) for field in DOCUMENT_FIELDS) if value] + [UUID(str(value)) for value in custom_documents]
    documents = [provider_documents.meta(row) for row in db.query(ProviderDocument).filter(ProviderDocument.id.in_(ids)).all()] if ids else []
    return {**columns, "form_configuration_id": form_id, "form_configuration_version_id": form_version_id, "custom_values": custom_values,
            "portal_access": app.portal_access, "personal_id_number_masked": app.personal_id_masked, "documents": documents, "profession_label": provider_professions.label(db, app.profession),
            "identity_verified": app.identity_verified_at is not None, "credentials_verified": app.credentials_verified_at is not None, "verification_fee": provider_verification_fee.state(db, app), "can_edit": editable, "can_submit": editable and not missing, "missing": missing, "history": events}
