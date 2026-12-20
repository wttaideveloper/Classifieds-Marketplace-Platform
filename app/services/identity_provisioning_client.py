"""The Identity calls that provisioning needs, from its published API (GET /openapi.json on the admin API).

Unlike the lookups in invigorate_auth_client, a failure here RAISES: an empty tenant list that was really an error would lead to a second organisation.
"""
from __future__ import annotations

import logging
from uuid import UUID

import requests

from app.core.config import settings
from app.services.invigorate_auth_client import _extract_items

logger = logging.getLogger(__name__)
TIMEOUT_SECONDS = 20


class IdentityError(Exception):
    """`retryable` = trying again later, unchanged, could work."""

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


def _reason(response) -> str:
    """Identity's own words for a refusal. Only messages and field names: a validation error also echoes what was sent (e-mail, phone)."""
    try:
        detail = response.json().get("detail")
    except Exception:
        return ""
    if isinstance(detail, str):
        return detail[:200]
    if isinstance(detail, list):
        return "; ".join(f"{'.'.join(str(p) for p in item.get('loc', []))}: {item.get('msg', '')}" for item in detail if isinstance(item, dict))[:200]
    return ""


def _call(method: str, path: str, access_token: str | None, *, params: dict | None = None, body: dict | None = None):
    base = settings.invigorate_admin_api_base_url
    headers: dict = {}
    if settings.INVIGORATE_INTERNAL_API_KEY.strip():
        headers["X-Internal-Api-Key"] = settings.INVIGORATE_INTERNAL_API_KEY.strip()
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    if not base or not headers:
        raise IdentityError("The identity service is not configured: set INVIGORATE_INTERNAL_API_KEY, or retry as a signed-in Super Admin")
    try:
        response = requests.request(method, f"{base}{path}", headers=headers, params=params, json=body, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        logger.error("Identity %s %s failed (%s)", method, path, type(exc).__name__)
        raise IdentityError(f"The identity service could not be reached ({type(exc).__name__})") from None
    code = response.status_code
    if code >= 400:
        logger.error("Identity %s %s -> HTTP %s", method, path, code)
        # 401/403: a missing or expired credential. 404/409/429 and 5xx can clear up. Anything else will be refused again.
        raise IdentityError(f"The identity service answered HTTP {code} to {method} {path}. {_reason(response)}".strip(),
                            retryable=code >= 500 or code in (401, 403, 404, 408, 409, 429))
    try:
        return response.json()
    except ValueError:
        raise IdentityError(f"The identity service sent an unreadable answer to {method} {path}") from None


def _items(path: str, access_token: str | None, *, params: dict | None = None) -> list[dict]:
    items = _extract_items(_call("GET", path, access_token, params=params))
    if items is None:
        raise IdentityError(f"The identity service sent an unexpected answer to GET {path}")
    return items


def find_user(user_id: UUID, access_token: str | None) -> dict | None:
    """The account with this application user id (`id`), with its sign-in `email`."""
    wanted = str(user_id).lower()
    return next((u for u in _items("/api/v1/internal/users", access_token) if str(u.get("id", "")).lower() == wanted), None)


def find_tenant_by_slug(slug: str, access_token: str | None) -> dict | None:
    tenants = _items("/api/v1/internal/tenants", access_token, params={"include_deleted": "true"})
    return next((t for t in tenants if str(t.get("slug", "")).lower() == slug), None)


def create_tenant(payload: dict, access_token: str | None) -> dict:
    """POST /api/v1/internal/tenants: the organisation, with its owner invited. Returns `data.tenant`."""
    answer = _call("POST", "/api/v1/internal/tenants", access_token, body=payload)
    data = answer.get("data") if isinstance(answer, dict) else None
    tenant = data.get("tenant") if isinstance(data, dict) else None
    if not isinstance(tenant, dict) or not tenant.get("id"):
        raise IdentityError("The identity service did not say which organisation it created")
    return tenant


def tenant_members(tenant_id: UUID, access_token: str | None) -> list[dict]:
    return _items(f"/api/v1/internal/tenants/{tenant_id}/users", access_token)
