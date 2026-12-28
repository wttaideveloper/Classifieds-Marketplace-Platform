"""Wise settings, balances and sweeps. Amounts are decimal strings, times are UTC with Z. See docs/wise-service-fee-commission.md."""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SweepStatus = Literal["submitting", "pending", "completed", "cancelled", "reversed", "failed", "unknown"]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WiseSettingsBody(_Body):
    """Only what is sent changes."""
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"wise_account_country": "US", "wise_target_sweep_currency": "USD",
                                                                             "wise_funding_mode": "manual"}})

    wise_account_country: str | None = Field(None, description="Two letters; null = read from the connected Wise profile")
    wise_target_sweep_currency: str | None = Field(None, description="Three letters; null = the account country's currency")
    wise_funding_mode: Literal["manual", "gateway_settlement"] | None = Field(
        None, description="manual: Finance funds Wise. gateway_settlement: Stripe / Razorpay pay out to Wise's bank details (set in their dashboards)")
    unsupported_countries: list[str] | None = Field(None, description="Countries whose Wise account cannot keep foreign balances. Default [IN]")


class WiseStatus(BaseModel):
    configured: bool = Field(..., description="A Wise token is set on the server")
    reachable: bool
    mode: Literal["sandbox", "live"]
    webhook_ready: bool
    wise_funding_mode: str
    wise_account_country: str | None = None
    wise_account_country_source: str | None = None
    wise_target_sweep_currency: str | None = None
    wise_target_sweep_currency_source: str | None = None
    configured_account_country: str | None = None
    configured_target_sweep_currency: str | None = None
    unsupported_countries: list[str]
    multi_currency_supported: bool | None = None
    sweeps_supported: bool
    unsupported_reason: str | None = None
    warnings: list[str]


class WiseAccount(BaseModel):
    account_id: str = Field(..., description="Wise's balance id (a number, sent as text)")
    currency: str
    balance_type: str
    name: str | None = None
    available_amount: str
    reserved_amount: str
    total_amount: str
    investment_state: str
    status: Literal["active", "not_actionable"]
    actionable: bool
    ineligible_reason: str | None = None
    last_synced_at: str


class WiseAccountList(BaseModel):
    items: list[WiseAccount]
    total: int
    offset: int
    limit: int


class SweepQuoteBody(_Body):
    source_account_id: str = Field(..., max_length=40)
    amount: Decimal | None = Field(None, gt=0, description="Leave out to convert everything available")


class SweepQuote(BaseModel):
    quote_key: str
    source_account_id: str
    source_currency: str
    target_currency: str
    source_amount: str
    target_amount: str
    exchange_rate: str
    fee_amount: str
    fee_currency: str
    quote_expires_at: str
    warnings: list[str]


class SweepBody(_Body):
    source_account_id: str = Field(..., max_length=40)
    amount: Decimal = Field(..., gt=0, description="The quote's source_amount")
    quote_key: str = Field(..., max_length=64)


class Sweep(BaseModel):
    sweep_id: str
    status: SweepStatus
    wise_movement_id: str | None = None
    source_account_id: str
    source_currency: str
    source_amount: str
    target_currency: str
    target_amount: str = Field(..., description="As quoted")
    fee_amount: str
    fee_currency: str
    exchange_rate: str
    failure_message: str | None = None
    note: str | None = None
    can_retry: bool
    retry_window_expires_at: str
    created_at: str
    updated_at: str


class SweepList(BaseModel):
    items: list[Sweep]
    total: int
    offset: int
    limit: int


class ReconcileSweepBody(_Body):
    outcome: Literal["completed", "failed", "cancelled", "reversed"] = Field(..., description="What Wise shows")
    note: str = Field(..., min_length=3, max_length=255, description="Where it was checked")
    wise_movement_id: str | None = Field(None, max_length=40)
