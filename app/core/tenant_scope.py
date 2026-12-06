"""Single-tenant enforcement for what an Enterprise Admin (or Provider) creates.

The caller's business is ALWAYS derived on the server (the token's tenant claim, else the enterprise recorded for the user, else the identity
service lookup: resolve_auth_tenant_id_with_db). Nothing the request body says can widen it. A creation (Training, Event) must satisfy all of:

    enterprise_id   an enterprise of the caller's business               otherwise 403 (404 when it does not exist at all)
    location_id     a location of that enterprise (or, when the listing
                    names no enterprise, of one of the caller's)         otherwise 403 / 404
    tenant_id       never trusted and never a reason to refuse: a tenant_id in the body is ignored and the listing is saved under the caller's
                    business (an existing contract: "a tenant in the body never wins")

A caller whose business cannot be determined gets 403 (never a pass). A Super Admin is not single-tenant and passes through (the create endpoints do
not offer it, so this only serves internal callers). Same rule as `validate_catalog_write` for Products and Services and `require_training_owner`
for managing a Training.
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.auth_context import resolve_auth_tenant_id_with_db
from app.models.enterprise_model import Enterprise
from app.models.location_model import EnterpriseLocation

NOT_YOURS = "Not authorized for this enterprise/tenant"


def caller_tenant(db: Session, current_user: dict | None, access_token: str | None = None) -> str | None:
    """The caller's business id as the server knows it, or None. Never read from the request body."""
    if not current_user:
        return None
    try:
        value = resolve_auth_tenant_id_with_db(db, current_user, access_token=access_token)
    except Exception:
        return None
    return str(value) if value else None


def enforce_single_tenant(db: Session, current_user: dict | None, *, enterprise: Enterprise | None, location_id=None, supplied_tenant_id=None,
                          access_token: str | None = None, known_tenant: str | None = None) -> str | None:
    """Raises 403 unless everything named belongs to the caller's own business. Returns the caller's tenant id (None for a Super Admin or an internal call)."""
    if current_user is None:
        return None                                    # an internal caller that is not acting for a user keeps its own contract
    role = str(current_user.get("role") or "").lower()
    if role == "super_admin":
        return None
    if role not in ("admin", "provider"):
        raise HTTPException(status_code=403, detail="Not authorized")
    tenant = known_tenant or caller_tenant(db, current_user, access_token)      # known_tenant: already derived once in this request (it can call the identity service)
    if not tenant:
        raise HTTPException(status_code=403, detail="Your business could not be determined. Sign in again")
    if enterprise is not None and str(enterprise.tenant_id) != tenant:
        raise HTTPException(status_code=403, detail=NOT_YOURS)
    if location_id is not None:
        location = db.query(EnterpriseLocation).filter(EnterpriseLocation.id == location_id, EnterpriseLocation.is_deleted.is_(False)).first()
        if location is None:
            if enterprise is None:                      # a listing that names no enterprise needs a real location of the caller's
                raise HTTPException(status_code=404, detail="Location not found")
            # with an enterprise the caller's own "location not found for this enterprise" check answers
        else:
            owner = db.query(Enterprise).filter(Enterprise.id == location.enterprise_id).first()
            if owner is None or str(owner.tenant_id) != tenant:
                raise HTTPException(status_code=403, detail=NOT_YOURS)      # another business's location is refused outright, never "not found"
    return tenant
