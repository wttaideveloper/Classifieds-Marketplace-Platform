"""Server-owned setup sessions bind gateway consent to the authenticated customer."""
from uuid import uuid4
from fastapi import HTTPException
from app.core.config import settings
from app.models.payment_model import PaymentMethodSetup, SavedPaymentMethod
from app.services.payment_gateways import get_gateway
from app.services.payment_gateways.base import GatewayError
from app.services.payment_policy import read


def begin(db, actor, provider):
    if not read(db)["saved_methods_enabled"]:
        raise HTTPException(403, "Saving payment methods is disabled")
    gateway = get_gateway(provider)
    id = uuid4()
    old = db.query(SavedPaymentMethod).filter_by(user_id=actor.user_uuid, provider=provider).first()
    customer = old.gateway_customer_id if old else None
    try:
        if provider == "stripe":
            if not customer:
                customer = gateway._call("POST", "/customers", {"email": actor.email, "metadata": {"user_id": actor.id}}, f"customer-{actor.id}")["id"]
            setup = gateway._call("POST", "/setup_intents", {"customer": customer, "usage": "off_session",
                        "payment_method_types": ["card"], "metadata": {"user_id": actor.id}}, f"setup-{id}")
            client = {"client_secret": setup["client_secret"], "publishable_key": settings.STRIPE_PUBLISHABLE_KEY}
        else:
            payload = {"payment_source": {"paypal": {"description": "Save PayPal for future purchases", "usage_type": "PLATFORM",
                        "usage_pattern": "RECURRING_PREPAID",
                        "experience_context": {"return_url": settings.FRONTEND_URL, "cancel_url": settings.FRONTEND_URL}}}}
            if customer:
                payload["customer"] = {"id": customer}
            setup = gateway._call("POST", "/v3/vault/setup-tokens", payload, f"setup-{id}")
            customer = setup.get("customer", {}).get("id")
            client = {"approval_url": next((link["href"] for link in setup.get("links", []) if link["rel"] == "approve"), None)}
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    row = PaymentMethodSetup(id=id, user_id=actor.user_uuid, provider=provider, gateway_customer_id=customer, gateway_setup_id=setup["id"])
    db.add(row)
    db.commit()
    return {"id": id, "provider": provider, **client}


def complete(db, actor, setup_id):
    if not read(db)["saved_methods_enabled"]:
        raise HTTPException(403, "Saving payment methods is disabled")
    setup = db.query(PaymentMethodSetup).filter_by(id=setup_id, user_id=actor.user_uuid).with_for_update().first()
    if not setup:
        raise HTTPException(404, "Setup session not found")
    if setup.status == "completed":
        raise HTTPException(409, "Setup already completed; retrieve your saved payment methods")
    gateway = get_gateway(setup.provider)
    try:
        if setup.provider == "stripe":
            result = gateway._call("GET", f"/setup_intents/{setup.gateway_setup_id}")
            if result.get("status") != "succeeded" or result.get("customer") != setup.gateway_customer_id or result.get("usage") != "off_session":
                raise HTTPException(409, "Complete recurring consent in the gateway checkout")
            token = result["payment_method"]
            method = gateway._call("GET", f"/payment_methods/{token}")
            if method.get("customer") != setup.gateway_customer_id:
                raise HTTPException(409, "Payment method customer mismatch")
            card = method.get("card", {})
            customer = setup.gateway_customer_id
        else:
            result = gateway._call("GET", f"/v3/vault/setup-tokens/{setup.gateway_setup_id}")
            if result.get("status") != "APPROVED":
                raise HTTPException(409, "Approve the PayPal setup session first")
            result = gateway._call("POST", "/v3/vault/payment-tokens",
                {"payment_source": {"token": {"id": setup.gateway_setup_id, "type": "SETUP_TOKEN"}}}, f"vault-{setup.id}")
            token, customer = result["id"], result["customer"]["id"]
            if setup.gateway_customer_id and setup.gateway_customer_id != customer:
                raise HTTPException(409, "PayPal customer mismatch")
            card = {"brand": "paypal"}
    except GatewayError as exc:
        raise HTTPException(502, exc.message) from exc
    existing = db.query(SavedPaymentMethod).filter_by(user_id=actor.user_uuid, provider=setup.provider, token=token).first()
    row = existing or SavedPaymentMethod(user_id=actor.user_uuid, provider=setup.provider, token=token)
    row.gateway_customer_id, row.recurring_ready, row.is_active = customer, True, True
    for key in ("brand", "last4", "exp_month", "exp_year"):
        setattr(row, key, card.get(key))
    db.add(row)
    setup.status = "completed"
    db.commit()
    from app.api.v1.endpoints.payment_method import _out
    return _out(row)
