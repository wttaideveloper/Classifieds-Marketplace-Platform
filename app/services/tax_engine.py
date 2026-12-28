"""The tax of a checkout: Stripe Tax first (when the Super Admin activated it), the manual rules otherwise or as the fallback.

    provider "manual"       the manual rules (/tax/rules)                                     tax_source "manual",          provider "manual"
    provider "stripe_tax"   Stripe Tax answered                                               tax_source "third_party",     provider "stripe_tax"
                            Stripe Tax failed, fallback_policy manual_fallback, and the       tax_source "manual_fallback", provider "manual"
                            manual rules cover the customer's country                         (logged, Finance alerted)
                            otherwise                                                         503 tax_calculation_unavailable (logged, Finance alerted)

A customer country outside supported_countries is refused (422 unsupported_tax_country), and with require_tax_class an item without a
tax class is refused (422 tax_class_missing). Tax is never silently 0.00 because a provider failed.

Every result has the manual calculation's shape (lines, taxes, breakdown, totals) plus tax_source, provider, calculation_id, expires_at,
provider_mode and tax_lines, so pricing, invoices, refunds and reports work the same whichever provider calculated it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.services import currency_service, service_fee, stripe_tax, tax_config, tax_service
from app.services.stripe_tax import TaxProviderError
from app.utils.money import quantize, to_decimal, to_minor

logger = logging.getLogger(__name__)


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def state_code(country: str | None, state: str | None) -> str | None:
    """Stripe prefers ISO 3166-2 subdivision codes ("KA" for Karnataka). A name is looked up; an unknown one is sent as given."""
    from app.services import subdivisions

    resolved = subdivisions.resolve(country, state)
    if resolved:
        return resolved
    if not state or len(state.strip()) <= 3:
        return state.strip().upper() if state else state
    try:
        import unicodedata

        import pycountry

        def plain(text: str) -> str:            # "Karnātaka" and "Karnataka" are the same state
            return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).strip().lower()

        wanted = plain(state)
        for sub in pycountry.subdivisions.get(country_code=(country or "").upper()) or []:
            if plain(sub.name) == wanted:
                return sub.code.split("-", 1)[1]
    except Exception:
        pass
    return state.strip()


# ---------------------------------------------------------------- entry point

def calculate_checkout(db: Session, items: list[tax_service.TaxItemIn], ctx: tax_service.TaxContext, *, billing: dict | None = None,
                       purchase: dict | None = None, provider: str | None = None, allow_fallback: bool = True, log: bool = True) -> dict:
    config = tax_config.current(db)
    billing = billing or {}
    country = ctx.customer_country.upper()
    supported = [c.upper() for c in (config.get("supported_countries") or [])]
    if supported and country not in supported:
        raise _err(422, "unsupported_tax_country", f"Checkout is not available for customers in {country}", supported_countries=supported)
    for item in items:
        if not item.tax_class and config.get("require_tax_class"):
            raise _err(422, "tax_class_missing", f"'{item.description or item.ref}' has no tax class, so it cannot be sold until the business sets one",
                       item=item.description or item.ref)
    chosen = provider or config["provider"]
    if chosen != "stripe_tax":
        return annotate(tax_service.calculate(db, items, ctx), source="manual", provider="manual")
    try:
        return _stripe(db, items, ctx, billing, config)
    except TaxProviderError as exc:
        context = {**(purchase or {}), "country": country, "state": ctx.customer_state, "mode": config["mode"]}
        if allow_fallback and config["fallback_policy"] == "manual_fallback" and _manual_covers(db, items, ctx):
            calc = annotate(tax_service.calculate(db, items, ctx), source="manual_fallback", provider="manual")
            calc["fallback_reason"] = {"code": exc.code, "message": exc.message}
            calc["warnings"] = [*calc.get("warnings", []), f"tax_fallback_used:{exc.code}"]
            if log:
                log_event("fallback_used", exc.code, exc.message, context)
            return calc
        if log:
            log_event("blocked", exc.code, exc.message, context)
        raise _err(503, "tax_calculation_unavailable", "Tax could not be calculated right now, so payment cannot continue. Please try again shortly",
                   retryable=exc.retryable, provider="stripe_tax", provider_error=exc.code, provider_message=exc.message[:200])


def _manual_covers(db: Session, items, ctx) -> bool:
    """Whether the manual rules can really price this checkout when Stripe Tax cannot: every line is matched by at least one rule (for its
    category / tax class, the customer's place and the supplier's place), or is legitimately untaxed (an approved exemption certificate, a seller
    not registered for tax, a tax_exempt / zero_rated class). Rules that exist for the country but match none of the items do NOT cover them:
    the checkout is refused instead of being priced at 0.00."""
    if ctx.customer_exemption is not None or not ctx.supplier_registered:
        return True
    calc = tax_service.calculate(db, items, ctx)
    return all((item.tax_class or "") in tax_config.ZERO_TAX_CLASSES or bool(line["taxes"]) for item, line in zip(items, calc["lines"]))


def annotate(calc: dict, *, source: str, provider: str, calculation_id: str | None = None, expires_at: datetime | None = None,
             mode: str | None = None) -> dict:
    calc.update({"tax_source": source, "provider": provider, "calculation_id": calculation_id, "expires_at": expires_at, "provider_mode": mode})
    calc["tax_lines"] = tax_lines(calc.get("breakdown") or [])
    return calc


def tax_lines(breakdown: list[dict], amount_key: str = "tax_amount") -> list[dict]:
    return [{"name": r.get("name"), "tax_type": r.get("tax_type"), "rate": r.get("rate"), "amount": r.get(amount_key), "taxable_amount": r.get("taxable_amount"),
             "jurisdiction": r.get("jurisdiction") or {"country": r.get("country"), "state": r.get("state"), "level": "state" if r.get("state") else "country"}}
            for r in breakdown]


# ---------------------------------------------------------------- Stripe Tax

def client(config: dict, session=None) -> stripe_tax.StripeTax:
    key, _ = tax_config.stripe_key()
    return stripe_tax.StripeTax(key, timeout=float(config.get("timeout_seconds") or 8), session=session)


_session = None          # tests put a fake HTTP session here


def _checked_origin(country: str | None, state: str | None, postal_code: str | None):
    """The supplier's address as Stripe Tax needs it. A US origin without a ZIP, or a state that does not exist, is a setup problem Finance can fix:
    it is named here instead of coming back from Stripe as an unexplained failure."""
    from app.services import subdivisions

    country = (country or "").strip().upper() or None
    postal_code = (postal_code or "").strip() or None
    if country == "US" and not postal_code:
        raise TaxProviderError("The business's tax address has no ZIP code. Stripe Tax needs it for a US origin: add postal_code to the business's tax profile "
                               "(PUT /tax/merchant-profile) or, for the platform's own registration, registration_postal_code (PUT /tax/provider-config)",
                               code="origin_postal_code_missing", retryable=False)
    if country in subdivisions.CHECKED_COUNTRIES and state and subdivisions.resolve(country, state) is None:
        raise TaxProviderError(f"The tax address state '{state}' is not a state of {subdivisions.CHECKED_COUNTRIES[country]}. Correct it in the tax profile "
                               "(PUT /tax/merchant-profile) or the platform registration (PUT /tax/provider-config)", code="origin_state_invalid", retryable=False)
    return country, state, postal_code


def _stripe(db: Session, items, ctx, billing: dict, config: dict) -> dict:
    decimals = currency_service.decimals_for(db, ctx.currency)
    lines, sent = [], {}
    for index, item in enumerate(items):
        ref = item.ref or f"line-{index + 1}"
        klass = item.tax_class
        if klass and klass not in (config.get("tax_codes") or {}):
            # An older free-text class (a product saved with "standard", "General" ...) that the platform never mapped: treated as not set, so the
            # item is priced as the default class of its kind (a product: standard_product). The quote says so in `warnings`.
            ctx.warnings.append(f"tax_class_unmapped:{klass}")
            klass = None
        klass = klass or tax_config.default_class(item.category)
        code = tax_config.tax_code_for(config, klass)
        if not code:
            raise TaxProviderError(f"The tax class {klass or '(none)'} has no Stripe tax code yet. Finance sets it with PUT /tax/provider-config (tax_codes)",
                                   code="tax_code_missing", retryable=False)
        total = quantize(to_decimal(item.unit_amount) * item.quantity, decimals)
        sent[ref] = (item, klass, total)
        if total > 0:
            lines.append(stripe_tax.StripeTaxLine(reference=ref, amount_minor=to_minor(total, decimals), quantity=item.quantity, tax_code=code,
                                                  inclusive=ctx.prices_include_tax))
    tax_ids, override = [], None
    if ctx.customer_exemption is not None:
        override = "customer_exempt"
    reg = ctx.customer_registration
    if reg is not None:
        kind = stripe_tax.tax_id_type(reg.id_type, reg.country)
        if kind:
            tax_ids.append({"type": kind, "value": reg.number})
        if override is None and ctx.supplier_country and ctx.supplier_country.upper() != ctx.customer_country.upper():
            override = "reverse_charge"
    origin_country = ctx.supplier_country or config.get("registration_country")
    origin_state = ctx.supplier_state if ctx.supplier_country else config.get("registration_state")
    origin_postal = ctx.supplier_postal_code if ctx.supplier_country else config.get("registration_postal_code")
    origin_country, origin_state, origin_postal = _checked_origin(origin_country, origin_state, origin_postal)
    request = stripe_tax.StripeTaxRequest(
        currency=ctx.currency, lines=lines, country=ctx.customer_country.upper(), state=state_code(ctx.customer_country, ctx.customer_state),
        postal_code=billing.get("postal_code"), city=billing.get("city"), line1=billing.get("address_line1"), tax_ids=tax_ids, taxability_override=override,
        origin={"country": origin_country, "state": state_code(origin_country, origin_state), "postal_code": origin_postal} if origin_country else None,
    )
    body = client(config, _session).calculate(request) if lines else {"id": None, "line_items": {"data": []}}
    return _from_stripe(db, body, sent, ctx, decimals, config)


def _from_stripe(db: Session, body: dict, sent: dict, ctx, decimals: int, config: dict) -> dict:
    def amount(minor) -> Decimal:
        return quantize(Decimal(int(minor or 0)).scaleb(-decimals), decimals)

    data = {li.get("reference"): li for li in ((body.get("line_items") or {}).get("data") or [])}
    warnings = list(ctx.warnings)
    lines, breakdown_map, any_exempt, any_reverse = [], {}, False, False
    for ref, (item, klass, total) in sent.items():
        li = data.get(ref)
        if li is None and total > 0:
            raise TaxProviderError("Stripe Tax did not return every line", code="unreadable_response")
        tax = amount((li or {}).get("amount_tax"))
        line_amount = amount((li or {}).get("amount")) if li else total
        net = line_amount - tax if ctx.prices_include_tax else line_amount
        taxes = []
        for part in (li or {}).get("tax_breakdown") or []:
            reason = part.get("taxability_reason")
            details = part.get("tax_rate_details") or {}
            where = part.get("jurisdiction") or {}
            any_exempt = any_exempt or reason == "customer_exempt"
            any_reverse = any_reverse or reason == "reverse_charge"
            if reason == "not_collecting":
                warnings.append(f"stripe_not_collecting_{(where.get('country') or ctx.customer_country).upper()}")
            part_amount = amount(part.get("amount"))
            if part_amount == 0 and reason != "reverse_charge":
                continue
            entry = {"rule_id": None, "rule_version": None, "tax_type": (details.get("tax_type") or "tax").upper()[:20],
                     "name": (details.get("display_name") or where.get("display_name") or details.get("tax_type") or "Tax")[:60],
                     "rate": stripe_tax.percent(details.get("percentage_decimal")), "taxable_amount": amount(part.get("taxable_amount")), "tax_amount": part_amount,
                     "reverse_charge": reason == "reverse_charge", "taxability_reason": reason,
                     "jurisdiction": {"country": where.get("country"), "state": where.get("state"), "level": where.get("level"), "name": where.get("display_name")}}
            taxes.append(entry)
            key = (entry["tax_type"], entry["name"], entry["rate"], where.get("country"), where.get("state"))
            row = breakdown_map.setdefault(key, {"tax_type": entry["tax_type"], "name": entry["name"], "rate": entry["rate"], "country": where.get("country"),
                                                  "state": where.get("state"), "jurisdiction": entry["jurisdiction"], "taxable_amount": Decimal(0), "tax_amount": Decimal(0)})
            row["taxable_amount"] += entry["taxable_amount"]
            row["tax_amount"] += part_amount
        lines.append({"ref": ref, "description": item.description, "category": item.category, "tax_class": klass, "quantity": item.quantity,
                      "unit_amount": quantize(to_decimal(item.unit_amount), decimals), "net_amount": net, "tax_amount": tax, "gross_amount": net + tax,
                      "taxes": taxes, "stripe_line_item": (li or {}).get("id")})
    subtotal = sum((l["net_amount"] for l in lines), Decimal(0))
    tax_total = sum((l["tax_amount"] for l in lines), Decimal(0))
    note = "Reverse charge: the customer accounts for the tax" if any_reverse else None
    expires = body.get("expires_at")
    calc = {
        "currency": ctx.currency, "prices_include_tax": ctx.prices_include_tax, "subtotal": subtotal, "tax_total": tax_total, "total": subtotal + tax_total,
        "is_exempt": any_exempt, "exempt_reason": f"Exemption certificate {ctx.customer_exemption.number}" if any_exempt and ctx.customer_exemption else None,
        "reverse_charge": any_reverse, "note": note, "warnings": list(dict.fromkeys(warnings)),
        "jurisdiction": {"country": ctx.customer_country.upper(), "state": ctx.customer_state, "supplier_country": ctx.supplier_country,
                         "supplier_state": ctx.supplier_state},
        "lines": lines, "breakdown": list(breakdown_map.values()),
    }
    return annotate(calc, source="third_party", provider="stripe_tax", calculation_id=body.get("id"),
                    expires_at=datetime.utcfromtimestamp(int(expires)) if expires else None, mode=config.get("mode"))


# ---------------------------------------------------------------- the Stripe Tax transaction of a payment and its refunds

def record_transaction(db: Session, payment) -> None:
    """After the payment succeeded: Stripe Tax records the tax for filing. A failure never fails the payment: it is kept as
    pending_retry and the finance job tries again."""
    details = dict(payment.tax_details or {})
    if details.get("provider") != "stripe_tax" or not details.get("calculation_id") or details.get("stripe_tax_transaction_id"):
        return
    try:
        body = client(tax_config.current(db), _session).record(details["calculation_id"], f"pay-{payment.id}")
        details.update({"stripe_tax_transaction_id": body.get("id"), "stripe_tax_transaction_status": "recorded", "stripe_tax_transaction_error": None})
    except TaxProviderError as exc:
        details.update({"stripe_tax_transaction_status": "pending_retry", "stripe_tax_transaction_error": f"{exc.code}: {exc.message}"[:255]})
        log_event("transaction_failed", exc.code, exc.message, {"payment_id": str(payment.id), "tenant_id": str(payment.tenant_id) if payment.tenant_id else None})
    payment.tax_details = details


def reverse_for_refund(db: Session, payment, refund) -> None:
    """A refund reverses its share of the recorded Stripe Tax transaction: the whole of it when the payment is fully refunded by one refund,
    otherwise the refunded amount (tax included, in the payment's item currency)."""
    details = payment.tax_details or {}
    transaction = details.get("stripe_tax_transaction_id")
    if details.get("provider") != "stripe_tax" or refund.tax_reversal_id:
        return
    if not transaction:
        refund.tax_reversal_status = "pending_retry"           # the payment's own transaction is not recorded yet: both are retried
        return
    # Stripe Tax holds the items only: the service fee and its tax are left out of the share
    fee_part = to_decimal(refund.service_fee_refunded or 0) + to_decimal(refund.service_fee_tax_refunded or 0)
    share = (to_decimal(refund.amount) - fee_part) / service_fee.items_total(payment)
    if share <= 0:
        return
    whole = share >= 1
    decimals = currency_service.decimals_for(db, payment.item_currency)
    fee_details = payment.service_fee_details or {}
    items_total = to_decimal(payment.total_amount) - to_decimal(fee_details.get("item_amount") or 0) - to_decimal(fee_details.get("item_tax") or 0)
    flat = None if whole else to_minor(quantize(items_total * share, decimals), decimals)
    try:
        body = client(tax_config.current(db), _session).reverse(transaction, f"refund-{refund.id}", flat_amount_minor=flat)
        refund.tax_reversal_id, refund.tax_reversal_status = body.get("id"), "recorded"
    except TaxProviderError as exc:
        refund.tax_reversal_status = "pending_retry"
        log_event("reversal_failed", exc.code, exc.message, {"payment_id": str(payment.id), "refund_id": str(refund.id)})


def retry_pending(db: Session) -> dict:
    """The finance job: Stripe Tax transactions and reversals that failed are sent again."""
    from app.models.payment_model import Payment, Refund

    recorded = reversed_ = 0
    since = datetime.utcnow() - timedelta(days=90)                 # a Stripe Tax calculation can only be recorded for 90 days
    paid = db.query(Payment).filter(Payment.status.in_(("succeeded", "partially_refunded", "refunded")), Payment.provider.isnot(None),
                                    Payment.captured_at >= since).all()
    for payment in paid:
        details = payment.tax_details or {}
        if details.get("provider") == "stripe_tax" and details.get("stripe_tax_transaction_status") == "pending_retry":
            record_transaction(db, payment)
            recorded += int((payment.tax_details or {}).get("stripe_tax_transaction_status") == "recorded")
    for refund in db.query(Refund).filter(Refund.tax_reversal_status == "pending_retry").all():
        reverse_for_refund(db, db.get(Payment, refund.payment_id), refund)
        reversed_ += int(refund.tax_reversal_status == "recorded")
    db.commit()
    return {"transactions_recorded": recorded, "reversals_recorded": reversed_}


# ---------------------------------------------------------------- provider log and Finance alerts

ALERTS = {"blocked": "tax_provider_failure", "fallback_used": "tax_fallback_used", "transaction_failed": "tax_provider_failure",
          "reversal_failed": "tax_provider_failure"}


def log_event(kind: str, code: str, message: str, context: dict | None = None) -> None:
    """Kept in pay_tax_provider_events (its own session: a blocked checkout rolls back, the log stays) and announced to the Super Admins
    (Finance) at most once an hour per kind of failure."""
    from app.services import payment_notifications

    context = {k: (str(v) if v is not None and not isinstance(v, (str, int, float, bool)) else v) for k, v in (context or {}).items()}
    now = datetime.utcnow()

    def deliver():
        from app.db.database import SessionLocal
        from app.models.payment_model import TaxProviderEvent

        with SessionLocal() as session:
            session.add(TaxProviderEvent(provider="stripe_tax", event=kind, error_code=(code or "")[:60], message=(message or "")[:500],
                                         country=context.get("country"), state=context.get("state"), tenant_id=_uuid(context.get("tenant_id")),
                                         payment_id=_uuid(context.get("payment_id")), purchase_type=context.get("purchase_type"),
                                         purchase_id=context.get("purchase_id"), mode=context.get("mode"), details=context))
            session.commit()
            category = ALERTS.get(kind)
            if category:
                title = {"tax_provider_failure": "Tax provider failure", "tax_fallback_used": "Manual tax fallback used"}[category]
                text = (f"Stripe Tax failed ({code}); the manual tax rules were used for a checkout in {context.get('country')}."
                        if kind == "fallback_used" else f"Stripe Tax failed ({code}): {message}"[:240])
                payment_notifications._deliver(session, recipients=payment_notifications._platform_admins(None), category=category, title=title, message=text,
                                               metadata={"entity_type": "tax_provider", "entity_id": "stripe_tax", "event": kind, "error_code": code, **context},
                                               dedupe_key=f"{category}:{kind}:{code}:{now:%Y%m%d%H}")

    try:
        payment_notifications._dispatch(deliver)
    except Exception:
        logger.exception("could not log the tax provider event %s", kind)


def _uuid(value):
    from uuid import UUID

    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


def notify_expiring_registrations(db: Session) -> int:
    """tax_registration_expiring to the Super Admins (Finance), once per registration and expiry date."""
    from app.services import payment_notifications

    soon = tax_config.expiring_registrations(tax_config.current(db))
    if not soon:
        return 0
    admins = payment_notifications._platform_admins(None)
    for reg in soon:
        where = "/".join(x for x in (reg.get("country"), reg.get("state")) if x)
        payment_notifications._deliver(db, recipients=admins, category="tax_registration_expiring", title="Tax registration expiring",
                                       message=f"The {reg.get('type') or 'tax'} registration for {where} expires on {reg.get('valid_until')} ({reg['days_left']} days).",
                                       metadata={"entity_type": "tax_registration", "entity_id": where, **{k: str(v) for k, v in reg.items()}},
                                       dedupe_key=f"tax_registration_expiring:{where}:{reg.get('number')}:{reg.get('valid_until')}")
    return len(soon)


def quote_expiry(calc: dict, now: datetime | None = None, ttl_minutes: int = 30) -> datetime:
    now = now or datetime.utcnow()
    limit = now + timedelta(minutes=ttl_minutes)
    expires = calc.get("expires_at")
    return min(limit, expires) if isinstance(expires, datetime) else limit
