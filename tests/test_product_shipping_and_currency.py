"""Digital and physical products, shipping countries, the buyer's location, converted prices, and the bank account needed to sell."""
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.catalog_access import CatalogAccess
from app.api.v1.endpoints import product as product_endpoints, search as search_endpoints
from app.core.config import settings
from app.db.database import get_db
from app.models.enterprise_model import Enterprise
from app.models.payment_model import SettlementConfig
from app.models.product_model import Product, ProductReview
from app.schemas.cart_schema import CartAddRequest, CheckoutRequest
from app.schemas.enterprise_schema import EnterpriseCreate, EnterpriseUpdate
from app.schemas.product_schema import ProductCreate, ProductUpdate
from app.services import cart_service, enterprise_service, product_availability, product_service
from tests.pay_support import TENANT_A, world  # noqa: F401

BUYER = CatalogAccess("customer")


@pytest.fixture(autouse=True)
def reviews_table(world):  # noqa: F811
    """Product listings read the review scores."""
    ProductReview.__table__.create(world.db.get_bind())


def business(w) -> Enterprise:
    return w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_A).first()


def listing(w, name, **extra):
    data = {"tenant_id": TENANT_A, "enterprise_id": business(w).id, "product_name": name, "category": "Wellness", "price": 1000, "currency": "INR",
            "status": "active", "stock_quantity": 10, **extra}
    return product_service.create_product_service(w.db, ProductCreate(**data), access=CatalogAccess("super_admin"))


def three_products(w):
    return (listing(w, "Anywhere mat"), listing(w, "India only kit", ships_globally=False, shipping_countries=["india"]),
            listing(w, "Yoga e-book", product_kind="digital"))


def seen(w, country, access=BUYER):
    return {p.product_name for p in product_service.get_products_service(w.db, access=access, ship_country=country).items}


def test_a_listing_says_where_it_ships(world):
    anywhere, india, ebook = three_products(world)

    assert (anywhere.product_kind, anywhere.ships_globally, anywhere.shipping_countries) == ("physical", True, [])
    assert (india.ships_globally, india.shipping_countries) == (False, ["IN"])
    assert (ebook.product_kind, ebook.ships_globally) == ("digital", True)


@pytest.mark.parametrize("bad", [{"ships_globally": False}, {"shipping_countries": ["Narnia"]}, {"ships_globally": True, "shipping_countries": ["IN"]}])
def test_a_contradictory_or_unknown_shipping_answer_is_refused(bad):
    with pytest.raises(ValidationError):
        ProductUpdate(**bad)


def test_the_countries_can_be_changed_or_removed(world):
    _, india, _ = three_products(world)
    root = CatalogAccess("super_admin")

    changed = product_service.update_product_service(world.db, india.id, ProductUpdate(shipping_countries=["US", "IN"]), access=root)
    assert changed.shipping_countries == ["IN", "US"]
    renamed = product_service.update_product_service(world.db, india.id, ProductUpdate(product_name="Kit"), access=root)
    assert renamed.shipping_countries == ["IN", "US"]                                   # an unrelated edit keeps them
    opened = product_service.update_product_service(world.db, india.id, ProductUpdate(ships_globally=True), access=root)
    assert opened.ships_globally is True and opened.shipping_countries == []


def test_a_buyer_sees_only_what_can_reach_them_now(world):
    three_products(world)

    assert seen(world, "US") == {"Anywhere mat", "Yoga e-book"}
    assert seen(world, "IN") == {"Anywhere mat", "India only kit", "Yoga e-book"}
    assert len(seen(world, None)) == 3                                                  # country unknown: nothing is hidden
    assert len(seen(world, "US", CatalogAccess("admin", TENANT_A))) == 3                # the seller sees the whole catalogue


def test_the_detail_page_hides_what_is_not_available_there(world):
    _, india, _ = three_products(world)

    with pytest.raises(HTTPException) as refused:
        product_service.get_product_service(world.db, india.id, access=BUYER, ship_country="US")
    assert refused.value.status_code == 404 and refused.value.detail["code"] == "PRODUCT_NOT_AVAILABLE_IN_COUNTRY"
    for access, country in ((BUYER, "IN"), (BUYER, None), (CatalogAccess("admin", TENANT_A), "US"), (CatalogAccess("super_admin"), "US")):
        assert product_service.get_product_service(world.db, india.id, access=access, ship_country=country).id == india.id


def test_a_digital_product_can_be_limited_to_countries_too(world):
    ebook = listing(world, "India e-book", product_kind="digital", shipping_countries=["IN"])

    assert (ebook.ships_globally, ebook.shipping_countries) == (False, ["IN"])
    assert seen(world, "IN") == {"India e-book"} and seen(world, "US") == set()
    user = UUID(world.people.priya["id"])
    cart_service.add_to_cart_service(world.db, user, CartAddRequest(product_id=ebook.id, quantity=1))
    address = {"full_name": "Priya", "phone": "9999999999", "line1": "1 Road", "city": "City", "state": "State", "zip": "10001", "country": "US"}
    with pytest.raises(HTTPException) as refused:
        cart_service.checkout_service(world.db, user, CheckoutRequest(shipping_address=address))
    assert refused.value.detail["code"] == "PRODUCT_NOT_SHIPPABLE"


def test_the_app_can_send_the_country_to_list_detail_and_search(world):
    three_products(world)
    api = FastAPI()
    api.include_router(product_endpoints.router, prefix="/products")
    api.include_router(search_endpoints.router, prefix="/search")
    api.dependency_overrides[get_db] = lambda: world.db
    app_user = TestClient(api)                                                          # not signed in: a buyer
    india = next(p for p in app_user.get("/products/").json()["items"] if p["product_name"] == "India only kit")

    for path in ("/products/", "/search/products"):
        for request in ({"params": {"country": "US"}}, {"headers": {"X-Country-Code": "us"}}):
            answer = app_user.get(path, **request).json()
            assert {p["product_name"] for p in answer["items"]} == {"Anywhere mat", "Yoga e-book"}
            assert answer["pagination"]["total"] == 2                      # the count leaves them out too
        assert len(app_user.get(path, params={"country": "IN"}).json()["items"]) == 3
    refused = app_user.get(f"/products/{india['id']}", params={"country": "US"})
    assert refused.status_code == 404 and refused.json()["detail"]["code"] == "PRODUCT_NOT_AVAILABLE_IN_COUNTRY"
    assert app_user.get(f"/products/{india['id']}", headers={"X-Country-Code": "IN"}).json()["ships_to_you"] is True


def test_the_country_comes_from_the_cdn_first_then_the_app(monkeypatch):
    request = SimpleNamespace(headers={"CF-IPCountry": "US"})

    assert product_availability.buyer_country(request, country="in", x_country_code=None) == "IN"
    assert product_availability.buyer_country(request, country="in", x_country_code="gb") == "GB"
    monkeypatch.setattr(settings, "GEO_COUNTRY_HEADER", "CF-IPCountry")
    assert product_availability.buyer_country(request, country="in", x_country_code="gb") == "US"
    request.headers["CF-IPCountry"] = "XX"                                              # the CDN does not know
    assert product_availability.buyer_country(request, country="in", x_country_code=None) == "IN"


def test_prices_can_be_shown_in_the_buyers_currency(world):
    _, _, ebook = three_products(world)

    shown = product_service.get_product_service(world.db, ebook.id, access=BUYER, ship_country="US", display_currency="usd")

    assert (shown.price, shown.currency) == (1000, "INR")                               # the listing price is untouched
    assert (shown.display_price, shown.display_currency, shown.ships_to_you) == (12.0, "USD", True)


def test_checkout_refuses_an_address_the_product_does_not_ship_to(world):
    _, india, _ = three_products(world)
    user = UUID(world.people.priya["id"])
    cart_service.add_to_cart_service(world.db, user, CartAddRequest(product_id=india.id, quantity=1))

    def checkout(country):
        address = {"full_name": "Priya", "phone": "9999999999", "line1": "1 Road", "city": "City", "state": "State", "zip": "560001", "country": country}
        return cart_service.checkout_service(world.db, user, CheckoutRequest(shipping_address=address))

    with pytest.raises(HTTPException) as refused:
        checkout("United States")
    assert refused.value.status_code == 422 and refused.value.detail["code"] == "PRODUCT_NOT_SHIPPABLE"
    world.db.rollback()
    assert world.db.get(Product, india.id).stock_quantity == 10                         # nothing was reserved
    assert checkout("India").status == "pending"


def test_selling_can_require_a_bank_account_in_the_base_currency(world, monkeypatch):
    monkeypatch.setattr(settings, "PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT", True)

    def refusal():
        with pytest.raises(HTTPException) as error:
            listing(world, "Mat")
        return error.value.detail["code"]

    assert listing(world, "Draft mat", status="draft").id                               # drafts are always allowed
    assert refusal() == "BASE_CURRENCY_REQUIRED"
    business(world).base_currency = "INR"
    world.db.commit()
    assert refusal() == "PAYOUT_ACCOUNT_REQUIRED"
    config = SettlementConfig(tenant_id=TENANT_A, currency="INR", payout_account={"bank_name": "HDFC", "account_last4": "4321", "currency": "USD"})
    world.db.add(config)
    world.db.commit()
    assert refusal() == "PAYOUT_ACCOUNT_REQUIRED"                                       # a bank account in another currency does not count
    config.payout_account = {**config.payout_account, "currency": "INR"}
    world.db.commit()
    assert listing(world, "Mat").status == "active"


def test_a_business_chooses_its_base_currency(world):
    created = enterprise_service.create_enterprise_service(
        world.db, EnterpriseCreate(business_short_name="New Studio", business_email="studio@example.com", base_currency="usd"))

    assert created.base_currency == "USD"
    assert enterprise_service.update_enterprise_service(world.db, created.id, EnterpriseUpdate(base_currency="eur")).base_currency == "EUR"
    with pytest.raises(HTTPException):
        enterprise_service.update_enterprise_service(world.db, created.id, EnterpriseUpdate(base_currency="GBP"))     # not enabled on the platform
