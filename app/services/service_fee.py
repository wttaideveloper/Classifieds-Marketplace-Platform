"""The buyer-facing platform service fee: the Super Admin's policy, working the fee out at checkout, and splitting it out again.

The policy is off until the Super Admin switches it on (PUT /finance/service-fee-policy). The fee is percent of the item amount (after coupon,
before tax) plus a fixed amount, kept between min and max, with optional values per purchase type. It is the platform's money: it is stored on the
payment apart from the items (`service_fee`, `service_fee_tax`), so commission and Enterprise payouts never include it.

`buyer_service_fee_taxable` is false until a tax adviser says otherwise. When true the fee is taxed by our own tax rules with the platform as the
seller (never by the business's tax profile, and not filed through Stripe Tax).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.commerce_config_model import PlatformSetting
from app.services import currency_service, finance_audit, tax_service
from app.utils.money import quantize, to_decimal

KEY = "service_fee_policy"
PURCHASE_TYPES = ("cart_order", "service_order", "event_order", "training_order", "custom")   # never subscriptions or provider verification
OVERRIDABLE = ("enabled", "percent", "fixed", "min", "max")
NULLABLE = ("currency", "min", "max", "tax_class", "tax_supplier_country", "tax_supplier_state")
DEFAULTS = {
    "enabled": False, "percent": "0", "fixed": "0", "currency": None, "min": None, "max": None, "label": "Service fee",
    "buyer_service_fee_taxable": False, "tax_class": None, "tax_supplier_country": None, "tax_supplier_state": None,
    "refundable": True, "purchase_types": {},
}


def _err(message: str, field_name: str | None = None) -> HTTPException:
    errors = [{"field": field_name, "message": message}] if field_name else []
    return HTTPException(status_code=422, detail={"code": "INVALID_SERVICE_FEE_POLICY", "message": message, "errors": errors})


# ---------------------------------------------------------------- the policy

def read(db: Session) -> dict:
    row = db.get(PlatformSetting, KEY)
    return {**DEFAULTS, **(row.value if row is not None else {})}


def _text(value):
    return format(value, "f") if isinstance(value, Decimal) else value


def save(db: Session, actor, changes: dict) -> dict:
    """Only what is sent changes; null clears an optional value. `purchase_types`, when sent, replaces the whole map."""
    before = read(db)
    policy = dict(before)
    for name, value in changes.items():
        if name == "purchase_types":
            value = value or {}
            unknown = sorted(set(value) - set(PURCHASE_TYPES))
            if unknown:
                raise _err(f"A service fee cannot be set for {', '.join(unknown)}", "purchase_types")
            policy[name] = {kind: {k: _text(v) for k, v in (terms_ or {}).items() if v is not None} for kind, terms_ in value.items()}
        elif value is None and name not in NULLABLE:
            continue
        else:
            policy[name] = _text(value)
    if policy["currency"]:
        policy["currency"] = currency_service.require_active_currency(db, policy["currency"]).code
    for where, values in [("", policy), *[(f"purchase_types.{k}.", {**policy, **v}) for k, v in policy["purchase_types"].items()]]:
        low, high = values.get("min"), values.get("max")
        if low is not None and high is not None and to_decimal(low) > to_decimal(high):
            raise _err("The minimum fee is more than the maximum", f"{where}min")
    row = db.get(PlatformSetting, KEY)
    if row is None:
        row = PlatformSetting(key=KEY)
        db.add(row)
    row.value, row.updated_by = policy, actor.id
    finance_audit.record(db, actor, "service_fee_policy_updated", "service_fee_policy", KEY, before=before, after=policy)
    db.commit()
    return read(db)


def terms(policy: dict, purchase_type: str) -> dict | None:
    """The values that apply to this kind of purchase, or None when no fee is charged on it."""
    if purchase_type not in PURCHASE_TYPES:
        return None
    own = (policy.get("purchase_types") or {}).get(purchase_type) or {}
    values = {**{name: policy.get(name) for name in OVERRIDABLE}, **own}
    if not values.get("enabled"):
        return None
    return {**values, "source": "purchase_type_override" if own else "platform_default"}


# ---------------------------------------------------------------- working it out

@dataclass
class Fee:
    net_item: Decimal                  # item currency
    tax_item: Decimal
    net: Decimal                       # the currency the customer pays in
    tax: Decimal
    details: dict                      # kept on the payment
    breakdown: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def compute(db: Session, payable, billing: dict, *, subtotal_item, charge_currency: str, rate: Decimal, payer_user_id, enforce_age: bool = True) -> Fee | None:
    """The fee for this checkout, or None when there is none. `subtotal_item` is the item amount after coupon, before tax, in the item currency."""
    policy = read(db)
    applies = terms(policy, payable.purchase_type)
    subtotal_item = to_decimal(subtotal_item)
    if applies is None or subtotal_item <= 0:
        return None
    item_currency = payable.currency
    item_decimals = currency_service.decimals_for(db, item_currency)
    decimals = currency_service.decimals_for(db, charge_currency)
    policy_currency = policy.get("currency") or currency_service.base_currency()

    def in_item(value) -> Decimal | None:
        if value is None:
            return None
        amount = to_decimal(value)
        if amount == 0 or policy_currency == item_currency:
            return amount
        return amount * currency_service.rate_between(db, policy_currency, item_currency, enforce_age=enforce_age)[0]

    percent = to_decimal(applies.get("percent") or 0)
    fixed, low, high = in_item(applies.get("fixed") or 0), in_item(applies.get("min")), in_item(applies.get("max"))
    net_item = subtotal_item * percent / 100 + fixed
    if low is not None:
        net_item = max(net_item, low)
    if high is not None:
        net_item = min(net_item, high)
    net_item = quantize(net_item, item_decimals)
    if net_item <= 0:
        return None
    net = quantize(net_item * rate, decimals)

    taxable = bool(policy.get("buyer_service_fee_taxable"))
    tax_item, tax, breakdown, calc, warnings = Decimal(0), Decimal(0), [], None, []
    if taxable:
        calc = _tax(db, policy, payable, billing, net_item, payer_user_id)
        tax_item = to_decimal(calc["tax_total"])
        line = calc["lines"][0]
        for component in line["taxes"]:
            amount = quantize(component["tax_amount"] * rate, decimals)
            tax += amount
            breakdown.append({"tax_type": component["tax_type"], "name": component["name"], "rate": component["rate"], "country": calc["jurisdiction"]["country"],
                              "state": calc["jurisdiction"]["state"], "taxable_amount": net, "tax_amount": amount, "service_fee": True})
        if not line["taxes"] and not calc["is_exempt"]:
            warnings.append("service_fee_taxable_but_no_tax_rule")

    details = {
        "label": policy.get("label") or DEFAULTS["label"], "rate_percent": format(percent, "f") if percent else None,
        "fixed_amount": format(quantize(fixed * rate, decimals), "f") if fixed else None, "taxable": taxable, "refundable": bool(policy.get("refundable")),
        "source": applies["source"], "policy_currency": policy_currency, "item_amount": format(net_item, "f"), "item_tax": format(tax_item, "f"), "calc": calc,
    }
    return Fee(net_item=net_item, tax_item=tax_item, net=net, tax=tax, details=details, breakdown=breakdown, warnings=warnings)


def _tax(db: Session, policy: dict, payable, billing: dict, net_item: Decimal, payer_user_id) -> dict:
    """Tax on the fee by our own rules. The platform is the seller, so no business tax profile is read."""
    from app.services import tax_engine

    country = (billing.get("country") or payable.country or "").strip().upper()
    ctx = tax_service.build_context(
        db, currency=payable.currency, customer_country=country, customer_state=billing.get("state") or payable.state, customer_tax_id=billing.get("tax_id"),
        customer_is_business=bool(billing.get("is_business")), tenant_id=None, user_id=payer_user_id,
    )
    ctx.warnings = [w for w in ctx.warnings if w != "supplier_tax_profile_missing"]
    ctx.supplier_country, ctx.supplier_state = policy.get("tax_supplier_country"), policy.get("tax_supplier_state")
    item = tax_service.TaxItemIn(unit_amount=net_item, quantity=1, category="service", description=policy.get("label") or DEFAULTS["label"],
                                 ref="service-fee", tax_class=policy.get("tax_class"))
    return tax_engine.annotate(tax_service.calculate(db, [item], ctx), source="manual", provider="manual")


# ---------------------------------------------------------------- splitting it out of a payment

def fee_total(payment) -> Decimal:
    """Fee plus its tax, in the currency the customer paid."""
    return to_decimal(payment.service_fee or 0) + to_decimal(payment.service_fee_tax or 0)


def items_total(payment) -> Decimal:
    """What was paid for the items themselves (tax included): the business's side of the payment."""
    return to_decimal(payment.charge_total) - fee_total(payment)


def is_refundable(payment) -> bool:
    return bool((payment.service_fee_details or {}).get("refundable", True))


def refundable_total(payment) -> Decimal:
    """The most a refund request can give back: everything, or everything but a non-refundable service fee."""
    return to_decimal(payment.charge_total) if is_refundable(payment) else items_total(payment)


def refund_with_fee(payment, item_refund: Decimal, item_price: Decimal) -> Decimal:
    """A cancellation that gives back `item_refund` of an order priced `item_price` also gives back the same share of a refundable fee."""
    total = fee_total(payment)
    if not total or not is_refundable(payment) or to_decimal(item_price) <= 0:
        return to_decimal(item_refund)
    share = min(to_decimal(item_refund) / to_decimal(item_price), Decimal(1))
    return to_decimal(item_refund) + total * share
