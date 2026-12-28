"""Shared Product/Service access policy, derived only from authenticated claims."""
import logging
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.auth_context import resolve_auth_tenant_id_with_db
from app.core.config import settings
from app.core.dependencies import bearer_scheme, get_current_user, get_web_session_cookie_token
from app.db.database import get_db
from app.models.enterprise_model import Enterprise
from app.services.super_admin_identity import profile_status_is_active

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CatalogAccess:
    role: str
    tenant_id: UUID | None = None
    provider_user_id: UUID | None = None


def get_optional_catalog_user(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)):
    # Keep existing public browsing. Supplied invalid credentials must fail auth.
    if credentials is None and not get_web_session_cookie_token(request):
        return None
    return get_current_user(request, credentials)


def resolve_catalog_role(user: dict) -> str | None:
    """The catalog role (super_admin, admin, provider, customer) an authenticated user maps to, or None when the
    token/profile carries no application role this policy recognises."""
    role = str(user.get("role") or "").lower()
    tenant_role = str(user.get("tenant_role") or "").lower()
    if role == "super_admin":
        return role
    # Auth maps both tenant_admin and internal_user to provider. Distinguish
    # them here without altering the global role mapping used by other modules.
    if tenant_role == "internal_user" or role == "internal_user":
        role = "provider"
    elif tenant_role in ("tenant_owner", "tenant_admin"):
        role = "admin"
    return role if role in ("customer", "admin", "provider") else None


def get_catalog_access(request: Request, db: Session = Depends(get_db), user=Depends(get_optional_catalog_user)):
    if user is None:
        return CatalogAccess("public")
    if not profile_status_is_active(user):
        raise HTTPException(403, "Inactive user")
    role = resolve_catalog_role(user)
    if role == "super_admin":
        return CatalogAccess(role)
    if role == "customer":
        return CatalogAccess(role)
    if role is None:
        logger.info(
            "Catalog access denied: unrecognized application role | path=%s user_id=%s "
            "role=%s tenant_role=%s user_role=%s",
            request.url.path, user.get("id"), user.get("role"), user.get("tenant_role"), user.get("user_role"),
        )
        if settings.CATALOG_UNRECOGNIZED_ROLE_READ_ONLY:
            # Opt-in: a logged-in user with no recognised role browses exactly what an anonymous visitor
            # already can (read-only, unscoped). Writes still need a real role (require_catalog_writer).
            return CatalogAccess("customer")
        raise HTTPException(403, "Catalog access denied")
    authorization = request.headers.get("authorization", "")
    token = authorization.split(" ", 1)[1] if authorization.lower().startswith("bearer ") else get_web_session_cookie_token(request)
    tenant = resolve_auth_tenant_id_with_db(db, user, access_token=token)
    try:
        tenant_id = UUID(str(tenant))
        provider_id = UUID(str(user.get("id"))) if role == "provider" else None
    except (ValueError, TypeError):
        logger.info(
            "Catalog access denied: no resolvable tenant id | path=%s user_id=%s role=%s",
            request.url.path, user.get("id"), role,
        )
        raise HTTPException(403, "Authenticated tenant/user identity required")
    return CatalogAccess(role, tenant_id, provider_id)


def search_viewer(db: Session, user: dict | None, access_token: str | None) -> CatalogAccess:
    """Who is searching, to decide what unpublished items they may find. Search is public, so unlike get_catalog_access this never
    refuses anyone: a caller who is not clearly a seller or a Super Admin is treated as a buyer."""
    if not user:
        return CatalogAccess("public")
    role = resolve_catalog_role(user)
    if role == "super_admin":
        return CatalogAccess(role)
    if role in ("admin", "provider") and profile_status_is_active(user):
        try:
            tenant_id = UUID(str(resolve_auth_tenant_id_with_db(db, user, access_token=access_token)))
            return CatalogAccess(role, tenant_id, UUID(str(user.get("id"))) if role == "provider" else None)
        except (ValueError, TypeError):
            logger.info("Search treated as a buyer's: no resolvable tenant | user_id=%s role=%s", user.get("id"), role)
    return CatalogAccess("customer")


def require_catalog_writer(access: CatalogAccess = Depends(get_catalog_access)):
    if access.role == "public":
        raise HTTPException(401, "Not authenticated")
    if access.role not in ("admin", "super_admin"):
        raise HTTPException(403, "Providers are read-only; Enterprise Admin access required")
    return access


def require_review_moderator(access: CatalogAccess = Depends(get_catalog_access)):
    """Only a Super Admin changes the status of a review; Enterprise Admins and providers can look but not moderate."""
    if access.role == "public":
        raise HTTPException(401, "Not authenticated")
    if access.role != "super_admin":
        raise HTTPException(403, "Only a Super Admin can moderate reviews")
    return access


def scope_catalog_query(query, model, access: CatalogAccess | None):
    if access is None or access.role in ("public", "customer", "super_admin"):
        return query
    query = query.filter(
        model.enterprise.has(Enterprise.tenant_id == access.tenant_id),
        or_(model.tenant_id.is_(None), model.tenant_id == access.tenant_id),
    )
    if access.role == "provider":
        query = query.filter(model.provider_user_id == access.provider_user_id)
    return query


def validate_catalog_write(db, enterprise_id, supplied_tenant_id, access):
    if access is None:  # Internal callers retain their existing service contract.
        return
    require_catalog_writer(access)
    if access.role == "super_admin":
        return
    enterprise = db.query(Enterprise).filter(Enterprise.id == enterprise_id, Enterprise.is_deleted.is_(False)).first()
    if not enterprise or enterprise.tenant_id != access.tenant_id:
        raise HTTPException(403, "Not authorized for this tenant")
    if supplied_tenant_id is not None and supplied_tenant_id != access.tenant_id:
        raise HTTPException(403, "Not authorized for this tenant")
