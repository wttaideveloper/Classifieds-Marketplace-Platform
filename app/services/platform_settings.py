"""Platform settings kept in the database (pay_platform_settings), with the server settings as the fallback.

    base_currency   {"code": "INR"}                                                   falls back to PAYMENT_BASE_CURRENCY
    rate_provider   {"provider": "frankfurter" | "manual", "api_url", "refresh_minutes", "max_age_hours"}
                                                                                       falls back to EXCHANGE_RATE_API_URL, PAYMENT_JOBS_INTERVAL_SECONDS,
                                                                                       EXCHANGE_RATE_MAX_AGE_HOURS

Many places ask for the base currency without a database session, so the values live in a per-worker cache that never opens a session itself:
it is filled at start-up (load_at_startup), refreshed by `sync(db)` from the calls that already have a session (pricing, the currency and settlement
endpoints, the rate refresh) once it is older than CACHE_SECONDS, and updated at once in the worker that makes a change. Other workers see a change
within CACHE_SECONDS of their next priced request.
"""
from __future__ import annotations

import logging
import threading
import time

from sqlalchemy.orm import Session

from app.core.config import settings

logger = logging.getLogger(__name__)

CACHE_SECONDS = 30
RATE_PROVIDERS = ("frankfurter", "manual")
_cache: dict[str, tuple[float, dict | None]] = {}
_lock = threading.Lock()


KEYS = ("base_currency", "rate_provider", "gateway_health", "tax_provider")


def _read(db: Session, key: str) -> dict | None:
    from app.models.commerce_config_model import PlatformSetting

    with db.begin_nested():                 # a missing table (migration not applied) must not spoil the caller's transaction
        row = db.get(PlatformSetting, key)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else None


def sync(db: Session, *, force: bool = False) -> None:
    """Refresh the cached settings from the database when they are older than CACHE_SECONDS (or always, with force)."""
    now = time.monotonic()
    for key in KEYS:
        with _lock:
            hit = _cache.get(key)
        if not force and hit is not None and now - hit[0] < CACHE_SECONDS:
            continue
        try:
            value = _read(db, key)
        except Exception:
            logger.debug("platform setting %s could not be read", key, exc_info=True)
            value = hit[1] if hit is not None else None
        with _lock:
            _cache[key] = (now, value)


def load_at_startup() -> None:
    try:
        from app.db.database import SessionLocal

        with SessionLocal() as db:
            sync(db, force=True)
    except Exception:
        logger.warning("platform settings could not be loaded at start-up; the server settings are used until they can be", exc_info=True)


def get(key: str, db: Session | None = None) -> dict | None:
    """The cached value (never opens a session). With `db`, the cache is refreshed first if it is stale."""
    if db is not None:
        sync(db)
    with _lock:
        hit = _cache.get(key)
    return hit[1] if hit is not None else None


def put(db: Session, key: str, value: dict, actor_id: str | None) -> None:
    from app.models.commerce_config_model import PlatformSetting

    row = db.get(PlatformSetting, key)
    if row is None:
        db.add(PlatformSetting(key=key, value=value, updated_by=actor_id))
    else:
        row.value, row.updated_by = value, actor_id
    with _lock:
        _cache[key] = (time.monotonic(), dict(value))       # this worker sees the change at once


def forget(key: str | None = None) -> None:
    with _lock:
        if key is None:
            _cache.clear()
        else:
            _cache.pop(key, None)


def base_currency_code() -> str:
    stored = get("base_currency") or {}
    return (stored.get("code") or settings.PAYMENT_BASE_CURRENCY or "INR").strip().upper()


def rate_provider(db: Session | None = None) -> dict:
    stored = get("rate_provider", db) or {}
    return {
        "provider": stored.get("provider") or "frankfurter",
        "api_url": stored.get("api_url") or settings.EXCHANGE_RATE_API_URL,
        "refresh_minutes": int(stored.get("refresh_minutes") or max(settings.PAYMENT_JOBS_INTERVAL_SECONDS // 60, 1)),
        "max_age_hours": int(stored.get("max_age_hours") or settings.EXCHANGE_RATE_MAX_AGE_HOURS),
        "source": "database" if stored else "server settings",
    }
