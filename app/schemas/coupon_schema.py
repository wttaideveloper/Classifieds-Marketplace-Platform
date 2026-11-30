"""Coupon / promo code request and response shapes (docs/commerce-coupons-and-currency.md)."""
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.currency_schema import Money

Module = Literal["product", "service", "event", "training"]


class CouponBase(BaseModel):
    name: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=2000)
    modules: list[Module] | None = Field(None, description="What it can be used on; null = everything")
    tenant_ids: list[UUID] | None = Field(None, description="Platform coupon only: limit it to these businesses (null = all)")
    discount_type: Literal["percent", "fixed"] | None = None
    value: Decimal | None = Field(None, gt=0, description="percent: 0-100; fixed: an amount in `currency`")
    currency: str | None = Field(None, min_length=3, max_length=3, description="Required for a fixed discount; also the currency of max_discount and min_order_amount")
    max_discount: Decimal | None = Field(None, gt=0, description="The most a percent coupon takes off")
    min_order_amount: Decimal | None = Field(None, ge=0, description="The order (before tax) must be at least this")
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    usage_limit: int | None = Field(None, ge=1, description="Total uses (null = no limit)")
    per_customer_limit: int | None = Field(None, ge=1, description="Uses per customer (null = no limit)")
    is_active: bool | None = None

    @field_validator("currency")
    @classmethod
    def _cur(cls, value):
        return value.strip().upper() if value else None


class CouponCreate(CouponBase):
    code: str = Field(..., min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$", description="What customers type (letters, digits, - and _); stored upper case")
    discount_type: Literal["percent", "fixed"]
    value: Decimal = Field(..., gt=0)
    scope: Literal["platform", "enterprise"] = Field("platform", description="An Enterprise Admin's coupons are always enterprise coupons of their business")
    tenant_id: UUID | None = Field(None, description="Super Admin creating an enterprise coupon: the business")

    @model_validator(mode="after")
    def _check(self):
        _validate(self.discount_type, self.value, self.currency, self.starts_at, self.ends_at)
        return self


class CouponUpdate(CouponBase):
    code: str | None = Field(None, min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")


def _validate(discount_type, value, currency, starts_at, ends_at) -> None:
    if discount_type == "percent" and value is not None and value > 100:
        raise ValueError("a percent discount is at most 100")
    if discount_type == "fixed" and not currency:
        raise ValueError("a fixed discount needs a currency")
    if starts_at and ends_at and ends_at <= starts_at:
        raise ValueError("ends_at must be after starts_at")


class CouponResponse(BaseModel):
    id: UUID
    code: str
    name: str | None = None
    description: str | None = None
    scope: str
    tenant_id: UUID | None = None
    tenant_ids: list[UUID] | None = None
    modules: list[str] | None = None
    discount_type: str
    value: Money
    currency: str | None = None
    max_discount: Money | None = None
    min_order_amount: Money | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    usage_limit: int | None = None
    per_customer_limit: int | None = None
    is_active: bool
    state: Literal["active", "inactive", "scheduled", "expired", "used_up"] = Field(..., description="What a customer would find right now")
    times_redeemed: int = Field(..., description="Paid orders that used it (a fully refunded one is given back)")
    created_by_role: str | None = None
    created_at: datetime
    updated_at: datetime | None = None


class CouponPage(BaseModel):
    items: list[CouponResponse]
    total: int
    page: int
    page_size: int


class RedemptionOut(BaseModel):
    id: UUID
    payment_id: UUID
    customer_user_id: UUID | None = None
    tenant_id: UUID | None = None
    purchase_type: str
    purchase_id: str
    item_currency: str
    discount_amount: Money
    charge_currency: str
    charge_discount: Money
    status: str
    created_at: datetime
    redeemed_at: datetime | None = None
    released_at: datetime | None = None


class RedemptionPage(BaseModel):
    items: list[RedemptionOut]
    total: int
    page: int
    page_size: int


class AppliedCoupon(BaseModel):
    """What a coupon took off a quote or a payment."""

    code: str
    discount_type: str
    value: Money
    discount_amount: Money = Field(..., description="In the item currency")
    charge_discount: Money = Field(..., description="In the currency the customer pays in")
