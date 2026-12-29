"""The few Wise Platform API calls a balance conversion needs. Written from Wise's published API reference (version 2026Q4) and not yet run
against a real Wise account.

A `WiseError` with `definite=True` means Wise refused the request, so nothing happened. Anything else (timeout, 5xx, 429, 409) means we do not
know what happened. The token is sent in a header only, and is never logged or returned.
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal
from urllib.parse import urlsplit

import requests

from app.core.config import settings

logger = logging.getLogger(__name__)

HOSTS = {"sandbox": "https://api.wise-sandbox.com", "live": "https://api.wise.com"}
API_VERSION = "2026Q4"                          # every path below belongs to this version: without it in the address Wise answers 404
TIMEOUT_SECONDS = 20


class WiseError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str | None = None, definite: bool = False):
        super().__init__(message)
        self.message, self.status, self.code, self.definite = message, status, code, definite


def configured() -> bool:
    return bool(settings.WISE_API_TOKEN.strip())


def _message(body, status: int) -> tuple[str, str | None]:
    """Wise has no single error shape."""
    if isinstance(body, dict):
        errors = body.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            return str(errors[0].get("message") or errors[0].get("code") or status), str(errors[0].get("code") or body.get("code") or "") or None
        text = body.get("message") or body.get("error_description") or body.get("code") or body.get("error")
        if text:
            return str(text), str(body.get("code") or body.get("error") or "") or None
    return f"Wise answered {status}", None


class WiseClient:
    def __init__(self, token: str, base_url: str, session=None):
        self._token, self.base_url, self._session = token, base_url.rstrip("/"), session or requests

    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None, headers: dict | None = None):
        sent = {"Authorization": f"Bearer {self._token}", "Accept": "application/json", **(headers or {})}
        data = None
        if body is not None:
            sent["Content-Type"] = "application/json"
            data = json.dumps(body, default=float)
        try:
            response = self._session.request(method, f"{self.base_url}{path}", params=params, data=data, headers=sent, timeout=TIMEOUT_SECONDS,
                                             allow_redirects=False)
        except requests.RequestException as exc:
            raise WiseError(f"Wise could not be reached ({type(exc).__name__})") from exc
        status = response.status_code
        try:
            parsed = json.loads(response.text, parse_float=Decimal) if response.text else None
        except ValueError:
            parsed = None
        if not 200 <= status < 300:
            message, code = _message(parsed, status)
            logger.warning("wise refused %s %s: status=%s code=%s trace=%s", method, path.split("?")[0], status, code, response.headers.get("x-trace-id"))
            raise WiseError(message, status=status, code=code, definite=400 <= status < 500 and status not in (408, 409, 429))
        if parsed is None:
            raise WiseError("Wise sent an answer that cannot be read", status=status)
        return parsed

    def profiles(self) -> list[dict]:
        return self._call("GET", "/profiles")

    def balances(self, profile_id) -> list[dict]:
        return self._call("GET", f"/profiles/{profile_id}/balances", params={"types": "STANDARD,SAVINGS"})

    def eligibility(self, country: str) -> dict:
        return self._call("GET", "/multi-currency-account/eligibility", params={"country": country})

    def quote(self, profile_id, source_currency: str, target_currency: str, source_amount: Decimal) -> dict:
        return self._call("POST", f"/profiles/{profile_id}/quotes",
                          body={"sourceCurrency": source_currency, "targetCurrency": target_currency, "sourceAmount": source_amount, "payOut": "BALANCE",
                                "preferredPayIn": "BALANCE"})

    def convert(self, profile_id, quote_id: str, idempotence_uuid: str) -> dict:
        """Moves the money. The same idempotence uuid must be sent again when the same conversion is retried."""
        return self._call("POST", f"/profiles/{profile_id}/balance-movements", body={"quoteId": quote_id}, headers={"X-idempotence-uuid": idempotence_uuid})


def base_url() -> str:
    """WISE_API_BASE_URL, or Wise's host for WISE_MODE. An address that is only a host gets the API version; one with a path is used as it is."""
    url = (settings.WISE_API_BASE_URL.strip() or HOSTS[settings.WISE_MODE]).rstrip("/")
    return url if urlsplit(url).path else f"{url}/{API_VERSION}"


def new_client() -> WiseClient:
    return WiseClient(settings.WISE_API_TOKEN.strip(), base_url())
