"""Settling a business in each currency its customers paid in, with nothing converted (settlement_service.plans)."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.models.payment_model import MerchantSettlement, Payment, SettlementItem
from app.services import settlement_service
from tests.pay_support import TENANT_A, india_gst, world  # noqa: F401
from tests.test_pay_settlements import API, ROOT_RUN, run, sale


def by_currency(world, on=True, tenant=TENANT_A):
    resp = world.as_user(world.people.root).put(f"{API}/config", params={"tenant_id": str(tenant)}, json={"net_by_currency": on})
    assert resp.status_code == 200, resp.text
    return resp.json()


def two_currency_sales(world):
    india_gst(world)
    return sale(world, total="1000"), sale(world, world.people.ravi, total="2000", currency="USD")


def test_the_default_is_still_one_settlement_in_the_payout_currency(world):
    two_currency_sales(world)

    done = run(world, force=True)

    assert [s["currency"] for s in done["settlements"]] == ["INR"] and done["settlement"]["items_count"] == 2 and done["message"] == "Settlement created"
    config = world.as_user(world.people.asha).get(f"{API}/config").json()
    assert config["net_by_currency"] is None and config["effective_net_by_currency"] is False


def test_each_currency_is_settled_on_its_own_without_converting(world):
    a, b = two_currency_sales(world)
    assert by_currency(world)["effective_net_by_currency"] is True

    done = run(world, force=True)

    rows = {s["currency"]: s for s in done["settlements"]}
    assert set(rows) == {"INR", "USD"} and done["message"] == "2 settlements created" and done["settlement"]["currency"] == "INR"
    usd = world.db.get(Payment, UUID(b["id"]))
    assert Decimal(rows["USD"]["gross_amount"]) == usd.charge_total and Decimal(rows["USD"]["items_count"]) == 1
    assert Decimal(rows["USD"]["net_amount"]) == usd.charge_total - Decimal(rows["USD"]["commission_amount"]) - Decimal(rows["USD"]["fee_amount"])
    item = world.db.query(SettlementItem).filter_by(payment_id=usd.id).one()
    assert item.exchange_rate == 1 and item.charge_currency == "USD" and item.gross == usd.charge_total
    for settlement in done["settlements"]:
        checked = world.as_user(world.people.root).get(f"{API}/{settlement['id']}/verify").json()
        assert checked["reconciled"] is True, checked
    assert world.db.query(Payment).filter(Payment.settlement_id.is_(None), Payment.status == "succeeded").count() == 0
    assert run(world, force=True)["settlements"] == []                                                       # nothing is settled twice


def test_the_fixed_fee_and_minimum_follow_into_each_currency(world):
    # set before the sales: the fixed fee is saved on each payment when it is made
    world.as_user(world.people.root).put(f"{API}/config", params={"tenant_id": str(TENANT_A)}, json={"fixed_fee": "100", "min_payout": "1000"})
    two_currency_sales(world)
    by_currency(world)

    dry = run(world, dry_run=True)["settlements"]

    usd = next(s for s in dry if s["currency"] == "USD")
    assert usd["fixed_fee_amount"] == "1.20" and usd["min_payout"] == "12.00"                                # INR 100 and INR 1000 at 0.012
    assert next(s for s in dry if s["currency"] == "INR")["fixed_fee_amount"] == "100.00"
    assert world.db.query(MerchantSettlement).count() == 0


def test_a_refund_goes_into_the_settlement_of_its_own_currency(world):
    a, b = two_currency_sales(world)
    by_currency(world)
    assert world.as_user(world.people.asha).post("/refunds", json={"payment_id": a["id"], "amount": "590"}).status_code in (200, 201)

    done = run(world, force=True)

    inr = next(s for s in done["settlements"] if s["currency"] == "INR")
    assert Decimal(inr["refund_amount"]) == Decimal("590") and inr["items_count"] == 2
    assert next(s for s in done["settlements"] if s["currency"] == "USD")["refund_amount"] == "0.00"


def test_the_platform_policy_applies_unless_the_business_has_its_own_setting(world):
    two_currency_sales(world)
    root = world.as_user(world.people.root)
    assert root.put("/billing/policy", json={"platform_gateway": "test", "net_by_currency": True}).status_code == 200

    assert world.as_user(world.people.asha).get(f"{API}/config").json()["effective_net_by_currency"] is True
    by_currency(world, on=False)
    assert world.as_user(world.people.asha).get(f"{API}/config").json()["effective_net_by_currency"] is False
    assert [s["currency"] for s in run(world, force=True)["settlements"]] == ["INR"]


def test_a_business_cannot_choose_how_it_is_settled(world):
    assert world.as_user(world.people.asha).put(f"{API}/config", json={"net_by_currency": True}).status_code == 403


def test_the_job_counts_every_settlement_it_creates(world):
    two_currency_sales(world)
    by_currency(world)

    summary = settlement_service.run_due(world.db, datetime.utcnow())

    assert summary["created"] == 2 and summary["failed"] == 0
