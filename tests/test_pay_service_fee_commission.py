"""The buyer service fee (policy, checkout, tax, invoice, refunds, payouts) and commission per product / service."""
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.models.enterprise_model import Enterprise
from app.models.payment_model import FinanceAuditLog, ItemCommission, Payment, PaymentEvidence, TaxTransaction
from app.models.product_model import Product
from app.services import booking_refunds, service_fee
from tests.pay_support import TENANT_A, TENANT_B, cart_order, india_gst, pay, world  # noqa: F401

POLICY = "/finance/service-fee-policy"


def policy(w, **body):
    resp = w.as_user(w.people.root).put(POLICY, json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def paid(w, total="1000", user=None, items=None, settle=True):
    """A paid cart sale with 18% GST inside Karnataka, ready to be settled."""
    user = user or w.people.priya
    order = cart_order(w, user, total=total, items=items)
    resp = pay(w, user, order)
    assert resp.status_code == 200, resp.text
    payment = resp.json()
    if settle:
        order.status, order.delivered_at = "delivered", datetime.utcnow() - timedelta(days=8)
        w.db.add(PaymentEvidence(payment_id=UUID(payment["id"]), clearing_status="cleared", cleared_at=datetime.utcnow() - timedelta(days=8),
                                 source="gateway_report", reference="test-clearing-evidence"))
        w.db.commit()
    return payment


def row(w, payment) -> Payment:
    return w.db.get(Payment, UUID(payment["id"]))


def settle(w):
    resp = w.as_user(w.people.root).post("/settlements/run", json={"tenant_id": str(TENANT_A)})
    assert resp.status_code == 200, resp.text
    out = resp.json()["settlement"]
    return out, w.as_user(w.people.asha).get(f"/settlements/{out['id']}").json()["items"]


def refund(w, payment, amount=None):
    body = {"payment_id": payment["id"], "reason": "Changed my mind"}
    if amount:
        body["amount"] = amount
    return w.as_user(w.people.root).post("/refunds", json=body)


def approve(w, payment, amount=None):
    """Request a refund as the Super Admin and carry it through."""
    created = refund(w, payment, amount)
    assert created.status_code == 201, created.text
    done = created.json()
    if done["status"] != "completed":
        resp = w.as_user(w.people.root).post(f"/refunds/{done['id']}/approve", json={})
        assert resp.status_code == 200, resp.text
        done = resp.json()
    assert done["status"] == "completed", done
    return done


# ---------------------------------------------------------------- the policy

def test_the_fee_is_off_until_the_super_admin_turns_it_on(world):
    india_gst(world)
    current = world.as_user(world.people.root).get(POLICY).json()
    assert current["enabled"] is False and current["buyer_service_fee_taxable"] is False

    payment = paid(world)

    assert payment["charge_total"] == "1180.00" and payment["charge_service_fee"] == "0.00" and payment["service_fee_breakdown"] is None


def test_only_the_super_admin_changes_the_policy_and_it_is_validated_and_audited(world):
    for person in (world.people.asha, world.people.priya):
        assert world.as_user(person).put(POLICY, json={"enabled": True}).status_code == 403
        assert world.as_user(person).get(POLICY).status_code == 403
    root = world.as_user(world.people.root)
    assert root.put(POLICY, json={"min": "10", "max": "5"}).status_code == 422
    assert root.put(POLICY, json={"percent": "101"}).status_code == 422
    assert root.put(POLICY, json={"currency": "GBP"}).status_code == 422
    assert root.put(POLICY, json={"purchase_types": {"subscription_cycle": {"enabled": True}}}).status_code == 422

    saved = policy(world, enabled=True, percent="2.5", max="200", currency="inr")
    assert saved["percent"] == "2.5" and saved["currency"] == "INR" and saved["max"] == "200"
    assert policy(world, max=None)["max"] is None and policy(world)["percent"] == "2.5"
    assert world.db.query(FinanceAuditLog).filter_by(action="service_fee_policy_updated").count() == 3


def test_the_enterprise_reads_the_fee_on_its_settlement_config(world):
    policy(world, enabled=True, percent="2.5", label="Booking fee")

    config = world.as_user(world.people.asha).get("/settlements/config").json()

    assert config["effective_buyer_service_fee_enabled"] is True and config["effective_buyer_service_fee_percent"] == "2.5"
    assert config["effective_buyer_service_fee_label"] == "Booking fee" and config["buyer_service_fee_taxable"] is False


# ---------------------------------------------------------------- checkout

def test_the_fee_is_shown_on_top_of_the_items_and_on_the_invoice(world):
    india_gst(world)
    policy(world, enabled=True, percent="10")

    payment = paid(world)

    assert (payment["charge_subtotal"], payment["charge_service_fee"], payment["charge_tax"], payment["charge_total"]) == ("1000.00", "100.00", "180.00", "1280.00")
    assert payment["service_fee_amount"] == "100.00" and payment["subtotal_amount"] == "1000.00" and payment["total_amount"] == "1280.00"
    assert payment["service_fee_breakdown"]["rate_percent"] == "10" and payment["service_fee_refundable"] is True
    assert payment["tax"]["service_fee"] == "100.00"
    invoice = world.as_user(world.people.priya).get(f"/invoices/{row(world, payment).invoice_id}").json()
    assert Decimal(invoice["subtotal"]) + Decimal(invoice["tax_total"]) == Decimal(invoice["total"]) == Decimal("1280")
    assert [line["category"] for line in invoice["lines"]] == ["product", "service_fee"]


def test_minimum_maximum_fixed_and_purchase_type_values(world):
    india_gst(world)

    def quoted(total="1000"):
        order = cart_order(world, world.people.priya, total=total)
        resp = world.as_user(world.people.priya).post("/payments/quote", json={"purchase_type": "cart_order", "purchase_id": str(order.id),
                                                                              "billing": {"country": "IN", "state": "Karnataka"}})
        assert resp.status_code == 200, resp.text
        return resp.json()["charge_service_fee"]

    policy(world, enabled=True, percent="10", fixed="5", min="50", max="80")
    assert quoted("100") == "50.00" and quoted("600") == "65.00" and quoted("5000") == "80.00"
    policy(world, purchase_types={"cart_order": {"percent": "1", "min": "0"}})
    assert quoted("1000") == "15.00"
    policy(world, purchase_types={"cart_order": {"enabled": False}})
    assert quoted() == "0.00"


def test_a_quote_is_no_longer_valid_when_the_fee_changes(world):
    india_gst(world)
    policy(world, enabled=True, percent="10")
    order = cart_order(world, world.people.priya)
    body = {"purchase_type": "cart_order", "purchase_id": str(order.id), "billing": {"country": "IN", "state": "Karnataka"}}
    quote = world.as_user(world.people.priya).post("/payments/quote", json=body).json()

    policy(world, percent="12")
    stale = world.as_user(world.people.priya).post("/payments", json={**body, "quote_key": quote["quote_key"]})

    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "quote_invalidated"


def test_a_taxable_fee_is_taxed_with_the_platform_as_seller(world):
    india_gst(world)
    policy(world, enabled=True, percent="10", buyer_service_fee_taxable=True, tax_supplier_country="IN", tax_supplier_state="Karnataka")

    payment = paid(world)

    assert (payment["charge_tax"], payment["charge_service_fee_tax"], payment["charge_total"]) == ("198.00", "18.00", "1298.00")
    rows = world.db.query(TaxTransaction).filter(TaxTransaction.payment_id == UUID(payment["id"])).all()
    platform = [r for r in rows if r.tenant_id is None]
    assert sum(r.tax_amount for r in platform) == Decimal("18") and sum(r.tax_amount for r in rows if r.tenant_id == TENANT_A) == Decimal("180")


# ---------------------------------------------------------------- refunds

def test_a_refundable_fee_goes_back_in_proportion_and_adds_up_exactly(world):
    india_gst(world)
    policy(world, enabled=True, percent="10", buyer_service_fee_taxable=True, tax_supplier_country="IN", tax_supplier_state="Karnataka")
    payment = paid(world, settle=False)                                                  # 1000 + 100 fee + 198 tax = 1298

    first = approve(world, payment, "333.33")
    second = approve(world, payment)

    assert Decimal(first["refunded_service_fee_amount"]) + Decimal(second["refunded_service_fee_amount"]) == Decimal("100")
    assert Decimal(first["tax_refunded"]) + Decimal(second["tax_refunded"]) == Decimal("198")
    assert row(world, payment).status == "refunded" and row(world, payment).refunded_amount == Decimal("1298")
    left = world.db.query(TaxTransaction).filter(TaxTransaction.payment_id == UUID(payment["id"])).all()
    assert sum(r.tax_amount for r in left) == 0 and sum(r.tax_amount for r in left if r.tenant_id is None) == 0


def test_a_non_refundable_fee_is_kept(world):
    india_gst(world)
    policy(world, enabled=True, percent="10", refundable=False)
    payment = paid(world, settle=False)

    assert payment["charge_total"] == "1280.00" and payment["refundable_amount"] == "1180.00"
    assert refund(world, payment, "1280").status_code == 422
    done = approve(world, payment)

    assert done["amount"] == "1180.00" and done["refunded_service_fee_amount"] == "0.00" and done["tax_refunded"] == "180.00"
    assert row(world, payment).status == "refunded"


def test_a_cancellation_of_part_of_the_price_returns_the_same_share_of_the_fee(world):
    india_gst(world)
    policy(world, enabled=True, percent="10")
    order = cart_order(world, world.people.priya)
    payment = pay(world, world.people.priya, order).json()

    booking_refunds.refund_purchase(world.db, "cart_order", order.id, reason="Cancelled", amount=Decimal("590"))     # half of the 1180 price
    world.db.commit()

    assert world.as_user(world.people.priya).get(f"/payments/{payment['id']}").json()["refundable_amount"] == "640.00"
    assert service_fee.refund_with_fee(row(world, payment), Decimal("1180"), Decimal("1180")) == Decimal("1280")


# ---------------------------------------------------------------- payouts

def test_the_fee_is_never_paid_out_and_no_commission_is_taken_on_it(world):
    india_gst(world)
    policy(world, enabled=True, percent="10")
    payment = paid(world)

    out, items = settle(world)

    # exactly what the business got before there was a fee: 1180 gross, 100 commission, 23.60 gateway fee
    assert (out["gross_amount"], out["commission_amount"], out["fee_amount"], out["net_amount"], out["tax_collected"]) == (
        "1180.00", "100.00", "23.60", "1056.40", "180.00")
    assert items[0]["service_fee"] == "100.00" and items[0]["commission_percent"] == "10" and items[0]["commission_source"] == "platform_default"
    assert items[0]["charge_amount"] == "1280.00" and row(world, payment).commission_snapshot["lines"][0]["percent"] == "10"
    assert world.as_user(world.people.root).get(f"/settlements/{out['id']}/verify").json()["reconciled"] is True


def test_a_later_rate_change_does_not_alter_an_order_already_paid(world):
    india_gst(world)
    paid(world)
    world.as_user(world.people.root).put("/settlements/config", params={"tenant_id": str(TENANT_A)}, json={"commission_percent": "5"})

    out, _ = settle(world)

    assert out["commission_amount"] == "100.00"


# ---------------------------------------------------------------- commission per product

def product(w, name, tenant=TENANT_A):
    enterprise = w.db.query(Enterprise).filter(Enterprise.tenant_id == tenant).one()
    item = Product(tenant_id=tenant, enterprise_id=enterprise.id, product_name=name, product_category="Wellness", product_price=100, currency="INR")
    w.db.add(item)
    w.db.commit()
    return item


def sale_of(w, *products_and_prices):
    order = cart_order(w, w.people.priya, total=str(sum(int(p) for _, p in products_and_prices)),
                       items=[(item.product_name, price, 1) for item, price in products_and_prices])
    for line, (item, _) in zip(sorted(order.items, key=lambda i: i.product_name), sorted(products_and_prices, key=lambda x: x[0].product_name)):
        line.product_id = item.id
    w.db.commit()
    resp = pay(w, w.people.priya, order)
    assert resp.status_code == 200, resp.text
    payment = resp.json()
    order.status, order.delivered_at = "delivered", datetime.utcnow() - timedelta(days=8)
    w.db.add(PaymentEvidence(payment_id=UUID(payment["id"]), clearing_status="cleared", cleared_at=datetime.utcnow() - timedelta(days=8),
                             source="gateway_report", reference="test-clearing-evidence"))
    w.db.commit()
    return payment


def set_commission(w, item, **body):
    return w.as_user(w.people.root).put(f"/finance/products/{item.id}/commission", json=body)


def test_a_product_override_beats_the_enterprise_and_the_platform(world):
    india_gst(world)
    mat, block = product(world, "Block"), product(world, "Mat")
    root = world.as_user(world.people.root)
    root.put("/settlements/config", params={"tenant_id": str(TENANT_A)}, json={"commission_percent": "8", "fixed_fee": "3"})
    saved = set_commission(world, mat, commission_percent="5", commission_fixed_fee="2")
    assert saved.status_code == 200, saved.text
    assert saved.json()["commission_source"] == "product" and saved.json()["effective_commission_fixed_fee_basis"] == "per_order_line"
    payment = sale_of(world, (mat, "1000"), (block, "500"))
    set_commission(world, mat, commission_percent="50", commission_fixed_fee=None)          # after the sale: no effect on it

    out, items = settle(world)

    # 5% of 1000 + 8% of 500; fixed: 2 for the line with its own, 3 once for the payment's other lines
    assert out["commission_amount"] == "90.00" and out["fixed_fee_amount"] == "5.00"
    assert items[0]["commission_source"] == "mixed" and items[0]["commission_percent"] == "6"
    assert [(line["commission_percent"], line["commission_amount"]) for line in items[0]["commission_lines"]] == [("5", "50.00"), ("8", "40.00")]
    csv = world.as_user(world.people.asha).get(f"/settlements/{out['id']}/export", params={"format": "csv"})
    assert "commission_percent,commission_source" in csv.text
    approve(world, payment)
    paid(world, total="5000")                              # a refund is only netted against a run that pays something out
    _, later = settle(world)
    taken_back = next(i for i in later if i["kind"] == "refund")
    assert taken_back["commission"] == "-90.00" and taken_back["commission_percent"] == "6"


def test_zero_is_a_real_rate_and_null_inherits(world):
    item = product(world, "Mat")
    assert set_commission(world, item, commission_percent="0").json()["effective_commission_percent"] == "0"
    back = set_commission(world, item, commission_percent=None).json()
    assert back["commission_percent"] is None and back["effective_commission_percent"] == "10" and back["commission_source"] == "platform_default"


def test_who_may_see_and_set_commission(world):
    item = product(world, "Mat")
    product(world, "Other", tenant=TENANT_B)
    url = f"/finance/products/{item.id}/commission"

    refused = world.as_user(world.people.asha).put(url, json={"commission_percent": "1"})
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "COMMISSION_OVERRIDE_FORBIDDEN"
    assert world.as_user(world.people.asha).get(url).status_code == 200
    assert world.as_user(world.people.bela).get(url).status_code == 404
    assert world.as_user(world.people.priya).get(url).status_code == 403
    assert world.as_user(world.people.asha).get("/finance/products/commission").json()["total"] == 1
    assert world.as_user(world.people.root).get("/finance/products/commission").json()["total"] == 2
    assert world.db.query(ItemCommission).count() == 0
