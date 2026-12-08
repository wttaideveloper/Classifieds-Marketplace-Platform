"""Per-business payment gateway, listing currencies, and the seat hold of a paid training checkout."""
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from fastapi import HTTPException

from app.core.config import settings
from app.models.payment_model import Payment
from app.models.training_model import TrainingEnrolment
from app.services import currency_service, training_holds
from app.services.payment_gateways.test_gateway import TestGateway
from tests.pay_support import TENANT_A, TENANT_B, cart_order, world  # noqa: F401
from tests.test_pay_service_training_and_alerts import pay, training_order

BILLING = {"country": "IN", "state": "Karnataka"}


def test_the_super_admin_assigns_a_gateway_per_business_and_new_payments_follow_it(world, monkeypatch):
    w = world
    used = []
    monkeypatch.setattr("app.services.payment_service.get_gateway", lambda name=None: used.append(name) or TestGateway())
    root = lambda: w.as_user(w.people.root)                                                   # noqa: E731

    shown = root().get(f"/settlements/config?tenant_id={TENANT_A}").json()
    assert shown["payment_gateway"] is None and shown["effective_payment_gateway"] == "test" and shown["payment_gateway_source"] == "platform_default"
    assert w.as_user(w.people.asha).put("/settlements/config", json={"payment_gateway": "stripe"}).status_code == 403
    root().put("/billing/policy", json={"platform_gateway": "test", "enterprise_gateway_selection": True})
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")
    refused = root().put(f"/settlements/config?tenant_id={TENANT_A}", json={"payment_gateway": "stripe"})
    assert refused.status_code == 422 and "STRIPE_SECRET_KEY" in refused.json()["detail"]

    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_placeholder")
    saved = root().put(f"/settlements/config?tenant_id={TENANT_A}", json={"payment_gateway": "stripe"}).json()
    assert saved["payment_gateway"] == "stripe" and saved["payment_gateway_source"] == "enterprise" and saved["payment_gateway_configured"] is True

    a = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(cart_order(w, w.people.priya).id), "billing": BILLING})
    b = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(cart_order(w, w.people.priya, tenant=TENANT_B).id), "billing": BILLING})
    assert a.status_code == 201 and b.status_code == 201, (a.text, b.text)
    assert w.db.get(Payment, UUID(a.json()["payment"]["id"])).provider == "stripe" and w.db.get(Payment, UUID(b.json()["payment"]["id"])).provider == "test"

    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")                                     # keys removed later: refused, never sent elsewhere
    c = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(cart_order(w, w.people.priya).id), "billing": BILLING})
    assert c.status_code == 503 and "assigned to this business (stripe)" in c.json()["detail"]

    cleared = root().put(f"/settlements/config?tenant_id={TENANT_A}", json={"payment_gateway": None}).json()
    assert cleared["payment_gateway"] is None and cleared["effective_payment_gateway"] == "test"


def test_the_quote_names_the_gateway_the_payment_will_use(world, monkeypatch):
    w = world
    for name, value in (("RAZORPAY_KEY_ID", "rzp_test_placeholder"), ("RAZORPAY_KEY_SECRET", "placeholder"), ("STRIPE_SECRET_KEY", "sk_test_placeholder")):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr("app.services.payment_service.get_gateway", lambda name=None: TestGateway())
    root = lambda: w.as_user(w.people.root)                                                   # noqa: E731
    order_a, order_b = cart_order(w, w.people.priya), cart_order(w, w.people.priya, tenant=TENANT_B)

    def quoted(order):
        resp = w.as_user(w.people.priya).post("/payments/quote", json={"purchase_type": "cart_order", "purchase_id": str(order.id), "billing": BILLING})
        assert resp.status_code == 200, resp.text
        return resp.json()["gateway"]

    assert quoted(order_a) == "test"
    assert root().put("/billing/policy", json={"platform_gateway": "razorpay", "enterprise_gateway_selection": True}).status_code == 200
    assert root().put(f"/settlements/config?tenant_id={TENANT_A}", json={"payment_gateway": "stripe"}).status_code == 200
    assert quoted(order_a) == "stripe" and quoted(order_b) == "razorpay"

    paid = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(order_a.id), "billing": BILLING})
    assert paid.status_code == 201 and paid.json()["payment"]["provider"] == "stripe", paid.text

    assert root().put("/billing/policy", json={"platform_gateway": "razorpay", "enterprise_gateway_selection": False}).status_code == 200
    assert quoted(order_b) == "razorpay"
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "")                                    # not set up: the price is still shown
    assert quoted(order_b) == "razorpay"


def test_a_listing_can_use_any_enabled_currency_and_none_means_the_base_currency(world):
    db = world.db
    assert currency_service.listing_currency(db, None) == "INR" and currency_service.listing_currency(db, " jpy ") == "JPY"
    for bad in ("GBP", "XYZ", "12A"):                                                         # disabled, unknown, not a code
        with pytest.raises(HTTPException) as err:
            currency_service.listing_currency(db, bad)
        assert err.value.status_code == 422


def test_an_unpaid_training_checkout_releases_its_seat_when_the_hold_runs_out(world):
    w = world
    order = training_order(w, w.people.priya)
    order.hold_expires_at = datetime.utcnow() - timedelta(minutes=1)
    w.db.commit()

    assert training_holds.expire_stale(w.db) == 1
    enrolment = w.db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == order.training_id).one()
    assert (order.status, order.payment_status, enrolment.status) == ("expired", "expired", "expired")
    late = pay(w, w.people.priya, "training_order", order.id)
    assert late.status_code == 409 and "hold ran out" in late.json()["detail"]
    assert training_holds.order_view(order)["hold_expires_at"] is None


def test_the_training_lists_link_the_payment_and_invoice_and_show_the_hold(world):
    w = world
    order = training_order(w, w.people.priya)
    order.hold_expires_at = datetime.utcnow() + timedelta(minutes=30)
    w.db.commit()
    rows = w.db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == order.training_id).all()
    before = training_holds.enrolment_extras(w.db, order.training_id, rows)[rows[0].id]
    assert before["hold_expires_at"].endswith("Z") and before["payment_id"] is None and before["order_id"] == str(order.id)

    assert pay(w, w.people.priya, "training_order", order.id).status_code == 200
    [listed] = training_holds.orders_for(w.db, order.training_id)
    payment = w.db.query(Payment).filter(Payment.purchase_id == str(order.id)).one()
    assert listed["payment_id"] == str(payment.id) and listed["hold_expires_at"] is None and listed["status"] == "confirmed"
    after = training_holds.enrolment_extras(w.db, order.training_id, rows)[rows[0].id]
    assert after["payment_id"] == str(payment.id) and after["invoice_id"] == listed["invoice_id"] and after["hold_expires_at"] is None
