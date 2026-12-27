"""Audited, idempotent platform-to-enterprise Stripe transfers."""
from datetime import datetime
from fastapi import HTTPException
from app.models.payment_model import GatewayConnection, MerchantSettlement, Payment, PayoutAttempt, Refund, SettlementItem
from app.services import currency_service, finance_audit, payment_eligibility, payment_notifications, payment_policy
from app.services.payment_gateways import get_gateway
from app.services.payment_gateways.base import GatewayError
from app.utils.money import to_minor


def verify_eligible(db, settlement):
    from app.services.settlement_service import get_config
    if get_config(db, settlement.tenant_id).hold:
        raise HTTPException(409, 'Enterprise payouts are on hold')
    items = db.query(SettlementItem).filter_by(settlement_id=settlement.id, kind='payment').all()
    payments = [db.get(Payment, item.payment_id) for item in items]
    if not payments or any(not p or not payment_eligibility.eligible(db, p, datetime.utcnow()) for p in payments):
        raise HTTPException(409, 'Settlement contains funds that are not eligible for payout')
    from sqlalchemy import or_
    refund = db.query(Refund).filter(Refund.payment_id.in_([p.id for p in payments]),
        Refund.status.in_(['requested', 'approved', 'processing', 'completed']),
        or_(Refund.settlement_id.is_(None), Refund.settlement_id != settlement.id)).first()
    if refund:
        raise HTTPException(409, 'Rebuild the settlement after accounting for outstanding refunds')
    return payments


def transfer(db, actor, id, *, access_token=None):
    row = db.query(MerchantSettlement).filter_by(id=id).populate_existing().with_for_update().first()
    if not row:
        raise HTTPException(404, 'Settlement not found')
    attempt = db.query(PayoutAttempt).filter_by(settlement_id=id).first()
    if attempt:
        return {'id': attempt.id, 'status': attempt.status, 'reference': attempt.gateway_reference}
    if row.status != 'pending' or row.net_amount <= 0:
        raise HTTPException(409, 'Only positive pending settlements can be transferred')
    payments = verify_eligible(db, row)
    if any(payment.provider not in ('stripe', 'plaid') for payment in payments):
        raise HTTPException(422, 'Automatic Stripe transfers require funds collected through Stripe')
    connection = db.query(GatewayConnection).filter_by(tenant_id=row.tenant_id, provider='stripe', status='active').first()
    if not connection:
        raise HTTPException(409, 'An active enterprise payout connection is required')
    attempt = PayoutAttempt(settlement_id=row.id, provider='stripe', destination=connection.account_id, status='submitting')
    db.add(attempt)
    row.status = 'processing'
    db.flush()
    key = f'payout-{attempt.id}'
    finance_audit.record(db, actor, 'payout_requested', 'settlement', row.id, after={'request_id': key}, tenant_id=row.tenant_id)
    db.commit()  # Persist intent before the external side effect; never blindly retry an ambiguous transfer.
    return _submit(db, actor, row, attempt, key, access_token)


def _submit(db, actor, row, attempt, key, access_token=None):
    gateway = get_gateway('stripe')
    try:
        result = gateway._call('POST', '/transfers', {'amount': to_minor(row.net_amount, currency_service.decimals_for(db, row.currency)),
                    'currency': row.currency.lower(), 'destination': attempt.destination,
                    'metadata': {'settlement_id': str(row.id), 'payout_attempt_id': str(attempt.id)}}, key)
    except GatewayError as exc:
        attempt.status = 'unknown' if exc.retryable else 'failed'
        if not exc.retryable:
            row.status, row.failure_reason = 'failed', 'The provider rejected the transfer'
        db.commit()
        raise HTTPException(502, 'Transfer outcome needs reconciliation; no second transfer will be submitted' if exc.retryable else 'The provider rejected the transfer')
    attempt.gateway_reference, attempt.status = result['id'], 'transferred'
    row.status, row.paid_at, row.payout_reference = 'paid', datetime.utcnow(), result['id']
    finance_audit.record(db, actor, 'payout_transferred', 'settlement', row.id,
                         after={'reference': result['id'], 'destination': attempt.destination}, tenant_id=row.tenant_id)
    db.commit()
    payment_notifications.notify_settlement_completed(row.id, access_token=access_token or getattr(actor, 'token', None))
    return {'id': attempt.id, 'status': attempt.status, 'reference': attempt.gateway_reference}


def retry(db, actor, id):
    from datetime import timedelta
    attempt = db.query(PayoutAttempt).filter_by(id=id).with_for_update().first()
    if not attempt:
        raise HTTPException(404, 'Payout attempt not found')
    if attempt.status not in ('unknown', 'submitting') or datetime.utcnow() - attempt.created_at > timedelta(hours=5):
        raise HTTPException(409, 'This transfer needs provider reconciliation instead of replay')
    row = db.query(MerchantSettlement).filter_by(id=attempt.settlement_id).with_for_update().one()
    if row.status != 'processing':
        raise HTTPException(409, 'Settlement is not awaiting this transfer')
    verify_eligible(db, row)
    return _submit(db, actor, row, attempt, f'payout-{attempt.id}')


def reconcile(db, actor, id, reference):
    attempt = db.query(PayoutAttempt).filter_by(id=id).with_for_update().first()
    if not attempt:
        raise HTTPException(404, 'Payout attempt not found')
    settlement = db.get(MerchantSettlement, attempt.settlement_id)
    from app.services.payment_gateways.paypal_gateway import ident
    try:
        result = get_gateway('stripe')._call('GET', f'/transfers/{ident(reference)}')
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    expected = to_minor(settlement.net_amount, currency_service.decimals_for(db, settlement.currency))
    if result.get('amount') != expected or result.get('currency') != settlement.currency.lower() or result.get('destination') != attempt.destination or \
            result.get('metadata', {}).get('payout_attempt_id') != str(attempt.id):
        raise HTTPException(409, 'Provider transfer does not match this payout intent')
    if result.get('reversed') or result.get('amount_reversed', 0):
        attempt.status, settlement.status = 'reversed', 'review'
    else:
        attempt.status, settlement.status = 'transferred', 'paid'
        settlement.paid_at = datetime.fromtimestamp(result['created'], __import__('datetime').timezone.utc).replace(tzinfo=None)
    attempt.gateway_reference = settlement.payout_reference = result['id']
    finance_audit.record(db, actor, 'payout_reconciled', 'settlement', settlement.id,
                         after={'status': attempt.status, 'reference': result['id']}, tenant_id=settlement.tenant_id)
    db.commit()
    payment_notifications.notify_settlement_completed(settlement.id, access_token=getattr(actor, 'token', None))  # sends only if paid, once
    return {'id': attempt.id, 'status': attempt.status, 'reference': attempt.gateway_reference}


def run_due(db, *, access_token=None):
    if payment_policy.read(db)['settlement_mode'] != 'automatic':
        return {'transferred': 0, 'skipped': 0}
    ids = [id for (id,) in db.query(MerchantSettlement.id).filter_by(status='pending').limit(100)]
    result = {'transferred': 0, 'skipped': 0}
    for id in ids:
        try:
            outcome = transfer(db, None, id, access_token=access_token)
            result['transferred' if outcome['status'] == 'transferred' else 'skipped'] += 1
        except HTTPException:
            db.rollback()
            result['skipped'] += 1
    return result
