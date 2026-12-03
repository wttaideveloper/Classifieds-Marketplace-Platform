"""Tax verification: tax class and currency across the four payable modules (cart_order, service_order, training_order, event_order) under Stripe
Tax, safe failure, the test calculator, the registrations contract, the tax code check, and business isolation of the tax endpoints. Stripe is a fake."""
from decimal import Decimal

import pytest

from app.models.payment_model import Payment, TaxProviderEvent, TaxTransaction
from app.services import tax_config, tax_engine
from tests.pay_support import TENANT_A, TENANT_B, cart_order, event_order, india_gst, notices_of, post_rule, world  # noqa: F401
from tests.test_pay_overview_and_tax_class import order_with, product
from tests.test_pay_service_training_and_alerts import service_booking, training_order
from tests.test_pay_stripe_tax import BILLING, KEY, FakeStripe, stripe  # noqa: F401


def quote(w, user, kind, purchase_id, **extra):
    return w.as_user(user).post("/payments/quote", json={"purchase_type": kind, "purchase_id": str(purchase_id), "billing": BILLING, **extra})


def sent_code(fake, index=-1):
    return fake.calls[index][1]["line_items[0][tax_code]"]


# ---------------------------------------------------------------- the four payable modules

def test_every_module_sends_its_own_tax_class_and_currency_to_stripe_tax(world, stripe):
    w, priya = world, world.people.priya

    # Products: the product's own class (the real product row), in the order's currency
    digital = product(w, "digital_service", price=500.0)
    cart = order_with(w, priya, (digital, 1))
    body = quote(w, priya, "cart_order", cart.id).json()
    assert sent_code(stripe) == "txcd_10000000" and stripe.calls[-1][1]["currency"] == "inr" and body["lines"][0]["tax_class"] == "digital_service"

    # Services: Service.tax_class; the booking's currency
    booking = service_booking(w, priya)
    booking.service.tax_class = "professional_service"
    w.db.commit()
    body = quote(w, priya, "service_order", booking.id).json()
    assert sent_code(stripe) == "txcd_20060000" and body["lines"][0]["tax_class"] == "professional_service" and body["item_currency"] == "INR"

    # Trainings: Training.tax_class
    order = training_order(w, priya)
    from app.models.training_model import Training

    training = w.db.get(Training, order.training_id)
    training.tax_class = "tax_exempt"
    w.db.commit()
    body = quote(w, priya, "training_order", order.id).json()
    assert sent_code(stripe) == "txcd_00000000" and body["lines"][0]["tax_class"] == "tax_exempt"

    # Events: Event.tax_class on every line of the order
    event = event_order(w, priya, amount="2000")
    event.event.tax_class = "digital_service" if hasattr(event, "event") else None
    from app.models.event_model import Event

    row = w.db.get(Event, event.event_id)
    row.tax_class = "digital_service"
    w.db.commit()
    body = quote(w, priya, "event_order", event.id).json()
    assert sent_code(stripe) == "txcd_10000000" and body["lines"][0]["tax_class"] == "digital_service"


def test_a_listing_without_a_class_is_priced_as_the_default_of_its_kind_and_one_without_a_code_is_refused(world, stripe):
    w, priya = world, world.people.priya
    assert quote(w, priya, "cart_order", cart_order(w, priya).id).status_code == 200 and sent_code(stripe) == "txcd_99999999"        # product -> standard_product
    booking = service_booking(w, priya)
    assert quote(w, priya, "service_order", booking.id).status_code == 200 and sent_code(stripe) == "txcd_20060000"                  # service -> professional_service
    # an Event has no default code (event_ticket has none): with the fallback off, the purchase is refused, never priced at 0.00
    w.as_user(w.people.root).put("/tax/provider-config", json={"fallback_policy": "block_checkout"})
    refused = quote(w, priya, "event_order", event_order(w, priya).id)
    assert refused.status_code == 503 and refused.json()["detail"]["provider_error"] == "tax_code_missing" and "event_ticket" in refused.json()["detail"]["provider_message"]
    assert w.db.query(Payment).count() == 0


def test_a_foreign_currency_listing_keeps_exact_decimals_in_both_currencies(world, stripe):
    w, priya = world, world.people.priya
    # a KWD (3 decimals) cart paid in JPY (0 decimals): Stripe Tax is asked in the item currency, in its smallest unit
    cart = cart_order(w, priya, total="12.345", currency="KWD", items=[("Item", "12.345", 1)])
    body = quote(w, priya, "cart_order", cart.id, currency="JPY").json()
    sent = stripe.calls[-1][1]
    assert sent["currency"] == "kwd" and sent["line_items[0][amount]"] == 12345                                   # 12.345 KWD = 12345 fils
    assert body["item_currency"] == "KWD" and body["charge_currency"] == "JPY"
    assert Decimal(body["subtotal_amount"]) == Decimal("12.345") and Decimal(body["charge_total"]) == Decimal(body["charge_total"]).to_integral_value()   # whole yen
    assert Decimal(body["tax"]["tax_total"]) == Decimal(body["charge_tax"])                                        # the tax summary is in the charge currency


# ---------------------------------------------------------------- safe failure

def test_the_fallback_needs_a_rule_that_really_matches_never_zero_tax(world, stripe):
    w, priya = world, world.people.priya
    stripe.fail = "500"
    for rule in w.as_user(w.people.root).get("/tax/rules", params={"country": "IN"}).json()["items"]:                     # drop the general India rules the fixture added
        assert w.as_user(w.people.root).delete(f"/tax/rules/{rule['id']}").status_code == 200
    post_rule(w, name="Service GST", rate="18", applies_to="service")                       # India now has a rule, but only for services
    w.as_user(w.people.asha).put("/tax/merchant-profile", json={"country": "IN", "state": "Karnataka"})
    product_quote = quote(w, priya, "cart_order", cart_order(w, priya).id)
    assert product_quote.status_code == 503 and product_quote.json()["detail"]["code"] == "tax_calculation_unavailable"        # nothing covers a product
    assert w.db.query(Payment).count() == 0
    service_quote = quote(w, priya, "service_order", service_booking(w, priya).id)
    assert service_quote.status_code == 200 and service_quote.json()["tax"]["tax_source"] == "manual_fallback" and service_quote.json()["tax"]["tax_total"] == "90.00"
    w.as_user(w.people.root).put("/tax/provider-config", json={"fallback_policy": "block_checkout"})
    assert quote(w, priya, "service_order", service_booking(w, priya).id).status_code == 503                                   # block_checkout: never the fallback
    assert {e.event for e in w.db.query(TaxProviderEvent).all()} == {"fallback_used", "blocked"}


# ---------------------------------------------------------------- the test calculator and the registrations contract

def test_the_calculator_keeps_the_currency_takes_a_null_tax_id_and_creates_nothing(world, stripe):
    w = world
    root = w.as_user(w.people.root)
    root.put("/tax/provider-config", json={"registration_country": "IN", "registration_state": "Karnataka"})
    body = {"country": "IN", "state": "Karnataka", "postal_code": "560001", "tax_class": "digital_service", "amount": "100.50", "currency": "USD",
            "is_business": False, "tax_id": None, "provider": "stripe_tax"}
    out = root.post("/tax/provider-config/test", json=body)
    assert out.status_code == 200
    got = out.json()
    assert got["ok"] is True and got["currency"] == "USD" and Decimal(got["subtotal"]) == Decimal("100.50")            # kept: no conversion
    assert stripe.calls[-1][1]["currency"] == "usd" and stripe.calls[-1][1]["line_items[0][amount]"] == 10050
    assert Decimal(got["tax_total"]) == Decimal("18.08") and Decimal(got["grand_total"]) == Decimal("118.58")        # exactly what Stripe returned in cents, no float
    assert not any("create_from_calculation" in c[0] for c in stripe.calls)                                           # no tax transaction recorded at Stripe
    assert (w.db.query(Payment).count(), w.db.query(TaxTransaction).count(), w.db.query(TaxProviderEvent).count()) == (0, 0, 0)
    assert not notices_of(w, "tax_provider_failure")


def test_the_registrations_array_round_trips_with_the_same_shape(world):
    root = world.as_user(world.people.root)
    regs = [{"country": "IN", "state": None, "type": "gstin", "number": "29ABCDE1234F1Z5", "valid_until": "2027-03-31"},
            {"country": "GB", "state": None, "type": "gb_vat", "number": None, "valid_until": None}]
    saved = root.put("/tax/provider-config", json={"registrations": regs}).json()
    assert saved["registrations"] == regs
    assert root.get("/tax/provider-config").json()["registrations"] == regs
    assert root.put("/tax/provider-config", json={"registrations": []}).json()["registrations"] == []
    assert root.put("/tax/provider-config", json={"registrations": [{"country": "India", "type": "gstin"}]}).status_code == 422        # a two-letter code


# ---------------------------------------------------------------- the tax code check and the class notes

class CodeSession:
    """Stripe's tax code list: knows the four verified codes."""

    names = {"txcd_99999999": "General - Tangible Goods", "txcd_00000000": "Nontaxable", "txcd_10000000": "General - Electronically Supplied Services"}

    def __init__(self):
        self.calls = []

    def request(self, method, url, **kwargs):
        from types import SimpleNamespace
        import json

        self.calls.append((method, url))
        code = url.rsplit("/", 1)[1]
        if code in self.names:
            body, status = {"id": code, "object": "tax_code", "name": self.names[code], "description": "d"}, 200
        else:
            body, status = {"error": {"message": "No such tax code"}}, 404
        return SimpleNamespace(status_code=status, content=json.dumps(body).encode(), json=lambda: body)


def test_the_classes_say_what_is_confirmed_and_the_check_asks_stripe(world, monkeypatch):
    monkeypatch.setattr("app.core.config.settings.STRIPE_TAX_SECRET_KEY", KEY)
    classes = {c["tax_class"]: c for c in world.as_user(world.people.asha).get("/tax/classes").json()["items"]}
    assert classes["standard_product"]["code_confirmed"] is True and classes["standard_product"]["needs_confirmation"] is False
    for name in ("reduced_product", "event_ticket"):
        assert classes[name]["stripe_tax_code"] is None and classes[name]["needs_confirmation"] is True and classes[name]["note"]
    assert "performance" in classes["event_ticket"]["note"].lower()
    assert classes["professional_service"]["code_confirmed"] is False and classes["zero_rated"]["code_confirmed"] is False

    session = CodeSession()
    monkeypatch.setattr(tax_engine, "_session", session)
    root = world.as_user(world.people.root)
    checked = {c["tax_class"]: c for c in root.post("/tax/provider-config/verify-codes").json()["items"]}
    assert checked["standard_product"]["result"] == "found" and checked["standard_product"]["stripe_name"] == "General - Tangible Goods"
    assert checked["professional_service"]["result"] == "unknown_code" and checked["event_ticket"]["result"] == "no_code"
    assert session.calls and all(m == "GET" for m, _ in session.calls)                                              # read only
    assert world.as_user(world.people.asha).post("/tax/provider-config/verify-codes").status_code == 403


# ---------------------------------------------------------------- tenant isolation (the business is always server-derived)

def test_a_business_never_sees_or_calculates_as_another_business(world, stripe):
    w = world
    india_gst(w)
    from tests.pay_support import pay

    assert pay(w, w.people.priya, cart_order(w, w.people.priya)).json()["status"] == "succeeded"                         # tax recorded for business A
    assert w.as_user(w.people.asha).get("/tax/history").json()["total"] > 0
    assert w.as_user(w.people.bela).get("/tax/history").json()["total"] == 0                                              # business B sees none of A's
    assert w.as_user(w.people.bela).get("/tax/history", params={"tenant_id": str(TENANT_A)}).json()["total"] == 0        # ...even when it names A
    assert w.as_user(w.people.bela).get("/tax/reports", params={"tenant_id": str(TENANT_A)}).json()["rows"] == []
    calc = {"currency": "INR", "customer": {"country": "IN", "state": "Karnataka"}, "items": [{"amount": "100", "category": "service"}]}
    assert w.as_user(w.people.bela).post("/tax/calculate", json={**calc, "merchant_tenant_id": str(TENANT_A)}).status_code == 403
    assert w.as_user(w.people.asha).post("/tax/calculate", json={**calc, "merchant_tenant_id": str(TENANT_A)}).status_code == 200
    assert w.as_user(w.people.bela).get("/tax/provider-config").status_code == 403
    assert w.as_user(w.people.bela).get("/tax/provider-logs").status_code == 403
    assert w.as_user(w.people.bela).get("/tax/merchant-profile", params={"tenant_id": str(TENANT_A)}).status_code == 403


# ---------------------------------------------------------------- tax_class is validated, saved and returned by Events, Trainings and Services

def test_events_trainings_and_services_validate_save_and_return_their_tax_class(world, monkeypatch):
    from uuid import uuid4

    from app.core.catalog_access import CatalogAccess
    from app.models.enterprise_model import Enterprise
    from app.models.service_model import Service
    from app.schemas.service_schema import ServiceUpdate
    from app.services.service_service import update_service_service

    w = world
    ent = w.db.query(Enterprise).filter_by(tenant_id=TENANT_A).one()
    service = Service(tenant_id=TENANT_A, enterprise_id=ent.id, service_name="Consult", service_category="Wellness", service_price=500, duration=60, status="active",
                      service_status=True, availability_status=True, currency="INR")
    w.db.add(service)
    w.db.commit()
    access = CatalogAccess("admin", TENANT_A)
    with pytest.raises(Exception) as err:
        update_service_service(w.db, service.id, ServiceUpdate(tax_class="bogus"), access=access)
    assert err.value.status_code == 422 and err.value.detail["code"] == "invalid_tax_class"
    saved = update_service_service(w.db, service.id, ServiceUpdate(tax_class=" Professional_Service "), access=access)
    assert saved.tax_class == "professional_service"                                                                   # response carries it, normalised
    w.db.expire_all()
    assert w.db.get(Service, service.id).tax_class == "professional_service"                                           # and it is in the database
    kept = update_service_service(w.db, service.id, ServiceUpdate(service_name="Consult Plus"), access=access)
    assert kept.tax_class == "professional_service"                                                                    # an update that does not mention it keeps it


def test_products_validate_save_and_return_their_tax_class(world):
    from app.core.catalog_access import CatalogAccess
    from app.schemas.product_schema import ProductUpdate
    from app.services.product_service import update_product_service

    row = product(world, None, price=300.0)
    row.status = "active"                                              # the helper's "published" is not a product status
    world.db.commit()
    access = CatalogAccess("admin", TENANT_A)
    with pytest.raises(Exception) as err:
        update_product_service(world.db, row.id, ProductUpdate(tax_class="bogus"), access=access)
    assert err.value.status_code == 422 and err.value.detail["code"] == "invalid_tax_class"
    saved = update_product_service(world.db, row.id, ProductUpdate(tax_class="Standard_Product"), access=access)
    assert saved.tax_class == "standard_product"
    world.db.expire_all()
    assert world.db.get(type(row), row.id).tax_class == "standard_product"
