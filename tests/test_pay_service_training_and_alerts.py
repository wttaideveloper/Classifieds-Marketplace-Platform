"""Unified payments for service bookings (service_order) and trainings (training_order), the payment-under-review notifications, and the
payment gateway health alerts."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4

from app.models.enterprise_model import Enterprise
from app.models.payment_model import Payment
from app.models.service_booking_model import ServiceBooking
from app.models.service_model import Service
from app.models.training_model import Training, TrainingEnrolment, TrainingOrder
from app.services import payment_gateway_health, payment_payables
from app.services.payment_gateways.base import GatewayError
from tests.pay_support import TENANT_A, notices_of, world  # noqa: F401

BILLING = {"country": "IN", "state": "Karnataka"}


def service_booking(w, user, *, amount=500, status="pending", payment_status="unpaid", hold_minutes=15):
    ent = w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_A).one()
    service = Service(tenant_id=TENANT_A, enterprise_id=ent.id, service_name="Wellness Consultation", service_category="Wellness", service_price=amount,
                      duration=60, status="active", service_status=True, availability_status=True, currency="INR")
    w.db.add(service)
    w.db.flush()
    start = datetime.utcnow() + timedelta(days=3)
    booking = ServiceBooking(tenant_id=TENANT_A, enterprise_id=ent.id, service_id=service.id, customer_user_id=UUID(user["id"]), customer_name=user["name"],
                             customer_email=user["email"], created_by=UUID(user["id"]), created_by_role="customer", delivery_mode="in_person", starts_at=start,
                             ends_at=start + timedelta(hours=1), time_zone="Asia/Kolkata", participants=1, status=status, payment_status=payment_status,
                             amount=amount, currency="INR", reference="SB-" + uuid4().hex[:10].upper(), hold_expires_at=datetime.utcnow() + timedelta(minutes=hold_minutes))
    w.db.add(booking)
    w.db.commit()
    return booking


def training_order(w, user, *, amount="1200"):
    ent = w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_A).one()
    training = Training(tenant_id=TENANT_A, enterprise_id=ent.id, title="Mindful Leadership", category="Wellness", status="published", price=amount, currency="INR")
    w.db.add(training)
    w.db.flush()
    w.db.add(TrainingEnrolment(training_id=training.id, participant_name=user["name"], participant_email=user["email"], user_id=UUID(user["id"]), status="pending_payment"))
    order = TrainingOrder(training_id=training.id, participant_name=user["name"], participant_email=user["email"], quantity="1", amount=amount, currency="INR",
                          payment_status="pending", status="pending")
    w.db.add(order)
    w.db.commit()
    return order


def pay(w, user, kind, purchase_id, token="tok_success", **extra):
    created = w.as_user(user).post("/payments", json={"purchase_type": kind, "purchase_id": str(purchase_id), "billing": BILLING, **extra})
    if created.status_code != 201 or token is None:
        return created
    return w.as_user(user).post(f"/payments/{created.json()['payment']['id']}/verify", json={"test_token": token})


# ---------------------------------------------------------------- service_order

def test_a_service_booking_is_paid_online_and_confirmed_by_the_verify(world):
    w = world
    booking = service_booking(w, w.people.priya)
    quote = w.as_user(w.people.priya).post("/payments/quote", json={"purchase_type": "service_order", "purchase_id": str(booking.id), "billing": BILLING})
    assert quote.status_code == 200 and D(quote.json()["charge_total"]) == D("500")

    paid = pay(w, w.people.priya, "service_order", booking.id)

    assert paid.status_code == 200 and paid.json()["status"] == "succeeded" and paid.json()["purchase_type"] == "service_order"
    w.db.expire_all()
    row = w.db.get(ServiceBooking, booking.id)
    assert (row.status, row.payment_status, row.hold_expires_at) == ("confirmed", "paid", None)
    assert [e.action for e in row.history][-2:] == ["paid", "confirmed"] and row.history[-2].detail["online"] is True
    assert notices_of(w, "payment_succeeded")[0]["metadata"]["purchase_type"] == "service_order"
    staff = notices_of(w, "service_booking_new")
    assert len(staff) == 1 and {str(u) for u in staff[0]["user_ids"]} == {w.people.asha["id"]}            # the business hears about the paid booking


def test_only_the_customer_pays_a_booking_waiting_for_payment(world):
    w = world
    booking = service_booking(w, w.people.priya)
    assert w.as_user(w.people.ravi).post("/payments", json={"purchase_type": "service_order", "purchase_id": str(booking.id), "billing": BILLING}).status_code == 403
    free = service_booking(w, w.people.priya, status="confirmed", payment_status="not_required")
    assert pay(w, w.people.priya, "service_order", free.id).status_code == 409
    lapsed = service_booking(w, w.people.priya, hold_minutes=-1)
    late = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "service_order", "purchase_id": str(lapsed.id), "billing": BILLING})
    assert late.status_code == 409 and "ran out" in late.json()["detail"]


def test_money_captured_after_the_slot_was_released_is_flagged_for_recovery(world):
    w = world
    booking = service_booking(w, w.people.priya)
    created = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "service_order", "purchase_id": str(booking.id), "billing": BILLING}).json()
    row = w.db.get(ServiceBooking, booking.id)
    row.status = "expired"                                           # the hold ran out while the customer was paying
    w.db.commit()

    paid = w.as_user(w.people.priya).post(f"/payments/{created['payment']['id']}/verify", json={"test_token": "tok_success"}).json()

    payment = w.db.get(Payment, UUID(paid["id"]))
    assert paid["status"] == "succeeded" and payment.needs_reconciliation is True and "expired" in payment.extra["fulfilment_problem"]
    assert w.db.get(ServiceBooking, booking.id).status == "expired"


def test_a_gateway_refund_completes_the_booking_refund(world):
    w = world
    booking = service_booking(w, w.people.priya)
    pay(w, w.people.priya, "service_order", booking.id)
    payment = w.db.query(Payment).filter(Payment.purchase_type == "service_order").one()
    row = w.db.get(ServiceBooking, booking.id)
    row.status, row.refund_amount, row.refund_status = "cancelled", 500, "pending"
    w.db.commit()

    payment.refunded_amount = payment.charge_total
    payment_payables.on_refunded(w.db, payment, True)
    w.db.commit()

    row = w.db.get(ServiceBooking, booking.id)
    assert (row.status, row.payment_status, row.refund_status) == ("cancelled", "refunded", "completed")


# ---------------------------------------------------------------- training_order

def test_a_training_order_is_paid_and_the_enrolment_becomes_active(world):
    w = world
    order = training_order(w, w.people.priya)

    paid = pay(w, w.people.priya, "training_order", order.id)

    assert paid.status_code == 200 and paid.json()["status"] == "succeeded" and D(paid.json()["charge_total"]) == D("1200")
    w.db.expire_all()
    assert (w.db.get(TrainingOrder, order.id).payment_status, w.db.get(TrainingOrder, order.id).status) == ("paid", "confirmed")
    assert w.db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == order.training_id).one().status == "enrolled"
    assert w.as_user(w.people.ravi).post("/payments", json={"purchase_type": "training_order", "purchase_id": str(order.id), "billing": BILLING}).status_code == 403
    assert pay(w, w.people.priya, "training_order", order.id).status_code == 409                              # already paid


def test_an_unknown_purchase_type_is_refused(world):
    resp = world.as_user(world.people.priya).post("/payments", json={"purchase_type": "program_order", "purchase_id": "x", "billing": BILLING})
    assert resp.status_code == 422


# ---------------------------------------------------------------- payment under review

def test_a_payment_held_for_review_tells_the_customer_and_the_business_too(world, monkeypatch):
    from types import SimpleNamespace

    from app.services import payment_risk

    w = world
    monkeypatch.setattr(payment_risk, "assess", lambda db, **kw: SimpleNamespace(score=80, decision="review", reasons=["new card, large amount"]))
    booking = service_booking(w, w.people.priya)

    held = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "service_order", "purchase_id": str(booking.id), "billing": BILLING})

    assert held.status_code == 201 and held.json()["payment"]["status"] == "review"
    platform = [n for n in notices_of(w, "payment_review_required") if n["metadata"]["audience"] == "super_admin"]
    business = [n for n in notices_of(w, "payment_review_required") if n["metadata"]["audience"] == "enterprise_admin"]
    customer = notices_of(w, "payment_under_review")
    assert len(platform) == 1 and {str(u) for u in business[0]["user_ids"]} == {w.people.asha["id"]}
    assert [str(u) for u in customer[0]["user_ids"]] == [w.people.priya["id"]] and "do not pay again" in customer[0]["message"]
    assert "risk_score" not in customer[0]["metadata"] and customer[0]["metadata"]["purchase_type"] == "service_order"
    assert customer[0]["metadata"]["payment_id"] == held.json()["payment"]["id"]


# ---------------------------------------------------------------- gateway health

class Broken:
    def __init__(self, error=None):
        self.error = error

    def health_check(self):
        if self.error:
            raise self.error


def test_gateway_trouble_and_recovery_notify_the_super_admins_once_each(world, monkeypatch):
    w = world
    gateway = Broken(GatewayError("Could not reach Stripe: ConnectTimeout", code="network_error", retryable=True))
    monkeypatch.setattr("app.services.payment_gateways.get_gateway", lambda name=None: gateway)

    first = payment_gateway_health.check(w.db)
    payment_gateway_health.check(w.db)                                              # still failing: no second alert
    assert first["status"] == "connection_failed" and len(notices_of(w, "payment_gateway_connection_failed")) == 1
    alert = notices_of(w, "payment_gateway_connection_failed")[0]
    assert {str(u) for u in alert["user_ids"]} == {w.people.root["id"], w.people.root2["id"]} and alert["metadata"]["previous_status"] == "unknown"

    gateway.error = GatewayError("Invalid API Key provided", code="invalid_request_error")
    assert payment_gateway_health.check(w.db)["status"] == "disconnected" and len(notices_of(w, "payment_gateway_disconnected")) == 1
    gateway.error = None
    assert payment_gateway_health.check(w.db)["status"] == "ok" and len(notices_of(w, "payment_gateway_restored")) == 1


def test_admins_see_the_gateway_status_without_secrets(world, monkeypatch):
    w = world
    monkeypatch.setattr("app.services.payment_gateways.get_gateway", lambda name=None: Broken(GatewayError("Stripe is not configured", code="not_configured")))

    checked = w.as_user(w.people.root).post("/payments/gateway/health-check").json()
    business = w.as_user(w.people.asha).get("/payments/gateway/status").json()

    assert checked["status"] == "disconnected" and checked["status_label"] == "Connection Issue" and "not_configured" in checked["message"]
    assert business["status"] == "disconnected" and "message" not in business and business["provider"] == "test"
    assert w.as_user(w.people.asha).post("/payments/gateway/health-check").status_code == 403
    assert w.as_user(w.people.priya).get("/payments/gateway/status").status_code == 403


def test_a_signed_in_user_with_a_role_the_catalog_does_not_know_can_still_pay_their_own_order(world):
    """Regression: POST /payments/quote and /payments answered 403 "Catalog access denied" for mobile accounts whose role is not one of the catalog's."""
    from app.core.payment_access import get_pay_access
    from tests.pay_support import person

    w = world
    w.app.dependency_overrides.pop(get_pay_access)                    # the real dependency
    learner = person("Lena Learner", "learner")                        # a role the catalog does not recognise
    order = training_order(w, learner)

    quote = w.as_user(learner).post("/payments/quote", json={"purchase_type": "training_order", "purchase_id": str(order.id), "billing": BILLING})
    paid = pay(w, learner, "training_order", order.id)

    assert quote.status_code == 200, quote.text
    assert paid.status_code == 200 and paid.json()["status"] == "succeeded"
    stranger = person("Sam Stranger", "learner")
    assert w.as_user(stranger).post("/payments", json={"purchase_type": "training_order", "purchase_id": str(order.id), "billing": BILLING}).status_code == 403
    inactive = {**person("Ina Inactive", "learner"), "status": "inactive"}
    assert w.as_user(inactive).post("/payments/quote", json={"purchase_type": "training_order", "purchase_id": str(order.id), "billing": BILLING}).status_code == 403
    assert w.as_user(learner).get("/payments/gateway/status").status_code == 403          # still only a customer: no admin endpoints


# ---------------------------------------------------------------- cancelling a booking paid online starts the gateway refund

def test_cancelling_a_booking_paid_online_refunds_it_through_the_gateway(world):
    from app.models.payment_model import Refund
    from app.services import service_booking_service as bookings

    w = world
    booking = service_booking(w, w.people.priya, amount=800)
    pay(w, w.people.priya, "service_order", booking.id)
    admin = bookings.Actor(id=UUID(w.people.asha["id"]), role="admin", tenant_id=TENANT_A, name="Asha")

    bookings.change_status(w.db, admin, booking.id, "cancelled", "The provider is unwell")

    w.db.expire_all()
    row = w.db.get(ServiceBooking, booking.id)
    refund = w.db.query(Refund).one()
    assert refund.requested_by_role == "system" and D(str(refund.amount)) == D("800") and refund.status == "completed"
    assert (row.status, row.payment_status, row.refund_status) == ("cancelled", "refunded", "completed")      # gateway-confirmed, not just recorded
    assert "refund_initiated" in [e.action for e in row.history]
    assert notices_of(w, "refund_approved") and notices_of(w, "refund_completed")                          # initiated, then completed, to the customer


def test_a_partial_refund_follows_the_cancellation_policy(world):
    from app.models.payment_model import Refund
    from app.services import service_booking_service as bookings

    w = world
    booking = service_booking(w, w.people.priya, amount=800)
    pay(w, w.people.priya, "service_order", booking.id)
    admin = bookings.Actor(id=UUID(w.people.asha["id"]), role="admin", tenant_id=TENANT_A, name="Asha")

    bookings.change_status(w.db, admin, booking.id, "cancelled", "Clinic closed", refund_percent=50)

    w.db.expire_all()
    row = w.db.get(ServiceBooking, booking.id)
    assert D(str(w.db.query(Refund).one().amount)) == D("400")
    assert (row.payment_status, row.refund_status) == ("paid", "completed")                                # half back, confirmed by the gateway


# ---------------------------------------------------------------- the tax country when the app sends no billing.country

def test_without_billing_country_the_business_location_then_the_platform_default_is_used(world, monkeypatch):
    from app.core.config import settings
    from app.models.location_model import EnterpriseLocation

    w = world
    order = training_order(w, w.people.priya)
    body = {"purchase_type": "training_order", "purchase_id": str(order.id)}                           # no billing at all, like the app sent

    monkeypatch.setattr(settings, "PAYMENT_DEFAULT_COUNTRY", "")
    refused = w.as_user(w.people.priya).post("/payments/quote", json=body)
    assert refused.status_code == 422 and "billing.country" in refused.json()["detail"]                  # nothing known and no default

    ent = w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_A).one()
    w.db.add(EnterpriseLocation(enterprise_id=ent.id, location_name="Calm Clinic", country="India", state="Karnataka"))
    w.db.commit()
    from_business = w.as_user(w.people.priya).post("/payments/quote", json=body)
    assert from_business.status_code == 200, from_business.text                                         # the business's location country

    monkeypatch.setattr(settings, "PAYMENT_DEFAULT_COUNTRY", "IN")
    w.db.query(EnterpriseLocation).delete()
    w.db.commit()
    assert w.as_user(w.people.priya).post("/payments/quote", json=body).status_code == 200                # the platform default
    explicit = w.as_user(w.people.priya).post("/payments/quote", json={**body, "billing": {"country": "US"}})
    assert explicit.status_code == 200                                                                  # the app's own billing.country always wins
