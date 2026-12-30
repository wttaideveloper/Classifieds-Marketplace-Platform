"""A calendar the business adds itself (CalDAV: Apple iCloud and others): the address guard, setup, sync and switching. The server is a fake that answers
like a CalDAV server, in place of the network."""
import base64
import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.models.calendar_sync_model import CalendarConnection, CalendarSyncItem
from app.models.integration_model import CustomIntegration, IntegrationAudit, IntegrationTypeSetting
from app.services import custom_integrations, safe_http, scheduling_sync
from app.services.caldav_calendar import CalDavCalendar
from app.services.calendar_providers import CalendarEntry, NotFoundExternally
from app.services.meeting_providers.base import ProviderError, Tokens
from tests.test_calendar_sync_and_invites import SYNC, cal, connect  # noqa: F401
from tests.test_service_bookings import API, book, booking_row, w  # noqa: F401

INT = "/api/v1/integrations"
ICLOUD, SHARD = "https://caldav.icloud.com", "https://p07-caldav.icloud.com"
HOME, WORK = f"{SHARD}/1234/calendars/home/", f"{SHARD}/1234/calendars/work/"
PASSWORD = "abcd-efgh-ijkl-mnop"


def multistatus(*entries):
    body = "".join(f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{props}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                   for href, props in entries)
    return safe_http.Response(207, {}, f'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">{body}</d:multistatus>'.encode())


def collection(name, component="VEVENT", privilege="write"):
    return (f"<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>{name}</d:displayname>"
            f'<c:supported-calendar-component-set><c:comp name="{component}"/></c:supported-calendar-component-set>'
            f"<d:current-user-privilege-set><d:privilege><d:{privilege}/></d:privilege></d:current-user-privilege-set>")


class FakeCalDav:
    def __init__(self):
        self.password, self.objects, self.calls, self.redirect = PASSWORD, {}, [], None
        self.refuses_if_match = False                    # some servers answer 412 to `If-Match: *` although the entry is there

    def send(self, method, url, *, headers=None, body=None, timeout=20):
        self.calls.append((method, url, headers.get("Authorization")))
        if self.redirect:
            return safe_http.Response(301, {"location": self.redirect})
        given = base64.b64decode(headers["Authorization"].split()[1]).decode().split(":", 1)[1]
        if given != self.password:
            return safe_http.Response(401)
        path = url.split(".icloud.com", 1)[1]
        if method == "PROPFIND":
            if path in ("", "/"):
                return multistatus(("/", "<d:current-user-principal><d:href>/1234/principal/</d:href></d:current-user-principal>"))
            if path == "/1234/principal/":
                return multistatus((path, f"<c:calendar-home-set><d:href>{SHARD}/1234/calendars/</d:href></c:calendar-home-set>"))
            return multistatus(("/1234/calendars/", "<d:resourcetype><d:collection/></d:resourcetype>"), ("/1234/calendars/home/", collection("Home")),
                               ("/1234/calendars/work/", collection("Work")), ("/1234/calendars/tasks/", collection("Reminders", "VTODO")),
                               ("/1234/calendars/theirs/", collection("Shared with me", privilege="read")))
        if method == "PUT":
            if url.rsplit("/", 1)[0] + "/" not in (HOME, WORK):
                return safe_http.Response(409)
            exists = url in self.objects
            if (headers.get("If-None-Match") == "*" and exists) or (headers.get("If-Match") == "*" and (self.refuses_if_match or not exists)):
                return safe_http.Response(412)
            self.objects[url] = body.decode().replace("\r\n ", "")
            return safe_http.Response(204 if exists else 201)
        if method == "REPORT":                              # search one calendar by UID
            wanted = re.search(r"<c:text-match[^>]*>([^<]+)</c:text-match>", body.decode()).group(1)
            matches = [u for u, text in self.objects.items() if u.startswith(url) and f"UID:{wanted}" in text]
            return multistatus(*[(u.split(".icloud.com", 1)[1], '<d:getetag>"1"</d:getetag>') for u in matches])
        if method == "GET":
            return safe_http.Response(200, {}, self.objects[url].encode()) if url in self.objects else safe_http.Response(404)
        assert method == "DELETE"
        return safe_http.Response(204 if self.objects.pop(url, None) is not None else 404)


def resolver(addresses):
    """Stands for the `socket` module inside safe_http."""
    return SimpleNamespace(SOCK_STREAM=1, getaddrinfo=lambda host, port, **kw: [(2, 1, 6, "", (a, port)) for a in addresses.get(host, ["17.248.0.1"])])


@pytest.fixture
def dav(cal, monkeypatch):  # noqa: F811
    from app.api.v1.endpoints import integrations as endpoint

    for model in (CustomIntegration, IntegrationTypeSetting, IntegrationAudit):
        model.__table__.create(bind=cal.db.get_bind(), checkfirst=True)
    cal.db.autoflush = False                             # as SessionLocal is configured
    cal.client.app.include_router(endpoint.router, prefix=INT)
    server = FakeCalDav()
    monkeypatch.setattr(safe_http, "socket", resolver({"inside.example": ["10.0.0.5"]}))
    monkeypatch.setattr(safe_http, "send", server.send)
    cal.server = server
    return cal


def owner(c):
    return c.as_user(c.people.admin)


def add(c, name="Clinic iCloud", password=PASSWORD, **body):
    values = {"type": "caldav", "name": name, "preset": "icloud", "config": {"username": "clinic@example.test"}, "secrets": {"password": password}, **body}
    return owner(c).post(f"{INT}/custom", json=values)


def connected(c, **body):
    made = add(c, **body)
    assert made.status_code == 201, made.text
    done = owner(c).post(f"{INT}/custom/{made.json()['integration_id']}/connect")
    assert done.status_code == 200, done.text
    return done.json()


def booked(c, hour=10, **extra):
    b = book(c, c.people.priya, c.make_service(**extra), hour=hour).json()
    scheduling_sync._booking(c.db, UUID(b["id"]))
    return b


def items(c):
    c.db.expire_all()
    return c.db.query(CalendarSyncItem).all()


def code(response):
    return response.json()["detail"]["code"]


# ---------------------------------------------------------------- the address guard

@pytest.mark.parametrize("url", ["http://dav.example.com", "https://user:pw@dav.example.com", "https://dav.example.com:8080", "ftp://dav.example.com", "https://"])
def test_only_plain_https_addresses(url, monkeypatch):
    monkeypatch.setattr(safe_http, "socket", resolver({}))
    with pytest.raises(safe_http.AddressNotAllowed):
        safe_http.check_url(url)


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["10.1.2.3"], ["192.168.1.10"], ["169.254.169.254"], ["100.64.0.1"], ["0.0.0.0"], ["::1"], ["fd00::1"],
                                       ["::ffff:10.0.0.1"], ["64:ff9b::a00:1"], ["2002:a00:1::"], ["17.248.0.1", "10.0.0.1"]])
def test_a_name_that_leads_inside_is_refused(addresses, monkeypatch):
    monkeypatch.setattr(safe_http, "socket", resolver({"dav.example.com": addresses}))
    with pytest.raises(safe_http.AddressNotAllowed):
        safe_http.check_url("https://dav.example.com/dav/")


def test_the_connection_is_made_to_the_checked_address_and_verified_by_name(monkeypatch):
    seen = {}

    class Pool:
        def __init__(self, host, **kw):
            seen.update(address=host, **kw)

        def urlopen(self, method, path, **kw):
            seen.update(path=path, headers=kw["headers"], redirect=kw["redirect"])
            return SimpleNamespace(status=207, headers={"Content-Type": "application/xml"}, stream=lambda *a, **k: iter([b"ok"]))

        def close(self):
            pass

    monkeypatch.setattr(safe_http, "socket", resolver({"dav.example.com": ["93.184.216.34"]}))
    monkeypatch.setattr(safe_http.urllib3, "HTTPSConnectionPool", Pool)

    answer = safe_http.send("PROPFIND", "https://dav.example.com:8443/dav/?x=1")

    assert (answer.status, answer.content) == (207, b"ok")
    assert (seen["address"], seen["server_hostname"], seen["assert_hostname"], seen["cert_reqs"]) == ("93.184.216.34", "dav.example.com", "dav.example.com", "CERT_REQUIRED")
    assert (seen["path"], seen["headers"]["Host"], seen["redirect"]) == ("/dav/?x=1", "dav.example.com:8443", False)


def test_a_redirect_elsewhere_does_not_get_the_password(monkeypatch):
    server = FakeCalDav()
    server.redirect = "https://collector.example.net/"
    monkeypatch.setattr(safe_http, "send", server.send)

    with pytest.raises(ProviderError) as refused:
        CalDavCalendar("https://dav.example.com", "u").list_calendars(Tokens(access_token="secret"))

    assert refused.value.code == "url_not_allowed" and [url for _, url, _ in server.calls] == ["https://dav.example.com"]


def test_a_web_page_at_the_address_leads_on_to_the_well_known_one(monkeypatch):
    server = FakeCalDav()

    def send(method, url, **kwargs):
        if url == "https://dav.icloud.com":
            return safe_http.Response(200, {}, b"<html></html>")
        if url == "https://dav.icloud.com/.well-known/caldav":
            return safe_http.Response(301, {"location": f"{ICLOUD}/"})
        return server.send(method, url, **kwargs)

    monkeypatch.setattr(safe_http, "send", send)

    found = CalDavCalendar("https://dav.icloud.com", "u").list_calendars(Tokens(access_token=PASSWORD))

    assert [c["name"] for c in found] == ["Home", "Work"]


@pytest.mark.parametrize("refuses_if_match", [False, True])
def test_an_update_replaces_the_entry_and_never_leaves_a_second_one(refuses_if_match, monkeypatch):
    server = FakeCalDav()
    server.refuses_if_match = refuses_if_match
    monkeypatch.setattr(safe_http, "socket", resolver({}))
    monkeypatch.setattr(safe_http, "send", server.send)
    calendar, tokens = CalDavCalendar(ICLOUD, "u"), Tokens(access_token=PASSWORD)
    start = datetime(2027, 1, 5, 10, 0)
    name = calendar.create(tokens, HOME, CalendarEntry(key="k", title="First", start_utc=start, end_utc=start + timedelta(hours=1)))

    calendar.update(tokens, HOME, name, CalendarEntry(key="k", title="Moved", start_utc=start + timedelta(days=1), end_utc=start + timedelta(days=1, hours=1)))

    assert list(server.objects) == [HOME + name] and "SUMMARY:Moved" in server.objects[HOME + name]

    server.objects.clear()                               # removed by hand in the calendar
    with pytest.raises(NotFoundExternally):
        calendar.update(tokens, HOME, name, CalendarEntry(key="k", title="Moved", start_utc=start, end_utc=start + timedelta(hours=1)))
    assert server.objects == {}


# ---------------------------------------------------------------- setting up

def test_the_admin_adds_and_connects_apple_calendar_and_the_password_stays_secret(dav):
    catalog = owner(dav).get(f"{INT}/provider-types").json()["items"]
    assert [t["type"] for t in catalog] == ["caldav"] and catalog[0]["enabled"] is True

    made = add(dav)
    assert made.status_code == 201, made.text
    assert made.json()["status"] == "not_connected" and made.json()["secret_set"] is True and made.json()["config"]["server_url"] == ICLOUD
    done = owner(dav).post(f"{INT}/custom/{made.json()['integration_id']}/connect").json()
    assert (done["status"], done["calendar_name"], done["account_email"]) == ("connected", "Home", "clinic@example.test")

    shown = owner(dav).get(f"{SYNC}/status").json()
    assert (shown["provider"], shown["provider_label"], shown["integration_id"]) == ("caldav", "Clinic iCloud", done["integration_id"])
    assert [p["provider"] for p in shown["providers"]] == ["google", "microsoft"]
    assert [c["name"] for c in owner(dav).get(f"{SYNC}/calendars").json()] == ["Home", "Work"]              # no task list, nothing read only
    everything = json.dumps([made.json(), done, shown, owner(dav).get(f"{INT}/custom").json(), owner(dav).get(f"{INT}/custom/{done['integration_id']}/activity").json()])
    assert PASSWORD not in everything
    assert PASSWORD not in dav.db.query(CustomIntegration).one().secrets                                     # stored encrypted
    assert dav.db.query(CalendarConnection).one().access_token is None


def test_a_refused_sign_in_says_where_and_which_password_was_sent_without_showing_it(dav, caplog):
    made = add(dav, password="wxyz-wxyz-wxyz-wxyz").json()
    url = f"{INT}/custom/{made['integration_id']}/test"

    with caplog.at_level("WARNING", logger="app.services.caldav_calendar"):
        saved = owner(dav).post(url).json()
    assert saved["code"] == "AUTHENTICATION_FAILED"
    assert saved["diagnostics"] == {"password_source": "saved", "username_is_email": True, "password_is_app_specific_format": True,
                                    "step": "sign_in", "host": "caldav.icloud.com", "http_status": 401}
    masked = owner(dav).post(url, json={"secrets": {"password": "********"}}).json()      # a screen that sends its placeholder back
    assert masked["diagnostics"]["password_source"] == "request" and masked["diagnostics"]["password_is_app_specific_format"] is False

    history = json.dumps(owner(dav).get(f"{INT}/custom/{made['integration_id']}/activity").json())
    everything = caplog.text + history + json.dumps([saved, masked])
    assert "status=401" in caplog.text and "wxyz" not in everything and "********" not in everything
    assert "clinic@" not in caplog.text + history
    dav.server.password = "wxyz-wxyz-wxyz-wxyz"
    assert owner(dav).post(url).json()["diagnostics"] is None


def test_what_cannot_be_added(dav):
    other = {"preset": "other"}
    assert code(add(dav, **other, config={"server_url": "http://dav.example.com", "username": "u"})) == "URL_NOT_ALLOWED"
    assert code(add(dav, **other, config={"server_url": "https://inside.example", "username": "u"})) == "URL_NOT_ALLOWED"
    assert code(add(dav, config={"server_url": "https://dav.example.com", "username": "u"})) == "INVALID_CONFIGURATION"       # not Apple's address
    assert code(add(dav, secrets={})) == "INVALID_CONFIGURATION"
    assert code(add(dav, type="carrier_pigeon")) == "UNKNOWN_PROVIDER_TYPE"
    assert add(dav).status_code == 201
    assert code(add(dav, name="clinic icloud")) == "DUPLICATE_NAME"
    for body in ({"type": "caldav", "secrets": {"password": PASSWORD}},              # a missing field: FastAPI would echo the whole body
                 {"type": "caldav", "name": "x", "secrets": PASSWORD},
                 {"type": "caldav", "name": "x", "password": PASSWORD}):
        refused = owner(dav).post(f"{INT}/custom", json=body)
        assert refused.status_code == 422 and refused.json()["detail"] and PASSWORD not in refused.text


def test_who_may_do_what(dav):
    mine = connected(dav)["integration_id"]
    for person in (dav.people.coach, dav.people.priya):
        assert dav.as_user(person).get(f"{INT}/custom").status_code == 403
        assert dav.as_user(person).post(f"{INT}/custom/{mine}/disconnect").status_code == 403
        assert dav.as_user(person).get(f"{INT}/provider-types").status_code == 403
    assert dav.as_user(dav.people.root).post(f"{INT}/custom/{mine}/disconnect").status_code == 403           # reads only
    assert dav.as_user(dav.people.root).get(f"{INT}/custom", params={"tenant_id": str(dav.tenant)}).json()["items"]
    assert owner(dav).put(f"{INT}/admin/provider-types/caldav", json={"enabled": False}).status_code == 403
    stranger = dav.as_user(dav.people.other_admin)
    assert stranger.get(f"{INT}/custom").json()["items"] == []
    for call in (stranger.get(f"{INT}/custom/{mine}"), stranger.post(f"{INT}/custom/{mine}/connect"), stranger.delete(f"{INT}/custom/{mine}"),
                 stranger.get(f"{INT}/custom/{mine}/activity")):
        assert call.status_code == 404


def test_the_super_admin_can_switch_the_type_off(dav):
    mine = connected(dav)["integration_id"]
    assert dav.as_user(dav.people.root).put(f"{INT}/admin/provider-types/caldav", json={"enabled": False}).status_code == 200

    assert owner(dav).get(f"{INT}/provider-types").json()["items"] == []
    assert dav.as_user(dav.people.root).get(f"{INT}/provider-types").json()["items"][0]["enabled"] is False
    assert code(add(dav, name="Second")) == "PROVIDER_TYPE_DISABLED"
    assert code(owner(dav).post(f"{INT}/custom/{mine}/connect")) == "PROVIDER_TYPE_DISABLED"
    booked(dav)
    assert [i.status for i in items(dav)] == ["synced"]                                                      # what is connected keeps working


# ---------------------------------------------------------------- the sync

def test_an_appointment_is_written_moved_and_removed_without_duplicates(dav):
    connected(dav)
    b = booked(dav)
    [(url, event)] = dav.server.objects.items()
    assert url.startswith(HOME) and "Priya Sharma" in event and f"UID:{url.rsplit('/', 1)[1][:-4]}@invigoratehealth" in event
    assert "METHOD:" not in event and "ATTENDEE" not in event
    assert owner(dav).post(f"{SYNC}/resync").json()["failed"] == 0
    assert list(dav.server.objects) == [url]

    row = booking_row(dav, b["id"])
    row.starts_at, row.ends_at = row.starts_at + timedelta(days=1), row.ends_at + timedelta(days=1)
    dav.db.commit()
    scheduling_sync._booking(dav.db, row.id)
    assert list(dav.server.objects) == [url] and f"DTSTART:{row.starts_at:%Y%m%dT%H%M%SZ}" in dav.server.objects[url]

    dav.as_user(dav.people.priya).post(f"{API}/{b['id']}/cancel", json={})
    scheduling_sync._booking(dav.db, row.id)
    assert dav.server.objects == {} and items(dav)[0].status == "removed"


def test_an_entry_deleted_on_the_phone_is_flagged_and_recreated_only_on_request(dav):
    connected(dav)
    b = booked(dav)
    dav.server.objects.clear()
    row = booking_row(dav, b["id"])
    row.starts_at, row.ends_at = row.starts_at + timedelta(days=1), row.ends_at + timedelta(days=1)
    dav.db.commit()

    scheduling_sync._booking(dav.db, row.id)
    [item] = items(dav)
    assert item.status == "missing_externally" and dav.server.objects == {}

    assert owner(dav).post(f"{SYNC}/items/{item.id}/retry").status_code == 200
    assert items(dav)[0].status == "synced" and len(dav.server.objects) == 1


def test_choosing_another_calendar_and_back_to_the_default(dav):
    connected(dav)
    assert owner(dav).put(f"{SYNC}/settings", json={"calendar_id": WORK}).json()["calendar_name"] == "Work"
    booked(dav)
    assert [u.startswith(WORK) for u in dav.server.objects] == [True]
    assert owner(dav).put(f"{SYNC}/settings", json={"calendar_id": None}).json()["calendar_name"] == "Home"
    assert owner(dav).post(f"{SYNC}/resync").json()["created"] == 1                                          # written into the calendar now chosen


def test_a_revoked_password_asks_for_a_reconnect_and_a_new_one_restores_the_sync(dav):
    mine = connected(dav)["integration_id"]
    dav.server.password = "changed-by-the-owner"
    booked(dav)
    assert owner(dav).get(f"{SYNC}/status").json()["status"] == "reconnect_needed"
    assert any(category == "calendar_reconnect_needed" for category, _ in dav.alerts)
    tested = owner(dav).post(f"{INT}/custom/{mine}/test").json()
    assert (tested["ok"], tested["code"], tested["retryable"]) == (False, "AUTHENTICATION_FAILED", False)
    assert code(owner(dav).patch(f"{INT}/custom/{mine}", json={"secrets": {"password": "still-wrong"}})) == "AUTHENTICATION_FAILED"

    fixed = owner(dav).patch(f"{INT}/custom/{mine}", json={"secrets": {"password": "changed-by-the-owner"}})

    assert fixed.json()["status"] == "connected", fixed.text
    assert owner(dav).post(f"{SYNC}/resync").json()["created"] == 1
    actions = [a["action"] for a in owner(dav).get(f"{INT}/custom/{mine}/activity").json()["items"]]
    assert {"created", "connected", "reconnect_needed", "tested", "credentials_changed"} <= set(actions)


def test_a_new_user_name_needs_the_password_and_writes_to_the_new_account(dav):
    mine = connected(dav)["integration_id"]
    booked(dav)
    before = dav.db.query(CalendarConnection).one().id
    assert code(owner(dav).patch(f"{INT}/custom/{mine}", json={"config": {"username": "new@example.test"}})) == "CREDENTIALS_REQUIRED"

    changed = owner(dav).patch(f"{INT}/custom/{mine}", json={"config": {"username": "new@example.test"}, "secrets": {"password": PASSWORD}})

    assert changed.json()["status"] == "connected" and changed.json()["account_email"] == "new@example.test"
    dav.db.expire_all()
    assert dav.db.query(CalendarConnection).one().id != before
    dav.server.objects.clear()                                                                               # the new account has none of them yet
    assert owner(dav).post(f"{SYNC}/resync").json()["created"] == 1


def test_switched_off_by_the_business_it_still_removes_but_adds_nothing(dav):
    mine = connected(dav)["integration_id"]
    b = booked(dav, hour=10)
    owner(dav).patch(f"{INT}/custom/{mine}", json={"enabled": False})

    booked(dav, hour=11)
    assert len(dav.server.objects) == 1
    dav.as_user(dav.people.priya).post(f"{API}/{b['id']}/cancel", json={})
    scheduling_sync._booking(dav.db, UUID(b["id"]))
    assert dav.server.objects == {}
    assert code(owner(dav).post(f"{INT}/custom/{mine}/connect")) == "INTEGRATION_DISABLED"


# ---------------------------------------------------------------- switching, disconnecting, removing

def test_switching_from_google_needs_to_be_asked_for_and_keeps_google_if_it_fails(dav):
    connect(dav)                                                                                             # Google (the existing fake)
    mine = add(dav, password="wrong").json()["integration_id"]
    refused = owner(dav).post(f"{INT}/custom/{mine}/connect", json={"secrets": {"password": PASSWORD}})
    assert code(refused) == "ALREADY_CONNECTED" and "Google Calendar" in refused.json()["detail"]["message"]
    assert code(owner(dav).post(f"{INT}/custom/{mine}/connect", json={"replace_current": True})) == "AUTHENTICATION_FAILED"
    assert owner(dav).get(f"{SYNC}/status").json()["provider"] == "google"

    switched = owner(dav).post(f"{INT}/custom/{mine}/connect", json={"replace_current": True, "secrets": {"password": PASSWORD}})

    assert switched.status_code == 200, switched.text
    dav.db.expire_all()
    assert [c.provider for c in dav.db.query(CalendarConnection).all()] == ["caldav"]
    back = owner(dav).post(f"{SYNC}/connect/google")
    assert back.status_code == 409 and "Clinic iCloud" in back.json()["detail"]["message"]


def test_entries_move_from_google_to_the_new_calendar(dav):
    connect(dav)
    booked(dav)
    mine = add(dav).json()["integration_id"]
    assert owner(dav).post(f"{INT}/custom/{mine}/connect", json={"replace_current": True}).status_code == 200

    totals = owner(dav).post(f"{SYNC}/resync").json()

    assert (totals["created"], totals["failed"]) == (1, 0) and len(dav.server.objects) == 1
    assert [(i.provider, i.status) for i in items(dav)] == [("caldav", "synced")]


@pytest.mark.parametrize("how", ["calendar_route", "integration_route"])
def test_disconnecting_wipes_the_password_and_keeps_the_entries(dav, how):
    mine = connected(dav)["integration_id"]
    booked(dav)
    if how == "calendar_route":
        assert owner(dav).delete(f"{SYNC}/connection").json()["connected"] is False
    else:
        assert owner(dav).post(f"{INT}/custom/{mine}/disconnect").json()["status"] == "not_connected"

    shown = owner(dav).get(f"{INT}/custom/{mine}").json()
    assert (shown["status"], shown["secret_set"]) == ("not_connected", False) and len(dav.server.objects) == 1
    assert code(owner(dav).post(f"{INT}/custom/{mine}/connect")) == "CREDENTIALS_REQUIRED"
    assert owner(dav).post(f"{INT}/custom/{mine}/connect", json={"secrets": {"password": PASSWORD}}).json()["status"] == "connected"
    assert owner(dav).post(f"{SYNC}/resync").json()["failed"] == 0 and len(dav.server.objects) == 1


def test_deleting_removes_it_from_the_list_but_keeps_its_history(dav):
    mine = connected(dav)["integration_id"]
    assert owner(dav).delete(f"{INT}/custom/{mine}").json() == {"integration_id": mine, "deleted": True}
    assert owner(dav).get(f"{INT}/custom").json()["items"] == []
    assert owner(dav).get(f"{INT}/custom/{mine}").status_code == 404
    assert owner(dav).get(f"{SYNC}/status").json()["connected"] is False
    assert "deleted" in [a["action"] for a in owner(dav).get(f"{INT}/custom/{mine}/activity").json()["items"]]
    assert dav.db.query(CustomIntegration).one().secrets is None
    assert add(dav).status_code == 201                                                                       # the name is free again


# ---------------------------------------------------------------- reported: duplicates, stale times, false "deleted"

def moved_by_a_day(c, booking_id):
    row = booking_row(c, booking_id)
    row.starts_at, row.ends_at = row.starts_at + timedelta(days=1), row.ends_at + timedelta(days=1)
    c.db.commit()
    scheduling_sync._booking(c.db, row.id)
    return f"DTSTART:{row.starts_at:%Y%m%dT%H%M%SZ}"


def test_an_entry_the_server_keeps_under_another_name_is_found_updated_and_removed(dav):
    connected(dav)
    b = booked(dav)
    [(url, text)] = dav.server.objects.items()
    dav.server.objects = {HOME + "server-own-name.ics": dav.server.objects.pop(url)}

    start = moved_by_a_day(dav, b["id"])

    [(kept, now)] = dav.server.objects.items()
    assert kept == HOME + "server-own-name.ics" and start in now
    assert [line for line in now.splitlines() if line.startswith("UID:")] == [line for line in text.splitlines() if line.startswith("UID:")]
    assert items(dav)[0].status == "synced" and owner(dav).post(f"{SYNC}/resync").json()["created"] == 0 and len(dav.server.objects) == 1
    dav.as_user(dav.people.priya).post(f"{API}/{b['id']}/cancel", json={})
    scheduling_sync._booking(dav.db, UUID(b["id"]))
    assert dav.server.objects == {}


def test_a_wrong_missing_flag_clears_itself_and_resync_updates_instead_of_copying(dav):
    connected(dav)
    b = booked(dav)
    for act in ("resync", "reschedule"):
        item = items(dav)[0]
        item.status = "missing_externally"
        dav.db.commit()
        if act == "resync":
            done = owner(dav).post(f"{SYNC}/resync").json()
            assert (done["created"], done["updated"]) == (0, 1)
        else:
            assert moved_by_a_day(dav, b["id"]) in next(iter(dav.server.objects.values()))
        assert len(dav.server.objects) == 1 and items(dav)[0].status == "synced"


@pytest.mark.parametrize("recorded", [True, False])            # False: an entry written before the calendar was recorded
def test_choosing_another_calendar_moves_the_entry_and_leaves_no_copy(dav, recorded):
    connected(dav)
    b = booked(dav)
    if not recorded:
        items(dav)[0].calendar_id = None
        dav.db.commit()
    assert owner(dav).put(f"{SYNC}/settings", json={"calendar_id": WORK}).status_code == 200

    start = moved_by_a_day(dav, b["id"])

    [(url, text)] = dav.server.objects.items()
    assert url.startswith(WORK) and start in text and (items(dav)[0].status, items(dav)[0].calendar_id) == ("synced", WORK)


def test_reconnecting_keeps_the_chosen_calendar_and_copies_nothing(dav):
    mine = connected(dav)["integration_id"]
    owner(dav).put(f"{SYNC}/settings", json={"calendar_id": WORK})
    booked(dav)
    assert owner(dav).post(f"{INT}/custom/{mine}/disconnect").status_code == 200

    again = owner(dav).post(f"{INT}/custom/{mine}/connect", json={"secrets": {"password": PASSWORD}})

    assert again.status_code == 200 and again.json()["calendar_name"] == "Work", again.text
    done = owner(dav).post(f"{SYNC}/resync").json()
    assert (done["created"], done["updated"]) == (0, 1) and [u.startswith(WORK) for u in dav.server.objects] == [True]


def test_a_server_that_answers_501_at_the_address_typed_is_asked_at_principals(monkeypatch):
    server = FakeCalDav()

    def zoho(method, url, **kw):
        path = url.split("zoho.example", 1)[-1]
        if path in ("", "/"):
            return safe_http.Response(501)
        if path == "/.well-known/caldav":
            return safe_http.Response(301, {"location": "https://zoho.example:543/.well-known/caldav/"})
        if ":543" in url:
            raise safe_http.AddressNotAllowed("Only ports 443 and 8443 are allowed")
        if path == "/principals/":
            return multistatus(("/principals/", "<d:current-user-principal><d:href>/p/u/</d:href></d:current-user-principal>"))
        if path == "/p/u/":
            return multistatus(("/p/u/", "<c:calendar-home-set><d:href>/c/</d:href></c:calendar-home-set>"))
        return multistatus(("/c/one/", collection("Zoho")))

    monkeypatch.setattr(safe_http, "socket", resolver({}))
    monkeypatch.setattr(safe_http, "send", zoho)
    found = CalDavCalendar("https://zoho.example", "u").list_calendars(Tokens(access_token=server.password))
    assert [c["name"] for c in found] == ["Zoho"]

