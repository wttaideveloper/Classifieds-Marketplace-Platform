"""One way to call a provider's REST API and turn every failure into a ProviderError the meeting service understands."""
import logging

import requests

from app.core.config import settings
from app.services.meeting_providers.base import ProviderAuthError, ProviderError

logger = logging.getLogger(__name__)


def call(session, method: str, url: str, *, headers=None, data=None, json=None, params=None, auth=None, expect_json: bool = True, auth_statuses=(401,)):
    """Returns the decoded JSON body ({} when there is none). Never returns a token in an error message."""
    try:
        response = (session or requests).request(
            method, url, headers=headers, data=data, json=json, params=params, auth=auth, timeout=settings.MEETING_PROVIDER_TIMEOUT_SECONDS)
    except requests.ConnectTimeout:            # never sent, so repeating it is safe
        raise ProviderError("The meeting provider did not answer in time", code="provider_timeout", retryable=True)
    except requests.Timeout:
        raise ProviderError("The meeting provider did not answer in time", code="provider_timeout", retryable=True, ambiguous=True)
    except requests.RequestException as exc:
        raise ProviderError(f"Could not reach the meeting provider: {type(exc).__name__}", code="network_error", retryable=True, ambiguous=True)
    status = response.status_code
    if status >= 400:
        # the only place the provider's own answer is seen: keep it in the server log (never headers or bodies we sent)
        refused = _body(response)
        upstream = _upstream(response, refused)
        logger.warning("meeting provider refused %s %s: %s: %s", method, url.split("?")[0], upstream, _message(refused))
    if status in auth_statuses:
        raise ProviderAuthError()
    if status == 429 or status >= 500:
        raise ProviderError("The meeting provider is busy. Try again shortly", code="provider_unavailable", retryable=True, status=status, ambiguous=status >= 500)
    if status >= 400:
        raise ProviderError(_message(refused) or f"The meeting provider refused the request ({status})", code="provider_rejected", upstream=upstream, status=status)
    return _body(response) if expect_json else {}


def _body(response):
    try:
        return response.json() if response.content else {}
    except ValueError:
        return {}


def _upstream(response, body) -> str:
    """'403 Forbidden, request-id 1a2b': what support needs to look a refusal up with the provider."""
    body = body if isinstance(body, dict) else {}
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else error if isinstance(error, str) else body.get("code")
    inner = error.get("innerError") if isinstance(error, dict) else None
    request_id = (inner or {}).get("request-id") or (getattr(response, "headers", None) or {}).get("request-id")
    text = f"{response.status_code} {code}" if code else str(response.status_code)
    return f"{text}, request-id {request_id}" if request_id else text


def _message(body) -> str | None:
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if isinstance(error, dict):
        return error.get("message")
    return body.get("message") or body.get("error_description") or (error if isinstance(error, str) else None)
