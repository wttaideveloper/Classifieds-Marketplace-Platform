"""Patient insights for the provider dashboard (docs/provider-dashboard.md).

Everything is derived from the provider's own bookings, so a provider only ever sees their own patients (an Enterprise Admin: their own business's). The detail level
decides how much is returned: `summary` (headline numbers), `standard` (adds breakdowns and trends, no individuals), `detailed` (adds named patients).
No health records are used or stored here.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.service_booking_model import ServiceBooking
from app.models.service_model import Service
from app.services import service_booking_slots as slots
from app.services.provider_dashboard import _err, require_provider_or_admin, scoped_bookings
from app.services.service_booking_service import Actor

LEVELS = ("summary", "standard", "detailed")
MAX_ROWS = 20000
PAID = ("paid", "partially_refunded")
DONE_OR_MISSED = ("completed", "no_show")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "Asia/Kolkata")
    except Exception:
        raise _err(422, "INVALID_TIMEZONE", "timezone must be an IANA name such as Asia/Kolkata")


def _local(value: datetime, zone: ZoneInfo) -> datetime:
    return value.replace(tzinfo=timezone.utc).astimezone(zone)


def _patient_key(b: ServiceBooking) -> str | None:
    return str(b.customer_user_id) if b.customer_user_id else None


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def _first_visits(db: Session, actor: Actor) -> dict:
    """{patient id: the start of their first appointment that was not cancelled or expired}, over all time."""
    rows = (scoped_bookings(db, actor).filter(ServiceBooking.customer_user_id.isnot(None), ServiceBooking.status.notin_(("cancelled", "expired")))
            .with_entities(ServiceBooking.customer_user_id, func.min(ServiceBooking.starts_at)).group_by(ServiceBooking.customer_user_id).all())
    return {str(p): first for p, first in rows}


def insights(db: Session, actor: Actor, *, days: int, level: str, tz_name: str | None) -> dict:
    require_provider_or_admin(actor)
    zone = _zone(tz_name)
    now = slots.now_utc()
    since = now - timedelta(days=days)
    rows = (scoped_bookings(db, actor).filter(ServiceBooking.starts_at >= since, ServiceBooking.starts_at <= now).order_by(ServiceBooking.starts_at).limit(MAX_ROWS).all())
    names = {sid: name for sid, name in db.query(Service.id, Service.service_name).filter(Service.id.in_({b.service_id for b in rows})).all()} if rows else {}
    first = _first_visits(db, actor)
    status = Counter(b.status for b in rows)
    held = [b for b in rows if b.status not in ("cancelled", "expired")]
    patients = {_patient_key(b) for b in held if _patient_key(b)}
    new = {p for p in patients if first.get(p) and first[p] >= since}
    visits = Counter(_patient_key(b) for b in rows if b.status == "completed" and _patient_key(b))
    out = {
        "level": level, "days": days, "time_zone": zone.key, "generated_at": now,
        "patients": {"total": len(patients), "new": len(new), "returning": len(patients) - len(new), "without_account": len({b.customer_email or b.customer_phone or b.customer_name
                                                                                                                              for b in held if not b.customer_user_id})},
        "appointments": {"booked": len(rows), "completed": status.get("completed", 0), "no_show": status.get("no_show", 0), "cancelled": status.get("cancelled", 0),
                         "completion_rate": _rate(status.get("completed", 0), sum(status.get(s, 0) for s in DONE_OR_MISSED)),
                         "no_show_rate": _rate(status.get("no_show", 0), sum(status.get(s, 0) for s in DONE_OR_MISSED)),
                         "free_consultations": sum(1 for b in rows if b.free_consultation and b.status == "completed")},
        "repeat_patients": {"with_a_completed_visit": len(visits), "with_two_or_more": sum(1 for n in visits.values() if n >= 2), "repeat_rate": _rate(sum(1 for n in visits.values() if n >= 2), len(visits))},
    }
    if level == "summary":
        return out
    by_service = Counter(names.get(b.service_id, "Deleted service") for b in rows if b.status == "completed")
    weekday = Counter(WEEKDAYS[_local(b.starts_at, zone).weekday()] for b in held)
    hour = Counter(_local(b.starts_at, zone).hour for b in held)
    weekly = days > 31
    trend: dict = {}
    for b in rows:
        day = _local(b.starts_at, zone).date()
        label = (day - timedelta(days=day.weekday())).isoformat() if weekly else day.isoformat()
        bucket = trend.setdefault(label, {"completed": 0, "booked": 0})
        bucket["booked"] += 1
        bucket["completed"] += 1 if b.status == "completed" else 0
    earned: dict = {}
    for b in rows:
        if b.payment_status in PAID and b.status in ("completed", "in_progress", "confirmed") and b.currency:
            earned[b.currency] = earned.get(b.currency, 0.0) + float(b.amount or 0)
    out.update({
        "by_status": dict(status),
        "by_service": [{"service": s, "completed": n} for s, n in sorted(by_service.items(), key=lambda i: (-i[1], i[0]))[:10]],
        "by_weekday": [{"weekday": d, "appointments": weekday.get(d, 0)} for d in WEEKDAYS],
        "by_hour": [{"hour": h, "appointments": hour[h]} for h in sorted(hour)],
        "trend": {"bucket": "week" if weekly else "day", "points": [{"start": k, **v} for k, v in sorted(trend.items())]},
        "earned_by_currency": [{"currency": c, "amount": round(a, 2)} for c, a in sorted(earned.items())],
    })
    if level == "standard":
        return out
    out["top_patients"] = patient_rollup(db, actor, limit=10)["items"]
    return out


# ---------------------------------------------------------------- the patients themselves (detailed)

def patient_rollup(db: Session, actor: Actor, *, q: str | None = None, page: int = 1, page_size: int = 20, limit: int | None = None) -> dict:
    require_provider_or_admin(actor)
    now = slots.now_utc()
    rows = scoped_bookings(db, actor).filter(ServiceBooking.customer_user_id.isnot(None)).order_by(ServiceBooking.starts_at).limit(MAX_ROWS).all()
    people: dict = {}
    for b in rows:
        p = people.setdefault(str(b.customer_user_id), {"patient_id": b.customer_user_id, "name": None, "completed": 0, "upcoming": 0, "no_show": 0, "cancelled": 0, "first_visit": None,
                                                         "last_visit": None, "next_appointment": None, "free_consultations": 0, "paid": {}})
        p["name"] = b.customer_name or p["name"]
        if b.status == "completed":
            p["completed"] += 1
            p["first_visit"] = p["first_visit"] or b.starts_at
            p["last_visit"] = b.starts_at
            p["free_consultations"] += 1 if b.free_consultation else 0
        elif b.status == "no_show":
            p["no_show"] += 1
        elif b.status == "cancelled":
            p["cancelled"] += 1
        elif b.status in ("confirmed", "in_progress", "cancellation_requested", "pending") and b.starts_at >= now:
            p["upcoming"] += 1
            p["next_appointment"] = p["next_appointment"] or b.starts_at
        if b.payment_status in PAID and b.currency and b.status in ("completed", "in_progress", "confirmed"):
            p["paid"][b.currency] = round(p["paid"].get(b.currency, 0.0) + float(b.amount or 0), 2)
    items = list(people.values())
    if q:
        needle = q.strip().lower()
        items = [i for i in items if needle in (i["name"] or "").lower()]
    items.sort(key=lambda i: (-i["completed"], i["last_visit"] is None, -(i["last_visit"].timestamp() if i["last_visit"] else 0), str(i["patient_id"])))
    for i in items:
        i["paid_by_currency"] = [{"currency": c, "amount": a} for c, a in sorted(i.pop("paid").items())]
    total = len(items)
    if limit:
        return {"items": items[:limit], "total": total, "page": 1, "page_size": limit}
    return {"items": items[(page - 1) * page_size: page * page_size], "total": total, "page": page, "page_size": page_size}


def patient_history(db: Session, actor: Actor, patient_id: UUID) -> dict:
    require_provider_or_admin(actor)
    bookings = scoped_bookings(db, actor).filter(ServiceBooking.customer_user_id == patient_id).order_by(ServiceBooking.starts_at.desc()).limit(500).all()
    if not bookings:
        raise _err(404, "PATIENT_NOT_FOUND", "No appointments with this patient")
    names = {sid: name for sid, name in db.query(Service.id, Service.service_name).filter(Service.id.in_({b.service_id for b in bookings})).all()}
    summary = next(i for i in patient_rollup(db, actor, page_size=100000)["items"] if i["patient_id"] == patient_id)
    return {**summary, "appointments": [{"id": b.id, "reference": b.reference, "service": names.get(b.service_id), "starts_at": b.starts_at, "status": b.status,
                                         "payment_status": b.payment_status, "amount": float(b.amount or 0), "currency": b.currency, "delivery_mode": b.delivery_mode,
                                         "free_consultation": bool(b.free_consultation)} for b in bookings]}
