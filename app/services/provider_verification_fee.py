"""The applicant verification fee: a one-time charge an individual provider pays for the checking of their application.

* A Super Admin turns it on in `PUT /physicians/verification-fee` (amount, currency, whether the price includes tax, when it is collected, who is waived).
* It is paid through the normal payment flow as `purchase_type = provider_verification`, `purchase_id = the application id` (quote, checkout, gateway, tax,
  invoice, refund all work as for any payment). It belongs to the platform, not to a business, so it is never part of a business's settlement.
* The fee belongs to the application, not to a submission. There is one `provider_verification_charges` row per application: when the reviewer sends the
  application back (Request Changes) and the applicant resubmits it, the row is already `paid` and nothing is asked again. Two payments for one application
  cannot both go through (the payment service refuses a second while one is open or paid); if one is captured anyway it is flagged for reconciliation.
* A fee refunded by an administrator is not asked for again on that application. A rejected application starts over: a new application is a new fee.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.commerce_config_model import PlatformSetting
from app.models.physician_model import PhysicianApplication, PhysicianApplicationEvent, ProviderVerificationCharge
from app.services import currency_service, finance_audit
from app.utils.money import quantize, to_decimal

KEY = "provider_verification_fee"
PURCHASE_TYPE = "provider_verification"
DEFAULTS = {"enabled": False, "amount": "0.00", "currency": None, "prices_include_tax": False, "collect_before": "submit", "waived_countries": [], "waived_professions": [],
            "description": "Application verification fee"}


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def read(db: Session) -> dict:
    row = db.get(PlatformSetting, KEY)
    data = {**DEFAULTS, **(row.value if row else {})}
    data["currency"] = data["currency"] or currency_service.base_currency()
    return data


def save(db: Session, actor, body) -> dict:
    if not actor.is_super_admin:
        raise _err(403, "NOT_AUTHORIZED", "Only a Super Admin can change the verification fee")
    data = body.model_dump(mode="json")
    data["currency"] = (data["currency"] or currency_service.base_currency()).upper()
    data["waived_countries"] = sorted({c.strip().upper() for c in data["waived_countries"] if c and c.strip()})
    data["waived_professions"] = sorted({p.strip().lower() for p in data["waived_professions"] if p and p.strip()})
    if data["enabled"] and to_decimal(data["amount"]) <= 0:
        raise _err(422, "AMOUNT_REQUIRED", "Set an amount above zero before turning the fee on")
    data["amount"] = format(quantize(to_decimal(data["amount"]), currency_service.decimals_for(db, data["currency"])), "f")
    before = read(db)
    row = db.query(PlatformSetting).filter_by(key=KEY).with_for_update().first()
    if row is None:
        row = PlatformSetting(key=KEY)
        db.add(row)
    row.value, row.updated_by = data, actor.id
    finance_audit.record(db, actor, "provider_verification_fee_updated", "provider_verification_fee", KEY, before=before, after=data)
    db.commit()
    return read(db)


def charge_of(db: Session, application_id: UUID) -> ProviderVerificationCharge | None:
    return db.query(ProviderVerificationCharge).filter(ProviderVerificationCharge.application_id == application_id).first()


def _rule_waiver(cfg: dict, app: PhysicianApplication) -> str | None:
    if app.country and app.country.upper() in cfg["waived_countries"]:
        return f"No fee for applicants in {app.country.upper()}"
    if app.profession and app.profession.lower() in cfg["waived_professions"]:
        return f"No fee for {app.profession}"
    return None


def state(db: Session, app: PhysicianApplication) -> dict:
    """What the applicant owes for this application. state: not_required | unpaid | paid | waived | refunded."""
    cfg = read(db)
    row = charge_of(db, app.id)
    idle = not cfg["enabled"] and row is None                       # nothing owed and nothing paid: no need to look the currency up
    amount = Decimal("0.00") if idle else quantize(to_decimal(cfg["amount"]), currency_service.decimals_for(db, cfg["currency"]))
    base = {"enabled": cfg["enabled"], "amount": amount, "currency": cfg["currency"], "prices_include_tax": cfg["prices_include_tax"], "collect_before": cfg["collect_before"],
            "description": cfg["description"], "payment_id": row.payment_id if row else None, "paid_at": row.paid_at if row else None, "waived_reason": None,
            "checkout": None}
    if row is not None and row.status in ("paid", "refunded"):
        paid = quantize(to_decimal(row.amount), currency_service.decimals_for(db, row.currency)) if row.amount is not None else amount
        return {**base, "required": False, "state": row.status, "amount": paid, "currency": row.currency or cfg["currency"], "can_pay": False}
    if row is not None and row.status == "waived":
        return {**base, "required": False, "state": "waived", "waived_reason": row.waived_reason, "can_pay": False}
    if not cfg["enabled"]:
        return {**base, "required": False, "state": "not_required", "can_pay": False}
    why = _rule_waiver(cfg, app)
    if why:
        return {**base, "required": False, "state": "waived", "waived_reason": why, "can_pay": False}
    can_pay = app.status != "rejected"
    return {**base, "required": True, "state": "unpaid", "can_pay": can_pay, "checkout": {"purchase_type": PURCHASE_TYPE, "purchase_id": str(app.id), "currency": cfg["currency"]} if can_pay else None}


def require_cleared(db: Session, app: PhysicianApplication, stage: str) -> None:
    """402 VERIFICATION_FEE_REQUIRED while the fee is owed at this stage ("submit", or "approval" when the fee is collected before approval)."""
    current = state(db, app)
    if current["state"] != "unpaid":
        return
    if stage == current["collect_before"]:
        raise _err(402, "VERIFICATION_FEE_REQUIRED", "The verification fee has to be paid first", amount=format(current["amount"], "f"), currency=current["currency"], checkout=current["checkout"])


def waive(db: Session, actor: dict, app: PhysicianApplication, reason: str) -> dict:
    if actor.get("role") != "super_admin":
        raise _err(403, "NOT_AUTHORIZED", "Only a Super Admin can waive the verification fee")
    reason = " ".join((reason or "").split())
    if len(reason) < 3:
        raise _err(422, "REASON_REQUIRED", "Say why the fee is waived")
    row = charge_of(db, app.id)
    if row is not None and row.status in ("paid", "refunded"):
        raise _err(409, "FEE_ALREADY_PAID", "The fee has already been paid")
    if row is None:
        row = ProviderVerificationCharge(application_id=app.id, user_id=app.user_id, status="waived")
        db.add(row)
    row.status, row.waived_reason, row.waived_by = "waived", reason[:255], UUID(str(actor["id"]))
    db.add(PhysicianApplicationEvent(application_id=app.id, action="verification_fee_waived", from_status=app.status, to_status=app.status, actor_id=UUID(str(actor["id"])),
                                     actor_role="super_admin", note=reason[:255]))
    db.commit()
    return state(db, app)


# ---------------------------------------------------------------- the payment side

def payable(db: Session, actor, purchase_id):
    from app.services.payment_payables import Payable, PayLine, _forbidden, _not_found, _uuid

    app = db.query(PhysicianApplication).filter(PhysicianApplication.id == _uuid(purchase_id, "purchase_id")).with_for_update().first()
    if app is None:
        raise _not_found("Application")
    if str(app.user_id) != actor.id and not actor.is_super_admin:
        raise _forbidden()
    current = state(db, app)
    if current["state"] in ("paid", "refunded"):
        raise _err(409, "FEE_ALREADY_PAID", "The verification fee for this application has already been paid")
    if not current["can_pay"]:
        raise _err(409, "FEE_NOT_REQUIRED", "There is no verification fee to pay for this application")
    return Payable(purchase_type=PURCHASE_TYPE, purchase_id=str(app.id), tenant_id=None, payer_user_id=app.user_id, payer_email=(app.email or actor.email),
                   payer_name=app.full_name, currency=current["currency"], lines=[PayLine(current["description"], Decimal(current["amount"]), 1, "service")],
                   description=current["description"], prices_include_tax=bool(current["prices_include_tax"]), country=app.country)


def on_paid(db: Session, payment) -> None:
    """Records the fee as paid. A second captured payment for the same application is flagged so it is refunded, never kept."""
    from app.services.payment_payables import _paid_without_fulfilment

    app = db.get(PhysicianApplication, UUID(payment.purchase_id))
    if app is None:
        _paid_without_fulfilment(payment, "the application no longer exists")
        return
    row = charge_of(db, app.id)
    if row is not None and row.status == "paid" and row.payment_id != payment.id:
        _paid_without_fulfilment(payment, "the verification fee of this application was already paid")
        return
    if row is None:
        row = ProviderVerificationCharge(application_id=app.id, user_id=app.user_id, status="paid")
        db.add(row)
    row.status, row.amount, row.currency, row.payment_id, row.paid_at, row.waived_reason, row.waived_by = (
        "paid", payment.charge_total, payment.charge_currency, payment.id, datetime.utcnow(), None, None)
    db.add(PhysicianApplicationEvent(application_id=app.id, action="verification_fee_paid", from_status=app.status, to_status=app.status, actor_id=payment.customer_user_id,
                                     actor_role="applicant", note=f"{payment.charge_currency} {payment.charge_total}"))


def on_refunded(db: Session, payment, fully: bool) -> None:
    if not fully:
        return
    row = charge_of(db, UUID(payment.purchase_id))
    if row is not None and row.payment_id == payment.id:
        row.status = "refunded"
