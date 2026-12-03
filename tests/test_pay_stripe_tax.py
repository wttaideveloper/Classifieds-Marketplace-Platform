"""Stripe Tax: provider settings, the quote / payment tax engine with its fallback, tax classes, snapshots, transactions and reversals,
reports and provider alerts. Stripe is replaced by a fake HTTP session: nothing here reaches Stripe."""
import json
from decimal import Decimal
from uuid import UUID

import pytest
import requests

from app.core.config import settings
from app.models.payment_model import Invoice, Payment, TaxProviderEvent, TaxTransaction
from app.services import tax_config, tax_engine
from tests.pay_support import TENANT_A, cart_order, india_gst, notices_of, world  # noqa: F401

BILLING = {"country": "IN", "state": "Karnataka", "postal_code": "560001"}
KEY = "sk_test_never_shown_1234"


class Resp:
    def __init__(self, body, status=200):
        self.status_code, self._body = status, body
        self.content = json.dumps(body).encode()

    def json(self):
        return self._body


class FakeStripe:
    """Prices like Stripe Tax for India: 9% CGST + 9% SGST in the seller's state, 18% IGST otherwise; exempt / reverse charge give 0."""

    def __init__(self):
        self.calls, self.fail, self.count = [], None, 0

    def request(self, method, url, data=None, headers=None, timeout=None, **_):
        self.calls.append((url.rsplit("/v1", 1)[1], dict(data or {}), headers))
        if self.fail == "timeout":
            raise requests.Timeout()
        if self.fail == "500":
            return Resp({"error": {"message": "boom"}}, 500)
        self.count += 1
        path = url.rsplit("/v1", 1)[1]
        if path.endswith("create_from_calculation"):
            return Resp({"id": f"tax_rec{self.count}", "object": "tax.transaction"})
        if path.endswith("create_reversal"):
            return Resp({"id": f"tax_rev{self.count}", "object": "tax.transaction"})
        return Resp(self._calculation(data))

    def _calculation(self, data):
        same_state = data.get("customer_details[address][state]") == data.get("ship_from_details[address][state]")
        override = data.get("customer_details[taxability_override]")
        lines, i = [], 0
        while f"line_items[{i}][amount]" in data:
            amount = int(data[f"line_items[{i}][amount]"])
            if override in ("customer_exempt", "reverse_charge"):
                parts = [(override, "GST", 0, "0.0")]
            elif same_state:
                parts = [("standard_rated", "CGST", amount * 9 // 100, "9.0"), ("standard_rated", "SGST", amount * 9 // 100, "9.0")]
            else:
                parts = [("standard_rated", "IGST", amount * 18 // 100, "18.0")]
            lines.append({"id": f"tax_li_{i}", "reference": data[f"line_items[{i}][reference]"], "amount": amount, "amount_tax": sum(p[2] for p in parts),
                          "tax_breakdown": [{"amount": a, "taxable_amount": amount, "taxability_reason": reason,
                                             "jurisdiction": {"country": "IN", "state": data.get("customer_details[address][state]"), "level": "state", "display_name": "India"},
                                             "tax_rate_details": {"display_name": name, "percentage_decimal": rate, "tax_type": "gst" if name != "IGST" else "igst"}}
                                            for reason, name, a, rate in parts]})
            i += 1
        return {"id": f"taxcalc_{self.count}", "object": "tax.calculation", "expires_at": 4102444800, "line_items": {"data": lines}}


@pytest.fixture
def stripe(world, monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(tax_engine, "_session", fake)
    monkeypatch.setattr(settings, "STRIPE_TAX_SECRET_KEY", KEY)
    india_gst(world)
    resp = world.as_user(world.people.root).put("/tax/provider-config", json={"provider": "stripe_tax", "mode": "test", "registration_country": "IN"})
    assert resp.status_code == 200, resp.text
    return fake


def quote(w, order, **billing):
    return w.as_user(w.people.priya).post("/payments/quote", json={"purchase_type": "cart_order", "purchase_id": str(order.id), "billing": {**BILLING, **billing}})


def create(w, order, **extra):
    return w.as_user(w.people.priya).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(order.id), "billing": BILLING, **extra})


# ---------------------------------------------------------------- settings

def test_the_provider_settings_are_the_super_admins_and_never_show_the_key(world, monkeypatch):
    root = lambda: world.as_user(world.people.root)                                           # noqa: E731
    shown = root().get("/tax/provider-config").json()
    assert shown["provider"] == "manual" and shown["fallback_policy"] == "manual_fallback" and shown["stripe_key_set"] is False
    assert world.as_user(world.people.asha).get("/tax/provider-config").status_code == 403

    monkeypatch.setattr(settings, "STRIPE_TAX_SECRET_KEY", "")
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")
    assert root().put("/tax/provider-config", json={"provider": "stripe_tax"}).json()["detail"]["code"] == "stripe_key_missing"
    monkeypatch.setattr(settings, "STRIPE_TAX_SECRET_KEY", KEY)
    assert root().put("/tax/provider-config", json={"provider": "stripe_tax", "mode": "live"}).json()["detail"]["code"] == "stripe_mode_mismatch"
    saved = root().put("/tax/provider-config", json={"provider": "stripe_tax", "mode": "test", "supported_countries": ["in", "GB"],
                                                     "registrations": [{"country": "IN", "type": "gstin", "valid_until": "2026-12-10"}]})
    body = saved.json()
    assert saved.status_code == 200 and body["provider"] == "stripe_tax" and body["stripe_key_mode"] == "test" and body["supported_countries"] == ["IN", "GB"]
    assert KEY not in saved.text and any("expire" in w for w in body["warnings"])
    assert tax_engine.notify_expiring_registrations(world.db) == 1 and notices_of(world, "tax_registration_expiring")


def test_the_tax_classes_map_to_stripe_tax_codes_and_unknown_ones_are_refused(world):
    listed = world.as_user(world.people.asha).get("/tax/classes").json()["items"]
    codes = {c["tax_class"]: c["stripe_tax_code"] for c in listed}
    assert set(codes) == {"standard_product", "reduced_product", "professional_service", "event_ticket", "digital_service", "tax_exempt", "zero_rated"}
    assert codes["standard_product"] == "txcd_99999999" and codes["digital_service"] == "txcd_10000000" and codes["tax_exempt"] == "txcd_00000000"
    assert tax_config.clean_class(world.db, " Professional_Service ") == "professional_service"
    with pytest.raises(Exception) as err:
        tax_config.clean_class(world.db, "bogus")
    assert err.value.status_code == 422 and err.value.detail["code"] == "invalid_tax_class"


# ---------------------------------------------------------------- quote and payment

def test_the_quote_and_the_payment_are_priced_by_stripe_tax_and_recorded_and_reversed(world, stripe):
    w = world
    order = cart_order(w, w.people.priya)
    q = quote(w, order)
    body = q.json()
    tax = body["tax"]
    assert q.status_code == 200 and tax["tax_source"] == "third_party" and tax["provider"] == "stripe_tax" and tax["calculation_id"].startswith("taxcalc_")
    assert [(l["name"], l["rate"], l["amount"]) for l in tax["tax_lines"]] == [("CGST", "9.0", "90.00"), ("SGST", "9.0", "90.00")]
    assert tax["tax_total"] == "180.00" and tax["grand_total"] == "1180.00" and tax["currency"] == "INR" and body["quote_key"] and body["quote_expires_at"]
    sent = stripe.calls[0][1]
    assert sent["line_items[0][amount]"] == 100000 and sent["line_items[0][tax_code]"] == "txcd_99999999" and sent["customer_details[address][postal_code]"] == "560001"
    assert sent["customer_details[address][state]"] == "KA" and sent["ship_from_details[address][state]"] == "KA"
    assert stripe.calls[0][2]["Authorization"] == f"Bearer {KEY}"

    assert create(w, order, quote_key=body["quote_key"][:-1] + "0").json()["detail"]["code"] == "quote_invalidated"
    made = create(w, order, quote_key=body["quote_key"])
    assert made.status_code == 201 and made.json()["payment"]["tax"]["tax_source"] == "third_party"
    payment_id = made.json()["payment"]["id"]
    assert w.as_user(w.people.priya).post(f"/payments/{payment_id}/verify", json={"test_token": "tok_success"}).status_code == 200

    payment = w.db.get(Payment, UUID(payment_id))
    assert payment.tax_details["stripe_tax_transaction_id"].startswith("tax_rec") and payment.tax_details["stripe_tax_transaction_status"] == "recorded"
    invoice = w.db.query(Invoice).filter_by(doc_type="invoice").one()
    assert invoice.tax_snapshot["calculation_id"] == payment.tax_details["calculation_id"] and invoice.tax_snapshot["provider"] == "stripe_tax"
    assert invoice.tax_snapshot["stripe_tax_transaction_id"] == payment.tax_details["stripe_tax_transaction_id"]
    rows = w.db.query(TaxTransaction).all()
    assert {(r.name, r.tax_source, r.provider) for r in rows} == {("CGST", "third_party", "stripe_tax"), ("SGST", "third_party", "stripe_tax")}

    order.status, order.delivered_at = "delivered", __import__("datetime").datetime.utcnow()       # a delivered order can be refunded
    w.db.commit()
    asked = w.as_user(w.people.priya).post("/refunds", json={"payment_id": payment_id, "amount": "590", "reason": "Cancelled"})
    assert asked.status_code == 201, asked.text
    refund = asked.json()
    w.as_user(w.people.asha).post(f"/refunds/{refund['id']}/decision", json={"action": "approve"})
    [reversal] = [c for c in stripe.calls if c[0].endswith("create_reversal")]
    assert reversal[1]["mode"] == "partial" and reversal[1]["flat_amount"] == -59000 and reversal[1]["original_transaction"].startswith("tax_rec")
    note = w.db.query(Invoice).filter_by(doc_type="credit_note").one()
    assert note.tax_snapshot["tax_reversal_id"].startswith("tax_rev")

    report = w.as_user(w.people.root).get("/tax/reports?group_by=tax_source").json()
    assert [r["tax_source"] for r in report["rows"]] == ["third_party"]
    history = w.as_user(w.people.root).get("/tax/history?tax_type=CGST&provider=stripe_tax").json()
    assert history["total"] == 2 and all(i["tax_source"] == "third_party" for i in history["items"])      # the sale and its reversal


def test_when_stripe_tax_fails_the_manual_rules_are_used_and_finance_is_told(world, stripe):
    stripe.fail = "timeout"
    body = quote(world, cart_order(world, world.people.priya)).json()
    assert body["tax"]["tax_source"] == "manual_fallback" and body["tax"]["provider"] == "manual" and body["tax"]["calculation_id"] is None
    assert body["tax"]["tax_total"] == "180.00" and "tax_fallback_used:timeout" in body["warnings"]
    [event] = world.db.query(TaxProviderEvent).all()
    assert event.event == "fallback_used" and event.error_code == "timeout" and event.country == "IN"
    assert notices_of(world, "tax_fallback_used")
    logs = world.as_user(world.people.root).get("/tax/provider-logs?event=fallback_used").json()
    assert logs["total"] == 1 and logs["items"][0]["error_code"] == "timeout"


def test_without_a_matching_rule_or_with_block_checkout_the_checkout_is_refused_never_zero_tax(world, stripe):
    stripe.fail = "500"
    nowhere = quote(world, cart_order(world, world.people.priya), country="US", state="CA")              # no manual US rule
    assert nowhere.status_code == 503 and nowhere.json()["detail"]["code"] == "tax_calculation_unavailable"
    world.as_user(world.people.root).put("/tax/provider-config", json={"fallback_policy": "block_checkout"})
    blocked = quote(world, cart_order(world, world.people.priya))
    assert blocked.status_code == 503 and blocked.json()["detail"]["provider_error"] == "provider_unavailable"
    assert create(world, cart_order(world, world.people.priya)).status_code == 503
    assert {e.event for e in world.db.query(TaxProviderEvent).all()} == {"blocked"} and notices_of(world, "tax_provider_failure")


def test_unsupported_countries_and_items_without_a_tax_class_are_refused(world, stripe):
    root = world.as_user(world.people.root)
    root.put("/tax/provider-config", json={"supported_countries": ["IN"]})
    far = quote(world, cart_order(world, world.people.priya), country="FR", state=None)
    assert far.status_code == 422 and far.json()["detail"]["code"] == "unsupported_tax_country"
    world.as_user(world.people.root).put("/tax/provider-config", json={"require_tax_class": True})
    missing = quote(world, cart_order(world, world.people.priya))
    assert missing.status_code == 422 and missing.json()["detail"]["code"] == "tax_class_missing"


def test_an_approved_exemption_certificate_is_sent_to_stripe_and_makes_the_quote_tax_exempt(world, stripe):
    w = world
    made = w.as_user(w.people.priya).post("/tax/exemptions", json={"id_type": "exemption_certificate", "number": "EXM-2026-001", "country": "IN",
                                                                  "document_url": "https://files.example.test/exm.pdf", "issuer": "Commercial Taxes Dept"})
    assert made.status_code == 201 and made.json()["document_url"].endswith("exm.pdf")
    assert w.as_user(w.people.priya).post("/tax/exemptions", json={"id_type": "exemption_certificate", "number": "X2", "country": "IN",
                                                                   "document_url": "data:application/pdf;base64,AAAA"}).status_code == 422
    decided = w.as_user(w.people.root).patch(f"/tax/exemptions/{made.json()['id']}", json={"action": "approve", "document_ref": "CERT-77"})
    assert decided.json()["status"] == "validated" and decided.json()["document_ref"] == "CERT-77"

    tax = quote(w, cart_order(w, w.people.priya)).json()["tax"]
    assert stripe.calls[-1][1]["customer_details[taxability_override]"] == "customer_exempt"
    assert tax["tax_exempt"] is True and tax["tax_total"] == "0.00" and tax["tax_source"] == "third_party"


def test_the_super_admin_can_try_stripe_tax_before_activating_it(world, monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(tax_engine, "_session", fake)
    monkeypatch.setattr(settings, "STRIPE_TAX_SECRET_KEY", KEY)
    root = world.as_user(world.people.root)
    root.put("/tax/provider-config", json={"registration_country": "IN", "registration_state": "Karnataka"})
    body = {"country": "IN", "state": "Maharashtra", "postal_code": "400001", "tax_class": "professional_service", "amount": "1000", "currency": "INR", "provider": "stripe_tax"}
    tried = root.post("/tax/provider-config/test", json=body).json()
    assert tried["ok"] is True and tried["provider"] == "stripe_tax" and tried["calculation_id"].startswith("taxcalc_")
    assert [(l["name"], l["amount"]) for l in tried["tax_lines"]] == [("IGST", "180.00")] and tried["tax_total"] == "180.00"
    assert fake.calls[0][1]["line_items[0][tax_code]"] == "txcd_20060000"
    assert root.get("/tax/provider-config").json()["provider"] == "manual"                       # trying did not activate it

    fake.fail = "timeout"
    failed = root.post("/tax/provider-config/test", json=body).json()
    assert failed["ok"] is False and failed["error"]["code"] == "tax_calculation_unavailable"
    assert world.db.query(TaxProviderEvent).count() == 0 and not notices_of(world, "tax_provider_failure")        # a test never alerts
    assert world.as_user(world.people.asha).post("/tax/provider-config/test", json=body).status_code == 403


def test_a_tax_exempt_class_is_not_taxed_by_the_general_manual_rules(world):
    from app.services import tax_service

    india_gst(world)
    ctx = tax_service.build_context(world.db, currency="INR", customer_country="IN", customer_state="Karnataka", customer_tax_id=None, customer_is_business=False,
                                    tenant_id=__import__("tests.pay_support", fromlist=["TENANT_A"]).TENANT_A, user_id=None)
    calc = tax_engine.calculate_checkout(world.db, [tax_service.TaxItemIn(unit_amount=Decimal("100"), category="product", tax_class="tax_exempt"),
                                                    tax_service.TaxItemIn(unit_amount=Decimal("100"), category="product")], ctx)
    assert [l["tax_amount"] for l in calc["lines"]] == [Decimal("0.00"), Decimal("18.00")] and calc["tax_source"] == "manual"


def test_an_older_free_text_tax_class_is_priced_as_the_default_class_and_a_class_without_a_code_says_which(world, stripe):
    from app.services import tax_service

    def run(tax_class, fallback=True):
        ctx = tax_service.build_context(world.db, currency="INR", customer_country="IN", customer_state="Karnataka", customer_tax_id=None, customer_is_business=False,
                                        tenant_id=TENANT_A, user_id=None)
        return tax_engine.calculate_checkout(world.db, [tax_service.TaxItemIn(unit_amount=Decimal("1000"), category="product", tax_class=tax_class)], ctx,
                                             billing={"postal_code": "560001"}, log=False, allow_fallback=fallback)

    calc = run("standard")                                                     # a product saved with a free-text class the platform never mapped
    assert calc["tax_source"] == "third_party" and "tax_class_unmapped:standard" in calc["warnings"] and calc["lines"][0]["tax_class"] == "standard_product"
    assert stripe.calls[-1][1]["line_items[0][tax_code]"] == "txcd_99999999"
    assert run(None)["tax_source"] == "third_party"                            # no class at all: the default for a product

    with pytest.raises(Exception) as err:                                      # a real class that has no Stripe code yet (Finance must set one)
        run("reduced_product", fallback=False)                                 # with manual rules for the country and the fallback on, those price it instead
    detail = err.value.detail
    assert err.value.status_code == 503 and detail["provider_error"] == "tax_code_missing" and "reduced_product" in detail["provider_message"]



def test_a_quote_creates_nothing_and_a_failed_quote_leaves_the_order_unpaid_and_out_of_the_purchase_history(world, stripe):
    from app.models.cart_model import Order

    w = world
    order = cart_order(w, w.people.priya)
    stripe.fail = "500"
    world.as_user(world.people.root).put("/tax/provider-config", json={"fallback_policy": "block_checkout"})
    failed = quote(w, order)
    assert failed.status_code == 503
    assert w.db.query(Payment).count() == 0                                                  # a quote is a preview: no payment row, even when it fails
    w.db.expire_all()
    assert (w.db.get(Order, order.id).status, w.db.get(Order, order.id).payment_status if hasattr(Order, "payment_status") else None) in (("pending", None), ("pending", "unpaid"))
    stripe.fail = None
    assert quote(w, order).status_code == 200 and w.db.query(Payment).count() == 0          # a good quote does not create one either

    made = create(w, order)                                                                  # POST /payments starts a payment (still not paid)
    assert made.status_code == 201
    mine = w.as_user(w.people.priya)
    assert mine.get("/payments").json()["total"] == 1 and mine.get("/payments", params={"paid_only": "true"}).json()["total"] == 0
    assert w.as_user(w.people.priya).post(f"/payments/{made.json()['payment']['id']}/verify", json={"test_token": "tok_success"}).status_code == 200
    paid = mine.get("/payments", params={"paid_only": "true"}).json()
    assert paid["total"] == 1 and paid["items"][0]["status"] == "succeeded"
