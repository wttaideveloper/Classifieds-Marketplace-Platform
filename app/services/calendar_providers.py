"""Google Calendar and Microsoft Outlook (Graph) adapters for one-way merchant calendar sync.

Written from Google's and Microsoft's public API documentation and tested with a fake HTTP session only: run them against real accounts
(test tenants) before relying on them.

    Google     OAuth client (Web application) with the Google Calendar API enabled. Scopes: calendar.events, calendar.calendarlist.readonly,
               userinfo.email. Redirect URI: <base>/api/v1/calendar-sync/oauth/callback/google
    Microsoft  Entra ID (Azure AD) app registration, delegated permissions offline_access, User.Read, Calendars.ReadWrite.
               Redirect URI: <base>/api/v1/calendar-sync/oauth/callback/microsoft
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote, urlencode

import requests

from app.core.config import settings
from app.services.meeting_providers.base import Account, ProviderAuthError, ProviderError, Tokens


class NotFoundExternally(ProviderError):
    """The event is no longer in the merchant's calendar (deleted there)."""

    def __init__(self):
        super().__init__("The event was deleted from the connected calendar", code="missing_externally")


def call(session, method: str, url: str, *, headers=None, data=None, json=None, params=None, expect_json: bool = True, auth_statuses=(401,)):
    try:
        response = (session or requests).request(method, url, headers=headers, data=data, json=json, params=params, timeout=settings.MEETING_PROVIDER_TIMEOUT_SECONDS)
    except requests.Timeout:
        raise ProviderError("The calendar provider did not answer in time", code="provider_timeout", retryable=True)
    except requests.RequestException as exc:
        raise ProviderError(f"Could not reach the calendar provider: {type(exc).__name__}", code="network_error", retryable=True)
    status = response.status_code
    if status in auth_statuses:
        raise ProviderAuthError("The calendar no longer accepts this connection. Reconnect it")
    if status in (404, 410):
        raise NotFoundExternally()
    if status == 429 or status >= 500:
        raise ProviderError("The calendar provider is busy. Try again shortly", code="provider_unavailable", retryable=True)
    try:
        body = response.json() if response.content else {}
    except ValueError:
        body = {}
    if status >= 400:
        error = body.get("error") if isinstance(body, dict) else None
        message = (error.get("message") if isinstance(error, dict) else None) or (body.get("error_description") if isinstance(body, dict) else None)
        raise ProviderError(message or f"The calendar provider refused the request ({status})",
                            code="invalid_id" if _is_invalid_id(error, message) else "provider_rejected")
    return body if expect_json else {}


def _is_invalid_id(error, message: str | None) -> bool:
    """An id the provider cannot even parse, typically one issued by the other provider. It answers 400, not 404.
    Graph: ErrorInvalidIdMalformed, "The Id is invalid."; Google: "Invalid resource id value."."""
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    text = (message or "").lower()
    return code.startswith("ErrorInvalidId") or "id is invalid" in text or "id is malformed" in text or "invalid resource id" in text


@dataclass
class CalendarEntry:
    key: str                         # stable per appointment / session: makes a repeated create safe
    title: str
    start_utc: datetime              # naive UTC
    end_utc: datetime
    description: str | None = None
    location: str | None = None
    generation: str | None = None    # set when an entry that was once written is created again (removed, then wanted back)


class CalendarProvider:
    key = label = ""
    authorize, token = "", ""
    scopes = ""
    required_scopes: tuple[str, ...] = ()        # must all be granted, or the connection is refused

    def __init__(self, client_id: str | None = None, client_secret: str | None = None, session=None):
        self.client_id, self.client_secret, self.session = client_id or "", client_secret or "", session

    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @staticmethod
    def _headers(tokens: Tokens) -> dict:
        return {"Authorization": f"Bearer {tokens.access_token}", "Content-Type": "application/json"}

    def _tokens(self, body: dict, keep_refresh: str | None = None) -> Tokens:
        return Tokens(access_token=body["access_token"], refresh_token=body.get("refresh_token") or keep_refresh,
                      expires_at=datetime.utcnow() + timedelta(seconds=int(body.get("expires_in") or 3600)), scope=body.get("scope"))

    def refresh(self, refresh_token: str) -> Tokens:
        try:
            body = call(self.session, "POST", self.token, auth_statuses=(), data=self._refresh_body(refresh_token))
        except ProviderError as exc:
            if exc.code == "provider_rejected":                # invalid_grant: access removed by the merchant, or expired
                raise ProviderAuthError("The calendar connection expired. Reconnect it")
            raise
        return self._tokens(body, keep_refresh=refresh_token)


class GoogleCalendar(CalendarProvider):
    required_scopes = ("https://www.googleapis.com/auth/calendar.events", "https://www.googleapis.com/auth/calendar.calendarlist.readonly")
    key, label = "google", "Google Calendar"
    authorize, token = "https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token"
    scopes = ("https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.calendarlist.readonly "
              "https://www.googleapis.com/auth/userinfo.email")
    api = "https://www.googleapis.com/calendar/v3"

    def __init__(self, session=None):
        client_id, client_secret, _source = credentials("google")
        super().__init__(client_id, client_secret, session)

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        return f"{self.authorize}?" + urlencode({"client_id": self.client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": self.scopes,
                                                 "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state})

    def exchange_code(self, code: str, redirect_uri: str) -> tuple[Tokens, Account]:
        body = call(self.session, "POST", self.token, auth_statuses=(), data={"code": code, "client_id": self.client_id, "client_secret": self.client_secret,
                                                                              "redirect_uri": redirect_uri, "grant_type": "authorization_code"})
        tokens = self._tokens(body)
        info = call(self.session, "GET", "https://www.googleapis.com/oauth2/v2/userinfo", headers=self._headers(tokens))
        return tokens, Account(account_id=info.get("id"), email=info.get("email"), name=info.get("name"))

    def _refresh_body(self, refresh_token: str) -> dict:
        return {"refresh_token": refresh_token, "client_id": self.client_id, "client_secret": self.client_secret, "grant_type": "refresh_token"}

    def list_calendars(self, tokens: Tokens) -> list[dict]:
        body = call(self.session, "GET", f"{self.api}/users/me/calendarList", headers=self._headers(tokens), params={"minAccessRole": "writer"})
        return [{"id": c.get("id"), "name": c.get("summary"), "primary": bool(c.get("primary"))} for c in body.get("items", [])]

    @staticmethod
    def event_id(key: str) -> str:
        """Google lets the caller choose the event id (letters a-v and digits): a repeated create of the same entry is then refused (409), never duplicated."""
        return "inv" + "".join(ch for ch in key.lower() if ch in "0123456789abcdefghijklmnopqrstuv")[:900]

    @staticmethod
    def _body(entry: CalendarEntry) -> dict:
        return {"summary": entry.title, "description": entry.description or "", "location": entry.location or "",
                "start": {"dateTime": entry.start_utc.strftime("%Y-%m-%dT%H:%M:%SZ")}, "end": {"dateTime": entry.end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")}}

    def _events(self, calendar_id: str | None) -> str:
        return f"{self.api}/calendars/{quote(calendar_id or 'primary', safe='')}/events"

    def create(self, tokens: Tokens, calendar_id: str | None, entry: CalendarEntry) -> str:
        event_id = self.event_id(entry.key)
        try:
            body = call(self.session, "POST", self._events(calendar_id), headers=self._headers(tokens), json={"id": event_id, **self._body(entry)})
            return body.get("id") or event_id
        except ProviderError as exc:
            if "already exists" in exc.message.lower() or "duplicate" in exc.message.lower():     # created earlier (a retry): update it instead
                self.update(tokens, calendar_id, event_id, entry, restore=True)        # Google keeps a deleted event, cancelled, under the same id
                return event_id
            raise

    def update(self, tokens: Tokens, calendar_id: str | None, external_id: str, entry: CalendarEntry, *, restore: bool = False) -> None:
        """A deleted Google event still answers, as `cancelled`, and a PATCH to it succeeds without showing it again. So: with `restore` it is set back
        to confirmed; without, a cancelled event means somebody deleted it in Google and is reported as such, never brought back silently."""
        url, body = f"{self._events(calendar_id)}/{quote(external_id, safe='')}", self._body(entry)
        if restore:
            body["status"] = "confirmed"
        elif call(self.session, "GET", url, headers=self._headers(tokens)).get("status") == "cancelled":
            raise NotFoundExternally()
        call(self.session, "PATCH", url, headers=self._headers(tokens), json=body)

    def locate(self, tokens: Tokens, calendar_id: str | None, external_id: str) -> tuple[str, str] | None:
        """(calendar, id) of an event that is not in the expected calendar but in another one of the account. A cancelled (deleted) event does not count."""
        for calendar in self.list_calendars(tokens):
            try:
                found = call(self.session, "GET", f"{self._events(calendar['id'])}/{quote(external_id, safe='')}", headers=self._headers(tokens))
            except NotFoundExternally:
                continue
            if found.get("status") != "cancelled":
                return calendar["id"], external_id
        return None

    def delete(self, tokens: Tokens, calendar_id: str | None, external_id: str) -> None:
        try:
            call(self.session, "DELETE", f"{self._events(calendar_id)}/{quote(external_id, safe='')}", headers=self._headers(tokens), expect_json=False)
        except NotFoundExternally:
            return                                                      # already gone
        except ProviderError as exc:
            if exc.code != "invalid_id":                                # not an id of this calendar: nothing of ours to delete
                raise


class OutlookCalendar(CalendarProvider):
    key, label = "microsoft", "Microsoft Outlook"
    scopes = "offline_access User.Read Calendars.ReadWrite"
    api = "https://graph.microsoft.com/v1.0"

    def __init__(self, session=None):
        client_id, client_secret, _source = credentials("microsoft")
        super().__init__(client_id, client_secret, session)
        tenant = (settings.MICROSOFT_CALENDAR_TENANT or settings.MICROSOFT_TENANT or "common").strip()
        self.authorize = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize"
        self.token = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        return f"{self.authorize}?" + urlencode({"client_id": self.client_id, "response_type": "code", "redirect_uri": redirect_uri, "response_mode": "query",
                                                 "scope": self.scopes, "state": state, "prompt": "select_account"})

    def exchange_code(self, code: str, redirect_uri: str) -> tuple[Tokens, Account]:
        body = call(self.session, "POST", self.token, auth_statuses=(), data={"client_id": self.client_id, "client_secret": self.client_secret, "code": code,
                                                                              "redirect_uri": redirect_uri, "grant_type": "authorization_code", "scope": self.scopes})
        tokens = self._tokens(body)
        me = call(self.session, "GET", f"{self.api}/me", headers=self._headers(tokens))
        return tokens, Account(account_id=me.get("id"), email=me.get("mail") or me.get("userPrincipalName"), name=me.get("displayName"))

    def _refresh_body(self, refresh_token: str) -> dict:
        return {"client_id": self.client_id, "client_secret": self.client_secret, "refresh_token": refresh_token, "grant_type": "refresh_token", "scope": self.scopes}

    def list_calendars(self, tokens: Tokens) -> list[dict]:
        body = call(self.session, "GET", f"{self.api}/me/calendars", headers=self._headers(tokens))
        return [{"id": c.get("id"), "name": c.get("name"), "primary": bool(c.get("isDefaultCalendar"))} for c in body.get("value", []) if c.get("canEdit", True)]

    @staticmethod
    def _body(entry: CalendarEntry) -> dict:
        return {"subject": entry.title, "body": {"contentType": "text", "content": entry.description or ""}, "location": {"displayName": entry.location or ""},
                "start": {"dateTime": entry.start_utc.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"},
                "end": {"dateTime": entry.end_utc.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}}

    def create(self, tokens: Tokens, calendar_id: str | None, entry: CalendarEntry) -> str:
        url = f"{self.api}/me/calendars/{quote(calendar_id, safe='')}/events" if calendar_id else f"{self.api}/me/events"
        body = call(self.session, "POST", url, headers=self._headers(tokens), json={**self._body(entry), "transactionId": self.transaction_id(entry)})   # no duplicate on retry
        return body["id"]

    @staticmethod
    def transaction_id(entry: CalendarEntry) -> str:
        """The same for every retry of one creation; different when a removed entry is created again, so Graph does not treat it as the old request."""
        suffix = f"-{entry.generation}" if entry.generation else ""
        return entry.key[: 200 - len(suffix)] + suffix

    def update(self, tokens: Tokens, calendar_id: str | None, external_id: str, entry: CalendarEntry, *, restore: bool = False) -> None:
        call(self.session, "PATCH", f"{self.api}/me/events/{quote(external_id, safe='')}", headers=self._headers(tokens), json=self._body(entry))

    def delete(self, tokens: Tokens, calendar_id: str | None, external_id: str) -> None:
        try:
            call(self.session, "DELETE", f"{self.api}/me/events/{quote(external_id, safe='')}", headers=self._headers(tokens), expect_json=False)
        except NotFoundExternally:
            return
        except ProviderError as exc:
            if exc.code != "invalid_id":
                raise


def credentials(key: str) -> tuple[str, str, str]:
    """(client id, client secret, source). The calendar app's ID and secret are used only as a PAIR: when both are set they are the calendar app
    ("own"); otherwise the meeting app's pair ("meeting_app"); an ID from one app is never combined with the secret of the other."""
    own = {"google": (settings.GOOGLE_CALENDAR_CLIENT_ID, settings.GOOGLE_CALENDAR_CLIENT_SECRET),
           "microsoft": (settings.MICROSOFT_CALENDAR_CLIENT_ID, settings.MICROSOFT_CALENDAR_CLIENT_SECRET)}[key]
    shared = {"google": (settings.GOOGLE_MEET_CLIENT_ID, settings.GOOGLE_MEET_CLIENT_SECRET),
              "microsoft": (settings.MICROSOFT_CLIENT_ID, settings.MICROSOFT_CLIENT_SECRET)}[key]
    if all(v.strip() for v in own):
        return own[0].strip(), own[1].strip(), "own"
    if all(v.strip() for v in shared):
        return shared[0].strip(), shared[1].strip(), "meeting_app"
    return "", "", "none"


PROVIDERS = {"google": GoogleCalendar, "microsoft": OutlookCalendar}
LABELS = {"google": "Google Calendar", "microsoft": "Microsoft Outlook"}


def get_provider(key: str) -> CalendarProvider:
    if key not in PROVIDERS:
        raise ValueError(f"Unknown calendar provider: {key}")
    return PROVIDERS[key]()
