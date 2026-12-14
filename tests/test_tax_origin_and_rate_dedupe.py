"""Stripe Tax origin address (US needs a ZIP), state validation for India / the US, and exchange rates that are confirmed instead of repeated."""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app.core.config import settings
from app.models.payment_model import ExchangeRate
from app.services import currency_service, subdivisions, tax_engine
from tests.pay_support import TENANT_A, world  # noqa: F401
from tests.test_pay_stripe_tax import KEY, FakeStripe

API = "/currencies"


@pytest.fixture
def stripe(world, monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(tax_engine, "_session", fake)
    monkeypatch.setattr(settings, "STRIPE_TAX_SECRET_KEY", KEY)
    resp = world.as_user(world.people.root).put("/tax/provider-config", json={"provider": "stripe_tax", "mode": "test"})
    assert resp.status_code == 200, resp.text
    return fake


def try_tax(world, **extra):
    return world.as_user(world.people.root).post("/tax/provider-config/test", json={
        "country": "US", "state": "CA", "postal_code": "94105", "tax_class": "standard_product", "amount": "100.00", "currency": "USD", **extra})


# ---------------------------------------------------------------- state codes

@pytest.mark.parametrize("country,state,ok", [("IN", "KA", True), ("IN", "Karnataka", True), ("IN", "Karnātaka", True), ("IN", "OR", True),
                                              ("IN", "SO", False), ("IN", "Atlantis", False), ("US", "AK", True), ("US", "Alaska", True),
                                              ("US", "ZZ", False), ("GB", "anything", True), ("IN", None, True)])
def test_a_state_is_checked_for_india_and_the_us_only(country, state, ok):
    if ok:
        assert subdivisions.validate(country, state) == state
    else:
        with pytest.raises(ValueError):
            subdivisions.validate(country, state)


def test_a_state_that_does_not_exist_is_refused_where_it_is_saved(world):
    root = world.as_user(world.people.root)
    bad = root.put("/tax/provider-config", json={"registration_country": "IN", "registration_state": "SO"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "invalid_state"
    assert root.put("/tax/provider-config", json={"registration_country": "IN", "registration_state": "KA"}).status_code == 200

    profile = {"country": "IN", "state": "SO", "legal_name": "Asha Fitness"}
    refused = world.as_user(world.people.asha).put("/tax/merchant-profile", json=profile)
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "invalid_state"
    assert world.as_user(world.people.asha).put("/tax/merchant-profile", json={**profile, "state": "KA"}).status_code == 200


# ---------------------------------------------------------------- Stripe Tax origin

def test_a_us_origin_sends_its_zip_to_stripe(world, stripe):
    root = world.as_user(world.people.root)
    assert root.put("/tax/provider-config", json={"registration_country": "US", "registration_state": "AK", "registration_postal_code": "99501"}).status_code == 200

    result = try_tax(world)

    assert result.status_code == 200 and result.json()["ok"] is True, result.text
    sent = stripe.calls[-1][1]
    assert sent["ship_from_details[address][country]"] == "US"
    assert sent["ship_from_details[address][state]"] == "AK"
    assert sent["ship_from_details[address][postal_code]"] == "99501"


def test_a_us_origin_without_a_zip_says_so_instead_of_an_unexplained_failure(world, stripe):
    world.as_user(world.people.root).put("/tax/provider-config", json={"registration_country": "US", "registration_state": "AK"})

    result = try_tax(world).json()

    assert result["ok"] is False
    assert result["error"]["provider_error"] == "origin_postal_code_missing" and "postal_code" in result["error"]["provider_message"]
    assert stripe.calls == []                                   # nothing was sent to Stripe


def test_a_business_tax_profile_carries_its_zip_to_stripe(world, stripe):
    profile = world.as_user(world.people.asha).put("/tax/merchant-profile", json={"country": "US", "state": "AK", "postal_code": "99501"})
    assert profile.status_code == 200 and profile.json()["postal_code"] == "99501"

    result = try_tax(world, tenant_id=str(TENANT_A))

    assert result.json()["ok"] is True, result.text
    assert stripe.calls[-1][1]["ship_from_details[address][postal_code]"] == "99501"


def test_an_old_invalid_origin_state_is_named_when_a_tax_calculation_runs(world, stripe):
    from app.services import platform_settings
    from app.services.tax_config import KEY as SETTING

    stored = dict(platform_settings.get(SETTING, world.db) or {})
    stored.update({"registration_country": "IN", "registration_state": "SO"})              # saved before the check existed
    platform_settings.put(world.db, SETTING, stored, "test")
    world.db.commit()

    result = try_tax(world, country="IN", state="KA", postal_code="560001", currency="INR").json()

    assert result["ok"] is False and result["error"]["provider_error"] == "origin_state_invalid" and "SO" in result["error"]["provider_message"]


# ---------------------------------------------------------------- rates

def history(world, quote):
    return world.as_user(world.people.root).get(f"{API}/rates/history", params={"quote": quote}).json()


def test_an_unchanged_rate_is_confirmed_not_added_again(world, monkeypatch):
    monkeypatch.setattr(currency_service, "fetch_provider_rates", lambda base, quotes: {"USD": Decimal("0.0121"), "EUR": Decimal("0.0112")})
    root = world.as_user(world.people.root)

    first = root.post(f"{API}/rates/refresh").json()
    assert "USD" in first["updated"]
    rows_after_first = world.db.query(ExchangeRate).count()

    for _ in range(3):                                                           # the 10-minute job runs again and again
        again = root.post(f"{API}/rates/refresh").json()
        assert again["updated"] == [] and set(again["unchanged"]) == {"USD", "EUR"}
    assert world.db.query(ExchangeRate).count() == rows_after_first             # no new history rows

    world.db.expire_all()
    row = currency_service.latest_rate_row(world.db, "USD")
    assert row.checked_at is not None and row.checked_at > row.created_at

    monkeypatch.setattr(currency_service, "fetch_provider_rates", lambda base, quotes: {"USD": Decimal("0.0130"), "EUR": Decimal("0.0112")})
    changed = root.post(f"{API}/rates/refresh").json()
    assert changed["updated"] == ["USD"] and changed["unchanged"] == ["EUR"]
    assert world.db.query(ExchangeRate).count() == rows_after_first + 1
    assert history(world, "USD")["items"][0]["rate"] == "0.0130000000"


def test_a_confirmed_rate_is_not_stale(world, monkeypatch):
    """The age check uses the last confirmation, so a rate that never changes does not expire."""
    monkeypatch.setattr(currency_service, "fetch_provider_rates", lambda base, quotes: {"USD": Decimal("0.0121")})
    root = world.as_user(world.people.root)
    root.post(f"{API}/rates/refresh")
    old = datetime.utcnow() - timedelta(hours=100)
    world.db.query(ExchangeRate).filter_by(quote_currency="USD").update({"created_at": old})
    world.db.commit()

    root.post(f"{API}/rates/refresh")                                           # confirms the unchanged rate just now

    world.db.expire_all()
    rate, _ = currency_service.rate_between(world.db, "INR", "USD", enforce_age=True)
    assert rate == Decimal("0.0121000000")
