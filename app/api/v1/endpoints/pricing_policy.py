"""Platform Admin: the buyer service fee, and commission per product and service."""
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.payment_access import PayActor, require_merchant_or_admin, require_super_admin
from app.db.database import get_db
from app.schemas.pricing_policy_schema import Commission, CommissionBody, CommissionList, ServiceFeePolicy, ServiceFeePolicyBody
from app.services import commission_service, service_fee

router = APIRouter(tags=["Service fee and commission"])


@router.get("/service-fee-policy", response_model=ServiceFeePolicy, summary="The buyer service fee (Super Admin)")
def get_policy(db: Session = Depends(get_db), _a: PayActor = Depends(require_super_admin)):
    return service_fee.read(db)


@router.put("/service-fee-policy", response_model=ServiceFeePolicy, summary="Change the buyer service fee (Super Admin)",
            description="Off by default. Only what is sent changes. Applies to quotes and payments made from now on; a payment already made keeps its fee. "
                        "An unpaid quote becomes invalid (409 quote_invalidated) when the fee it showed changes.")
def save_policy(payload: ServiceFeePolicyBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_super_admin)):
    return service_fee.save(db, actor, payload.model_dump(exclude_unset=True))


def _routes(item_type: str) -> None:
    """The same three routes for products and for services. Commission is kept off the product / service APIs, which buyers can call."""
    plural = f"{item_type}s"

    @router.get(f"/{plural}/commission", response_model=CommissionList, summary=f"Commission of {plural} (Super Admin; an Enterprise Admin sees their own)",
                name=f"list_{item_type}_commission", operation_id=f"list_{item_type}_commission")
    def list_(enterprise_id: UUID | None = Query(None), offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
              db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
        return commission_service.list_items(db, actor, item_type, enterprise_id=enterprise_id, offset=offset, limit=limit)

    @router.get(f"/{plural}/{{item_id}}/commission", response_model=Commission, summary=f"Commission of one {item_type}",
                name=f"get_{item_type}_commission", operation_id=f"get_{item_type}_commission")
    def get_(item_id: UUID, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
        return commission_service.get(db, actor, item_type, item_id)

    @router.put(f"/{plural}/{{item_id}}/commission", response_model=Commission, summary=f"Set the commission of one {item_type} (Super Admin)",
                name=f"set_{item_type}_commission", operation_id=f"set_{item_type}_commission",
                description="null = inherit (Enterprise, then platform default); 0 = zero. 403 COMMISSION_OVERRIDE_FORBIDDEN for anyone but a Super Admin. "
                            "Applies to payments created from now on.")
    def set_(item_id: UUID, payload: CommissionBody, db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
        return commission_service.save(db, actor, item_type, item_id, payload.model_dump(exclude_unset=True))


_routes("product")
_routes("service")
