"""Connected enterprise payout accounts; customer charges remain on the platform.

Accounts are created with Stripe Accounts v2 (POST /v2/core/accounts) and must be able to receive transfers from the platform's balance (a
"recipient"). Who carries their losses (STRIPE_CONNECT_LOSSES_COLLECTOR) follows the platform's Connect settings, and decides the rest:

* "stripe": full Dashboard, Stripe collects its fees, and the account is also a merchant (card_payments): Stripe does not offer this to a
  recipient-only account.
* "application": Express Dashboard, the platform collects the fees and carries the losses, recipient only.
"""
import hashlib
import json
from datetime import datetime

from fastapi import HTTPException
from app.core.config import settings
from app.models.enterprise_model import Enterprise
from app.models.payment_model import GatewayConnection
from app.services import finance_audit, payment_policy
from app.services.payment_gateways import get_gateway
from app.services.payment_gateways.base import GatewayError

# v2 refusals that mean "this account was not set up through Accounts v2"
OLD_ACCOUNT_CODES = ('v1_account_instead_of_v2_account', 'configs_must_match_to_use_account_links')


def tenant(actor, tenant_id):
    if actor.is_super_admin:
        if not tenant_id:
            raise HTTPException(422, 'tenant_id is required')
        return tenant_id
    if actor.role != 'merchant' or (tenant_id and tenant_id != actor.tenant_id):
        raise HTTPException(403, 'Only your own enterprise connection can be managed')
    return actor.tenant_id


def account_params(country, tenant_id, contact_email, display_name=None):
    losses = settings.STRIPE_CONNECT_LOSSES_COLLECTOR
    configuration = {'recipient': {'capabilities': {'stripe_balance': {'stripe_transfers': {'requested': True}}}}}
    if losses == 'stripe':
        configuration['merchant'] = {'capabilities': {'card_payments': {'requested': True}}}
    return {'contact_email': contact_email, 'display_name': display_name or contact_email,
            'dashboard': 'full' if losses == 'stripe' else 'express', 'identity': {'country': country}, 'configuration': configuration,
            'defaults': {'responsibilities': {'fees_collector': losses, 'losses_collector': losses}},
            'metadata': {'tenant_id': str(tenant_id)}}


def _new_account(db, actor, tenant_id, country, supplied_email):
    business = db.query(Enterprise).filter(Enterprise.tenant_id == tenant_id, Enterprise.is_deleted.is_(False)).order_by(Enterprise.created_at).first()
    # A Super Admin's own address is never used: it is not the business's.
    email = supplied_email or (business.business_email if business else None) or (None if actor.is_super_admin else actor.email)
    if not email or '@' not in email:
        raise HTTPException(422, {'code': 'CONTACT_EMAIL_REQUIRED', 'message': 'Send contact_email: Stripe needs one to create the account'})
    name = (business.business_short_name or business.business_legal_name) if business else None
    return account_params(country, tenant_id, email.strip(), name)


def _onboarding_link(gateway, account_id, *, just_created):
    urls = {'refresh_url': settings.FRONTEND_URL, 'return_url': settings.FRONTEND_URL}
    try:
        return gateway._call('POST', '/core/account_links', {'account': account_id, 'use_case': {'type': 'account_onboarding', 'account_onboarding': urls}},
                             v2=True)
    except GatewayError as refused:
        if just_created or refused.code not in OLD_ACCOUNT_CODES:
            raise
        try:                                                    # an account connected before Accounts v2
            return gateway._call('POST', '/account_links', {'account': account_id, 'type': 'account_onboarding', **urls})
        except GatewayError:
            raise refused


def _epoch(value):
    """expires_at as seconds since 1970, as this API has always returned it (v2 sends an ISO timestamp)."""
    return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()) if isinstance(value, str) else value


def connect(db, actor, tenant_id, country, contact_email=None):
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
        just_created = not row.account_id
        if just_created:
            params = _new_account(db, actor, tenant_id, country, contact_email)
            # the key names what is sent: Stripe refuses a reused key with different parameters
            digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:24]
            account = gateway._call('POST', '/core/accounts', params, f'account-v2-{tenant_id}-{digest}', v2=True)
            row.account_id = account['id']
            db.commit()
        link = _onboarding_link(gateway, row.account_id, just_created=just_created)
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    finance_audit.record(db, actor, 'gateway_onboarding', 'gateway_connection', row.id, tenant_id=tenant_id)
    db.commit()
    return {'provider': 'stripe', 'status': row.status, 'onboarding_url': link['url'], 'expires_at': _epoch(link.get('expires_at'))}


def _transfer_state(gateway, account_id):
    """(can receive transfers, what the business still has to give Stripe)."""
    try:
        account = gateway._call('GET', f'/core/accounts/{account_id}', {'include': ['configuration.recipient', 'requirements']}, v2=True)
    except GatewayError as exc:
        if exc.code != 'v1_account_instead_of_v2_account':
            raise
        account = {}
    recipient = (account.get('configuration') or {}).get('recipient') or {}
    state = (((recipient.get('capabilities') or {}).get('stripe_balance') or {}).get('stripe_transfers') or {}).get('status')
    if state is None:                                           # an account connected before Accounts v2
        old = gateway._call('GET', f'/accounts/{account_id}')
        return old.get('capabilities', {}).get('transfers') == 'active', old.get('requirements', {}).get('currently_due', [])
    entries = (account.get('requirements') or {}).get('entries') or []
    due = [entry.get('description') for entry in entries
           if entry.get('awaiting_action_from') == 'user' and (entry.get('minimum_deadline') or {}).get('status') in ('currently_due', 'past_due')]
    return state == 'active', due


def refresh(db, actor, tenant_id):
    tenant_id = tenant(actor, tenant_id)
    row = db.query(GatewayConnection).filter_by(tenant_id=tenant_id, provider='stripe').first()
    if not row or not row.account_id:
        raise HTTPException(404, 'Gateway connection not found')
    try:
        active, due = _transfer_state(get_gateway('stripe'), row.account_id)
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    row.status = 'active' if active else 'pending'
    db.commit()
    return {'id': row.id, 'provider': row.provider, 'status': row.status, 'account_id': row.account_id, 'requirements_due': due}
