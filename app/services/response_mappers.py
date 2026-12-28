from datetime import date, timedelta
from sqlalchemy.orm import Session

from app.models.enterprise_model import Enterprise
from app.models.location_model import EnterpriseLocation
from app.models.product_model import Product
from app.models.service_model import Service
from app.schemas.common_schema import EnterpriseStatusLabel
from app.services import catalog_reviews, inline_media, product_availability
from app.services.catalog_enrichment import (
    build_delivery_text,
    enrich_enterprise_detail_fields,
    enrich_enterprise_list_fields,
    enrich_enterprise_list_fields_batch,
    format_listing_type,
    get_catalog_reviews,
)
from app.utils.event_utils import get_event_lifecycle_state
from app.utils.event_accommodation import resolve_event_accommodation
from app.utils.event_meals import resolve_event_meals
from app.utils.event_default_ticket import purchasable_default_ticket_id
from app.utils.event_modules import resolve_event_modules, resolve_event_type

_WEEKDAY_INDEX = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_DAY_LABELS = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]


def enterprise_status(status_value: str | None) -> str:
    """The stored status as one the API can return. An unexpected value must not turn every read of that Enterprise into a 500."""
    if status_value in ("draft", "active", "inactive"):
        return status_value
    return "active" if status_value == "approved" else "draft"      # "approved" was written by provider approval until 2026-12


def enterprise_status_label(status_value: str | bool | None) -> EnterpriseStatusLabel:
    if isinstance(status_value, bool):
        return "active" if status_value else "inactive"
    if status_value == "active":
        return "active"
    if status_value == "inactive":
        return "inactive"
    if status_value == "draft":
        return "draft"
    return "pending"


def _joined_date(created_at) -> date | None:
    if created_at is None:
        return None
    return created_at.date() if hasattr(created_at, "date") else None


def _parse_minutes(time_value: str) -> int:
    hours, minutes = time_value.strip().split(":", 1)
    return int(hours) * 60 + int(minutes)


def _format_minutes(total_minutes: int) -> str:
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours:02d}:{minutes:02d}"


def _generate_slots(start_time: str, end_time: str, slot_length: str) -> list[str]:
    slot_minutes = int(slot_length)
    if slot_minutes <= 0:
        return []

    start = _parse_minutes(start_time)
    end = _parse_minutes(end_time)
    slots: list[str] = []

    current = start
    while current + slot_minutes <= end:
        slots.append(
            f"{_format_minutes(current)}-{_format_minutes(current + slot_minutes)}"
        )
        current += slot_minutes

    return slots


def _date_for_weekday(day_name: str, reference: date | None = None) -> date:
    reference = reference or date.today()
    weekday = _WEEKDAY_INDEX.get(day_name.strip().lower())
    if weekday is None:
        return reference
    days_ahead = (weekday - reference.weekday()) % 7
    return reference + timedelta(days=days_ahead)


def _day_label(day_name: str) -> str:
    weekday = _WEEKDAY_INDEX.get(day_name.strip().lower())
    if weekday is None:
        return day_name.strip().title()
    return _DAY_LABELS[weekday]


def schedule_to_availability_days(
    schedule: list | None,
    reference: date | None = None,
) -> list[dict]:
    if not schedule:
        return []

    reference = reference or date.today()
    availability: list[dict] = []

    for entry in schedule:
        if not isinstance(entry, dict):
            continue
        if not entry.get("is_available", True):
            continue

        day_name = entry.get("day")
        start_time = entry.get("start_time")
        end_time = entry.get("end_time")
        slot_length = entry.get("slot_length")
        if not day_name or not start_time or not end_time or not slot_length:
            continue

        slots = _generate_slots(start_time, end_time, str(slot_length))
        if not slots:
            continue

        day_date = _date_for_weekday(day_name, reference)
        availability.append(
            {
                "day": _day_label(day_name),
                "date": day_date.isoformat(),
                "slots": slots,
            }
        )

    return availability


def _service_type_value(service: Service) -> str | None:
    return service.service_type or service.service_category


def map_enterprise_list_item(
    enterprise: Enterprise,
    db: Session | None = None,
    *,
    user_lat: float | None = None,
    user_lng: float | None = None,
    enrichment: dict | None = None,
) -> dict:
    base = _enterprise_base_fields(enterprise)
    base.update(
        {
            "category": enterprise.business_category,
            "status_label": enterprise_status_label(enterprise_status(enterprise.status)),
            "members_count": 0,
            "revenue": 0,
            "rating": 0,
            "joined_date": _joined_date(enterprise.created_at),
        }
    )
    if enrichment is not None:
        # Pre-batched by the caller (see get_all_enterprises_service) — avoids
        # the 2-3 per-item queries enrich_enterprise_list_fields would issue.
        base.update(enrichment)
    elif db is not None:
        base.update(
            enrich_enterprise_list_fields(
                db,
                enterprise.id,
                user_lat=user_lat,
                user_lng=user_lng,
            )
        )
    else:
        base.update({"reviews_count": 0, "distance_miles": None, "is_online": False})
    return base


def map_enterprise_detail(
    enterprise: Enterprise,
    db: Session | None = None,
    *,
    user_lat: float | None = None,
    user_lng: float | None = None,
) -> dict:
    base = _enterprise_base_fields(enterprise)
    base.update(
        {
            "category": enterprise.business_category,
            "status_label": enterprise_status_label(enterprise_status(enterprise.status)),
            "members_count": 0,
            "revenue": 0,
            "rating": 0,
        }
    )
    if db is not None:
        base.update(
            enrich_enterprise_detail_fields(
                db,
                enterprise.id,
                email_address=enterprise.business_email,
                user_lat=user_lat,
                user_lng=user_lng,
            )
        )
    else:
        base.update(
            {
                "reviews_count": 0,
                "distance_miles": None,
                "is_online": False,
                "business_hours": [],
                "email_address": enterprise.business_email,
            }
        )
    return base


def map_enterprise_write(enterprise: Enterprise) -> dict:
    return _enterprise_base_fields(enterprise)


def _enterprise_base_fields(enterprise: Enterprise) -> dict:
    website = enterprise.website or enterprise.website_url
    banner_url = enterprise.banner_url or enterprise.business_images
    return {
        "id": enterprise.id,
        "tenant_id": enterprise.tenant_id,
        "business_short_name": enterprise.business_short_name,
        "business_legal_name": enterprise.business_legal_name,
        "business_description": enterprise.business_description,
        "business_email": enterprise.business_email,
        "business_phone": enterprise.business_phone,
        "registered_address": enterprise.registered_address,
        "business_address": enterprise.business_address,
        "communication_address": enterprise.communication_address,
        "website": website,
        "logo_url": enterprise.logo_url,
        "banner_url": banner_url,
        "status": enterprise_status(enterprise.status),
        "suite_unit": enterprise.suite_unit,
        "business_images": enterprise.business_images,
        "registration_number": enterprise.registration_number,
        "business_category": enterprise.business_category,
        "website_url": enterprise.website_url or website,
        "year_founded": enterprise.year_founded,
        "primary_contact_name": enterprise.primary_contact_name,
        "primary_contact_title": enterprise.primary_contact_title,
        "secondary_email": enterprise.secondary_email,
        "secondary_phone": enterprise.secondary_phone,
        "brand_color": enterprise.brand_color,
        "tagline": enterprise.tagline,
        "base_currency": enterprise.base_currency if isinstance(getattr(enterprise, "base_currency", None), str) else None,
        "created_at": enterprise.created_at,
    }


def map_location(location: EnterpriseLocation) -> dict:
    return {
        "id": location.id,
        "enterprise_id": location.enterprise_id,
        "location_name": location.location_name,
        "address_line_1": location.address_line_1,
        "address_line_2": location.address_line_2,
        "city": location.city,
        "state": location.state,
        "country": location.country,
        "postal_code": location.postal_code,
        "phone": location.phone,
        "email": location.email,
        "latitude": location.latitude,
        "longitude": location.longitude,
        "status": location.status,
        "created_at": location.created_at,
    }


def map_product_list_item(product: Product) -> dict:
    enterprise_name = None
    if product.enterprise is not None:
        enterprise_name = product.enterprise.business_short_name

    return {
        **_product_base_fields(product),
        "enterprise_name": enterprise_name,
        "rating": 0,
        "listing_type": format_listing_type(getattr(product, "listing_type", None)),
    }


def map_product_detail(product: Product, db: Session | None = None) -> dict:
    enterprise_name = None
    if product.enterprise is not None:
        enterprise_name = product.enterprise.business_short_name

    reviews, reviews_count, rating = ([], 0, None)
    if db is not None:
        reviews, reviews_count, rating = catalog_reviews.catalog_reviews(db, "product", product.id)

    return {
        **_product_base_fields(product),
        "enterprise_name": enterprise_name,
        "rating": rating or 0,
        "stock_count": product.stock_quantity,
        "listing_type": format_listing_type(getattr(product, "listing_type", None)),
        "delivery_text": build_delivery_text(
            getattr(product, "delivery_interval", None),
            getattr(product, "delivery_fee", None),
        ),
        "reviews": reviews,
        "reviews_count": reviews_count,
    }


def map_product_write(product: Product) -> dict:
    return _product_base_fields(product)


def _product_base_fields(product: Product) -> dict:
    return {
        "id": product.id,
        "tenant_id": product.tenant_id,
        "enterprise_id": product.enterprise_id,
        "location_id": product.location_id,
        "provider_user_id": getattr(product, "provider_user_id", None),
        "provider_name": getattr(product, "provider_name", None),
        "product_name": product.product_name,
        "description": product.product_description,
        "category": product.product_category,
        "price": product.product_price,
        "currency": product.currency,
        "image_urls": inline_media.url_list(product.product_images),
        "images": inline_media.url_list(product.product_images),
        "status": "active" if product.status == "published" else product.status,   # the older spelling; the API type has no "published"
        "product_description": product.product_description,
        "product_category": product.product_category,
        "product_price": product.product_price,
        "product_images": product.product_images,
        "product_status": product.product_status,
        "sku": product.sku,
        "barcode_upc": product.barcode_upc,
        "weight": product.weight,
        "dimensions": product.dimensions,
        "length": product.length,
        "width": product.width,
        "thick": product.thick,
        "sale_price": product.sale_price,
        "cost_price": product.cost_price,
        "tax_class": product.tax_class,
        "stock_quantity": product.stock_quantity,
        "low_stock_alert_threshold": product.low_stock_alert_threshold,
        "stock_management": product.stock_management,
        "publish_status": product.publish_status,
        "listing_type": getattr(product, "listing_type", None) or "one_time",
        "delivery_interval": getattr(product, "delivery_interval", None),
        "delivery_fee": getattr(product, "delivery_fee", None),
        "created_at": product.created_at,
        **_shipping_fields(product),
    }


def _shipping_fields(product) -> dict:
    kind = getattr(product, "product_kind", None)
    countries = product_availability.allowed_countries(product)
    return {"product_kind": kind if isinstance(kind, str) else "physical", "ships_globally": not countries, "shipping_countries": countries}


def map_service_list_item(service: Service) -> dict:
    enterprise_name = None
    if service.enterprise is not None:
        enterprise_name = service.enterprise.business_short_name

    base = _service_base_fields(service)
    base["enterprise_name"] = enterprise_name
    base["trainer_name"] = service.instructor_name
    return base


def map_service_detail(service: Service, db: Session | None = None) -> dict:
    enterprise_name = None
    if service.enterprise is not None:
        enterprise_name = service.enterprise.business_short_name

    reviews, reviews_count, rating = ([], 0, None)
    if db is not None:
        reviews, reviews_count, rating = catalog_reviews.catalog_reviews(db, "service", service.id)

    base = _service_base_fields(service)
    base.update(
        {
            "enterprise_name": enterprise_name,
            "rating": rating or 0,
            "type": _service_type_value(service),
            "trainer_name": service.instructor_name,
            "format": service.delivery_format,
            "availability": schedule_to_availability_days(service.availability_schedule),
            "reviews": reviews,
            "reviews_count": reviews_count,
        }
    )
    return base


def map_service_write(service: Service) -> dict:
    return _service_base_fields(service)


def map_event_list_item(event, db: Session | None = None) -> dict:
    base = _event_base_fields(event)
    # Soft fallback: compute available_seats / is_full if a DB session is supplied
    if db is not None:
        try:
            from sqlalchemy import func
            from app.models.event_aux_models import EventRegistration
            cnt = db.scalar(
                select(func.count(EventRegistration.id))
                .join(EventRegistration.event)
                .filter(EventRegistration.status.in_(("confirmed", "attended")))
                .filter(EventRegistration.event_id == event.id)
            )
            available = (event.capacity or 0) - (cnt or 0)
            base["available_seats"] = max(available, 0)
            base["is_full"] = available <= 0
        except Exception:
            pass
    return base


def map_event_detail(event) -> dict:
    enterprise_name = None
    if getattr(event, "enterprise", None) is not None:
        enterprise_name = event.enterprise.business_short_name
    base = _event_base_fields(event)
    base["enterprise_name"] = enterprise_name
    return base


def _event_available_seats(event) -> int | None:
    try:
        if event.capacity is None:
            return None
        cap = int(str(event.capacity))
        # count confirmed/attended if relationship loaded
        regs = getattr(event, "registrations", None)
        if regs is not None:
            try:
                cnt = sum(1 for r in regs if getattr(r, "status", None) in ("confirmed", "attended"))
            except Exception:
                cnt = len(regs)
            return max(0, cap - cnt)
        return None
    except Exception:
        return None

def _event_is_full(event) -> bool | None:
    av = _event_available_seats(event)
    if av is None:
        return None
    return av <= 0

def _event_registration_open(event) -> bool | None:
    try:
        from app.utils.event_utils import is_registration_open
        return is_registration_open(event)
    except Exception:
        return None

def map_event_write(event) -> dict:
    return _event_base_fields(event)


def map_program_list_item(p) -> dict:
    return _program_base_fields(p)
def map_program_detail(p) -> dict:
    name=None
    if getattr(p,"enterprise",None) is not None: name=p.enterprise.business_short_name
    b=_program_base_fields(p); b["enterprise_name"]=name; return b
def map_program_write(p) -> dict:
    return _program_base_fields(p)
def _program_base_fields(p) -> dict:
    return {
        "id": p.id,
        "tenant_id": p.tenant_id,
        "enterprise_id": p.enterprise_id,
        "location_id": p.location_id,
        "title": p.title,
        "description": p.description,
        "category": p.category,
        "provider_id": p.provider_id,
        "duration_weeks": p.duration_weeks,
        "eligibility": p.eligibility,
        "start_date": p.start_date,
        "end_date": p.end_date,
        "enrolment_start": p.enrolment_start,
        "enrolment_end": p.enrolment_end,
        "enrol_type": p.enrol_type,
        "delivery_mode": p.delivery_mode,
        "price": p.price,
        "currency": p.currency,
        "capacity": p.capacity,
        "status": p.status,
        "is_deleted": p.is_deleted,
        "created_at": p.created_at,
        "updated_at": p.updated_at,
        "phases": p.phases,
        "goals": getattr(p, "goals", None) or {},
        "last_admin_notes": getattr(p, "last_admin_notes", None),
        "custom_values": getattr(p, "custom_values", None) or [],
        "form_configuration_id": getattr(p, "form_configuration_id", None),
        "form_configuration_version_id": getattr(p, "form_configuration_version_id", None),
    }
def map_training_list_item(t) -> dict:
    return _training_base_fields(t)

def map_training_detail(t) -> dict:
    name = None
    if getattr(t, "enterprise", None) is not None:
        name = t.enterprise.business_short_name
    b = map_training_write(t); b["enterprise_name"] = name; return b

def map_training_write(t) -> dict:
    from app.services.training_curriculum import normalize_curriculum, apply_mode_to_response
    result = _training_base_fields(t)
    result.update(normalize_curriculum(t.sections, t.assessments, t.assignments))
    return apply_mode_to_response(result)

_TRAINING_DELIVERY_MODE_ACCESS_TYPE = {
    "online": "online",
    "physical": "venue",
    "hybrid": "both",
    "self_paced": "on_demand",
    "recorded": "on_demand",
}


def _qr_image_base64(payload) -> str | None:
    if not payload:
        return None
    try:
        import base64
        import io

        import qrcode

        img = qrcode.make(payload)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None


def _training_base_fields(t) -> dict:
    return {
        "id": t.id, "tenant_id": t.tenant_id, "enterprise_id": t.enterprise_id, "location_id": t.location_id,
        "title": t.title, "description": t.description, "category": t.category, "subcategory": t.subcategory,
        "tags": t.tags, "instructor_id": t.instructor_id, "requirements": t.requirements,
        "instructor_name": getattr(t, "instructor_name", None),
        "instructor_bio": getattr(t, "instructor_bio", None),
        "instructor_photo": getattr(t, "instructor_photo", None),
        "instructor_credentials": getattr(t, "instructor_credentials", None),
        "prerequisites": getattr(t, "prerequisites", None) or [],
        "learning_objectives": getattr(t, "learning_objectives", None) or [],
        "target_audience": getattr(t, "target_audience", None),
        "level": getattr(t, "level", None),
        "language": getattr(t, "language", None),
        "subtitle": getattr(t, "subtitle", None),
        "primary_image": t.primary_image, "gallery_images": t.gallery_images, "promotional_video": t.promotional_video,
        "documents": t.documents, "notes_documents": getattr(t, "notes_documents", None) or [],
        "delivery_mode": t.delivery_mode, "course_type": t.course_type,
        "start_date": t.start_date, "end_date": t.end_date, "enrolment_start": t.enrolment_start, "enrolment_end": t.enrolment_end,
        "start_time": getattr(t, "start_time", None),
        "end_time": getattr(t, "end_time", None),
        "venue": getattr(t, "venue", None),
        "address": getattr(t, "address", None),
        "meeting_link": getattr(t, "meeting_link", None),
        "meeting_provider": getattr(t, "meeting_provider", None),
        "meeting_platform": getattr(t, "meeting_provider", None),
        "meeting_id": getattr(t, "meeting_id", None),
        "meeting_passcode": getattr(t, "meeting_passcode", None),
        "access_information": getattr(t, "access_information", None),
        "delivery_instructions": getattr(t, "delivery_instructions", None),
        "offline_access_enabled": getattr(t, "offline_access_enabled", None) or False,
        "recurring": getattr(t, "recurring", None),
        "schedule_exceptions": getattr(t, "schedule_exceptions", None) or [],
        "instructor_notes": getattr(t, "instructor_notes", None),
        "session_mode": getattr(t, "session_mode", None),
        "check_in": getattr(t, "check_in", None) or False,
        "pass_code": getattr(t, "pass_code", None),
        "qr_payload": getattr(t, "qr_payload", None),
        "qr_image_base64": _qr_image_base64(getattr(t, "qr_payload", None)),
        "access_type": _TRAINING_DELIVERY_MODE_ACCESS_TYPE.get(t.delivery_mode),
        "difficulty_level": getattr(t, "level", None),
        "promotional_video_url": t.promotional_video,
        "notes": getattr(t, "notes_documents", None) or [],
        "access_expiry_days": getattr(t, "access_duration_days", None),
        "moderation_status": getattr(t, "moderation_status", None),
        "rejection_reason": getattr(t, "rejection_reason", None),
        "published_at": getattr(t, "published_at", None),
        "approved_at": getattr(t, "approved_at", None),
        "archived_at": getattr(t, "archived_at", None),
        "suspended_at": getattr(t, "suspended_at", None),
        "cancelled_at": getattr(t, "cancelled_at", None),
        "release_rule": getattr(t, "release_rule", None),
        "scheduled_publication": getattr(t, "scheduled_publication", None),
        "randomise": getattr(t, "randomise", None) or False,
        "is_mandatory": getattr(t, "is_mandatory", None) or False,
        "faqs": getattr(t, "faqs", None) or [],
        "badges": getattr(t, "badges", None) or [],
        "notes_pdf_url": getattr(t, "notes_pdf_url", None) or f"/api/v1/trainings/{t.id}/notes.pdf",
        "instructor": {
            "id": t.instructor_id,
            "name": getattr(t, "instructor_name", None),
            "bio": getattr(t, "instructor_bio", None),
            "role": getattr(t, "instructor_role", None),
        },
        "time_zone": t.time_zone, "capacity": t.capacity, "price": t.price, "currency": t.currency, "tax_class": _text_or_none(getattr(t, "tax_class", None)), "promo_price": t.promo_price,
        "status": t.status, "is_deleted": t.is_deleted, "created_at": t.created_at, "updated_at": t.updated_at,
        "sections": t.sections, "assessments": t.assessments, "assignments": t.assignments,
        "requires_approval": getattr(t, "requires_approval", False),
        "access_duration_days": getattr(t, "access_duration_days", None),
        "promo_price": t.promo_price, "coupon_code": t.coupon_code,
        "duration": getattr(t, "duration", None),
        "duration_hours": getattr(t, "duration_hours", None),
        "last_admin_notes": getattr(t, "last_admin_notes", None),
        "custom_values": getattr(t, "custom_values", None) or [],
        "form_configuration_id": getattr(t, "form_configuration_id", None),
        "form_configuration_version_id": getattr(t, "form_configuration_version_id", None),
    }

def _event_base_fields(event) -> dict:
    return {
        "id": event.id,
        "tenant_id": event.tenant_id,
        "enterprise_id": event.enterprise_id,
        "location_id": event.location_id,
        "title": event.title,
        "description": event.description,
        "category": event.category,
        "subcategory": event.subcategory,
        "tags": event.tags,
        "organiser_name": event.organiser_name,
        "organiser_contact": event.organiser_contact,
        "start_date": event.start_date,
        "end_date": event.end_date,
        "duration_type": event.duration_type,
        "delivery_mode_display": {"in_person": "In Person", "online": "Online", "hybrid": "Hybrid"}.get(event.delivery_mode, event.delivery_mode),
        "time_zone": event.time_zone,
        "registration_cutoff": event.registration_cutoff,
        "primary_image": event.primary_image,
        "gallery_images": event.gallery_images,
        "videos": event.videos,
        "documents": event.documents,
        "delivery_mode": event.delivery_mode,
        "venue": event.venue,
        "meeting_link": event.meeting_link,
        "meeting_provider": event.meeting_provider,
        "pricing_type": event.pricing_type,
        "price": event.price,
        "currency": event.currency,
        "tax_class": _text_or_none(getattr(event, "tax_class", None)),
        "ticket_types": event.ticket_types,
        "default_ticket_type_id": purchasable_default_ticket_id(event),
        "capacity": event.capacity,
        "min_participants": event.min_participants,
        "max_participants": event.max_participants,
        "registration_open_at": event.registration_open_at,
        "registration_close_at": event.registration_close_at,
        "custom_fields": event.custom_fields,
        "custom_values": getattr(event, "custom_values", None) or [],
        "form_configuration_id": getattr(event, "form_configuration_id", None),
        "form_configuration_version_id": getattr(event, "form_configuration_version_id", None),
        "sessions": event.sessions,
        # Configurable event (Phase 2.2): stored values when present, otherwise resolved from the event's
        # behaviour. Pure read — nothing is written back for legacy events.
        "event_type": resolve_event_type(event),
        "modules": resolve_event_modules(event),
        # Meals (Phase 2.6): enabled mirrors modules.meals; legacy events resolve to off with no options. Pure read.
        "meals": resolve_event_meals(event),
        # Accommodation (Phase 2.7): enabled mirrors modules.accommodation; legacy events resolve to off with no options. Pure read.
        "accommodation": resolve_event_accommodation(event),
        "status": event.status,
        "lifecycle_state": get_event_lifecycle_state(event),
        "is_deleted": event.is_deleted,
        "created_at": event.created_at,
        "updated_at": event.updated_at,
        "requires_reapproval": event.requires_reapproval,
        "last_admin_notes": getattr(event, "last_admin_notes", None),
        "available_seats": _event_available_seats(event),
        "is_full": _event_is_full(event),
        "registration_open": _event_registration_open(event),
    }


def _service_base_fields(service: Service) -> dict:
    return {
        "id": service.id,
        "tenant_id": service.tenant_id,
        "enterprise_id": service.enterprise_id,
        "location_id": service.location_id,
        "service_name": service.service_name,
        "description": service.service_description,
        "category": service.service_category,
        "duration_minutes": service.duration,
        "price": service.service_price,
        "currency": service.currency,
        "tax_class": _text_or_none(getattr(service, "tax_class", None)),
        "availability": service.availability_schedule,
        "status": service.status,
        "service_description": service.service_description,
        "service_category": service.service_category,
        "service_price": service.service_price,
        "duration": service.duration,
        "service_type": service.service_type,
        "banner_image": service.banner_image,
        "images": inline_media.url_list(service.banner_image),
        "image_urls": inline_media.url_list(service.banner_image),
        "min_notice_minutes": getattr(service, "min_notice_minutes", None),
        "max_advance_days": getattr(service, "max_advance_days", None),
        "blocked_periods": getattr(service, "blocked_periods", None),
        "availability_status": service.availability_status,
        "service_status": service.service_status,
        "is_consultation": bool(getattr(service, "is_consultation", False)),
        "max_participants": service.max_participants,
        "provider_name": service.provider_name,
        "provider_user_id": service.provider_user_id,
        "instructor_name": service.instructor_name,
        "delivery_format": service.delivery_format,
        "package_price": service.package_price,
        "cancellation_policy": service.cancellation_policy,
        "availability_schedule": service.availability_schedule,
        "delivery_modes": service.delivery_modes,
        "booking_enabled": service.booking_enabled,
        "requires_approval": service.requires_approval,
        "time_zone": service.time_zone,
        "cancellation_rules": service.cancellation_rules,
        "venue_instructions": service.venue_instructions,
        "created_at": service.created_at,
    }


def _text_or_none(value) -> str | None:
    """A text column read for a response: a value that is not text (an unset attribute of a stand-in object) is shown as null."""
    return value if isinstance(value, str) else None
