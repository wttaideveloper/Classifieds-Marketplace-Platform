"""Encryption of applicants' identity data (ID numbers and documents) and the keyed hash used to find duplicates.

KYC_KEY_PROVIDER = "local": AES-256-GCM with a key derived from KYC_ENCRYPTION_KEY (a secret the deployment holds).
KYC_KEY_PROVIDER = "vault": envelope encryption through the managed Vault Transit key already used for payment fields (payment_crypto).
In production nothing is encrypted with a fallback: without the key the request is refused (503). A cloud KMS (AWS / Google / Azure) is not wired in.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from app.core.config import settings


def _unavailable(what: str) -> HTTPException:
    return HTTPException(status_code=503, detail={"code": "ENCRYPTION_NOT_CONFIGURED", "message": f"Identity data cannot be stored: {what} is not configured"})


def _secret(configured: str, name: str) -> str:
    if configured.strip():
        return configured.strip()
    if settings.is_production:
        raise _unavailable(name)
    return "kyc-development:" + settings.SECRET_KEY


def _local() -> AESGCM:
    return AESGCM(hashlib.sha256(("kyc-enc:" + _secret(settings.KYC_ENCRYPTION_KEY, "KYC_ENCRYPTION_KEY")).encode()).digest())


def encrypt_bytes(value: bytes, context: str) -> bytes:
    if settings.KYC_KEY_PROVIDER == "vault":
        from app.services import payment_crypto

        try:
            return b"v1:" + json.dumps(payment_crypto.encrypt(base64.b64encode(value).decode(), context)).encode()
        except Exception:
            raise _unavailable("the managed Vault Transit key")
    nonce = os.urandom(12)
    return b"l1:" + nonce + _local().encrypt(nonce, value, context.encode())


def decrypt_bytes(value: bytes, context: str) -> bytes:
    if value.startswith(b"v1:"):
        from app.services import payment_crypto

        return base64.b64decode(payment_crypto.decrypt(json.loads(value[3:]), context))
    return _local().decrypt(value[3:15], value[15:], context.encode())


def encrypt_text(value: str, context: str) -> str:
    return base64.b64encode(encrypt_bytes(value.encode(), context)).decode()


def decrypt_text(value: str, context: str) -> str:
    return decrypt_bytes(base64.b64decode(value), context).decode()


def blind_index(value: str) -> str:
    """The same input always gives the same hash (so duplicates can be found without decrypting). Changing the key breaks duplicate detection."""
    key = settings.KYC_HASH_KEY.strip() or settings.KYC_ENCRYPTION_KEY
    return hmac.new(("kyc-hash:" + _secret(key, "KYC_HASH_KEY or KYC_ENCRYPTION_KEY")).encode(), value.encode(), hashlib.sha256).hexdigest()
