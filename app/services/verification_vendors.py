"""Verification vendors (Super Admin only) and the automated checks run with them, on an individual provider's application.

    catalog    which vendors exist, the countries / professions / credential types and tracks each covers, test or production, settings, secrets.
               Secrets are encrypted and never returned: `secrets_set` says which are stored, sending a new value rotates it.
    checks     started per application and credential, run on a background thread, idempotent, retried by a person. Consent
               (`credential_verification`) is required when started and again when the data is about to be sent.
    advisory   a result never changes an application. Results recorded by hand stay separate (`source: manual`).
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.physician_model import PhysicianApplication, ProviderVerificationCheck, VerificationVendor, VerificationVendorAudit
from app.services import kyc_crypto, provider_verification
from app.services.verification_adapters import ADAPTERS, OUTCOMES, CheckRequest, VendorError

logger = logging.getLogger(__name__)

KIND = "vendor_check"
RETRYABLE = ("error", "unable_to_verify")


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _now() -> datetime:
    return datetime.utcnow()


def _actor(user: dict) -> UUID:
    return UUID(str(user["id"]))


def _audit(db: Session, vendor: str, action: str, actor_id, details: dict | None = None) -> None:
    db.add(VerificationVendorAudit(vendor=vendor, action=action, actor_id=actor_id, details=details))


# ---------------------------------------------------------------- the catalog

def _secrets(row: VerificationVendor) -> dict:
    return json.loads(kyc_crypto.decrypt_text(row.secrets, f"verification-vendor:{row.key}")) if row.secrets else {}


def _status(row: VerificationVendor) -> str:
    """ready | disabled | not_configured (no integration, or a required setting is missing)."""
    adapter = ADAPTERS.get(row.adapter)
    if adapter is None or not adapter.available():
        return "not_configured"
    stored = _secrets(row)
    if any(f["required"] and not (stored if f["secret"] else row.config or {}).get(f["key"]) for f in adapter.fields):
        return "not_configured"
    return "ready" if row.enabled else "disabled"


def view(row: VerificationVendor) -> dict:
    adapter = ADAPTERS.get(row.adapter)
    return {"vendor": row.key, "label": row.label, "kind": row.kind, "adapter": row.adapter, "status": _status(row), "enabled": bool(row.enabled), "mode": row.mode,
            "countries": row.countries or [], "professions": row.professions or [], "credential_types": row.credential_types or [],
            "credential_tracks": row.credential_tracks or [], "config": row.config or {}, "secrets_set": sorted(_secrets(row)),
            "fields": list(adapter.fields) if adapter else [], "shared_fields": list(adapter.shared_fields) if adapter else [],
            "limitations": row.limitations, "cost_note": row.cost_note, "last_tested_at": row.last_tested_at, "last_test_ok": row.last_test_ok,
            "last_test_message": row.last_test_message, "updated_at": row.updated_at}


def adapters() -> list[dict]:
    return [{"adapter": a.key, "label": a.label, "modes": list(a.modes), "fields": list(a.fields), "shared_fields": list(a.shared_fields)}
            for a in ADAPTERS.values() if a.available()]


def catalog(db: Session) -> dict:
    return {"items": [view(row) for row in db.query(VerificationVendor).order_by(VerificationVendor.key).all()], "adapters": adapters()}


def _get(db: Session, key: str) -> VerificationVendor:
    row = db.get(VerificationVendor, key)
    if row is None:
        raise _err(404, "VENDOR_NOT_FOUND", "There is no such verification vendor")
    return row


def _codes(values: list[str] | None, *, upper: bool = False) -> list[str]:
    cleaned = [str(v).strip() for v in values or [] if str(v).strip()]
    return list(dict.fromkeys(v.upper() if upper else v.lower() for v in cleaned))


def save(db: Session, user: dict, key: str, body) -> dict:
    """Create or change a vendor. Only the fields sent are changed; `secrets` are merged, a null value removes one."""
    if not re.fullmatch(r"[a-z0-9_]{2,40}", key):
        raise _err(422, "INVALID_VENDOR_KEY", "Use 2 to 40 small letters, digits or underscores")
    sent = body.model_fields_set
    row = db.get(VerificationVendor, key)
    created = row is None
    if created:
        if not body.label or not body.kind:
            raise _err(422, "INVALID_CONFIGURATION", "A new vendor needs a label and a kind")
        row = VerificationVendor(key=key, label=body.label, kind=body.kind, adapter="none", enabled=False, mode="test",
                                 countries=[], professions=[], credential_types=[], credential_tracks=[], config={})
    for name in ("label", "kind", "mode", "limitations", "cost_note", "enabled"):
        value = getattr(body, name)
        if name in sent and (value is not None or name in ("limitations", "cost_note")):
            setattr(row, name, value)
    if "countries" in sent:
        row.countries = _codes(body.countries, upper=True)
    if "professions" in sent:
        row.professions = _codes(body.professions)
    if "credential_types" in sent:
        row.credential_types = _codes(body.credential_types)
    if "credential_tracks" in sent:
        row.credential_tracks = _codes(body.credential_tracks)
    if "adapter" in sent and body.adapter and body.adapter != row.adapter:
        if body.adapter != "none" and (body.adapter not in ADAPTERS or not ADAPTERS[body.adapter].available()):
            raise _err(422, "UNKNOWN_ADAPTER", "There is no integration with that name on this server")
        row.adapter, row.config, row.secrets = body.adapter, {}, None          # settings of one integration mean nothing to another
    adapter = ADAPTERS.get(row.adapter)
    if adapter and row.mode not in adapter.modes:
        raise _err(422, "MODE_NOT_SUPPORTED", f"{adapter.label} only works in: {', '.join(adapter.modes)}")
    secret_keys = {f["key"] for f in adapter.fields if f["secret"]} if adapter else set()
    plain = {f["key"]: f for f in adapter.fields if not f["secret"]} if adapter else {}
    if "config" in sent:
        config = body.config or {}
        unknown = sorted(set(config) - set(plain))
        if unknown:
            raise _err(422, "INVALID_CONFIGURATION", f"Not a setting of this integration: {', '.join(unknown)}")
        for name, value in config.items():
            if plain[name].get("choices") and value not in plain[name]["choices"]:
                raise _err(422, "INVALID_CONFIGURATION", f"{name} must be one of: {', '.join(plain[name]['choices'])}")
        row.config = config
    rotated: list[str] = []
    if "secrets" in sent and body.secrets:
        unknown = sorted(set(body.secrets) - secret_keys)
        if unknown:
            raise _err(422, "INVALID_CONFIGURATION", f"Not a credential of this integration: {', '.join(unknown)}")
        stored = _secrets(row)
        for name, value in body.secrets.items():
            if value:
                stored[name] = value
            else:
                stored.pop(name, None)
            rotated.append(name)
        row.secrets = kyc_crypto.encrypt_text(json.dumps(stored), f"verification-vendor:{key}") if stored else None
    row.updated_by, row.updated_at = _actor(user), _now()
    if rotated or "config" in sent or "adapter" in sent or "mode" in sent:
        row.last_tested_at = row.last_test_ok = row.last_test_message = None       # the last test says nothing about the new settings
    db.add(row)
    _audit(db, key, "created" if created else "changed", _actor(user),
           {"fields": sorted(sent - {"secrets"}), "credentials_changed": sorted(rotated), "enabled": row.enabled, "mode": row.mode})
    db.commit()
    return view(row)


def test_vendor(db: Session, user: dict, key: str) -> dict:
    row = _get(db, key)
    adapter = ADAPTERS.get(row.adapter)
    if adapter is None or not adapter.available():
        raise _err(409, "VENDOR_NOT_CONFIGURED", "No integration is connected for this vendor")
    try:
        ok, message = True, adapter.test(dict(row.config or {}), _secrets(row), row.mode)
    except VendorError as exc:
        ok, message = False, str(exc)
    except Exception:
        logger.exception("connection test of verification vendor %s failed", key)
        ok, message = False, "The vendor could not be reached"
    row.last_tested_at, row.last_test_ok, row.last_test_message = _now(), ok, message[:255]
    _audit(db, key, "tested", _actor(user), {"ok": ok, "mode": row.mode})
    db.commit()
    return {"vendor": key, "ok": ok, "message": row.last_test_message, "mode": row.mode, "checked_at": row.last_tested_at}


def audit_list(db: Session, vendor: str | None, *, page: int, page_size: int) -> dict:
    query = db.query(VerificationVendorAudit)
    if vendor:
        query = query.filter(VerificationVendorAudit.vendor == vendor)
    rows = query.order_by(VerificationVendorAudit.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [{"vendor": r.vendor, "action": r.action, "actor_id": r.actor_id, "details": r.details or {}, "created_at": r.created_at} for r in rows],
            "total": query.count()}


# ---------------------------------------------------------------- checks

def _covers(row: VerificationVendor, application: PhysicianApplication, credential_type: str | None = None, track: str | None = None) -> str | None:
    """Why the vendor does not cover this, or None."""
    if row.countries and (application.country or "").upper() not in row.countries:
        return "country"
    if row.professions and (application.profession or "").lower() not in row.professions:
        return "profession"
    if credential_type and row.credential_types and credential_type not in row.credential_types:
        return "credential_type"
    if row.credential_tracks and credential_type and (track or "").lower() not in row.credential_tracks:
        return "credential_track"
    return None


def _consent(db: Session, application_id: UUID) -> dict:
    found = next(c for c in provider_verification.consents(db, application_id) if c["purpose"] == "credential_verification")
    return {"given": found["granted"], "given_at": found["granted_at"].isoformat() if found["granted_at"] else None, "notice_version": found["notice_version"]}


def check_view(row: ProviderVerificationCheck) -> dict:
    """One shape for both sources. A hand-recorded "inconclusive" is reported as unable_to_verify."""
    result = row.result or {}
    automated = row.kind == KIND
    consent = result.get("consent") or {"given": True, "given_at": result.get("consent_given_at"), "notice_version": result.get("consent_notice_version")}
    return {"check_id": row.id, "application_id": row.application_id, "source": "automated" if automated else "manual", "vendor": row.provider,
            "credential_type": row.credential_type, "credential_track": row.credential_track, "mode": row.mode, "test": row.mode == "test",
            "status": "unable_to_verify" if row.status == "inconclusive" else row.status, "reference_id": row.reference_id,
            "summary": result.get("summary") if automated else result.get("note"), "error": row.error, "consent": consent, "advisory": True,
            "requested_by": row.requested_by, "requested_at": row.created_at, "completed_at": row.completed_at, "attempt": row.attempt or 1,
            "retry_of": row.retry_of, "can_retry": automated and row.status in RETRYABLE}


def _expire(db: Session, rows: list[ProviderVerificationCheck]) -> None:
    """A check still pending long after it should have answered (the server restarted, or the vendor hung) is an error that can be retried."""
    limit = _now() - timedelta(seconds=settings.PROVIDER_VERIFICATION_TIMEOUT_SECONDS)
    stale = [r for r in rows if r.kind == KIND and r.status == "pending" and r.created_at < limit]
    for row in stale:
        row.status, row.error, row.completed_at = "error", "The check did not finish in time", _now()
    if stale:
        db.commit()


def _checks_of(db: Session, application_id: UUID) -> list[ProviderVerificationCheck]:
    rows = (db.query(ProviderVerificationCheck).filter(ProviderVerificationCheck.application_id == application_id,
                                                       ProviderVerificationCheck.kind.in_((KIND, "credential")))
            .order_by(ProviderVerificationCheck.created_at.desc()).limit(100).all())
    _expire(db, rows)
    return rows


def application_checks(db: Session, application: PhysicianApplication) -> dict:
    rows = _checks_of(db, application.id)
    vendors = []
    for vendor in db.query(VerificationVendor).order_by(VerificationVendor.key).all():
        if _covers(vendor, application):
            continue
        latest = next((r for r in rows if r.kind == KIND and r.provider == vendor.key), None)
        state = _status(vendor)
        vendors.append({"vendor": vendor.key, "label": vendor.label, "kind": vendor.kind, "availability": state, "mode": vendor.mode,
                        "status": latest.status if latest else (None if state == "ready" else "not_configured"),
                        "credential_types": vendor.credential_types or [], "credential_tracks": vendor.credential_tracks or []})
    return {"application_id": application.id, "advisory": True, "consent": _consent(db, application.id), "vendors": vendors, "items": [check_view(r) for r in rows]}


def one_check(db: Session, application_id: UUID, check_id: UUID) -> ProviderVerificationCheck:
    row = db.get(ProviderVerificationCheck, check_id)
    if row is None or row.application_id != application_id or row.kind not in (KIND, "credential"):
        raise _err(404, "CHECK_NOT_FOUND", "Check not found")
    _expire(db, [row])
    return row


def start(db: Session, user: dict, application: PhysicianApplication, *, vendor: str, credential_type: str, credential_track: str | None,
          idempotency_key: str | None, retry_of: ProviderVerificationCheck | None = None) -> dict:
    """Record a pending check and run it in the background. The same Idempotency-Key returns the same check."""
    track = (credential_track or "").strip().lower() or None
    key = (idempotency_key or "").strip()[:80] or None

    def same_request(existing: ProviderVerificationCheck) -> dict:
        if (existing.provider, existing.credential_type, existing.credential_track) != (vendor, credential_type, track):
            raise _err(409, "IDEMPOTENCY_KEY_REUSED", "That Idempotency-Key was used for a different check")
        return check_view(existing)

    def by_key():
        return (db.query(ProviderVerificationCheck).filter(ProviderVerificationCheck.application_id == application.id,
                                                           ProviderVerificationCheck.idempotency_key == key).first()) if key else None

    existing = by_key()
    if existing is not None:
        return same_request(existing)
    row = _get(db, vendor)
    state = _status(row)
    if state == "disabled":
        raise _err(409, "VENDOR_DISABLED", f"{row.label} is switched off")
    if state != "ready":
        raise _err(409, "VENDOR_NOT_CONFIGURED", f"{row.label} is not set up", check_status="not_configured")
    missing = _covers(row, application, credential_type, track)
    if missing:
        raise _err(409, "VENDOR_NOT_SUPPORTED", f"{row.label} does not cover this {missing.replace('_', ' ')}", reason=missing)
    consent = _consent(db, application.id)
    if not consent["given"]:
        raise _err(409, "CONSENT_REQUIRED", "The applicant has not agreed to credential verification", purpose="credential_verification")

    def pending():
        return (db.query(ProviderVerificationCheck).filter(ProviderVerificationCheck.application_id == application.id, ProviderVerificationCheck.kind == KIND,
                                                           ProviderVerificationCheck.provider == vendor, ProviderVerificationCheck.credential_type == credential_type,
                                                           ProviderVerificationCheck.status == "pending").first())

    running = pending()
    if running is not None:
        _expire(db, [running])
        if running.status == "pending":
            raise _err(409, "CHECK_IN_PROGRESS", "This check is already running", check_id=str(running.id))
    check = ProviderVerificationCheck(application_id=application.id, kind=KIND, status="pending", provider=vendor, credential_type=credential_type,
                                      credential_track=track, mode=row.mode, idempotency_key=key, requested_by=_actor(user), created_at=_now(),
                                      retry_of=retry_of.id if retry_of else None, attempt=(retry_of.attempt or 1) + 1 if retry_of else 1,
                                      result={"advisory": True, "consent": consent})
    db.add(check)
    try:
        db.flush()
    except IntegrityError:                                     # two requests at once
        db.rollback()
        existing = by_key()
        if existing is not None:
            return same_request(existing)
        running = pending()
        raise _err(409, "CHECK_IN_PROGRESS", "This check is already running", check_id=str(running.id) if running else None)
    provider_verification._event(db, application, "vendor_check_started", user, f"{vendor} {credential_type} mode={row.mode}")
    db.commit()
    answer = check_view(check)
    _dispatch(check.id)
    return answer


def retry(db: Session, user: dict, application: PhysicianApplication, check_id: UUID, *, idempotency_key: str | None) -> dict:
    previous = one_check(db, application.id, check_id)
    if previous.kind != KIND or previous.status not in RETRYABLE:
        raise _err(409, "NOT_RETRYABLE", "Only an automated check that ended in error or unable_to_verify can be retried")
    return start(db, user, application, vendor=previous.provider, credential_type=previous.credential_type, credential_track=previous.credential_track,
                 idempotency_key=idempotency_key, retry_of=previous)


def _shared_data(application: PhysicianApplication, fields: tuple[str, ...]) -> dict:
    return {name: (value.isoformat() if hasattr(value, "isoformat") else value) for name in fields if (value := getattr(application, name, None)) is not None}


def run(db: Session, check_id: UUID) -> None:
    """Ask the vendor and store the answer. Never changes the application."""
    check = db.get(ProviderVerificationCheck, check_id)
    if check is None or check.status != "pending":
        return
    application = db.get(PhysicianApplication, check.application_id)
    row = db.get(VerificationVendor, check.provider)
    status, reference, summary, error = "error", None, None, None
    try:
        if application is None or row is None or _status(row) != "ready" or row.mode != check.mode:
            error = "The vendor's settings changed before the check ran"
        elif not provider_verification.has_consent(db, application.id, "credential_verification"):
            status, error = "unable_to_verify", "The applicant withdrew consent before anything was sent"
        else:
            adapter = ADAPTERS[row.adapter]
            found = adapter.check(dict(row.config or {}), _secrets(row), row.mode,
                                  CheckRequest(check.credential_type, check.credential_track, _shared_data(application, adapter.shared_fields)))
            status, reference, summary = (found.status if found.status in OUTCOMES else "unable_to_verify"), found.reference_id, found.summary
    except VendorError as exc:
        error = str(exc)
    except Exception:
        logger.exception("verification check %s failed", check_id)
        error = "The vendor could not be reached"
    db.refresh(check)
    if check.status != "pending":                              # already expired: the late answer is dropped
        return
    check.status, check.reference_id, check.error, check.completed_at = status, (reference or "")[:120] or None, (error or "")[:255] or None, _now()
    check.result = {**(check.result or {}), "summary": (summary or "")[:1000] or None}
    if application is not None:
        provider_verification._event(db, application, "vendor_check_finished", None, f"{check.provider} {status} ref={check.reference_id or '-'}")
    db.commit()


def _dispatch(check_id: UUID) -> None:
    def job() -> None:
        from app.db.database import SessionLocal

        try:
            with SessionLocal() as db:
                run(db, check_id)
        except Exception:
            logger.exception("verification check %s could not run", check_id)

    threading.Thread(target=job, name="verification-check", daemon=True).start()
