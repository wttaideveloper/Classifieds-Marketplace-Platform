from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.payment_access import PayActor, get_pay_actor, require_merchant_or_admin, require_super_admin
from app.db.database import get_db
from app.schemas.payment_report_schema import TaxReportOut
from app.schemas.tax_schema import (
    ExemptionCreate, ExemptionDecision, ExemptionListResponse, ExemptionResponse, MerchantTaxProfileBody, MerchantTaxProfileResponse,
    TaxCalcRequest, TaxCalcResponse, TaxClassList, TaxCodeCheckResult, TaxHistoryResponse, TaxProviderConfigBody, TaxProviderConfigResponse, TaxProviderEventList,
    TaxProviderEventOut, TaxRuleBody, TaxRuleChange, TaxRuleListResponse, TaxRuleResponse, TaxTestRequest, TaxTestResponse, TaxTransactionResponse,
    ValidateIdRequest, ValidateIdResponse,
)
from app.services import currency_service, finance_audit, payment_export
from app.services import tax_service as svc

router = APIRouter(tags=["Tax"])


def _rule(row) -> TaxRuleResponse:
    out = TaxRuleResponse.model_validate(row)
    out.is_current = svc.rule_is_current(row)
    return out


def _token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    return header.split(" ", 1)[1].strip() if header.lower().startswith("bearer ") else None


# ---------------------------------------------------------------- rules

@router.get("/rules", response_model=TaxRuleListResponse, summary="Tax rules",
            description="The rules in force now (FR-TAX-05, FR-TAX-06). `current_only=false` also lists scheduled and replaced versions.")
def get_tax_rules(
    country: str | None = Query(None, min_length=2, max_length=2), state: str | None = Query(None), tax_type: str | None = Query(None),
    current_only: bool = Query(True), db: Session = Depends(get_db), _a: PayActor = Depends(get_pay_actor),
):
    rows = svc.list_rules(db, country=country, state=state, tax_type=tax_type, current_only=current_only)
    return TaxRuleListResponse(items=[_rule(r) for r in rows], total=len(rows))


@router.post("/rules", response_model=TaxRuleResponse, status_code=status.HTTP_201_CREATED, summary="Create a tax rule (Super Admin)",
             description="Takes effect from `valid_from` (default now) with no release. The change is audited and the Super Admins are told.")
def create_tax_rule(request: Request, payload: TaxRuleBody = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return _rule(svc.create_rule(db, actor, payload, _token(request)))


@router.get("/rules/{rule_id}/versions", response_model=TaxRuleListResponse, summary="Every version of a rule (Super Admin)")
def tax_rule_versions(rule_id: UUID, db: Session = Depends(get_db), _a: PayActor = Depends(require_super_admin)):
    rows = svc.rule_versions(db, rule_id)
    return TaxRuleListResponse(items=[_rule(r) for r in rows], total=len(rows))


@router.put("/rules/{rule_id}", response_model=TaxRuleResponse, summary="Change a tax rule (Super Admin)",
            description="Adds the next version, valid from `valid_from` (default now). The version it replaces keeps applying until then, "
                        "so earlier payments stay explainable. Send only what changes.")
def update_tax_rule(request: Request, rule_id: UUID, payload: TaxRuleChange = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return _rule(svc.change_rule(db, actor, rule_id, payload, _token(request)))


@router.delete("/rules/{rule_id}", response_model=TaxRuleResponse, summary="Switch a tax rule off (Super Admin)")
def deactivate_tax_rule(request: Request, rule_id: UUID, reason: str | None = Query(None, max_length=500), db: Session = Depends(get_db),
                        actor: PayActor = Depends(require_super_admin)):
    return _rule(svc.deactivate_rule(db, actor, rule_id, reason, _token(request)))


# ---------------------------------------------------------------- calculate

@router.post("/calculate", response_model=TaxCalcResponse, summary="Calculate tax for a transaction",
             description="FR-TAX-01 to FR-TAX-07, FR-TAX-10, FR-TAX-11. Shows what the customer will be charged before they confirm: tax per line, the "
                         "breakdown by component (CGST / SGST / IGST / VAT ...), exemption and reverse charge.")
def calculate_tax(payload: TaxCalcRequest = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    currency_service.require_active_currency(db, payload.currency)
    if actor.role == "merchant" and payload.merchant_tenant_id not in (None, actor.tenant_id):
        raise HTTPException(status_code=403, detail="You can only calculate tax for your own business")
    # a business always calculates as itself (never a tenant named in the body); the platform may name one; a customer previewing a purchase names the seller
    tenant = actor.tenant_id if actor.role == "merchant" else payload.merchant_tenant_id
    items = [svc.TaxItemIn(unit_amount=i.amount, quantity=i.quantity, category=i.category, description=i.description, tax_class=i.tax_class) for i in payload.items]
    ctx = svc.build_context(
        db, currency=payload.currency, customer_country=payload.customer.country, customer_state=payload.customer.state,
        customer_tax_id=payload.customer.tax_id, customer_is_business=payload.customer.is_business, tenant_id=tenant,
        user_id=actor.user_uuid, prices_include_tax=payload.prices_include_tax,
    )
    return svc.calculate(db, items, ctx)


# ---------------------------------------------------------------- history and reports

@router.get("/history", response_model=TaxHistoryResponse, summary="Tax history",
            description="FR-TAX-09. The tax of completed payments (refunds appear as negative rows). A customer sees their own, a merchant their business's, the platform all.")
def get_tax_history(
    tenant_id: UUID | None = Query(None, description="Super Admin only"), payment_id: UUID | None = Query(None), country: str | None = Query(None, min_length=2, max_length=2),
    tax_type: str | None = Query(None, description="CGST, SGST, IGST, GST, VAT, SALES_TAX ..."), date_from: datetime | None = Query(None), date_to: datetime | None = Query(None),
    tax_source: Literal["third_party", "manual_fallback", "manual"] | None = Query(None), provider: Literal["stripe_tax", "manual"] | None = Query(None),
    state: str | None = Query(None), tax_exempt: bool | None = Query(None), reverse_charge: bool | None = Query(None),
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500), db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor),
):
    rows, total = svc.tax_history(db, actor, tenant_id=tenant_id, payment_id=payment_id, country=country, tax_type=tax_type,
                                  date_from=date_from, date_to=date_to, page=page, page_size=page_size, tax_source=tax_source, provider=provider,
                                  state=state, tax_exempt=tax_exempt, reverse_charge=reverse_charge)
    return TaxHistoryResponse(items=[TaxTransactionResponse.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)


@router.get("/reports", summary="Tax report", responses={200: {"model": TaxReportOut, "description": "Tax collected, net of refunds, grouped by `group_by`."}},
            description="FR-TAX-08. Tax collected, net of refunds, grouped by tax_type, country, state, name, month, day, tax_source, provider, tax_exempt or reverse_charge, "
                        "and filtered by any of them. Provider failures are listed by GET /tax/provider-logs. `format=csv` downloads it (Content-Type text/csv). A business sees its own, a Super Admin all (`tenant_id` narrows).")
def get_tax_report(
    group_by: Literal["tax_type", "country", "state", "name", "month", "day", "tax_source", "provider", "tax_exempt", "reverse_charge"] = Query("tax_type"),
    tenant_id: UUID | None = Query(None, description="Super Admin only"),
    date_from: datetime | None = Query(None), date_to: datetime | None = Query(None), format: Literal["json", "csv"] = Query("json"),
    tax_source: Literal["third_party", "manual_fallback", "manual"] | None = Query(None), provider: Literal["stripe_tax", "manual"] | None = Query(None),
    country: str | None = Query(None, min_length=2, max_length=2), state: str | None = Query(None), tax_type: str | None = Query(None),
    tax_exempt: bool | None = Query(None), reverse_charge: bool | None = Query(None),
    db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin),
):
    report = svc.tax_report(db, actor, tenant_id=tenant_id, date_from=date_from, date_to=date_to, group_by=group_by, tax_source=tax_source, provider=provider,
                            country=country, state=state, tax_type=tax_type, tax_exempt=tax_exempt, reverse_charge=reverse_charge)
    if format == "csv":
        return payment_export.csv_response(report["rows"], [group_by, "transactions", "taxable_amount", "tax_amount", "base_currency", "tax_amount_base",
                                                            "reverse_charge_taxable", "exempt_taxable"], "tax-report.csv")
    return finance_audit.jsonable(report)


# ---------------------------------------------------------------- registrations and exemption certificates

@router.post("/validate-exemption", response_model=ValidateIdResponse, summary="Check a GSTIN / VAT number / exemption certificate",
             description="FR-TAX-12. Checks the format (and a GSTIN's check character). Nothing is saved and no tax changes: register the number with POST /tax/exemptions.")
def validate_tax_exemption(payload: ValidateIdRequest = Body(...), _a: PayActor = Depends(get_pay_actor)):
    check = svc.check_number(payload.id_type, payload.number, payload.country)
    return ValidateIdResponse(id_type=payload.id_type, number=check.normalized, valid=check.valid, checksum_ok=check.checksum_ok, state=check.state, message=check.message)


@router.post("/exemptions", response_model=ExemptionResponse, status_code=status.HTTP_201_CREATED, summary="Register my tax number or exemption certificate",
             description="Starts as `pending`. Once a Super Admin approves it, a business customer abroad is not charged on reverse-charge rules (GSTIN / VAT) "
                         "or a certificate holder pays no tax. The format is checked first (422 when wrong).")
def register_exemption(payload: ExemptionCreate = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor)):
    return svc.register_exemption(db, actor.user_uuid, payload)


@router.get("/exemptions", response_model=ExemptionListResponse, summary="My registered numbers (Super Admin: everyone's)")
def list_exemptions(
    status_filter: str | None = Query(None, alias="status"), user_id: UUID | None = Query(None, description="Super Admin only"),
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200), db: Session = Depends(get_db), actor: PayActor = Depends(get_pay_actor),
):
    owner = user_id if actor.is_super_admin else actor.user_uuid
    rows, total = svc.list_exemptions(db, user_id=owner, status=status_filter, page=page, page_size=page_size)
    return ExemptionListResponse(items=[ExemptionResponse.model_validate(r) for r in rows], total=total)


@router.patch("/exemptions/{exemption_id}", response_model=ExemptionResponse, summary="Approve, reject or revoke a registration (Super Admin)",
              description="Rejecting or revoking needs a note.")
def decide_exemption(exemption_id: UUID, payload: ExemptionDecision = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    extra = payload.model_dump(include={"valid_until", "document_url", "document_ref", "issuer", "details"}, exclude_none=True)
    return svc.decide_exemption(db, actor, exemption_id, payload.action, payload.note, extra)


# ---------------------------------------------------------------- merchant tax profile

def _profile_tenant(actor: PayActor, tenant_id: UUID | None) -> UUID:
    if actor.role == "merchant":
        if tenant_id not in (None, actor.tenant_id):
            raise HTTPException(status_code=403, detail="You can only use your own business's tax profile")
        return actor.tenant_id
    if tenant_id is None:
        raise HTTPException(status_code=422, detail="tenant_id is required")
    return tenant_id


@router.get("/merchant-profile", response_model=MerchantTaxProfileResponse, summary="A business's tax profile",
            description="Where the merchant supplies from and their tax registration. It decides same-state (CGST + SGST) or cross-border treatment.")
def get_merchant_profile(tenant_id: UUID | None = Query(None, description="Super Admin only"), db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return svc.get_profile(db, _profile_tenant(actor, tenant_id))


@router.put("/merchant-profile", response_model=MerchantTaxProfileResponse, summary="Save a business's tax profile")
def save_merchant_profile(payload: MerchantTaxProfileBody = Body(...), tenant_id: UUID | None = Query(None, description="Super Admin only"),
                          db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return svc.save_profile(db, actor, _profile_tenant(actor, tenant_id), payload)


# ---------------------------------------------------------------- tax provider (Platform Admin -> Tax & Payment Settings)

@router.get("/provider-config", response_model=TaxProviderConfigResponse, summary="Tax provider settings (Super Admin)",
            description="Who calculates tax (`stripe_tax` or `manual`), the mode, the fallback policy, the platform's registrations, the supported customer countries "
                        "and the tax class -> Stripe tax code map. The Stripe key stays in the server environment: only whether it is set and its mode are shown.")
def get_provider_config(db: Session = Depends(get_db), _a: PayActor = Depends(require_super_admin)):
    from app.services import tax_config

    return tax_config.view(db)


@router.put("/provider-config", response_model=TaxProviderConfigResponse, summary="Change the tax provider settings (Super Admin)",
            description="Only the fields sent change. `provider: stripe_tax` needs a Stripe key on the server whose mode matches `mode` (422 otherwise). "
                        "`fallback_policy`: manual_fallback (a matching /tax/rules rule is used when Stripe Tax fails; Finance is alerted) or block_checkout "
                        "(503 tax_calculation_unavailable). Audited.")
def save_provider_config(payload: TaxProviderConfigBody = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    from app.services import tax_config

    return tax_config.save(db, actor, payload)


@router.post("/provider-config/test", response_model=TaxTestResponse, summary="Try a tax calculation before activating (Super Admin)",
             description="Runs one sample line through the provider (`provider` to try Stripe Tax before activating it) and returns the full breakdown: tax_source, "
                         "provider, calculation_id, tax_lines, tax_total, tax_exempt, reverse_charge. `tax_id` (with is_business) is treated as an approved "
                         "registration and `tax_exempt` as an approved certificate. Nothing is saved, nothing is charged and no alert is sent.")
def test_provider_config(payload: TaxTestRequest = Body(...), db: Session = Depends(get_db), _a: PayActor = Depends(require_super_admin)):
    from decimal import Decimal

    from app.models.payment_model import TaxExemption
    from app.services import tax_config, tax_engine

    currency = payload.currency.strip().upper()
    currency_service.require_active_currency(db, currency)
    klass = tax_config.clean_class(db, payload.tax_class)
    ctx = svc.build_context(db, currency=currency, customer_country=payload.country, customer_state=payload.state, customer_tax_id=None,
                            customer_is_business=payload.is_business, tenant_id=payload.tenant_id, user_id=None, prices_include_tax=payload.prices_include_tax)
    if payload.tenant_id is None:
        ctx.warnings = [w for w in ctx.warnings if w != "supplier_tax_profile_missing"]
        config = tax_config.current(db)
        ctx.supplier_country, ctx.supplier_state = config.get("registration_country"), config.get("registration_state")
        ctx.supplier_postal_code = config.get("registration_postal_code")
    if payload.is_business and payload.tax_id:
        ctx.customer_registration = TaxExemption(id_type="gstin" if payload.country == "IN" else "vat", number=payload.tax_id.strip().upper(),
                                                 country=payload.country, status="validated")
    if payload.tax_exempt:
        ctx.customer_exemption = TaxExemption(id_type="exemption_certificate", number="TEST", country=payload.country, status="validated")
    unit = (payload.amount / payload.quantity).quantize(Decimal("0.0001"))
    item = svc.TaxItemIn(unit_amount=unit, quantity=payload.quantity, category=(tax_config.TAX_CLASSES.get(klass or "", {}).get("default_for") or ("service",))[0],
                         description="Test item", ref="line-1", tax_class=klass)
    try:
        calc = tax_engine.calculate_checkout(db, [item], ctx, billing={"postal_code": payload.postal_code, "address_line1": payload.address_line1, "city": payload.city},
                                             provider=payload.provider, allow_fallback=payload.allow_fallback, log=False)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
        return TaxTestResponse(ok=False, currency=currency, provider=payload.provider or tax_config.current(db)["provider"], error=detail)
    finally:
        db.rollback()
    return TaxTestResponse(ok=True, tax_source=calc["tax_source"], provider=calc["provider"], provider_mode=calc.get("provider_mode"),
                           calculation_id=calc.get("calculation_id"), currency=currency, subtotal=calc["subtotal"], tax_total=calc["tax_total"], grand_total=calc["total"],
                           tax_exempt=bool(calc["is_exempt"]), reverse_charge=bool(calc["reverse_charge"]), tax_lines=finance_audit.jsonable(calc["tax_lines"]),
                           lines=finance_audit.jsonable(calc["lines"]), warnings=calc.get("warnings") or [])


@router.post("/provider-config/verify-codes", response_model=TaxCodeCheckResult, summary="Check the Stripe tax codes against Stripe's own list (Super Admin)",
             description="Asks Stripe (read only, the server's own key) whether each class's tax code exists in its authoritative list and what Stripe calls it, so Finance "
                         "can confirm the mapping. A class with no code reports `no_code`. Nothing is saved or charged. 422 stripe_key_missing without a key.")
def verify_tax_codes(db: Session = Depends(get_db), _a: PayActor = Depends(require_super_admin)):
    from app.services import tax_config, tax_engine

    return tax_config.verify_codes(db, tax_engine._session)


@router.get("/classes", response_model=TaxClassList, summary="The tax classes a product, service, event or training can have",
            description="Each class with its Stripe Tax product tax code (txcd_...). Send `tax_class` on create / update of a product, service, event or training "
                        "(an unknown class -> 422 invalid_tax_class). With `require_tax_class` on, a paid checkout of an item without one is refused (422 tax_class_missing).")
def list_tax_classes(db: Session = Depends(get_db), _a: PayActor = Depends(get_pay_actor)):
    from app.services import tax_config

    return tax_config.classes_view(db)


@router.get("/provider-logs", response_model=TaxProviderEventList, summary="Tax provider failures (Super Admin)",
            description="Every time Stripe Tax failed: `fallback_used` (the manual rules priced the checkout), `blocked` (the checkout was refused), "
                        "`transaction_failed` / `reversal_failed` (recording for filing failed; the finance job retries).")
def tax_provider_logs(
    event: Literal["fallback_used", "blocked", "transaction_failed", "reversal_failed"] | None = Query(None), error_code: str | None = Query(None),
    country: str | None = Query(None, min_length=2, max_length=2), tenant_id: UUID | None = Query(None), date_from: datetime | None = Query(None),
    date_to: datetime | None = Query(None), page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500), db: Session = Depends(get_db),
    _a: PayActor = Depends(require_super_admin),
):
    from app.models.payment_model import TaxProviderEvent

    query = db.query(TaxProviderEvent)
    if event:
        query = query.filter(TaxProviderEvent.event == event)
    if error_code:
        query = query.filter(TaxProviderEvent.error_code == error_code)
    if country:
        query = query.filter(TaxProviderEvent.country == country.upper())
    if tenant_id:
        query = query.filter(TaxProviderEvent.tenant_id == tenant_id)
    if date_from:
        query = query.filter(TaxProviderEvent.created_at >= date_from)
    if date_to:
        query = query.filter(TaxProviderEvent.created_at <= date_to)
    total = query.count()
    rows = query.order_by(TaxProviderEvent.created_at.desc(), TaxProviderEvent.id).offset((page - 1) * page_size).limit(page_size).all()
    return TaxProviderEventList(items=[TaxProviderEventOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)

