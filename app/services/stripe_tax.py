"""Stripe Tax over its REST API: calculations, transactions and reversals.

    POST /v1/tax/calculations                              the tax of a checkout (id taxcalc_..., valid 90 days)
    POST /v1/tax/transactions/create_from_calculation      records the tax once the payment succeeded (id tax_...)
    POST /v1/tax/transactions/create_reversal              a full or partial refund reverses it

NOTE: written from Stripe's API reference. It has not been run against a live Stripe account; try it with a test key first.
Stripe only collects tax where the Stripe account has a registration (taxability_reason "not_collecting" otherwise).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

import requests

from app.services.payment_gateways.stripe_gateway import form

BASE_URL = "https://api.stripe.com/v1"

# GSTIN / VAT numbers as Stripe names them (customer_details.tax_ids[].type)
EU = {"AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GR", "HR", "HU", "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT",
      "RO", "SE", "SI", "SK"}


def tax_id_type(id_type: str | None, country: str | None) -> str | None:
    country = (country or "").upper()
    if id_type == "gstin" or country == "IN":
        return "in_gst"
    if country == "GB":
        return "gb_vat"
    if country in EU or country == "EL":
        return "eu_vat"
    return None


class TaxProviderError(Exception):
    def __init__(self, message: str, code: str = "tax_provider_error", retryable: bool = True):
        super().__init__(message)
        self.message, self.code, self.retryable = message, code, retryable


@dataclass
class StripeTaxLine:
    reference: str
    amount_minor: int
    quantity: int
    tax_code: str
    inclusive: bool = False


@dataclass
class StripeTaxRequest:
    currency: str
    lines: list[StripeTaxLine]
    country: str
    state: str | None = None
    postal_code: str | None = None
    city: str | None = None
    line1: str | None = None
    tax_ids: list[dict] = field(default_factory=list)
    taxability_override: str | None = None          # customer_exempt | reverse_charge
    origin: dict | None = None                       # {country, state, postal_code, line1, city}


class StripeTax:
    def __init__(self, secret_key: str, *, timeout: float = 8, session=None):
        self.secret_key, self.timeout, self.session = secret_key, timeout, session or requests

    def _call(self, path: str, payload: dict, idempotency_key: str | None = None) -> dict:
        if not self.secret_key:
            raise TaxProviderError("Stripe Tax is not configured (no Stripe key on the server)", code="not_configured", retryable=False)
        headers = {"Authorization": f"Bearer {self.secret_key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            response = self.session.request("POST", f"{BASE_URL}{path}", data=form(payload), headers=headers, timeout=self.timeout)
        except requests.Timeout as exc:
            raise TaxProviderError("Stripe Tax did not answer in time", code="timeout") from exc
        except requests.RequestException as exc:
            raise TaxProviderError(f"Could not reach Stripe Tax: {type(exc).__name__}", code="network_error") from exc
        if response.status_code >= 500:
            raise TaxProviderError("Stripe Tax had a problem", code="provider_unavailable")
        body = response.json() if response.content else {}
        if response.status_code >= 400:
            error = body.get("error") or {}
            raise TaxProviderError(error.get("message") or "Stripe Tax refused the request", code=error.get("code") or error.get("type") or "provider_rejected",
                                   retryable=False)
        return body

    def get(self, path: str, params: dict | None = None) -> dict:
        """A read call (GET). Used to check a tax code against Stripe's own list."""
        if not self.secret_key:
            raise TaxProviderError("Stripe Tax is not configured (no Stripe key on the server)", code="not_configured", retryable=False)
        try:
            response = self.session.request("GET", f"{BASE_URL}{path}", params=form(params or {}), headers={"Authorization": f"Bearer {self.secret_key}"}, timeout=self.timeout)
        except requests.Timeout as exc:
            raise TaxProviderError("Stripe did not answer in time", code="timeout") from exc
        except requests.RequestException as exc:
            raise TaxProviderError(f"Could not reach Stripe: {type(exc).__name__}", code="network_error") from exc
        if response.status_code >= 500:
            raise TaxProviderError("Stripe had a problem", code="provider_unavailable")
        body = response.json() if response.content else {}
        if response.status_code == 404:
            raise TaxProviderError("Stripe does not know this tax code", code="unknown_tax_code", retryable=False)
        if response.status_code >= 400:
            error = body.get("error") or {}
            raise TaxProviderError(error.get("message") or "Stripe refused the request", code=error.get("code") or "provider_rejected", retryable=False)
        return body

    def calculate(self, request: StripeTaxRequest) -> dict:
        address = {"country": request.country, "state": request.state, "postal_code": request.postal_code, "city": request.city, "line1": request.line1}
        payload: dict = {
            "currency": request.currency.lower(),
            "customer_details": {"address": {k: v for k, v in address.items() if v}, "address_source": "billing"},
            "expand": {"0": "line_items.data.tax_breakdown"},
        }
        if request.tax_ids:
            payload["customer_details"]["tax_ids"] = {str(i): tax_id for i, tax_id in enumerate(request.tax_ids)}
        if request.taxability_override:
            payload["customer_details"]["taxability_override"] = request.taxability_override
        if request.origin and request.origin.get("country"):
            payload["ship_from_details"] = {"address": {k: v for k, v in request.origin.items() if v}}
        payload["line_items"] = {str(i): {"amount": line.amount_minor, "quantity": line.quantity, "reference": line.reference, "tax_code": line.tax_code,
                                          "tax_behavior": "inclusive" if line.inclusive else "exclusive"} for i, line in enumerate(request.lines)}
        return self._call("/tax/calculations", payload)

    def record(self, calculation_id: str, reference: str) -> dict:
        return self._call("/tax/transactions/create_from_calculation", {"calculation": calculation_id, "reference": reference}, idempotency_key=reference)

    def reverse(self, transaction_id: str, reference: str, *, flat_amount_minor: int | None = None) -> dict:
        """Full when flat_amount_minor is None; otherwise a partial reversal of that total (tax included), sent negative."""
        payload: dict = {"original_transaction": transaction_id, "reference": reference, "mode": "full" if flat_amount_minor is None else "partial"}
        if flat_amount_minor is not None:
            payload["flat_amount"] = -abs(int(flat_amount_minor))
        return self._call("/tax/transactions/create_reversal", payload, idempotency_key=reference)


def percent(value) -> Decimal:
    try:
        return Decimal(str(value or "0"))
    except Exception:
        return Decimal(0)
