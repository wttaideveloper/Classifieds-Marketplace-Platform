"""Coupons / promo codes: Super Admin and Enterprise Admin management. Customers use a code through POST /payments/quote and POST /payments (`coupon_code`)."""
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.core.payment_access import PayActor, require_merchant_or_admin
from app.db.database import get_db
from app.schemas.coupon_schema import CouponCreate, CouponPage, CouponResponse, CouponUpdate, RedemptionPage
from app.services import coupon_service as svc

router = APIRouter(tags=["Coupons"])

ACCESS = (" Super Admin: every coupon, platform-wide or for one business. Enterprise Admin: only their own business's coupons (another business's is 404); "
          "what they create is always an enterprise coupon of their business.")


@router.get("", response_model=CouponPage, summary="Coupons",
            description="Newest first. `search` (code or name), `scope` (platform | enterprise, Super Admin), `state` (active, inactive, scheduled, expired, used_up)." + ACCESS)
def list_coupons(search: str | None = Query(None, max_length=100), scope: str | None = Query(None, pattern="^(platform|enterprise)$"),
                 state: str | None = Query(None, pattern="^(active|inactive|scheduled|expired|used_up)$"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                 db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return svc.list_coupons(db, actor, search=search, scope=scope, state=state, page=page, page_size=page_size)


@router.post("", response_model=CouponResponse, status_code=status.HTTP_201_CREATED, summary="Create a coupon",
             description="Codes are unique platform-wide and stored upper case (409 DUPLICATE_CODE). A fixed discount needs `currency`. Written to the finance audit log." + ACCESS)
def create_coupon(payload: CouponCreate = Body(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return svc.view(db, svc.create(db, actor, payload))


@router.get("/{coupon_id}", response_model=CouponResponse, summary="One coupon", description=ACCESS.strip())
def get_coupon(coupon_id: UUID = Path(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return svc.view(db, svc.get_for(db, actor, coupon_id))


@router.patch("/{coupon_id}", response_model=CouponResponse, summary="Change a coupon",
              description="Send only what changes. The code of a coupon that has been used cannot change (409 COUPON_IN_USE). Changes apply to new orders only." + ACCESS)
def update_coupon(payload: CouponUpdate = Body(...), coupon_id: UUID = Path(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    return svc.view(db, svc.update(db, actor, coupon_id, payload))


@router.delete("/{coupon_id}", summary="Delete a coupon",
               description="It can no longer be used; its redemptions and the payments that used it are kept." + ACCESS)
def delete_coupon(coupon_id: UUID = Path(...), db: Session = Depends(get_db), actor: PayActor = Depends(require_merchant_or_admin)):
    svc.delete(db, actor, coupon_id)
    return {"message": "Coupon deleted"}


@router.get("/{coupon_id}/redemptions", response_model=RedemptionPage, summary="Where a coupon was used",
            description="Newest first: reserved (payment open), redeemed (paid) or released (fully refunded)." + ACCESS)
def coupon_redemptions(coupon_id: UUID = Path(...), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db),
                       actor: PayActor = Depends(require_merchant_or_admin)):
    return svc.redemptions(db, actor, coupon_id, page, page_size)
