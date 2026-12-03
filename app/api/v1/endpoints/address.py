from uuid import UUID

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.database import get_db
from app.schemas.address_schema import AddressCreate, AddressDeleted, AddressListResponse, AddressResponse, AddressUpdate
from app.services.address_service import (
    create_address_service, delete_address_service, get_addresses_service, update_address_service,
)

router = APIRouter(tags=["Addresses"])


@router.get("/", response_model=AddressListResponse, summary="Get saved addresses")
def list_addresses(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return get_addresses_service(db, current_user)


@router.post(
    "/",
    response_model=AddressResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create new address",
)
def create_address(
    payload: AddressCreate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return create_address_service(db, current_user, payload)


@router.patch(
    "/{address_id}",
    response_model=AddressResponse,
    summary="Edit a saved address",
    description="Only the fields sent change (a required field cannot be null; `line2` and `label` can be cleared with null). `is_default: true` makes it "
                "the default and unsets the previous one. 404 for an address that is not yours or was deleted; 422 when nothing is sent.",
)
def update_address(
    payload: AddressUpdate,
    address_id: UUID = Path(...),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return update_address_service(db, current_user, address_id, payload)


@router.delete(
    "/{address_id}",
    response_model=AddressDeleted,
    summary="Delete a saved address",
    description="Returns 200 `{id, deleted: true, new_default_id}`. Orders keep their own copy of the shipping address, so no order changes. Deleting the "
                "**default** address makes the most recently updated remaining address the default (`new_default_id`; null when none is left): the customer "
                "is never left without a default while they still have an address. 404 for an address that is not yours or already deleted.",
)
def delete_address(
    address_id: UUID = Path(...),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return delete_address_service(db, current_user, address_id)

