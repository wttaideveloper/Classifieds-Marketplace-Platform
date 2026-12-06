"""Plaid Auth bank linking. Linking is not a debit authorization or proof of cleared funds."""
from uuid import uuid4
from fastapi import HTTPException
import requests
from app.core.config import settings
from app.models.payment_model import BankLink
from app.services import payment_crypto


def call(path, payload):
    if not settings.PLAID_CLIENT_ID or not settings.PLAID_SECRET:
        raise HTTPException(503, 'Plaid is not configured')
    base = 'https://sandbox.plaid.com' if settings.PLAID_ENVIRONMENT == 'sandbox' else 'https://production.plaid.com'
    try:
        response = requests.post(base + path, json={**payload, 'client_id': settings.PLAID_CLIENT_ID, 'secret': settings.PLAID_SECRET}, timeout=20)
        if response.status_code >= 400:
            raise HTTPException(502, 'Plaid rejected the bank-linking operation')
        return response.json()
    except requests.RequestException as exc:
        raise HTTPException(502, 'Plaid is temporarily unavailable') from exc


def start(actor):
    if not settings.PLAID_COUNTRY_CODES:
        raise HTTPException(503, 'Configure the supported Plaid countries before enabling bank linking')
    result = call('/link/token/create', {'user': {'client_user_id': actor.id}, 'client_name': 'Invigorate Health',
                  'products': ['auth'], 'country_codes': settings.PLAID_COUNTRY_CODES, 'language': 'en'})
    return {'link_token': result['link_token'], 'expiration': result['expiration']}


def exchange(db, actor, public_token):
    # Check KMS readiness before consuming a single-use provider token.
    payment_crypto._call('encrypt', {'plaintext': 'cmVhZGluZXNz'})
    result = call('/item/public_token/exchange', {'public_token': public_token})
    existing = db.query(BankLink).filter_by(item_id=result['item_id']).first()
    if existing and existing.user_id != actor.user_uuid:
        raise HTTPException(409, 'This bank connection is already assigned')
    row = existing or BankLink(id=uuid4(), user_id=actor.user_uuid, item_id=result['item_id'])
    row.encrypted_access_token = payment_crypto.encrypt(result['access_token'], f'bank-link:{row.id}:{actor.id}')
    row.active = True
    db.add(row)
    db.commit()
    return {'id': row.id, 'provider': 'plaid', 'active': row.active}


def remove(db, actor, id):
    row = db.query(BankLink).filter_by(id=id, user_id=actor.user_uuid, active=True).first()
    if not row:
        raise HTTPException(404, 'Bank connection not found')
    from app.models.payment_model import SavedPaymentMethod
    from app.services.payment_gateways import get_gateway
    for method in db.query(SavedPaymentMethod).filter_by(bank_link_id=id, user_id=actor.user_uuid, is_active=True):
        get_gateway(method.provider).remove_method(method.token, method.gateway_customer_id)
        method.is_active, method.is_default = False, False
    token = payment_crypto.decrypt(row.encrypted_access_token, f'bank-link:{row.id}:{actor.id}')
    call('/item/remove', {'access_token': token})
    row.active, row.encrypted_access_token = False, {}
    db.commit()
    return {'removed': True}


def save_bank_method(db, actor, id, account_id):
    from app.models.payment_model import SavedPaymentMethod
    from app.services import finance_audit, payment_policy
    from app.services.payment_gateways import get_gateway
    from app.services.payment_gateways.base import GatewayError
    if not settings.PLAID_STRIPE_ACH_ENABLED or not payment_policy.read(db)['saved_methods_enabled']:
        raise HTTPException(403, 'Saving ACH bank payment methods is disabled')
    row = db.query(BankLink).filter_by(id=id, user_id=actor.user_uuid, active=True).first()
    if not row:
        raise HTTPException(404, 'Bank connection not found')
    access = payment_crypto.decrypt(row.encrypted_access_token, f'bank-link:{row.id}:{actor.id}')
    accounts = call('/accounts/get', {'access_token': access})['accounts']
    if not any(account['account_id'] == account_id and account.get('type') == 'depository' for account in accounts):
        raise HTTPException(422, 'Select a deposit account from this bank connection')
    token = call('/processor/stripe/bank_account_token/create', {'access_token': access, 'account_id': account_id})['stripe_bank_account_token']
    stripe = get_gateway('stripe')
    try:
        customer = stripe._call('POST', '/customers', {'email': actor.email, 'metadata': {'user_id': actor.id}}, f'bank-customer-{actor.id}')['id']
        source = stripe._call('POST', f'/customers/{customer}/sources', {'source': token}, f'bank-source-{row.id}-{account_id}')
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    if source.get('country') != 'US' or source.get('currency') != 'usd' or source.get('status') != 'verified':
        raise HTTPException(409, 'A verified US/USD bank account is required for this processor')
    method = db.query(SavedPaymentMethod).filter_by(user_id=actor.user_uuid, provider='plaid', token=source['id']).first()
    if method is None:
        method = SavedPaymentMethod(user_id=actor.user_uuid, provider='plaid', token=source['id'], gateway_customer_id=customer,
                                    bank_link_id=row.id, brand='bank_account', last4=source.get('last4'), recurring_ready=True)
        db.add(method)
        db.flush()
    method.is_active = True
    finance_audit.record(db, actor, 'bank_debit_consent', 'payment_method', method.id,
                         after={'consent': True, 'terms_version': 'bank-debit-v1'})
    db.commit()
    from app.api.v1.endpoints.payment_method import _out
    return _out(method)
