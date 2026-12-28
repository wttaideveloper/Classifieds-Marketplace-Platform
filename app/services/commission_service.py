"""Commission per product and per service, and the rates each payment keeps.

Precedence, separately for the percent and the fixed fee: product / service -> Enterprise (SettlementConfig) -> platform default.
null means "inherit"; 0 is a real zero.

    percent   of the item amount after coupon, before tax (never of the service fee)
    fixed     a product / service fixed fee is charged once per order line. The Enterprise fixed fee is charged once per payment, and only when at
              least one line has no fixed fee of its own.

The rates are saved on the payment when it is created (`Payment.commission_snapshot`), so a later change never alters an order already paid.
Payments made before this have no snapshot and are settled at the Enterprise's current rate, as before.
"""
from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.payment_model import ItemCommission, SettlementConfig
from app.services import currency_service, finance_audit
from app.utils.money import quantize, to_decimal

ITEM_TYPES = ("product", "service")


def _num(value) -> str | None:
    """A number without trailing zeros."""
    return None if value is None else format(to_decimal(value).normalize(), "f")


def _model(item_type: str):
    if item_type == "product":
        from app.models.product_model import Product

        return Product, Product.product_name
    from app.models.service_model import Service

    return Service, Service.service_name


def _config(db: Session, tenant_id) -> SettlementConfig | None:
    return db.query(SettlementConfig).filter(SettlementConfig.tenant_id == tenant_id).first() if tenant_id else None


def _enterprise_percent(config) -> tuple[Decimal, str]:
    if config is not None and config.commission_percent is not None:
        return to_decimal(config.commission_percent), "enterprise"
    return Decimal(str(settings.PLATFORM_COMMISSION_PERCENT)), "platform_default"


def _override(db: Session, item_type: str, item_id) -> ItemCommission | None:
    return db.query(ItemCommission).filter(ItemCommission.item_type == item_type, ItemCommission.item_id == item_id).first()


# ---------------------------------------------------------------- admin

def _item(db: Session, actor, item_type: str, item_id: UUID):
    """The product / service, when the caller may see its commission: the Super Admin, or the Enterprise Admin who owns it."""
    model, _ = _model(item_type)
    item = db.get(model, item_id)
    if item is None or not (actor.is_super_admin or (actor.role == "merchant" and item.tenant_id == actor.tenant_id)):
        raise HTTPException(404, f"{item_type.capitalize()} not found")
    return item


def _view(db: Session, item_type: str, item, row: ItemCommission | None, config) -> dict:
    percent, source = _enterprise_percent(config)
    own_percent = row.commission_percent if row is not None else None
    own_fixed = row.commission_fixed_fee if row is not None else None
    if own_percent is not None:
        percent, source = to_decimal(own_percent), item_type
    if own_fixed is not None:
        fixed, fixed_currency, fixed_source, basis = to_decimal(own_fixed), row.currency, item_type, "per_order_line"
    else:
        fixed = to_decimal(config.fixed_fee) if config is not None else Decimal(0)
        fixed_currency = config.currency if config is not None else currency_service.base_currency()
        fixed_source, basis = "enterprise" if config is not None else "platform_default", "per_payment"
    return {
        f"{item_type}_id": str(item.id), "name": getattr(item, _model(item_type)[1].key), "tenant_id": str(item.tenant_id) if item.tenant_id else None,
        "currency": item.currency, "commission_percent": _num(own_percent), "commission_fixed_fee": _num(own_fixed),
        "effective_commission_percent": _num(percent), "effective_commission_fixed_fee": _num(fixed), "effective_commission_fixed_fee_currency": fixed_currency,
        "effective_commission_fixed_fee_basis": basis, "commission_source": source, "commission_fixed_fee_source": fixed_source,
    }


def get(db: Session, actor, item_type: str, item_id: UUID) -> dict:
    item = _item(db, actor, item_type, item_id)
    return _view(db, item_type, item, _override(db, item_type, item.id), _config(db, item.tenant_id))


def save(db: Session, actor, item_type: str, item_id: UUID, changes: dict) -> dict:
    """Super Admin only. Only what is sent changes; an explicit null goes back to inheriting."""
    if not actor.is_super_admin:
        raise HTTPException(403, {"code": "COMMISSION_OVERRIDE_FORBIDDEN", "message": "Only a Super Admin can set commission"})
    item = _item(db, actor, item_type, item_id)
    row = _override(db, item_type, item.id)
    before = {"commission_percent": _num(row.commission_percent) if row else None, "commission_fixed_fee": _num(row.commission_fixed_fee) if row else None}
    currency = str(item.currency or currency_service.base_currency()).upper()
    if row is None:
        row = ItemCommission(item_type=item_type, item_id=item.id, tenant_id=item.tenant_id, currency=currency)
        db.add(row)
    if "commission_percent" in changes:
        row.commission_percent = changes["commission_percent"]
    if "commission_fixed_fee" in changes:
        row.commission_fixed_fee, row.currency = changes["commission_fixed_fee"], currency
    row.updated_by = actor.id
    after = {"commission_percent": _num(row.commission_percent), "commission_fixed_fee": _num(row.commission_fixed_fee)}
    finance_audit.record(db, actor, "item_commission_saved", f"{item_type}_commission", item.id, before=before, after=after, tenant_id=item.tenant_id)
    db.commit()
    return get(db, actor, item_type, item_id)


def list_items(db: Session, actor, item_type: str, *, enterprise_id: UUID | None, offset: int, limit: int) -> dict:
    model, name = _model(item_type)
    query = db.query(model).filter(model.is_deleted.is_(False))
    if actor.role == "merchant":
        query = query.filter(model.tenant_id == actor.tenant_id)
    elif not actor.is_super_admin:
        raise HTTPException(403, "Commission is for businesses and the platform")
    if enterprise_id:
        query = query.filter(model.enterprise_id == enterprise_id)
    total = query.count()
    items = query.order_by(name, model.id).offset(offset).limit(limit).all()
    rows = {r.item_id: r for r in db.query(ItemCommission).filter(ItemCommission.item_type == item_type, ItemCommission.item_id.in_([i.id for i in items])).all()}
    configs: dict = {}
    for item in items:
        configs.setdefault(item.tenant_id, _config(db, item.tenant_id))
    return {"items": [_view(db, item_type, i, rows.get(i.id), configs[i.tenant_id]) for i in items], "total": total, "offset": offset, "limit": limit}


# ---------------------------------------------------------------- at payment time

def snapshot(db: Session, payable, charge_currency: str) -> dict | None:
    """The rates each line of this payment is charged at, in the order of the lines. None when no business is paid."""
    if not payable.tenant_id:
        return None
    config = _config(db, payable.tenant_id)
    percent, source = _enterprise_percent(config)
    decimals = currency_service.decimals_for(db, charge_currency)
    lines = []
    for line in payable.lines:
        row = _override(db, line.item_type, line.item_id) if line.item_type in ITEM_TYPES and line.item_id else None
        own_percent = row.commission_percent if row is not None else None
        fixed = None
        if row is not None and row.commission_fixed_fee is not None:
            amount = to_decimal(row.commission_fixed_fee)
            if amount and row.currency != charge_currency:
                amount = amount * currency_service.rate_between(db, row.currency, charge_currency, enforce_age=False)[0]
            fixed = format(quantize(amount, decimals), "f")
        lines.append({
            "item_type": line.item_type, "item_id": str(line.item_id) if line.item_id else None,
            "percent": _num(own_percent if own_percent is not None else percent), "source": line.item_type if own_percent is not None else source, "fixed": fixed,
        })
    return {
        "lines": lines, "enterprise_fixed": _num(config.fixed_fee) if config is not None else "0",
        "enterprise_fixed_currency": config.currency if config is not None else currency_service.base_currency(),
    }


# ---------------------------------------------------------------- at settlement time

def for_payment(db: Session, payment, *, rate: Decimal, payout: str, decimals: int, pre_tax: Decimal) -> dict | None:
    """Commission of one paid payment in the payout currency, from its saved rates. None for a payment without them."""
    saved = payment.commission_snapshot
    paid_lines = payment.lines or []
    if not saved or len(saved["lines"]) != len(paid_lines):
        return None
    nets = [to_decimal(line["charge_net_amount"]) for line in paid_lines]
    rates = [to_decimal(line["percent"]) for line in saved["lines"]]
    uniform = len(set(rates)) == 1
    if uniform:
        commission, blended = quantize(pre_tax * rates[0] / 100, decimals), rates[0]
    else:
        weighted = sum((net * pct for net, pct in zip(nets, rates)), Decimal(0))
        commission = quantize(weighted / 100 * rate, decimals)
        blended = quantize(weighted / sum(nets), 6) if sum(nets) else Decimal(0)

    own_fixed = sum((to_decimal(line["fixed"]) for line in saved["lines"] if line["fixed"] is not None), Decimal(0))
    fixed = own_fixed * rate
    if any(line["fixed"] is None for line in saved["lines"]):
        amount = to_decimal(saved.get("enterprise_fixed") or 0)
        currency = saved.get("enterprise_fixed_currency") or payout
        if amount and currency != payout:
            amount = currency_service.convert(db, amount, currency, payout)[0]
        fixed += amount
    sources = {line["source"] for line in saved["lines"]}
    details = [{"description": paid["description"], "item_type": line["item_type"], "item_id": line["item_id"], "commission_percent": line["percent"],
                "commission_amount": format(quantize(net * pct / 100 * rate, decimals), "f"), "commission_source": line["source"]}
               for paid, line, net, pct in zip(paid_lines, saved["lines"], nets, rates)]
    return {"commission": commission, "fixed": quantize(fixed, decimals), "percent": blended, "source": sources.pop() if len(sources) == 1 else "mixed",
            "lines": details}
