from uuid import UUID

from sqlalchemy.orm import Session

from app.models.address_model import UserAddress


def get_addresses(db: Session, user_id: UUID) -> list[UserAddress]:
    return (
        db.query(UserAddress)
        .filter(UserAddress.user_id == user_id, UserAddress.is_deleted.is_(False))
        .order_by(UserAddress.is_default.desc(), UserAddress.created_at.desc())
        .all()
    )


def create_address(db: Session, user_id: UUID, data: dict) -> UserAddress:
    if data.get("is_default"):
        db.query(UserAddress).filter(
            UserAddress.user_id == user_id,
            UserAddress.is_deleted.is_(False),
        ).update({"is_default": False})
    obj = UserAddress(user_id=user_id, **data)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def get_address(db: Session, user_id: UUID, address_id: UUID) -> UserAddress | None:
    return db.query(UserAddress).filter(UserAddress.id == address_id, UserAddress.user_id == user_id, UserAddress.is_deleted.is_(False)).first()


def update_address(db: Session, obj: UserAddress, data: dict) -> UserAddress:
    if data.get("is_default"):
        db.query(UserAddress).filter(UserAddress.user_id == obj.user_id, UserAddress.is_deleted.is_(False), UserAddress.id != obj.id).update({"is_default": False})
    for key, value in data.items():
        setattr(obj, key, value)
    db.commit()
    db.refresh(obj)
    return obj


def delete_address(db: Session, obj: UserAddress) -> UserAddress | None:
    """Soft delete. When the default address goes, the most recently updated remaining one becomes the default. Returns it (or None)."""
    was_default = bool(obj.is_default)
    obj.is_deleted, obj.is_default = True, False
    promoted = None
    if was_default:
        promoted = (db.query(UserAddress).filter(UserAddress.user_id == obj.user_id, UserAddress.is_deleted.is_(False), UserAddress.id != obj.id)
                    .order_by(UserAddress.updated_at.desc(), UserAddress.created_at.desc()).first())
        if promoted is not None:
            promoted.is_default = True
    db.commit()
    return promoted

