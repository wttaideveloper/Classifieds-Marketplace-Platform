"""AES-256-GCM envelope encryption with a managed Vault Transit wrapping key.

No local master-key fallback. Vault can be hosted on any cloud or on premises.
Transit rewrap rotates wrapping keys without exposing customer plaintext.
"""
import base64
import os
from urllib.parse import urlparse, quote
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app.core.config import settings


def _call(operation, payload):
    url = settings.PAYMENT_VAULT_URL.rstrip('/')
    if urlparse(url).scheme != 'https' or not settings.PAYMENT_VAULT_TOKEN:
        raise RuntimeError('Configure an HTTPS managed Vault Transit endpoint and service credential')
    key = quote(settings.PAYMENT_VAULT_KEY, safe='')
    response = requests.post(f'{url}/v1/transit/{operation}/{key}', headers={'X-Vault-Token': settings.PAYMENT_VAULT_TOKEN},
                             json=payload, timeout=15)
    if response.status_code >= 400:
        raise RuntimeError('Managed encryption service rejected the operation')
    return response.json()['data']


def encrypt(value: str, context: str):
    key, nonce = AESGCM.generate_key(bit_length=256), os.urandom(12)
    wrapped = _call('encrypt', {'plaintext': base64.b64encode(key).decode()})['ciphertext']
    return {'version': 1, 'wrapped_key': wrapped, 'nonce': base64.b64encode(nonce).decode(),
            'ciphertext': base64.b64encode(AESGCM(key).encrypt(nonce, value.encode(), context.encode())).decode()}


def decrypt(envelope, context: str):
    if envelope.get('version') != 1:
        raise ValueError('Unsupported encrypted record version')
    key = base64.b64decode(_call('decrypt', {'ciphertext': envelope['wrapped_key']})['plaintext'])
    return AESGCM(key).decrypt(base64.b64decode(envelope['nonce']), base64.b64decode(envelope['ciphertext']), context.encode()).decode()


def rewrap(envelope):
    return {**envelope, 'wrapped_key': _call('rewrap', {'ciphertext': envelope['wrapped_key']})['ciphertext']}
