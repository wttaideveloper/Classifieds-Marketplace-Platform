"""PaymentResponse.customer_name: who paid, so the Commerce Overview and Transactions tables do not say "Not supplied"."""
from tests.pay_support import cart_order, pay, world  # noqa: F401
from tests.test_pay_payments import API, custom
from app.models.payment_model import Payment


def listed(world, user, **params):  # noqa: F811
    resp = world.as_user(user).get(API, params=params)
    assert resp.status_code == 200, resp.text
    return {row["id"]: row for row in resp.json()["items"]}


def test_a_cart_payment_carries_the_name_on_the_order(world):  # noqa: F811
    priya = world.people.priya
    order = cart_order(world, priya)
    order.shipping_full_name = "Priya S. (ship to)"
    world.db.commit()
    made = pay(world, priya, order).json()
    assert made["customer_name"] == "Priya S. (ship to)"
    assert world.as_user(priya).get(f"{API}/{made['id']}").json()["customer_name"] == "Priya S. (ship to)"
    assert listed(world, world.people.asha)[made["id"]]["customer_name"] == "Priya S. (ship to)"          # the business's table too


def test_a_name_sent_in_billing_wins(world):  # noqa: F811
    priya = world.people.priya
    made = pay(world, priya, cart_order(world, priya), billing={"country": "IN", "state": "Karnataka", "name": "Priya Sharma"}).json()
    assert made["customer_name"] == "Priya Sharma"


def test_an_older_payment_without_a_stored_name_reads_it_from_its_purchase(world):  # noqa: F811
    priya = world.people.priya
    order = cart_order(world, priya)
    order.shipping_full_name = "Priya From Order"
    made = pay(world, priya, order).json()
    row = world.db.get(Payment, __import__("uuid").UUID(made["id"]))
    row.customer_name = None                                                    # as every payment made before this field existed
    world.db.commit()
    assert world.as_user(priya).get(f"{API}/{made['id']}").json()["customer_name"] == "Priya From Order"
    assert listed(world, world.people.asha)[made["id"]]["customer_name"] == "Priya From Order"


def test_a_stored_name_is_not_overwritten_by_later_changes_to_the_order(world):  # noqa: F811
    priya = world.people.priya
    order = cart_order(world, priya)
    made = pay(world, priya, order).json()
    order.shipping_full_name = "Someone Else"
    world.db.commit()
    assert world.as_user(priya).get(f"{API}/{made['id']}").json()["customer_name"] == priya["name"]


def test_a_custom_payment_never_shows_the_admins_name(world):  # noqa: F811
    asha, priya = world.people.asha, world.people.priya
    made = custom(world).json()["payment"]
    assert made["customer_name"] != asha["name"]
    assert listed(world, asha)[made["id"]]["customer_name"] != asha["name"]
    named = custom(world, billing={"country": "IN", "state": "Karnataka", "name": "Priya Sharma"}).json()["payment"]
    assert named["customer_name"] == "Priya Sharma" and named["customer_user_id"] == priya["id"]
