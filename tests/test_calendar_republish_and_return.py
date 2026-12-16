"""Republishing brings a removed calendar entry back (Google keeps deleted events as `cancelled` under the same id), reconnecting rewrites entries, and
the OAuth callback returns to the right frontend page, including an allowlisted other environment."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from app.core.config import settings
from app.models.calendar_sync_model import CalendarSyncItem
from app.models.event_model import Event
from app.services import calendar_sync, scheduling_sync
from app.services.calendar_providers import GoogleCalendar, OutlookCalendar
from tests.test_calendar_sync_and_invites import SYNC, cal, connect, entry, w  # noqa: F401


class Google:
    """Stateful Google Calendar events API: a deleted event stays, `cancelled`, under its id; inserting that id again is refused."""

    def __init__(self):
        self.events = {}

    def request(self, method, url, json=None, **kwargs):
        event_id = url.split("/events/")[1] if "/events/" in url else None
        if method == "POST":
            if json["id"] in self.events:
                return self._reply(409, {"error": {"message": "The requested identifier already exists."}})
            self.events[json["id"]] = {"status": "confirmed", **json}
            return self._reply(200, self.events[json["id"]])
        found = self.events.get(event_id)
        if found is None:
            return self._reply(404, {"error": {"message": "Not Found"}})
        if method == "DELETE":
            if found["status"] == "cancelled":
                return self._reply(410, None)
            found["status"] = "cancelled"
            return self._reply(204, None)
        if method == "PATCH":
            found.update(json)
        return self._reply(200, found)

    @staticmethod
    def _reply(status, body):
        return SimpleNamespace(status_code=status, content=json.dumps(body).encode() if body is not None else b"", json=lambda: body)

    def visible(self):
        return [e["summary"] for e in self.events.values() if e["status"] != "cancelled"]


@pytest.fixture
def google(cal, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "GOOGLE_CALENDAR_CLIENT_ID", "cid")
    monkeypatch.setattr(settings, "GOOGLE_CALENDAR_CLIENT_SECRET", "secret")
    connect(cal)
    fake = Google()
    monkeypatch.setattr(calendar_sync, "get_provider", lambda key: GoogleCalendar(session=fake))
    return fake


def published_event(c) -> Event:
    start = datetime.utcnow().replace(microsecond=0) + timedelta(days=5)
    event = Event(tenant_id=c.tenant, enterprise_id=c.ent.id, title="Wellness Week", description="", category="x", start_date=start,
                  end_date=start + timedelta(hours=2), time_zone="UTC", delivery_mode="in_person", pricing_type="free", ticket_types=[], status="published",
                  organiser_name="Calm Clinic")
    c.db.add(event)
    c.db.commit()
    scheduling_sync._event(c.db, event.id)
    return event


def change(c, event, **fields):
    for key, value in fields.items():
        setattr(event, key, value)
    c.db.commit()
    scheduling_sync._event(c.db, event.id)


def item(c) -> CalendarSyncItem:
    c.db.expire_all()
    return c.db.query(CalendarSyncItem).one()


def test_an_edited_and_republished_event_reappears(cal, google):  # noqa: F811
    event = published_event(cal)
    external_id = item(cal).external_id
    change(cal, event, status="draft")
    assert google.visible() == [] and item(cal).status == "removed"

    change(cal, event, title="Wellness Week (new dates)", status="published")

    assert google.visible() == ["Wellness Week (new dates)"]
    assert item(cal).status == "synced" and item(cal).external_id == external_id and len(google.events) == 1      # restored, not duplicated


def test_republishing_without_any_edit_also_restores(cal, google):  # noqa: F811
    event = published_event(cal)
    for status in ("draft", "published", "draft", "published"):
        change(cal, event, status=status)

    assert google.visible() == ["Wellness Week"] and len(google.events) == 1


def test_retry_repairs_an_entry_left_hidden_by_the_old_behaviour(cal, google):  # noqa: F811
    """The state reported on staging: the item says synced, Google holds the event as cancelled."""
    published_event(cal)
    next(iter(google.events.values()))["status"] = "cancelled"

    fixed = cal.as_user(cal.people.admin).post(f"{SYNC}/items/{item(cal).id}/retry").json()

    assert fixed["item"]["status"] == "synced" and google.visible() == ["Wellness Week"]


def test_an_event_the_merchant_deleted_in_google_is_flagged_not_brought_back(cal, google):  # noqa: F811
    event = published_event(cal)
    next(iter(google.events.values()))["status"] = "cancelled"                 # deleted by the merchant in Google

    change(cal, event, title="Renamed")

    assert google.visible() == [] and item(cal).status == "missing_externally"


def test_a_failed_restore_is_still_a_restore_on_the_next_attempt(cal, google, monkeypatch):  # noqa: F811
    event = published_event(cal)
    change(cal, event, status="draft")
    real = google.request
    monkeypatch.setattr(google, "request", lambda method, url, **kw: Google._reply(503, {}))
    change(cal, event, status="published")
    assert item(cal).status == "failed"

    monkeypatch.setattr(google, "request", real)
    scheduling_sync._event(cal.db, event.id)

    assert item(cal).status == "synced" and google.visible() == ["Wellness Week"]


def test_after_reconnecting_a_resync_writes_the_entries_again_without_duplicates(cal, google, monkeypatch):  # noqa: F811
    published_event(cal)
    for account in (google, Google()):                                          # the same account, then a different (empty) one
        monkeypatch.setattr(calendar_sync, "get_provider", lambda key: cal.fake)
        cal.as_user(cal.people.admin).delete(f"{SYNC}/connection")
        connect(cal)
        monkeypatch.setattr(calendar_sync, "get_provider", lambda key, a=account: GoogleCalendar(session=a))
        cal.as_user(cal.people.admin).post(f"{SYNC}/resync")
        assert account.visible() == ["Wellness Week"] and len(account.events) == 1 and item(cal).status == "synced"


def test_outlook_uses_a_new_transaction_id_only_when_recreating():
    first = entry()
    again = entry()
    again.key, again.generation = first.key, "20261216120000"

    assert OutlookCalendar.transaction_id(first) == first.key[:200]
    assert OutlookCalendar.transaction_id(again) != OutlookCalendar.transaction_id(first) and OutlookCalendar.transaction_id(again).endswith("-20261216120000")


# ---------------------------------------------------------------- where the browser returns

def callback_after(cal, headers=None, params=None):  # noqa: F811
    client = cal.as_user(cal.people.admin)
    started = client.post(f"{SYNC}/connect/google", headers=headers or {}, params=params or {})
    if started.status_code != 200:
        return started
    state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
    back = client.get(f"{SYNC}/oauth/callback/google", params={"code": "good", "state": state}, follow_redirects=False)
    cal.as_user(cal.people.admin).delete(f"{SYNC}/connection")
    return back


@pytest.fixture
def staging(monkeypatch):
    monkeypatch.setattr(settings, "FRONTEND_URL", "https://admin.staging.test/")
    monkeypatch.setattr(settings, "OAUTH_RETURN_ORIGINS", "http://localhost:3000")


def where(response):
    url = urlparse(response.headers["location"])
    return f"{url.scheme}://{url.netloc}{url.path}", {k: v[0] for k, v in parse_qs(url.query).items()}


def test_the_callback_opens_the_enterprise_settings_tab(cal, staging):  # noqa: F811
    page, query = where(callback_after(cal))

    assert page == "https://admin.staging.test/admin/settings"
    assert query == {"tab": "calendar", "calendar_provider": "google", "calendar_connected": "true"}


@pytest.mark.parametrize("how", [{"headers": {"Origin": "http://localhost:3000"}}, {"params": {"return_origin": "http://localhost:3000"}}])
def test_a_connection_started_from_an_allowlisted_frontend_returns_to_it(cal, staging, how):  # noqa: F811
    page, query = where(callback_after(cal, **how))

    assert page == "http://localhost:3000/admin/settings" and query["calendar_connected"] == "true"


def test_an_unknown_origin_never_receives_the_browser(cal, staging):  # noqa: F811
    assert where(callback_after(cal, headers={"Origin": "https://evil.example"}))[0] == "https://admin.staging.test/admin/settings"
    for asked in ("https://evil.example", "http://localhost:3000.evil.example", "javascript:alert(1)", "http://localhost:3000@evil.example"):
        refused = callback_after(cal, params={"return_origin": asked})
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "RETURN_ORIGIN_NOT_ALLOWED", asked


def test_an_unreadable_state_returns_to_the_main_frontend(cal, staging):  # noqa: F811
    back = cal.client.get(f"{SYNC}/oauth/callback/google", params={"code": "x", "state": "tampered"}, follow_redirects=False)

    page, query = where(back)
    assert page == "https://admin.staging.test/admin/settings" and query["reason"] == "invalid_state"
