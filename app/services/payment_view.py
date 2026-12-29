"""Turns payments, refunds, invoices and settlements into the shapes the API returns."""
from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models.payment_model import Invoice, MerchantSettlement, Payment, Refund
from app.schemas.invoice_schema import InvoiceResponse
from app.schemas.payment_schema import PaymentResponse, QuoteResponse, RiskOut
from app.schemas.refund_schema import RefundResponse
from app.schemas.settlement_schema import SettlementConfigResponse, SettlementItemResponse, SettlementResponse
from app.services import currency_service, payment_service, refund_service, service_fee
from app.services import purchase_history
from app.utils.money import quantize, to_decimal


def _q(db: Session, value, code: str):
    """An amount shown with the decimals of its currency (1180.00 rupees, 2124 yen, 4.366 dinar), not the column's four."""
    return None if value is None else quantize(to_decimal(value), currency_service.decimals_for(db, code))


def _tax_summary(db: Session, *, source: str | None, provider: str | None, calculation_id, lines: list, currency: str, tax, subtotal, discount, total,
                 exempt: bool, reverse: bool, fee=0) -> dict:
    from app.services import tax_engine

    return {"tax_source": source or "manual", "provider": provider or "manual", "calculation_id": calculation_id,
            "tax_lines": [{**l, "amount": _q(db, l.get("amount"), currency) if l.get("amount") is not None else None,
                           "taxable_amount": _q(db, l.get("taxable_amount"), currency) if l.get("taxable_amount") is not None else None} for l in lines],
            "tax_total": _q(db, tax, currency), "subtotal": _q(db, subtotal, currency), "discount": _q(db, discount or 0, currency),
            "grand_total": _q(db, total, currency), "service_fee": _q(db, fee or 0, currency), "currency": currency, "tax_exempt": bool(exempt), "reverse_charge": bool(reverse)}


def payment_tax(db: Session, payment: Payment) -> dict:
    from app.services import tax_engine

    details = payment.tax_details or {}
    lines = details.get("tax_lines") or tax_engine.tax_lines(details.get("breakdown") or [])
    discount = ((payment.extra or {}).get("coupon") or {}).get("charge_discount") or 0
    return _tax_summary(db, source=details.get("tax_source"), provider=details.get("provider"), calculation_id=details.get("calculation_id"), lines=lines,
                        currency=payment.charge_currency, tax=payment.charge_tax, subtotal=payment.charge_subtotal, discount=discount, total=payment.charge_total,
                        exempt=details.get("is_exempt"), reverse=details.get("reverse_charge"), fee=payment.service_fee)


def _fee_fields(db: Session, details: dict | None, item_fee, fee, fee_tax, currency: str) -> dict:
    """The service fee of a quote or payment. `details` is what was kept when it was worked out."""
    details = details or {}
    fee = to_decimal(fee or 0)
    return {
        "service_fee_amount": item_fee, "charge_service_fee": _q(db, fee, currency), "charge_service_fee_tax": _q(db, fee_tax or 0, currency),
        "service_fee_refundable": bool(details.get("refundable")) if fee else None,
        "service_fee_breakdown": {"label": details.get("label"), "rate_percent": details.get("rate_percent"), "fixed_amount": details.get("fixed_amount"),
                                  "taxable": bool(details.get("taxable")), "source": details.get("source")} if fee else None,
    }


def customer_names(db: Session, payments: list[Payment]) -> dict:
    """payment id -> who paid, for a page of payments. The stored name wins; older payments (made before it was stored) take the name of the purchase
    they paid for, in one query per kind of purchase. A custom payment's billing name is the admin who created it, so it is never used."""
    names = {p.id: " ".join(str(p.customer_name or "").split()) or None for p in payments}
    missing = [p for p in payments if not names[p.id]]
    if not missing:
        return names
    from uuid import UUID as _UUID

    def ids(kind):
        out = {}
        for p in missing:
            if p.purchase_type == kind:
                try:
                    out.setdefault(_UUID(str(p.purchase_id)), []).append(p.id)
                except ValueError:
                    pass
        return out

    def fill(kind, model, column):
        wanted = ids(kind)
        if not wanted:
            return
        try:
            with db.begin_nested():
                for row_id, value in db.query(model.id, column).filter(model.id.in_(list(wanted))).all():
                    for payment_id in wanted.get(row_id, []):
                        names[payment_id] = " ".join(str(value or "").split()) or None
        except Exception:                      # a module's table that is not there: that kind just has no name
            pass

    from app.models.cart_model import Order
    from app.models.event_aux_models import EventOrder
    from app.models.service_booking_model import ServiceBooking
    from app.models.training_model import TrainingOrder

    fill("cart_order", Order, Order.shipping_full_name)
    fill("service_order", ServiceBooking, ServiceBooking.customer_name)
    fill("training_order", TrainingOrder, TrainingOrder.participant_name)
    fill("event_order", EventOrder, EventOrder.participant_name)
    for p in missing:
        if not names[p.id] and p.purchase_type != "custom":
            names[p.id] = " ".join(str((p.billing or {}).get("name") or "").split()) or None
    return names


def payment_response(db: Session, payment: Payment, actor, names: dict | None = None, shown: dict | None = None) -> PaymentResponse:
    state = (shown if shown is not None else purchase_history.states(db, [payment]))[payment.id]
    cancellation = state.cancellation
    manager = actor.is_super_admin or (actor.role == "merchant" and payment.tenant_id == actor.tenant_id)
    details = payment.tax_details or {}
    paid = payment.status in ("succeeded", "partially_refunded")
    return PaymentResponse(
        id=payment.id, status=state.status, status_label=state.status_label, payment_status=payment.status, purchase_type=payment.purchase_type,
        purchase_status=purchase_history.CANCELLED if cancellation else None, purchase_cancelled_at=cancellation.at if cancellation else None,
        cancel_reason=cancellation.reason if cancellation else None, refund_status=state.refund_status,
        refund_pending_amount=_q(db, state.refund_pending, payment.charge_currency),
        purchase_id=payment.purchase_id, attempt_no=payment.attempt_no, retry_of_id=payment.retry_of_id, tenant_id=payment.tenant_id, customer_user_id=payment.customer_user_id,
        customer_email=payment.customer_email, customer_name=(names if names is not None else customer_names(db, [payment])).get(payment.id),
        provider=payment.provider, capture_method=payment.capture_method, item_currency=payment.item_currency,
        subtotal_amount=_q(db, payment.subtotal_amount, payment.item_currency), tax_amount=_q(db, payment.tax_amount, payment.item_currency),
        total_amount=_q(db, payment.total_amount, payment.item_currency), charge_currency=payment.charge_currency,
        charge_subtotal=_q(db, payment.charge_subtotal, payment.charge_currency), charge_tax=_q(db, payment.charge_tax, payment.charge_currency),
        charge_total=_q(db, payment.charge_total, payment.charge_currency), exchange_rate=payment.exchange_rate,
        base_currency=payment.base_currency, base_total=_q(db, payment.base_total, payment.base_currency),
        refunded_amount=_q(db, payment.refunded_amount, payment.charge_currency),
        refundable_amount=_q(db, max(service_fee.refundable_total(payment) - to_decimal(payment.refunded_amount), Decimal(0)) if paid else Decimal(0),
                             payment.charge_currency),
        **_fee_fields(db, payment.service_fee_details, _q(db, (payment.service_fee_details or {}).get("item_amount") or 0, payment.item_currency),
                      payment.service_fee, payment.service_fee_tax, payment.charge_currency),
        method_brand=payment.method_brand, method_last4=payment.method_last4, failure_code=payment.failure_code, failure_message=payment.failure_message,
        next_action=payment.next_action if payment.status == "requires_action" else None, invoice_id=payment.invoice_id, lines=payment.lines or [],
        tax_breakdown=details.get("breakdown") or [], reverse_charge=bool(details.get("reverse_charge")), is_tax_exempt=bool(details.get("is_exempt")),
        billing=payment.billing, risk=RiskOut(score=payment.risk_score, decision=payment.risk_decision, reasons=payment.risk_reasons or []) if manager else None,
        needs_reconciliation=bool(payment.needs_reconciliation), expires_at=payment.expires_at, authorized_at=payment.authorized_at, captured_at=payment.captured_at,
        failed_at=payment.failed_at, cancelled_at=payment.cancelled_at or (cancellation.at if cancellation and state.status == purchase_history.CANCELLED else None),
        created_at=payment.created_at, updated_at=payment.updated_at,
        actions=[a for a in payment_service.actions_for(actor, payment) if not (cancellation and a in ("checkout", "retry"))], coupon=(payment.extra or {}).get("coupon"), tax=payment_tax(db, payment),
    )


def quote_response(db: Session, pricing, payable, billing: dict | None = None) -> QuoteResponse:
    from app.services import tax_engine

    calc, fee = pricing.calc, pricing.fee
    subtotal_item, tax_item, total_item = payment_service.item_currency_amounts(pricing)
    expires = payment_service.quote_expires_at(db, pricing)
    updated = currency_service.rate_updated_at(db, payable.currency, pricing.charge_currency)
    row = currency_service.get_currency(db, pricing.charge_currency)
    return QuoteResponse(
        gateway=payment_service.gateway_for(db, payable)[0],
        purchase_type=payable.purchase_type, purchase_id=payable.purchase_id, description=payable.description, item_currency=payable.currency,
        charge_currency=pricing.charge_currency, exchange_rate=pricing.rate, rate_updated_at=updated, subtotal_amount=subtotal_item, tax_amount=tax_item,
        total_amount=total_item,
        **_fee_fields(db, fee.details if fee else None, fee.net_item if fee else Decimal(0), fee.net if fee else 0, fee.tax if fee else 0, pricing.charge_currency), charge_subtotal=pricing.subtotal, charge_tax=pricing.tax, charge_total=pricing.total, base_currency=pricing.base_currency,
        base_total=pricing.base_total, prices_include_tax=payable.prices_include_tax, is_tax_exempt=calc["is_exempt"], reverse_charge=calc["reverse_charge"],
        note=calc["note"], warnings=pricing.warnings, lines=pricing.lines, tax_breakdown=pricing.breakdown,
        min_amount=row.min_amount if row else None, max_amount=row.max_amount if row else None,
        discount_amount=pricing.discount if pricing.coupon is not None else None, charge_discount=pricing.charge_discount if pricing.coupon is not None else None,
        coupon={"code": pricing.coupon.coupon.code, "discount_type": pricing.coupon.coupon.discount_type, "value": format(pricing.coupon.coupon.value, "f")}
        if pricing.coupon is not None else None,
        tax=_tax_summary(db, source=calc.get("tax_source"), provider=calc.get("provider"), calculation_id=calc.get("calculation_id"),
                         lines=tax_engine.tax_lines(pricing.breakdown), currency=pricing.charge_currency, tax=pricing.tax, subtotal=pricing.subtotal,
                         discount=pricing.charge_discount, total=pricing.total, exempt=calc.get("is_exempt"), reverse=calc.get("reverse_charge"),
                         fee=fee.net if fee else 0),
        quote_expires_at=expires, quote_key=payment_service.quote_key(payable, billing or pricing.billing, pricing, expires),
    )


def refund_response(db: Session, refund: Refund, actor) -> RefundResponse:
    return RefundResponse(
        id=refund.id, payment_id=refund.payment_id, tenant_id=refund.tenant_id, status=refund.status, status_label=refund_service.STATUS_LABELS.get(refund.status, refund.status),
        refund_type=refund.refund_type, amount=_q(db, refund.amount, refund.currency), currency=refund.currency, reason=refund.reason, destination=refund.destination, bank_reference=refund.bank_reference,
        tax_refunded=_q(db, refund.tax_refunded, refund.currency),
        refunded_service_fee_amount=_q(db, refund.service_fee_refunded or 0, refund.currency), decision_reason=refund.decision_reason, decided_at=refund.decided_at, approved_at=refund.approved_at, completed_at=refund.completed_at,
        sla_due_at=refund.sla_due_at, is_overdue=bool(refund.status in refund_service.OPEN_STATES and refund.sla_due_at and refund.sla_due_at < datetime.utcnow()),
        escalated_at=refund.escalated_at, failure_reason=refund.failure_reason, credit_note_id=refund.credit_note_id, requested_by_role=refund.requested_by_role,
        created_at=refund.created_at, actions=refund_service.actions_for(db, actor, refund),
    )


def _invoice_customers(db: Session, invoices: list[Invoice]) -> dict:
    """invoice id -> (name, email) of who paid, for a page of invoices: two queries however many rows there are."""
    ids = {i.payment_id for i in invoices if i.payment_id}
    payments = db.query(Payment).filter(Payment.id.in_(ids)).all() if ids else []
    by_id = {p.id: p for p in payments}
    names = customer_names(db, payments) if payments else {}
    out = {}
    for invoice in invoices:
        payment = by_id.get(invoice.payment_id)
        billing = invoice.billing or (payment.billing if payment else None) or {}
        name = names.get(invoice.payment_id) or " ".join(str(billing.get("name") or "").split()) or None
        email = (payment.customer_email if payment else None) or billing.get("email") or None
        out[invoice.id] = (name, email)
    return out


def invoice_responses(invoices: list[Invoice], db: Session) -> list[InvoiceResponse]:
    customers = _invoice_customers(db, invoices) if invoices else {}
    purchases = _invoice_purchases(db, invoices)
    return [invoice_response(i, db, customer=customers.get(i.id), purchases=purchases) for i in invoices]


def _invoice_purchases(db: Session, invoices: list[Invoice]) -> dict:
    """{payment id: (payment, what it shows)} of the invoices."""
    payments = db.query(Payment).filter(Payment.id.in_({i.payment_id for i in invoices})).all() if invoices else []
    shown = purchase_history.states(db, payments)
    return {p.id: (p, shown[p.id]) for p in payments}


def _describe_purchase(db: Session, out: InvoiceResponse, invoice: Invoice, purchases: dict) -> None:
    out.document_status = invoice.status
    found = purchases.get(invoice.payment_id)
    if found is None:
        return
    payment, state = found
    cancellation = state.cancellation
    out.purchase_type, out.purchase_id = payment.purchase_type, payment.purchase_id
    out.purchase_status = purchase_history.CANCELLED if cancellation else None
    out.purchase_cancelled_at, out.cancel_reason = (cancellation.at, cancellation.reason) if cancellation else (None, None)
    out.refund_status = state.refund_status
    out.refunded_amount = _q(db, payment.refunded_amount, invoice.currency)
    if invoice.doc_type == "invoice" and invoice.status != "void" and state.status in (purchase_history.CANCELLED, "refunded", "partially_refunded"):
        out.status = state.status


def invoice_response(invoice: Invoice, db: Session | None = None, customer: tuple | None = None, purchases: dict | None = None) -> InvoiceResponse:
    out = InvoiceResponse.model_validate(invoice)
    if db is not None:
        out.customer_name, out.customer_email = customer or _invoice_customers(db, [invoice]).get(invoice.id, (None, None))
        out.subtotal, out.tax_total, out.total = (_q(db, v, invoice.currency) for v in (invoice.subtotal, invoice.tax_total, invoice.total))
        out.base_total = _q(db, invoice.base_total, invoice.base_currency)
        _describe_purchase(db, out, invoice, purchases if purchases is not None else _invoice_purchases(db, [invoice]))
    out.download_path = f"/api/v1/invoices/{invoice.id}/download"
    return out


def settlement_response(settlement: MerchantSettlement, actor, db: Session | None = None) -> SettlementResponse:
    out = SettlementResponse.model_validate(settlement)
    if db is not None:
        for name in ("gross_amount", "refund_amount", "commission_amount", "fee_amount", "fixed_fee_amount", "tax_collected", "net_amount"):
            setattr(out, name, _q(db, getattr(settlement, name), settlement.currency))
    if actor.is_super_admin:
        if settlement.status == "pending":
            out.actions = ["mark_paid", "mark_failed", "cancel", "verify"]
        elif settlement.status == "failed":
            out.actions = ["cancel", "verify"]
        else:
            out.actions = ["verify"]
    else:
        out.actions = ["verify"]
    return out


def _pct(value):
    """A percent without trailing zeros: 10, 7.5."""
    return None if value is None else Decimal(format(to_decimal(value).normalize(), "f"))


def config_response(config, db: Session | None = None) -> SettlementConfigResponse:
    from app.core.config import settings

    out = SettlementConfigResponse.model_validate(config)
    out.commission_percent = _pct(config.commission_percent)
    if db is not None:
        from app.services import settlement_service

        out.effective_net_by_currency = settlement_service.netting_by_currency(db, config)
    out.effective_commission_percent = _pct(config.commission_percent if config.commission_percent is not None else Decimal(str(settings.PLATFORM_COMMISSION_PERCENT)))
    if db is not None:
        out.fixed_fee, out.min_payout = _q(db, config.fixed_fee, config.currency), _q(db, config.min_payout, config.currency)
    from app.services import payment_routing

    out.effective_payment_gateway = config.payment_gateway or settings.PAYMENT_GATEWAY
    out.payment_gateway_source = payment_routing.SOURCE_ENTERPRISE if config.payment_gateway else payment_routing.SOURCE_PLATFORM
    if db is not None:
        out.effective_payment_gateway, out.payment_gateway_source = payment_routing.for_tenant(db, config.tenant_id)
    out.payment_gateway_configured = payment_routing.is_configured(out.effective_payment_gateway)[0]
    account = config.payout_account if isinstance(config.payout_account, dict) else {}
    out.payout_account_configured = bool(account.get("account_last4") or account.get("bank_name") or account.get("holder"))
    out.bank_currency = str(account.get("currency") or "").strip().upper() or None
    if db is not None:
        from app.models.enterprise_model import Enterprise

        enterprise = db.query(Enterprise).filter(Enterprise.tenant_id == config.tenant_id, Enterprise.is_deleted.is_(False)).order_by(Enterprise.created_at).first()
        out.base_currency = enterprise.base_currency if enterprise is not None else None
        from app.services import service_fee

        policy = service_fee.read(db)
        out.effective_buyer_service_fee_enabled = bool(policy["enabled"])
        out.effective_buyer_service_fee_percent = _pct(policy["percent"])
        out.effective_buyer_service_fee_fixed = to_decimal(policy["fixed"])
        out.effective_buyer_service_fee_currency = policy["currency"] or currency_service.base_currency()
        out.effective_buyer_service_fee_label = policy["label"]
        out.buyer_service_fee_taxable = bool(policy["buyer_service_fee_taxable"])
    if out.base_currency and out.bank_currency:
        out.payout_matches_base_currency = out.base_currency == out.bank_currency
    return out


def settlement_item_response(db: Session, item, settlement) -> SettlementItemResponse:
    out = SettlementItemResponse.model_validate(item)
    out.charge_amount = _q(db, item.charge_amount, item.charge_currency)
    for name in ("gross", "commission", "fee", "fixed_fee", "net", "service_fee"):
        setattr(out, name, _q(db, getattr(item, name) or 0, settlement.currency))
    out.commission_percent = _pct(item.commission_percent)
    return out
