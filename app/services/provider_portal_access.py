"""Enterprise Admin access for an approved individual provider: an organisation in the identity service with them as `tenant_owner`, whose id Marketplace then
uses for their business.

Approval only marks the application `pending`; the work runs after the commit, is retried by the `portal_access` job, and ends in `invited` (waiting for the
first sign-in), `active`, or `failed` (Super Admins are told). Creating organisations is off until PROVIDER_PORTAL_PROVISIONING_ENABLED. Linking an
organisation that was made by hand works either way: it only reads from the identity service.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import inspect, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.database import Base
from app.models.enterprise_model import Enterprise
from app.models.physician_model import PhysicianApplication, PhysicianApplicationEvent
from app.services import identity_provisioning_client as identity
from app.services import provider_notifications
from app.services.identity_provisioning_client import IdentityError

logger = logging.getLogger(__name__)

PENDING, INVITED, ACTIVE, FAILED = "pending", "invited", "active", "failed"
OWNER_ROLE = "tenant_owner"
LEASE = timedelta(minutes=3)                    # how long one attempt keeps others away; longer than its calls can take
RECHECK_INVITED = timedelta(hours=1)


def enabled() -> bool:
    return settings.PROVIDER_PORTAL_PROVISIONING_ENABLED


def slug_for(application_id) -> str:
    """The same application always asks for the same slug, so a retry finds what an earlier try made."""
    return f"provider-{UUID(str(application_id)).hex}"


def _now() -> datetime:
    return datetime.utcnow()


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _event(db: Session, app: PhysicianApplication, action: str, actor: dict | None, note: str) -> None:
    """In the history the applicant can read too: never the identity service's error text."""
    db.add(PhysicianApplicationEvent(application_id=app.id, action=action, from_status=app.status, to_status=app.status,
                                     actor_id=UUID(str(actor["id"])) if actor and actor.get("id") else None,
                                     actor_role=(actor or {}).get("role") or "system", note=note))


# ------------------------------------------------------------- one attempt at a time

def _claim(db: Session, application_id: UUID) -> bool:
    now = _now()
    taken = db.query(PhysicianApplication).filter(
        PhysicianApplication.id == application_id,
        or_(PhysicianApplication.portal_access_locked_until.is_(None), PhysicianApplication.portal_access_locked_until < now),
    ).update({PhysicianApplication.portal_access_locked_until: now + LEASE}, synchronize_session=False)
    db.commit()
    return taken == 1


def _release(db: Session, application_id: UUID) -> None:
    db.query(PhysicianApplication).filter(PhysicianApplication.id == application_id).update(
        {PhysicianApplication.portal_access_locked_until: None}, synchronize_session=False)
    db.commit()


# ------------------------------------------------------------- the identity tenant id

def move_tenant(db: Session, old: UUID, new: UUID) -> int:
    """Everything Marketplace holds for this one-person business moves to the identity service's tenant id. The caller commits. Returns the rows changed."""
    inspector = inspect(db.connection())
    existing = set(inspector.get_table_names())
    moved = 0
    for table in Base.metadata.sorted_tables:
        if table.name not in existing or "tenant_id" not in table.c:
            continue
        if "tenant_id" not in {c["name"] for c in inspector.get_columns(table.name)}:
            continue
        moved += db.execute(table.update().where(table.c.tenant_id == old).values(tenant_id=new)).rowcount or 0
    coupons = Base.metadata.tables.get("pay_coupons")
    if coupons is not None and coupons.name in existing:             # the one place a tenant id is kept in a list
        for row in db.execute(coupons.select().where(coupons.c.tenant_ids.isnot(None))).mappings().all():
            ids = row["tenant_ids"]
            if isinstance(ids, list) and str(old) in ids:
                db.execute(coupons.update().where(coupons.c.id == row["id"]).values(tenant_ids=[str(new) if i == str(old) else i for i in ids]))
                moved += 1
    return moved


def _owner_membership(app: PhysicianApplication, members: list[dict]) -> dict:
    owners = [m for m in members if str(m.get("role", "")).lower() == OWNER_ROLE]
    mine = next((m for m in owners if str(m.get("userId", "")).lower() == str(app.user_id).lower()), None)
    if mine is not None:
        return mine
    if owners:
        raise IdentityError("The organisation's owner in the identity service is a different account from the applicant's", retryable=False)
    raise IdentityError("The organisation has no tenant_owner membership for the applicant yet")


def _verify_and_link(db: Session, app: PhysicianApplication, tenant_id: UUID, access_token: str | None) -> str:
    """Only a tenant whose owner is the applicant is ever linked. Returns `active` or `invited`."""
    if db.query(Enterprise.id).filter(Enterprise.tenant_id == tenant_id, Enterprise.id != app.enterprise_id).first() is not None:
        raise IdentityError("That organisation already belongs to another business in Marketplace", retryable=False)
    membership = str(_owner_membership(app, identity.tenant_members(tenant_id, access_token)).get("membershipStatus", "")).lower()
    if membership not in ("active", "pending", "invited"):
        raise IdentityError(f"The applicant's membership is {membership or 'unknown'}", retryable=False)
    if app.tenant_id != tenant_id:
        moved = move_tenant(db, app.tenant_id, tenant_id)
        logger.info("provider %s moved to identity tenant %s (%s rows)", app.id, tenant_id, moved)
        db.refresh(app)
    app.identity_tenant_id = tenant_id
    return ACTIVE if membership == "active" else INVITED


def _create_or_find(app: PhysicianApplication, actor_id, access_token: str | None) -> UUID:
    slug = slug_for(app.id)
    tenant = identity.find_tenant_by_slug(slug, access_token)
    if tenant is None:
        owner = identity.find_user(app.user_id, access_token)
        if owner is None or not owner.get("email"):
            # never the application's e-mail: the applicant can change it, and the invitation makes its reader the owner
            raise IdentityError("The applicant's sign-in account was not found in the identity service", retryable=False)
        tenant = identity.create_tenant({
            "actorUserId": str(actor_id), "ownerEmail": owner["email"], "ownerFullName": (app.full_name or "")[:255], "ownerPhone": (app.phone or "")[:30],
            "tenantName": (app.full_name or slug)[:255], "tenantSlug": slug, "country": app.country or "",
            "industryType": settings.PROVIDER_IDENTITY_INDUSTRY_TYPE, "companySize": settings.PROVIDER_IDENTITY_COMPANY_SIZE,
            "plan": settings.PROVIDER_IDENTITY_PLAN, "module": settings.PROVIDER_IDENTITY_MODULE,
        }, access_token)
    elif tenant.get("isDeleted") or tenant.get("deactivatedAt"):
        raise IdentityError("The applicant's organisation was deactivated or deleted in the identity service", retryable=False)
    try:
        return UUID(str(tenant["id"]))
    except (KeyError, ValueError):
        raise IdentityError("The identity service sent an organisation without a usable id") from None


# ------------------------------------------------------------- outcomes

def _succeed(db: Session, app: PhysicianApplication, status: str, actor: dict | None) -> None:
    changed = app.portal_access_status != status
    app.portal_access_status, app.portal_access_error, app.portal_access_checked_at = status, None, _now()
    app.portal_access_next_attempt_at = _now() + RECHECK_INVITED if status == INVITED else None
    if changed:
        _event(db, app, f"portal_access_{status}", actor,
               "Enterprise Admin access is ready" if status == ACTIVE else "Enterprise Admin access was set up and waits for the first sign-in")
    db.commit()
    if changed:
        provider_notifications.portal_access_ready(app.id, status)


def _fail(db: Session, app: PhysicianApplication, exc: IdentityError, actor: dict | None, access_token: str | None, *, alert: bool) -> None:
    app.portal_access_error, app.portal_access_checked_at = str(exc)[:500], _now()
    if app.portal_access_status in (INVITED, ACTIVE) and exc.retryable:     # a check that could not be made does not undo what was confirmed
        app.portal_access_next_attempt_at = _now() + RECHECK_INVITED if app.portal_access_status == INVITED else None
        db.commit()
        return
    app.portal_access_attempts = (app.portal_access_attempts or 0) + 1
    give_up = not exc.retryable or app.portal_access_attempts >= settings.PROVIDER_PORTAL_MAX_ATTEMPTS
    if give_up:
        app.portal_access_status, app.portal_access_next_attempt_at = FAILED, None
        _event(db, app, "portal_access_failed", actor, "Enterprise Admin access could not be set up")
    else:
        app.portal_access_status = PENDING
        app.portal_access_next_attempt_at = _now() + timedelta(minutes=min(5 * 2 ** (app.portal_access_attempts - 1), 360))
    db.commit()
    if give_up and alert:
        provider_notifications.portal_access_failed(app.id, access_token=access_token)


def attempt(db: Session, application_id: UUID, *, actor: dict | None = None, access_token: str | None = None) -> bool:
    """One try. `actor` is the Super Admin who pressed Retry; without one it is automatic. False when another attempt holds it."""
    if not _claim(db, application_id):
        return False
    try:
        app = db.get(PhysicianApplication, application_id)
        db.refresh(app)
        if app.status != "approved":
            return True
        try:
            tenant_id = app.identity_tenant_id or _create_or_find(app, (actor or {}).get("id") or app.reviewed_by, access_token)
            _succeed(db, app, _verify_and_link(db, app, tenant_id, access_token), actor)
        except IdentityError as exc:
            db.rollback()
            app = db.get(PhysicianApplication, application_id)
            _fail(db, app, exc, actor, access_token, alert=actor is None)    # a Super Admin who pressed Retry already sees the answer
        except Exception:
            db.rollback()
            logger.exception("portal access for application %s failed", application_id)
            app = db.get(PhysicianApplication, application_id)
            _fail(db, app, IdentityError("Unexpected error; see the server log"), actor, access_token, alert=actor is None)
        return True
    finally:
        db.rollback()
        _release(db, application_id)


def _run_in_background(application_id: str, access_token: str | None) -> None:
    from app.db.database import SessionLocal

    with SessionLocal() as db:
        attempt(db, UUID(application_id), access_token=access_token)


def start(application_id, access_token: str | None) -> None:
    """Call after the approval has been committed."""
    provider_notifications._dispatch(_run_in_background, str(application_id), access_token)


def run_due(db: Session, access_token: str | None = None, limit: int = 20) -> dict:
    """The job: applications still waiting for access, and invitations not yet accepted."""
    if not enabled():
        return {"skipped": "portal provisioning is off"}
    ids = [row[0] for row in db.query(PhysicianApplication.id).filter(
        PhysicianApplication.status == "approved", PhysicianApplication.portal_access_status.in_((PENDING, INVITED)),
        PhysicianApplication.portal_access_next_attempt_at <= _now(),
    ).order_by(PhysicianApplication.portal_access_next_attempt_at).limit(limit).all()]
    return {"attempted": sum(attempt(db, application_id, access_token=access_token) for application_id in ids)}


# ------------------------------------------------------------- Super Admin

def _application(db: Session, actor: dict, application_id: UUID, allowed: tuple[str, ...]) -> PhysicianApplication:
    if actor.get("role") != "super_admin":
        raise _err(403, "SUPER_ADMIN_ONLY", "Only a Super Admin can manage Enterprise Admin access")
    app = db.get(PhysicianApplication, application_id)
    if app is None:
        raise _err(404, "APPLICATION_NOT_FOUND", "Application not found")
    if app.status not in allowed:
        raise _err(409, "NOT_APPROVED", f"This application is {app.status}")
    return app


def retry(db: Session, actor: dict, application_id: UUID, access_token: str | None) -> PhysicianApplication:
    app = _application(db, actor, application_id, ("approved",))
    if not enabled():
        raise _err(409, "PORTAL_PROVISIONING_OFF", "Automatic provisioning is off. Create the organisation in the identity service and link it instead")
    app.portal_access_attempts = 0
    db.commit()
    if not attempt(db, application_id, actor=actor, access_token=access_token):
        raise _err(409, "PORTAL_ACCESS_IN_PROGRESS", "Access is being set up right now; try again in a few minutes")
    return db.get(PhysicianApplication, application_id)


def link(db: Session, actor: dict, application_id: UUID, tenant_id: UUID, access_token: str | None) -> PhysicianApplication:
    """The manual route: the organisation was made in the identity service; check the applicant owns it and move the business to its id."""
    app = _application(db, actor, application_id, ("approved", "suspended"))
    if app.identity_tenant_id is not None and app.identity_tenant_id != tenant_id:
        raise _err(409, "ALREADY_LINKED", "This provider is already linked to another organisation")
    if not _claim(db, application_id):
        raise _err(409, "PORTAL_ACCESS_IN_PROGRESS", "Access is being set up right now; try again in a few minutes")
    try:
        app = db.get(PhysicianApplication, application_id)
        db.refresh(app)
        try:
            status = _verify_and_link(db, app, tenant_id, access_token)
        except IdentityError as exc:
            db.rollback()
            raise _err(502 if exc.retryable else 422, "PORTAL_LINK_FAILED", str(exc))
        _event(db, app, "portal_access_linked", actor, "Enterprise Admin access was linked by a Super Admin")
        _succeed(db, app, status, actor)
        return app
    finally:
        db.rollback()
        _release(db, application_id)
