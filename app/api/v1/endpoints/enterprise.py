from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.core.catalog_access import CatalogAccess, require_catalog_writer
from app.core.dependencies import extract_access_token, get_current_user, require_roles
from app.db.database import get_db
from app.schemas.common_schema import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.models.enterprise_model import Enterprise
from app.schemas.enterprise_schema import (
    EligibleProvidersResponse,
    EnterpriseCreate,
    EnterpriseDetailResponse,
    EnterprisePaginatedResponse,
    EnterpriseResponse,
    EnterpriseSetupRequest,
    EnterpriseSetupResult,
    EnterpriseSetupState,
    EnterpriseUpdate,
)
from app.services import enterprise_onboarding, provider_eligibility
from app.services.enterprise_service import (
    create_enterprise_service,
    delete_enterprise_service,
    get_all_enterprises_service,
    get_enterprise_service,
    update_enterprise_service,
)

router = APIRouter(tags=["Enterprise"])


@router.post(
    "/",
    response_model=EnterpriseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create Enterprise",
)
def create_enterprise(
    request: Request,
    enterprise: EnterpriseCreate = Body(...),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_roles(["admin", "provider", "super_admin"])),
):
    return create_enterprise_service(db, enterprise, current_user, extract_access_token(request))


# Declared before "/{enterprise_id}" so "me" is never read as an id.
@router.get(
    "/me",
    response_model=EnterpriseSetupState,
    status_code=status.HTTP_200_OK,
    summary="My business's Enterprise: its state, and what the one-time setup screen can prefill",
)
def get_my_enterprise(
    request: Request,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return enterprise_onboarding.get_state(db, current_user, extract_access_token(request))


@router.post(
    "/me/setup",
    response_model=EnterpriseSetupResult,
    status_code=status.HTTP_201_CREATED,
    summary="Set up my business's Enterprise (tenant owner, once; safe to retry)",
    description=(
        "Creates the Enterprise for the signed-in owner's own business. The business comes from the session, never from the body. "
        "201 when it was created; 200 with `created: false` when the business already had one (returned unchanged). "
        "Errors carry `detail.code`: OWNER_REQUIRED, TENANT_NOT_ACTIVE, MULTIPLE_ENTERPRISES, ENTERPRISE_DEACTIVATED, BUSINESS_EMAIL_IN_USE (409), "
        "TENANT_LOOKUP_FAILED (503, retry)."
    ),
)
def setup_my_enterprise(
    request: Request,
    response: Response,
    body: EnterpriseSetupRequest = Body(...),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    result, created = enterprise_onboarding.setup(db, current_user, extract_access_token(request), body)
    if not created:
        response.status_code = status.HTTP_200_OK
    return result


@router.get(
    "/",
    response_model=EnterprisePaginatedResponse,
    status_code=status.HTTP_200_OK,
    summary="Get All Enterprises",
)
def get_enterprises(
    search: str | None = Query(None, description="Search across enterprise fields."),
    status_filter: str | None = Query(None, alias="status", description="Filter by status."),
    tenant_id: UUID | None = Query(None, description="Filter by tenant ID."),
    page: int = Query(DEFAULT_PAGE, ge=1, description="Page number."),
    page_size: int = Query(
        DEFAULT_PAGE_SIZE,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Items per page.",
    ),
    latitude: float | None = Query(None, description="User latitude for distance_miles calculation."),
    longitude: float | None = Query(None, description="User longitude for distance_miles calculation."),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return get_all_enterprises_service(
        db,
        search=search,
        status_filter=status_filter,
        tenant_id=tenant_id,
        page=page,
        page_size=page_size,
        latitude=latitude,
        longitude=longitude,
    )


@router.get(
    "/{enterprise_id}",
    response_model=EnterpriseDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Enterprise By ID",
)
def get_enterprise(
    enterprise_id: UUID = Path(..., description="Unique identifier of the enterprise"),
    latitude: float | None = Query(None, description="User latitude for distance_miles calculation."),
    longitude: float | None = Query(None, description="User longitude for distance_miles calculation."),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return get_enterprise_service(
        db,
        enterprise_id,
        latitude=latitude,
        longitude=longitude,
    )


@router.get(
    "/{enterprise_id}/eligible-providers",
    response_model=EligibleProvidersResponse,
    summary="Who can be assigned as a Service provider",
    description="For the owning Enterprise Admin and Super Admins. Use a provider's user_id as the Service's provider_user_id.",
)
def get_eligible_providers(
    request: Request,
    enterprise_id: UUID = Path(..., description="Unique identifier of the enterprise"),
    db: Session = Depends(get_db),
    access: CatalogAccess = Depends(require_catalog_writer),
):
    enterprise = db.query(Enterprise).filter(Enterprise.id == enterprise_id, Enterprise.is_deleted.is_(False)).first()
    if access.role != "super_admin" and (enterprise is None or enterprise.tenant_id != access.tenant_id):
        raise HTTPException(403, "Not authorized for this tenant")
    if enterprise is None:
        raise HTTPException(404, "Enterprise not found")
    return provider_eligibility.eligible_providers(db, enterprise, extract_access_token(request))


@router.put(
    "/{enterprise_id}",
    response_model=EnterpriseResponse,
    status_code=status.HTTP_200_OK,
    summary="Update Enterprise",
)
def update_enterprise(
    request: Request,
    enterprise: EnterpriseUpdate,
    enterprise_id: UUID = Path(..., description="Unique identifier of the enterprise"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_roles(["admin", "provider", "super_admin"])),
):
    return update_enterprise_service(db, enterprise_id, enterprise, current_user, extract_access_token(request))


@router.delete(
    "/{enterprise_id}",
    status_code=status.HTTP_200_OK,
    summary="Deactivate Enterprise",
)
def delete_enterprise(
    request: Request,
    enterprise_id: UUID = Path(..., description="Unique identifier of the enterprise"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_roles(["admin", "provider", "super_admin"])),
):
    delete_enterprise_service(db, enterprise_id, current_user, extract_access_token(request))
    return {"message": "Enterprise marked inactive successfully"}
