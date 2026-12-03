from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.repository.address_repo import create_address, delete_address, get_address, get_addresses, update_address
from app.schemas.address_schema import AddressCreate, AddressDeleted, AddressListResponse, AddressResponse, AddressUpdate


def _user_uuid(current_user: dict) -> UUID:
    raw = current_user.get("id") if current_user else None
    if not raw:
        raise HTTPException(status_code=400, detail="User id not found in token")
    try:
        return UUID(str(raw))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid user id in token")


def get_addresses_service(db: Session, current_user: dict) -> AddressListResponse:
    user_id = _user_uuid(current_user)
    rows = get_addresses(db, user_id)
    return AddressListResponse(items=[AddressResponse.model_validate(row) for row in rows])


def create_address_service(db: Session, current_user: dict, payload: AddressCreate) -> AddressResponse:
    user_id = _user_uuid(current_user)
    obj = create_address(db, user_id, payload.model_dump())
    return AddressResponse.model_validate(obj)


def _own(db: Session, current_user: dict, address_id: UUID):
    obj = get_address(db, _user_uuid(current_user), address_id)
    if obj is None:
        raise HTTPException(status_code=404, detail="Address not found")
    return obj


def update_address_service(db: Session, current_user: dict, address_id: UUID, payload: AddressUpdate) -> AddressResponse:
    obj = _own(db, current_user, address_id)
    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=422, detail="Send at least one field to change")
    return AddressResponse.model_validate(update_address(db, obj, data))


def delete_address_service(db: Session, current_user: dict, address_id: UUID) -> AddressDeleted:
    """Orders keep their own copy of the shipping address, so deleting a saved address never changes an order."""
    obj = _own(db, current_user, address_id)
    promoted = delete_address(db, obj)
    return AddressDeleted(id=address_id, deleted=True, new_default_id=promoted.id if promoted is not None else None)

