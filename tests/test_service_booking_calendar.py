"""The service appointment calendar feed (Enterprise Admin and Provider): complete for a date range, overlap, timezone, filters, stable order."""
from datetime import datetime, timedelta, timezone as tzmod
from zoneinfo import ZoneInfo

from tests.test_service_bookings import API, book, booking_row, day_of, w  # noqa: F401

IST = ZoneInfo("Asia/Kolkata")


def cal(w, user, **params):
    url = f"/api/v1/enterprises/{w.ent.id}/service-bookings/calendar"
    return w.as_user(user).get(url, params=params)


def test_the_calendar_returns_every_overlapping_appointment_in_order(w):
    service = w.make_service(max_participants=5, provider=False)
    day = day_of(3)
    made = [book(w, u, service, hour=h).json() for u, h in ((w.people.priya, 10), (w.people.ravi, 10), (w.people.priya, 9))]
    late = book(w, w.people.ravi, service, hour=11, offset=4).json()
    cancelled = book(w, w.people.ravi, service, hour=11).json()
    w.as_user(w.people.ravi).post(f"{API}/{cancelled['id']}/cancel", json={})
    overnight = booking_row(w, late["id"])                              # 23:30 on `day` to 00:30 the next day, IST: overlaps both days
    overnight.starts_at = datetime.combine(day, datetime.min.time(), tzinfo=IST).replace(hour=23, minute=30).astimezone(tzmod.utc).replace(tzinfo=None)
    overnight.ends_at = overnight.starts_at + timedelta(hours=1)
    w.db.commit()

    body = cal(w, w.people.admin, date_from=day.isoformat(), date_to=day.isoformat(), timezone="Asia/Kolkata").json()

    ids = [i["id"] for i in body["items"]]
    assert body["total"] == len(ids) == 4 and cancelled["id"] not in ids
    starts = [i["starts_at"] for i in body["items"]]
    assert starts == sorted(starts) and ids[1:3] == sorted([made[0]["id"], made[1]["id"]])      # same start: ordered by id, stable
    first = body["items"][0]
    assert first["module"] == "service" and first["title"] == "Kids Fitness Program" and first["customer_name"] and first["starts_at"].endswith("+05:30")
    assert first["detail_path"] == f"/api/v1/service-bookings/{first['id']}" and first["reference"].startswith("SB-")
    next_day = cal(w, w.people.admin, date_from=(day + timedelta(days=1)).isoformat(), date_to=(day + timedelta(days=1)).isoformat()).json()
    assert [i["id"] for i in next_day["items"]] == [late["id"]]                                  # the overnight one appears on both days
    with_cancelled = cal(w, w.people.admin, date_from=day.isoformat(), date_to=day.isoformat(), include_cancelled="true").json()
    assert cancelled["id"] in [i["id"] for i in with_cancelled["items"]]
    assert [i["id"] for i in cal(w, w.people.admin, date_from=day.isoformat(), date_to=day.isoformat(), status="cancelled").json()["items"]] == [cancelled["id"]]


def test_the_timezone_decides_which_day_an_appointment_falls_on(w):
    service = w.make_service(provider=False)
    b = book(w, w.people.priya, service, hour=9).json()                 # 09:00 IST = 03:30 UTC on the same day
    day = day_of(3)

    in_utc = cal(w, w.people.admin, date_from=day.isoformat(), date_to=day.isoformat(), timezone="UTC").json()
    in_la = cal(w, w.people.admin, date_from=(day - timedelta(days=1)).isoformat(), date_to=(day - timedelta(days=1)).isoformat(), timezone="America/Los_Angeles").json()

    assert [i["id"] for i in in_utc["items"]] == [b["id"]] and in_utc["items"][0]["starts_at"].endswith("+00:00")
    assert [i["id"] for i in in_la["items"]] == [b["id"]]                                       # still the previous evening in Los Angeles


def test_filters_scope_and_limits(w):
    coached = w.make_service()                                          # Coach Alex
    other = w.make_service("Other", provider=False)
    mine = book(w, w.people.priya, coached, hour=10).json()
    theirs = book(w, w.people.ravi, other, hour=10).json()
    day = day_of(3).isoformat()

    assert [i["id"] for i in cal(w, w.people.admin, date_from=day, date_to=day, provider_id=w.people.coach["id"]).json()["items"]] == [mine["id"]]
    assert [i["id"] for i in cal(w, w.people.admin, date_from=day, date_to=day, service_id=str(other.id)).json()["items"]] == [theirs["id"]]
    assigned = w.as_user(w.people.coach).get(f"{API}/assigned/calendar", params={"date_from": day, "date_to": day}).json()
    assert [i["id"] for i in assigned["items"]] == [mine["id"]] and assigned["items"][0]["allowed_statuses"] == []
    assert [i["id"] for i in cal(w, w.people.coach, date_from=day, date_to=day).json()["items"]] == [mine["id"]]          # a Provider sees only their own
    assert cal(w, w.people.other_admin, date_from=day, date_to=day).status_code == 404
    assert w.as_user(w.people.admin).get(f"{API}/assigned/calendar", params={"date_from": day, "date_to": day}).json()["detail"]["code"] == "PROVIDER_ONLY"
    too_long = cal(w, w.people.admin, date_from=day, date_to=(day_of(3) + timedelta(days=62)).isoformat())
    assert too_long.status_code == 422 and too_long.json()["detail"]["code"] == "RANGE_TOO_LONG"
    assert cal(w, w.people.admin, date_from=day, date_to=day, timezone="Mars/Olympus").json()["detail"]["code"] == "INVALID_TIMEZONE"
    assert cal(w, w.people.admin, date_from=day, date_to=day_of(2).isoformat()).json()["detail"]["code"] == "INVALID_RANGE"
