"""Stripe Connect on Accounts v2: what is sent to create, link and check a connected account. No request leaves the process."""
from uuid import uuid4

import pytest

from app.core.config import settings
from app.models.enterprise_model import Enterprise
from app.models.payment_model import GatewayConnection
from app.services import payment_connections
from app.services.payment_gateways.stripe_gateway import StripeGateway
from tests.pay_support import TENANT_A, world  # noqa: F401
from tests.test_pay_health_payout_checkout_currency import policy

CONNECT = "/billing/gateway-connections/stripe"
V2 = "https://api.stripe.com/v2"
V1 = "https://api.stripe.com/v1"
LINK = {"url": "https://connect.stripe.com/setup/e/x", "expires_at": "2027-01-01T00:00:00.000Z"}


class Reply:
    def __init__(self, status, body):
        self.status_code, self.body, self.content = status, body, b"{}"

    def json(self):
        return self.body


def refusal(code, message="refused"):
    return Reply(400, {"error": {"code": code, "message": message}})


class Stripe:
    """Records each request and answers from `answers[(method, path)]` (a body, or a Reply)."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        answer = self.answers[(method, url)]
        return answer if isinstance(answer, Reply) else Reply(200, answer)


@pytest.fixture
def connect(world, monkeypatch):  # noqa: F811
    policy(world, enterprise_gateway_selection=True, platform_gateway="stripe")

    def use(answers=None):
        stripe = Stripe({("POST", f"{V2}/core/accounts"): {"id": "acct_new"}, ("POST", f"{V2}/core/account_links"): LINK, **(answers or {})})
        monkeypatch.setattr(payment_connections, "get_gateway", lambda name: StripeGateway(secret_key="sk_test_dummy", session=stripe))
        return stripe

    world.use = use
    return world


def post(w, user=None, **body):
    return w.as_user(user or w.people.asha).post(CONNECT, json={"country": "US", **body})


def existing(w, account_id="acct_old"):
    w.db.add(GatewayConnection(tenant_id=TENANT_A, provider="stripe", account_id=account_id, status="pending"))
    w.db.commit()


def test_the_account_is_created_with_accounts_v2_with_stripe_carrying_the_losses(connect):
    stripe = connect.use()

    resp = post(connect)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"provider": "stripe", "status": "pending", "onboarding_url": LINK["url"], "expires_at": 1798761600}
    [(method, url, account), (_, link_url, link)] = stripe.calls
    assert (method, url, link_url) == ("POST", f"{V2}/core/accounts", f"{V2}/core/account_links")
    assert "data" not in account and account["params"] is None                                     # JSON, not form encoded
    assert account["headers"]["Stripe-Version"] == "2026-12-16.endive" and link["headers"]["Stripe-Version"] == "2026-12-16.endive"
    assert account["headers"]["Idempotency-Key"].startswith(f"account-v2-{TENANT_A}-")
    assert account["json"] == {
        "contact_email": "calm@example.test", "display_name": "Calm Clinic", "dashboard": "full", "identity": {"country": "US"},
        "configuration": {"recipient": {"capabilities": {"stripe_balance": {"stripe_transfers": {"requested": True}}}},
                          "merchant": {"capabilities": {"card_payments": {"requested": True}}}},
        "defaults": {"responsibilities": {"fees_collector": "stripe", "losses_collector": "stripe"}},
        "metadata": {"tenant_id": str(TENANT_A)}}
    assert link["json"] == {"account": "acct_new", "use_case": {"type": "account_onboarding", "account_onboarding": {
        "refresh_url": settings.FRONTEND_URL, "return_url": settings.FRONTEND_URL}}}


def test_a_platform_that_carries_the_losses_itself_creates_a_recipient_only_express_account(connect, monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_CONNECT_LOSSES_COLLECTOR", "application")
    stripe = connect.use()

    assert post(connect).status_code == 200

    sent = stripe.calls[0][2]["json"]
    assert sent["dashboard"] == "express" and list(sent["configuration"]) == ["recipient"]
    assert sent["defaults"] == {"responsibilities": {"fees_collector": "application", "losses_collector": "application"}}


def test_a_contact_email_in_the_request_wins_and_the_key_follows_what_is_sent(connect):
    stripe = connect.use({("POST", f"{V2}/core/accounts"): refusal("invalid", "no")})

    for email in (None, "billing@example.test", "billing@example.test"):
        assert post(connect, **({"contact_email": email} if email else {})).status_code == 502

    sent = [kwargs for _, _, kwargs in stripe.calls]
    assert [s["json"]["contact_email"] for s in sent] == ["calm@example.test", "billing@example.test", "billing@example.test"]
    keys = [s["headers"]["Idempotency-Key"] for s in sent]
    assert keys[0] != keys[1] == keys[2]


def test_a_malformed_contact_email_is_refused_before_stripe_is_called(connect):
    stripe = connect.use()

    assert post(connect, contact_email="not-an-address").status_code == 422
    assert stripe.calls == []


def test_without_any_business_email_the_enterprise_admins_is_used_but_never_a_super_admins(connect):
    connect.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_A).delete()
    connect.db.commit()
    stripe = connect.use()

    refused = post(connect, user=connect.people.root, tenant_id=str(TENANT_A))
    assert refused.status_code == 422 and "CONTACT_EMAIL_REQUIRED" in refused.text and stripe.calls == []

    assert post(connect).status_code == 200
    assert stripe.calls[0][2]["json"]["contact_email"] == connect.people.asha["email"]


def test_the_account_id_is_kept_when_the_onboarding_link_fails_and_is_not_created_twice(connect):
    connect.use({("POST", f"{V2}/core/account_links"): refusal("invalid", "bad link")})

    failed = post(connect)

    assert failed.status_code == 502 and "bad link" in failed.text
    connect.db.rollback()
    assert connect.db.query(GatewayConnection).one().account_id == "acct_new"
    stripe = connect.use()
    assert post(connect).status_code == 200
    assert [url for _, url, _ in stripe.calls] == [f"{V2}/core/account_links"]


def test_an_account_made_before_accounts_v2_gets_its_link_the_old_way(connect):
    existing(connect)
    stripe = connect.use({("POST", f"{V2}/core/account_links"): refusal("v1_account_instead_of_v2_account"),
                          ("POST", f"{V1}/account_links"): {"url": "https://connect.stripe.com/old", "expires_at": 1798761600}})

    resp = post(connect)

    assert resp.status_code == 200, resp.text
    assert resp.json()["onboarding_url"] == "https://connect.stripe.com/old" and resp.json()["expires_at"] == 1798761600
    old = stripe.calls[-1][2]
    assert old["data"]["account"] == "acct_old" and "Stripe-Version" not in old["headers"]


def test_other_refusals_are_not_retried_the_old_way(connect):
    existing(connect)
    stripe = connect.use({("POST", f"{V2}/core/account_links"): refusal("account_closed", "closed")})

    assert post(connect).status_code == 502
    assert len(stripe.calls) == 1


def account(transfers, *entries):
    return {"configuration": {"recipient": {"capabilities": {"stripe_balance": {"stripe_transfers": {"status": transfers}}}}},
            "requirements": {"entries": list(entries)}}


def due(name, who="user", status="currently_due"):
    return {"description": name, "awaiting_action_from": who, "minimum_deadline": {"status": status}}


def refresh(w):
    return w.as_user(w.people.asha).post(f"{CONNECT}/refresh", json={"country": "US"})


def test_refresh_reads_the_transfer_capability_and_what_is_still_owed_to_stripe(connect):
    existing(connect, "acct_v2")
    url = f"{V2}/core/accounts/acct_v2"
    stripe = connect.use({("GET", url): account("restricted", due("identity.ein"), due("external_account", status="past_due"),
                                                due("later", status="eventually_due"), due("review", who="stripe"))})

    body = refresh(connect).json()

    assert body["status"] == "pending" and body["requirements_due"] == ["identity.ein", "external_account"], body
    assert stripe.calls[0][2]["params"] == {"include[0]": "configuration.recipient", "include[1]": "requirements"}
    connect.use({("GET", url): account("active")})
    assert refresh(connect).json() == {**body, "status": "active", "requirements_due": []}


@pytest.mark.parametrize("v2_answer", [refusal("v1_account_instead_of_v2_account"), {"configuration": {}}])
def test_refresh_of_an_account_made_before_accounts_v2_reads_it_the_old_way(connect, v2_answer):
    existing(connect)
    connect.use({("GET", f"{V2}/core/accounts/acct_old"): v2_answer,
                 ("GET", f"{V1}/accounts/acct_old"): {"capabilities": {"transfers": "active"}, "requirements": {"currently_due": []}}})

    assert refresh(connect).json()["status"] == "active"
