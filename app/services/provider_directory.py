"""The public list of approved individual providers (the customer app's coaching section). Only what is safe to show: never the licence number, documents, email or phone."""
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.enterprise_model import Enterprise
from app.models.physician_model import PhysicianApplication
from app.models.service_model import Service, ServiceReview
from app.services import provider_professions
from app.services.review_common import average_rating, parse_rating


def _listed(db: Session):
    """Approved applications whose own business is still active (a suspended provider disappears at once)."""
    return (db.query(PhysicianApplication, Enterprise).join(Enterprise, Enterprise.id == PhysicianApplication.enterprise_id)
            .filter(PhysicianApplication.status == "approved", Enterprise.status.in_(("active", "approved"))))


def _active_services(db: Session, enterprise_ids: list[UUID]):
    return db.query(Service).filter(Service.enterprise_id.in_(enterprise_ids), Service.is_deleted.is_(False), Service.status == "active")


def _card(db: Session, app: PhysicianApplication, services: list[Service], ratings: list[int]) -> dict:
    prices = sorted({(s.currency, float(s.service_price or 0)) for s in services if s.currency})
    return {
        "enterprise_id": app.enterprise_id, "display_name": app.full_name, "profession": app.profession, "profession_label": provider_professions.label(db, app.profession),
        "specialty": app.specialty, "qualification": app.qualification, "years_experience": app.years_experience, "bio": app.bio, "country": app.country,
        "verified": app.identity_verified_at is not None or app.credentials_verified_at is not None,
        "average_rating": average_rating(ratings), "review_count": len(ratings), "service_count": len(services),
        "starting_prices": [{"currency": c, "amount": min(p for cur, p in prices if cur == c)} for c in sorted({c for c, _ in prices})],
    }


def _ratings(db: Session, services: list[Service]) -> dict:
    by_enterprise: dict = {}
    owner = {s.id: s.enterprise_id for s in services}
    if not owner:
        return by_enterprise
    for service_id, rating in db.query(ServiceReview.service_id, ServiceReview.rating).filter(ServiceReview.service_id.in_(list(owner)), ServiceReview.moderation_status == "approved").all():
        value = parse_rating(rating)
        if value is not None:
            by_enterprise.setdefault(owner[service_id], []).append(value)
    return by_enterprise


def listing(db: Session, *, profession=None, country=None, q=None, min_rating=None, page: int = 1, page_size: int = 20) -> dict:
    query = _listed(db)
    if profession:
        query = query.filter(PhysicianApplication.profession == profession)
    if country:
        query = query.filter(PhysicianApplication.country == country.upper())
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(func.lower(PhysicianApplication.full_name).like(like), func.lower(PhysicianApplication.specialty).like(like), func.lower(PhysicianApplication.bio).like(like)))
    rows = query.order_by(PhysicianApplication.full_name, PhysicianApplication.id).all()
    ids = [a.enterprise_id for a, _ in rows]
    services = _active_services(db, ids).all() if ids else []
    by_enterprise_services: dict = {}
    for s in services:
        by_enterprise_services.setdefault(s.enterprise_id, []).append(s)
    ratings = _ratings(db, services)
    cards = [_card(db, a, by_enterprise_services.get(a.enterprise_id, []), ratings.get(a.enterprise_id, [])) for a, _ in rows if by_enterprise_services.get(a.enterprise_id)]
    if min_rating is not None:
        cards = [c for c in cards if c["average_rating"] is not None and c["average_rating"] >= min_rating]
    total = len(cards)
    return {"items": cards[(page - 1) * page_size: page * page_size], "total": total, "page": page, "page_size": page_size}


def detail(db: Session, enterprise_id: UUID) -> dict:
    row = _listed(db).filter(PhysicianApplication.enterprise_id == enterprise_id).first()
    if row is None:
        raise HTTPException(404, {"code": "PROVIDER_NOT_FOUND", "message": "This provider is not available"})
    app = row[0]
    services = _active_services(db, [enterprise_id]).order_by(Service.service_name).all()
    card = _card(db, app, services, _ratings(db, services).get(enterprise_id, []))
    card["services"] = [{"id": s.id, "name": s.service_name, "category": s.service_category, "price": float(s.service_price or 0), "currency": s.currency,
                         "duration_minutes": s.duration, "delivery_modes": s.delivery_modes or []} for s in services]
    return card
