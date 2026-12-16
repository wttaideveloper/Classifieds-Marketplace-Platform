"""Connected enterprise payout accounts; customer charges remain on the platform."""
from fastapi import HTTPException
from app.core.config import settings
from app.models.payment_model import GatewayConnection
from app.services import finance_audit, payment_policy
from app.services.payment_gateways import get_gateway
from app.services.payment_gateways.base import GatewayError


def tenant(actor, tenant_id):
    if actor.is_super_admin:
        if not tenant_id:
            raise HTTPException(422, 'tenant_id is required')
        return tenant_id
    if actor.role != 'merchant' or (tenant_id and tenant_id != actor.tenant_id):
        raise HTTPException(403, 'Only your own enterprise connection can be managed')
    return actor.tenant_id


def account_params(country, tenant_id):
    """Stripe no longer accepts the legacy `type` field: the account is described by its controller properties instead. Only the transfers capability is
    asked for (customer charges stay on the platform). Stripe does not allow the Express dashboard when it carries the losses, hence "full" there."""
    if settings.STRIPE_CONNECT_LOSSES_COLLECTOR == 'application':
        controller = {'losses': {'payments': 'application'}, 'fees': {'payer': 'application'},
                      'stripe_dashboard': {'type': 'express'}, 'requirement_collection': 'stripe'}
    else:
        controller = {'losses': {'payments': 'stripe'}, 'fees': {'payer': 'account'},
                      'stripe_dashboard': {'type': 'full'}, 'requirement_collection': 'stripe'}
    return {'controller': controller, 'country': country, 'capabilities': {'transfers': {'requested': True}},
            'metadata': {'tenant_id': str(tenant_id)}}


def connect(db, actor, tenant_id, country):
    tenant_id = tenant(actor, tenant_id)
    if not actor.is_super_admin and not payment_policy.read(db)['enterprise_gateway_selection']:
        raise HTTPException(403, 'Enterprise gateway selection is locked')
    row = db.query(GatewayConnection).filter_by(tenant_id=tenant_id, provider='stripe').with_for_update().first()
    if row is None:
        row = GatewayConnection(tenant_id=tenant_id, provider='stripe')
        db.add(row)
        db.flush()
    gateway = get_gateway('stripe')
    try:
        if not row.account_id:
            # the key names what is sent: Stripe replays a stored error for a reused key, and refuses it with different parameters
            account = gateway._call('POST', '/accounts', account_params(country, tenant_id),
                                    f'account-{tenant_id}-{country}-{settings.STRIPE_CONNECT_LOSSES_COLLECTOR}')
            row.account_id = account['id']
            db.commit()
        link = gateway._call('POST', '/account_links', {'account': row.account_id, 'type': 'account_onboarding',
                'refresh_url': settings.FRONTEND_URL, 'return_url': settings.FRONTEND_URL})
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    finance_audit.record(db, actor, 'gateway_onboarding', 'gateway_connection', row.id, tenant_id=tenant_id)
    db.commit()
    return {'provider': 'stripe', 'status': row.status, 'onboarding_url': link['url'], 'expires_at': link.get('expires_at')}


def refresh(db, actor, tenant_id):
    tenant_id = tenant(actor, tenant_id)
    row = db.query(GatewayConnection).filter_by(tenant_id=tenant_id, provider='stripe').first()
    if not row or not row.account_id:
        raise HTTPException(404, 'Gateway connection not found')
    try:
        account = get_gateway('stripe')._call('GET', f'/accounts/{row.account_id}')
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    row.status = 'active' if account.get('capabilities', {}).get('transfers') == 'active' else 'pending'
    db.commit()
    return {'id': row.id, 'provider': row.provider, 'status': row.status, 'account_id': row.account_id,
            'requirements_due': account.get('requirements', {}).get('currently_due', [])}
