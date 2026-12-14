"""Uncached policy: gateway revocations apply on the next request."""
from fastapi import HTTPException
from app.core.config import settings
from app.models.commerce_config_model import PlatformSetting
from app.services import finance_audit

KEY = "payment_policy"


def read(db):
    row = db.get(PlatformSetting, KEY)
    return {"enterprise_gateway_selection": False, "platform_gateway": settings.PAYMENT_GATEWAY,
            "settlement_mode": "manual", "hold_days": 7, "saved_methods_enabled": True, "net_by_currency": False,
            **(row.value if row else {})}


def save(db, actor, body):
    if not actor.is_super_admin:
        raise HTTPException(403, "Only a Super Admin can change payment policy")
    from app.services.payment_routing import is_configured
    data = body.model_dump()
    ok, reason = is_configured(data["platform_gateway"])
    if not ok:
        raise HTTPException(422, reason)
    before = read(db)
    row = db.query(PlatformSetting).filter_by(key=KEY).with_for_update().first()
    if row is None:
        row = PlatformSetting(key=KEY)
        db.add(row)
    row.value, row.updated_by = data, actor.id
    finance_audit.record(db, actor, "payment_policy_updated", "payment_policy", KEY, before=before, after=data)
    db.commit()
    return read(db)
