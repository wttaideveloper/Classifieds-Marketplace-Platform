from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator

# Money and rates travel as strings in JSON ("1180.00"), so no digit is lost to floating point.
Money = Annotated[Decimal, PlainSerializer(lambda v: format(v, "f"), return_type=str, when_used="json")]


class CurrencyBase(BaseModel):
    @field_validator("code", check_fields=False)
    @classmethod
    def _upper(cls, value):
        value = (value or "").strip().upper()
        if len(value) != 3 or not value.isalpha():
            raise ValueError("a currency code is three letters, for example INR")
        return value


class CurrencyCreate(CurrencyBase):
    code: str
    name: str | None = Field(None, max_length=100, description="Defaults to the ISO name")
    symbol: str | None = Field(None, max_length=10)
    decimals: int | None = Field(None, ge=0, le=4, description="Defaults to the usual precision (JPY 0, KWD 3, others 2)")
    is_active: bool = True
    min_amount: Decimal | None = Field(None, ge=0)
    max_amount: Decimal | None = Field(None, gt=0)


class CurrencyUpdate(BaseModel):
    name: str | None = Field(None, max_length=100)
    symbol: str | None = Field(None, max_length=10)
    is_active: bool | None = None
    min_amount: Decimal | None = Field(None, ge=0)
    max_amount: Decimal | None = Field(None, gt=0)
    sort_order: int | None = None
    clear_limits: bool = Field(False, description="True removes the minimum and maximum")


class CurrencyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    name: str
    symbol: str | None = None
    decimals: int
    is_active: bool
    is_base: bool = False
    min_amount: Money | None = None
    max_amount: Money | None = None
    sort_order: int = 0


class CurrencyListResponse(BaseModel):
    base_currency: str
    items: list[CurrencyResponse]
    total: int


class RateResponse(BaseModel):
    base_currency: str
    quote_currency: str
    rate: Money
    source: str
    pinned: bool = False
    updated_at: datetime | None = None


class RateListResponse(BaseModel):
    base_currency: str
    items: list[RateResponse]
    total: int


class ManualRate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {"quote_currency": "USD", "rate": "0.0119", "pinned": True, "note": "Treasury rate for October"}})

    quote_currency: str
    rate: Decimal = Field(..., gt=0, description="How many units of the quote currency one unit of the base currency buys")
    pinned: bool = Field(False, description="A pinned rate is not replaced by the automatic refresh")
    note: str | None = Field(None, max_length=255)

    @field_validator("quote_currency")
    @classmethod
    def _upper(cls, value):
        return value.strip().upper()


class RefreshResult(BaseModel):
    base_currency: str
    updated: list[str]
    unchanged: list[str] = Field(default_factory=list, description="Same rate as the last one: confirmed, no new history row")
    skipped_pinned: list[str]
    missing: list[str]
    provider: str


class RateHistoryEntry(BaseModel):
    id: UUID
    base_currency: str
    quote_currency: str
    rate: Money
    source: str
    provider: str | None = None
    pinned: bool = False
    created_by: str | None = None
    note: str | None = None
    created_at: datetime
    checked_at: datetime | None = None


class RateHistoryResponse(BaseModel):
    items: list[RateHistoryEntry]
    total: int


class ConversionResponse(BaseModel):
    amount: Money
    from_currency: str
    to_currency: str
    rate: Money
    converted: Money
    rate_updated_at: datetime | None = None


class PreferenceBody(BaseModel):
    currency: str

    @field_validator("currency")
    @classmethod
    def _upper(cls, value):
        return value.strip().upper()


class PreferenceResponse(BaseModel):
    currency: str
    is_default: bool = Field(False, description="True when the user has not chosen one and this is the platform's base currency")



# ---------------------------------------------------------------- platform settings and per-business currencies

class BaseCurrencyChange(BaseModel):
    code: str = Field(..., min_length=3, max_length=3, description="An active currency, e.g. USD")


class BaseCurrencyResult(BaseModel):
    base_currency: str
    previous_base_currency: str
    changed: bool
    rates_added: int = Field(..., description="Rates stored against the new base")
    method: str | None = Field(None, description="provider (fetched now) or derived (worked out from the current rates)")
    pinned_rates_not_carried: list[str] = Field(default_factory=list, description="Pinned manual rates of the old base: set them again for the new base if needed")


class RateProviderBody(BaseModel):
    provider: str | None = Field(None, description="frankfurter (ECB reference rates, no key) or manual (only rates set by hand)")
    api_url: str | None = Field(None, max_length=500, pattern=r"^https://", description="The provider's endpoint (https)")
    refresh_minutes: int | None = Field(None, ge=5, le=1440, description="How often the scheduled job fetches new rates")
    max_age_hours: int | None = Field(None, ge=1, le=720, description="A rate older than this is refused for a payment (a pinned manual rate never expires)")


class RateProviderResponse(BaseModel):
    provider: str
    api_url: str
    refresh_minutes: int
    max_age_hours: int
    source: str = Field(..., description="database (set here) or server settings (never set)")


class MerchantCurrencyBody(BaseModel):
    allowed_currencies: list[str] | None = Field(None, max_length=50, description="Currencies customers may pay in; [] or null = every active currency")
    settlement_currency: str | None = Field(None, min_length=3, max_length=3, description="The payout currency (same value as PUT /settlements/config `currency`)")


class MerchantCurrencyResponse(BaseModel):
    enterprise_id: UUID
    tenant_id: UUID
    allowed_currencies: list[str] | None = Field(None, description="null = every active currency")
    settlement_currency: str
    base_currency: str
