"""Verify availability in the platform Stripe balance, independently of capture status."""
from datetime import datetime, timezone
from fastapi import HTTPException
from app.models.payment_model import Payment, PaymentEvidence
from app.services import finance_audit
from app.services.payment_gateways import get_gateway
from app.services.payment_gateways.base import GatewayError


def verify(db, actor, id):
    payment = db.get(Payment, id)
    if not payment:
        raise HTTPException(404, 'Payment not found')
    if payment.provider not in ('stripe', 'plaid') or not payment.gateway_order_id:
        raise HTTPException(422, 'Use verified bank/gateway report evidence for this provider')
    try:
        if payment.provider == 'plaid':
            charge = get_gateway('stripe')._call('GET', f'/charges/{payment.gateway_order_id}', {'expand': ['balance_transaction']})
            intent = {'status': charge.get('status'), 'latest_charge': charge}
        else:
            intent = get_gateway('stripe')._call('GET', f'/payment_intents/{payment.gateway_order_id}', {'expand': ['latest_charge.balance_transaction']})
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    charge = intent.get('latest_charge')
    balance = charge.get('balance_transaction') if isinstance(charge, dict) else None
    if not isinstance(balance, dict):
        raise HTTPException(409, 'Gateway has not published balance transaction evidence')
    evidence = db.get(PaymentEvidence, id) or PaymentEvidence(payment_id=id)
    evidence.disputed = bool(charge.get('disputed'))
    available_on = datetime.fromtimestamp(balance['available_on'], timezone.utc).replace(tzinfo=None)
    cleared = balance.get('status') == 'available' and intent.get('status') == 'succeeded' and available_on <= datetime.utcnow()
    evidence.clearing_status = 'cleared' if cleared else 'pending'
    evidence.cleared_at = available_on if cleared else None
    evidence.source, evidence.reference, evidence.updated_by = 'stripe_balance', balance['id'], getattr(actor, 'id', 'system')
    db.add(evidence)
    finance_audit.record(db, actor, 'clearing_verified', 'payment', id,
                         after={'status': evidence.clearing_status, 'reference': balance['id']}, tenant_id=payment.tenant_id)
    db.commit()
    return {'status': evidence.clearing_status, 'cleared_at': evidence.cleared_at, 'reference': evidence.reference}


def run_due(db):
    ids = [id for (id,) in db.query(Payment.id).filter(Payment.provider.in_(('stripe', 'plaid')), Payment.settlement_id.is_(None),
            Payment.status.in_(('succeeded', 'partially_refunded'))).order_by(Payment.captured_at).limit(200)]
    result = {'checked': 0, 'unavailable': 0}
    for id in ids:
        try:
            verify(db, None, id)
            result['checked'] += 1
        except HTTPException:
            db.rollback()
            result['unavailable'] += 1
    return result
