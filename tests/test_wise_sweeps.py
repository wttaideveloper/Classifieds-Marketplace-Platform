"""Wise settings, balances and sweeps, with a stand-in for Wise. Nothing here calls Wise."""
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
import requests

from app.core.config import settings
from app.models.payment_model import FinanceAuditLog, WiseQuote, WiseSweep
from app.services import wise_client
from app.services.wise_client import WiseClient, WiseError
from tests.pay_support import world  # noqa: F401

API = "/finance/wise"


def balance(identifier, currency, amount, kind="STANDARD", invested="NOT_INVESTED"):
    return {"id": identifier, "currency": currency, "type": kind, "investmentState": invested, "amount": {"value": Decimal(amount), "currency": currency},
            "reservedAmount": {"value": Decimal(0), "currency": currency}, "totalWorth": {"value": Decimal(amount), "currency": currency}}


class FakeWise:
    def __init__(self, country="US"):
        self.country, self.sent, self.failures = country, [], []
        self.rows = [balance(1, "EUR", "500.00"), balance(2, "USD", "900.00"), balance(3, "GBP", "0"), balance(4, "EUR", "70.00", kind="SAVINGS")]
        self.eligible = True

    def profiles(self):
        return [{"id": 7, "type": "PERSONAL"}, {"id": 42, "type": "BUSINESS", "address": {"countryIso2Code": self.country}}]

    def balances(self, profile_id):
        return self.rows

    def eligibility(self, country):
        return {"eligible": self.eligible, "accountType": "FULL" if self.eligible else "INELIGIBLE"}

    def quote(self, profile_id, source, target, amount):
        option = {"payIn": "BALANCE", "payOut": "BALANCE", "disabled": False, "targetAmount": amount * 2,
                  "price": {"total": {"value": {"amount": Decimal("1.25"), "currency": source}}}}
        return {"id": "q-1", "rate": Decimal("2"), "rateExpirationTime": (datetime.utcnow() + timedelta(minutes=20)).isoformat() + "Z",
                "paymentOptions": [{"payIn": "BANK_TRANSFER", "payOut": "BALANCE"}, option]}

    def convert(self, profile_id, quote_id, idempotence_uuid):
        self.sent.append(idempotence_uuid)
        if self.failures:
            raise self.failures.pop(0)
        return {"id": 9001, "state": "COMPLETED"}


@pytest.fixture
def wise(world, monkeypatch):
    fake = FakeWise()
    monkeypatch.setattr(settings, "WISE_API_TOKEN", "secret-token")
    monkeypatch.setattr(settings, "WISE_PROFILE_ID", "")
    monkeypatch.setattr(wise_client, "new_client", lambda: fake)
    return fake


def root(world):
    return world.as_user(world.people.root)


def get_quote(world, account="1", amount="100"):
    resp = root(world).post(f"{API}/sweeps/quote", json={"source_account_id": account, "amount": amount})
    assert resp.status_code == 200, resp.text
    return resp.json()


def send(world, quote, key="key-1", amount="100", account="1"):
    return root(world).post(f"{API}/sweeps", json={"source_account_id": account, "amount": amount, "quote_key": quote["quote_key"]}, headers={"Idempotency-Key": key})


def code(response):
    return response.json()["detail"]["code"]


def test_only_the_super_admin_can_use_wise(world, wise):
    for person in (world.people.asha, world.people.priya):
        resp = world.as_user(person).get(f"{API}/status")
        assert resp.status_code == 403 and code(resp) == "WISE_FORBIDDEN"


def test_without_a_token_the_status_says_so_and_nothing_else_works(world, monkeypatch):
    monkeypatch.setattr(settings, "WISE_API_TOKEN", "")

    status = root(world).get(f"{API}/status").json()

    assert status["configured"] is False and status["sweeps_supported"] is False and status["wise_funding_mode"] == "manual"
    resp = root(world).get(f"{API}/accounts")
    assert resp.status_code == 503 and code(resp) == "WISE_NOT_CONFIGURED"


def test_the_country_and_target_come_from_the_wise_profile_until_configured(world, wise):
    status = root(world).get(f"{API}/status").json()
    assert (status["wise_account_country"], status["wise_account_country_source"]) == ("US", "wise_profile")
    assert (status["wise_target_sweep_currency"], status["wise_target_sweep_currency_source"]) == ("USD", "account_country")
    assert status["sweeps_supported"] is True and status["multi_currency_supported"] is True
    assert "secret-token" not in root(world).get(f"{API}/status").text

    saved = root(world).put(f"{API}/settings", json={"wise_account_country": "gb", "wise_target_sweep_currency": "eur",
                                                     "wise_funding_mode": "gateway_settlement"}).json()
    assert (saved["wise_account_country"], saved["wise_target_sweep_currency"], saved["wise_funding_mode"]) == ("GB", "EUR", "gateway_settlement")
    assert any("dashboards" in warning for warning in saved["warnings"]) and any("differs" in warning for warning in saved["warnings"])
    back = root(world).put(f"{API}/settings", json={"wise_account_country": None, "wise_target_sweep_currency": None}).json()
    assert back["wise_account_country"] == "US" and back["wise_target_sweep_currency"] == "USD" and back["wise_funding_mode"] == "gateway_settlement"
    assert root(world).put(f"{API}/settings", json={"wise_account_country": "ZZ"}).status_code == 422
    assert root(world).put(f"{API}/settings", json={"wise_target_sweep_currency": "XQZ"}).status_code == 422
    assert root(world).put(f"{API}/settings", json={"wise_funding_mode": "auto"}).status_code == 422
    assert world.db.query(FinanceAuditLog).filter_by(action="wise_settings_updated").count() == 2


def test_an_indian_account_is_not_actionable_rather_than_failing(world, wise):
    wise.country = "IN"

    status = root(world).get(f"{API}/status").json()
    accounts = root(world).get(f"{API}/accounts").json()

    assert status["multi_currency_supported"] is False and status["sweeps_supported"] is False
    assert status["unsupported_reason"] == "MULTI_CURRENCY_NOT_SUPPORTED" and status["wise_target_sweep_currency"] == "INR"
    assert accounts["total"] == 4 and not any(a["actionable"] for a in accounts["items"])
    resp = root(world).post(f"{API}/sweeps/quote", json={"source_account_id": "1"})
    assert resp.status_code == 422 and code(resp) == "SWEEPS_UNSUPPORTED" and wise.sent == []


def test_wise_saying_ineligible_also_marks_it_unsupported(world, wise):
    wise.eligible = False
    assert root(world).get(f"{API}/status").json()["unsupported_reason"] == "MULTI_CURRENCY_NOT_SUPPORTED"


def test_balances_show_what_can_be_converted(world, wise):
    items = {a["account_id"]: a for a in root(world).get(f"{API}/accounts").json()["items"]}

    assert items["1"]["actionable"] and items["1"]["available_amount"] == "500.00" and items["1"]["last_synced_at"].endswith("Z")
    assert items["2"]["ineligible_reason"] == "ALREADY_TARGET_CURRENCY" and items["3"]["ineligible_reason"] == "NO_AVAILABLE_BALANCE"
    assert items["4"]["ineligible_reason"] == "SAVINGS_BALANCE"
    assert root(world).get(f"{API}/accounts", params={"status": "active"}).json()["total"] == 1
    assert root(world).get(f"{API}/accounts/99").status_code == 404


def test_a_sweep_is_quoted_sent_once_and_listed(world, wise):
    quote = get_quote(world)
    assert (quote["target_currency"], quote["target_amount"], quote["fee_amount"], quote["exchange_rate"]) == ("USD", "200.00", "1.25", "2")

    first = send(world, quote)
    again = send(world, quote)

    assert first.status_code == 201, first.text
    assert first.json()["status"] == "completed" and first.json()["wise_movement_id"] == "9001"
    assert again.json()["sweep_id"] == first.json()["sweep_id"] and len(wise.sent) == 1
    assert code(send(world, quote, key="key-1", amount="50")) == "DUPLICATE_IDEMPOTENCY_KEY"
    assert code(send(world, quote, key="key-2")) == "SWEEP_QUOTE_INVALIDATED"
    history = root(world).get(f"{API}/sweeps", params={"status": "completed", "source_currency": "eur"}).json()
    assert history["total"] == 1
    csv = root(world).get(f"{API}/sweeps", params={"format": "csv"})
    assert csv.text.splitlines()[0].startswith("sweep_id,created_at,status") and len(csv.text.splitlines()) == 2


def test_a_sweep_needs_a_key_a_live_quote_and_enough_money(world, wise):
    quote = get_quote(world)
    resp = root(world).post(f"{API}/sweeps", json={"source_account_id": "1", "amount": "100", "quote_key": quote["quote_key"]})
    assert code(resp) == "IDEMPOTENCY_KEY_REQUIRED"
    too_much = root(world).post(f"{API}/sweeps/quote", json={"source_account_id": "1", "amount": "500.01"})
    assert code(too_much) == "INSUFFICIENT_BALANCE" and too_much.json()["detail"]["available_amount"] == "500.00"

    wise.rows[0] = balance(1, "EUR", "10.00")
    assert code(send(world, quote)) == "INSUFFICIENT_BALANCE"
    world.db.get(WiseQuote, UUID(quote["quote_key"])).expires_at = datetime.utcnow() - timedelta(seconds=1)
    world.db.commit()
    assert code(send(world, quote)) == "SWEEP_QUOTE_EXPIRED" and wise.sent == []


def test_no_clear_answer_is_unknown_blocks_the_balance_and_is_retried_with_the_same_id(world, wise):
    wise.failures = [WiseError("timed out")]
    first = send(world, get_quote(world)).json()
    assert first["status"] == "unknown" and first["can_retry"] is True

    blocked = send(world, get_quote(world), key="key-2")
    assert blocked.status_code == 409 and code(blocked) == "SWEEP_ALREADY_IN_PROGRESS"
    assert blocked.json()["detail"]["sweep_status"] == "unknown"

    retried = root(world).post(f"{API}/sweeps/{first['sweep_id']}/retry").json()
    assert retried["status"] == "completed" and wise.sent[0] == wise.sent[1]
    assert code(root(world).post(f"{API}/sweeps/{first['sweep_id']}/retry")) == "SWEEP_NOT_RETRYABLE"


def test_a_refusal_fails_a_first_attempt_but_never_a_retry(world, wise):
    wise.failures = [WiseError("No money", status=422, definite=True)]
    refused = send(world, get_quote(world)).json()
    assert refused["status"] == "failed" and refused["failure_message"] == "No money" and refused["can_retry"] is False

    wise.failures = [WiseError("timed out"), WiseError("Quote used", status=422, definite=True)]
    unclear = send(world, get_quote(world), key="key-2").json()
    assert root(world).post(f"{API}/sweeps/{unclear['sweep_id']}/retry").json()["status"] == "unknown"


def test_after_the_window_a_person_records_what_wise_shows(world, wise):
    wise.failures = [WiseError("timed out")]
    sweep = send(world, get_quote(world)).json()
    row = world.db.get(WiseSweep, UUID(sweep["sweep_id"]))
    row.created_at = datetime.utcnow() - timedelta(hours=1)
    world.db.commit()

    assert code(root(world).post(f"{API}/sweeps/{sweep['sweep_id']}/retry")) == "SWEEP_NOT_RETRYABLE"
    done = root(world).post(f"{API}/sweeps/{sweep['sweep_id']}/reconcile",
                            json={"outcome": "completed", "note": "Seen in the Wise statement", "wise_movement_id": "555"}).json()
    assert done["status"] == "completed" and done["wise_movement_id"] == "555" and len(wise.sent) == 1
    again = root(world).post(f"{API}/sweeps/{sweep['sweep_id']}/reconcile", json={"outcome": "failed", "note": "changed my mind"})
    assert code(again) == "SWEEP_NOT_RECONCILABLE"


# ---------------------------------------------------------------- the HTTP client

class Session:
    def __init__(self, status=200, text="{}", error=None):
        self.status, self.text, self.error, self.calls = status, text, error, []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error:
            raise self.error
        return type("Response", (), {"status_code": self.status, "text": self.text, "headers": {}})()


def test_the_client_sends_the_token_in_a_header_and_reads_amounts_exactly():
    session = Session(text='{"id": 5, "state": "COMPLETED", "rate": 1.1000000001}')

    answer = WiseClient("tok", "https://wise.example/2026Q4/", session).convert(42, "q-1", "uuid-1")

    method, url, kwargs = session.calls[0]
    assert (method, url) == ("POST", "https://wise.example/2026Q4/profiles/42/balance-movements")
    assert kwargs["headers"]["X-idempotence-uuid"] == "uuid-1" and kwargs["headers"]["Authorization"] == "Bearer tok"
    assert answer["rate"] == Decimal("1.1000000001") and kwargs["allow_redirects"] is False


@pytest.mark.parametrize("status,definite", [(400, True), (403, True), (422, True), (408, False), (409, False), (429, False), (500, False), (302, False)])
def test_only_a_clear_refusal_is_called_definite(status, definite):
    with pytest.raises(WiseError) as caught:
        WiseClient("tok", "https://wise.example", Session(status=status, text='{"errors": [{"code": "x", "message": "No"}]}')).profiles()
    assert caught.value.definite is definite and caught.value.message == "No"


def test_a_timeout_is_not_definite():
    with pytest.raises(WiseError) as caught:
        WiseClient("tok", "https://wise.example", Session(error=requests.Timeout())).profiles()
    assert caught.value.definite is False


@pytest.mark.parametrize("mode,configured,expected", [
    ("sandbox", "", "https://api.wise-sandbox.com/2026Q4"),
    ("live", "", "https://api.wise.com/2026Q4"),
    ("sandbox", "https://api.wise-sandbox.com", "https://api.wise-sandbox.com/2026Q4"),          # a bare host answered 404 on every call
    ("sandbox", " https://api.wise-sandbox.com/ ", "https://api.wise-sandbox.com/2026Q4"),
    ("sandbox", "https://api.wise-sandbox.com/2026Q4/", "https://api.wise-sandbox.com/2026Q4"),
    ("sandbox", "https://wise.example/proxy", "https://wise.example/proxy"),
])
def test_the_address_always_carries_the_api_version(monkeypatch, mode, configured, expected):
    monkeypatch.setattr(wise_client.settings, "WISE_MODE", mode)
    monkeypatch.setattr(wise_client.settings, "WISE_API_BASE_URL", configured)

    assert wise_client.new_client().base_url == expected

