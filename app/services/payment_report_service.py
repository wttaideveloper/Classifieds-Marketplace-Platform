"""Finance reports: payments, refunds, settlements, currency, exchange rates and reconciliation.

A business sees its own figures, the platform sees everything (and can narrow to one business with tenant_id). Every report gives
rows and totals; the totals are also given in the base currency so different currencies can be added up. Amounts are strings in
JSON and exact in CSV.

Every payment keeps the base currency it was taken in, and the platform's base currency can change later. Base amounts are therefore
grouped by that stored currency (`by_base_currency`): amounts in different currencies are never added together or relabelled.
"""
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.payment_model import Invoice, MerchantSettlement, Payment, ReconciliationItem, ReconciliationRun, Refund
from app.services import currency_service
from app.utils.money import quantize, to_decimal

PAID_STATES = ("succeeded", "partially_refunded", "refunded")


def _require_finance(actor) -> None:
    if actor.role not in ("merchant", "super_admin"):
        raise HTTPException(status_code=403, detail="Reports are for businesses and the platform")


def _tenant_filter(query, model, actor, tenant_id: UUID | None):
    if actor.role == "merchant":
        return query.filter(model.tenant_id == actor.tenant_id)
    return query.filter(model.tenant_id == tenant_id) if tenant_id else query


def _q(db: Session, value, code: str):
    """An amount with the decimals of its currency (2 for INR, 0 for JPY, 3 for KWD)."""
    return None if value is None else quantize(to_decimal(value), currency_service.decimals_for(db, code))


def by_base_currency(db: Session, buckets: dict[str, dict], amounts: tuple[str, ...]) -> tuple[dict, dict]:
    """Totals of stored base amounts. `buckets` is {stored base currency: {name: sum or count}}; `amounts` names the money in it.

    Returns (the top-level response fields, the combined amounts). With records in one base currency the combined amounts are its
    totals and `base_currency` names it. With more than one, both are None: only `totals_by_base_currency` can be shown."""
    groups = [{"base_currency": code, **{k: _q(db, v, code) if k in amounts else v for k, v in buckets[code].items()}} for code in sorted(buckets)]
    mixed = len(groups) > 1
    code = None if mixed else groups[0]["base_currency"] if groups else currency_service.base_currency()
    combined = {name: None if mixed else _q(db, buckets[code][name] if groups else Decimal(0), code) for name in amounts}
    return {"base_currency": code, "mixed_base_currencies": mixed, "totals_by_base_currency": groups}, combined


def payment_report(db: Session, actor, *, tenant_id=None, date_from=None, date_to=None, status=None, currency=None, page=1, page_size=100) -> dict:
    _require_finance(actor)
    query = _tenant_filter(db.query(Payment), Payment, actor, tenant_id)
    if status:
        query = query.filter(Payment.status == status)
    if currency:
        query = query.filter(Payment.charge_currency == currency.upper())
    if date_from:
        query = query.filter(Payment.created_at >= date_from)
    if date_to:
        query = query.filter(Payment.created_at <= date_to)
    everything = query.order_by(Payment.created_at.desc()).all()
    invoices = {i.payment_id: i.number for i in db.query(Invoice).filter(Invoice.payment_id.in_([p.id for p in everything] or [None]), Invoice.doc_type == "invoice").all()}
    rows = [{
        "payment_id": str(p.id), "created_at": p.created_at, "captured_at": p.captured_at, "status": p.status, "tenant_id": str(p.tenant_id) if p.tenant_id else None,
        "customer_email": p.customer_email, "purchase_type": p.purchase_type, "purchase_id": p.purchase_id, "attempt_no": p.attempt_no, "provider": p.provider,
        "item_currency": p.item_currency, "item_total": _q(db, p.total_amount, p.item_currency), "charge_currency": p.charge_currency,
        "charge_subtotal": _q(db, p.charge_subtotal, p.charge_currency), "charge_tax": _q(db, p.charge_tax, p.charge_currency),
        "charge_total": _q(db, p.charge_total, p.charge_currency), "exchange_rate": to_decimal(p.exchange_rate), "base_currency": p.base_currency,
        "service_fee": _q(db, p.service_fee or 0, p.charge_currency), "service_fee_tax": _q(db, p.service_fee_tax or 0, p.charge_currency),
        "base_total": _q(db, p.base_total, p.base_currency), "gateway_fee": _q(db, p.gateway_fee, p.charge_currency),
        "refunded_amount": _q(db, p.refunded_amount, p.charge_currency),
        "method": f"{p.method_brand or ''} {p.method_last4 or ''}".strip() or None, "failure_code": p.failure_code, "invoice_number": invoices.get(p.id),
    } for p in everything]
    paid = [p for p in everything if p.status in PAID_STATES]
    buckets: dict[str, dict] = {}
    for p in paid:
        b = buckets.setdefault(p.base_currency, {"paid": 0, "base_collected": Decimal(0), "base_refunded": Decimal(0), "base_tax": Decimal(0)})
        b["paid"] += 1
        b["base_collected"] += to_decimal(p.base_total)
        b["base_refunded"] += to_decimal(p.refunded_amount) * to_decimal(p.base_rate)
        b["base_tax"] += to_decimal(p.charge_tax) * to_decimal(p.base_rate)
    header, combined = by_base_currency(db, buckets, ("base_collected", "base_refunded", "base_tax"))
    totals = {"payments": len(everything), "paid": len(paid), "failed": sum(1 for p in everything if p.status == "failed"), **combined}
    start = (page - 1) * page_size
    return {**header, "rows": rows[start:start + page_size], "total_rows": len(rows), "page": page, "page_size": page_size, "totals": totals}


def refund_report(db: Session, actor, *, tenant_id=None, date_from=None, date_to=None, status=None, page=1, page_size=100) -> dict:
    _require_finance(actor)
    query = _tenant_filter(db.query(Refund, Payment).join(Payment, Payment.id == Refund.payment_id), Refund, actor, tenant_id)
    if status:
        query = query.filter(Refund.status == status)
    if date_from:
        query = query.filter(Refund.created_at >= date_from)
    if date_to:
        query = query.filter(Refund.created_at <= date_to)
    pairs = query.order_by(Refund.created_at.desc()).all()
    rows = [{
        "refund_id": str(r.id), "payment_id": str(r.payment_id), "created_at": r.created_at, "approved_at": r.approved_at, "completed_at": r.completed_at, "status": r.status,
        "refund_type": r.refund_type, "destination": r.destination, "currency": r.currency, "amount": _q(db, r.amount, r.currency), "tax_refunded": _q(db, r.tax_refunded, r.currency),
        "base_currency": p.base_currency,
        "base_amount": quantize(to_decimal(r.amount) * to_decimal(p.base_rate), currency_service.decimals_for(db, p.base_currency)), "reason": r.reason,
        "requested_by_role": r.requested_by_role, "sla_due_at": r.sla_due_at, "escalated": r.escalated_at is not None,
        "turnaround_hours": round((r.completed_at - r.created_at).total_seconds() / 3600, 1) if r.completed_at else None,
    } for r, p in pairs]
    done = [row for row in rows if row["status"] == "completed"]
    buckets: dict[str, dict] = {}
    for row in done:
        b = buckets.setdefault(row["base_currency"], {"completed": 0, "base_refunded": Decimal(0)})
        b["completed"] += 1
        b["base_refunded"] += row["base_amount"]
    header, combined = by_base_currency(db, buckets, ("base_refunded",))
    totals = {"refunds": len(rows), "completed": len(done), "open": sum(1 for r in rows if r["status"] in ("requested", "approved", "processing")),
              "escalated": sum(1 for r in rows if r["escalated"]), **combined}
    start = (page - 1) * page_size
    return {**header, "rows": rows[start:start + page_size], "total_rows": len(rows), "page": page, "page_size": page_size, "totals": totals}


def settlement_report(db: Session, actor, *, tenant_id=None, date_from=None, date_to=None, status=None, page=1, page_size=100) -> dict:
    _require_finance(actor)
    query = _tenant_filter(db.query(MerchantSettlement), MerchantSettlement, actor, tenant_id)
    if status:
        query = query.filter(MerchantSettlement.status == status)
    if date_from:
        query = query.filter(MerchantSettlement.created_at >= date_from)
    if date_to:
        query = query.filter(MerchantSettlement.created_at <= date_to)
    settlements = query.order_by(MerchantSettlement.created_at.desc()).all()
    rows = [{
        "settlement_id": str(s.id), "reference": s.reference, "tenant_id": str(s.tenant_id), "status": s.status, "currency": s.currency, "period_start": s.period_start,
        "period_end": s.period_end, "gross_amount": _q(db, s.gross_amount, s.currency), "refund_amount": _q(db, s.refund_amount, s.currency),
        "commission_amount": _q(db, s.commission_amount, s.currency), "fee_amount": _q(db, s.fee_amount, s.currency), "fixed_fee_amount": _q(db, s.fixed_fee_amount, s.currency),
        "tax_collected": _q(db, s.tax_collected, s.currency), "net_amount": _q(db, s.net_amount, s.currency), "items_count": s.items_count, "paid_at": s.paid_at,
        "payout_reference": s.payout_reference,
    } for s in settlements]
    by_currency: dict[str, dict] = {}
    for row in rows:
        bucket = by_currency.setdefault(row["currency"], {"settlements": 0, "net": Decimal(0), "paid": Decimal(0), "pending": Decimal(0)})
        bucket["settlements"] += 1
        bucket["net"] += row["net_amount"]
        if row["status"] == "paid":
            bucket["paid"] += row["net_amount"]
        elif row["status"] == "pending":
            bucket["pending"] += row["net_amount"]
    start = (page - 1) * page_size
    return {"rows": rows[start:start + page_size], "total_rows": len(rows), "page": page, "page_size": page_size, "totals": {"settlements": len(rows), "by_currency": by_currency}}


def currency_report(db: Session, actor, *, tenant_id=None, date_from=None, date_to=None) -> dict:
    """Paid payments grouped by the currency the customers paid in and the base currency stored with the payment."""
    _require_finance(actor)
    query = _tenant_filter(db.query(Payment).filter(Payment.status.in_(PAID_STATES)), Payment, actor, tenant_id)
    if date_from:
        query = query.filter(Payment.created_at >= date_from)
    if date_to:
        query = query.filter(Payment.created_at <= date_to)
    groups: dict[tuple[str, str], dict] = {}
    for p in query.all():
        g = groups.setdefault((p.charge_currency, p.base_currency), {"currency": p.charge_currency, "base_currency": p.base_currency, "payments": 0,
                                                                     "charge_total": Decimal(0), "tax": Decimal(0), "refunded": Decimal(0),
                                                                     "base_total": Decimal(0), "rate_min": None, "rate_max": None})
        g["payments"] += 1
        g["charge_total"] += to_decimal(p.charge_total)
        g["tax"] += to_decimal(p.charge_tax)
        g["refunded"] += to_decimal(p.refunded_amount)
        g["base_total"] += to_decimal(p.base_total)
        rate = to_decimal(p.base_rate)
        g["rate_min"] = rate if g["rate_min"] is None else min(g["rate_min"], rate)
        g["rate_max"] = rate if g["rate_max"] is None else max(g["rate_max"], rate)
    rows = [groups[key] for key in sorted(groups)]
    buckets: dict[str, dict] = {}
    for g in rows:
        b = buckets.setdefault(g["base_currency"], {"payments": 0, "base_total": Decimal(0)})
        b["payments"] += g["payments"]
        b["base_total"] += g["base_total"]
        g["base_total"] = _q(db, g["base_total"], g["base_currency"])
        for name in ("charge_total", "tax", "refunded"):
            g[name] = _q(db, g[name], g["currency"])
    header, combined = by_base_currency(db, buckets, ("base_total",))
    return {**header, "rows": rows, "totals": {"payments": sum(g["payments"] for g in rows), **combined}}


def exchange_rate_report(db: Session, actor, *, quote=None, date_from=None, date_to=None) -> dict:
    """The rate history with its low, high and average per currency in the window."""
    if actor.role != "super_admin":
        raise HTTPException(status_code=403, detail="The exchange rate report is for the platform")
    rows, total = currency_service.rate_history(db, quote=quote, date_from=date_from, date_to=date_to, page=1, page_size=5000)
    stats: dict[str, dict] = {}
    for r in rows:
        s = stats.setdefault(r.quote_currency, {"currency": r.quote_currency, "changes": 0, "low": None, "high": None, "sum": Decimal(0)})
        rate = to_decimal(r.rate)
        s["changes"] += 1
        s["sum"] += rate
        s["low"] = rate if s["low"] is None else min(s["low"], rate)
        s["high"] = rate if s["high"] is None else max(s["high"], rate)
    summary = [{"currency": s["currency"], "changes": s["changes"], "low": s["low"], "high": s["high"], "average": (s["sum"] / s["changes"]).quantize(Decimal("0.0000000001"))}
               for s in sorted(stats.values(), key=lambda s: s["currency"])]
    history = [{"quote_currency": r.quote_currency, "base_currency": r.base_currency, "rate": to_decimal(r.rate), "source": r.source, "pinned": r.pinned,
                "created_by": r.created_by, "created_at": r.created_at, "note": r.note} for r in rows]
    return {"base_currency": currency_service.base_currency(), "summary": summary, "rows": history, "total_rows": total}


def reconciliation_report(db: Session, actor, *, date_from=None, date_to=None) -> dict:
    if actor.role != "super_admin":
        raise HTTPException(status_code=403, detail="The reconciliation report is for the platform")
    runs = db.query(ReconciliationRun)
    if date_from:
        runs = runs.filter(ReconciliationRun.created_at >= date_from)
    if date_to:
        runs = runs.filter(ReconciliationRun.created_at <= date_to)
    runs = runs.order_by(ReconciliationRun.created_at.desc()).all()
    ids = [r.id for r in runs]
    items = db.query(ReconciliationItem).filter(ReconciliationItem.run_id.in_(ids or [None])).all()
    by_issue: dict[str, dict] = {}
    for i in items:
        b = by_issue.setdefault(i.issue, {"issue": i.issue, "items": 0, "open": 0})
        b["items"] += 1
        b["open"] += 0 if i.resolved else 1
    rows = [{"run_id": str(r.id), "provider": r.provider, "created_at": r.created_at, "period_start": r.period_start, "period_end": r.period_end,
             "rows": r.total_rows, "matched": r.matched, "mismatched": r.mismatched} for r in runs]
    return {"rows": rows, "by_issue": sorted(by_issue.values(), key=lambda b: b["issue"]),
            "totals": {"runs": len(runs), "items": len(items), "open": sum(1 for i in items if not i.resolved)}}
