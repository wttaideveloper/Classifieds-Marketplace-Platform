"""Switching a business from one calendar provider to the other. Graph is a fake that answers like the real one: an id it never issued and
cannot parse is a 400 "The Id is invalid", not a 404."""
from uuid import UUID

import pytest

from app.models.calendar_sync_model import CalendarConnection, CalendarSyncItem
from app.services import calendar_sync, scheduling_sync
from app.services.calendar_providers import GoogleCalendar, OutlookCalendar
from tests.test_calendar_sync_and_invites import SYNC, cal, connect  # noqa: F401
from tests.test_service_bookings import API, book, w  # noqa: F401

GOOGLE_ID = "inv0123456789abcdefghijklmnopqrstuv"
MALFORMED = {"error": {"code": "ErrorInvalidIdMalformed", "message": "The Id is invalid."}}


class Graph:
    """Also stands for Google: `invalid` is what the provider answers for an id it cannot parse."""

    def __init__(self, invalid=MALFORMED, prefix="AAMkAD="):
        self.events, self.calls, self.invalid, self.prefix, self.counter, self.fail_creates = {"AAMkAD=own": {"subject": "Dentist"}}, [], invalid, prefix, 0, 0

    def request(self, method, url, json=None, **kwargs):
        tail = url.rsplit("/", 1)[-1].replace("%3D", "=")
        self.calls.append((method, tail))
        if method == "POST":
            if self.fail_creates:
                self.fail_creates -= 1
                return self._reply(503, {})
            self.counter += 1
            key = f"{self.prefix}{self.counter}"
            self.events[key] = dict(json)
            return self._reply(201, {"id": key})
        if tail not in self.events:
            return self._reply(404, {}) if tail.startswith(self.prefix) else self._reply(400, self.invalid)
        if method == "PATCH":
            self.events[tail].update(json)
        if method == "DELETE":
            del self.events[tail]
            return self._reply(204, {})
        return self._reply(200, self.events[tail])

    @staticmethod
    def _reply(status, body):
        return type("Response", (), {"status_code": status, "content": b"{}" if status != 204 else b"", "json": lambda self: body})()

    def ours(self):
        return [key for key in self.events if key != "AAMkAD=own"]


def rows(c):
    c.db.expire_all()
    return c.db.query(CalendarSyncItem).all()


def synced_to_google(c, hours=(10, 11)):
    """Bookings written while Google was connected (FakeCalendar), then given Google-style ids."""
    connect(c)
    service = c.make_service()
    booked = [book(c, c.people.priya, service, hour=hour).json() for hour in hours]
    for b in booked:
        scheduling_sync._booking(c.db, UUID(b["id"]))
    for n, row in enumerate(rows(c)):
        row.external_id = f"{GOOGLE_ID}{n}"
    c.db.commit()
    return booked


def switch_to(c, key, provider, monkeypatch):
    c.as_user(c.people.admin).delete(f"{SYNC}/connection")
    monkeypatch.setattr(calendar_sync, "get_provider", lambda _key: c.fake)
    connect(c, key)
    monkeypatch.setattr(calendar_sync, "get_provider", lambda _key: provider)


def resync(c):
    done = c.as_user(c.people.admin).post(f"{SYNC}/resync")
    assert done.status_code == 200, done.text
    return done.json()


def test_resync_after_switching_to_outlook_recreates_every_entry_once(cal, monkeypatch):  # noqa: F811
    synced_to_google(cal)
    graph = Graph()
    switch_to(cal, "microsoft", OutlookCalendar(session=graph), monkeypatch)

    totals = resync(cal)

    assert (totals["created"], totals["failed"]) == (2, 0)
    assert {r.external_id for r in rows(cal)} == set(graph.ours())
    assert {(r.status, r.provider) for r in rows(cal)} == {("synced", "microsoft")}
    assert [m for m, _ in graph.calls] == ["POST", "POST"]                    # a Google id is never sent to Microsoft

    assert (resync(cal)["created"], len(graph.ours())) == (0, 2)              # again: updated in place, nothing duplicated
    assert graph.events["AAMkAD=own"] == {"subject": "Dentist"}


@pytest.mark.parametrize("recreate_by", ["resync", "retry"])
def test_entries_already_stuck_with_a_google_id_are_repaired(cal, monkeypatch, recreate_by):  # noqa: F811
    """What a server looks like after the failed resync: stamped as Outlook's, still holding Google's id, out of attempts."""
    synced_to_google(cal, hours=(10,))
    graph = Graph()
    switch_to(cal, "microsoft", OutlookCalendar(session=graph), monkeypatch)
    row = rows(cal)[0]
    row.provider, row.connection_id = "microsoft", cal.db.query(CalendarConnection).one().id
    row.status, row.attempts, row.last_error = "failed", 9, "The Id is invalid."
    cal.db.commit()

    if recreate_by == "resync":
        resync(cal)
    else:
        assert cal.as_user(cal.people.admin).post(f"{SYNC}/items/{row.id}/retry").status_code == 200

    [row] = rows(cal)
    assert (row.status, row.last_error, row.attempts) == ("synced", None, 0) and [row.external_id] == graph.ours()


def test_a_booking_cancelled_after_the_switch_deletes_nothing(cal, monkeypatch):  # noqa: F811
    [b] = synced_to_google(cal, hours=(10,))
    graph = Graph()
    switch_to(cal, "microsoft", OutlookCalendar(session=graph), monkeypatch)
    cal.as_user(cal.people.priya).post(f"{API}/{b['id']}/cancel", json={})

    scheduling_sync._booking(cal.db, UUID(b["id"]))

    [row] = rows(cal)
    assert (row.status, row.last_error, graph.calls) == ("removed", None, []) and list(graph.events) == ["AAMkAD=own"]


def test_a_stuck_entry_that_is_cancelled_is_closed_not_left_failing(cal, monkeypatch):  # noqa: F811
    [b] = synced_to_google(cal, hours=(10,))
    graph = Graph()
    switch_to(cal, "microsoft", OutlookCalendar(session=graph), monkeypatch)
    row = rows(cal)[0]
    row.provider, row.connection_id, row.status = "microsoft", cal.db.query(CalendarConnection).one().id, "failed"
    cal.db.commit()
    cal.as_user(cal.people.priya).post(f"{API}/{b['id']}/cancel", json={})

    scheduling_sync._booking(cal.db, UUID(b["id"]))

    assert rows(cal)[0].status == "removed" and list(graph.events) == ["AAMkAD=own"]


def test_a_create_that_fails_after_the_switch_is_retried_without_a_duplicate(cal, monkeypatch):  # noqa: F811
    synced_to_google(cal, hours=(10,))
    graph = Graph()
    graph.fail_creates = 1
    switch_to(cal, "microsoft", OutlookCalendar(session=graph), monkeypatch)

    assert resync(cal)["failed"] == 1
    assert rows(cal)[0].external_id is None
    assert resync(cal)["created"] == 1

    assert len(graph.ours()) == 1 and rows(cal)[0].external_id == graph.ours()[0]


def test_switching_back_to_google_is_handled_the_same_way(cal, monkeypatch):  # noqa: F811
    synced_to_google(cal, hours=(10,))
    graph = Graph()
    switch_to(cal, "microsoft", OutlookCalendar(session=graph), monkeypatch)
    resync(cal)
    google = Graph(invalid={"error": {"code": 400, "message": "Invalid resource id value."}}, prefix="inv")
    switch_to(cal, "google", GoogleCalendar(session=google), monkeypatch)

    assert resync(cal)["failed"] == 0

    [row] = rows(cal)
    assert row.provider == "google" and row.external_id in google.events and len(graph.ours()) == 1
