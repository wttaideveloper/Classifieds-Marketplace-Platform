"""Self-service Enterprise setup for an approved tenant owner (replaces creating and linking the Enterprise by hand in Swagger).

Who the business is comes ONLY from the owner's session (the token's tenant claim, else the Auth service's own /tenant/me answer for that token). Nothing
in a request body names a tenant. The tenant's approval comes from Auth (its /tenant/me `status`), never from the caller.

    GET  /enterprises/me          where the business stands (state), the Enterprise when there is exactly one, and a prefill for the setup screen
    POST /enterprises/me/setup    create the business's Enterprise once; every later call returns it unchanged (safe to retry or double-submit)

Rules (all of them are tested):
    * Only the tenant owner (role admin, tenant_role tenant_owner when the session says it) can create; a provider/staff member can only read the state.
    * The tenant must be one Auth reports as active (ENTERPRISE_SETUP_TENANT_STATUSES). If Auth cannot be reached the answer is 503 (retryable), never a guess.
    * One Enterprise per business is what this path creates and what the frontend expects. A business that already has one gets it back; a business
      that already has several (the schema allows it) is told `multiple` and nothing is picked silently; a business whose only Enterprise was
      deactivated is told `deactivated` and nothing is created behind its back.
    * Concurrent submits serialise on a PostgreSQL advisory lock per tenant; the unique business email is the second guard. No schema change.
    * The business email must not belong to any other Enterprise (409 BUSINESS_EMAIL_IN_USE).
    * Which form is filled in comes from enterprise_form_gate (docs/enterprise-forms.md): while a required form is not yet chosen the state is
      `awaiting_form_assignment`, and a business given its own form sets up with /enterprises/me/setup-form.
"""
from __future__ import annotations

import logging
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.tenant_scope import caller_tenant
from app.models.enterprise_model import Enterprise
from app.schemas.enterprise_schema import (
    EnterpriseCreate,
    EnterpriseResponse,
    EnterpriseSetupPrefill,
    EnterpriseSetupRequest,
    EnterpriseSetupResult,
    EnterpriseSetupState,
    EnterpriseSetupTenant,
)
from app.services import currency_service, enterprise_form_gate as form_gate
from app.services.response_mappers import map_enterprise_write

logger = logging.getLogger(__name__)

ALLOWED_READ_ROLES = ("admin", "provider")


def _err(status_code: int, code: str, message: str, **extra) -> HTTPException:
    headers = {"Retry-After": "5"} if status_code == 503 else None
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, **extra}, headers=headers)


def _is_owner(user: dict) -> bool:
    if user.get("role") != "admin":
        return False
    tenant_role = user.get("tenant_role")
    return tenant_role is None or str(tenant_role).strip().lower().replace("-", "_") == "tenant_owner"


def _active_statuses() -> set[str]:
    return {item.strip().lower() for item in str(settings.ENTERPRISE_SETUP_TENANT_STATUSES or "").split(",") if item.strip()}


def _out(enterprise: Enterprise) -> EnterpriseResponse:
    return EnterpriseResponse.model_validate(map_enterprise_write(enterprise))


def _tenant_uuid(db: Session, user: dict, access_token: str | None) -> UUID:
    tenant = caller_tenant(db, user, access_token)
    if not tenant:
        raise _err(503, "TENANT_LOOKUP_FAILED",
                   "Your business could not be confirmed with the sign-in service. Try again in a moment; if it keeps failing, sign in again.",
                   retryable=True)
    try:
        return UUID(str(tenant))
    except ValueError:
        raise _err(403, "TENANT_NOT_RESOLVED", "Your session carries no valid business. Sign in again.")


def _enterprises_of(db: Session, tenant: UUID) -> tuple[list[Enterprise], bool]:
    """(the business's non-deleted Enterprises, whether it also has deactivated ones)."""
    rows = db.query(Enterprise).filter(Enterprise.tenant_id == tenant).order_by(Enterprise.created_at.asc(), Enterprise.id.asc()).all()
    return [row for row in rows if not row.is_deleted], any(row.is_deleted for row in rows)


def _auth_tenant(tenant: UUID, access_token: str | None) -> dict:
    """The tenant as Auth reports it, for the token's own business. Fails closed (503) when Auth does not answer."""
    from app.services.invigorate_auth_client import fetch_tenant_me_profile

    profile = fetch_tenant_me_profile(access_token) if access_token else None
    if not isinstance(profile, dict) or not profile.get("id"):
        raise _err(503, "TENANT_LOOKUP_FAILED",
                   "The sign-in service did not confirm your business. Try again in a moment; if it keeps failing, contact support.", retryable=True)
    if str(profile["id"]).lower() != str(tenant).lower():
        raise _err(403, "TENANT_MISMATCH", "Your session's business does not match the one the sign-in service reports.")
    return profile


def _prefill(profile: dict, user: dict) -> EnterpriseSetupPrefill:
    name = str(profile.get("name") or "").strip() or None
    return EnterpriseSetupPrefill(
        business_short_name=name[:100] if name else None,
        business_legal_name=name[:255] if name else None,
        business_email=(str(user.get("email")).strip() or None) if user.get("email") else None,
        primary_contact_name=(str(user.get("name")).strip() or None) if user.get("name") else None,
    )


def get_state(db: Session, user: dict, access_token: str | None) -> EnterpriseSetupState:
    if user.get("role") not in ALLOWED_READ_ROLES:
        raise _err(403, "NOT_AUTHORIZED", "Only a business owner or its staff can open this.")
    tenant = _tenant_uuid(db, user, access_token)
    live, has_deactivated = _enterprises_of(db, tenant)

    if len(live) == 1:
        return EnterpriseSetupState(state="ready", tenant=EnterpriseSetupTenant(id=tenant), enterprise=_out(live[0]))
    if len(live) > 1:
        return EnterpriseSetupState(state="multiple", reason="MULTIPLE_ENTERPRISES", tenant=EnterpriseSetupTenant(id=tenant),
                                    enterprises=[_out(row) for row in live])
    if has_deactivated:
        return EnterpriseSetupState(state="deactivated", reason="ENTERPRISE_DEACTIVATED", tenant=EnterpriseSetupTenant(id=tenant))

    profile = _auth_tenant(tenant, access_token)
    info = EnterpriseSetupTenant(id=tenant, name=profile.get("name"), status=profile.get("status"))
    if str(profile.get("status") or "").strip().lower() not in _active_statuses():
        return EnterpriseSetupState(state="tenant_not_active", reason="TENANT_NOT_ACTIVE", tenant=info)
    owner = _is_owner(user)
    form, _ = form_gate.decide(db, tenant, profile)
    if form == form_gate.WAITING:
        form_gate.record_waiting(db, tenant, profile, str(user.get("email") or "").strip() or None if owner else None)
        return EnterpriseSetupState(state="awaiting_form_assignment", reason="FORM_ASSIGNMENT_PENDING", tenant=info, form_type=None)
    return EnterpriseSetupState(state="setup_required", setup_allowed=owner, reason=None if owner else "OWNER_REQUIRED",
                                tenant=info, prefill=_prefill(profile, user), form_type="form" if form == form_gate.ASSIGNED else "basic")


def _lock_tenant(db: Session, tenant: UUID) -> None:
    """Serialise concurrent setups of one business. PostgreSQL only (other engines are single-writer test setups); released on commit/rollback."""
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"enterprise-setup:{tenant}"})


def _email_taken(db: Session, email: str) -> bool:
    return db.query(Enterprise.id).filter(func.lower(Enterprise.business_email) == email.lower()).first() is not None


def require_setup_state(db: Session, user: dict, access_token: str | None) -> EnterpriseSetupState:
    """The owner's state when setup can go ahead (`setup_required`) or is already done (`ready`); anything else is refused."""
    if not _is_owner(user):
        raise _err(403, "OWNER_REQUIRED", "Only the business owner can set up the Enterprise.")
    state = get_state(db, user, access_token)
    if state.state == "multiple":
        raise _err(409, "MULTIPLE_ENTERPRISES", "This business has more than one Enterprise; choose one instead of creating another.",
                   enterprise_ids=[str(item.id) for item in state.enterprises])
    if state.state == "deactivated":
        raise _err(409, "ENTERPRISE_DEACTIVATED", "This business's Enterprise was deactivated. Contact support to restore it.")
    if state.state == "tenant_not_active":
        raise _err(403, "TENANT_NOT_ACTIVE", "Your business is not active yet, so its Enterprise cannot be set up.",
                   tenant_status=state.tenant.status if state.tenant else None)
    if state.state == "awaiting_form_assignment":
        raise _err(409, "FORM_ASSIGNMENT_PENDING", "Your setup form has not been chosen yet. Try again once the platform team has done it.")
    return state


def already_set_up(state: EnterpriseSetupState) -> EnterpriseSetupResult:
    return EnterpriseSetupResult(created=False, enterprise=state.enterprise)


def setup(db: Session, user: dict, access_token: str | None, body: EnterpriseSetupRequest) -> tuple[EnterpriseSetupResult, bool]:
    """Returns (result, created). `created` False means the business already had its Enterprise and nothing in `body` was applied."""
    state = require_setup_state(db, user, access_token)
    if state.state == "ready":
        return already_set_up(state), False
    if state.form_type == "form":
        raise _err(409, "ASSIGNED_FORM_REQUIRED", "Your business has its own setup form: use /enterprises/me/setup-form.")

    def done(enterprise: Enterprise) -> None:
        from app.services import enterprise_form_setup

        if form_gate.assignment_of(db, state.tenant.id) is not None:
            enterprise_form_setup.complete(db, user, state.tenant.id, enterprise, None, {}, body.model_dump(mode="json", exclude_none=True))

    return create_once(db, user, state, body, on_create=done)


def create_once(db: Session, user: dict, state: EnterpriseSetupState, body: EnterpriseSetupRequest, *, columns: dict | None = None,
                on_create=None) -> tuple[EnterpriseSetupResult, bool]:
    """Creates the business's Enterprise once. `on_create(enterprise)` runs in the same transaction, after it has its id."""
    tenant = state.tenant.id
    if body.base_currency:
        body.base_currency = currency_service.require_active_currency(db, body.base_currency).code
    if _email_taken(db, str(body.business_email)):
        raise _err(409, "BUSINESS_EMAIL_IN_USE", "That business email already belongs to an Enterprise. Use a different one.")

    _lock_tenant(db, tenant)
    live, _ = _enterprises_of(db, tenant)           # another submit may have won while this one waited for the lock
    if len(live) == 1:
        db.rollback()                              # releases the lock
        return EnterpriseSetupResult(created=False, enterprise=_out(live[0])), False
    if len(live) > 1:
        db.rollback()
        raise _err(409, "MULTIPLE_ENTERPRISES", "This business has more than one Enterprise; choose one instead of creating another.",
                   enterprise_ids=[str(item.id) for item in live])

    data = body.model_dump()
    data["status"] = settings.ENTERPRISE_SELF_SETUP_STATUS
    if state.prefill and state.prefill.primary_contact_name:
        data["primary_contact_name"] = state.prefill.primary_contact_name
    payload = EnterpriseCreate(**data).model_dump()
    payload["tenant_id"] = tenant                  # from the session, never from the body
    if payload.get("website") and not payload.get("website_url"):
        payload["website_url"] = payload["website"]
    payload.update(columns or {})
    enterprise = Enterprise(**payload)
    db.add(enterprise)
    try:
        if on_create is not None:
            db.flush()
            on_create(enterprise)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        live, _ = _enterprises_of(db, tenant)
        if len(live) == 1:
            return EnterpriseSetupResult(created=False, enterprise=_out(live[0])), False
        raise _err(409, "BUSINESS_EMAIL_IN_USE", "That business email already belongs to an Enterprise. Use a different one.")
    db.refresh(enterprise)
    logger.info("Enterprise %s created for tenant %s by its owner %s (self-service setup)", enterprise.id, tenant, user.get("id"))
    return EnterpriseSetupResult(created=True, enterprise=_out(enterprise)), True
