"""Platform Admin: the platform's Wise balances and sweeping them into one currency. Super Admin only."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.payment_access import PayActor, get_pay_actor
from app.db.database import get_db
from app.schemas.wise_schema import (ReconcileSweepBody, Sweep, SweepBody, SweepList, SweepQuote, SweepQuoteBody, SweepStatus, WiseAccount, WiseAccountList,
                                     WiseSettingsBody, WiseStatus)
from app.services import payment_export, wise_service

router = APIRouter(prefix="/wise", tags=["Wise"])

CSV_COLUMNS = ["sweep_id", "created_at", "status", "source_currency", "source_amount", "target_currency", "target_amount", "fee_amount", "fee_currency",
               "exchange_rate", "wise_movement_id", "failure_message", "note"]


def _admin(actor: PayActor = Depends(get_pay_actor)) -> PayActor:
    if actor.role != "super_admin":
        raise HTTPException(403, {"code": "WISE_FORBIDDEN", "message": "Only a Super Admin can use Wise"})
    return actor


@router.get("/status", response_model=WiseStatus, summary="Whether Wise is connected and whether sweeping is possible")
def status(db: Session = Depends(get_db), _a: PayActor = Depends(_admin)):
    return wise_service.status(db)


@router.put("/settings", response_model=WiseStatus, summary="Account country, target currency and funding mode",
            description="Only what is sent changes. Returns the status as it is now.")
def save_settings(payload: WiseSettingsBody, db: Session = Depends(get_db), actor: PayActor = Depends(_admin)):
    return wise_service.save_settings(db, actor, payload.model_dump(exclude_unset=True))


@router.get("/accounts", response_model=WiseAccountList, summary="The platform's balances, one per currency")
def accounts(currency: str | None = Query(None, min_length=3, max_length=3), status_filter: Literal["active", "not_actionable"] | None = Query(None, alias="status"),
             offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), _a: PayActor = Depends(_admin)):
    return wise_service.accounts(db, currency=currency, status_filter=status_filter, offset=offset, limit=limit)


@router.get("/accounts/{account_id}", response_model=WiseAccount, summary="One balance")
def account(account_id: str, db: Session = Depends(get_db), _a: PayActor = Depends(_admin)):
    return wise_service.account(db, account_id)


@router.post("/sweeps/quote", response_model=SweepQuote, summary="Price of converting a balance",
             description="The price holds for up to 30 minutes and can be used once.")
def quote(payload: SweepQuoteBody, db: Session = Depends(get_db), actor: PayActor = Depends(_admin)):
    return wise_service.quote(db, actor, payload.source_account_id, payload.amount)


@router.post("/sweeps", response_model=Sweep, status_code=201, summary="Convert the balance (moves money)",
             description="Needs an Idempotency-Key header. Sending the same request with the same key returns the first sweep. `status: unknown` means Wise gave no "
                         "clear answer: retry it or reconcile it before sweeping that balance again.")
def sweep(payload: SweepBody, idempotency_key: str | None = Header(None, alias="Idempotency-Key"), db: Session = Depends(get_db), actor: PayActor = Depends(_admin)):
    return wise_service.sweep(db, actor, payload.source_account_id, payload.amount, payload.quote_key, idempotency_key)


@router.get("/sweeps", response_model=SweepList, summary="Sweep history", responses={200: {"content": {"text/csv": {}}}},
            description="Newest first. `format=csv` downloads every matching row, ignoring `offset` and `limit`.")
def sweeps(status_filter: SweepStatus | None = Query(None, alias="status"), source_currency: str | None = Query(None, min_length=3, max_length=3),
           date_from: datetime | None = Query(None, alias="from"), date_to: datetime | None = Query(None, alias="to"), offset: int = Query(0, ge=0),
           limit: int = Query(20, ge=1, le=100), format: Literal["json", "csv"] = Query("json"), db: Session = Depends(get_db), _a: PayActor = Depends(_admin)):
    csv = format == "csv"
    found = wise_service.sweeps(db, status_filter=status_filter, source_currency=source_currency, date_from=date_from, date_to=date_to,
                                offset=0 if csv else offset, limit=None if csv else limit)
    return payment_export.csv_response(found["items"], CSV_COLUMNS, "wise-sweeps.csv") if csv else found


@router.get("/sweeps/{sweep_id}", response_model=Sweep, summary="One sweep")
def get_sweep(sweep_id: UUID, db: Session = Depends(get_db), _a: PayActor = Depends(_admin)):
    return wise_service.get_sweep(db, sweep_id)


@router.post("/sweeps/{sweep_id}/retry", response_model=Sweep, summary="Send an unclear sweep again (same idempotency id)")
def retry(sweep_id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(_admin)):
    return wise_service.retry(db, actor, sweep_id)


@router.post("/sweeps/{sweep_id}/reconcile", response_model=Sweep, summary="Record what Wise shows for a sweep",
             description="Nothing is sent to Wise. Wise documents no way to read a conversion back, so check it in Wise and record the outcome here.")
def reconcile(sweep_id: UUID, payload: ReconcileSweepBody, db: Session = Depends(get_db), actor: PayActor = Depends(_admin)):
    return wise_service.reconcile(db, actor, sweep_id, payload.outcome, payload.note, payload.wise_movement_id)
