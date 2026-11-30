"""Commerce settings kept in the database instead of the server environment: platform settings (base currency, exchange-rate provider) and
per-business currency rules. Coupons and their redemptions (docs/commerce-coupons-and-currency.md)."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.database import Base

MONEY = Numeric(20, 4)


class PlatformSetting(Base):
    """One platform-wide setting: `base_currency` -> {"code": "INR"}, `rate_provider` -> {"provider", "api_url", "refresh_minutes", "max_age_hours"}."""

    __tablename__ = "pay_platform_settings"

    key = Column(String(60), primary_key=True)
    value = Column(JSONB, nullable=False)
    updated_by = Column(String(100))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class MerchantCurrency(Base):
    """The currencies a business's customers may pay in. No row (or an empty list) = every active currency."""

    __tablename__ = "pay_merchant_currencies"

    tenant_id = Column(UUID(as_uuid=True), primary_key=True)
    allowed_currencies = Column(JSONB)
    updated_by = Column(String(100))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class Coupon(Base):
    __tablename__ = "pay_coupons"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = Column(String(40), nullable=False, unique=True)                  # stored upper case; customers type it in any case
    name = Column(String(120))
    description = Column(Text)
    scope = Column(String(12), nullable=False, default="platform")          # platform | enterprise
    tenant_id = Column(UUID(as_uuid=True), nullable=True, index=True)       # the business of an enterprise coupon
    tenant_ids = Column(JSONB)                                              # platform coupon: only these businesses (null = all)
    modules = Column(JSONB)                                                 # ["product", "service", "event", "training"] (null = all)
    discount_type = Column(String(10), nullable=False)                      # percent | fixed
    value = Column(MONEY, nullable=False)                                   # percent (0-100) or an amount in `currency`
    currency = Column(String(3))                                            # for a fixed discount, max_discount and min_order_amount
    max_discount = Column(MONEY)
    min_order_amount = Column(MONEY)
    starts_at = Column(DateTime)
    ends_at = Column(DateTime)
    usage_limit = Column(Integer)                                           # total uses (null = no limit)
    per_customer_limit = Column(Integer)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(String(100))
    created_by_role = Column(String(20))
    deleted_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class CouponRedemption(Base):
    """A coupon used on one payment. reserved while the payment is open, redeemed when it is paid, released after a full refund.
    A reservation whose payment failed, was cancelled or expired no longer counts towards the limits."""

    __tablename__ = "pay_coupon_redemptions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    coupon_id = Column(UUID(as_uuid=True), ForeignKey("pay_coupons.id"), nullable=False, index=True)
    payment_id = Column(UUID(as_uuid=True), ForeignKey("pay_payments.id"), nullable=False, unique=True)
    customer_user_id = Column(UUID(as_uuid=True), index=True)
    tenant_id = Column(UUID(as_uuid=True), index=True)
    purchase_type = Column(String(30), nullable=False)
    purchase_id = Column(String(64), nullable=False)
    item_currency = Column(String(3), nullable=False)
    discount_amount = Column(MONEY, nullable=False)                         # item currency
    charge_currency = Column(String(3), nullable=False)
    charge_discount = Column(MONEY, nullable=False)                         # what the customer saved, in the currency they paid in
    status = Column(String(10), nullable=False, default="reserved", index=True)   # reserved | redeemed | released
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    redeemed_at = Column(DateTime)
    released_at = Column(DateTime)

    __table_args__ = (Index("ix_pay_coupon_redemptions_coupon_status", "coupon_id", "status"),)
