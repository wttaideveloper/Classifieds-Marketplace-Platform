"""Plaid Auth + Stripe ACH processor integration (US/USD, explicitly enabled).

Plaid authenticates the bank; Stripe moves platform funds. Requires Stripe's
bank-account-token/Charges ACH product to be enabled on the platform account.
"""
import json
from app.core.config import settings
from app.services.payment_gateways.stripe_gateway import StripeGateway, verify_signature
from app.services.payment_gateways.base import (
    GatewayError, GatewayResult, PaymentGateway, RefundResult, WebhookEvent, WebhookSignatureError,
    SUCCEEDED, FAILED, PROCESSING,
)


class PlaidGateway(PaymentGateway):
    name = "plaid"

    def __init__(self):
        self.stripe = StripeGateway()

    def health_check(self):
        if not settings.PLAID_STRIPE_ACH_ENABLED:
            raise GatewayError("Plaid bank payment processing is disabled", code="not_configured")
        self.stripe.health_check()

    def _result(self, charge, request):
        if charge.get('amount') != request.amount_minor or charge.get('currency', '').upper() != request.currency or charge.get('metadata', {}).get('payment_id') != request.payment_id:
            raise GatewayError('Bank payment amount or identity mismatch', code='amount_mismatch')
        status = {'succeeded': SUCCEEDED, 'failed': FAILED}.get(charge.get('status'), PROCESSING)
        balance = charge.get('balance_transaction')
        return GatewayResult(status=status, gateway_order_id=charge['id'], gateway_payment_id=charge['id'],
            fee_minor=balance.get('fee') if isinstance(balance, dict) else None,
            failure_code=charge.get('failure_code'), failure_message=charge.get('failure_message'),
            method_brand='bank_account', method_last4=(charge.get('source') or {}).get('last4'),
            raw={'id': charge['id'], 'status': charge.get('status')})

    def create(self, request):
        if not settings.PLAID_STRIPE_ACH_ENABLED or request.currency != 'USD' or request.capture_method != 'automatic':
            raise GatewayError('Plaid bank payments require enabled USD ACH automatic capture', code='unsupported_payment')
        if not request.saved_token or not request.customer.gateway_customer_id:
            raise GatewayError('Link a bank account and accept debit consent before paying', code='bank_setup_required')
        charge = self.stripe._call('POST', '/charges', {'amount': request.amount_minor, 'currency': 'usd',
            'customer': request.customer.gateway_customer_id, 'source': request.saved_token,
            'metadata': {'payment_id': request.payment_id}, 'expand': ['balance_transaction']}, request.idempotency_key)
        return self._result(charge, request)

    def fetch(self, request):
        return self._result(self.stripe._call('GET', f'/charges/{request.gateway_order_id}', {'expand': ['balance_transaction']}), request)

    def confirm(self, request, client_data):
        return self.fetch(request)

    def capture(self, request):
        raise GatewayError('ACH capture is automatic', code='unsupported_capture')

    def cancel(self, request):
        raise GatewayError('An initiated ACH debit must finish before refunding', code='processing')

    def refund(self, request, amount_minor, reason, idempotency_key):
        result = self.stripe._call('POST', '/refunds', {'charge': request.gateway_payment_id, 'amount': amount_minor}, idempotency_key)
        return RefundResult({'succeeded': 'succeeded', 'failed': 'failed'}.get(result.get('status'), 'pending'), result.get('id'),
                            raw={'id': result.get('id'), 'status': result.get('status')})

    def save_method(self, customer, client_data):
        raise GatewayError('Use the authenticated bank-link setup flow', code='bank_setup_required')

    def remove_method(self, token, gateway_customer_id):
        from urllib.parse import quote
        self.stripe._call('DELETE', f'/customers/{quote(gateway_customer_id, safe="")}/sources/{quote(token, safe="")}')

    def parse_webhook(self, headers, raw_body):
        header = next((value for key, value in headers.items() if key.lower() == 'stripe-signature'), '')
        if not verify_signature(header, raw_body, settings.STRIPE_WEBHOOK_SECRET):
            raise WebhookSignatureError('Invalid bank processor signature')
        event = json.loads(raw_body)
        kind = {'charge.succeeded': 'payment.succeeded', 'charge.failed': 'payment.failed'}.get(event.get('type'))
        if not kind:
            return []
        charge = event['data']['object']
        return [WebhookEvent(event_id=event['id'], type=kind, gateway_order_id=charge['id'], gateway_payment_id=charge['id'],
                              amount_minor=charge['amount'], currency=charge['currency'].upper(), raw={'id': event['id'], 'type': event['type']})]
