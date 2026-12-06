from datetime import datetime, timedelta
from uuid import UUID, uuid4
import hashlib
from app.models.payment_model import BillingSubscription, Payment, PaymentEvidence, SubscriptionCycle
from app.services import billing_subscriptions, payment_eligibility, payment_routing
from tests.pay_support import world, TENANT_A, TENANT_B, cart_order  # noqa: F401


def test_gateway_lock_is_enforced_and_enterprise_cannot_unlock(world):
    root = world.as_user(world.people.root)
    assert root.put('/billing/policy', json={'platform_gateway': 'test'}).status_code == 200
    merchant = world.as_user(world.people.asha)
    assert merchant.put('/billing/policy', json={'platform_gateway': 'test', 'enterprise_gateway_selection': True}).status_code == 403
    assert merchant.put('/settlements/config', json={'payment_gateway': 'test'}).status_code == 403
    world.as_user(world.people.root).put('/billing/policy', json={'platform_gateway': 'test', 'enterprise_gateway_selection': True})
    assert world.as_user(world.people.asha).put('/settlements/config', json={'payment_gateway': 'test'}).status_code == 200
    assert payment_routing.for_tenant(world.db, TENANT_A) == ('test', 'enterprise')
    world.as_user(world.people.root).put('/billing/policy', json={'platform_gateway': 'test'})
    assert payment_routing.for_tenant(world.db, TENANT_A) == ('test', 'platform_default')


def test_agreement_signing_is_tenant_scoped_immutable_and_hash_bound(world):
    body = {'tenant_id': str(TENANT_A), 'title': 'Payment agreement', 'terms': 'Pay monthly.\nNo raw card details.',
            'commission_terms': 'Commission: 5%', 'settlement_terms': 'Seven days after delivery and cleared funds.'}
    response = world.as_user(world.people.root).post('/billing/agreements', json=body)
    assert response.status_code == 201, response.text
    id = response.json()['id']
    assert world.as_user(world.people.asha).get(f'/billing/agreements/{id}').status_code == 404
    issued = world.as_user(world.people.root).post(f'/billing/agreements/{id}/issue').json()
    signature = {'signer_name': 'Asha Merchant', 'accept_terms': True, 'content_hash': issued['content_hash']}
    assert world.as_user(world.people.bela).post(f'/billing/agreements/{id}/sign', json=signature).status_code == 404
    assert world.as_user(world.people.asha).post(f'/billing/agreements/{id}/sign', json={**signature, 'content_hash': '0' * 64}).status_code == 409
    signed = world.as_user(world.people.asha).post(f'/billing/agreements/{id}/sign', json=signature)
    assert signed.status_code == 200, signed.text
    pdf = world.as_user(world.people.asha).get(f'/billing/agreements/{id}/pdf')
    assert pdf.content.startswith(b'%PDF')
    assert hashlib.sha256(pdf.content).hexdigest() == signed.json()['pdf_hash']
    assert world.as_user(world.people.asha).post(f'/billing/agreements/{id}/sign', json=signature).status_code == 409
    assert world.as_user(world.people.bela).get(f'/billing/agreements/{id}/pdf').status_code == 404


def test_month_end_anchor_and_leap_year():
    jan = datetime(2024, 1, 31, 12)
    feb = billing_subscriptions.next_period(jan, 'month', 1, jan)
    assert feb == datetime(2024, 2, 29, 12)
    assert billing_subscriptions.next_period(feb, 'month', 1, jan) == datetime(2024, 3, 31, 12)
    assert billing_subscriptions.next_period(feb, 'year', 1, feb) == datetime(2025, 2, 28, 12)


def enroll(world):
    plan = world.as_user(world.people.asha).post('/billing/plans', json={'tenant_id': str(TENANT_A), 'name': 'Monthly coaching',
            'kind': 'service', 'item_reference': 'coaching', 'amount': '100', 'currency': 'INR', 'interval': 'month'} )
    assert plan.status_code == 201, plan.text
    method = world.as_user(world.people.priya).post('/payment-methods', json={'token': 'tok_saved_visa_4242'}).json()
    body = {'request_id': str(uuid4()), 'plan_id': plan.json()['id'], 'saved_method_id': method['id'], 'billing': {'country': 'IN'}, 'recurring_consent': True}
    response = world.as_user(world.people.priya).post('/billing/subscriptions', json=body)
    assert response.status_code == 201, response.text
    return response.json(), body


def test_recurring_billing_deduplicates_creation_and_renews_once(world):
    sub, body = enroll(world)
    assert sub['status'] == 'active'
    repeated = world.as_user(world.people.priya).post('/billing/subscriptions', json=body)
    assert repeated.json()['id'] == sub['id']
    assert world.db.query(Payment).count() == 1
    row = world.db.get(BillingSubscription, UUID(sub['id']))
    due = row.next_billing_at
    billing_subscriptions.run_due(world.db, due)
    billing_subscriptions.run_due(world.db, due)
    assert world.db.query(Payment).count() == 2
    assert world.db.query(SubscriptionCycle).filter_by(status='paid').count() == 2
    assert world.as_user(world.people.ravi).get(f"/billing/subscriptions/{sub['id']}/history").status_code == 404


def test_cancellation_at_period_end_prevents_another_charge(world):
    sub, _ = enroll(world)
    response = world.as_user(world.people.priya).post(f"/billing/subscriptions/{sub['id']}/cancel", json={'at_period_end': True})
    assert response.status_code == 200
    row = world.db.get(BillingSubscription, UUID(sub['id']))
    billing_subscriptions.run_due(world.db, row.next_billing_at)
    assert world.db.query(Payment).count() == 1
    assert row.status == 'cancelled'


def test_hold_starts_at_delivery_and_clearing_is_separate(world):
    order = cart_order(world, world.people.priya)
    payment = world.as_user(world.people.priya).post('/payments', json={'purchase_type': 'cart_order', 'purchase_id': str(order.id)}).json()['payment']
    world.as_user(world.people.priya).post(f"/payments/{payment['id']}/verify", json={'test_token': 'tok_success'})
    row = world.db.get(Payment, UUID(payment['id']))
    now = datetime.utcnow()
    assert not payment_eligibility.eligible(world.db, row, now)
    order.status, order.delivered_at = 'delivered', now - timedelta(days=6)
    evidence = PaymentEvidence(payment_id=row.id, clearing_status='cleared', cleared_at=now - timedelta(days=8), source='gateway_report', reference='verified-ref')
    world.db.add(evidence)
    world.db.commit()
    assert payment_eligibility.eligibility(world.db, row, now)['reasons'] == ['holding_period']
    assert payment_eligibility.eligible(world.db, row, now + timedelta(days=1))
    evidence.clearing_status = 'reversed'
    world.db.commit()
    assert not payment_eligibility.eligible(world.db, row, now + timedelta(days=2))


def test_automatic_settlement_is_disabled_in_manual_mode(world):
    from app.services.settlement_service import run_due
    assert run_due(world.db, scheduled=True)['mode'] == 'manual'


def test_saved_method_policy_does_not_prevent_removing_existing_methods(world):
    method = world.as_user(world.people.priya).post('/payment-methods', json={'token': 'tok_saved_visa_4242'}).json()
    world.as_user(world.people.root).put('/billing/policy', json={'platform_gateway': 'test', 'saved_methods_enabled': False})
    assert world.as_user(world.people.priya).post('/payment-methods', json={'token': 'tok_saved_visa_1111'}).status_code == 403
    assert world.as_user(world.people.priya).delete('/payment-methods/' + method['id']).status_code == 200


def test_product_subscription_creates_one_stock_reserved_refill_per_paid_cycle(world):
    from app.models.product_model import Product
    from app.models.enterprise_model import Enterprise
    from app.models.cart_model import Order
    enterprise = world.db.query(Enterprise).filter_by(tenant_id=TENANT_A).one()
    product = Product(enterprise_id=enterprise.id, tenant_id=TENANT_A, product_name='Vitamins', product_category='Supplements',
                      product_price=100, stock_quantity=2, status='active', currency='INR')
    world.db.add(product)
    world.db.commit()
    plan = world.as_user(world.people.asha).post('/billing/plans', json={'tenant_id': str(TENANT_A), 'name': 'Vitamin refill',
            'kind': 'product', 'item_reference': str(product.id), 'amount': '100', 'currency': 'INR', 'interval': 'month'})
    assert plan.status_code == 201, plan.text
    method = world.as_user(world.people.priya).post('/payment-methods', json={'token': 'tok_saved_visa_4242'}).json()
    body = {'request_id': str(uuid4()), 'plan_id': plan.json()['id'], 'saved_method_id': method['id'], 'billing': {'country': 'IN'},
            'recurring_consent': True, 'shipping': {'full_name': 'Priya', 'phone': '1234567890', 'line1': '12 Test Road', 'city': 'Pune',
                                                  'state': 'Maharashtra', 'zip': '411001', 'country': 'IN'}}
    response = world.as_user(world.people.priya).post('/billing/subscriptions', json=body)
    assert response.status_code == 201, response.text
    sub = world.db.get(BillingSubscription, UUID(response.json()['id']))
    cycle = world.db.query(SubscriptionCycle).filter_by(subscription_id=sub.id).one()
    order = world.db.get(Order, cycle.fulfillment_order_id)
    assert order.status == 'confirmed' and order.shipping_country == 'IN'
    assert len(order.items) == 1 and order.items[0].stock_debited == 1
    assert product.stock_quantity == 1
    due = sub.next_billing_at
    billing_subscriptions.run_due(world.db, due)
    billing_subscriptions.run_due(world.db, due)
    assert world.db.query(Order).count() == 2
    assert product.stock_quantity == 0
    billing_subscriptions.run_due(world.db, sub.next_billing_at)
    assert world.db.query(Payment).count() == 2  # Out-of-stock products are not charged.


def test_service_completion_is_enterprise_scoped_and_starts_the_hold(world):
    sub, _ = enroll(world)
    cycle = world.db.query(SubscriptionCycle).filter_by(subscription_id=UUID(sub['id'])).one()
    assert world.as_user(world.people.bela).post(f'/billing/subscription-cycles/{cycle.id}/complete').status_code == 404
    assert world.as_user(world.people.priya).post(f'/billing/subscription-cycles/{cycle.id}/complete').status_code == 403
    assert world.as_user(world.people.asha).post(f'/billing/subscription-cycles/{cycle.id}/complete').status_code == 200
    assert cycle.completed_at is not None
