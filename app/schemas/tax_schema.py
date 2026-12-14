from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.currency_schema import Money

TaxType = Literal["gst", "vat", "sales_tax", "service_tax"]
Rounding = Literal["half_up", "half_even", "up", "down"]
Condition = Literal["any", "intra_state", "inter_state"]
IdType = Literal["gstin", "vat", "exemption_certificate"]


def _country(value: str) -> str:
    value = (value or "").strip().upper()
    if len(value) != 2 or not value.isalpha():
        raise ValueError("a country is its two-letter code, for example IN")
    return value


class TaxRuleBody(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "tax_type": "gst", "name": "CGST", "country": "IN", "state": None, "rate": "9", "applies_to": "service",
        "condition": "intra_state", "rounding_mode": "half_up", "reverse_charge_allowed": False, "priority": 10}})

    tax_type: TaxType
    name: str = Field(..., min_length=1, max_length=60, description="What appears on the invoice: CGST, SGST, IGST, VAT ...")
    country: str
    state: str | None = Field(None, max_length=60, description="Leave empty for a rule that covers the whole country")
    rate: Decimal = Field(..., ge=0, le=100, description="Percent, for example 18")
    applies_to: str = Field("all", max_length=30, description="all, or the kind of item: service, product, event, training ...")
    condition: Condition = Field("any", description="intra_state: only when the merchant and the customer are in the same state. inter_state: otherwise")
    rounding_mode: Rounding = "half_up"
    reverse_charge_allowed: bool = Field(False, description="The tax is not charged to a business customer abroad who is registered (reverse charge)")
    priority: int = Field(100, ge=0, le=10000)
    valid_from: datetime | None = Field(None, description="When the rule starts. Defaults to now. A later date schedules a change")
    valid_to: datetime | None = None
    notes: str | None = Field(None, max_length=255)

    @field_validator("country")
    @classmethod
    def _c(cls, value):
        return _country(value)

    @field_validator("applies_to")
    @classmethod
    def _applies(cls, value):
        return (value or "all").strip().lower() or "all"


class TaxRuleChange(BaseModel):
    """A change adds the next version of the rule; the old version keeps applying to anything before `valid_from`."""
    name: str | None = Field(None, min_length=1, max_length=60)
    state: str | None = Field(None, max_length=60)
    clear_state: bool = False
    rate: Decimal | None = Field(None, ge=0, le=100)
    applies_to: str | None = Field(None, max_length=30)
    condition: Condition | None = None
    rounding_mode: Rounding | None = None
    reverse_charge_allowed: bool | None = None
    priority: int | None = Field(None, ge=0, le=10000)
    valid_from: datetime | None = Field(None, description="When the new version starts. Defaults to now")
    valid_to: datetime | None = None
    notes: str | None = Field(None, max_length=255)
    reason: str | None = Field(None, max_length=500, description="Why it changed, kept in the audit log")


class TaxRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    rule_key: UUID
    version: int
    tax_type: str
    name: str
    country: str
    state: str | None = None
    rate: Money
    applies_to: str
    condition: str
    rounding_mode: str
    reverse_charge_allowed: bool
    priority: int
    valid_from: datetime
    valid_to: datetime | None = None
    is_active: bool
    is_current: bool = False
    supersedes_id: UUID | None = None
    notes: str | None = None
    created_by: str | None = None
    created_at: datetime


class TaxRuleListResponse(BaseModel):
    items: list[TaxRuleResponse]
    total: int


class TaxItem(BaseModel):
    description: str = Field("", max_length=255)
    amount: Decimal = Field(..., ge=0, description="The price of one unit")
    quantity: int = Field(1, ge=1, le=100000)
    category: str = Field("service", max_length=30)
    tax_class: str | None = Field(None, max_length=50, description="The item's own tax class (a product's `tax_class`). A tax rule whose `applies_to` equals it is used instead of the category rule")


class TaxCustomer(BaseModel):
    country: str
    state: str | None = Field(None, max_length=60)
    tax_id: str | None = Field(None, max_length=60, description="The customer's GSTIN / VAT number, when they are a business")
    is_business: bool = False

    @field_validator("country")
    @classmethod
    def _c(cls, value):
        return _country(value)


class TaxCalcRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "currency": "INR", "items": [{"description": "Consultation", "amount": "1000", "category": "service"}],
        "customer": {"country": "IN", "state": "Karnataka"}, "merchant_tenant_id": None, "prices_include_tax": False}})

    currency: str
    items: list[TaxItem] = Field(..., min_length=1, max_length=100)
    customer: TaxCustomer
    merchant_tenant_id: UUID | None = Field(None, description="The merchant, so their state and registration are used")
    prices_include_tax: bool = False

    @field_validator("currency")
    @classmethod
    def _cur(cls, value):
        return value.strip().upper()


class TaxComponent(BaseModel):
    rule_id: UUID | None = None
    rule_version: int | None = None
    tax_type: str
    name: str
    rate: Money
    taxable_amount: Money
    tax_amount: Money
    reverse_charge: bool = False


class TaxLineResult(BaseModel):
    ref: str
    description: str
    category: str
    quantity: int = 1
    unit_amount: Money
    net_amount: Money
    tax_amount: Money
    gross_amount: Money
    taxes: list[TaxComponent]


class TaxBreakdownRow(BaseModel):
    tax_type: str
    name: str
    rate: Money
    country: str
    state: str | None = None
    taxable_amount: Money
    tax_amount: Money


class TaxCalcResponse(BaseModel):
    currency: str
    prices_include_tax: bool
    subtotal: Money
    tax_total: Money
    total: Money
    is_exempt: bool = False
    exempt_reason: str | None = None
    reverse_charge: bool = False
    note: str | None = None
    warnings: list[str] = Field(default_factory=list)
    jurisdiction: dict
    lines: list[TaxLineResult]
    breakdown: list[TaxBreakdownRow]


class ValidateIdRequest(BaseModel):
    id_type: IdType
    number: str = Field(..., min_length=1, max_length=60)
    country: str | None = None
    state: str | None = Field(None, max_length=60)

    @field_validator("country")
    @classmethod
    def _c(cls, value):
        return _country(value) if value else value


class ValidateIdResponse(BaseModel):
    id_type: str
    number: str
    valid: bool
    checksum_ok: bool | None = None
    state: str | None = None
    message: str
    note: str = "This checks the format only. A person approves the number before it changes any tax."


class ExemptionCreate(BaseModel):
    id_type: IdType
    number: str = Field(..., min_length=1, max_length=60)
    country: str
    state: str | None = Field(None, max_length=60)
    legal_name: str | None = Field(None, max_length=255)
    valid_until: date | None = None
    document_url: str | None = Field(None, max_length=1000, description="Link to the uploaded certificate / registration document (https). Never base64")
    document_ref: str | None = Field(None, max_length=120, description="The certificate's own number or reference")
    issuer: str | None = Field(None, max_length=255, description="Who issued the certificate")
    details: dict | None = Field(None, description="Other certificate metadata, e.g. {scope, categories, notes}")

    @field_validator("document_url")
    @classmethod
    def _url(cls, value):
        if value and not value.strip().lower().startswith(("https://", "http://")):
            raise ValueError("document_url must be a link (https://...). Upload the file first; never send it inline")
        return value.strip() if value else value

    @field_validator("country")
    @classmethod
    def _c(cls, value):
        return _country(value)


class ExemptionDecision(BaseModel):
    action: Literal["approve", "reject", "revoke"]
    note: str | None = Field(None, max_length=255)
    valid_until: date | None = Field(None, description="Optional: the expiry the reviewer read on the certificate")
    document_url: str | None = Field(None, max_length=1000, description="Link to the uploaded certificate / registration document (https). Never base64")
    document_ref: str | None = Field(None, max_length=120, description="The certificate's own number or reference")
    issuer: str | None = Field(None, max_length=255, description="Who issued the certificate")
    details: dict | None = Field(None, description="Other certificate metadata, e.g. {scope, categories, notes}")

    @field_validator("document_url")
    @classmethod
    def _url(cls, value):
        if value and not value.strip().lower().startswith(("https://", "http://")):
            raise ValueError("document_url must be a link (https://...). Upload the file first; never send it inline")
        return value.strip() if value else value



class ExemptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    id_type: str
    number: str
    country: str
    state: str | None = None
    legal_name: str | None = None
    status: str
    format_valid: bool
    valid_until: date | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = None
    document_url: str | None = None
    document_ref: str | None = None
    issuer: str | None = None
    details: dict | None = None
    created_at: datetime


class ExemptionListResponse(BaseModel):
    items: list[ExemptionResponse]
    total: int


class MerchantTaxProfileBody(BaseModel):
    country: str
    state: str | None = Field(None, max_length=60, description="A state code or name. Checked for India and the United States (422 invalid_state).")
    postal_code: str | None = Field(None, max_length=20, description="The supplying address's postal / ZIP code. Needed for a US origin: Stripe Tax refuses one without it.")
    tax_id: str | None = Field(None, max_length=40)
    tax_id_type: Literal["gstin", "vat", "other"] | None = None
    legal_name: str | None = Field(None, max_length=255)
    address: str | None = Field(None, max_length=1000)
    is_tax_registered: bool = True

    @field_validator("country")
    @classmethod
    def _c(cls, value):
        return _country(value)


class MerchantTaxProfileResponse(MerchantTaxProfileBody):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID
    updated_at: datetime | None = None


class TaxTransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    payment_id: UUID
    refund_id: UUID | None = None
    invoice_id: UUID | None = None
    tenant_id: UUID | None = None
    tax_type: str
    name: str
    country: str
    state: str | None = None
    rate: Money
    taxable_amount: Money
    tax_amount: Money
    item_currency: str
    tax_amount_charge: Money
    charge_currency: str
    is_exempt: bool
    is_reverse_charge: bool
    tax_source: str | None = Field(None, description="third_party | manual_fallback | manual (older rows: null = manual)")
    provider: str | None = Field(None, description="stripe_tax | manual")
    created_at: datetime


class TaxHistoryResponse(BaseModel):
    items: list[TaxTransactionResponse]
    total: int
    page: int
    page_size: int


# ---------------------------------------------------------------- tax provider (Platform Admin -> Tax & Payment Settings)

class TaxRegistration(BaseModel):
    country: str = Field(..., description="Two-letter country code")
    state: str | None = Field(None, max_length=60, description="For a state-level registration (US state, Indian state)")
    type: str = Field(..., max_length=30, description="gstin | eu_vat | gb_vat | us_sales_tax | other")
    number: str | None = Field(None, max_length=60)
    valid_until: date | None = Field(None, description="Finance is told TAX_REGISTRATION_EXPIRY_NOTICE_DAYS before it")

    @field_validator("country")
    @classmethod
    def _c(cls, value):
        return _country(value)


class TaxProviderConfigBody(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "provider": "stripe_tax", "mode": "test", "fallback_policy": "manual_fallback", "registration_country": "IN", "registration_state": "Karnataka",
        "registrations": [{"country": "IN", "type": "gstin", "number": "29ABCDE1234F1Z5", "valid_until": "2027-03-31"}],
        "supported_countries": ["IN", "GB", "DE", "US"], "require_tax_class": True}})

    provider: Literal["stripe_tax", "manual"] | None = Field(None, description="stripe_tax = Stripe Tax first; manual = the /tax/rules only")
    mode: Literal["test", "live"] | None = Field(None, description="Must match the Stripe key on the server")
    fallback_policy: Literal["manual_fallback", "block_checkout"] | None = None
    timeout_seconds: int | None = Field(None, ge=2, le=30)
    registration_country: str | None = None
    registration_state: str | None = Field(None, max_length=60)
    registration_postal_code: str | None = Field(None, max_length=20, description="The platform registration's ZIP / postal code (needed for a US origin)")
    registrations: list[TaxRegistration] | None = None
    supported_countries: list[str] | None = Field(None, description="Customer countries checkout accepts; [] = every country")
    require_tax_class: bool | None = Field(None, description="true: a paid checkout of an item without a tax_class is refused (422 tax_class_missing)")
    tax_codes: dict[str, str | None] | None = Field(None, description="{tax class: Stripe tax code (txcd_...)}; only the classes sent change")
    quote_ttl_minutes: int | None = Field(None, ge=5, le=1440)

    @field_validator("registration_country")
    @classmethod
    def _rc(cls, value):
        return _country(value) if value else value

    @field_validator("supported_countries")
    @classmethod
    def _sc(cls, value):
        return [_country(v) for v in value] if value is not None else value

    @field_validator("tax_codes")
    @classmethod
    def _codes(cls, value):
        for name, code in (value or {}).items():
            if code is not None and not str(code).startswith("txcd_"):
                raise ValueError(f"{name}: a Stripe tax code starts with txcd_")
        return value


class TaxProviderConfigResponse(BaseModel):
    provider: str
    mode: str
    fallback_policy: str
    timeout_seconds: int
    registration_country: str | None = None
    registration_state: str | None = None
    registration_postal_code: str | None = None
    registrations: list[dict] = Field(default_factory=list)
    supported_countries: list[str] = Field(default_factory=list)
    require_tax_class: bool
    tax_codes: dict[str, str | None]
    quote_ttl_minutes: int
    stripe_key_set: bool = Field(..., description="Whether a Stripe key is on the server. The key itself is never returned")
    stripe_key_mode: str | None = Field(None, description="test | live | unknown, read from the key's prefix")
    stripe_key_source: str | None = Field(None, description="Which server setting holds it: STRIPE_TAX_SECRET_KEY or STRIPE_SECRET_KEY")
    editable: bool = True
    secret_note: str
    warnings: list[str] = Field(default_factory=list)


class TaxTestRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {"country": "IN", "state": "Karnataka", "postal_code": "560001", "tax_class": "professional_service",
                                                              "amount": "1000.00", "currency": "INR", "is_business": False}})

    country: str
    state: str | None = Field(None, max_length=60)
    postal_code: str | None = Field(None, max_length=20)
    address_line1: str | None = Field(None, max_length=255)
    city: str | None = Field(None, max_length=100)
    tax_class: str | None = Field(None, max_length=50)
    amount: Decimal = Field(..., gt=0, description="Line total, before tax unless prices_include_tax")
    quantity: int = Field(1, ge=1, le=1000)
    currency: str = Field(..., min_length=3, max_length=3)
    is_business: bool = False
    tax_id: str | None = Field(None, max_length=60, description="Treated as an approved registration for the test")
    tax_exempt: bool = Field(False, description="Simulate a customer with an approved exemption certificate")
    tenant_id: UUID | None = Field(None, description="A business whose tax profile is the origin; omitted = the platform registration")
    prices_include_tax: bool = False
    provider: Literal["stripe_tax", "manual"] | None = Field(None, description="Test a provider before activating it; omitted = the active one")
    allow_fallback: bool = Field(False, description="false (default) shows Stripe Tax's own answer or error, without the manual fallback")

    @field_validator("country")
    @classmethod
    def _c(cls, value):
        return _country(value)


class TaxTestResponse(BaseModel):
    ok: bool
    tax_source: str | None = None
    provider: str | None = None
    provider_mode: str | None = None
    calculation_id: str | None = None
    currency: str
    subtotal: Money | None = None
    tax_total: Money | None = None
    grand_total: Money | None = None
    tax_exempt: bool = False
    reverse_charge: bool = False
    tax_lines: list[dict] = Field(default_factory=list)
    lines: list[dict] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: dict | None = Field(None, description="{code, message} when the calculation failed")


class TaxClassOut(BaseModel):
    tax_class: str
    label: str
    stripe_tax_code: str | None = None
    stripe_tax_code_name: str | None = None
    code_confirmed: bool = Field(..., description="true only where the code was checked word for word against Stripe's tax code table")
    needs_confirmation: bool = Field(..., description="true: no code yet, or a code Finance must confirm before Stripe Tax is used live")
    note: str | None = Field(None, description="Why: what was verified, what is missing, and what Finance has to decide")
    zero_tax: bool
    default_for: list[str] = Field(default_factory=list, description="Used for these modules' items when they have no tax class (only while require_tax_class is off)")


class TaxClassList(BaseModel):
    items: list[TaxClassOut]
    require_tax_class: bool


class TaxProviderEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    provider: str
    event: str
    error_code: str | None = None
    message: str | None = None
    mode: str | None = None
    country: str | None = None
    state: str | None = None
    tenant_id: UUID | None = None
    payment_id: UUID | None = None
    purchase_type: str | None = None
    purchase_id: str | None = None
    created_at: datetime


class TaxProviderEventList(BaseModel):
    items: list[TaxProviderEventOut]
    total: int
    page: int
    page_size: int


class TaxCodeCheck(BaseModel):
    tax_class: str
    stripe_tax_code: str | None = None
    exists_at_stripe: bool | None = Field(None, description="null when there is no code or Stripe could not be asked")
    stripe_name: str | None = None
    stripe_description: str | None = None
    result: Literal["found", "unknown_code", "no_code", "could_not_check"]
    message: str | None = None


class TaxCodeCheckResult(BaseModel):
    checked_at: str
    items: list[TaxCodeCheck]
    note: str

