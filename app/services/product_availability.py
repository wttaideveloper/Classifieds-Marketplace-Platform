"""Which products a buyer can see and buy, what they cost there, and who may sell them (docs/product-shipping-and-currency.md).

A buyer gets only products that are on sale (ON_SALE); the seller and the Super Admin also see drafts and inactive ones.

A product (physical or digital) is available everywhere unless the seller listed countries. For a buyer whose country is known, the list,
the search and the detail page leave out what is not available there. `products.shipping_countries` is NULL for everywhere, else ",IN,US," (so one LIKE finds a country on any database).
"""
from uuid import UUID

from fastapi import Header, HTTPException, Query, Request
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.enterprise_model import Enterprise
from app.models.product_model import Product
from app.utils.countries import country_code, decode_countries

BROWSING_ROLES = ("public", "customer")        # sellers and the platform always see their whole catalogue
ON_SALE = ("active", "published")              # "published" is the older spelling of active


def _is_buyer(access) -> bool:
    return access is None or access.role in BROWSING_ROLES


def only_on_sale(query, access=None):
    """For a buyer, leaves out drafts and inactive products. A seller's list is already limited to their own by scope_catalog_query."""
    return query.filter(Product.status.in_(ON_SALE)) if _is_buyer(access) else query


def only_visible_in_search(query, access=None):
    """Search spans every business: whoever asks gets what is on sale, plus their own unpublished products."""
    if access is not None and access.role == "super_admin":
        return query
    own = []
    if access is not None and access.role in ("admin", "provider") and access.tenant_id:
        own = [Product.enterprise.has(Enterprise.tenant_id == access.tenant_id), or_(Product.tenant_id.is_(None), Product.tenant_id == access.tenant_id)]
        if access.role == "provider":
            own.append(Product.provider_user_id == access.provider_user_id)
    return query.filter(or_(Product.status.in_(ON_SALE), and_(*own)) if own else Product.status.in_(ON_SALE))


def require_on_sale(product, access=None) -> None:
    """The detail page's side of the same rule: to a buyer, an unpublished product does not exist."""
    if _is_buyer(access) and product.status not in ON_SALE:
        raise HTTPException(404, "Product not found")


def buyer_country(
    request: Request,
    country: str | None = Query(None, min_length=2, max_length=2, description="Where the buyer is now (ISO 3166 two letters, e.g. IN). "
                                "Products not available there are left out (the detail page answers 404). Omitted and not detected = nothing is left out."),
    x_country_code: str | None = Header(None, description="The same, as a header the app can send on every request."),
) -> str | None:
    """The buyer's current country: the one our CDN detected (GEO_COUNTRY_HEADER) if there is one, else what the app sent."""
    detected = request.headers.get(settings.GEO_COUNTRY_HEADER) if settings.GEO_COUNTRY_HEADER else None
    return country_code(detected) or country_code(x_country_code) or country_code(country)


def _limits_apply(country: str | None, access) -> bool:
    return bool(country) and _is_buyer(access)


def only_shippable(query, country: str | None, access=None):
    """Leaves out, for a buyer, the products that are not available in `country`."""
    if not _limits_apply(country, access):
        return query
    return query.filter(or_(Product.shipping_countries.is_(None), Product.shipping_countries.contains(f",{country},")))


def require_available(product, country: str | None, access=None) -> None:
    """The detail page's side of the same rule: a buyer elsewhere gets 404, as for any product they cannot see."""
    if _limits_apply(country, access) and not ships_to(product, country):
        raise HTTPException(404, {"code": "PRODUCT_NOT_AVAILABLE_IN_COUNTRY", "message": "This product is not available in your country.", "country": country})


def allowed_countries(product) -> list[str]:
    """The countries a product is limited to; empty = everywhere."""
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
        raise HTTPException(422, {"code": "SHIPPING_COUNTRY_REQUIRED", "message": "Send a delivery address with a valid country: some items are available only in certain countries.",
                                  "product_ids": [str(p.id) for p in limited]})
    refused = [p for p in limited if not ships_to(p, code)]
    if refused:
        raise HTTPException(422, {"code": "PRODUCT_NOT_SHIPPABLE", "message": f"These items are not available in {code}: {', '.join(str(p.product_name) for p in refused)}",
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
