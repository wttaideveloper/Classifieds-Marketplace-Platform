"""Buyers see and buy only products that are on sale; drafts and inactive ones stay with their seller and the Super Admin."""
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.v1.endpoints import product as product_endpoints, search as search_endpoints
from app.core.catalog_access import CatalogAccess
from app.core.dependencies import get_optional_current_user
from app.db.database import get_db
from app.models.product_model import Product, ProductWishlistItem
from app.schemas.cart_schema import CartAddRequest, CartUpdateRequest, CheckoutRequest
from app.services import cart_service, product_service
from tests.pay_support import TENANT_A, TENANT_B, world  # noqa: F401
from tests.test_product_shipping_and_currency import BUYER, listing, reviews_table  # noqa: F401

SELLER = CatalogAccess("admin", TENANT_A)
EVERYTHING = {"Active mat", "Draft mat", "Old mat"}


@pytest.fixture(autouse=True)
def wishlist_table(world):  # noqa: F811
    """A signed-in search marks the saved products."""
    ProductWishlistItem.__table__.create(world.db.get_bind())


def stock(w) -> dict:
    return {name: listing(w, name, status=status) for name, status in (("Active mat", "active"), ("Draft mat", "draft"), ("Old mat", "inactive"))}


def client(w, user=None) -> TestClient:
    api = FastAPI()
    api.include_router(product_endpoints.router, prefix="/products")
    api.include_router(search_endpoints.router, prefix="/search")
    api.dependency_overrides[get_db] = lambda: w.db
    if user:
        api.dependency_overrides[get_optional_current_user] = lambda: user
    return TestClient(api)


def names(answer) -> set:
    return {p["product_name"] for p in answer.json()["items"]}


def test_a_buyer_lists_searches_and_opens_only_what_is_on_sale(world):
    items = stock(world)
    anonymous = client(world)

    for path in ("/products/", "/search/products"):
        answer = anonymous.get(path)
        assert names(answer) == {"Active mat"} and answer.json()["pagination"]["total"] == 1
        assert names(anonymous.get(path, params={"status": "draft"})) == set()          # asking for drafts does not show them
    for name in ("Draft mat", "Old mat"):
        hidden = anonymous.get(f"/products/{items[name].id}")
        assert hidden.status_code == 404 and hidden.json()["detail"] == "Product not found"
    assert anonymous.get(f"/products/{items['Active mat'].id}").status_code == 200


def test_a_legacy_published_product_is_still_on_sale(world):
    item = stock(world)["Draft mat"]
    world.db.get(Product, item.id).status = "published"
    world.db.commit()

    assert names(client(world).get("/products/")) == {"Active mat", "Draft mat"}


@pytest.mark.parametrize("access", [SELLER, CatalogAccess("super_admin")])
def test_the_seller_and_super_admin_still_see_everything(world, access):
    items = stock(world)

    assert {p.product_name for p in product_service.get_products_service(world.db, access=access).items} == EVERYTHING
    assert product_service.get_product_service(world.db, items["Draft mat"].id, access=access).status == "draft"


@pytest.mark.parametrize("user, found", [
    ({"role": "customer"}, {"Active mat"}),
    ({"role": "admin", "tenant_role": "tenant_owner", "tenant_id": str(TENANT_A)}, EVERYTHING),
    ({"role": "admin", "tenant_role": "tenant_owner", "tenant_id": str(TENANT_B)}, {"Active mat"}),      # another business's drafts
    ({"role": "super_admin"}, EVERYTHING),
    ({"role": "provider", "tenant_role": "internal_user", "tenant_id": str(TENANT_A)}, {"Active mat"}),  # nothing assigned to them
])
def test_search_shows_a_draft_only_to_those_who_may_see_it(world, user, found):
    stock(world)

    assert names(client(world, {"id": str(uuid4()), **user}).get("/search/products")) == found


def test_a_provider_finds_their_own_assigned_draft(world):
    draft = stock(world)["Draft mat"]
    provider = uuid4()
    world.db.get(Product, draft.id).provider_user_id = provider
    world.db.commit()
    user = {"id": str(provider), "role": "provider", "tenant_role": "internal_user", "tenant_id": str(TENANT_A)}

    assert names(client(world, user).get("/search/products")) == {"Active mat", "Draft mat"}


@pytest.mark.parametrize("name", ["Draft mat", "Old mat"])
def test_a_product_that_is_not_on_sale_cannot_be_added_to_the_cart(world, name):
    item = stock(world)[name]

    with pytest.raises(HTTPException) as refused:
        cart_service.add_to_cart_service(world.db, UUID(world.people.priya["id"]), CartAddRequest(product_id=item.id, quantity=1))
    assert (refused.value.status_code, refused.value.detail) == (400, "Product is not available")


def test_a_product_taken_off_sale_cannot_be_checked_out(world):
    item = stock(world)["Active mat"]
    user = UUID(world.people.priya["id"])
    cart = cart_service.add_to_cart_service(world.db, user, CartAddRequest(product_id=item.id, quantity=1))
    world.db.get(Product, item.id).status = "draft"
    world.db.commit()
    address = {"full_name": "Priya", "phone": "9999999999", "line1": "1 Road", "city": "City", "state": "State", "zip": "560001", "country": "IN"}

    for attempt in (lambda: cart_service.checkout_service(world.db, user, CheckoutRequest(shipping_address=address)),
                    lambda: cart_service.update_cart_item_service(world.db, user, cart.items[0].id, CartUpdateRequest(quantity=2))):
        with pytest.raises(HTTPException) as refused:
            attempt()
        assert refused.value.detail == "Product is not available"
        world.db.rollback()
    assert world.db.get(Product, item.id).stock_quantity == 10                                # nothing was reserved
    assert cart_service.remove_cart_item_service(world.db, user, cart.items[0].id).items == []   # it can still be taken out
