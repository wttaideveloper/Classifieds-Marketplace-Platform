"""Product and Service wishlists: save / unsave, "My wishlist", and `is_wishlisted` (same pattern as the event wishlist).

Saving is idempotent. A saved item is listed only while it exists (not deleted); a deleted one quietly drops out of the list.
An item that is merely inactive or a draft stays listed with its `status`, for the app to show as unavailable (buyers cannot open or buy such a product).
"""
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.models.product_model import Product, ProductWishlistItem
from app.models.service_model import Service, ServiceWishlistItem
from app.services import catalog_reviews, inline_media

# kind -> (item model, wishlist model, the wishlist's foreign key, label, name column, image column)
_KINDS = {
    "product": (Product, ProductWishlistItem, "product_id", "Product", "product_name", "product_images"),
    "service": (Service, ServiceWishlistItem, "service_id", "Service", "service_name", "banner_image"),
}


def _user_uuid(current_user: dict) -> UUID:
    try:
        return UUID(str(current_user.get("id")))
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")


def _price_text(value: float | None) -> str | None:
    """Text, like the event and training wishlists: at least two decimals, never rounded."""
    if value is None:
        return None
    exact = Decimal(str(value))
    if exact.as_tuple().exponent > -2:
        exact = exact.quantize(Decimal("0.01"))
    return format(exact, "f")


def _card(kind: str, row, item, stats: dict) -> dict:
    _, _, fk, _, name_column, image_column = _KINDS[kind]
    average, count = stats.get(item.id, (None, 0))
    images = inline_media.url_list(getattr(item, image_column))
    enterprise = item.enterprise
    return {
        "id": str(row.id), fk: str(item.id), "title": getattr(item, name_column), "primary_image": images[0] if images else None,
        "price": _price_text(getattr(item, f"{kind}_price")), "currency": item.currency, "average_rating": average, "reviews_count": count,
        "added_at": row.created_at.isoformat() + "Z", "enterprise_name": enterprise.business_short_name if enterprise is not None else None,
        "status": item.status,
    }


def _items(db: Session, kind: str, ids: list) -> dict:
    """{id: item} for the ones that are not deleted, with their business, in one query."""
    model = _KINDS[kind][0]
    if not ids:
        return {}
    found = db.query(model).options(joinedload(model.enterprise)).filter(model.id.in_(ids), model.is_deleted.is_(False)).all()
    return {item.id: item for item in found}


def add_wishlist(db: Session, kind: str, current_user: dict, item_id: UUID) -> tuple[dict, bool]:
    """Returns (card, created). A missing or deleted item is a 404, like its detail."""
    _, wishlist, fk, label, _, _ = _KINDS[kind]
    user_id = _user_uuid(current_user)
    item = _items(db, kind, [item_id]).get(item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} not found")

    def saved():
        return db.query(wishlist).filter(wishlist.user_id == user_id, getattr(wishlist, fk) == item_id).first()

    row = saved()
    created = row is None
    if created:
        row = wishlist(user_id=user_id, **{fk: item_id})
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()             # two taps at once: the other request saved it first
            row = saved()
            if row is None:
                raise
            created = False
            item = _items(db, kind, [item_id])[item_id]
        else:
            db.refresh(row)
    return _card(kind, row, item, catalog_reviews.approved_stats(db, kind, [item_id])), created


def remove_wishlist(db: Session, kind: str, current_user: dict, item_id: UUID) -> None:
    """Idempotent: removing an item that is not saved is not an error."""
    _, wishlist, fk, _, _, _ = _KINDS[kind]
    db.query(wishlist).filter(wishlist.user_id == _user_uuid(current_user), getattr(wishlist, fk) == item_id).delete(synchronize_session=False)
    db.commit()


def list_wishlist(db: Session, kind: str, current_user: dict) -> list[dict]:
    """Newest saved first."""
    _, wishlist, fk, _, _, _ = _KINDS[kind]
    rows = db.query(wishlist).filter(wishlist.user_id == _user_uuid(current_user)).order_by(wishlist.created_at.desc()).all()
    items = _items(db, kind, [getattr(row, fk) for row in rows])
    stats = catalog_reviews.approved_stats(db, kind, list(items))
    return [_card(kind, row, items[getattr(row, fk)], stats) for row in rows if getattr(row, fk) in items]


def mark_wishlisted(db: Session, kind: str, user: dict | None, responses: list) -> list:
    """Sets `is_wishlisted` on list or detail responses, in one query. All stay False for an anonymous caller."""
    if not user or not responses:
        return responses
    try:
        user_id = UUID(str(user.get("id")))
    except (ValueError, TypeError):
        return responses
    _, wishlist, fk, _, _, _ = _KINDS[kind]
    column = getattr(wishlist, fk)
    saved = {row[0] for row in db.query(column).filter(wishlist.user_id == user_id, column.in_([r.id for r in responses])).all()}
    for response in responses:
        response.is_wishlisted = response.id in saved
    return responses
