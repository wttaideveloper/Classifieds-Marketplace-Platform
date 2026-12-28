"""Enterprise setup with the assigned form: assigning forms, filling one in once, and viewing and editing it afterwards.

Built-in fields are saved on the Enterprise record. Custom values are kept with the business's assignment, never on the public Enterprise, and
are read and edited with the form version they were saved with, even after the form is deactivated or retired.

Who may do what:
    Super Admin                 manage forms and assignments; view and edit any Enterprise's details
    Enterprise owner            set up once; view and edit their own Enterprise's details
    Enterprise Admin (tenant)   view and edit their own Enterprise's details; not set up
    staff, providers, customers none of these
"""
from __future__ import annotations

import logging
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.catalog_access import resolve_catalog_role
from app.core.tenant_scope import caller_tenant
from app.form_builder import legacy_sections, projection
from app.form_builder.fields import is_empty, validate_value
from app.models.enterprise_form_model import (
    EnterpriseFormAssignment as Assignment,
    EnterpriseFormConfiguration as Configuration,
    EnterpriseFormConfigurationVersion as Version,
    EnterpriseFormHistory as History,
)
from app.models.enterprise_model import Enterprise
from app.schemas.enterprise_schema import EnterpriseSetupRequest
from app.services import currency_service, enterprise_form_gate as gate, enterprise_form_service as forms, enterprise_onboarding
from app.services import training_form_rules as rules
from app.services.enterprise_form_registry import (
    BASIC_KEYS,
    DOMAIN_REQUIRED_CORE_KEYS,
    IMAGE_KEYS,
    REGISTRY_BY_KEY,
    URL_KEYS,
    build_default_sections,
)
from app.services.super_admin_identity import resolve_platform_super_admin_user
from app.utils.html_sanitize import clean_html

logger = logging.getLogger(__name__)


def _err(status_code: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, **extra})


def _actor(user: dict) -> str:
    return str(user.get("id") or user.get("email") or "")


def _history(db: Session, tenant: UUID, action: str, user: dict, *, enterprise_id=None, before=None, after=None) -> None:
    db.add(History(tenant_id=tenant, enterprise_id=enterprise_id, actor_id=_actor(user), action=action, before=before, after=after))


# ---------------------------------------------------------------- the form of a version

def _sections(db: Session, version_id: UUID | None, *, basic_only: bool) -> list[dict]:
    """The stored sections of a version. Without one: the built-in fields (only the basic four at setup, all of them for an existing Enterprise)."""
    if version_id is not None:
        return db.get(Version, version_id).sections or []
    sections = build_default_sections()
    for field in (f for s in sections for f in s["fields"]):
        field["is_enabled"] = field["core_key"] in BASIC_KEYS or not basic_only
    return sections


def _definition(sections: list[dict]) -> dict:
    return legacy_sections.to_common(sections, registry=REGISTRY_BY_KEY, domain_required=DOMAIN_REQUIRED_CORE_KEYS, include_disabled=False)


def _rendered(db: Session, definition: dict) -> dict:
    """The definition as the screen needs it, with the currency choices filled in."""
    out = projection.project_form(definition, "enterprise_admin")
    for field in (f for s in out["sections"] for f in s["fields"]):
        if field["key"] == "base_currency":
            field["options"] = [{"value": c.code, "label": f"{c.code} - {c.name}"} for c in currency_service.list_currencies(db)]
    return out


def _form_info(db: Session, row: Assignment | None) -> dict | None:
    if row is None or row.version_id is None:
        return None
    version, config = db.get(Version, row.version_id), db.get(Configuration, row.configuration_id)
    return {"configuration_id": config.id, "version_id": version.id, "version": version.version, "name": config.name, "status": config.status, "is_active": bool(config.is_active)}


# ---------------------------------------------------------------- checking values

def _clean_values(db: Session, sections: list[dict], sent: dict, current: dict | None) -> dict:
    """The stored form of the values sent. `current` is what is already saved (None at setup, when every field is checked)."""
    fields = {f["key"]: f for s in _definition(sections)["sections"] for f in s["fields"]}
    errors: list[dict] = [{"field": k, "code": "UNKNOWN_FIELD", "message": f"'{k}' is not a field of this form"} for k in sent if k not in fields]
    merged = {**(current or {}), **sent}
    core = {k: v for k, v in merged.items() if k in REGISTRY_BY_KEY}
    custom = {k: v for k, v in merged.items() if k not in REGISTRY_BY_KEY}
    shown = rules.visibility(sections, core, custom)
    shown_before = rules.visibility(sections, {k: v for k, v in (current or {}).items() if k in REGISTRY_BY_KEY},
                                    {k: v for k, v in (current or {}).items() if k not in REGISTRY_BY_KEY})
    ids = {f.get("core_key") or f.get("stable_key"): f["id"] for s in sections for f in s.get("fields") or []}
    cleaned: dict = {}
    for key, field in fields.items():
        visible = shown.get(ids.get(key), True)
        newly_shown = current is not None and visible and not shown_before.get(ids.get(key), True)
        if not (current is None or key in sent or newly_shown):
            continue
        if not visible:
            cleaned[key] = None
            continue
        value = merged.get(key)
        if isinstance(value, str):
            value = value.strip()
        if is_empty(value):
            if field["required"]:
                errors.append({"field": key, "code": "REQUIRED", "message": f"{field['label']} is required"})
            cleaned[key] = None
        elif key == "base_currency":
            try:
                cleaned[key] = currency_service.require_active_currency(db, str(value)).code
            except HTTPException as exc:
                errors.append({"field": key, "code": "INVALID_OPTION", "message": str(exc.detail)})
        else:
            cleaned[key] = validate_value(field, value, key, errors, sanitize_html=clean_html)
            if field["required"] and is_empty(cleaned[key]) and not any(e["field"].startswith(key) for e in errors):
                errors.append({"field": key, "code": "REQUIRED", "message": f"{field['label']} is required"})
    if errors:
        raise _err(422, "INVALID_VALUES", errors[0]["message"], errors=errors)
    return cleaned


def _columns(values: dict) -> dict:
    """The built-in values as Enterprise columns."""
    out = {}
    for key, value in values.items():
        if key not in REGISTRY_BY_KEY:
            continue
        if key in URL_KEYS and isinstance(value, dict):
            value = value.get("url")
        if key in IMAGE_KEYS and isinstance(value, list):
            value = value[0]["url"] if value else None
        out[key] = value
    if "website" in out:
        out["website_url"] = out["website"]
    return out


def _values_of(enterprise: Enterprise, row: Assignment | None, sections: list[dict]) -> dict:
    custom = (row.custom_values if row is not None else None) or {}
    out = {}
    for field in (f for s in _definition(sections)["sections"] for f in s["fields"]):
        key = field["key"]
        if key not in REGISTRY_BY_KEY:
            out[key] = custom.get(key)
            continue
        value = getattr(enterprise, key, None)
        if value and key in URL_KEYS:
            value = {"url": value}
        if value and key in IMAGE_KEYS:
            value = [{"url": value}]
        out[key] = value
    return out


def _require_free_email(db: Session, email: str, *, own: UUID | None) -> None:
    query = db.query(Enterprise.id).filter(func.lower(Enterprise.business_email) == email.lower())
    if own is not None:
        query = query.filter(Enterprise.id != own)
    if query.first() is not None:
        raise _err(409, "BUSINESS_EMAIL_IN_USE", "That business email already belongs to an Enterprise. Use a different one.")


# ---------------------------------------------------------------- setup

def setup_form(db: Session, user: dict, access_token: str | None) -> dict:
    """What the setup screen renders."""
    state = enterprise_onboarding.get_state(db, user, access_token)
    out = {"state": state.state, "setup_allowed": state.setup_allowed, "reason": state.reason, "form": None, "definition": None, "prefill": {},
           "enterprise_id": state.enterprise.id if state.enterprise else None}
    if state.state != "setup_required":
        return out
    row = gate.assignment_of(db, state.tenant.id)
    sections = _sections(db, row.version_id if row else None, basic_only=True)
    definition = _definition(sections)
    keys = {f["key"] for s in definition["sections"] for f in s["fields"]}
    prefill = state.prefill.model_dump() if state.prefill else {}
    return {**out, "form": _form_info(db, row), "definition": _rendered(db, definition), "prefill": {k: v for k, v in prefill.items() if k in keys and v}}


def submit(db: Session, user: dict, access_token: str | None, version_id: UUID | None, values: dict):
    """Creates the Enterprise from the assigned form, once. Returns (result, created)."""
    state = enterprise_onboarding.require_setup_state(db, user, access_token)
    if state.state == "ready":
        return enterprise_onboarding.already_set_up(state), False
    tenant = state.tenant.id
    row = gate.assignment_of(db, tenant)
    assigned = row.version_id if row else None
    if version_id != assigned:
        raise _err(409, "FORM_VERSION_MISMATCH", "The form for your business changed. Load it again.", version_id=str(assigned) if assigned else None)
    sections = _sections(db, assigned, basic_only=True)
    cleaned = _clean_values(db, sections, values, None)
    columns = _columns(cleaned)
    try:
        body = EnterpriseSetupRequest(**{k: v for k, v in columns.items() if k in EnterpriseSetupRequest.model_fields and v is not None})
    except ValidationError as exc:
        errors = [{"field": str(e["loc"][0]), "code": "INVALID_FORMAT", "message": e["msg"]} for e in exc.errors()]
        raise _err(422, "INVALID_VALUES", errors[0]["message"], errors=errors)
    custom = {k: v for k, v in cleaned.items() if k not in REGISTRY_BY_KEY and v is not None}
    extra = {k: v for k, v in columns.items() if k not in EnterpriseSetupRequest.model_fields and v is not None}

    def save(enterprise: Enterprise) -> None:          # in the same transaction as the Enterprise, under the business's lock
        complete(db, user, tenant, enterprise, assigned, custom, cleaned)

    return enterprise_onboarding.create_once(db, user, state, body, columns=extra, on_create=save)


def complete(db: Session, user: dict, tenant: UUID, enterprise: Enterprise, version_id: UUID | None, custom: dict, values: dict) -> None:
    """Records that setup is done. Refuses if the form was reassigned while it was being filled in."""
    row = gate.assignment_of(db, tenant)
    if (row.version_id if row else None) != version_id:
        raise _err(409, "FORM_VERSION_MISMATCH", "The form for your business changed. Load it again.")
    if row is None:
        row = Assignment(tenant_id=tenant)
        db.add(row)
    row.status, row.enterprise_id, row.completed_at, row.custom_values, row.updated_by = "completed", enterprise.id, datetime.utcnow(), custom, _actor(user)
    _history(db, tenant, "setup", user, enterprise_id=enterprise.id, after={"values": values, "version_id": str(version_id) if version_id else None})


# ---------------------------------------------------------------- details, afterwards

def _enterprise_for(db: Session, user: dict, access_token: str | None, enterprise_id: UUID) -> Enterprise:
    enterprise = db.query(Enterprise).filter(Enterprise.id == enterprise_id, Enterprise.is_deleted.is_(False)).first()
    if user.get("role") != "super_admin":
        own = (enterprise is not None and enterprise.tenant_id is not None and resolve_catalog_role(user) == "admin"
               and str(caller_tenant(db, user, access_token) or "").lower() == str(enterprise.tenant_id).lower())
        if not own and not resolve_platform_super_admin_user(user, access_token=access_token):
            raise _err(403, "NOT_AUTHORIZED", "Only this business's owner or Enterprise Admin, or a Super Admin, can open these details.")
    if enterprise is None:
        raise _err(404, "ENTERPRISE_NOT_FOUND", "Enterprise not found")
    return enterprise


def _row_of(db: Session, enterprise: Enterprise) -> Assignment | None:
    row = gate.assignment_of(db, enterprise.tenant_id) if enterprise.tenant_id else None
    return row if row is not None and row.enterprise_id == enterprise.id else None


def _details(db: Session, enterprise: Enterprise, row: Assignment | None) -> dict:
    sections = _sections(db, row.version_id if row else None, basic_only=False)
    return {"enterprise_id": enterprise.id, "tenant_id": enterprise.tenant_id, "form": _form_info(db, row), "definition": _rendered(db, _definition(sections)),
            "values": _values_of(enterprise, row, sections), "updated_at": row.updated_at if row else None}


def details(db: Session, user: dict, access_token: str | None, enterprise_id: UUID) -> dict:
    enterprise = _enterprise_for(db, user, access_token, enterprise_id)
    return _details(db, enterprise, _row_of(db, enterprise))


def edit(db: Session, user: dict, access_token: str | None, enterprise_id: UUID, version_id: UUID | None, values: dict) -> dict:
    """Changes only the fields sent; null clears one."""
    enterprise = _enterprise_for(db, user, access_token, enterprise_id)
    if enterprise.tenant_id:
        enterprise_onboarding._lock_tenant(db, enterprise.tenant_id)          # two edits at once must not lose each other's values
    row = _row_of(db, enterprise)
    saved = row.version_id if row else None
    if version_id is not None and version_id != saved:
        raise _err(409, "FORM_VERSION_MISMATCH", "These details use another form version. Load them again.", version_id=str(saved) if saved else None)
    sections = _sections(db, saved, basic_only=False)
    current = _values_of(enterprise, row, sections)
    cleaned = _clean_values(db, sections, values, current)
    columns = _columns(cleaned)
    if columns.get("business_email"):
        _require_free_email(db, columns["business_email"], own=enterprise.id)
    before = {k: current.get(k) for k in cleaned}
    for name, value in columns.items():
        setattr(enterprise, name, value)
    custom = {k: v for k, v in cleaned.items() if k not in REGISTRY_BY_KEY}
    if custom and row is not None:
        row.custom_values = {k: v for k, v in {**(row.custom_values or {}), **custom}.items() if v is not None}
    try:
        db.flush()
    except IntegrityError:          # the email was taken between the check above and the save
        db.rollback()
        raise _err(409, "BUSINESS_EMAIL_IN_USE", "That business email already belongs to an Enterprise. Use a different one.")
    after = _values_of(enterprise, row, sections)
    changed = [k for k in cleaned if before.get(k) != after.get(k)]
    if changed:
        if row is not None:
            row.updated_at, row.updated_by = datetime.utcnow(), _actor(user)
        _history(db, enterprise.tenant_id or enterprise.id, "edited", user, enterprise_id=enterprise.id,
                 before={k: before.get(k) for k in changed}, after={k: after.get(k) for k in changed})
    db.commit()
    return _details(db, enterprise, row)


def history(db: Session, user: dict, access_token: str | None, enterprise_id: UUID) -> list[dict]:
    enterprise = _enterprise_for(db, user, access_token, enterprise_id)
    rows = db.query(History).filter(History.enterprise_id == enterprise.id).order_by(History.created_at.asc()).all()
    return [_history_out(r) for r in rows]


def _history_out(row: History) -> dict:
    return {"action": row.action, "actor_id": row.actor_id, "before": row.before, "after": row.after, "created_at": row.created_at}


# ---------------------------------------------------------------- assignment (Super Admin)

def _assignment_out(db: Session, row: Assignment) -> dict:
    return {"tenant_id": row.tenant_id, "status": row.status, "form_type": None if row.status == "awaiting_assignment" else ("form" if row.version_id else "basic"),
            "form": _form_info(db, row), "enterprise_id": row.enterprise_id, "business_name": row.business_name, "contact_email": row.contact_email,
            "requested_at": row.requested_at, "assigned_by": row.assigned_by, "assigned_at": row.assigned_at, "completed_at": row.completed_at}


def _has_enterprise(db: Session, tenant: UUID) -> bool:
    return db.query(Enterprise.id).filter(Enterprise.tenant_id == tenant).first() is not None


def _target(db: Session, form: str | None, configuration_id: UUID | None) -> Configuration | None:
    if form == "basic":
        return None
    if form == "default":
        config = db.query(Configuration).filter(Configuration.scope == "global", Configuration.is_active.is_(True), Configuration.status != "retired").first()
        if config is None:
            raise _err(409, "NO_DEFAULT_FORM", "No default form is active. Activate one, or choose a form.")
        return config
    config = forms._get_config_or_404(db, configuration_id)
    if not config.is_active or config.status == "retired" or forms._get_published_version(db, config.id) is None:
        raise _err(409, "FORM_NOT_ASSIGNABLE", "Only an active, published form can be assigned")
    return config


def assign(db: Session, user: dict, tenant_id: UUID, body) -> dict:
    """Chooses (or changes) a business's setup form, until it completes setup. Safe to retry: sending the same form again keeps its version."""
    enterprise_onboarding._lock_tenant(db, tenant_id)
    row = gate.assignment_of(db, tenant_id)
    if row is not None and row.status == "completed":
        raise _err(409, "SETUP_ALREADY_COMPLETED", "This business has completed setup; its form cannot be changed")
    if _has_enterprise(db, tenant_id):
        raise _err(409, "ENTERPRISE_ALREADY_EXISTS", "This business already has an Enterprise; no setup form is needed")
    config = _target(db, body.form, body.configuration_id)
    version = forms._get_published_version(db, config.id) if config else None
    if row is None:
        row = Assignment(tenant_id=tenant_id, status="awaiting_assignment")
        db.add(row)
    was_assigned = row.status == "assigned"
    before = {"configuration_id": str(row.configuration_id) if row.configuration_id else None, "version_id": str(row.version_id) if row.version_id else None}
    if was_assigned and config is not None and row.configuration_id == config.id and not body.use_latest_version:
        version = db.get(Version, row.version_id)
    row.business_name = body.business_name or row.business_name
    row.contact_email = body.contact_email or row.contact_email
    unchanged = was_assigned and row.configuration_id == (config.id if config else None) and row.version_id == (version.id if version else None)
    if not unchanged:
        row.status, row.configuration_id, row.version_id = "assigned", config.id if config else None, version.id if version else None
        row.assigned_by, row.assigned_at = _actor(user), datetime.utcnow()
        _history(db, tenant_id, "reassigned" if was_assigned else "assigned", user, before=before if was_assigned else None,
                 after={"configuration_id": str(config.id) if config else None, "version_id": str(version.id) if version else None})
    db.commit()
    return _assignment_out(db, row)


def register_basic(db: Session, user: dict, tenant_ids: list[UUID]) -> dict:
    """For businesses approved before forms were required: they keep the basic form. Anything already assigned or set up is left alone."""
    registered, skipped = [], []
    for tenant in dict.fromkeys(tenant_ids):
        row = gate.assignment_of(db, tenant)
        if row is not None and row.status != "awaiting_assignment":
            skipped.append({"tenant_id": tenant, "reason": "SETUP_ALREADY_COMPLETED" if row.status == "completed" else "ALREADY_ASSIGNED"})
        elif _has_enterprise(db, tenant):
            skipped.append({"tenant_id": tenant, "reason": "ENTERPRISE_ALREADY_EXISTS"})
        else:
            if row is None:
                row = Assignment(tenant_id=tenant)
                db.add(row)
            row.status, row.assigned_by, row.assigned_at = "assigned", _actor(user), datetime.utcnow()
            _history(db, tenant, "assigned", user, after={"configuration_id": None, "version_id": None})
            registered.append(tenant)
            db.flush()
    db.commit()
    return {"registered": registered, "skipped": skipped}


def list_assignments(db: Session, *, status: str | None, page: int, page_size: int) -> tuple[list[dict], int]:
    """Oldest waiting first. A business that got an Enterprise some other way is no longer pending, so it is left out unless completed."""
    has_enterprise = db.query(Enterprise.id).filter(Enterprise.tenant_id == Assignment.tenant_id).exists()
    query = db.query(Assignment).filter((Assignment.status == "completed") | ~has_enterprise)
    if status:
        query = query.filter(Assignment.status == status)
    total = query.count()
    rows = query.order_by(func.coalesce(Assignment.requested_at, Assignment.assigned_at, Assignment.completed_at).asc(), Assignment.tenant_id).offset((page - 1) * page_size).limit(page_size).all()
    return [_assignment_out(db, r) for r in rows], total


def get_assignment(db: Session, tenant_id: UUID) -> dict:
    row = gate.assignment_of(db, tenant_id)
    if row is None:
        raise _err(404, "ASSIGNMENT_NOT_FOUND", "No form has been chosen for this business and it has not asked for one")
    rows = db.query(History).filter(History.tenant_id == tenant_id).order_by(History.created_at.asc()).all()
    return {**_assignment_out(db, row), "history": [_history_out(r) for r in rows if r.action in ("assigned", "reassigned", "setup")]}
