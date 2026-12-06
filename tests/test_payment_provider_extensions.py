import base64
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4
import pytest
from fastapi import HTTPException
from app.core.config import settings
from app.models.payment_model import Payment, PaymentEvidence, PayoutAttempt, GatewayConnection, MerchantSettlement
from app.services import payment_crypto, payment_payouts
from app.services.payment_gateways.base import GatewayRequest, GatewayError, GatewayTimeout, SUCCEEDED
from app.services.payment_gateways.paypal_gateway import PayPalGateway
from tests.pay_support import world, TENANT_A  # noqa: F401
from tests.test_pay_settlements import sale, run


def test_paypal_checks_ownership_amount_and_currency_before_capture(monkeypatch):
    gateway = PayPalGateway()
    request = GatewayRequest(payment_id='internal', amount_minor=1234, currency='USD', gateway_order_id='order')
    calls = []
    def call(method, path, *args):
        calls.append((method, path))
        return {'id': 'order', 'status': 'APPROVED', 'purchase_units': [{'custom_id': 'someone-else', 'amount': {'currency_code': 'USD', 'value': '12.34'}}]}
    monkeypatch.setattr(gateway, '_call', call)
    with pytest.raises(GatewayError):
        gateway.confirm(request, {})
    assert all(method == 'GET' for method, _ in calls)


def test_paypal_capture_and_refund_have_stable_idempotency_keys(monkeypatch):
    gateway = PayPalGateway()
    request = GatewayRequest(payment_id='internal', amount_minor=1234, currency='USD', gateway_order_id='order', gateway_payment_id='capture')
    calls = []
    def call(method, path, payload=None, key=None):
        calls.append((method, path, payload, key))
        if path.endswith('/refund'):
            return {'id': 'refund', 'status': 'COMPLETED'}
        unit = {'custom_id': 'internal', 'amount': {'currency_code': 'USD', 'value': '12.34'}}
        if path.endswith('/capture') or any(path_.endswith('/capture') for _, path_, _, _ in calls):
            unit['payments'] = {'captures': [{'id': 'capture', 'status': 'COMPLETED', 'amount': unit['amount']}]}
        return {'id': 'order', 'status': 'APPROVED', 'purchase_units': [unit]}
    monkeypatch.setattr(gateway, '_call', call)
    assert gateway.confirm(request, {}).status == SUCCEEDED
    assert calls[-2][3] == 'capture-internal'
    assert gateway.refund(request, 500, None, 'refund-key').status == 'succeeded'
    assert calls[-1][2] == {'amount': {'currency_code': 'USD', 'value': '5.00'}}
    assert calls[-1][3] == 'refund-key'


def test_paypal_webhook_requires_provider_verification(monkeypatch):
    from app.services.payment_gateways.base import WebhookSignatureError
    monkeypatch.setattr(settings, 'PAYPAL_WEBHOOK_ID', 'hook')
    gateway = PayPalGateway()
    with pytest.raises(WebhookSignatureError):
        gateway.parse_webhook({}, b'{}')
    monkeypatch.setattr(gateway, '_call', lambda *args: {'verification_status': 'FAILURE'})
    headers = {f'paypal-{key}': 'value' for key in ['auth-algo', 'cert-url', 'transmission-id', 'transmission-sig', 'transmission-time']}
    with pytest.raises(WebhookSignatureError):
        gateway.parse_webhook(headers, b'{"id":"event"}')


def test_envelope_encryption_binds_ciphertext_to_owner_and_rotates_wrapping_key(monkeypatch):
    keys = {}
    def kms(operation, payload):
        if operation == 'encrypt':
            keys['vault:v1:test'] = payload['plaintext']
            return {'ciphertext': 'vault:v1:test'}
        if operation == 'rewrap':
            keys['vault:v2:test'] = keys[payload['ciphertext']]
            return {'ciphertext': 'vault:v2:test'}
        return {'plaintext': keys[payload['ciphertext']]}
    monkeypatch.setattr(payment_crypto, '_call', kms)
    encrypted = payment_crypto.encrypt('sensitive-token', 'owner-a')
    assert 'sensitive-token' not in str(encrypted)
    assert len(base64.b64decode(keys['vault:v1:test'])) == 32
    assert payment_crypto.decrypt(encrypted, 'owner-a') == 'sensitive-token'
    with pytest.raises(Exception):
        payment_crypto.decrypt(encrypted, 'owner-b')
    rotated = payment_crypto.rewrap(encrypted)
    assert rotated['ciphertext'] == encrypted['ciphertext']
    assert payment_crypto.decrypt(rotated, 'owner-a') == 'sensitive-token'


def test_vault_has_no_insecure_plaintext_fallback(monkeypatch):
    monkeypatch.setattr(settings, 'PAYMENT_VAULT_URL', 'http://insecure.invalid')
    with pytest.raises(RuntimeError):
        payment_crypto.encrypt('secret', 'owner')


def test_payout_timeout_is_reserved_and_cannot_submit_a_second_transfer(world, monkeypatch):
    payment = sale(world)
    world.db.get(Payment, UUID(payment['id'])).provider = 'stripe'
    world.db.add(GatewayConnection(tenant_id=TENANT_A, provider='stripe', account_id='acct_enterprise', status='active'))
    world.db.commit()
    settlement = run(world)['settlement']
    calls = []
    class Gateway:
        def _call(self, *args):
            calls.append(args)
            raise GatewayTimeout()
    monkeypatch.setattr(payment_payouts, 'get_gateway', lambda provider: Gateway())
    with pytest.raises(HTTPException) as error:
        payment_payouts.transfer(world.db, None, UUID(settlement['id']))
    assert error.value.status_code == 502
    second = payment_payouts.transfer(world.db, None, UUID(settlement['id']))
    assert second['status'] == 'unknown' and len(calls) == 1
    assert world.db.get(MerchantSettlement, UUID(settlement['id'])).status == 'processing'
    assert world.as_user(world.people.root).post(f"/settlements/{settlement['id']}/cancel", json={'reason': 'Try again'}).status_code == 409


def test_force_cannot_settle_uncleared_or_undelivered_funds(world):
    payment = sale(world)
    evidence = world.db.get(PaymentEvidence, UUID(payment['id']))
    evidence.clearing_status = 'pending'
    world.db.commit()
    assert run(world, force=True)['settlement'] is None


def test_recurring_crash_replay_uses_same_gateway_identity(world, monkeypatch):
    from app.services.payment_gateways.test_gateway import TestGateway, ORDERS
    from tests.test_payment_module import enroll
    from app.services import billing_subscriptions
    from app.models.payment_model import BillingSubscription
    sub, body = enroll(world)
    row = world.db.get(BillingSubscription, UUID(sub['id']))
    original = TestGateway.create
    interrupted = []
    def lost_answer(self, request):
        result = original(self, request)
        if not interrupted:
            interrupted.append(request.idempotency_key)
            raise GatewayTimeout()
        return result
    monkeypatch.setattr(TestGateway, 'create', lost_answer)
    due = row.next_billing_at
    billing_subscriptions.run_due(world.db, due)
    count = len(ORDERS)
    billing_subscriptions.run_due(world.db, due)
    assert len(ORDERS) == count
    assert row.status == 'active' and row.next_billing_at > due
