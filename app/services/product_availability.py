"""Where a product can be bought, what it costs there, and who may sell it (docs/product-shipping-and-currency.md).

A digital product is available everywhere. A physical one ships everywhere unless the seller listed countries.
`products.shipping_countries` is NULL for everywhere, else ",IN,US," (so one LIKE finds a country on any database).
"""
from uuid import UUID

from fastapi import Header, HTTPException, Query, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.enterprise_model import Enterprise
from app.models.product_model import Product
from app.utils.countries import country_code, decode_countries

BROWSING_ROLES = ("public", "customer")        # sellers and the platform always see their whole catalogue


def buyer_country(
    request: Request,
    country: str | None = Query(None, min_length=2, max_length=2, description="Where the buyer is now (ISO 3166 two letters, e.g. IN). "
                                "Physical products that do not ship there are left out. Omitted and not detected = nothing is left out."),
    x_country_code: str | None = Header(None, description="The same, as a header the app can send on every request."),
) -> str | None:
    """The buyer's current country: the one our CDN detected (GEO_COUNTRY_HEADER) if there is one, else what the app sent."""
    detected = request.headers.get(settings.GEO_COUNTRY_HEADER) if settings.GEO_COUNTRY_HEADER else None
    return country_code(detected) or country_code(x_country_code) or country_code(country)


def only_shippable(query, country: str | None, access=None):
    """Leaves out, for a buyer, the physical products that cannot be shipped to `country`."""
    if not country or (access is not None and access.role not in BROWSING_ROLES):
        return query
    return query.filter(or_(Product.product_kind == "digital", Product.shipping_countries.is_(None),
                            Product.shipping_countries.contains(f",{country},")))


def allowed_countries(product) -> list[str]:
    """The countries a product is limited to; empty = everywhere."""
    if getattr(product, "product_kind", None) == "digital":
        return []
    return decode_countries(getattr(product, "shipping_countries", None))


def ships_to(product, country: str) -> bool:
    allowed = allowed_countries(product)
    return not allowed or country in allowed


def require_shippable(products, shipping_country: str | None) -> None:
    """At checkout the delivery address decides, whatever the buyer's current location is."""
    limited = [p for p in products if allowed_countries(p)]
    if not limited:
        return
    code = country_code(shipping_country)
    if code is None:
        raise HTTPException(422, {"code": "SHIPPING_COUNTRY_REQUIRED", "message": "Send a delivery address with a valid country: some items ship only to certain countries.",
                                  "product_ids": [str(p.id) for p in limited]})
    refused = [p for p in limited if not ships_to(p, code)]
    if refused:
        raise HTTPException(422, {"code": "PRODUCT_NOT_SHIPPABLE", "message": f"These items cannot be shipped to {code}: {', '.join(str(p.product_name) for p in refused)}",
                                  "product_ids": [str(p.id) for p in refused]})


def for_buyer(db: Session, items: list, *, country: str | None = None, display_currency: str | None = None) -> list:
    """Adds `ships_to_you` and the converted display price to product responses. The price charged is still decided at payment."""
    from app.services import currency_service

    target = currency_service.require_active_currency(db, display_currency).code if display_currency else None
    for item in items:
        if country:
            item.ships_to_you = item.ships_globally or country in item.shipping_countries
        if not target:
            continue
        source = item.currency or currency_service.base_currency()
        try:
            item.display_price = float(currency_service.convert(db, item.price, source, target)[0])
            if item.sale_price is not None:
                item.display_sale_price = float(currency_service.convert(db, item.sale_price, source, target)[0])
            item.display_currency = target
        except HTTPException:                   # no exchange rate for this pair: the listing is still shown, in its own currency
            item.display_price = item.display_sale_price = None
    return items


def require_payout_bank(db: Session, enterprise_id: UUID) -> None:
    """With PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT on, a product goes on sale only once the business has chosen its base currency
    and linked a bank account (payout account) in that currency."""
    if not settings.PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT:
        return
    from app.models.payment_model import SettlementConfig

    enterprise = db.query(Enterprise).filter(Enterprise.id == enterprise_id).first()
    if enterprise is None:
        return
    if not enterprise.base_currency:
        raise HTTPException(422, {"code": "BASE_CURRENCY_REQUIRED", "message": "Choose your business's base currency before putting a product on sale."})
    config = db.query(SettlementConfig).filter(SettlementConfig.tenant_id == enterprise.tenant_id).first()
    account = (config.payout_account if config is not None else None) or {}
    if str(account.get("currency") or "").strip().upper() != enterprise.base_currency:
        raise HTTPException(422, {"code": "PAYOUT_ACCOUNT_REQUIRED",
                                  "message": f"Link a bank account in {enterprise.base_currency} before putting a product on sale.", "base_currency": enterprise.base_currency})
