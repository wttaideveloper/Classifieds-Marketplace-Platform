"""Which payment gateway takes a business's payments.

The Super Admin can assign a gateway to a business (pay_settlement_configs.payment_gateway, set through PUT /settlements/config).
A business with no assignment uses the platform default, the server's PAYMENT_GATEWAY setting:

    payment_gateway = "stripe" | "razorpay"     the business's payments go to that gateway
    payment_gateway = null                      the platform default (PAYMENT_GATEWAY) is used        source = "platform_default"

The choice is made once, when a payment is created, and stored on the payment (Payment.provider). Everything after that (checkout,
capture, webhooks, refunds, reconciliation) follows the payment's own provider, so changing a business's gateway never affects
payments already started: they finish, and are refunded, on the gateway that took them.

The keys stay in the server's environment. A gateway can only be assigned when its keys are set there (is_configured), and a payment
for a business whose assigned gateway has lost its keys is refused with a clear message, never silently sent to another gateway.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings

ASSIGNABLE = ("stripe", "razorpay", "paypal", "plaid", "test")
SOURCE_ENTERPRISE = "enterprise"
SOURCE_PLATFORM = "platform_default"


def is_configured(name: str | None) -> tuple[bool, str | None]:
    """Whether the server has what this gateway needs. The reason never contains a key or any part of one."""
    name = (name or "").lower()
    if name == "plaid":
        ok = bool(settings.PLAID_STRIPE_ACH_ENABLED and settings.PLAID_CLIENT_ID and settings.PLAID_SECRET and settings.STRIPE_SECRET_KEY)
        return (True, None) if ok else (False, "Configure Plaid Auth and enable the Stripe ACH processing integration")
    if name == "paypal":
        ok = bool(settings.PAYPAL_CLIENT_ID.strip() and settings.PAYPAL_CLIENT_SECRET.strip())
        return (True, None) if ok else (False, "PayPal credentials are not configured")
    if name == "stripe":
        return (True, None) if settings.STRIPE_SECRET_KEY.strip() else (False, "STRIPE_SECRET_KEY is not set on the server")
    if name == "razorpay":
        ok = bool(settings.RAZORPAY_KEY_ID.strip() and settings.RAZORPAY_KEY_SECRET.strip())
        return (True, None) if ok else (False, "RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET are not set on the server")
    if name == "test":
        ok = not settings.is_production or settings.PAYMENT_ALLOW_TEST_GATEWAY
        return (True, None) if ok else (False, "The test gateway cannot be used in production")
    return False, f"Unknown payment gateway: {name}"


def assigned(db: Session, tenant_id: UUID | None) -> str | None:
    """The gateway the Super Admin assigned to this business, or None."""
    if tenant_id is None:
        return None
    from app.models.payment_model import SettlementConfig

    row = db.query(SettlementConfig.payment_gateway).filter(SettlementConfig.tenant_id == tenant_id).first()
    return row[0] if row and row[0] else None


def for_tenant(db: Session, tenant_id: UUID | None) -> tuple[str, str]:
    """(gateway, source): the business's own gateway, else the platform default."""
    from app.services.payment_policy import read
    policy = read(db)
    own = assigned(db, tenant_id) if policy["enterprise_gateway_selection"] else None
    if own:
        return own, SOURCE_ENTERPRISE
    return policy["platform_gateway"], SOURCE_PLATFORM


def require_usable(name: str, source: str) -> None:
    """Refuses a payment when the chosen gateway cannot work. No fallback to another gateway: money must go where it was assigned."""
    ok, reason = is_configured(name)
    if ok:
        return
    who = "assigned to this business" if source == SOURCE_ENTERPRISE else "the platform default"
    raise HTTPException(status_code=503, detail=f"Online payment is not available: the payment gateway {who} ({name}) is not set up. Contact the platform team")


def in_use(db: Session) -> list[str]:
    """The platform default first, then every other gateway assigned to at least one business."""
    from app.models.payment_model import SettlementConfig

    from app.services.payment_policy import read
    names = [read(db)["platform_gateway"]]
    for (name,) in db.query(SettlementConfig.payment_gateway).filter(SettlementConfig.payment_gateway.isnot(None)).distinct().all():
        if name and name not in names:
            names.append(name)
    return names


def accepts_webhooks(db: Session, provider: str) -> bool:
    """A real gateway's webhooks are accepted whenever its keys are set (its signature is still checked), so payments started before a
    business moved to another gateway can still finish. The test gateway only while it is in use."""
    provider = (provider or "").lower()
    if provider == "test":
        return provider in in_use(db) and is_configured("test")[0]
    return provider in ("stripe", "razorpay", "paypal", "plaid") and (provider in in_use(db) or is_configured(provider)[0])
