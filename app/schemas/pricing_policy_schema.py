"""The buyer service fee policy and per-product / per-service commission. See docs/wise-service-fee-commission.md."""
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.currency_schema import Money


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServiceFeeOverride(_Body):
    """Values for one purchase type; what is left out follows the platform default."""
    enabled: bool | None = None
    percent: Decimal | None = Field(None, ge=0, le=100)
    fixed: Decimal | None = Field(None, ge=0)
    min: Decimal | None = Field(None, ge=0)
    max: Decimal | None = Field(None, ge=0)


class ServiceFeePolicyBody(_Body):
    """Only what is sent changes. null clears currency, min, max, tax_class and the tax supplier place."""
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {
        "enabled": True, "percent": "2.5", "fixed": "0", "currency": "INR", "max": "200", "label": "Service fee", "buyer_service_fee_taxable": False,
        "purchase_types": {"training_order": {"enabled": False}}}})

    enabled: bool | None = None
    percent: Decimal | None = Field(None, ge=0, le=100, description="Of the item amount after coupon, before tax")
    fixed: Decimal | None = Field(None, ge=0, description="Added to the percent, in `currency`")
    currency: str | None = Field(None, description="Currency of fixed, min and max; null = the platform base currency")
    min: Decimal | None = Field(None, ge=0)
    max: Decimal | None = Field(None, ge=0)
    label: str | None = Field(None, min_length=1, max_length=60, description="What the buyer sees")
    buyer_service_fee_taxable: bool | None = Field(None, description="false until a tax adviser confirms otherwise")
    tax_class: str | None = Field(None, max_length=50, description="Tax class whose rule applies to the fee; null = the rules for services")
    tax_supplier_country: str | None = Field(None, min_length=2, max_length=2, description="The platform's country, for rules that depend on the seller's place")
    tax_supplier_state: str | None = Field(None, max_length=60)
    refundable: bool | None = Field(None, description="true: returned in proportion to a refund. false: kept")
    purchase_types: dict[str, ServiceFeeOverride] | None = Field(None, description="cart_order, service_order, event_order, training_order, custom. Replaces the map")

    @field_validator("currency", "tax_supplier_country")
    @classmethod
    def _upper(cls, value):
        return value.strip().upper() if value and value.strip() else None


class ServiceFeePolicy(BaseModel):
    enabled: bool
    percent: Money
    fixed: Money
    currency: str | None = None
    min: Money | None = None
    max: Money | None = None
    label: str
    buyer_service_fee_taxable: bool
    tax_class: str | None = None
    tax_supplier_country: str | None = None
    tax_supplier_state: str | None = None
    refundable: bool
    purchase_types: dict[str, dict]


class CommissionBody(_Body):
    """Only what is sent changes. null goes back to inheriting; 0 is a real zero."""
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"commission_percent": "7.5", "commission_fixed_fee": None}})

    commission_percent: Decimal | None = Field(None, ge=0, le=100, decimal_places=6)
    commission_fixed_fee: Decimal | None = Field(None, ge=0, decimal_places=4, description="Once per order line, in the item's currency")


class Commission(BaseModel):
    product_id: str | None = None
    service_id: str | None = None
    name: str | None = None
    tenant_id: str | None = None
    currency: str | None = None
    commission_percent: str | None = Field(None, description="null = inherited")
    commission_fixed_fee: str | None = None
    effective_commission_percent: str
    effective_commission_fixed_fee: str
    effective_commission_fixed_fee_currency: str
    effective_commission_fixed_fee_basis: str = Field(..., description="per_order_line (the item's own) | per_payment (the Enterprise's)")
    commission_source: str = Field(..., description="product | service | enterprise | platform_default")
    commission_fixed_fee_source: str


class CommissionList(BaseModel):
    items: list[Commission]
    total: int
    offset: int
    limit: int
