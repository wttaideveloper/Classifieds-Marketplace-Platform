from uuid import UUID
from app.core.catalog_access import get_catalog_access, get_optional_catalog_user, require_catalog_writer, require_review_moderator
from app.core.dependencies import extract_access_token, get_current_user, get_optional_current_user

from fastapi import APIRouter, Body, Depends, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.common_schema import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.schemas.service_schema import (
    ServiceCreate,
    ServiceDetailResponse,
    ServicePaginatedResponse,
    ServiceResponse,
    ServiceReviewCreate,
    ServiceReviewListResponse,
    ServiceReviewModerateRequest,
    ServiceReviewResponse,
    ServiceUpdate,
    ServiceWishlistItemResponse,
)
from app.services import catalog_wishlist_service
from app.services.review_common import ListOptions, review_list_params
from app.services.service_service import (
    create_service_review_service,
    create_service_service,
    delete_service_review_service,
    delete_service_service,
    get_my_service_review_service,
    get_service_service,
    get_services_service,
    list_service_reviews_service,
    moderate_service_review_service,
    update_service_service,
)

router = APIRouter(tags=["Services"])


@router.post(
    "/",
    response_model=ServiceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create Service",
)
def create_service(
    service: ServiceCreate,
    db: Session = Depends(get_db),
    access=Depends(require_catalog_writer),
):
    return create_service_service(db, service, access=access)


@router.get(
    "/",
    response_model=ServicePaginatedResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Services (assigned listings for Providers)",
    description="Authenticated internal users/Providers are automatically restricted to their assigned listings in their tenant. No provider_user_id query parameter is needed.",
)
def get_services(
    search: str | None = Query(None, description="Search across service fields."),
    tenant_id: UUID | None = Query(None, description="Filter by tenant ID."),
    enterprise_id: UUID | None = Query(None, description="Filter by enterprise ID."),
    category: str | None = Query(None, description="Filter by category."),
    location_id: UUID | None = Query(None, description="Filter by location ID."),
    status_filter: str | None = Query(None, alias="status", description="Filter by status."),
    page: int = Query(DEFAULT_PAGE, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    db: Session = Depends(get_db),
    access=Depends(get_catalog_access),
    user=Depends(get_optional_catalog_user),
):
    return get_services_service(
        db,
        search=search,
        tenant_id=tenant_id,
        enterprise_id=enterprise_id,
        category=category,
        location_id=location_id,
        status_filter=status_filter,
        page=page,
        page_size=page_size,
        access=access,
        user=user,
    )


@router.get(
    "/{service_id}",
    response_model=ServiceDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Service By ID",
)
def get_service(
    service_id: UUID = Path(..., description="Unique identifier of the service"),
    db: Session = Depends(get_db),
    access=Depends(get_catalog_access),
    user=Depends(get_optional_catalog_user),
):
    return get_service_service(db, service_id, access=access, user=user)


@router.put(
    "/{service_id}",
    response_model=ServiceResponse,
    status_code=status.HTTP_200_OK,
    summary="Update Service",
)
def update_service(
    service: ServiceUpdate,
    service_id: UUID = Path(..., description="Unique identifier of the service"),
    db: Session = Depends(get_db),
    access=Depends(require_catalog_writer),
):
    return update_service_service(db, service_id, service, access=access)


@router.delete(
    "/{service_id}",
    status_code=status.HTTP_200_OK,
    summary="Deactivate Service",
)
def delete_service(
    service_id: UUID = Path(..., description="Unique identifier of the service"),
    db: Session = Depends(get_db),
    access=Depends(require_catalog_writer),
):
    delete_service_service(db, service_id, access=access)
    return {"message": "Service marked inactive successfully"}


@router.get(
    "/my/wishlist",
    response_model=list[ServiceWishlistItemResponse],
    summary="My wishlist - services I saved",
    description="Newest saved first. A deleted service is not listed.",
)
def my_service_wishlist(db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    return catalog_wishlist_service.list_wishlist(db, "service", current_user)


@router.post(
    "/{service_id}/wishlist",
    response_model=ServiceWishlistItemResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save service to my wishlist",
    description="201 the first time, 200 with the same body when it was already saved. 404 for a missing or deleted service. No body needed.",
)
def add_service_wishlist(response: Response, service_id: UUID = Path(..., description="Service ID"), db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    item, created = catalog_wishlist_service.add_wishlist(db, "service", current_user, service_id)
    if not created:
        response.status_code = status.HTTP_200_OK
    return item


@router.delete(
    "/{service_id}/wishlist",
    summary="Remove service from my wishlist",
    description="Always 200 `{\"ok\": true, \"is_wishlisted\": false}`, also when the service was not saved.",
)
def remove_service_wishlist(service_id: UUID = Path(..., description="Service ID"), db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    catalog_wishlist_service.remove_wishlist(db, "service", current_user, service_id)
    return {"ok": True, "is_wishlisted": False}


@router.post(
    "/{service_id}/reviews",
    response_model=ServiceReviewResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit or update your review",
    description=(
        "One review per user per service. A new review is `approved` and public at once. Submitting again edits it and keeps "
        "its status, except that editing a `rejected` review sends it back to `pending` (a resubmission). "
        "`comment` is optional, at most 2000 characters. The answer carries `status_label`, `is_public` and `edit_label`. `is_verified_purchase` is always false today: no Service booking/purchase record exists yet."
    ),
)
def create_service_review(
    request: Request,
    payload: ServiceReviewCreate,
    service_id: UUID = Path(...),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return create_service_review_service(db, service_id, payload, current_user, access_token=extract_access_token(request))


@router.get(
    "/{service_id}/reviews",
    response_model=ServiceReviewListResponse,
    summary="List reviews with average rating",
    description=(
        "Public — approved reviews only. `average_rating` is null when there are none (show \"No ratings yet\"). "
        "`rating_distribution` is the number of approved reviews per star. Optional `sort` (newest|oldest|highest|lowest), "
        "`rating`, `with_comment`, `page` and `page_size` change which reviews are listed; the average, `total` and "
        "`rating_distribution` always cover all approved reviews. A signed-in caller also gets `my_review`: their own review in any "
        "status (`approved`, `pending`, `rejected` or `deleted`, with `status_label`, `reason` ...), or null. Their own approved "
        "review is in `my_review` and not repeated in `reviews`, but it still counts in `total` and the average."
    ),
)
def list_service_reviews(
    service_id: UUID = Path(...),
    opts: ListOptions = Depends(review_list_params),
    db: Session = Depends(get_db),
    current_user: dict | None = Depends(get_optional_current_user),
):
    return list_service_reviews_service(db, service_id, opts, current_user)


@router.get(
    "/{service_id}/reviews/me",
    response_model=ServiceReviewResponse | None,
    summary="My review of this service (any status), or null",
)
def get_my_service_review(
    service_id: UUID = Path(...),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return get_my_service_review_service(db, service_id, current_user)


@router.delete(
    "/{service_id}/reviews/{review_id}",
    summary="Delete a review",
    description=(
        "The review's own author, or a Super Admin. Enterprise Admins and providers cannot delete a customer's review. A Super Admin's delete keeps the review for its author with moderation_status `deleted` (hidden from everyone else). A Super Admin must send `reason` in the body (or `?reason=`), 3 to 500 characters, else 422; the author sees it."
    ),
)
def delete_service_review(
    request: Request,
    service_id: UUID = Path(...),
    review_id: UUID = Path(...),
    payload: dict | None = Body(None),
    reason: str | None = Query(None, description="The same as the body field `reason`, for clients that cannot send a body with DELETE"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return delete_service_review_service(
        db, service_id, review_id, current_user, access_token=extract_access_token(request),
        reason=((payload or {}).get("reason") if (payload or {}).get("reason") is not None else reason),
    )


@router.patch(
    "/{service_id}/reviews/{review_id}/moderate",
    response_model=ServiceReviewResponse,
    summary="Approve, reject, or reset a review's moderation status",
    description=(
        "Super Admin only; Enterprise Admins and providers get 403. Allowed moves: approved -> rejected | pending, "
        "pending -> approved | rejected, rejected -> approved. The same status again does nothing; any other move is 409. "
        "`reason` is required (3 to 500 characters, else 422) when rejecting or moving to pending; the author sees it."
    ),
)
def moderate_service_review(
    request: Request,
    payload: ServiceReviewModerateRequest,
    service_id: UUID = Path(...),
    review_id: UUID = Path(...),
    db: Session = Depends(get_db),
    access=Depends(require_review_moderator),
    current_user: dict = Depends(get_current_user),
):
    return moderate_service_review_service(
        db, service_id, review_id, payload.action, access, access_token=extract_access_token(request), actor=current_user,
        reason=payload.reason,
    )
