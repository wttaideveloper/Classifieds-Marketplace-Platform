"""POST /cart/checkout makes an unpaid order but KEEPS the cart. Only a successful payment removes what was bought, so a failed or abandoned payment
leaves the shopper with their cart."""
from uuid import UUID

import pytest

from app.api.v1.endpoints.cart import router
from app.core.dependencies import get_current_user
from app.models.cart_model import Cart, CartItem, Order, OrderStatusEvent
from app.models.enterprise_model import Enterprise
from app.models.product_model import Product
from tests.pay_support import TENANT_A, pay, world  # noqa: F401

ADDRESS = dict(full_name="Jane Doe", phone="12345678", line1="12 Test Way", city="Pune", state="MH", zip="411001", country="IN")


@pytest.fixture
def shop(world, monkeypatch):
    db = world.db
    OrderStatusEvent.__table__.create(db.get_bind(), checkfirst=True)
    world.app.include_router(router, prefix="/cart")
    monkeypatch.setattr("app.services.order_service._notify", lambda *a, **kw: None)
    user = world.people.priya
    world.app.dependency_overrides[get_current_user] = lambda: user
    ent = db.query(Enterprise).filter_by(tenant_id=TENANT_A).one()

    def product(name, price=10, stock=10):
        row = Product(tenant_id=TENANT_A, enterprise_id=ent.id, product_name=name, product_category="Fitness", product_price=price, stock_quantity=stock,
                      status="active", currency="INR")
        db.add(row)
        db.commit()
        return row

    mat, strap = product("Mat"), product("Strap", 5)
    client = world.as_user(user)
    assert client.post("/cart/", json={"product_id": str(mat.id), "quantity": 2}).status_code == 201
    assert client.post("/cart/", json={"product_id": str(strap.id), "quantity": 1}).status_code == 201
    return world, client, user, mat, strap


def checkout(client):
    return client.post("/cart/checkout", json={"shipping_address": ADDRESS})


def cart_lines(client):
    body = client.get("/cart/").json()
    return {line["product_id"]: line["quantity"] for line in body["items"]}, body


def test_checkout_keeps_the_cart_and_shows_the_pending_order(shop):
    world, client, user, mat, strap = shop
    r = checkout(client)
    assert r.status_code in (200, 201), r.text
    order_id = r.json()["id"]
    lines, body = cart_lines(client)
    assert lines == {str(mat.id): 2, str(strap.id): 1}                  # nothing was taken out of the cart
    assert body["pending_order_id"] == order_id                          # and the cart says which unpaid order it made
    world.db.refresh(mat)
    assert mat.stock_quantity == 8                                      # stock is held for the unpaid order


def test_a_failed_payment_leaves_the_cart_alone(shop):
    world, client, user, mat, strap = shop
    order = world.db.get(Order, UUID(checkout(client).json()["id"]))
    failed = pay(world, user, order, token="tok_fail")
    assert failed.status_code in (200, 402, 409)
    lines, body = cart_lines(client)
    assert lines == {str(mat.id): 2, str(strap.id): 1} and body["pending_order_id"] == str(order.id)


def test_a_successful_payment_removes_only_what_was_bought(shop):
    world, client, user, mat, strap = shop
    order = world.db.get(Order, UUID(checkout(client).json()["id"]))
    assert client.post("/cart/", json={"product_id": str(mat.id), "quantity": 1}).status_code == 201     # added after checkout: not part of the order
    done = pay(world, user, order)
    assert done.status_code == 200, done.text
    lines, body = cart_lines(client)
    assert lines == {str(mat.id): 1}                                    # the order's 2 mats and 1 strap left; the later mat stays
    assert body["pending_order_id"] is None
    world.db.refresh(order)
    assert order.status == "confirmed"


def test_paying_the_whole_cart_empties_it(shop):
    world, client, user, mat, strap = shop
    order = world.db.get(Order, UUID(checkout(client).json()["id"]))
    assert pay(world, user, order).status_code == 200
    lines, body = cart_lines(client)
    assert lines == {} and body["pending_order_id"] is None


def test_checking_out_again_replaces_the_unpaid_order_and_restocks_once(shop):
    world, client, user, mat, strap = shop
    first = checkout(client).json()["id"]
    second = checkout(client)
    assert second.status_code in (200, 201), second.text
    assert second.json()["id"] != first
    world.db.expire_all()
    old = world.db.get(Order, UUID(first))
    assert old.status == "cancelled" and old.cancel_reason == "Replaced by a new checkout"
    world.db.refresh(mat)
    assert mat.stock_quantity == 8                                      # held once, for the new order only: never twice
    assert world.db.query(Order).filter(Order.status == "pending").count() == 1
    assert cart_lines(client)[1]["pending_order_id"] == second.json()["id"]


def test_a_payment_in_flight_blocks_a_new_checkout(shop):
    world, client, user, mat, strap = shop
    order = world.db.get(Order, UUID(checkout(client).json()["id"]))
    created = world.as_user(user).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(order.id), "billing": {"country": "IN", "state": "Karnataka"}})
    assert created.status_code == 201, created.text
    from app.models.payment_model import Payment

    payment = world.db.get(Payment, UUID(created.json()["payment"]["id"]))
    payment.status = "processing"
    world.db.commit()
    again = checkout(client)
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "CHECKOUT_PAYMENT_IN_PROGRESS"
    world.db.expire_all()
    assert world.db.get(Order, order.id).status == "pending"            # the order being paid was left alone


def test_cancelling_the_unpaid_order_restores_stock_and_keeps_the_cart(shop):
    world, client, user, mat, strap = shop
    order_id = checkout(client).json()["id"]
    assert client.post(f"/cart/orders/{order_id}/cancel").status_code == 200
    world.db.refresh(mat)
    assert mat.stock_quantity == 10
    lines, body = cart_lines(client)
    assert lines == {str(mat.id): 2, str(strap.id): 1} and body["pending_order_id"] is None
    assert checkout(client).status_code in (200, 201)                    # and the shopper can check out again


def test_an_unpaid_order_stays_unpaid_with_no_payment(shop):
    world, client, user, mat, strap = shop
    body = checkout(client).json()
    assert body.get("payment_id") in (None, "") and body["status"] == "pending"
    assert world.db.query(Cart).filter_by(user_id=UUID(str(user["id"]))).one().status != "converted"
    assert world.db.query(CartItem).count() == 2
