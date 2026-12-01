"""Tax provider settings (Platform Admin -> Tax & Payment Settings) and the canonical tax classes.

Stored in pay_platform_settings under "tax_provider", so the Super Admin changes them through the API without a release:

    provider              "stripe_tax" | "manual"       who calculates the tax. Until the Super Admin activates Stripe Tax the platform
                                                         keeps the manual rules (/tax/rules), exactly as before
    mode                  "test" | "live"               must match the Stripe key on the server (sk_test_ / sk_live_)
    fallback_policy       "manual_fallback" | "block_checkout"
                                                         what happens when Stripe Tax fails or times out: use a matching manual rule
                                                         (tax_source "manual_fallback", Finance alerted), or refuse the checkout with
                                                         503 tax_calculation_unavailable. Never a silent 0.00
    timeout_seconds       how long to wait for Stripe Tax
    registration_country / registration_state        the platform's own registration (Stripe's origin when a business has no tax profile)
    registrations         [{country, state, type, number, valid_until}]  where tax is collected (India GSTIN, EU VAT, US states ...);
                                                         a registration within TAX_REGISTRATION_EXPIRY_NOTICE_DAYS of expiry alerts Finance
    supported_countries   customer countries checkout accepts; [] = every country. Another one -> 422 unsupported_tax_country
    require_tax_class     true: a paid checkout of an item without a tax_class is refused (422 tax_class_missing)
    tax_codes             {tax class -> Stripe tax code}: the defaults below, changeable here
    quote_ttl_minutes     how long a quote stays valid

The Stripe secret key is never stored or returned here: it is read from the server environment (STRIPE_TAX_SECRET_KEY, else
STRIPE_SECRET_KEY). Only whether it is set and its mode are shown.
"""
from __future__ import annotations

from datetime import date, datetime

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services import finance_audit, platform_settings

KEY = "tax_provider"
PROVIDERS = ("stripe_tax", "manual")
MODES = ("test", "live")
FALLBACK_POLICIES = ("manual_fallback", "block_checkout")

# The canonical tax classes. `code` is the Stripe Tax product tax code. `confirmed` = taken verbatim from Stripe's tax code table;
# the others must be confirmed by Finance against https://docs.stripe.com/tax/tax-codes (or the Tax Codes API) before going live,
# and can be changed with PUT /tax/provider-config (tax_codes). A class without a code cannot be sent to Stripe Tax.
TAX_CLASSES: dict[str, dict] = {
    "standard_product": {"label": "Standard product", "code": "txcd_99999999", "stripe_name": "General - Tangible Goods", "confirmed": True,
                         "zero_tax": False, "default_for": ("product",)},
    "reduced_product": {"label": "Reduced-rate product", "code": None, "stripe_name": None, "confirmed": False, "zero_tax": False, "default_for": ()},
    "professional_service": {"label": "Professional service", "code": "txcd_20060000", "stripe_name": "Professional Services", "confirmed": False,
                             "zero_tax": False, "default_for": ("service", "training")},
    "event_ticket": {"label": "Event ticket", "code": None, "stripe_name": None, "confirmed": False, "zero_tax": False, "default_for": ("event",)},
    "digital_service": {"label": "Digital service", "code": "txcd_10000000", "stripe_name": "General - Electronically Supplied Services", "confirmed": True,
                        "zero_tax": False, "default_for": ()},
    "tax_exempt": {"label": "Tax exempt", "code": "txcd_00000000", "stripe_name": "Nontaxable", "confirmed": True, "zero_tax": True, "default_for": ()},
    "zero_rated": {"label": "Zero rated", "code": "txcd_00000000", "stripe_name": "Nontaxable", "confirmed": False, "zero_tax": True, "default_for": ()},
}
ZERO_TAX_CLASSES = tuple(k for k, v in TAX_CLASSES.items() if v["zero_tax"])

DEFAULTS = {
    "provider": "manual", "mode": "test", "fallback_policy": "manual_fallback", "timeout_seconds": 8, "registration_country": None,
    "registration_state": None, "registrations": [], "supported_countries": [], "require_tax_class": False, "tax_codes": {}, "quote_ttl_minutes": 30,
}


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def current(db: Session | None = None) -> dict:
    stored = platform_settings.get(KEY, db) or {}
    out = {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}
    out["tax_codes"] = {**{k: v["code"] for k, v in TAX_CLASSES.items()}, **(stored.get("tax_codes") or {})}
    return out


# ---------------------------------------------------------------- Stripe key (never returned)

def stripe_key() -> tuple[str, str | None]:
    """(key, the setting it came from). The key never leaves the server."""
    own = (getattr(settings, "STRIPE_TAX_SECRET_KEY", "") or "").strip()
    if own:
        return own, "STRIPE_TAX_SECRET_KEY"
    shared = (settings.STRIPE_SECRET_KEY or "").strip()
    return (shared, "STRIPE_SECRET_KEY") if shared else ("", None)


def key_mode(key: str) -> str | None:
    if not key:
        return None
    if key.startswith(("sk_live_", "rk_live_")):
        return "live"
    if key.startswith(("sk_test_", "rk_test_")):
        return "test"
    return "unknown"


# ---------------------------------------------------------------- tax classes

def tax_code_for(config: dict, tax_class: str | None) -> str | None:
    return (config.get("tax_codes") or {}).get(tax_class) if tax_class else None


def default_class(category: str | None) -> str | None:
    category = (category or "").lower()
    for name, meta in TAX_CLASSES.items():
        if category in meta["default_for"]:
            return name
    return None


def known_classes(db: Session) -> set[str]:
    """The canonical classes, plus any class an active manual rule is written for (applies_to), which older products may use."""
    from app.models.payment_model import TaxRule

    extra = {r[0].lower() for r in db.query(TaxRule.applies_to).filter(TaxRule.is_active.is_(True)).distinct().all() if r[0]}
    return set(TAX_CLASSES) | (extra - {"all", "product", "service", "event", "training"})


def clean_class(db: Session, value) -> str | None:
    """A tax class sent on a product, service, event or training: lower case, and one the platform knows (422 otherwise)."""
    if value is None or not str(value).strip():
        return None
    value = str(value).strip().lower()
    allowed = known_classes(db)
    if value not in allowed:
        raise _err(422, "invalid_tax_class", f"'{value}' is not a tax class. Use one of: {', '.join(sorted(TAX_CLASSES))}",
                   allowed=sorted(TAX_CLASSES))
    return value


def apply_tax_class(db: Session, data) -> None:
    """Checks the tax_class of a create / update body in place."""
    if hasattr(data, "tax_class") and getattr(data, "tax_class", None) is not None:
        data.tax_class = clean_class(db, data.tax_class)


def classes_view(db: Session | None = None) -> dict:
    config = current(db)
    return {"items": [{"tax_class": name, "label": meta["label"], "stripe_tax_code": config["tax_codes"].get(name),
                       "stripe_tax_code_name": meta["stripe_name"] if config["tax_codes"].get(name) == meta["code"] else None,
                       "code_confirmed": bool(meta["confirmed"] and config["tax_codes"].get(name) == meta["code"]),
                       "zero_tax": meta["zero_tax"], "default_for": list(meta["default_for"])} for name, meta in TAX_CLASSES.items()],
            "require_tax_class": bool(config["require_tax_class"])}


# ---------------------------------------------------------------- view and save

def view(db: Session) -> dict:
    config = current(db)
    key, source = stripe_key()
    mode = key_mode(key)
    warnings = []
    if config["provider"] == "stripe_tax" and not key:
        warnings.append("Stripe Tax is selected but no Stripe key is set on the server.")
    if key and mode not in (None, "unknown") and mode != config["mode"]:
        warnings.append(f"The Stripe key on the server is a {mode} key but the mode is {config['mode']}.")
    missing = sorted(k for k, v in config["tax_codes"].items() if not v and not TAX_CLASSES.get(k, {}).get("zero_tax"))
    if missing:
        warnings.append(f"These tax classes have no Stripe tax code yet: {', '.join(missing)}. Stripe Tax cannot price them.")
    unconfirmed = sorted(k for k, meta in TAX_CLASSES.items() if config["tax_codes"].get(k) and not meta["confirmed"]
                         and config["tax_codes"].get(k) == meta["code"])
    if unconfirmed:
        warnings.append(f"Confirm the Stripe tax codes of: {', '.join(unconfirmed)} before going live.")
    soon = expiring_registrations(config)
    if soon:
        warnings.append(f"{len(soon)} tax registration(s) expire within {settings.TAX_REGISTRATION_EXPIRY_NOTICE_DAYS} days.")
    return {**config, "stripe_key_set": bool(key), "stripe_key_mode": mode, "stripe_key_source": source, "editable": True,
            "secret_note": "The Stripe key is read from the server environment (STRIPE_TAX_SECRET_KEY, else STRIPE_SECRET_KEY). It is never returned.",
            "warnings": warnings}


def save(db: Session, actor, payload) -> dict:
    data = payload.model_dump(exclude_unset=True, mode="json")
    stored = dict(platform_settings.get(KEY, db) or {})
    before = current(db)
    merged = {**before, **data}
    if "tax_codes" in data:
        unknown = set(data["tax_codes"] or {}) - set(TAX_CLASSES)
        if unknown:
            raise _err(422, "invalid_tax_class", f"Unknown tax classes: {', '.join(sorted(unknown))}")
        merged["tax_codes"] = {**before["tax_codes"], **(data["tax_codes"] or {})}
    if merged["provider"] == "stripe_tax":
        key, _ = stripe_key()
        if not key:
            raise _err(422, "stripe_key_missing", "Stripe Tax needs a Stripe key on the server (STRIPE_TAX_SECRET_KEY or STRIPE_SECRET_KEY)")
        mode = key_mode(key)
        if mode in ("test", "live") and mode != merged["mode"]:
            raise _err(422, "stripe_mode_mismatch", f"The Stripe key on the server is a {mode} key; set mode to {mode} or change the key")
    stored.update({k: merged[k] for k in DEFAULTS})
    platform_settings.put(db, KEY, finance_audit.jsonable(stored), actor.id)
    finance_audit.record(db, actor, "tax_provider_config_saved", "platform_setting", None, before=finance_audit.jsonable(before),
                         after=finance_audit.jsonable(stored))
    db.commit()
    return view(db)


# ---------------------------------------------------------------- registrations

def expiring_registrations(config: dict, today: date | None = None) -> list[dict]:
    today = today or datetime.utcnow().date()
    days = settings.TAX_REGISTRATION_EXPIRY_NOTICE_DAYS
    out = []
    for reg in config.get("registrations") or []:
        until = reg.get("valid_until")
        if not until:
            continue
        try:
            when = date.fromisoformat(str(until)[:10])
        except ValueError:
            continue
        if (when - today).days <= days:
            out.append({**reg, "days_left": (when - today).days})
    return out


def collects_in(config: dict, country: str) -> bool:
    regs = config.get("registrations") or []
    return not regs or any((r.get("country") or "").upper() == country.upper() for r in regs)
