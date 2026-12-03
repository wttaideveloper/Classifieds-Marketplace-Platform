"""GET /api/v1/integrations/readiness: what is missing, the exact redirect URIs, and never a secret."""
import json

import pytest

from app.core.config import settings
from app.services import calendar_providers
from tests.test_calendar_sync_and_invites import w  # noqa: F401  (the booking test world: people, tenants, app)
from tests.test_service_bookings import w as _w  # noqa: F401

URL = "/api/v1/integrations/readiness"
NAMES = ("GOOGLE_CALENDAR_CLIENT_ID", "GOOGLE_CALENDAR_CLIENT_SECRET", "MICROSOFT_CALENDAR_CLIENT_ID", "MICROSOFT_CALENDAR_CLIENT_SECRET", "ZOOM_CLIENT_ID",
         "ZOOM_CLIENT_SECRET", "GOOGLE_MEET_CLIENT_ID", "GOOGLE_MEET_CLIENT_SECRET", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET", "MEETING_OAUTH_REDIRECT_BASE",
         "CALENDAR_OAUTH_REDIRECT_BASE", "PUBLIC_API_BASE_URL", "MEETING_TOKEN_ENCRYPTION_KEY")


@pytest.fixture
def ready(w, monkeypatch):  # noqa: F811
    from app.api.v1.endpoints import integrations

    w.client.app.include_router(integrations.router, prefix="/api/v1/integrations")
    for name in NAMES:
        monkeypatch.setattr(settings, name, "")
    return w


def report(w, user=None):  # noqa: F811
    return w.as_user(user or w.people.root).get(URL)


def item(body, key):
    return next(i for i in body["items"] if i["key"] == key)


def test_nothing_set_lists_every_missing_setting_and_blocks_connecting(ready):
    out = report(ready)
    assert out.status_code == 200
    body = out.json()
    assert [i["key"] for i in body["items"]] == ["google_calendar", "outlook_calendar", "zoom", "google_meet", "teams"]
    assert not any(i["configured"] or i["can_connect"] for i in body["items"])
    assert item(body, "google_calendar")["missing_settings"] == ["GOOGLE_CALENDAR_CLIENT_ID", "GOOGLE_CALENDAR_CLIENT_SECRET"]
    assert item(body, "teams")["missing_settings"] == ["MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"]
    assert item(body, "zoom")["platform_enabled"] is True and item(body, "google_calendar")["platform_enabled"] is None
    assert body["shared"]["token_encryption_key"] == "derived_from_SECRET_KEY" and any("MEETING_TOKEN_ENCRYPTION_KEY" in x for x in body["shared"]["warnings"])
    assert any("redirect address is guessed" in x for x in item(body, "zoom")["warnings"])                      # nothing pinned


def test_pinned_bases_give_the_exact_addresses_to_register(ready, monkeypatch):
    monkeypatch.setattr(settings, "MEETING_OAUTH_REDIRECT_BASE", "https://api.example.test/")
    monkeypatch.setattr(settings, "CALENDAR_OAUTH_REDIRECT_BASE", "https://api.example.test")
    body = report(ready).json()
    assert {i["key"]: i["redirect_uri"] for i in body["items"]} == {
        "google_calendar": "https://api.example.test/api/v1/calendar-sync/oauth/callback/google",
        "outlook_calendar": "https://api.example.test/api/v1/calendar-sync/oauth/callback/microsoft",
        "zoom": "https://api.example.test/api/v1/meetings/oauth/callback/zoom",
        "google_meet": "https://api.example.test/api/v1/meetings/oauth/callback/google_meet",
        "teams": "https://api.example.test/api/v1/meetings/oauth/callback/teams"}
    assert item(body, "zoom")["redirect_base_source"] == "MEETING_OAUTH_REDIRECT_BASE" and item(body, "google_calendar")["redirect_base_source"] == "CALENDAR_OAUTH_REDIRECT_BASE"
    assert not any("guessed" in x for i in body["items"] for x in i["warnings"])


def test_credentials_make_a_provider_connectable_and_a_switch_blocks_it(ready, monkeypatch):
    monkeypatch.setattr(settings, "ZOOM_CLIENT_ID", "zoom-id-123")
    monkeypatch.setattr(settings, "ZOOM_CLIENT_SECRET", "zoom-secret-456")
    zoom = item(report(ready).json(), "zoom")
    assert zoom["configured"] is True and zoom["can_connect"] is True and zoom["missing_settings"] == []
    from app.models.meeting_model import MeetingProviderSetting

    MeetingProviderSetting.__table__.create(bind=ready.db.get_bind(), checkfirst=True)
    ready.db.add(MeetingProviderSetting(provider="zoom", enabled=False))
    ready.db.commit()
    off = item(report(ready).json(), "zoom")
    assert off["configured"] is True and off["platform_enabled"] is False and off["can_connect"] is False and any("Switched off" in x for x in off["warnings"])


def test_a_calendar_app_is_one_pair_and_never_mixes_with_the_meeting_apps_secret(ready, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CALENDAR_CLIENT_ID", "cal-id")                        # only half of the calendar pair
    monkeypatch.setattr(settings, "GOOGLE_MEET_CLIENT_ID", "meet-id")
    monkeypatch.setattr(settings, "GOOGLE_MEET_CLIENT_SECRET", "meet-secret")
    assert calendar_providers.credentials("google") == ("meet-id", "meet-secret", "meeting_app")      # not ("cal-id", "meet-secret")
    google = item(report(ready).json(), "google_calendar")
    assert google["configured"] is True and google["credential_source"] == "meeting_app"
    assert any("Only one of GOOGLE_CALENDAR_CLIENT_ID" in x for x in google["warnings"]) and any("meeting app" in x for x in google["warnings"])
    monkeypatch.setattr(settings, "GOOGLE_CALENDAR_CLIENT_SECRET", "cal-secret")
    assert calendar_providers.credentials("google") == ("cal-id", "cal-secret", "own")


def test_no_secret_value_is_ever_returned_and_only_the_super_admin_may_ask(ready, monkeypatch):
    secrets = {"ZOOM_CLIENT_SECRET": "zoom-secret-456", "MICROSOFT_CLIENT_SECRET": "ms-secret-789", "GOOGLE_MEET_CLIENT_SECRET": "meet-secret-abc",
               "MEETING_TOKEN_ENCRYPTION_KEY": "token-key-def", "GOOGLE_CALENDAR_CLIENT_SECRET": "cal-secret-ghi", "email_pass": "smtp-pass-jkl"}
    for name, value in secrets.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(settings, "ZOOM_CLIENT_ID", "zoom-client-id-visible?")
    text = json.dumps(report(ready).json())
    assert not any(value in text for value in secrets.values()) and "zoom-client-id-visible" not in text                # not even the client ids
    for user in (ready.people.admin, ready.people.coach, ready.people.priya):
        assert report(ready, user).status_code == 403
