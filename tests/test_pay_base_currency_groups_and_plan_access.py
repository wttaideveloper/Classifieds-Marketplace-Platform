"""Reports never add up base amounts stored in different currencies; a business lists only its own plans; the tax settings never show the key."""
from decimal import Decimal
from uuid import UUID

from app.core.config import settings
from app.models.payment_model import Payment
from app.services import platform_settings
from tests.pay_support import TENANT_A, TENANT_B, world  # noqa: F401
from tests.test_pay_reports_finance import REPORTS, setup_sales


def sales_with_one_stored_in_usd(world):
    """setup_sales, with business B's INR 590 sale (INR 90 tax) kept as if it was taken while the base currency was USD."""
    a, b, c = setup_sales(world)
    old = world.db.get(Payment, UUID(c["id"]))
    old.base_currency, old.base_rate, old.base_total = "USD", Decimal("0.012"), Decimal("7.08")
    world.db.commit()


def get(world, path, user=None, **params):
    response = world.as_user(user or world.people.root).get(path, params=params)
    assert response.status_code == 200, response.text
    return response


def test_the_payment_report_groups_by_the_stored_base_currency(world):
    sales_with_one_stored_in_usd(world)

    report = get(world, f"{REPORTS}/payments").json()

    assert report["mixed_base_currencies"] is True and report["base_currency"] is None
    assert (report["totals"]["base_collected"], report["totals"]["base_refunded"], report["totals"]["base_tax"]) == (None, None, None)
    assert report["totals"]["paid"] == 3
    assert report["totals_by_base_currency"] == [
        {"base_currency": "INR", "paid": 2, "base_collected": "3540.00", "base_refunded": "590.00", "base_tax": "540.00"},
        {"base_currency": "USD", "paid": 1, "base_collected": "7.08", "base_refunded": "0.00", "base_tax": "1.08"},
    ]
    assert sorted((r["base_currency"], r["base_total"]) for r in report["rows"]) == [("INR", "1180.00"), ("INR", "2360.00"), ("USD", "7.08")]


def test_one_business_with_one_base_currency_still_gets_combined_totals(world):
    sales_with_one_stored_in_usd(world)

    mine = get(world, f"{REPORTS}/payments", world.people.asha).json()

    assert mine["mixed_base_currencies"] is False and mine["base_currency"] == "INR" and mine["totals"]["base_collected"] == "3540.00"


def test_changing_the_platform_currency_does_not_relabel_old_totals(world, monkeypatch):
    setup_sales(world)
    monkeypatch.setattr(settings, "PAYMENT_BASE_CURRENCY", "USD")
    platform_settings.forget()

    for path in ("payments", "refunds", "currency", "overview"):
        assert get(world, f"{REPORTS}/{path}").json()["base_currency"] == "INR", path
    assert get(world, f"{REPORTS}/payments").json()["totals"]["base_collected"] == "4130.00"
    assert get(world, "/tax/reports").json()["base_currency"] == "INR"


def test_the_currency_report_names_the_base_currency_of_every_row(world):
    sales_with_one_stored_in_usd(world)

    report = get(world, f"{REPORTS}/currency").json()

    assert [(r["currency"], r["base_currency"], r["base_total"]) for r in report["rows"]] == [
        ("INR", "INR", "1180.00"), ("INR", "USD", "7.08"), ("USD", "INR", "2360.00")]
    assert report["totals"] == {"payments": 3, "base_total": None}
    assert report["totals_by_base_currency"] == [{"base_currency": "INR", "payments": 2, "base_total": "3540.00"},
                                                 {"base_currency": "USD", "payments": 1, "base_total": "7.08"}]
    lines = get(world, f"{REPORTS}/currency", format="csv").text.strip().splitlines()
    assert lines[0] == "currency,payments,charge_total,tax,refunded,base_currency,base_total,rate_min,rate_max" and len(lines) == 4


def test_refunds_tax_and_the_overview_follow_the_same_rule(world):
    sales_with_one_stored_in_usd(world)

    refunds = get(world, f"{REPORTS}/refunds").json()
    assert refunds["base_currency"] == "INR" and refunds["totals"]["base_refunded"] == "590.00"       # the only refund is an INR-base one
    assert refunds["rows"][0]["base_currency"] == "INR"
    assert "base_currency,base_amount" in get(world, f"{REPORTS}/refunds", format="csv").text.splitlines()[0]

    tax = get(world, "/tax/reports").json()
    assert tax["mixed_base_currencies"] is True and tax["total_tax_base"] is None
    assert tax["totals_by_base_currency"] == [{"base_currency": "INR", "total_tax_base": "450.00"}, {"base_currency": "USD", "total_tax_base": "1.08"}]
    assert {r["base_currency"] for r in tax["rows"]} == {"INR", "USD"}
    assert "base_currency,tax_amount_base" in get(world, "/tax/reports", format="csv").text.splitlines()[0]

    overview = get(world, f"{REPORTS}/overview").json()
    assert overview["mixed_base_currencies"] is True and overview["base_currency"] is None
    assert overview["payments"]["base_collected"] is None and overview["refunds"]["base_refunded"] is None
    assert overview["tax"]["base_net"] is None and overview["settlements"]["awaiting_settlement"]["base_amount"] is None
    inr, usd = overview["totals_by_base_currency"]
    assert (inr["base_currency"], inr["collected"], inr["refunded"], inr["net"], inr["tax_net"]) == ("INR", "3540.00", "590.00", "2950.00", "450.00")
    assert (usd["base_currency"], usd["collected"], usd["tax_collected"], usd["awaiting_settlement"]) == ("USD", "7.08", "1.08", "7.08")


def test_an_enterprise_lists_only_its_own_plans(world):
    plan = world.as_user(world.people.asha).post("/billing/plans", json={"tenant_id": str(TENANT_A), "name": "Monthly coaching", "kind": "service",
                                                                         "item_reference": "coaching", "amount": "100", "currency": "INR", "interval": "month"})
    assert plan.status_code == 201, plan.text
    mine = {"tenant_id": str(TENANT_A), "offset": 0, "limit": 50}

    assert get(world, "/billing/plans", world.people.asha, **mine).json()["total"] == 1
    assert world.as_user(world.people.bela).get("/billing/plans", params=mine).status_code == 403
    assert get(world, "/billing/plans", world.people.priya, **mine).json()["total"] == 1              # a customer needs them to subscribe
    assert get(world, "/billing/plans", **mine).json()["total"] == 1
    assert get(world, "/billing/plans", world.people.bela, tenant_id=str(TENANT_B)).json()["total"] == 0

    bad = world.as_user(world.people.asha).get("/billing/plans", params={"tenant_id": "undefined", "offset": 0, "limit": 50})
    assert bad.status_code == 422 and bad.json()["detail"][0]["loc"] == ["query", "tenant_id"]


def test_a_plan_takes_its_business_from_the_session(world):
    body = {"name": "Monthly coaching", "kind": "service", "item_reference": "coaching", "amount": "100", "currency": "INR", "interval": "month"}
    own = world.as_user(world.people.asha).post("/billing/plans", json=body)
    assert own.status_code == 201, own.text
    assert own.json()["tenant_id"] == str(TENANT_A)                                      # derived server-side

    explicit = world.as_user(world.people.asha).post("/billing/plans", json={**body, "tenant_id": str(TENANT_A)})
    assert explicit.status_code == 201 and explicit.json()["tenant_id"] == str(TENANT_A)   # still accepted when it matches

    other = world.as_user(world.people.asha).post("/billing/plans", json={**body, "tenant_id": str(TENANT_B)})
    assert other.status_code == 403                                                      # never another business

    admin = world.as_user(world.people.root).post("/billing/plans", json=body)
    assert admin.status_code == 422 and "tenant_id" in admin.text                          # a Super Admin must name the business
    admin = world.as_user(world.people.root).post("/billing/plans", json={**body, "tenant_id": str(TENANT_B)})
    assert admin.status_code == 201 and admin.json()["tenant_id"] == str(TENANT_B)


def test_the_tax_settings_are_for_the_super_admin_and_never_show_the_key(world, monkeypatch):
    key = "sk_test_" + "NotARealKey1234567890"
    monkeypatch.setattr(settings, "STRIPE_TAX_SECRET_KEY", "")
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", key)

    response = get(world, "/tax/provider-config")

    assert response.json()["stripe_key_set"] is True and response.json()["stripe_key_mode"] == "test"
    assert key not in response.text and "NotARealKey" not in response.text
    assert world.as_user(world.people.asha).get("/tax/provider-config").status_code == 403
    assert world.as_user(None).get("/tax/provider-config").status_code == 401
