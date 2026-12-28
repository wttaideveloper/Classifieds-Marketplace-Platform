"""Converting the platform's own Wise balances into one target currency. Super Admin only, started by hand; nothing here pays an Enterprise.

Settings (Platform Admin, PUT /finance/wise/settings):
    wise_account_country          null = read from the connected Wise profile
    wise_target_sweep_currency    null = the currency of that country
    wise_funding_mode             manual | gateway_settlement. Recorded and explained in warnings; it moves no money and does not change where
                                  Stripe or Razorpay pay out (that is set in their dashboards)
    unsupported_countries         countries whose Wise account cannot keep foreign-currency balances (default IN). Wise's own eligibility check
                                  is asked as well. Sweeps are then reported as unsupported, not failed

A sweep is one Wise balance movement. When Wise gives no clear answer it is `unknown`: that balance cannot be swept again until it is retried
(same idempotency id) or a Super Admin records what Wise shows (reconcile). Wise documents no way to read a movement back.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.commerce_config_model import PlatformSetting
from app.models.payment_model import WiseQuote, WiseSweep
from app.services import currency_service, finance_audit, wise_client
from app.services.wise_client import WiseError
from app.utils.money import quantize, to_decimal

KEY = "wise_settings"
FUNDING_MODES = ("manual", "gateway_settlement")
DEFAULTS = {"wise_account_country": None, "wise_target_sweep_currency": None, "wise_funding_mode": "manual", "unsupported_countries": ["IN"]}
OPEN_SWEEPS = ("submitting", "pending", "unknown")
RETRY_WINDOW = timedelta(minutes=30)          # the life of a Wise quote; how long Wise remembers an idempotency id is not documented
STALE_SUBMIT = timedelta(minutes=2)           # a sweep still "submitting" after this was interrupted
MOVEMENT_STATES = {"PENDING": "pending", "COMPLETED": "completed", "CANCELLED": "cancelled", "REVERSED": "reversed"}

_EURO = "AT BE CY DE EE ES FI FR GR HR IE IT LT LU LV MT NL PT SI SK".split()
_OTHER = ("AE:AED AU:AUD BD:BDT BR:BRL CA:CAD CH:CHF CN:CNY CZ:CZK DK:DKK EG:EGP GB:GBP HK:HKD HU:HUF ID:IDR IL:ILS IN:INR JP:JPY KE:KES KR:KRW "
          "KW:KWD LK:LKR MX:MXN MY:MYR NG:NGN NO:NOK NP:NPR NZ:NZD PH:PHP PK:PKR PL:PLN QA:QAR RO:RON SA:SAR SE:SEK SG:SGD TH:THB TR:TRY US:USD "
          "VN:VND ZA:ZAR")
COUNTRY_CURRENCY = {**{country: "EUR" for country in _EURO}, **dict(pair.split(":") for pair in _OTHER.split())}


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _now() -> datetime:
    return datetime.utcnow()


def _ts(value: datetime | None) -> str | None:
    return None if value is None else value.replace(microsecond=0).isoformat() + "Z"


def _money(db: Session, value, code: str) -> str:
    return format(quantize(to_decimal(value or 0), currency_service.decimals_for(db, code)), "f")


# ---------------------------------------------------------------- settings

def read_settings(db: Session) -> dict:
    row = db.get(PlatformSetting, KEY)
    return {**DEFAULTS, **(row.value if row is not None else {})}


def _country(value: str, field: str) -> str:
    import pycountry

    code = str(value or "").strip().upper()
    if len(code) != 2 or pycountry.countries.get(alpha_2=code) is None:
        raise _err(422, "INVALID_WISE_SETTINGS", f"{value!r} is not a two-letter country code", field=field)
    return code


def save_settings(db: Session, actor, changes: dict) -> dict:
    """Only what is sent changes; null goes back to reading it from Wise."""
    import pycountry

    before = read_settings(db)
    value = dict(before)
    for name, given in changes.items():
        if name == "wise_account_country":
            value[name] = None if given is None else _country(given, name)
        elif name == "wise_target_sweep_currency":
            code = None if given is None else str(given).strip().upper()
            if code is not None and pycountry.currencies.get(alpha_3=code) is None:
                raise _err(422, "UNSUPPORTED_CURRENCY", f"{given!r} is not a currency code", field=name)
            value[name] = code
        elif name == "unsupported_countries":
            value[name] = sorted({_country(c, name) for c in (given or [])})
        elif name == "wise_funding_mode" and given is not None:
            value[name] = given
    row = db.get(PlatformSetting, KEY)
    if row is None:
        row = PlatformSetting(key=KEY)
        db.add(row)
    row.value, row.updated_by = value, actor.id
    finance_audit.record(db, actor, "wise_settings_updated", "wise_settings", KEY, before=before, after=value)
    db.commit()
    return status(db)


# ---------------------------------------------------------------- the connected account

def _client() -> wise_client.WiseClient:
    if not wise_client.configured():
        raise _err(503, "WISE_NOT_CONFIGURED", "Wise is not connected: set WISE_API_TOKEN on the server")
    return wise_client.new_client()


def _unavailable(exc: WiseError) -> HTTPException:
    return _err(503, "WISE_UNAVAILABLE", f"Wise did not answer usably: {exc.message}"[:300])


def _profile(client) -> dict:
    profiles = client.profiles()
    wanted = settings.WISE_PROFILE_ID.strip()
    if wanted:
        found = [p for p in profiles if str(p.get("id")) == wanted]
    else:
        found = [p for p in profiles if str(p.get("type", "")).upper() == "BUSINESS"]
    if len(found) != 1:
        raise _err(503, "WISE_NOT_CONFIGURED", "Set WISE_PROFILE_ID to the platform's business profile" if found or not wanted
                   else "WISE_PROFILE_ID does not match a profile of this token")
    return found[0]


def _profile_country(profile: dict) -> str | None:
    address = profile.get("address") or {}
    two = str(address.get("countryIso2Code") or "").strip().upper()
    if len(two) == 2:
        return two
    three = str(address.get("countryIso3Code") or "").strip().upper()
    if len(three) == 3:
        import pycountry

        found = pycountry.countries.get(alpha_3=three)
        return found.alpha_2 if found else None
    return None


def _context(db: Session, client, profile: dict | None) -> dict:
    """The account's country and target currency, and why sweeping is not possible (None when it is)."""
    config = read_settings(db)
    from_wise = _profile_country(profile) if profile else None
    country = config["wise_account_country"] or from_wise
    target = config["wise_target_sweep_currency"] or COUNTRY_CURRENCY.get(country or "")
    warnings, supported, reason = [], None, None
    if config["wise_account_country"] and from_wise and config["wise_account_country"] != from_wise:
        warnings.append(f"The configured account country {config['wise_account_country']} differs from the Wise profile's ({from_wise})")
    if not country:
        reason = "ACCOUNT_COUNTRY_UNKNOWN"
    elif country in config["unsupported_countries"]:
        supported, reason = False, "MULTI_CURRENCY_NOT_SUPPORTED"
    else:
        try:
            answer = client.eligibility(country)
            supported = bool(answer.get("eligible")) and str(answer.get("accountType") or "FULL") == "FULL"
            if not supported:
                reason = "MULTI_CURRENCY_NOT_SUPPORTED"
        except WiseError:
            warnings.append("Wise's multi-currency eligibility could not be checked; only the platform's country list was applied")
    if reason is None and not target:
        reason = "TARGET_CURRENCY_NOT_SET"
    return {"settings": config, "country": country, "country_source": "configured" if config["wise_account_country"] else "wise_profile" if from_wise else None,
            "target": target, "target_source": "configured" if config["wise_target_sweep_currency"] else "account_country" if target else None,
            "supported": supported, "reason": reason, "warnings": warnings, "profile_id": str(profile.get("id")) if profile else None}


def _funding_warnings(mode: str) -> list[str]:
    if mode != "gateway_settlement":
        return []
    return ["gateway_settlement is a record only: set the Wise bank details as the payout account in the Stripe / Razorpay dashboards",
            "Automatic Enterprise payouts are Stripe transfers out of the Stripe balance: leave enough there before it is paid out to Wise"]


def status(db: Session) -> dict:
    """Never fails: what is wrong is listed."""
    connected, profile, client, problems = wise_client.configured(), None, None, []
    if connected:
        client = wise_client.new_client()
        try:
            profile = _profile(client)
        except WiseError as exc:
            problems.append(f"Wise could not be read: {exc.message}"[:300])
        except HTTPException as exc:
            problems.append(exc.detail["message"])
    else:
        problems.append("Wise is not connected: set WISE_API_TOKEN on the server")
    context = _context(db, client, profile) if profile else _context_offline(db)
    config = context["settings"]
    return {
        "configured": connected, "reachable": profile is not None, "mode": settings.WISE_MODE, "webhook_ready": False,
        "wise_funding_mode": config["wise_funding_mode"], "wise_account_country": context["country"], "wise_account_country_source": context["country_source"],
        "wise_target_sweep_currency": context["target"], "wise_target_sweep_currency_source": context["target_source"],
        "unsupported_countries": config["unsupported_countries"],
        "configured_account_country": config["wise_account_country"], "configured_target_sweep_currency": config["wise_target_sweep_currency"],
        "multi_currency_supported": context["supported"], "sweeps_supported": profile is not None and context["reason"] is None,
        "unsupported_reason": context["reason"], "warnings": problems + context["warnings"] + _funding_warnings(config["wise_funding_mode"]),
    }


def _context_offline(db: Session) -> dict:
    """What the settings alone say, when Wise cannot be asked."""
    config = read_settings(db)
    country = config["wise_account_country"]
    target = config["wise_target_sweep_currency"] or COUNTRY_CURRENCY.get(country or "")
    listed = bool(country) and country in config["unsupported_countries"]
    return {"settings": config, "country": country, "country_source": "configured" if country else None, "target": target,
            "target_source": "configured" if config["wise_target_sweep_currency"] else "account_country" if target else None,
            "supported": False if listed else None, "reason": "MULTI_CURRENCY_NOT_SUPPORTED" if listed else None, "warnings": [], "profile_id": None}


def _open_account(db: Session) -> tuple:
    client = _client()
    try:
        profile = _profile(client)
        return client, profile, _context(db, client, profile)
    except WiseError as exc:
        raise _unavailable(exc)


# ---------------------------------------------------------------- balances

def _value(balance: dict, name: str) -> Decimal:
    return to_decimal(((balance.get(name) or {}).get("value")) or 0)


def _account(db: Session, balance: dict, context: dict, synced: datetime) -> dict:
    code = str(balance.get("currency") or "").upper()
    kind, invested, available = str(balance.get("type") or ""), str(balance.get("investmentState") or "UNKNOWN"), _value(balance, "amount")
    reason = context["reason"]
    if reason is None:
        if kind != "STANDARD":
            reason = "SAVINGS_BALANCE"
        elif invested != "NOT_INVESTED":
            reason = "INVESTED_BALANCE"
        elif code == context["target"]:
            reason = "ALREADY_TARGET_CURRENCY"
        elif available <= 0:
            reason = "NO_AVAILABLE_BALANCE"
    return {
        "account_id": str(balance.get("id")), "currency": code, "balance_type": kind, "name": balance.get("name"),
        "available_amount": _money(db, available, code), "reserved_amount": _money(db, _value(balance, "reservedAmount"), code),
        "total_amount": _money(db, _value(balance, "totalWorth") or available + _value(balance, "reservedAmount"), code), "investment_state": invested,
        "status": "active" if reason is None else "not_actionable", "actionable": reason is None, "ineligible_reason": reason, "last_synced_at": _ts(synced),
    }


def _balances(db: Session, client, context: dict) -> list[dict]:
    try:
        rows = client.balances(context["profile_id"])
    except WiseError as exc:
        raise _unavailable(exc)
    synced = _now()
    return sorted((_account(db, row, context, synced) for row in rows), key=lambda a: (a["currency"], a["balance_type"], a["account_id"]))


def accounts(db: Session, *, currency: str | None, status_filter: str | None, offset: int, limit: int) -> dict:
    client, _, context = _open_account(db)
    items = [a for a in _balances(db, client, context)
             if (not currency or a["currency"] == currency.upper()) and (not status_filter or a["status"] == status_filter)]
    return {"items": items[offset:offset + limit], "total": len(items), "offset": offset, "limit": limit}


def _find_account(items: list[dict], account_id: str) -> dict:
    for item in items:
        if item["account_id"] == account_id:
            return item
    raise _err(404, "WISE_ACCOUNT_NOT_FOUND", "There is no such Wise balance")


def account(db: Session, account_id: str) -> dict:
    client, _, context = _open_account(db)
    return _find_account(_balances(db, client, context), account_id)


def _sweepable(db: Session, client, context: dict, account_id: str, amount: Decimal | None) -> tuple[dict, Decimal]:
    """The balance and the amount to convert, or the reason it cannot be."""
    if context["reason"] is not None:
        raise _err(422, "SWEEPS_UNSUPPORTED", "Sweeping is not possible for this Wise account", reason=context["reason"])
    found = _find_account(_balances(db, client, context), account_id)
    available = to_decimal(found["available_amount"])
    if not found["actionable"] and found["ineligible_reason"] != "NO_AVAILABLE_BALANCE":
        raise _err(422, "BALANCE_NOT_ACTIONABLE", "This balance cannot be converted", reason=found["ineligible_reason"])
    wanted = available if amount is None else amount
    if wanted != quantize(wanted, currency_service.decimals_for(db, found["currency"])):
        raise _err(422, "INVALID_AMOUNT", f"{found['currency']} amounts cannot have that many decimals")
    if wanted <= 0 or wanted > available:
        raise _err(422, "INSUFFICIENT_BALANCE", "There is not that much available", available_amount=found["available_amount"], currency=found["currency"])
    return found, wanted


# ---------------------------------------------------------------- quote

def _quote_view(db: Session, row: WiseQuote, warnings: list[str]) -> dict:
    return {
        "quote_key": str(row.id), "source_account_id": row.source_balance_id, "source_currency": row.source_currency, "target_currency": row.target_currency,
        "source_amount": _money(db, row.source_amount, row.source_currency), "target_amount": _money(db, row.target_amount, row.target_currency),
        "exchange_rate": format(to_decimal(row.exchange_rate).normalize(), "f"), "fee_amount": _money(db, row.fee_amount, row.fee_currency),
        "fee_currency": row.fee_currency, "quote_expires_at": _ts(row.expires_at), "warnings": warnings,
    }


def _wise_time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def quote(db: Session, actor, account_id: str, amount: Decimal | None) -> dict:
    client, _, context = _open_account(db)
    found, wanted = _sweepable(db, client, context, account_id, amount)
    try:
        data = client.quote(context["profile_id"], found["currency"], context["target"], wanted)
    except WiseError as exc:
        if exc.definite and exc.status in (400, 422):
            raise _err(422, "WISE_REJECTED", exc.message[:300])
        raise _unavailable(exc)
    notices = [n for n in data.get("notices") or [] if isinstance(n, dict)]
    blocked = [str(n.get("text") or n.get("message") or "Wise blocked this conversion") for n in notices if n.get("type") == "BLOCKED"]
    if blocked:
        raise _err(422, "WISE_REJECTED", blocked[0][:300])
    option = next((o for o in data.get("paymentOptions") or [] if o.get("payIn") == "BALANCE" and o.get("payOut") == "BALANCE"), None)
    if option is None or option.get("disabled"):
        why = ((option or {}).get("disabledReason") or {}).get("message") or f"Wise offers no balance conversion from {found['currency']} to {context['target']}"
        raise _err(422, "UNSUPPORTED_CURRENCY", str(why)[:300])
    price = (((option.get("price") or {}).get("total") or {}).get("value") or {})
    fee = price.get("amount", (option.get("fee") or {}).get("total"))
    target_amount, rate = option.get("targetAmount", data.get("targetAmount")), data.get("rate")
    if rate is None or target_amount is None or fee is None:
        raise _err(503, "WISE_RATE_UNAVAILABLE", "Wise gave no price. Try again shortly")
    latest = _now() + RETRY_WINDOW
    expires = _wise_time(data.get("rateExpirationTime") or data.get("expirationTime"))
    row = WiseQuote(wise_quote_id=str(data["id"]), profile_id=context["profile_id"], source_balance_id=account_id, source_currency=found["currency"],
                    target_currency=context["target"], source_amount=wanted, target_amount=to_decimal(target_amount), exchange_rate=to_decimal(rate),
                    fee_amount=to_decimal(fee), fee_currency=str(price.get("currency") or found["currency"]), expires_at=min(expires or latest, latest),
                    created_by=actor.id)
    db.add(row)
    db.commit()
    return _quote_view(db, row, context["warnings"] + [str(n.get("text") or n.get("message")) for n in notices if n.get("text") or n.get("message")])


# ---------------------------------------------------------------- sweeping

def _can_retry(row: WiseSweep) -> bool:
    now = _now()
    stuck = row.status == "submitting" and now - row.updated_at > STALE_SUBMIT
    return (row.status == "unknown" or stuck) and now <= row.created_at + RETRY_WINDOW


def view(db: Session, row: WiseSweep) -> dict:
    return {
        "sweep_id": str(row.id), "status": row.status, "wise_movement_id": row.wise_movement_id, "source_account_id": row.source_balance_id,
        "source_currency": row.source_currency, "source_amount": _money(db, row.source_amount, row.source_currency), "target_currency": row.target_currency,
        "target_amount": _money(db, row.target_amount, row.target_currency), "fee_amount": _money(db, row.fee_amount, row.fee_currency),
        "fee_currency": row.fee_currency, "exchange_rate": format(to_decimal(row.exchange_rate).normalize(), "f"), "failure_message": row.failure_message,
        "note": row.note, "can_retry": _can_retry(row), "retry_window_expires_at": _ts(row.created_at + RETRY_WINDOW),
        "created_at": _ts(row.created_at), "updated_at": _ts(row.updated_at),
    }


def _submit(db: Session, actor, client, row: WiseSweep, wise_quote_id: str, *, first: bool) -> dict:
    try:
        data = client.convert(row.profile_id, wise_quote_id, row.wise_idempotence_uuid)
        state = MOVEMENT_STATES.get(str(data.get("state") or "").upper())
        row.wise_movement_id = str(data["id"]) if data.get("id") is not None else row.wise_movement_id
        row.status, row.failure_message = state or "unknown", None if state else "Wise's answer had no known state"
    except WiseError as exc:
        # only a first attempt can be called failed: refusing a retry says nothing about what the first one did
        row.status = "failed" if exc.definite and first else "unknown"
        row.failure_message = exc.message[:255]
    row.updated_at = _now()
    finance_audit.record(db, actor, "wise_sweep_submitted" if first else "wise_sweep_retried", "wise_sweep", row.id,
                         after={"status": row.status, "movement": row.wise_movement_id, "amount": row.source_amount, "from": row.source_currency,
                                "to": row.target_currency})
    db.commit()
    return view(db, row)


def _by_key(db: Session, key: str) -> WiseSweep | None:
    return db.query(WiseSweep).filter(WiseSweep.idempotency_key == key).first()


def _replay(db: Session, previous: WiseSweep, quote_key: str, account_id: str, amount: Decimal) -> dict:
    if str(previous.quote_id) != quote_key or previous.source_balance_id != account_id or to_decimal(previous.source_amount) != amount:
        raise _err(409, "DUPLICATE_IDEMPOTENCY_KEY", "This Idempotency-Key was already used for a different sweep")
    return view(db, previous)


def sweep(db: Session, actor, account_id: str, amount: Decimal, quote_key: str, idempotency_key: str | None) -> dict:
    given = (idempotency_key or "").strip()
    if not given or len(given) > 60:
        raise _err(422, "IDEMPOTENCY_KEY_REQUIRED", "Send an Idempotency-Key header of up to 60 characters")
    key = f"{actor.id}:{given}"
    previous = _by_key(db, key)
    if previous is not None:
        return _replay(db, previous, quote_key, account_id, amount)
    try:
        quoted = db.get(WiseQuote, UUID(quote_key))
    except ValueError:
        quoted = None
    if quoted is None or quoted.source_balance_id != account_id or to_decimal(quoted.source_amount) != amount or quoted.sweep_id is not None:
        raise _err(409, "SWEEP_QUOTE_INVALIDATED", "Get a new quote for this balance and amount")
    if quoted.expires_at <= _now():
        raise _err(409, "SWEEP_QUOTE_EXPIRED", "The quote has expired. Get a new one")
    client, _, context = _open_account(db)
    if context["reason"] is None and (context["target"] != quoted.target_currency or context["profile_id"] != quoted.profile_id):
        raise _err(409, "SWEEP_QUOTE_INVALIDATED", "The Wise settings changed since the quote. Get a new one")
    busy = db.query(WiseSweep).filter(WiseSweep.source_balance_id == account_id, WiseSweep.status.in_(OPEN_SWEEPS)).first()
    if busy is not None:
        raise _err(409, "SWEEP_ALREADY_IN_PROGRESS", "A sweep of this balance is not finished", sweep_id=str(busy.id), sweep_status=busy.status)
    _sweepable(db, client, context, account_id, amount)
    row = WiseSweep(
        id=uuid.uuid4(), quote_id=quoted.id, profile_id=quoted.profile_id, source_balance_id=account_id, source_currency=quoted.source_currency,
        source_amount=quoted.source_amount, target_currency=quoted.target_currency, target_amount=quoted.target_amount, fee_amount=quoted.fee_amount,
        fee_currency=quoted.fee_currency, exchange_rate=quoted.exchange_rate, status="submitting", idempotency_key=key,
        wise_idempotence_uuid=str(uuid.uuid4()), created_by=actor.id,
    )
    wise_quote_id = quoted.wise_quote_id
    db.add(row)
    try:
        db.flush()
        quoted.sweep_id = row.id
        db.commit()                              # the intent is saved before Wise is asked to move money
    except IntegrityError:
        db.rollback()
        previous = _by_key(db, key)
        if previous is not None:
            return _replay(db, previous, quote_key, account_id, amount)
        raise _err(409, "SWEEP_ALREADY_IN_PROGRESS", "A sweep of this balance is not finished")
    return _submit(db, actor, client, row, wise_quote_id, first=True)


def _get(db: Session, sweep_id: UUID, *, lock: bool = False) -> WiseSweep:
    query = db.query(WiseSweep).filter(WiseSweep.id == sweep_id)
    row = (query.populate_existing().with_for_update() if lock else query).first()
    if row is None:
        raise _err(404, "WISE_SWEEP_NOT_FOUND", "Sweep not found")
    return row


def get_sweep(db: Session, sweep_id: UUID) -> dict:
    return view(db, _get(db, sweep_id))


def retry(db: Session, actor, sweep_id: UUID) -> dict:
    client = _client()
    row = _get(db, sweep_id, lock=True)
    if not _can_retry(row):
        raise _err(409, "SWEEP_NOT_RETRYABLE", "Only an unclear sweep can be retried, within 30 minutes. Check Wise and reconcile it instead")
    return _submit(db, actor, client, row, db.get(WiseQuote, row.quote_id).wise_quote_id, first=False)


def reconcile(db: Session, actor, sweep_id: UUID, outcome: str, note: str, movement_id: str | None) -> dict:
    """A Super Admin records what Wise shows. Nothing is sent to Wise."""
    row = _get(db, sweep_id, lock=True)
    stuck = row.status == "submitting" and _now() - row.updated_at > STALE_SUBMIT
    if not (row.status in ("unknown", "pending") or stuck or (row.status == "completed" and outcome == "reversed")):
        raise _err(409, "SWEEP_NOT_RECONCILABLE", f"A sweep that is {row.status} cannot be changed to {outcome}")
    before = {"status": row.status, "movement": row.wise_movement_id}
    row.status, row.note, row.updated_at = outcome, note[:255], _now()
    row.wise_movement_id = movement_id or row.wise_movement_id
    finance_audit.record(db, actor, "wise_sweep_reconciled", "wise_sweep", row.id, before=before,
                         after={"status": outcome, "movement": row.wise_movement_id}, reason=note)
    db.commit()
    return view(db, row)


def sweeps(db: Session, *, status_filter: str | None, source_currency: str | None, date_from: datetime | None, date_to: datetime | None, offset: int,
           limit: int | None) -> dict:
    query = db.query(WiseSweep)
    if status_filter:
        query = query.filter(WiseSweep.status == status_filter)
    if source_currency:
        query = query.filter(WiseSweep.source_currency == source_currency.upper())
    if date_from:
        query = query.filter(WiseSweep.created_at >= date_from.replace(tzinfo=None))
    if date_to:
        query = query.filter(WiseSweep.created_at <= date_to.replace(tzinfo=None))
    total = query.count()
    query = query.order_by(WiseSweep.created_at.desc(), WiseSweep.id).offset(offset)
    rows = query.limit(limit).all() if limit else query.all()
    return {"items": [view(db, row) for row in rows], "total": total, "offset": offset, "limit": limit}
