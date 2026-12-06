"""Versioned agreements. Issued terms are immutable; signing stores exact PDF bytes."""
import hashlib
import json
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape
from fastapi import HTTPException
from app.models.payment_model import PaymentAgreement
from app.services import finance_audit


def visible(db, actor, agreement_id, lock=False):
    query = db.query(PaymentAgreement).filter_by(id=agreement_id)
    row = (query.with_for_update() if lock else query).first()
    if row is None or not (actor.is_super_admin or (actor.role == "merchant" and actor.tenant_id == row.tenant_id and row.status != "draft")):
        raise HTTPException(404, "Agreement not found")
    return row


def public(row):
    return {c: getattr(row, c) for c in ("id", "tenant_id", "title", "terms", "commission_terms", "settlement_terms", "version",
        "supersedes_id", "status", "content_hash", "issued_by", "issued_at", "signed_by", "signer_name", "signed_at", "pdf_hash", "created_at")}


def create(db, actor, body):
    data = body.model_dump()
    version = 1
    if body.supersedes_id:
        old = visible(db, actor, body.supersedes_id, lock=True)
        if old.tenant_id != body.tenant_id:
            raise HTTPException(422, "A new version must belong to the same enterprise")
        if db.query(PaymentAgreement).filter_by(supersedes_id=old.id).first():
            raise HTTPException(409, "This agreement already has a successor")
        version = old.version + 1
    row = PaymentAgreement(**data, version=version)
    db.add(row)
    db.flush()
    finance_audit.record(db, actor, "agreement_created", "agreement", row.id, tenant_id=row.tenant_id)
    db.commit()
    return public(row)


def render(row):
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
    stream = BytesIO()
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(stream, pagesize=A4, rightMargin=48, leftMargin=48, topMargin=48, bottomMargin=48)
    story = [Paragraph(escape(row.title), styles["Title"]), Paragraph(f"Agreement {row.id} | Version {row.version}", styles["Normal"]), Spacer(1, 16)]
    for title, content in (("Payment terms", row.terms), ("Commission", row.commission_terms), ("Settlement", row.settlement_terms)):
        story.append(Paragraph(title, styles["Heading2"]))
        for paragraph in content.splitlines():
            story.append(Paragraph(escape(paragraph) or "&#160;", styles["BodyText"]))
    for label, value in (("Enterprise", row.tenant_id), ("Issued by", row.issued_by), ("Issued at (UTC)", row.issued_at),
                         ("Content SHA-256", row.content_hash), ("Counter-signed by", row.signer_name),
                         ("Authenticated signer", row.signed_by), ("Signed at (UTC)", row.signed_at)):
        if value:
            story.extend([Spacer(1, 8), Paragraph(f"<b>{label}:</b> {escape(str(value))}", styles["BodyText"])])
    def footer(canvas, document):
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(A4[0] - 48, 24, f"Page {document.page}")
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return stream.getvalue()


def issue(db, actor, agreement_id):
    row = visible(db, actor, agreement_id, lock=True)
    if row.status != "draft":
        raise HTTPException(409, "Only a draft can be issued")
    canonical = {k: str(getattr(row, k)) for k in ("id", "tenant_id", "version", "title", "terms", "commission_terms", "settlement_terms")}
    row.content_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    row.status, row.issued_by, row.issued_at = "issued", actor.id, datetime.utcnow()
    row.pdf = render(row)
    row.pdf_hash = hashlib.sha256(row.pdf).hexdigest()
    finance_audit.record(db, actor, "agreement_issued", "agreement", row.id, after={"content_hash": row.content_hash}, tenant_id=row.tenant_id)
    db.commit()
    return public(row)


def sign(db, actor, agreement_id, body, ip):
    row = visible(db, actor, agreement_id, lock=True)
    if actor.role != "merchant" or actor.tenant_id != row.tenant_id:
        raise HTTPException(403, "The enterprise must counter-sign its own agreement")
    if row.status != "issued" or body.content_hash != row.content_hash:
        raise HTTPException(409, "Review the current unsigned agreement before signing")
    if db.query(PaymentAgreement).filter(PaymentAgreement.supersedes_id == row.id, PaymentAgreement.status.in_(("issued", "signed"))).first():
        raise HTTPException(409, "A newer agreement has been issued; review it before signing")
    row.status, row.signed_by, row.signer_name = "signed", actor.id, body.signer_name
    row.signed_at, row.signature_ip = datetime.utcnow(), ip
    row.pdf = render(row)
    row.pdf_hash = hashlib.sha256(row.pdf).hexdigest()
    finance_audit.record(db, actor, "agreement_signed", "agreement", row.id,
                         after={"content_hash": row.content_hash, "pdf_hash": row.pdf_hash}, tenant_id=row.tenant_id)
    db.commit()
    return public(row)


def edit_draft(db, actor, id, body):
    row = visible(db, actor, id, lock=True)
    if row.status != "draft":
        raise HTTPException(409, "Issued agreements are immutable; create a new version")
    if body.tenant_id != row.tenant_id or body.supersedes_id != row.supersedes_id:
        raise HTTPException(422, "An agreement's enterprise and version lineage cannot change")
    for key in ("title", "terms", "commission_terms", "settlement_terms"):
        setattr(row, key, getattr(body, key))
    finance_audit.record(db, actor, "agreement_draft_updated", "agreement", id, tenant_id=row.tenant_id)
    db.commit()
    return public(row)


def withdraw(db, actor, id):
    row = visible(db, actor, id, lock=True)
    if row.status == "signed":
        raise HTTPException(409, "Signed agreements are retained; issue replacement terms instead")
    row.status = "withdrawn"
    finance_audit.record(db, actor, "agreement_withdrawn", "agreement", id, tenant_id=row.tenant_id)
    db.commit()
    return public(row)
