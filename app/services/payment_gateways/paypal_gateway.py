"""PayPal Orders v2. Platform-owned credentials collect funds into the platform account."""
import json
from decimal import Decimal
from urllib.parse import quote
import requests
from app.core.config import settings
from app.services.payment_gateways.base import (
    PaymentGateway, GatewayError, GatewayTimeout, GatewayResult, RefundResult, MethodInfo,
    WebhookEvent, WebhookSignatureError, SUCCEEDED, PROCESSING, REQUIRES_ACTION, CANCELLED, FAILED,
)


def ident(value):
    if not value:
        raise GatewayError("Missing PayPal identifier", code="invalid_reference")
    return quote(str(value), safe="")


class PayPalGateway(PaymentGateway):
    name = "paypal"

    def __init__(self, session=None):
        self.session = session or requests
        self.base = "https://api-m.sandbox.paypal.com" if settings.PAYPAL_SANDBOX else "https://api-m.paypal.com"

    def _token(self):
        if not settings.PAYPAL_CLIENT_ID or not settings.PAYPAL_CLIENT_SECRET:
            raise GatewayError("PayPal is not configured", code="not_configured")
        try:
            response = self.session.post(self.base + "/v1/oauth2/token", auth=(settings.PAYPAL_CLIENT_ID, settings.PAYPAL_CLIENT_SECRET),
                                         data={"grant_type": "client_credentials"}, timeout=settings.PAYMENT_GATEWAY_TIMEOUT_SECONDS)
            response.raise_for_status()
            return response.json()["access_token"]
        except requests.Timeout as exc:
            raise GatewayTimeout() from exc
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise GatewayError("PayPal authentication failed", code="provider_authentication") from exc

    def _call(self, method, path, payload=None, key=None):
        headers = {"Authorization": "Bearer " + self._token(), "Content-Type": "application/json", "Prefer": "return=representation"}
        if key:
            headers["PayPal-Request-Id"] = key
        try:
            response = self.session.request(method, self.base + path, headers=headers, json=payload,
                                            timeout=settings.PAYMENT_GATEWAY_TIMEOUT_SECONDS)
        except requests.Timeout as exc:
            raise GatewayTimeout() from exc
        except requests.RequestException as exc:
            raise GatewayError("PayPal connection failed", retryable=True) from exc
        if response.status_code >= 400:
            raise GatewayError("PayPal rejected the operation", code="paypal_error", retryable=response.status_code >= 500 or response.status_code == 429)
        return response.json() if response.content else {}

    def health_check(self):
        self._token()

    @staticmethod
    def _amount(minor, request):
        return {"currency_code": request.currency, "value": format(Decimal(minor).scaleb(-request.decimals), f".{request.decimals}f")}

    def _result(self, order, request):
        units = order.get("purchase_units") or []
        if len(units) != 1 or units[0].get("custom_id") != request.payment_id or not self._matches(units[0].get("amount"), request):
            raise GatewayError("PayPal order amount, currency or ownership mismatch", code="order_mismatch")
        captures = units[0].get("payments", {}).get("captures", [])
        capture = captures[0] if captures else {}
        captured = capture.get("status") == "COMPLETED"
        if captured and not self._matches(capture.get("amount"), request):
            raise GatewayError("PayPal capture amount mismatch", code="amount_mismatch")
        status = SUCCEEDED if captured else (PROCESSING if capture else REQUIRES_ACTION)
        if capture.get("status") in ("DECLINED", "FAILED"):
            status = FAILED
        approval = next((link["href"] for link in order.get("links", []) if link["rel"] in ("approve", "payer-action")), None)
        return GatewayResult(status=status, gateway_order_id=order["id"], gateway_payment_id=capture.get("id"),
                             next_action={"type": "redirect", "url": approval} if approval else None,
                             client_params={"gateway": "paypal", "order_id": order["id"], "approval_url": approval},
                             raw={"id": order["id"], "status": order.get("status")})

    @staticmethod
    def _matches(amount, request):
        try:
            return amount['currency_code'] == request.currency and Decimal(amount['value']) == Decimal(request.amount_minor).scaleb(-request.decimals)
        except (KeyError, TypeError, ArithmeticError):
            return False

    def create(self, request):
        if request.capture_method != "automatic":
            raise GatewayError("PayPal checkout supports automatic capture", code="unsupported_capture")
        payload = {"intent": "CAPTURE", "purchase_units": [{"custom_id": request.payment_id, "amount": self._amount(request.amount_minor, request)}],
                   "payment_source": {"paypal": {"experience_context": {"return_url": request.return_url or settings.FRONTEND_URL,
                                                                         "cancel_url": request.return_url or settings.FRONTEND_URL}}}}
        if request.saved_token:
            payload["payment_source"] = {"paypal": {"vault_id": request.saved_token}}
        order = self._call("POST", "/v2/checkout/orders", payload, request.idempotency_key)
        if order.get("status") == "APPROVED" and request.saved_token:
            self._call("POST", f'/v2/checkout/orders/{ident(order["id"])}/capture', {}, f"capture-{request.payment_id}")
            order = self._call("GET", f'/v2/checkout/orders/{ident(order["id"])}')
        return self._result(order, request)

    def confirm(self, request, client_data):
        if client_data.get("order_id", request.gateway_order_id) != request.gateway_order_id:
            raise GatewayError("PayPal order mismatch", code="order_mismatch")
        order = self._call("GET", f"/v2/checkout/orders/{ident(request.gateway_order_id)}")
        self._result(order, request)  # Validate before moving money.
        if order.get("status") == "APPROVED":
            self._call("POST", f"/v2/checkout/orders/{ident(request.gateway_order_id)}/capture", {}, f"capture-{request.payment_id}")
            order = self._call("GET", f"/v2/checkout/orders/{ident(request.gateway_order_id)}")
        return self._result(order, request)

    def fetch(self, request):
        return self._result(self._call("GET", f"/v2/checkout/orders/{ident(request.gateway_order_id)}"), request)

    def capture(self, request):
        return self.confirm(request, {})

    def cancel(self, request):
        current = self.fetch(request)
        if current.status in (SUCCEEDED, PROCESSING):
            raise GatewayError("A captured PayPal payment must be refunded", code="already_captured")
        return GatewayResult(status=CANCELLED, gateway_order_id=request.gateway_order_id)

    def refund(self, request, amount_minor, reason, idempotency_key):
        result = self._call("POST", f"/v2/payments/captures/{ident(request.gateway_payment_id)}/refund",
                            {"amount": self._amount(amount_minor, request)}, idempotency_key)
        status = {"COMPLETED": "succeeded", "PENDING": "pending"}.get(result.get("status"), "failed")
        return RefundResult(status, result.get("id"), raw={"id": result.get("id"), "status": result.get("status")})

    def save_method(self, customer, client_data):
        token = client_data.get("token")
        row = self._call("GET", f"/v3/vault/payment-tokens/{ident(token)}")
        owner = row.get("customer", {}).get("id")
        # Never adopt an arbitrary vault token as proof that it belongs to this user.
        if not customer.gateway_customer_id or owner != customer.gateway_customer_id:
            raise GatewayError("Complete PayPal account setup before saving this token", code="customer_mismatch")
        return MethodInfo(token=token, brand="paypal", gateway_customer_id=owner)

    def remove_method(self, token, gateway_customer_id):
        self._call("DELETE", f"/v3/vault/payment-tokens/{ident(token)}")

    def parse_webhook(self, headers, raw_body):
        headers = {k.lower(): v for k, v in headers.items()}
        if not settings.PAYPAL_WEBHOOK_ID:
            raise WebhookSignatureError("PayPal webhook is not configured")
        try:
            event = json.loads(raw_body)
            payload = {key: headers[header] for key, header in {
                "auth_algo": "paypal-auth-algo", "cert_url": "paypal-cert-url", "transmission_id": "paypal-transmission-id",
                "transmission_sig": "paypal-transmission-sig", "transmission_time": "paypal-transmission-time"}.items()}
            payload.update(webhook_id=settings.PAYPAL_WEBHOOK_ID, webhook_event=event)
            verified = self._call("POST", "/v1/notifications/verify-webhook-signature", payload)
            if verified.get("verification_status") != "SUCCESS":
                raise WebhookSignatureError("Invalid PayPal webhook")
        except (ValueError, KeyError) as exc:
            raise WebhookSignatureError("Malformed PayPal webhook") from exc
        resource = event.get("resource", {})
        # Payment webhooks trigger a provider fetch in the shared payment service.
        kind = {"PAYMENT.CAPTURE.COMPLETED": "payment.succeeded", "PAYMENT.CAPTURE.DENIED": "payment.failed"}.get(event.get("event_type"))
        if not kind:
            return []
        related = resource.get("supplementary_data", {}).get("related_ids", {})
        return [WebhookEvent(event_id=event["id"], type=kind, gateway_order_id=related.get("order_id"), gateway_payment_id=resource.get("id"),
                             raw={"id": event["id"], "event_type": event.get("event_type")})]
