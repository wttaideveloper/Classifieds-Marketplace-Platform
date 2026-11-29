"""Coupons / promo codes: admin management, checking a code against an order, and the reservation / redemption that enforces the usage limits.

A coupon takes its discount off the order **before tax**: every line's price is lowered by the same share, then tax is worked out on what is left
(docs/commerce-coupons-and-currency.md). Only one coupon per order. The use is reserved when the payment is created (the coupon row is locked, so two
customers cannot both take its last use), becomes a redemption when the payment succeeds, and is given back after a full refund. A reservation whose
payment failed, was cancelled or expired stops counting by itself.

Codes are unique across the platform and stored upper case; customers may type them in any case.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.commerce_config_model import Coupon, CouponRedemption
from app.models.payment_model import Payment
from app.services import finance_audit

MODULE_OF = {"cart_order": "product", "product": "product", "event_order": "event", "event": "event",
             "service_order": "service", "service": "service", "training_order": "training", "training": "training"}
OPEN_PAYMENT = ("created", "requires_action", "processing", "authorized", "review")
FIELDS = ("name", "description", "modules", "tenant_ids", "discount_type", "value", "currency", "max_discount", "min_order_amount", "starts_at",
          "ends_at", "usage_limit", "per_customer_limit", "is_active")


def now() -> datetime:
    return datetime.utcnow()


def _err(status: int, message: str, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"message": message, "code": code, **extra})


# ---------------------------------------------------------------- admin

def _visible(actor, coupon: Coupon) -> bool:
    return actor.is_super_admin or (actor.role == "merchant" and coupon.scope == "enterprise" and coupon.tenant_id == actor.tenant_id)


def get_for(db: Session, actor, coupon_id: UUID) -> Coupon:
    coupon = db.get(Coupon, coupon_id)
    if coupon is None or coupon.deleted_at is not None or not _visible(actor, coupon):
        raise _err(404, "Coupon not found", "COUPON_NOT_FOUND")
    return coupon


def _jsonable(values: dict) -> dict:
    out = dict(values)
    for key in ("tenant_ids",):
        if out.get(key) is not None:
            out[key] = [str(v) for v in out[key]]
    if out.get("modules") is not None:
        out["modules"] = list(dict.fromkeys(out["modules"]))
    return out


def create(db: Session, actor, payload) -> Coupon:
    data = _jsonable(payload.model_dump())
    if actor.is_super_admin:
        scope, tenant = data["scope"], data.get("tenant_id")
        if scope == "enterprise" and tenant is None:
            raise _err(422, "An enterprise coupon needs tenant_id", "TENANT_REQUIRED")
        if scope == "platform":
            tenant = None
    else:
        scope, tenant = "enterprise", actor.tenant_id                   # an Enterprise Admin's coupons are their business's
        data["tenant_ids"] = None
    if data.get("currency"):
        from app.services import currency_service

        currency_service.require_active_currency(db, data["currency"])
    coupon = Coupon(code=data["code"].strip().upper(), scope=scope, tenant_id=tenant, created_by=actor.id, created_by_role=actor.role,
                    is_active=True if data.get("is_active") is None else data["is_active"], **{k: data.get(k) for k in FIELDS if k != "is_active"})
    db.add(coupon)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _err(409, "That code is already used by another coupon", "DUPLICATE_CODE")
    finance_audit.record(db, actor, "coupon_created", "coupon", coupon.id, after=finance_audit.jsonable(_snapshot(coupon)), tenant_id=tenant)
    db.commit()
    db.refresh(coupon)
    return coupon


def update(db: Session, actor, coupon_id: UUID, payload) -> Coupon:
    from app.schemas.coupon_schema import _validate

    coupon = get_for(db, actor, coupon_id)
    changes = _jsonable(payload.model_dump(exclude_unset=True))
    if not actor.is_super_admin:
        changes.pop("tenant_ids", None)
    before = _snapshot(coupon)
    if "code" in changes and changes["code"]:
        code = changes.pop("code").strip().upper()
        if code != coupon.code:
            if times_redeemed(db, coupon.id) > 0:
                raise _err(409, "The code of a coupon that has been used cannot change: create a new coupon", "COUPON_IN_USE")
            coupon.code = code
    for key, value in changes.items():
        if key in FIELDS:
            setattr(coupon, key, value)
    try:
        _validate(coupon.discount_type, Decimal(str(coupon.value)), coupon.currency, coupon.starts_at, coupon.ends_at)
    except ValueError as exc:
        db.rollback()
        raise _err(422, str(exc), "INVALID_COUPON")
    if coupon.currency:
        from app.services import currency_service

        currency_service.require_active_currency(db, coupon.currency)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _err(409, "That code is already used by another coupon", "DUPLICATE_CODE")
    finance_audit.record(db, actor, "coupon_updated", "coupon", coupon.id, before=finance_audit.jsonable(before), after=finance_audit.jsonable(_snapshot(coupon)),
                         tenant_id=coupon.tenant_id)
    db.commit()
    db.refresh(coupon)
    return coupon


def delete(db: Session, actor, coupon_id: UUID) -> None:
    """Soft delete: customers can no longer use it; its redemptions and the payments that used it are kept."""
    coupon = get_for(db, actor, coupon_id)
    coupon.deleted_at, coupon.is_active = now(), False
    finance_audit.record(db, actor, "coupon_deleted", "coupon", coupon.id, before=finance_audit.jsonable(_snapshot(coupon)), tenant_id=coupon.tenant_id)
    db.commit()


def _snapshot(coupon: Coupon) -> dict:
    return {k: getattr(coupon, k) for k in ("code", "scope", "tenant_id") + FIELDS}


def times_redeemed(db: Session, coupon_id) -> int:
    return db.query(func.count(CouponRedemption.id)).filter(CouponRedemption.coupon_id == coupon_id, CouponRedemption.status == "redeemed").scalar() or 0


def state_of(db: Session, coupon: Coupon, at: datetime | None = None) -> str:
    at = at or now()
    if not coupon.is_active or coupon.deleted_at is not None:
        return "inactive"
    if coupon.starts_at and at < coupon.starts_at:
        return "scheduled"
    if coupon.ends_at and at >= coupon.ends_at:
        return "expired"
    if coupon.usage_limit and times_redeemed(db, coupon.id) >= coupon.usage_limit:
        return "used_up"
    return "active"


def view(db: Session, coupon: Coupon) -> dict:
    return {**{k: getattr(coupon, k) for k in ("id", "code", "scope", "tenant_id", "created_by_role", "created_at", "updated_at") + FIELDS},
            "state": state_of(db, coupon), "times_redeemed": times_redeemed(db, coupon.id)}


def list_coupons(db: Session, actor, *, search: str | None, scope: str | None, state: str | None, page: int, page_size: int) -> dict:
    query = db.query(Coupon).filter(Coupon.deleted_at.is_(None))
    if not actor.is_super_admin:
        query = query.filter(Coupon.scope == "enterprise", Coupon.tenant_id == actor.tenant_id)
    elif scope:
        query = query.filter(Coupon.scope == scope)
    if search and search.strip():
        like = f"%{search.strip().lower()}%"
        query = query.filter(or_(func.lower(Coupon.code).like(like), func.lower(Coupon.name).like(like)))
    rows = query.order_by(Coupon.created_at.desc()).all()
    items = [view(db, c) for c in rows]
    if state:
        items = [i for i in items if i["state"] == state]
    start = (page - 1) * page_size
    return {"items": items[start:start + page_size], "total": len(items), "page": page, "page_size": page_size}


def redemptions(db: Session, actor, coupon_id: UUID, page: int, page_size: int) -> dict:
    coupon = get_for(db, actor, coupon_id)
    query = db.query(CouponRedemption).filter(CouponRedemption.coupon_id == coupon.id).order_by(CouponRedemption.created_at.desc())
    total = query.count()
    return {"items": query.offset((page - 1) * page_size).limit(page_size).all(), "total": total, "page": page, "page_size": page_size}


# ---------------------------------------------------------------- checkout

@dataclass
class Applied:
    coupon: Coupon
    discount: Decimal              # item currency, before tax
    factor: Decimal                # every line price is multiplied by this


def _active_uses(db: Session, coupon: Coupon, *, customer=None, exclude_purchase: tuple[str, str] | None = None) -> int:
    """Redeemed uses plus reservations whose payment is still open and not expired."""
    redeemed = db.query(func.count(CouponRedemption.id)).filter(CouponRedemption.coupon_id == coupon.id, CouponRedemption.status == "redeemed")
    reserved = (db.query(func.count(CouponRedemption.id)).join(Payment, Payment.id == CouponRedemption.payment_id)
                .filter(CouponRedemption.coupon_id == coupon.id, CouponRedemption.status == "reserved", Payment.status.in_(OPEN_PAYMENT),
                        or_(Payment.expires_at.is_(None), Payment.expires_at > now())))
    if customer is not None:
        redeemed = redeemed.filter(CouponRedemption.customer_user_id == customer)
        reserved = reserved.filter(CouponRedemption.customer_user_id == customer)
    if exclude_purchase is not None:
        reserved = reserved.filter(or_(CouponRedemption.purchase_type != exclude_purchase[0], CouponRedemption.purchase_id != exclude_purchase[1]))
    return (redeemed.scalar() or 0) + (reserved.scalar() or 0)


def evaluate(db: Session, code: str, payable, payer_id, *, lock: bool = False) -> Applied:
    """Check `code` against this order and work out the discount, in the order's item currency. 422 with a code when it cannot be used."""
    from app.services import currency_service

    query = db.query(Coupon).filter(func.upper(Coupon.code) == (code or "").strip().upper(), Coupon.deleted_at.is_(None))
    coupon = (query.with_for_update() if lock else query).first()
    if coupon is None or not coupon.is_active:
        raise _err(422, "That coupon code does not exist", "COUPON_NOT_FOUND")
    at = now()
    if coupon.starts_at and at < coupon.starts_at:
        raise _err(422, "That coupon cannot be used yet", "COUPON_NOT_STARTED", starts_at=coupon.starts_at.isoformat())
    if coupon.ends_at and at >= coupon.ends_at:
        raise _err(422, "That coupon has expired", "COUPON_EXPIRED")
    module = MODULE_OF.get(payable.purchase_type)
    if module is None or (coupon.modules and module not in coupon.modules):
        raise _err(422, "That coupon cannot be used on this purchase", "COUPON_NOT_APPLICABLE")
    tenant = str(payable.tenant_id) if payable.tenant_id else None
    if coupon.scope == "enterprise" and (tenant is None or tenant != str(coupon.tenant_id)):
        raise _err(422, "That coupon cannot be used on this purchase", "COUPON_NOT_APPLICABLE")
    if coupon.scope == "platform" and coupon.tenant_ids and tenant not in [str(t) for t in coupon.tenant_ids]:
        raise _err(422, "That coupon cannot be used on this purchase", "COUPON_NOT_APPLICABLE")
    purchase = (payable.purchase_type, str(payable.purchase_id))
    if coupon.usage_limit and _active_uses(db, coupon, exclude_purchase=purchase) >= coupon.usage_limit:
        raise _err(422, "That coupon has been used up", "COUPON_LIMIT_REACHED")
    if coupon.per_customer_limit and payer_id and _active_uses(db, coupon, customer=payer_id, exclude_purchase=purchase) >= coupon.per_customer_limit:
        raise _err(422, "You have already used this coupon", "COUPON_CUSTOMER_LIMIT")

    item_currency = payable.currency
    subtotal = sum((Decimal(str(line.unit_amount)) * line.quantity for line in payable.lines), Decimal(0))

    def in_item(amount):
        if amount is None:
            return None
        if not coupon.currency or coupon.currency == item_currency:
            return Decimal(str(amount))
        converted, _rate, _snap = currency_service.convert(db, Decimal(str(amount)), coupon.currency, item_currency, enforce_age=True)
        return converted

    minimum = in_item(coupon.min_order_amount)
    if minimum is not None and subtotal < minimum:
        raise _err(422, f"This coupon needs an order of at least {coupon.min_order_amount} {coupon.currency or item_currency}", "COUPON_MIN_ORDER",
                   min_order_amount=str(coupon.min_order_amount), currency=coupon.currency or item_currency)
    if coupon.discount_type == "percent":
        discount = subtotal * Decimal(str(coupon.value)) / Decimal(100)
        cap = in_item(coupon.max_discount)
        if cap is not None:
            discount = min(discount, cap)
    else:
        discount = in_item(coupon.value)
    discount = min(discount, subtotal).quantize(Decimal("0.0001"))
    if subtotal <= 0 or discount <= 0:
        raise _err(422, "That coupon takes nothing off this order", "COUPON_NOT_APPLICABLE")
    if discount >= subtotal:
        raise _err(422, "This coupon would make the order free, which cannot be paid online yet", "COUPON_FULL_DISCOUNT")
    return Applied(coupon=coupon, discount=discount, factor=(subtotal - discount) / subtotal)


def reserve(db: Session, applied: Applied, payment: Payment, charge_discount: Decimal) -> None:
    db.add(CouponRedemption(coupon_id=applied.coupon.id, payment_id=payment.id, customer_user_id=payment.customer_user_id, tenant_id=payment.tenant_id,
                            purchase_type=payment.purchase_type, purchase_id=payment.purchase_id, item_currency=payment.item_currency,
                            discount_amount=applied.discount, charge_currency=payment.charge_currency, charge_discount=charge_discount, status="reserved"))


def redeem(db: Session, payment: Payment) -> None:
    """The payment succeeded: its reservation becomes a redemption."""
    row = db.query(CouponRedemption).filter(CouponRedemption.payment_id == payment.id).first()
    if row is not None and row.status != "redeemed":
        row.status, row.redeemed_at = "redeemed", now()


def release(db: Session, payment: Payment) -> None:
    """A full refund gives the use back."""
    row = db.query(CouponRedemption).filter(CouponRedemption.payment_id == payment.id).first()
    if row is not None and row.status != "released":
        row.status, row.released_at = "released", now()
