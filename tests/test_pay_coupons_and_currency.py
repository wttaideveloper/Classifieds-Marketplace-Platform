"""Coupons / promo codes at checkout, and the currency admin endpoints (base currency, rate provider, per-business currencies)."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from uuid import UUID

from app.models.commerce_config_model import CouponRedemption
from app.models.enterprise_model import Enterprise
from app.models.payment_model import Currency, Payment
from app.services import currency_service, payment_payables
from tests.pay_support import TENANT_A, TENANT_B, cart_order, event_order, india_gst, pay, world  # noqa: F401


def make_coupon(w, user=None, **body):
    data = {"code": "SAVE10", "discount_type": "percent", "value": "10", **body}
    resp = w.as_user(user or w.people.root).post("/coupons", json=data)
    assert resp.status_code == 201, resp.text
    return resp.json()


def quote(w, user, order, **extra):
    body = {"purchase_type": "cart_order", "purchase_id": str(order.id), "billing": {"country": "IN", "state": "Karnataka"}, **extra}
    return w.as_user(user).post("/payments/quote", json=body)


def code_of(resp):
    return resp.json()["detail"]["code"]


# ---------------------------------------------------------------- applying a coupon

def test_a_percent_coupon_comes_off_before_tax_in_the_quote_and_the_payment(world):
    w = world
    india_gst(w)
    make_coupon(w)
    order = cart_order(w, w.people.priya, total="1000")

    q = quote(w, w.people.priya, order, coupon_code="save10")                 # any case
    assert q.status_code == 200, q.text
    body = q.json()
    assert D(body["discount_amount"]) == D("100") and D(body["charge_subtotal"]) == D("900") and body["coupon"]["code"] == "SAVE10"
    assert D(body["charge_tax"]) == D("900") * D("0.18") and D(body["charge_total"]) == D("1062")         # tax on what is left
    plain = quote(w, w.people.priya, order).json()
    assert D(plain["charge_total"]) == D("1180") and plain["coupon"] is None

    paid = pay(w, w.people.priya, order, coupon_code="SAVE10")
    assert paid.status_code == 200 and paid.json()["status"] == "succeeded", paid.text
    assert paid.json()["coupon"]["code"] == "SAVE10" and D(paid.json()["charge_total"]) == D("1062")
    row = w.db.query(CouponRedemption).one()
    assert row.status == "redeemed" and row.redeemed_at is not None and D(str(row.discount_amount)) == D("100")


def test_a_fixed_coupon_in_another_currency_is_converted_and_capped(world):
    w = world
    make_coupon(w, code="FLAT5USD", discount_type="fixed", value="5", currency="USD")       # 1 INR = 0.012 USD -> 5 USD = 416.67 INR
    make_coupon(w, code="HALF", value="50", max_discount="200", currency="INR")
    order = cart_order(w, w.people.priya, total="1000")

    flat = quote(w, w.people.priya, order, coupon_code="FLAT5USD").json()
    capped = quote(w, w.people.priya, order, coupon_code="HALF").json()

    assert D(flat["discount_amount"]).quantize(D("0.01")) == D("416.67")
    assert D(capped["discount_amount"]) == D("200") and D(capped["charge_total"]) == D("800")


def test_a_coupon_that_cannot_be_used_says_why(world):
    w = world
    now = datetime.utcnow()
    make_coupon(w, code="OLD", ends_at=(now - timedelta(days=1)).isoformat(), starts_at=(now - timedelta(days=9)).isoformat())
    make_coupon(w, code="SOON", starts_at=(now + timedelta(days=2)).isoformat())
    make_coupon(w, code="EVENTS", modules=["event"])
    make_coupon(w, code="BELAONLY", scope="enterprise", tenant_id=str(TENANT_B))
    make_coupon(w, code="BIGORDER", min_order_amount="5000", currency="INR")
    make_coupon(w, code="FREE", value="100")
    order = cart_order(w, w.people.priya, total="1000")

    for code, expected in (("NOPE", "COUPON_NOT_FOUND"), ("OLD", "COUPON_EXPIRED"), ("SOON", "COUPON_NOT_STARTED"), ("EVENTS", "COUPON_NOT_APPLICABLE"),
                           ("BELAONLY", "COUPON_NOT_APPLICABLE"), ("BIGORDER", "COUPON_MIN_ORDER"), ("FREE", "COUPON_FULL_DISCOUNT")):
        resp = quote(w, w.people.priya, order, coupon_code=code)
        assert resp.status_code == 422 and code_of(resp) == expected, (code, resp.text)
    event = event_order(w, w.people.priya, amount="2000")
    resp = w.as_user(w.people.priya).post("/payments/quote", json={"purchase_type": "event_order", "purchase_id": str(event.id), "coupon_code": "EVENTS",
                                                                     "billing": {"country": "IN", "state": "Karnataka"}})
    assert resp.status_code == 200 and D(resp.json()["discount_amount"]) == D("200")


def test_the_last_use_goes_to_one_customer_and_comes_back_if_that_payment_fails(world):
    w = world
    make_coupon(w, code="ONCE", usage_limit=1)
    first = cart_order(w, w.people.priya, total="1000")
    second = cart_order(w, w.people.ravi, total="1000")

    held = w.as_user(w.people.priya).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(first.id), "coupon_code": "ONCE",
                                                              "billing": {"country": "IN", "state": "Karnataka"}})
    assert held.status_code == 201
    blocked = w.as_user(w.people.ravi).post("/payments", json={"purchase_type": "cart_order", "purchase_id": str(second.id), "coupon_code": "ONCE",
                                                                "billing": {"country": "IN", "state": "Karnataka"}})
    assert blocked.status_code == 422 and code_of(blocked) == "COUPON_LIMIT_REACHED"           # reserved by the open payment
    failed = w.as_user(w.people.priya).post(f"/payments/{held.json()['payment']['id']}/verify", json={"test_token": "tok_fail"})
    assert failed.json()["status"] == "failed"
    again = pay(w, w.people.ravi, second, coupon_code="ONCE")
    assert again.json()["status"] == "succeeded"                                                # the failed payment's reservation no longer counts
    third = cart_order(w, w.people.priya, total="1000")
    assert code_of(quote(w, w.people.priya, third, coupon_code="ONCE")) == "COUPON_LIMIT_REACHED"


def test_per_customer_limit_and_a_full_refund_gives_the_use_back(world):
    w = world
    coupon = make_coupon(w, code="ONEEACH", per_customer_limit=1)
    pay(w, w.people.priya, cart_order(w, w.people.priya, total="500"), coupon_code="ONEEACH")
    again = cart_order(w, w.people.priya, total="500")
    assert code_of(quote(w, w.people.priya, again, coupon_code="ONEEACH")) == "COUPON_CUSTOMER_LIMIT"
    assert quote(w, w.people.ravi, cart_order(w, w.people.ravi, total="500"), coupon_code="ONEEACH").status_code == 200
    assert w.as_user(w.people.root).get(f"/coupons/{coupon['id']}").json()["times_redeemed"] == 1

    payment = w.db.query(Payment).filter(Payment.status == "succeeded").one()
    payment_payables.on_refunded(w.db, payment, True)
    w.db.commit()

    assert w.db.query(CouponRedemption).one().status == "released"
    assert quote(w, w.people.priya, again, coupon_code="ONEEACH").status_code == 200


def test_a_retry_keeps_the_coupon(world):
    w = world
    make_coupon(w)
    order = cart_order(w, w.people.priya, total="1000")
    failed = pay(w, w.people.priya, order, token="tok_fail", coupon_code="SAVE10")
    retried = w.as_user(w.people.priya).post(f"/payments/{failed.json()['id']}/retry", json={})
    assert retried.status_code in (200, 201), retried.text
    assert retried.json()["payment"]["coupon"]["code"] == "SAVE10" and D(retried.json()["payment"]["charge_total"]) == D("900")


# ---------------------------------------------------------------- managing coupons

def test_who_manages_which_coupons(world):
    w = world
    platform = make_coupon(w, code="PLATFORM5", value="5")
    mine = make_coupon(w, w.people.asha, code="CALM20", value="20", scope="platform")          # an Enterprise Admin's coupon is always their business's
    assert mine["scope"] == "enterprise" and mine["tenant_id"] == str(TENANT_A) and mine["state"] == "active"

    assert [c["code"] for c in w.as_user(w.people.asha).get("/coupons").json()["items"]] == ["CALM20"]
    assert {c["code"] for c in w.as_user(w.people.root).get("/coupons").json()["items"]} == {"CALM20", "PLATFORM5"}
    assert w.as_user(w.people.bela).get(f"/coupons/{mine['id']}").status_code == 404
    assert w.as_user(w.people.asha).get(f"/coupons/{platform['id']}").status_code == 404
    assert w.as_user(w.people.priya).get("/coupons").status_code == 403
    assert w.as_user(w.people.root).post("/coupons", json={"code": "calm20", "discount_type": "percent", "value": "1"}).json()["detail"]["code"] == "DUPLICATE_CODE"
    assert w.as_user(w.people.root).post("/coupons", json={"code": "BAD", "discount_type": "percent", "value": "150"}).status_code == 422
    assert w.as_user(w.people.root).post("/coupons", json={"code": "NOCUR", "discount_type": "fixed", "value": "50"}).status_code == 422

    changed = w.as_user(w.people.asha).patch(f"/coupons/{mine['id']}", json={"value": "25", "is_active": False})
    assert changed.json()["value"] == "25.0000" and changed.json()["state"] == "inactive"
    assert code_of(quote(w, w.people.priya, cart_order(w, w.people.priya), coupon_code="CALM20")) == "COUPON_NOT_FOUND"
    assert w.as_user(w.people.asha).delete(f"/coupons/{mine['id']}").status_code == 200
    assert w.as_user(w.people.asha).get("/coupons").json()["items"] == []


def test_the_code_of_a_used_coupon_cannot_change_and_redemptions_are_listed(world):
    w = world
    coupon = make_coupon(w)
    pay(w, w.people.priya, cart_order(w, w.people.priya, total="1000"), coupon_code="SAVE10")

    renamed = w.as_user(w.people.root).patch(f"/coupons/{coupon['id']}", json={"code": "SAVE11"})
    used = w.as_user(w.people.root).get(f"/coupons/{coupon['id']}/redemptions").json()

    assert renamed.status_code == 409 and code_of(renamed) == "COUPON_IN_USE"
    assert used["total"] == 1 and used["items"][0]["status"] == "redeemed" and D(used["items"][0]["charge_discount"]) == D("100")


# ---------------------------------------------------------------- currency admin

def test_the_super_admin_changes_the_base_currency_for_new_payments_only(world, monkeypatch):
    w = world
    old_payment = pay(w, w.people.priya, cart_order(w, w.people.priya, total="1000")).json()
    monkeypatch.setattr(currency_service, "fetch_provider_rates", lambda base, quotes: (_ for _ in ()).throw(RuntimeError("offline")))

    assert w.as_user(w.people.asha).put("/currencies/base", json={"code": "USD"}).status_code == 403
    changed = w.as_user(w.people.root).put("/currencies/base", json={"code": "USD"})

    assert changed.status_code == 200, changed.text
    assert changed.json()["base_currency"] == "USD" and changed.json()["previous_base_currency"] == "INR" and changed.json()["method"] == "derived"
    assert w.as_user(None).get("/currencies/base").json()["base_currency"] == "USD"
    rate, _ = currency_service.rate_between(w.db, "USD", "INR")
    assert abs(rate - D(1) / D("0.012")) < D("0.01")                                             # the same cross rate, now against USD
    assert w.db.get(Payment, UUID(old_payment["id"])).base_currency == "INR"                     # a past payment keeps its base
    newer = pay(w, w.people.priya, cart_order(w, w.people.priya, total="1000")).json()
    assert newer["base_currency"] == "USD" and D(newer["base_total"]) == D("12.00")
    same = w.as_user(w.people.root).put("/currencies/base", json={"code": "USD"}).json()
    assert same["changed"] is False


def test_the_base_currency_does_not_change_without_rates(world, monkeypatch):
    w = world
    w.db.add(Currency(code="AUD", name="Australian Dollar", decimals=2, is_active=True, sort_order=9))       # no rate yet
    w.db.commit()
    monkeypatch.setattr(currency_service, "fetch_provider_rates", lambda base, quotes: (_ for _ in ()).throw(RuntimeError("offline")))

    refused = w.as_user(w.people.root).put("/currencies/base", json={"code": "USD"})

    assert refused.status_code == 503 and code_of(refused) == "RATES_UNAVAILABLE" and refused.json()["detail"]["missing"] == ["AUD"]
    assert w.as_user(None).get("/currencies/base").json()["base_currency"] == "INR"


def test_the_rate_provider_and_refresh_frequency_are_configurable(world):
    w = world
    root = w.as_user(w.people.root)
    start = root.get("/currencies/rate-provider").json()
    assert start["provider"] == "frankfurter" and start["source"] == "server settings"

    saved = root.put("/currencies/rate-provider", json={"provider": "manual", "refresh_minutes": 60, "max_age_hours": 24}).json()

    assert saved == {**saved, "provider": "manual", "refresh_minutes": 60, "max_age_hours": 24, "source": "database"}
    assert root.post("/currencies/rates/refresh").json()["detail"]["code"] == "MANUAL_RATES"
    assert currency_service.refresh_rates(w.db, scheduled=True)["provider"] == "manual"                   # the scheduled job skips it
    assert root.put("/currencies/rate-provider", json={"provider": "magic"}).json()["detail"]["code"] == "INVALID_PROVIDER"
    assert root.put("/currencies/rate-provider", json={"refresh_minutes": 1}).status_code == 422
    assert w.as_user(w.people.asha).get("/currencies/rate-provider").status_code == 403


def test_a_business_limits_the_currencies_its_customers_pay_in(world):
    w = world
    calm = w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_A).one()
    asha = w.as_user(w.people.asha)
    start = asha.get(f"/currencies/enterprises/{calm.id}").json()
    assert start["allowed_currencies"] is None and start["settlement_currency"] == "INR"

    saved = asha.put(f"/currencies/enterprises/{calm.id}", json={"allowed_currencies": ["inr", "USD"], "settlement_currency": "USD"}).json()

    assert saved["allowed_currencies"] == ["INR", "USD"] and saved["settlement_currency"] == "USD"
    order = cart_order(w, w.people.priya, total="1000")
    euro = quote(w, w.people.priya, order, currency="EUR")
    assert euro.status_code == 422 and code_of(euro) == "CURRENCY_NOT_ALLOWED" and euro.json()["detail"]["allowed_currencies"] == ["INR", "USD"]
    assert quote(w, w.people.priya, order, currency="USD").status_code == 200
    assert w.as_user(w.people.asha).get("/settlements/config").json()["currency"] == "USD"                # one setting, two endpoints
    assert w.as_user(w.people.bela).get(f"/currencies/enterprises/{calm.id}").status_code == 404
    assert w.as_user(w.people.root).put(f"/currencies/enterprises/{calm.id}", json={"allowed_currencies": []}).json()["allowed_currencies"] is None
    assert quote(w, w.people.priya, order, currency="EUR").status_code == 200
    assert w.as_user(w.people.asha).put(f"/currencies/enterprises/{calm.id}", json={"allowed_currencies": ["XYZ"]}).status_code in (404, 422)      # unknown currency
