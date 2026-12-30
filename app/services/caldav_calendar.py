"""CalDAV (RFC 4791) adapter for one-way merchant calendar sync: Apple iCloud Calendar and other CalDAV servers.

It offers what the sync asks of GoogleCalendar / OutlookCalendar (list_calendars, create, update, delete). The sign-in is a user name and an app password,
held in Tokens.access_token. A calendar id is the calendar's address; an external id is the file name of the entry inside that calendar.

Written from the RFCs and Apple's documented sign-in, and tested against a fake server only: run it against real accounts before relying on it.
"""
from __future__ import annotations

import base64
import hashlib
import logging
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

from app.core.config import settings
from app.services import safe_http
from app.services.calendar_invites import _escape, _fmt, _fold, _now
from app.services.calendar_providers import CalendarEntry, NotFoundExternally
from app.services.meeting_providers.base import ProviderAuthError, ProviderError, Tokens

logger = logging.getLogger(__name__)

KEY = "caldav"
_DAV, _CAL = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}"
_UID_DOMAIN = "@invigoratehealth"
_MAX_REDIRECTS = 4
_REFUSED = "The calendar server did not accept the user name and app password. Reconnect it"
_STEPS = {"d:current-user-principal": "sign_in", "c:calendar-home-set": "find_calendar_home"}      # the property asked for -> the step, for diagnostics


def _propfind_body(*props: str) -> bytes:
    return ('<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
            + "".join(f"<{p}/>" for p in props) + "</d:prop></d:propfind>").encode()


def _parse(content: bytes) -> ElementTree.Element:
    # a server's answer is untrusted: no document type, so no entity expansion
    if b"<!DOCTYPE" in content or b"<!ENTITY" in content:
        raise ProviderError("The calendar server sent an answer that cannot be read", code="provider_rejected")
    try:
        return ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError, LookupError):
        raise ProviderError("The address did not answer like a CalDAV server", code="not_caldav")


def _found(response: ElementTree.Element):
    """The properties of one <response> that the server actually returned (status 200)."""
    for stat in response.findall(f"{_DAV}propstat"):
        status = (stat.findtext(f"{_DAV}status") or "").split()
        if len(status) > 1 and status[1] == "200":
            yield from stat.findall(f"{_DAV}prop/*")


class CalDavCalendar:
    key, label = KEY, "CalDAV calendar"

    def __init__(self, server_url: str, username: str):
        self.server_url, self.username = server_url, username
        self.host = (urlsplit(server_url).hostname or "").lower()

    def configured(self) -> bool:
        return True

    # ------------------------------------------------------------------ transport

    def _allowed_host(self, url: str) -> bool:
        """The password goes only to the server the admin named. iCloud spreads accounts over pNN-caldav.icloud.com, so those count as the same."""
        host = (urlsplit(url).hostname or "").lower()
        return host == self.host or (self.host.endswith(".icloud.com") and host.endswith(".icloud.com"))

    def _request(self, method: str, url: str, tokens: Tokens, *, headers: dict | None = None, body: bytes | None = None) -> tuple[safe_http.Response, str]:
        """(answer, the address that gave it). Follows redirects itself, checking each one."""
        auth = base64.b64encode(f"{self.username}:{tokens.access_token}".encode()).decode()
        for redirects in range(_MAX_REDIRECTS + 1):
            if not self._allowed_host(url):
                raise ProviderError("The server sends us to another address. Enter that address as the server address instead", code="url_not_allowed")
            try:
                response = safe_http.send(method, url, headers={"Authorization": f"Basic {auth}", "User-Agent": "InvigorateHealth-CalendarSync/1.0",
                                                                **(headers or {})}, body=body, timeout=settings.MEETING_PROVIDER_TIMEOUT_SECONDS)
            except safe_http.AddressNotAllowed as exc:
                raise ProviderError(str(exc), code="url_not_allowed")
            except safe_http.Unreachable as exc:
                raise ProviderError(str(exc), code="provider_timeout" if exc.timeout else "network_error", retryable=True)
            if response.status in (301, 302, 307, 308) and response.headers.get("location"):
                url = urljoin(url, response.headers["location"])
                continue
            if response.status >= 400 and response.status not in (404, 405, 409, 410, 412):
                # host only: the path holds the account number, and the user name and password are never written
                logger.warning("caldav refused method=%s host=%s status=%s redirects=%s", method, urlsplit(url).hostname, response.status, redirects)
            if response.status == 401:
                raise self._at(ProviderAuthError(_REFUSED), url, response.status)
            if response.status == 429 or (response.status >= 500 and response.status != 501):     # 501: no CalDAV at this address
                raise self._at(ProviderError("The calendar server is busy. Try again shortly", code="provider_unavailable", retryable=True), url, response.status)
            return response, url
        raise ProviderError("The server redirects too many times", code="not_caldav")

    @staticmethod
    def _at(error: ProviderError, url: str, status: int) -> ProviderError:
        """Notes which server answered what, so that a refusal can be traced."""
        error.diagnostics = {"host": urlsplit(url).hostname, "http_status": status}
        return error

    def _propfind(self, url: str, tokens: Tokens, depth: str, *props: str) -> tuple[list[ElementTree.Element], str] | None:
        """The <response> elements and the address they are relative to; None when there is nothing at this address."""
        step = _STEPS.get(props[0], "list_calendars")
        try:
            response, url = self._request("PROPFIND", url, tokens, headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"}, body=_propfind_body(*props))
        except ProviderError as exc:
            exc.diagnostics = {"step": step, **getattr(exc, "diagnostics", {})}
            raise
        if response.status in (404, 405, 501):
            return None
        if response.status != 207:
            error = self._at(ProviderError(f"The address did not answer like a CalDAV server ({response.status})", code="not_caldav"), url, response.status)
            error.diagnostics["step"] = step
            raise error
        return _parse(response.content).findall(f"{_DAV}response"), url

    def _href_of(self, found, tag: str) -> str | None:
        responses, base = found
        for response in responses:
            for prop in _found(response):
                if prop.tag == tag:
                    href = (prop.findtext(f"{_DAV}href") or "").strip()
                    if href:
                        return urljoin(base, href)
        return None

    # ------------------------------------------------------------------ calendars

    def _home(self, tokens: Tokens) -> str:
        principal = None
        # the address typed, then the standard well-known address, then /principals/ (Zoho answers only there)
        addresses = [self.server_url] + [urljoin(self.server_url, path) for path in ("/.well-known/caldav", "/principals/")]
        for url in dict.fromkeys(addresses):
            try:
                found = self._propfind(url, tokens, "0", "d:current-user-principal")
            except ProviderError as exc:
                # a web page at the address, or (for our own guesses) a forward to a place the password may not go: try the next one
                if exc.code != "not_caldav" and not (exc.code == "url_not_allowed" and url != self.server_url):
                    raise
                found = None
            principal = found and self._href_of(found, f"{_DAV}current-user-principal")
            if principal:
                break
        if not principal:
            raise ProviderError("No CalDAV account was found at this address. Check the server address", code="not_caldav")
        found = self._propfind(principal, tokens, "0", "c:calendar-home-set")
        home = found and self._href_of(found, f"{_CAL}calendar-home-set")
        if not home:
            raise ProviderError("The server has no calendars for this account", code="not_caldav")
        return home

    def list_calendars(self, tokens: Tokens) -> list[dict]:
        """The calendars that take events and can be written to. The first is the default."""
        found = self._propfind(self._home(tokens), tokens, "1", "d:resourcetype", "d:displayname", "c:supported-calendar-component-set",
                               "d:current-user-privilege-set")
        if found is None:
            raise ProviderError("The server has no calendars for this account", code="not_caldav")
        responses, base = found
        calendars = []
        for response in responses:
            href = (response.findtext(f"{_DAV}href") or "").strip()
            props = {prop.tag: prop for prop in _found(response)}
            kind = props.get(f"{_DAV}resourcetype")
            if not href or kind is None or kind.find(f"{_CAL}calendar") is None:
                continue
            components = props.get(f"{_CAL}supported-calendar-component-set")
            if components is not None and len(components) and "VEVENT" not in {c.get("name") for c in components}:
                continue                                                        # a reminders / task list
            privileges = props.get(f"{_DAV}current-user-privilege-set")
            if privileges is not None and not any(p.tag in (f"{_DAV}write", f"{_DAV}write-content", f"{_DAV}bind", f"{_DAV}all")
                                                  for granted in privileges for p in granted):
                continue                                                        # shared with them read only
            url = urljoin(base, href)
            if len(url) > 255 or not self._allowed_host(url):
                continue
            display = props.get(f"{_DAV}displayname")
            name = (display.text or "").strip() if display is not None else ""
            calendars.append({"id": url, "name": name or unquote(url.rstrip("/").rsplit("/", 1)[-1]), "primary": not calendars})
        return calendars

    # ------------------------------------------------------------------ entries

    def _target(self, tokens: Tokens, calendar_id: str | None) -> str:
        if not calendar_id:
            calendars = self.list_calendars(tokens)
            if not calendars:
                raise ProviderError("No calendar in this account can be written to", code="calendar_missing")
            calendar_id = calendars[0]["id"]
        return calendar_id.rstrip("/") + "/"

    @staticmethod
    def _ics(name: str, entry: CalendarEntry) -> bytes:
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Invigorate Health//Calendar Sync//EN", "CALSCALE:GREGORIAN", "BEGIN:VEVENT",
                 f"UID:{name.removesuffix('.ics')}{_UID_DOMAIN}", f"DTSTAMP:{_fmt(_now())}", f"DTSTART:{_fmt(entry.start_utc)}", f"DTEND:{_fmt(entry.end_utc)}",
                 f"SUMMARY:{_escape(entry.title)}"]
        if entry.description:
            lines.append(f"DESCRIPTION:{_escape(entry.description)}")
        if entry.location:
            lines.append(f"LOCATION:{_escape(entry.location)}")
        lines += ["TRANSP:OPAQUE", "END:VEVENT", "END:VCALENDAR"]
        return ("\r\n".join(_fold(line) for line in lines) + "\r\n").encode("utf-8")

    def _put(self, tokens: Tokens, url: str, body: bytes, condition: dict) -> int:
        response, _ = self._request("PUT", url, tokens, headers={"Content-Type": "text/calendar; charset=utf-8", **condition}, body=body)
        return response.status

    @staticmethod
    def _refused(status: int) -> ProviderError:
        return ProviderError(f"The calendar server refused the entry ({status})", code="provider_rejected")

    @staticmethod
    def _split(external_id: str) -> tuple[str, str]:
        """(file name on the server, the name the UID was made from). They differ when the server stored the entry under a name of its own."""
        name, _, made_from = external_id.partition("|")
        return name, made_from or name

    def _by_uid(self, tokens: Tokens, calendar: str, made_from: str) -> str | None:
        """The file name of the entry with our UID in this calendar, or None. A server may rename what it stores."""
        uid = f"{made_from.removesuffix('.ics')}{_UID_DOMAIN}"
        body = ('<?xml version="1.0" encoding="utf-8"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:getetag/></d:prop>'
                '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"><c:prop-filter name="UID">'
                f'<c:text-match collation="i;octet">{uid}</c:text-match></c:prop-filter></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>').encode()
        response, url = self._request("REPORT", calendar, tokens, headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"}, body=body)
        if response.status != 207:
            return None
        for found in _parse(response.content).findall(f"{_DAV}response"):
            href = urljoin(url, (found.findtext(f"{_DAV}href") or "").strip())
            name = href.rsplit("/", 1)[-1]
            if name and any(True for _ in _found(found)) and self._allowed_host(href):
                return name
        return None

    def locate(self, tokens: Tokens, calendar_id: str | None, external_id: str) -> tuple[str, str] | None:
        """(calendar, external id) of an entry that is not where it was expected: under another name, or in another calendar of the account."""
        name, made_from = self._split(external_id)
        wanted = self._target(tokens, calendar_id)
        others = [c["id"] for c in self.list_calendars(tokens) if c["id"].rstrip("/") + "/" != wanted]
        for calendar in [wanted] + [c.rstrip("/") + "/" for c in others]:
            if calendar != wanted:                                   # the same name in another calendar: it was moved there
                if self._exists(tokens, calendar + name):
                    return calendar.rstrip("/") + "/", external_id
            found = self._by_uid(tokens, calendar, made_from)
            if found:
                return calendar, (found if found == made_from else f"{found}|{made_from}")
        return None

    def create(self, tokens: Tokens, calendar_id: str | None, entry: CalendarEntry) -> str:
        calendar = self._target(tokens, calendar_id)
        # the same entry always gets the same name, so a repeated create cannot make a second one; `generation` renames one that was removed and is wanted back
        name = hashlib.sha256(f"{calendar}|{entry.key}|{entry.generation or ''}".encode()).hexdigest()[:40] + ".ics"
        url, body = calendar + name, self._ics(name, entry)
        response, _ = self._request("PUT", url, tokens, headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}, body=body)
        status = response.status
        if status == 412:                                                       # written by an earlier try whose answer was lost
            status = self._put(tokens, url, body, {})
        if status in (404, 409, 410):
            raise ProviderError("The chosen calendar was not found on the server. Choose another one", code="calendar_missing")
        if status not in (200, 201, 204):
            raise self._refused(status)
        stored = urljoin(url, response.headers.get("location") or url)          # a server may say it keeps it under another name
        renamed = stored.rsplit("/", 1)[-1]
        return f"{renamed}|{name}" if renamed and renamed != name and stored.startswith(calendar) and len(renamed) + len(name) < 250 else name

    def update(self, tokens: Tokens, calendar_id: str | None, external_id: str, entry: CalendarEntry, *, restore: bool = False) -> None:
        """Replaces the entry. Gone from this calendar -> NotFoundExternally, also with `restore`: the sync then creates it anew."""
        name, made_from = self._split(external_id)
        url = self._target(tokens, calendar_id) + name
        body = self._ics(made_from, entry)                  # the UID never changes
        status = self._put(tokens, url, body, {"If-Match": "*"})
        if status == 412 and self._exists(tokens, url):     # a server that refuses `*` for an entry it has: a new one would be a second copy
            status = self._put(tokens, url, body, {})
        if status in (404, 409, 410, 412):
            raise NotFoundExternally()
        if status not in (200, 201, 204):
            raise self._refused(status)

    def _exists(self, tokens: Tokens, url: str) -> bool:
        response, _ = self._request("GET", url, tokens)
        if response.status == 200:
            return True
        if response.status in (404, 410):
            return False
        raise self._refused(response.status)                # unknown: writing a new entry could leave two

    def delete(self, tokens: Tokens, calendar_id: str | None, external_id: str) -> None:
        name, made_from = self._split(external_id)
        calendar = self._target(tokens, calendar_id)
        response, _ = self._request("DELETE", calendar + name, tokens)
        if response.status in (404, 410):
            renamed = self._by_uid(tokens, calendar, made_from)
            if renamed and renamed != name:
                response, _ = self._request("DELETE", calendar + renamed, tokens)
        if response.status not in (200, 202, 204, 404, 410):
            raise self._refused(response.status)
