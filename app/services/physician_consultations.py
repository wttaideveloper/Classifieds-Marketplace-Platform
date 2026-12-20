"""Free consultations with an individual physician: a patient's first N consultations with each physician cost nothing, then they pay.

N is a platform setting a Super Admin changes (0 to 2). The count is DERIVED from the bookings (never a stored counter), per patient and per physician:
a booking uses one of the allowance while it is anything but cancelled or expired, so cancelling before the visit gives the free one back.
A no-show keeps it used (a decision for the business to confirm).
"""
from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.commerce_config_model import PlatformSetting
from app.models.enterprise_model import Enterprise
from app.models.physician_model import PHYSICIAN_CATEGORY
from app.models.service_booking_model import ServiceBooking

KEY = "physician_policy"
DEFAULT_FREE_CONSULTATIONS = 1            # provisional: Finance / the business confirms (the brief says "1-2"); a Super Admin can change it any time
RELEASED = ("cancelled", "expired")       # these give the free consultation back


def policy(db: Session) -> dict:
    row = db.get(PlatformSetting, KEY)
    value = row.value if row else {}
    return {"free_consultations": int(value.get("free_consultations", DEFAULT_FREE_CONSULTATIONS))}


def is_physician(enterprise: Enterprise | None) -> bool:
    return bool(enterprise is not None and enterprise.business_category == PHYSICIAN_CATEGORY)


def ensure_accepting(enterprise: Enterprise | None) -> None:
    """A suspended physician (their enterprise is inactive) takes no new bookings."""
    if is_physician(enterprise) and enterprise.status not in ("active", "approved"):     # "approved": rows from before the data migration
        raise HTTPException(status_code=409, detail={"code": "PHYSICIAN_NOT_ACCEPTING_BOOKINGS", "message": "This physician is not taking bookings right now"})


def used_count(db: Session, enterprise_id: UUID, customer_user_id, customer_email) -> int:
    who = []
    if customer_user_id:
        who.append(ServiceBooking.customer_user_id == customer_user_id)
    if customer_email:
        who.append(func.lower(ServiceBooking.customer_email) == str(customer_email).lower())
    if not who:
        return 0
    return db.query(func.count(ServiceBooking.id)).filter(ServiceBooking.enterprise_id == enterprise_id, ServiceBooking.free_consultation.is_(True),
                                                          ServiceBooking.status.notin_(RELEASED), or_(*who)).scalar() or 0


def allowance(db: Session, service, enterprise: Enterprise | None, customer_user_id, customer_email) -> dict:
    applies = bool(getattr(service, "is_consultation", False) and is_physician(enterprise) and (customer_user_id or customer_email))
    total = policy(db)["free_consultations"] if applies else 0
    used = used_count(db, enterprise.id, customer_user_id, customer_email) if applies else 0
    remaining = max(0, total - used)
    return {"applies": applies, "free_allowance": total, "used": used, "remaining": remaining, "next_is_free": applies and remaining > 0}


def claim_free(db: Session, service, enterprise: Enterprise | None, customer_user_id, customer_email) -> int | None:
    """Called while a booking is being made. Returns which free consultation this is (1, 2) or None when the patient pays. Locks the physician's row so two
    bookings (even on two of their services) cannot both take the last free one."""
    if not (getattr(service, "is_consultation", False) and is_physician(enterprise) and (customer_user_id or customer_email)):
        return None
    db.query(Enterprise).filter(Enterprise.id == enterprise.id).with_for_update().first()
    state = allowance(db, service, enterprise, customer_user_id, customer_email)
    return state["used"] + 1 if state["next_is_free"] else None
