"""Supported currencies, exchange rates and conversion.

Rates are stored against the organisation's base currency (1 base = `rate` of the quote currency) and only ever added, so the
table is its own history. Converting A to B goes through the base currency: B_rate / A_rate. A payment locks the rates it
used in `Payment.rate_snapshot`, so a later change never alters what was charged.
"""
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

import requests
from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.payment_model import Currency, CurrencyPreference, ExchangeRate, MerchantSettlement, Payment
from app.services import finance_audit, platform_settings
from app.utils.money import default_decimals, quantize, to_decimal

logger = logging.getLogger(__name__)

RATE_PRECISION = Decimal("0.0000000001")
CURRENCY_FIELDS = ("name", "symbol", "decimals", "is_active", "min_amount", "max_amount", "sort_order")


class RatesUnavailable(HTTPException):
    def __init__(self, detail: str):
        super().__init__(status_code=503, detail=detail)


def base_currency() -> str:
    """The platform base currency: the database setting (PUT /currencies/base), else PAYMENT_BASE_CURRENCY."""
    return platform_settings.base_currency_code()


def _iso_name(code: str) -> str | None:
    try:
        import pycountry

        row = pycountry.currencies.get(alpha_3=code)
        return row.name if row else None
    except Exception:
        return None


# ---------------------------------------------------------------- currencies

def get_currency(db: Session, code: str) -> Currency | None:
    return db.get(Currency, (code or "").strip().upper())


def decimals_for(db: Session, code: str) -> int:
    row = get_currency(db, code)
    return row.decimals if row is not None else default_decimals(code)


def require_active_currency(db: Session, code: str) -> Currency:
    row = get_currency(db, code)
    if row is None or not row.is_active:
        raise HTTPException(status_code=422, detail=f"The currency {str(code).upper()} is not supported")
    return row


def listing_currency(db: Session, code: str | None) -> str:
    """The currency a product, service, training or event is priced in. Any currency enabled in the catalog can be chosen; none chosen =
    the platform base currency (never a hard-coded one). A code that is not enabled is refused with the enabled ones listed. Where the
    catalog is not set up (no rows, or the table is missing), a well-formed code is kept as sent."""
    if code is None or not str(code).strip():
        return base_currency()
    code = str(code).strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise HTTPException(status_code=422, detail=f"'{code}' is not a currency code: send a three-letter ISO 4217 code such as INR, USD or EUR")
    try:
        with db.begin_nested():
            catalog = db.query(Currency.code, Currency.is_active).all()
    except Exception:
        return code
    if not catalog:
        return code
    enabled = sorted(c for c, active in catalog if active)
    if code not in enabled:
        raise HTTPException(status_code=422, detail=f"The currency {code} is not enabled on the platform. Enabled currencies: {', '.join(enabled)}")
    return code


def apply_listing_currency(db: Session, data, *, creating: bool) -> None:
    """Sets data.currency on a create (the chosen currency, else the base currency); on an update, checks a currency that was sent."""
    if not hasattr(data, "currency"):
        return
    sent = "currency" in getattr(data, "model_fields_set", set())
    if creating:
        data.currency = listing_currency(db, data.currency)
    elif sent and data.currency is not None:
        data.currency = listing_currency(db, data.currency)


def list_currencies(db: Session, *, include_inactive: bool = False) -> list[Currency]:
    query = db.query(Currency)
    if not include_inactive:
        query = query.filter(Currency.is_active.is_(True))
    return query.order_by(Currency.sort_order, Currency.code).all()


def create_currency(db: Session, actor, payload) -> Currency:
    if get_currency(db, payload.code):
        raise HTTPException(status_code=409, detail=f"The currency {payload.code} already exists")
    name = payload.name or _iso_name(payload.code)
    if not name:
        raise HTTPException(status_code=422, detail=f"{payload.code} is not a known currency code. Send a name for it")
    _check_limits(payload.min_amount, payload.max_amount)
    row = Currency(
        code=payload.code, name=name, symbol=payload.symbol, decimals=payload.decimals if payload.decimals is not None else default_decimals(payload.code),
        is_active=payload.is_active, min_amount=payload.min_amount, max_amount=payload.max_amount,
        sort_order=(db.query(func.max(Currency.sort_order)).scalar() or 0) + 1,
    )
    db.add(row)
    finance_audit.record(db, actor, "currency_created", "currency", row.code, after=finance_audit.snapshot(row, *CURRENCY_FIELDS))
    db.commit()
    db.refresh(row)
    return row


def _check_limits(minimum, maximum) -> None:
    if minimum is not None and maximum is not None and minimum > maximum:
        raise HTTPException(status_code=422, detail="The minimum amount cannot be more than the maximum")


def update_currency(db: Session, actor, code: str, payload) -> Currency:
    row = get_currency(db, code)
    if row is None:
        raise HTTPException(status_code=404, detail="Currency not found")
    before = finance_audit.snapshot(row, *CURRENCY_FIELDS)
    data = payload.model_dump(exclude_unset=True)
    clear = data.pop("clear_limits", False)
    changes = {k: v for k, v in data.items() if k in ("min_amount", "max_amount", "symbol") or v is not None}
    if clear:
        changes["min_amount"] = changes["max_amount"] = None
    if row.code == base_currency() and changes.get("is_active") is False:
        raise HTTPException(status_code=409, detail="The base currency cannot be switched off")
    if row.is_active and changes.get("is_active") is False:
        _require_paid_out(db, row.code)
    _check_limits(changes.get("min_amount", row.min_amount), changes.get("max_amount", row.max_amount))
    for key, value in changes.items():
        setattr(row, key, value)
    finance_audit.record(db, actor, "currency_updated", "currency", row.code, before=before, after=finance_audit.snapshot(row, *CURRENCY_FIELDS))
    db.commit()
    db.refresh(row)
    return row


def _require_paid_out(db: Session, code: str) -> None:
    """Refuses (409) while money taken or due in this currency has not been paid out to the business: a paid payment in it that is not
    in a paid settlement, or an unfinished settlement in it. Fully refunded payments and the platform's own sales owe nobody."""
    payments = (db.query(func.count(Payment.id)).outerjoin(MerchantSettlement, MerchantSettlement.id == Payment.settlement_id)
                .filter(Payment.tenant_id.isnot(None), Payment.charge_currency == code, Payment.status.in_(("succeeded", "partially_refunded")),
                        or_(Payment.settlement_id.is_(None), MerchantSettlement.status != "paid")).scalar())
    settlements = (db.query(func.count(MerchantSettlement.id))
                   .filter(MerchantSettlement.currency == code, MerchantSettlement.status.notin_(("paid", "cancelled"))).scalar())
    if payments or settlements:
        raise _err(409, f"{code} cannot be switched off yet: money in it has not been paid out ({payments} payments, {settlements} settlements)",
                   "CURRENCY_HAS_UNSETTLED_BALANCE", currency=code, unpaid_payments=payments, open_settlements=settlements)


def check_amount_limits(db: Session, code: str, amount: Decimal) -> None:
    """The currency's smallest and largest single payment (FR-CUR-11)."""
    row = get_currency(db, code)
    if row is None:
        return
    if row.min_amount is not None and amount < row.min_amount:
        raise HTTPException(status_code=422, detail=f"The smallest payment in {row.code} is {row.min_amount:f}")
    if row.max_amount is not None and amount > row.max_amount:
        raise HTTPException(status_code=422, detail=f"The largest payment in {row.code} is {row.max_amount:f}")


# ---------------------------------------------------------------- rates

def latest_rate_row(db: Session, quote: str, base: str | None = None) -> ExchangeRate | None:
    return (
        db.query(ExchangeRate)
        .filter(ExchangeRate.base_currency == (base or base_currency()), ExchangeRate.quote_currency == quote.upper())
        .order_by(ExchangeRate.created_at.desc(), ExchangeRate.id)
        .first()
    )


def confirmed_at(row: ExchangeRate) -> datetime:
    """When this rate was last known to be right: the day it was set, or the last time the provider confirmed it unchanged."""
    return max(row.created_at, row.checked_at) if row.checked_at else row.created_at


def current_rates(db: Session) -> list[ExchangeRate]:
    """The newest rate of every quote currency, for the active currencies."""
    base = base_currency()
    rows = []
    for currency in list_currencies(db):
        if currency.code == base:
            continue
        row = latest_rate_row(db, currency.code, base)
        if row is not None:
            rows.append(row)
    return rows


def _units_per_base(db: Session, code: str, *, enforce_age: bool, now: datetime) -> tuple[Decimal, ExchangeRate | None]:
    code = code.upper()
    if code == base_currency():
        return Decimal(1), None
    row = latest_rate_row(db, code)
    if row is None:
        raise RatesUnavailable(f"There is no exchange rate for {code} yet")
    if enforce_age and not row.pinned and confirmed_at(row) < now - timedelta(hours=platform_settings.rate_provider()["max_age_hours"]):
        raise RatesUnavailable(f"The exchange rate for {code} is out of date. Try again shortly")
    return to_decimal(row.rate), row


def rate_between(db: Session, from_code: str, to_code: str, *, enforce_age: bool = False, now: datetime | None = None) -> tuple[Decimal, dict]:
    """1 unit of `from_code` = (rate) units of `to_code`, with the rate rows used (for the payment's snapshot)."""
    now = now or datetime.utcnow()
    from_code, to_code = from_code.upper(), to_code.upper()
    if from_code == to_code:
        return Decimal(1), {"from": from_code, "to": to_code, "rate": "1", "rows": []}
    from_units, from_row = _units_per_base(db, from_code, enforce_age=enforce_age, now=now)
    to_units, to_row = _units_per_base(db, to_code, enforce_age=enforce_age, now=now)
    rate = (to_units / from_units).quantize(RATE_PRECISION)
    rows = [{"currency": r.quote_currency, "rate": format(r.rate, "f"), "id": str(r.id), "source": r.source, "at": r.created_at.isoformat()}
            for r in (from_row, to_row) if r is not None]
    return rate, {"from": from_code, "to": to_code, "rate": format(rate, "f"), "base": base_currency(), "rows": rows}


def convert(db: Session, amount: Decimal, from_code: str, to_code: str, *, enforce_age: bool = False, mode: str = "half_up") -> tuple[Decimal, Decimal, dict]:
    """(converted amount rounded to the target currency, rate used, snapshot)."""
    rate, snapshot = rate_between(db, from_code, to_code, enforce_age=enforce_age)
    return quantize(to_decimal(amount) * rate, decimals_for(db, to_code), mode), rate, snapshot


def rate_updated_at(db: Session, from_code: str, to_code: str) -> datetime | None:
    stamps = [confirmed_at(latest_rate_row(db, c)) for c in (from_code, to_code) if c.upper() != base_currency() and latest_rate_row(db, c)]
    return min(stamps) if stamps else None


def set_manual_rate(db: Session, actor, quote: str, rate: Decimal, *, pinned: bool = False, note: str | None = None) -> ExchangeRate:
    quote = quote.upper()
    if quote == base_currency():
        raise HTTPException(status_code=422, detail="The base currency always has the rate 1")
    require_active_currency(db, quote)
    previous = latest_rate_row(db, quote)
    row = ExchangeRate(base_currency=base_currency(), quote_currency=quote, rate=to_decimal(rate).quantize(RATE_PRECISION),
                       source="manual", provider="admin", pinned=pinned, created_by=actor.id, note=note)
    if row.rate <= 0:
        raise HTTPException(status_code=422, detail="The rate must be more than zero")
    db.add(row)
    finance_audit.record(
        db, actor, "exchange_rate_set", "exchange_rate", f"{row.base_currency}/{quote}",
        before={"rate": previous.rate, "source": previous.source} if previous else None,
        after={"rate": row.rate, "pinned": pinned}, reason=note,
    )
    db.commit()
    db.refresh(row)
    return row


def fetch_provider_rates(base: str, quotes: list[str]) -> dict[str, Decimal]:
    """The reference rates from the rate service. Raises on any failure; tests replace this function."""
    response = requests.get(platform_settings.rate_provider()["api_url"], params={"from": base, "to": ",".join(quotes)}, timeout=settings.PAYMENT_GATEWAY_TIMEOUT_SECONDS)
    response.raise_for_status()
    rates = (response.json() or {}).get("rates") or {}
    return {code.upper(): to_decimal(value) for code, value in rates.items() if to_decimal(value, Decimal(0)) > 0}


def refresh_rates(db: Session, actor=None, *, scheduled: bool = False) -> dict:
    """Fetch the latest rates for every active currency and add them. A pinned manual rate is left alone.
    The scheduled job skips this when the provider is `manual` or the last automatic refresh is newer than the configured refresh frequency."""
    platform_settings.sync(db)
    provider = platform_settings.rate_provider()
    base = base_currency()
    if provider["provider"] == "manual":
        if scheduled:
            return {"base_currency": base, "updated": [], "skipped_pinned": [], "missing": [], "provider": "manual"}
        raise HTTPException(status_code=409, detail={"message": "The exchange-rate provider is set to manual: set rates with POST /currencies/rates", "code": "MANUAL_RATES"})
    if scheduled:
        last = db.query(func.max(func.coalesce(ExchangeRate.checked_at, ExchangeRate.created_at))).filter(
            ExchangeRate.base_currency == base, ExchangeRate.source == "auto").scalar()
        if last is not None and last > datetime.utcnow() - timedelta(minutes=provider["refresh_minutes"]):
            return {"base_currency": base, "updated": [], "skipped_pinned": [], "missing": [], "provider": provider["provider"], "skipped": "not due"}
    quotes = [c.code for c in list_currencies(db) if c.code != base]
    if not quotes:
        return {"base_currency": base, "updated": [], "skipped_pinned": [], "missing": [], "provider": "none"}
    try:
        fetched = fetch_provider_rates(base, quotes)
    except Exception as exc:
        logger.exception("exchange rate refresh failed")
        raise HTTPException(status_code=502, detail=f"The exchange rate service did not answer: {type(exc).__name__}")
    updated, pinned, missing, unchanged = [], [], [], []
    now = datetime.utcnow()
    for code in quotes:
        last = latest_rate_row(db, code)
        if last is not None and last.pinned and last.source == "manual":
            pinned.append(code)
            continue
        if code not in fetched:
            missing.append(code)
            continue
        new_rate = fetched[code].quantize(RATE_PRECISION)
        if last is not None and last.source == "auto" and to_decimal(last.rate) == new_rate:
            last.checked_at = now                  # same rate as before: confirm it, do not add another history row
            unchanged.append(code)
            continue
        db.add(ExchangeRate(base_currency=base, quote_currency=code, rate=new_rate, source="auto",
                            provider="frankfurter", created_by=getattr(actor, "id", None)))
        updated.append(code)
    finance_audit.record(db, actor, "exchange_rates_refreshed", "exchange_rate", base,
                         after={"updated": updated, "unchanged": unchanged, "skipped_pinned": pinned, "missing": missing})
    db.commit()
    return {"base_currency": base, "updated": updated, "unchanged": unchanged, "skipped_pinned": pinned, "missing": missing, "provider": "frankfurter"}


def rate_history(db: Session, *, quote: str | None = None, date_from: datetime | None = None, date_to: datetime | None = None,
                 page: int = 1, page_size: int = 50) -> tuple[list[ExchangeRate], int]:
    query = db.query(ExchangeRate)
    if quote:
        query = query.filter(ExchangeRate.quote_currency == quote.upper())
    if date_from:
        query = query.filter(ExchangeRate.created_at >= date_from)
    if date_to:
        query = query.filter(ExchangeRate.created_at <= date_to)
    total = query.count()
    rows = query.order_by(ExchangeRate.created_at.desc(), ExchangeRate.id).offset((page - 1) * page_size).limit(page_size).all()
    return rows, total


# ---------------------------------------------------------------- preference

def get_preference(db: Session, user_id: UUID) -> tuple[str, bool]:
    row = db.get(CurrencyPreference, user_id)
    if row is not None:
        return row.currency, False
    return base_currency(), True


def set_preference(db: Session, user_id: UUID, code: str) -> str:
    require_active_currency(db, code)
    row = db.get(CurrencyPreference, user_id)
    if row is None:
        db.add(CurrencyPreference(user_id=user_id, currency=code.upper()))
    else:
        row.currency = code.upper()
    db.commit()
    return code.upper()



# ---------------------------------------------------------------- platform settings: base currency, rate provider

def _err(status: int, message: str, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"message": message, "code": code, **extra})


def set_base_currency(db: Session, actor, code: str) -> dict:
    """Change the platform base currency for everything from now on. Past payments, invoices, refunds and settlements keep the base amounts they were
    recorded with. Rates against the new base are fetched from the provider, or worked out from the current rates when the provider is manual or does
    not answer; if neither works nothing is changed (503 RATES_UNAVAILABLE)."""
    platform_settings.sync(db, force=True)
    code = (code or "").strip().upper()
    require_active_currency(db, code)
    old = base_currency()
    if code == old:
        return {"base_currency": code, "previous_base_currency": old, "changed": False, "rates_added": 0, "method": None, "pinned_rates_not_carried": []}
    quotes = [c.code for c in list_currencies(db) if c.code != code]
    fresh: dict[str, Decimal] = {}
    method = "derived"
    if platform_settings.rate_provider()["provider"] != "manual" and quotes:
        try:
            fresh = fetch_provider_rates(code, quotes)
            method = "provider"
        except Exception:
            logger.warning("rate provider did not answer while changing the base currency; deriving the rates from the current ones", exc_info=True)
            fresh = {}
    missing = []
    for quote in quotes:
        if quote in fresh:
            continue
        try:
            fresh[quote], _snap = rate_between(db, code, quote, enforce_age=True)
        except HTTPException:
            missing.append(quote)
    if missing:
        raise _err(503, f"No current exchange rate from {code} to {', '.join(missing)}: refresh or set the rates first", "RATES_UNAVAILABLE", missing=missing)
    pinned = [r.quote_currency for r in current_rates(db) if r.pinned]
    for quote, rate in fresh.items():
        if quote in quotes:
            db.add(ExchangeRate(base_currency=code, quote_currency=quote, rate=to_decimal(rate).quantize(RATE_PRECISION), source="auto",
                                provider="frankfurter" if method == "provider" else "derived", created_by=getattr(actor, "id", None),
                                note=f"Base currency changed from {old}"))
    try:
        platform_settings.put(db, "base_currency", {"code": code}, getattr(actor, "id", None))
        finance_audit.record(db, actor, "base_currency_changed", "platform_setting", "base_currency", before={"code": old}, after={"code": code, "method": method})
        db.commit()
    except Exception:
        db.rollback()
        platform_settings.forget("base_currency")
        raise
    return {"base_currency": code, "previous_base_currency": old, "changed": True, "rates_added": len(quotes), "method": method, "pinned_rates_not_carried": pinned}


def get_rate_provider(db: Session) -> dict:
    platform_settings.sync(db)
    return platform_settings.rate_provider()


def set_rate_provider(db: Session, actor, payload) -> dict:
    platform_settings.sync(db, force=True)
    before = platform_settings.rate_provider()
    value = {k: v for k, v in before.items() if k != "source"}
    value.update({k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None})
    if value["provider"] not in platform_settings.RATE_PROVIDERS:
        raise _err(422, f"provider must be one of {', '.join(platform_settings.RATE_PROVIDERS)}", "INVALID_PROVIDER")
    try:
        platform_settings.put(db, "rate_provider", value, getattr(actor, "id", None))
        finance_audit.record(db, actor, "rate_provider_changed", "platform_setting", "rate_provider", before=before, after=value)
        db.commit()
    except Exception:
        db.rollback()
        platform_settings.forget("rate_provider")
        raise
    return platform_settings.rate_provider()


# ---------------------------------------------------------------- per business: the currencies customers may pay in, the settlement currency

def _enterprise_for(db: Session, actor, enterprise_id: UUID):
    from app.models.enterprise_model import Enterprise

    enterprise = db.get(Enterprise, enterprise_id)
    if enterprise is None or getattr(enterprise, "is_deleted", False) or enterprise.tenant_id is None:
        raise _err(404, "Enterprise not found", "ENTERPRISE_NOT_FOUND")
    if not actor.is_super_admin and not (actor.role == "merchant" and actor.tenant_id == enterprise.tenant_id):
        raise _err(404, "Enterprise not found", "ENTERPRISE_NOT_FOUND")
    return enterprise


def allowed_currencies(db: Session, tenant_id) -> list[str] | None:
    """The currencies this business's customers may pay in, or None for every active currency."""
    from app.models.commerce_config_model import MerchantCurrency

    if tenant_id is None:
        return None
    try:
        with db.begin_nested():
            row = db.get(MerchantCurrency, tenant_id)
    except Exception:
        return None
    return list(row.allowed_currencies) if row is not None and row.allowed_currencies else None


def check_allowed(db: Session, tenant_id, charge_currency: str) -> None:
    allowed = allowed_currencies(db, tenant_id)
    if allowed and charge_currency.upper() not in allowed:
        raise _err(422, f"This business does not accept payments in {charge_currency.upper()}", "CURRENCY_NOT_ALLOWED", allowed_currencies=allowed)


def merchant_currencies(db: Session, actor, enterprise_id: UUID) -> dict:
    from app.services import settlement_service

    enterprise = _enterprise_for(db, actor, enterprise_id)
    config = settlement_service.get_config(db, enterprise.tenant_id, create=False)
    return {"enterprise_id": enterprise.id, "tenant_id": enterprise.tenant_id, "allowed_currencies": allowed_currencies(db, enterprise.tenant_id),
            "settlement_currency": config.currency if config is not None else base_currency(), "base_currency": base_currency()}


def set_merchant_currencies(db: Session, actor, enterprise_id: UUID, payload) -> dict:
    from app.models.commerce_config_model import MerchantCurrency
    from app.services import settlement_service

    enterprise = _enterprise_for(db, actor, enterprise_id)
    changes = payload.model_dump(exclude_unset=True)
    before = merchant_currencies(db, actor, enterprise_id)
    if "allowed_currencies" in changes:
        codes = [c.strip().upper() for c in (changes["allowed_currencies"] or []) if c and c.strip()]
        for c in codes:
            require_active_currency(db, c)
        row = db.get(MerchantCurrency, enterprise.tenant_id)
        if row is None:
            db.add(MerchantCurrency(tenant_id=enterprise.tenant_id, allowed_currencies=list(dict.fromkeys(codes)) or None, updated_by=actor.id))
        else:
            row.allowed_currencies, row.updated_by = list(dict.fromkeys(codes)) or None, actor.id
    if changes.get("settlement_currency"):
        code = changes["settlement_currency"].strip().upper()
        require_active_currency(db, code)
        config = settlement_service.get_config(db, enterprise.tenant_id, create=True)
        config.currency, config.updated_by = code, actor.id
    db.flush()
    finance_audit.record(db, actor, "merchant_currencies_changed", "enterprise", enterprise.id, before=finance_audit.jsonable(before),
                         after=finance_audit.jsonable(changes))
    db.commit()
    return merchant_currencies(db, actor, enterprise_id)
