from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.schemas.payment_schema import Billing


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PaymentPolicyBody(StrictBody):
    enterprise_gateway_selection: bool = False
    platform_gateway: Literal["stripe", "razorpay", "paypal", "plaid", "test"]
    settlement_mode: Literal["manual", "automatic"] = "manual"
    hold_days: int = Field(7, ge=0, le=365)
    saved_methods_enabled: bool = True
    net_by_currency: bool = Field(False, description="true: a business is settled in each currency its customers paid in, with nothing converted. A business can differ (PUT /settlements/config)")


class EvidenceBody(StrictBody):
    fulfilled_at: datetime | None = None
    clearing_status: Literal["pending", "cleared", "reversed"] = "pending"
    cleared_at: datetime | None = None
    source: Literal["bank_statement", "gateway_report"]
    reference: str = Field(min_length=3, max_length=200)
    disputed: bool = False

    @field_validator("fulfilled_at", "cleared_at")
    @classmethod
    def utc(cls, value):
        if value is None:
            return None
        if value.tzinfo:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        if value > datetime.utcnow():
            raise ValueError("Evidence cannot be dated in the future")
        return value


class AgreementBody(StrictBody):
    tenant_id: UUID
    title: str = Field(min_length=1, max_length=200)
    terms: str = Field(min_length=1, max_length=50000)
    commission_terms: str = Field(min_length=1, max_length=10000)
    settlement_terms: str = Field(min_length=1, max_length=10000)
    supersedes_id: UUID | None = None


class AgreementSign(StrictBody):
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    signer_name: str = Field(min_length=2, max_length=200)
    accept_terms: Literal[True]


class PlanBody(StrictBody):
    tenant_id: UUID | None = Field(None, description="Optional for an Enterprise Admin: the business is taken from the signed-in session, and a different one is refused (403). Required for a Super Admin, who acts for no business of their own.")
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["product", "service"]
    item_reference: str = Field(min_length=1, max_length=100)
    amount: Decimal = Field(gt=0, max_digits=20, decimal_places=4)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    interval: Literal["day", "week", "month", "year"] = "month"
    interval_count: int = Field(1, ge=1, le=36)


class SubscriptionShipping(StrictBody):
    full_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=3, max_length=20)
    line1: str = Field(min_length=1, max_length=255)
    line2: str | None = Field(None, max_length=255)
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(min_length=1, max_length=100)
    zip: str = Field(min_length=1, max_length=20)
    country: str = Field(pattern=r"^[A-Z]{2}$")


class SubscribeBody(StrictBody):
    request_id: UUID
    plan_id: UUID
    saved_method_id: UUID
    billing: Billing
    recurring_consent: Literal[True]
    shipping: SubscriptionShipping | None = None


class CancelSubscription(StrictBody):
    at_period_end: bool = True


class SetupBody(StrictBody):
    provider: Literal["stripe", "paypal"]


class SetupComplete(StrictBody):
    consent: Literal[True]


class BankExchange(StrictBody):
    public_token: str = Field(min_length=5, max_length=500)


class BankMethodBody(StrictBody):
    account_id: str = Field(min_length=3, max_length=160)
    debit_consent: Literal[True]


class ConnectionBody(StrictBody):
    tenant_id: UUID | None = None
    country: str = Field(pattern=r"^[A-Z]{2}$")
    contact_email: str | None = Field(None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
                                      description="Stripe's contact for the account. Default: the business's email, else the signed-in Enterprise Admin's")


class PayoutReconcile(StrictBody):
    reference: str = Field(pattern=r"^tr_[A-Za-z0-9]+$")
