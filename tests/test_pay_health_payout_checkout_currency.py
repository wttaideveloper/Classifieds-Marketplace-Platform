"""Gateway health follows the payment policy, Stripe transfers tell the business, every checkout carries the Stripe publishable
key, and a currency with money not yet paid out cannot be switched off."""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from app.core.config import settings
from app.models.commerce_config_model import PlatformSetting
from app.models.payment_model import GatewayConnection, MerchantSettlement, Payment, PayoutAttempt
from app.services import payment_gateway_health, payment_payouts, payment_policy
from app.services.payment_gateways.base import GatewayTimeout
from app.services.payment_gateways.test_gateway import TestGateway
from tests.pay_support import TENANT_A, cart_order, notices_of, world  # noqa: F401
from tests.test_pay_settlements import API, run, sale


def policy(w, **values):
    w.db.add(PlatformSetting(key=payment_policy.KEY, value=values))
    w.db.commit()


# --- gateway health -------------------------------------------------------------------------------------------------------------

class Healthy:
    def health_check(self):
        return None


def test_the_health_check_follows_the_gateway_of_the_payment_policy(world, monkeypatch):
    w = world
    policy(w, platform_gateway="razorpay")                                   # the server setting is still "test"
    checked = []
    monkeypatch.setattr("app.services.payment_gateways.get_gateway", lambda name=None: checked.append(name) or Healthy())

    result = payment_gateway_health.check(w.db)

    assert result["provider"] == "razorpay" and result["status"] == "ok" and checked == ["razorpay"]
    for user in (w.people.root, w.people.asha):
        shown = w.as_user(user).get("/payments/gateway/status").json()
        assert shown["provider"] == "razorpay" and shown["status"] == "ok" and shown["source"] == "platform_default", shown


# --- the "Payout sent" notification ----------------------------------------------------------------------------------------------

def transferable(w) -> str:
    payment = sale(w)
    w.db.get(Payment, UUID(payment["id"])).provider = "stripe"
    w.db.add(GatewayConnection(tenant_id=TENANT_A, provider="stripe", account_id="acct_enterprise", status="active"))
    w.db.commit()
    return run(w)["settlement"]["id"]


def stripe_answers(monkeypatch, answer):
    class Gateway:
        def _call(self, *args):
            return answer(*args)

    monkeypatch.setattr(payment_payouts, "get_gateway", lambda provider: Gateway())


def test_a_stripe_transfer_tells_the_business_once(world, monkeypatch):
    w = world
    settlement = transferable(w)
    stripe_answers(monkeypatch, lambda *a: {"id": "tr_1"})

    for _ in range(2):
        assert w.as_user(w.people.root).post(f"/billing/settlements/{settlement}/transfer").json()["status"] == "transferred"

    [notice] = notices_of(w, "settlement_completed")
    assert str(notice["user_ids"][0]) == w.people.asha["id"] and notice["metadata"]["payout_reference"] == "tr_1"


def test_the_automatic_transfer_job_tells_the_business(world, monkeypatch):
    w = world
    transferable(w)
    policy(w, platform_gateway="test", settlement_mode="automatic")
    stripe_answers(monkeypatch, lambda *a: {"id": "tr_2"})

    assert payment_payouts.run_due(w.db)["transferred"] == 1
    assert len(notices_of(w, "settlement_completed")) == 1


def test_a_reconciled_transfer_tells_the_business_and_a_reversed_one_does_not(world, monkeypatch):
    w = world
    settlement = UUID(transferable(w))

    def timeout(*a):
        raise GatewayTimeout()

    stripe_answers(monkeypatch, timeout)
    with pytest.raises(HTTPException):
        payment_payouts.transfer(w.db, None, settlement)
    assert notices_of(w, "settlement_completed") == []
    attempt = w.db.query(PayoutAttempt).one()
    amount = int(w.db.get(MerchantSettlement, settlement).net_amount * 100)
    found = {"id": "tr_3", "amount": amount, "currency": "inr", "destination": "acct_enterprise", "created": 1_700_000_000,
             "metadata": {"payout_attempt_id": str(attempt.id)}}
    url = f"/billing/payout-attempts/{attempt.id}/reconcile"

    stripe_answers(monkeypatch, lambda *a: {**found, "reversed": True})
    assert w.as_user(w.people.root).post(url, json={"reference": "tr_3"}).status_code == 200
    assert notices_of(w, "settlement_completed") == []
    stripe_answers(monkeypatch, lambda *a: found)
    assert w.as_user(w.people.root).post(url, json={"reference": "tr_3"}).json()["status"] == "transferred"
    assert len(notices_of(w, "settlement_completed")) == 1


# --- the Stripe publishable key -------------------------------------------------------------------------------------------------

class CardForm(TestGateway):
    """A payment that still needs the customer to enter a card."""

    def create(self, request):
        result = super().create(request)
        result.client_params = {"gateway": "stripe", "client_secret": "pi_secret"}
        return result


def test_creating_resuming_and_repeating_a_payment_all_return_the_publishable_key(world, monkeypatch):
    w = world
    policy(w, platform_gateway="stripe")
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_placeholder")
    monkeypatch.setattr(settings, "STRIPE_PUBLISHABLE_KEY", "pk_test_placeholder")
    monkeypatch.setattr("app.services.payment_service.get_gateway", lambda name=None: CardForm())
    order = cart_order(w, w.people.priya)
    body = {"purchase_type": "cart_order", "purchase_id": str(order.id), "billing": {"country": "IN"}}
    priya = w.as_user(w.people.priya)

    created = priya.post("/payments", json=body, headers={"Idempotency-Key": "k1"}).json()
    replayed = priya.post("/payments", json=body, headers={"Idempotency-Key": "k1"}).json()
    resumed = priya.post("/payments", json=body).json()
    opened = priya.get(f"/payments/{created['payment']['id']}/checkout").json()

    for response in (created, replayed, resumed, opened):
        assert response["checkout"] == {"gateway": "stripe", "client_secret": "pi_secret", "publishable_key": "pk_test_placeholder"}, response
    stored = w.db.get(Payment, UUID(created["payment"]["id"])).extra["client_params"]
    assert "publishable_key" not in stored


# --- switching a currency off -----------------------------------------------------------------------------------------------------

def switch_off(w, code, **extra):
    return w.as_user(w.people.root).patch(f"/currencies/{code}", json={"is_active": False, **extra})


def test_a_currency_with_money_not_yet_paid_out_cannot_be_switched_off(world):
    w = world
    sale(w, currency="USD")

    refused = switch_off(w, "USD")
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "CURRENCY_HAS_UNSETTLED_BALANCE" and detail["unpaid_payments"] == 1 and detail["open_settlements"] == 0

    settlement = run(w)["settlement"]                                        # settled in INR but not paid: the USD is still owed
    assert switch_off(w, "USD").json()["detail"]["unpaid_payments"] == 1
    assert switch_off(w, "USD", name="Dollar").status_code == 409

    assert w.as_user(w.people.root).post(f"{API}/{settlement['id']}/pay", json={"payout_reference": "UTR1"}).status_code == 200
    done = switch_off(w, "USD")
    assert done.status_code == 200 and done.json()["is_active"] is False


def test_an_unfinished_settlement_in_the_currency_blocks_it(world):
    w = world
    now = datetime.utcnow()
    w.db.add(MerchantSettlement(id=uuid4(), reference="SET-1", tenant_id=TENANT_A, period_start=now - timedelta(days=1), period_end=now,
                                currency="EUR", base_currency="INR", exchange_rate=1, gross_amount=10, net_amount=10, status="failed"))
    w.db.commit()

    assert switch_off(w, "EUR").json()["detail"]["open_settlements"] == 1
    w.db.query(MerchantSettlement).one().status = "cancelled"
    w.db.commit()
    assert switch_off(w, "EUR").status_code == 200


def test_nothing_owed_or_already_off_is_not_blocked(world):
    w = world
    payment = sale(w, currency="USD")
    w.db.get(Payment, UUID(payment["id"])).status = "refunded"              # given back in full: nothing is owed
    w.db.commit()

    assert switch_off(w, "USD").status_code == 200
    assert switch_off(w, "GBP", name="British Pound").status_code == 200    # GBP was already off
    assert switch_off(w, "JPY").status_code == 200
