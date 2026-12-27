"""Payment governance, counter-signed agreements and product/service recurring billing."""
from datetime import datetime
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session
from app.core.payment_access import PayActor, get_pay_actor, require_merchant_or_admin, require_super_admin
from app.db.database import get_db
from app.models.payment_model import BillingSubscription, Payment, PaymentAgreement, PaymentEvidence, SubscriptionCycle, SubscriptionPlan
from app.schemas.payment_module_schema import AgreementBody, AgreementSign, CancelSubscription, EvidenceBody, PaymentPolicyBody, PlanBody, SubscribeBody
from app.services import billing_subscriptions as billing, finance_audit, payment_agreements as agreements, payment_eligibility, payment_policy

router = APIRouter(tags=["Payment module"])


from app.schemas.payment_module_schema import SetupBody, SetupComplete
from app.schemas.payment_module_schema import BankExchange, ConnectionBody
from app.schemas.payment_module_schema import PayoutReconcile
from app.schemas.payment_module_schema import BankMethodBody


@router.post("/bank-links/{id}/payment-method")
def save_bank_method(id: UUID, body: BankMethodBody, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    from app.services.payment_bank_links import save_bank_method as save
    return save(db, actor, id, body.account_id)


@router.get("/payout-attempts")
def list_payouts(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    from app.models.payment_model import PayoutAttempt
    query = db.query(PayoutAttempt)
    return {"items": [{k: getattr(row, k) for k in ('id', 'settlement_id', 'provider', 'status', 'gateway_reference', 'created_at')}
                      for row in query.order_by(PayoutAttempt.created_at.desc()).offset(offset).limit(limit)], "total": query.count()}


@router.post("/payout-attempts/{id}/reconcile")
def reconcile_payout(id: UUID, body: PayoutReconcile, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    from app.services.payment_payouts import reconcile
    return reconcile(db, actor, id, body.reference)


@router.post("/payout-attempts/{id}/retry")
def retry_payout(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    from app.services.payment_payouts import retry
    return retry(db, actor, id)


@router.post("/bank-links/session")
def bank_session(actor: PayActor = Depends(get_pay_actor)):
    from app.services.payment_bank_links import start
    return start(actor)


@router.post("/bank-links", status_code=201)
def exchange_bank(body: BankExchange, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    from app.services.payment_bank_links import exchange
    return exchange(db, actor, body.public_token)


@router.get("/bank-links")
def bank_links(db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    from app.models.payment_model import BankLink
    return {"items": [{"id": row.id, "provider": row.provider, "active": row.active}
                      for row in db.query(BankLink).filter_by(user_id=actor.user_uuid, active=True).limit(100)]}


@router.delete("/bank-links/{id}")
def remove_bank(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    from app.services.payment_bank_links import remove
    return remove(db, actor, id)


@router.post("/gateway-connections/stripe")
def connect_stripe(body: ConnectionBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    from app.services.payment_connections import connect
    return connect(db, actor, body.tenant_id, body.country, body.contact_email)


@router.post("/gateway-connections/stripe/refresh")
def refresh_stripe(tenant_id: UUID | None = None, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    from app.services.payment_connections import refresh
    return refresh(db, actor, tenant_id)


@router.post("/payments/{id}/verify-clearing")
def verify_clearing(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    from app.services.payment_clearing import verify
    return verify(db, actor, id)


@router.post("/settlements/{id}/transfer")
def transfer_settlement(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    from app.services.payment_payouts import transfer
    return transfer(db, actor, id)


@router.post("/bank-links/rotate-keys")
def rotate_bank_keys(db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    from app.models.payment_model import BankLink
    from app.services.payment_crypto import rewrap
    rows = db.query(BankLink).filter_by(active=True).with_for_update().all()
    for row in rows:
        row.encrypted_access_token = rewrap(row.encrypted_access_token)
    finance_audit.record(db, actor, "payment_keys_rewrapped", "bank_links", "all", after={"count": len(rows)})
    db.commit()
    return {"rewrapped": len(rows)}


@router.post("/payment-method-setups", status_code=201)
def begin_method_setup(body: SetupBody, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    from app.services.payment_setup import begin
    return begin(db, actor, body.provider)


@router.post("/payment-method-setups/{id}/complete")
def complete_method_setup(id: UUID, body: SetupComplete, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    from app.services.payment_setup import complete
    return complete(db, actor, id)


@router.get("/policy")
def policy(db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    return payment_policy.read(db)


@router.put("/policy")
def save_policy(body: PaymentPolicyBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return payment_policy.save(db, actor, body)


@router.put("/payments/{payment_id}/evidence")
def evidence(payment_id: UUID, body: EvidenceBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    payment = db.query(Payment).filter_by(id=payment_id).with_for_update().first()
    if not payment:
        raise HTTPException(404, "Payment not found")
    if body.clearing_status == "cleared" and not body.cleared_at:
        raise HTTPException(422, "Cleared funds require a clearing date and bank/gateway evidence reference")
    if body.clearing_status != "cleared" and body.cleared_at:
        raise HTTPException(422, "Only cleared funds may have a clearing date")
    row = db.get(PaymentEvidence, payment_id)
    before = finance_audit.snapshot(row, *body.model_fields) if row else None
    if not row:
        row = PaymentEvidence(payment_id=payment_id)
        db.add(row)
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    row.updated_by = actor.id
    finance_audit.record(db, actor, "payment_evidence_updated", "payment", payment_id, before=before,
                         after=body.model_dump(), tenant_id=payment.tenant_id)
    db.commit()
    return payment_eligibility.eligibility(db, payment, datetime.utcnow())


@router.get("/payments/{payment_id}/eligibility")
def eligibility(payment_id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    from app.services.payment_service import get_visible
    return payment_eligibility.eligibility(db, get_visible(db, actor, payment_id), datetime.utcnow())


@router.post("/agreements", status_code=201)
def create_agreement(body: AgreementBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return agreements.create(db, actor, body)


@router.get("/agreements")
def list_agreements(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                    db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    query = db.query(PaymentAgreement)
    if not actor.is_super_admin:
        query = query.filter(PaymentAgreement.tenant_id == actor.tenant_id, PaymentAgreement.status != "draft")
    return {"items": [agreements.public(row) for row in query.order_by(PaymentAgreement.created_at.desc()).offset(offset).limit(limit)], "total": query.count()}


@router.get("/agreements/{id}")
def get_agreement(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return agreements.public(agreements.visible(db, actor, id))


@router.post("/agreements/{id}/issue")
def issue_agreement(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return agreements.issue(db, actor, id)


@router.put("/agreements/{id}")
def edit_agreement(id: UUID, body: AgreementBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return agreements.edit_draft(db, actor, id, body)


@router.post("/agreements/{id}/withdraw")
def withdraw_agreement(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return agreements.withdraw(db, actor, id)


@router.post("/agreements/{id}/sign")
def sign_agreement(id: UUID, body: AgreementSign, request: Request, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return agreements.sign(db, actor, id, body, request.client.host if request.client else None)


@router.get("/agreements/{id}/pdf")
def download_agreement(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    row = agreements.visible(db, actor, id)
    if not row.pdf:
        raise HTTPException(409, "Issue the agreement before downloading")
    return Response(row.pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="agreement-{id}.pdf"',
                                                                   "Cache-Control": "private, no-store"})


def plan_out(row):
    result = {k: getattr(row, k) for k in ("id", "tenant_id", "name", "kind", "item_reference", "amount", "currency", "interval", "interval_count", "active")}
    result["amount"] = format(row.amount, "f")
    return result


@router.post("/plans", status_code=201)
def create_plan(body: PlanBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return plan_out(billing.create_plan(db, actor, body))


@router.get("/plans", description="A business's active subscription plans. Customers can read any business's plans (to subscribe), an Enterprise Admin "
                                  "only their own business's (403 otherwise), the Super Admin all.")
def list_plans(tenant_id: UUID, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
               db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    if actor.role == "merchant" and actor.tenant_id != tenant_id:
        raise HTTPException(403, "You can only list your own business's plans")
    query = db.query(SubscriptionPlan).filter_by(tenant_id=tenant_id, active=True)
    return {"items": [plan_out(row) for row in query.order_by(SubscriptionPlan.created_at.desc()).offset(offset).limit(limit)], "total": query.count()}


@router.delete("/plans/{id}")
def retire_plan(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    row = db.get(SubscriptionPlan, id)
    if not row or not (actor.is_super_admin or row.tenant_id == actor.tenant_id):
        raise HTTPException(404, "Plan not found")
    row.active = False
    finance_audit.record(db, actor, "plan_retired", "subscription_plan", id, tenant_id=row.tenant_id)
    db.commit()
    return plan_out(row)


@router.post("/subscriptions", status_code=201)
def subscribe(body: SubscribeBody, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    return billing.subscribe(db, actor, body)


@router.get("/subscriptions")
def list_subscriptions(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                       db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    query = db.query(BillingSubscription)
    if not actor.is_super_admin:
        query = query.filter(BillingSubscription.tenant_id == actor.tenant_id) if actor.role == "merchant" else query.filter(BillingSubscription.customer_user_id == actor.user_uuid)
    return {"items": [billing.public(row) for row in query.order_by(BillingSubscription.created_at.desc()).offset(offset).limit(limit)], "total": query.count()}


@router.get("/subscriptions/{id}")
def get_subscription(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    return billing.public(billing.visible(db, actor, id))


@router.get("/subscriptions/{id}/history")
def subscription_history(id: UUID, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                         db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    billing.visible(db, actor, id)
    query = db.query(SubscriptionCycle).filter_by(subscription_id=id)
    return {"items": [{k: getattr(row, k) for k in ("id", "period_start", "period_end", "payment_id", "status", "attempts", "retry_at", "fulfillment_order_id", "completed_at")}
                       for row in query.order_by(SubscriptionCycle.period_start.desc()).offset(offset).limit(limit)], "total": query.count()}


@router.post("/subscriptions/{id}/cancel")
def cancel_subscription(id: UUID, body: CancelSubscription, db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    return billing.cancel(db, actor, id, body)


@router.post("/subscription-cycles/{id}/complete")
def complete_service_cycle(id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    cycle = db.query(SubscriptionCycle).filter_by(id=id).with_for_update().first()
    if not cycle:
        raise HTTPException(404, "Billing cycle not found")
    sub = billing.visible(db, actor, cycle.subscription_id)
    if not actor.is_super_admin and sub.tenant_id != actor.tenant_id:
        raise HTTPException(404, "Billing cycle not found")
    if cycle.fulfillment_order_id or cycle.status != "paid":
        raise HTTPException(409, "Only a paid service cycle can be completed; use delivery tracking for product orders")
    cycle.completed_at = cycle.completed_at or datetime.utcnow()
    finance_audit.record(db, actor, "subscription_service_completed", "subscription_cycle", cycle.id, tenant_id=sub.tenant_id)
    db.commit()
    return {"id": cycle.id, "completed_at": cycle.completed_at}
