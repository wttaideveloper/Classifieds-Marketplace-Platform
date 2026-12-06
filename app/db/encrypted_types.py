"""Encrypted payment PII, retaining reads of legacy plaintext for rolling migration."""
import base64
import json
from sqlalchemy import LargeBinary
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator


def enabled():
    from app.core.config import settings
    return settings.is_production if settings.PAYMENT_FIELD_ENCRYPTION is None else settings.PAYMENT_FIELD_ENCRYPTION


class EncryptedJSON(TypeDecorator):
    impl = JSONB
    cache_ok = True

    def __init__(self, context):
        super().__init__()
        self.context = context

    def process_bind_param(self, value, dialect):
        if value is None or not enabled():
            return value
        from app.services.payment_crypto import encrypt
        return {"__payment_encrypted_v1__": encrypt(json.dumps(value, ensure_ascii=False, separators=(",", ":")), self.context)}

    def process_result_value(self, value, dialect):
        if isinstance(value, dict) and "__payment_encrypted_v1__" in value:
            from app.services.payment_crypto import decrypt
            return json.loads(decrypt(value["__payment_encrypted_v1__"], self.context))
        return value


class EncryptedBytes(TypeDecorator):
    impl = LargeBinary
    cache_ok = True
    prefix = b"IH-ENCRYPTED-V1:"

    def __init__(self, context):
        super().__init__()
        self.context = context

    def process_bind_param(self, value, dialect):
        if value is None or not enabled():
            return value
        from app.services.payment_crypto import encrypt
        envelope = encrypt(base64.b64encode(value).decode(), self.context)
        return self.prefix + json.dumps(envelope).encode()

    def process_result_value(self, value, dialect):
        if value is not None and bytes(value).startswith(self.prefix):
            from app.services.payment_crypto import decrypt
            envelope = json.loads(bytes(value)[len(self.prefix):])
            return base64.b64decode(decrypt(envelope, self.context))
        return value
