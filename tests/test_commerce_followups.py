"""Small commerce follow-ups: who paid on an invoice, the overview's held / failed settlement totals and filters, the bank-account indicators of the
settlement config, and old notifications whose `action` was stored as a bare string."""
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from app.models.payment_model import MerchantSettlement
from app.services import notification_service
from tests.pay_support import TENANT_A, TENANT_B, cart_order, india_gst, pay, settleable, world  # noqa: F401

OVERVIEW = "/payment-reports/overview"


def sale(world, user, total="1000", tenant=TENANT_A):
    order = cart_order(world, user, total=total, tenant=tenant)
    result = pay(world, user, order).json()
    settleable(world, order, result)
    return result


# ---------------------------------------------------------------- invoices: who paid

def test_the_invoice_list_says_who_paid(world):
    india_gst(world)
    payment = sale(world, world.people.priya)

    rows = world.as_user(world.people.asha).get("/invoices").json()["items"]
    one = world.as_user(world.people.priya).get(f"/invoices/{payment['invoice_id']}").json()

    assert len(rows) == 1 and rows[0]["customer_name"] and rows[0]["customer_email"]
    assert rows[0]["customer_name"] == one["customer_name"] and rows[0]["customer_email"] == one["customer_email"]
    assert rows[0]["customer_email"] == world.people.priya["email"]


# ---------------------------------------------------------------- overview: held and failed settlements, filters

def settlements_in_every_state(world):
    india_gst(world)
    sale(world, world.people.priya)
    assert world.as_user(world.people.root).post("/settlements/run", json={"tenant_id": str(TENANT_A), "force": True}).status_code in (200, 201)
    row = world.db.query(MerchantSettlement).filter_by(tenant_id=TENANT_A).one()
    net = row.net_amount
    for status in ("on_hold", "failed"):
        world.db.add(MerchantSettlement(tenant_id=TENANT_A, reference=f"S-{status}", status=status, currency=row.currency, period_start=row.period_start, period_end=row.period_end,
                                        gross_amount=net, net_amount=net, base_currency=row.base_currency, exchange_rate=row.exchange_rate))
    world.db.commit()
    return net


def test_the_overview_totals_held_and_failed_settlements_per_currency(world):
    net = settlements_in_every_state(world)

    body = world.as_user(world.people.root).get(OVERVIEW).json()["settlements"]["by_currency"][0]

    assert body["currency"] == "INR" and Decimal(body["pending_net"]) == net
    assert Decimal(body["on_hold_net"]) == net and Decimal(body["failed_net"]) == net and Decimal(body["paid_net"]) == 0


def test_the_overview_can_be_narrowed_by_status_currency_and_purchase_type(world):
    india_gst(world)
    sale(world, world.people.priya)
    sale(world, world.people.ravi, total="500", tenant=TENANT_B)
    root = world.as_user(world.people.root)

    everything = root.get(OVERVIEW).json()
    paid_only = root.get(OVERVIEW, params={"status": "succeeded"}).json()
    failed_only = root.get(OVERVIEW, params={"status": "failed"}).json()
    in_inr = root.get(OVERVIEW, params={"currency": "inr"}).json()
    in_usd = root.get(OVERVIEW, params={"currency": "USD"}).json()
    carts = root.get(OVERVIEW, params={"purchase_type": "cart_order"}).json()
    events = root.get(OVERVIEW, params={"purchase_type": "event_order"}).json()

    assert everything["payments"]["total"] == 2 and everything["filters"] == {"status": None, "currency": None, "purchase_type": None}
    assert paid_only["payments"]["total"] == 2 and paid_only["filters"]["status"] == "succeeded"
    assert failed_only["payments"]["total"] == 0 and failed_only["settlements"]["awaiting_settlement"]["payments"] == 0
    assert in_inr["payments"]["total"] == 2 and in_inr["filters"]["currency"] == "INR"
    assert in_usd["payments"]["total"] == 0
    assert carts["payments"]["total"] == 2 and events["payments"]["total"] == 0 and events["payments"]["base_collected"] == "0.00"


def test_the_overview_filters_only_narrow_what_a_business_may_already_see(world):
    india_gst(world)
    sale(world, world.people.priya)
    sale(world, world.people.ravi, total="500", tenant=TENANT_B)

    mine = world.as_user(world.people.asha).get(OVERVIEW, params={"purchase_type": "cart_order", "currency": "INR"}).json()

    assert mine["payments"]["total"] == 1


# ---------------------------------------------------------------- settlement config: bank indicators

def test_the_settlement_config_says_whether_a_payout_bank_is_linked(world):
    asha = world.as_user(world.people.asha)

    before = asha.get("/settlements/config").json()
    saved = asha.put("/settlements/config", json={"payout_account": {"bank_name": "HDFC Bank", "account_last4": "4321", "holder": "Calm Clinic", "currency": "inr"}}).json()

    assert before["payout_account_configured"] is False and before["bank_currency"] is None and before["payout_matches_base_currency"] is None
    assert saved["payout_account_configured"] is True and saved["bank_currency"] == "INR"


def test_a_bank_in_another_currency_than_the_base_is_flagged(world):
    from app.models.enterprise_model import Enterprise

    enterprise = world.db.query(Enterprise).filter_by(tenant_id=TENANT_A).first()
    enterprise.base_currency = "INR"
    world.db.commit()
    asha = world.as_user(world.people.asha)

    usd = asha.put("/settlements/config", json={"payout_account": {"bank_name": "Chase", "account_last4": "1111", "holder": "Calm Clinic", "currency": "USD"}}).json()
    inr = asha.put("/settlements/config", json={"payout_account": {"bank_name": "HDFC Bank", "account_last4": "4321", "holder": "Calm Clinic", "currency": "INR"}}).json()

    assert usd["base_currency"] == "INR" and usd["payout_matches_base_currency"] is False
    assert inr["payout_matches_base_currency"] is True


# ---------------------------------------------------------------- notifications: `action` stored as a string

def test_a_notification_whose_action_is_a_string_is_listed_with_an_object():
    def mapped(metadata):
        row = SimpleNamespace(id=UUID(int=1), notification_id=UUID(int=2), user_id=UUID(int=3), is_read=False, read_at=None, delivered_at=None)
        notification = SimpleNamespace(title="t", message="m", notification_type="info", category="booking", metadata_json=metadata, created_at=None)
        return notification_service._map_user_notification(row, notification)["action"]

    assert mapped({"action": {"type": "open", "url": "/x"}}) == {"type": "open", "url": "/x"}
    assert mapped({"action": "open_booking"}) == {"type": "open_booking"}
    assert mapped({"action": "  "}) is None
    assert mapped({"action": 7}) is None
    assert mapped({"action": ["a"]}) is None
    assert mapped({}) is None
    assert mapped(None) is None
