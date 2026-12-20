import logging
from datetime import datetime
import uuid as _uuid
from uuid import UUID

import sqlalchemy as sa
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from app.models.enterprise_model import Enterprise
from app.models.location_model import EnterpriseLocation
from fastapi.encoders import jsonable_encoder

from app.repository.event_repo import (
    STAFF_ROLES,
    EventViewer,
    assert_event_access,
    build_event_viewer,
    can_view_event,
    create_event,
    delete_event,
    event_owner_tenant_id,
    event_tenant_clause,
    get_event_by_id,
    get_events,
    is_platform_super_admin,
    resolve_caller_tenant_id,
    update_event,
    viewer_owns_event,
)
from app.repository.query_utils import build_pagination_meta
from app.services import event_holds, event_speakers, review_audit
from app.services.review_common import ListOptions, apply_list_options, not_deleted, rating_distribution, shown_reason, status_label
from app.schemas.event_schema import (
    EventDetailResponse,
    EventListItemResponse,
    EventPaginatedResponse,
    EventResponse,
)
from app.services.response_mappers import map_event_detail, map_event_list_item, map_event_write
from app.utils.event_meeting_links import is_masked_link
from app.utils.event_accommodation import (
    AccommodationConfigError,
    accommodation_for_new_event,
    plan_accommodation_update,
)
from app.utils.event_meals import MealConfigError, meals_for_new_event, plan_meals_update
from app.utils.event_currency import EventCurrencyConfigError, normalize_child_currencies, normalize_event_currency
from app.utils.event_modules import (
    EventModuleConfigError,
    is_paid_event,
    legacy_modules,
    modules_for_new_event,
    plan_config_update,
    resolve_event_modules,
    validate_module_overrides,
)


def _raw_service_options(event, field: str) -> list:
    """Read raw configured options without changing legacy JSON."""
    configuration = getattr(event, field, None)
    options = configuration.get("options") if isinstance(configuration, dict) else None
    return options if isinstance(options, list) else []


def _validate_complete_currency_configuration(event, update_data, event_currency: str) -> None:
    """Validate the complete post-update configuration before any persistence.

    Values supplied in this update win; otherwise the existing stored values are
    checked.  This makes changing Event.currency atomic and never rewrites child
    currencies behind an organiser's back.
    """
    tickets = update_data.ticket_types if getattr(update_data, "ticket_types", None) is not None else (event.ticket_types or [])
    meals = update_data.meals.option_dicts() if getattr(update_data, "meals", None) is not None else _raw_service_options(event, "meals")
    accommodation = (
        update_data.accommodation.option_dicts()
        if getattr(update_data, "accommodation", None) is not None
        else _raw_service_options(event, "accommodation")
    )
    normalize_child_currencies(tickets, event_currency, "Ticket")
    normalize_child_currencies(meals, event_currency, "Meal")
    normalize_child_currencies(accommodation, event_currency, "Accommodation")


def _validate_references(db: Session, enterprise_id: UUID | None, location_id: UUID | None, current_user: dict | None = None, access_token: str | None = None,
                         supplied_tenant_id=None, known_tenant: str | None = None):
    from app.core.tenant_scope import enforce_single_tenant

    if not enterprise_id:
        enforce_single_tenant(db, current_user, enterprise=None, location_id=location_id, supplied_tenant_id=supplied_tenant_id, access_token=access_token,
                              known_tenant=known_tenant)
        # Tenant-owned event — validate location_id independently if supplied (non-breaking, previously skipped)
        if location_id:
            location = (
                db.query(EnterpriseLocation)
                .filter(
                    EnterpriseLocation.id == location_id,
                    EnterpriseLocation.is_deleted.is_(False),
                )
                .first()
            )
            if not location:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Location not found")
        return
    enterprise = (
        db.query(Enterprise)
        .filter(Enterprise.id == enterprise_id, Enterprise.is_deleted.is_(False))
        .first()
    )
    if not enterprise:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Enterprise not found")
    # Tenant ownership: an Enterprise Admin / Provider is single-tenant, judged on the tenant the SERVER derives, never a body field (an admin used to skip this)
    enforce_single_tenant(db, current_user, enterprise=enterprise, location_id=location_id, supplied_tenant_id=supplied_tenant_id, access_token=access_token,
                          known_tenant=known_tenant)
    # Must be under approved business/profile
    if enterprise.status in ("draft", "pending", "inactive"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Enterprise not approved (status={enterprise.status}). Events can only be created under an approved business/profile.",
        )

    if location_id:
        location = (
            db.query(EnterpriseLocation)
            .filter(
                EnterpriseLocation.id == location_id,
                EnterpriseLocation.enterprise_id == enterprise_id,
                EnterpriseLocation.is_deleted.is_(False),
            )
            .first()
        )
        if not location:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Location not found for this enterprise"
            )


def _auto_meeting_link(delivery_mode: str | None, provider: str | None, existing: str | None) -> str | None:
    if existing:
        return existing
    from app.services.meeting_service import placeholders_allowed
    if not placeholders_allowed(provider):
        return existing         # a real provider is set up: the link is created by the meeting service, never invented
    if delivery_mode in ("online", "hybrid") and provider:
        import uuid as _u, random, string
        p = (provider or "").lower()
        if p == "zoom":
            return f"https://zoom.us/j/{random.randint(1000000000, 9999999999)}"
        if p == "google_meet":
            code = "".join(random.choices(string.ascii_lowercase, k=3)) + "-" + "".join(random.choices(string.ascii_lowercase, k=4)) + "-" + "".join(random.choices(string.ascii_lowercase, k=3))
            return f"https://meet.google.com/{code}"
        if p == "teams":
            return f"https://teams.microsoft.com/l/meetup-join/{_u.uuid4()}"
        return f"https://meet.example.com/{_u.uuid4()}"
    return existing

def _check_category(db: Session, category: str | None, subcategory: str | None):
    if not category and not subcategory:
        return
    from app.models.event_aux_models import EventCategory
    # If any categories exist, enforce that provided category must match an existing one
    count = db.query(EventCategory).count()
    if count == 0:
        return  # no admin categories yet, allow free-text
    if category:
        cat = db.query(EventCategory).filter(EventCategory.name == category).first()
        if not cat:
            raise HTTPException(status_code=400, detail=f"Category '{category}' not found in admin-managed categories")
    if subcategory and category:
        parent = db.query(EventCategory).filter(EventCategory.name == category).first()
        if parent:
            sub = db.query(EventCategory).filter(EventCategory.name == subcategory, EventCategory.parent_id == parent.id).first()
            if not sub:
                raise HTTPException(status_code=400, detail=f"Subcategory '{subcategory}' not found under '{category}'")

def _actor_id(current_user: dict | None) -> str | None:
    """Audit actor: the authenticated user's id (None for system/unauthenticated callers)."""
    if not current_user:
        return None
    value = current_user.get("id")
    return str(value)[:255] if value else None


def _json_safe(value):
    """Datetimes/UUIDs/Decimals -> JSON-native values so an audit row can never fail to serialize."""
    if value is None:
        return None
    try:
        return jsonable_encoder(value)
    except Exception:
        return str(value)


def _log_audit(
    db: Session,
    event_id: UUID,
    action: str,
    before: dict | None,
    after: dict | None,
    changed_by: str | None = None,
    notes: str | None = None,
    commit: bool = True,
):
    """Record an EventAudit row.

    ``commit=False`` only stages the row in the caller's transaction (it is committed, or
    rolled back, together with the change it describes) — use it for every write path so
    no audit call ever commits a half-finished unit of work. ``commit=True`` is kept for
    the legacy call shape: it commits the audit row on its own and never raises.
    """
    try:
        from app.models.event_aux_models import EventAudit
        audit = EventAudit(
            event_id=event_id,
            action=action,
            before=_json_safe(before),
            after=_json_safe(after),
            changed_by=changed_by,
            notes=notes,
        )
        db.add(audit)
        if commit:
            db.commit()
        return audit
    except Exception:
        logger.warning("Failed to record audit action %s for event %s", action, event_id, exc_info=True)
        if commit:
            try:
                db.rollback()
            except Exception:
                pass
        return None

def _validate_event_config_for_create(event_data) -> None:
    """422 for contradictory *explicit* module overrides on a new event.

    Only what the client asked for is checked. Values that come from an event-type default are a
    starting point, not a request, so a default can never make a create fail. Stored configuration is
    never re-validated this way (validate_event_submission only checks its shape), so a valid stored
    default can never block publishing. Event-Type-specific allowed/required checks happen later, once
    the Event Type has been resolved from the database (see _resolve_event_type_or_422).
    """
    overrides = event_data.modules.overrides() if getattr(event_data, "modules", None) is not None else {}
    if not overrides:
        return
    is_paid = is_paid_event(event_data.pricing_type, event_data.price, event_data._normalize_ticket_types())
    try:
        validate_module_overrides(overrides, delivery_mode=event_data.delivery_mode, is_paid=is_paid)
    except EventModuleConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _event_type_record(row) -> dict:
    """An EventTypeConfig row as the plain dict app.utils.event_modules expects.

    ``registration`` is forced True in all three maps regardless of what is stored: registration is
    mandatory for every Event Type (product rule), and this is the read-side resolution that makes that
    true even for rows seeded before the rule existed (their ``required_modules.registration`` is
    False in the database) — no migration needed, same "resolve on read" pattern as ``legacy_modules``.
    """
    default_modules = dict(row.default_modules)
    allowed_modules = dict(row.allowed_modules)
    required_modules = dict(row.required_modules)
    default_modules["registration"] = True
    allowed_modules["registration"] = True
    required_modules["registration"] = True
    return {
        "key": row.key,
        "default_modules": default_modules,
        "allowed_modules": allowed_modules,
        "required_modules": required_modules,
    }


def _resolve_event_type_or_422(db: Session, key: str | None) -> dict | None:
    """The resolved Event Type record for ``key`` (None = no type: the event stays legacy).

    422 when the key does not name an existing, ACTIVE Event Type — a client can never silently create
    or move an event onto an unknown or deactivated type. This is the only place event_type is checked
    against the database; app.utils.event_modules stays pure and never queries it.
    """
    if key is None:
        return None
    from app.models.event_type_model import EventTypeConfig

    row = db.query(EventTypeConfig).filter(EventTypeConfig.key == key).first()
    if row is None or not row.active:
        raise HTTPException(status_code=422, detail=f"Unknown or inactive event type: {key}")
    return _event_type_record(row)


def _plan_event_config_update(db: Session, event, update_data) -> dict:
    """The event_type / modules columns an update changes (empty when it does not touch configuration).

    Partial-update semantics: null/omitted = no change, so an unrelated update — or a client echoing
    back only what it read — never resets the configuration. See plan_config_update for the rules.
    """
    new_type = getattr(update_data, "event_type", None)
    modules_in = getattr(update_data, "modules", None)
    overrides = modules_in.overrides() if modules_in is not None else {}
    if new_type is None and not overrides:
        return {}
    fields = update_data.model_fields_set
    delivery_mode = update_data.delivery_mode if getattr(update_data, "delivery_mode", None) is not None else event.delivery_mode
    pricing_type = update_data.pricing_type if getattr(update_data, "pricing_type", None) is not None else event.pricing_type
    price = update_data.price if "price" in fields else event.price
    ticket_types = update_data.ticket_types if getattr(update_data, "ticket_types", None) is not None else event.ticket_types
    new_type_record = None
    if new_type is not None and new_type != getattr(event, "event_type", None):
        new_type_record = _resolve_event_type_or_422(db, new_type)
    try:
        return plan_config_update(
            event, new_type, overrides,
            delivery_mode=delivery_mode, is_paid=is_paid_event(pricing_type, price, ticket_types),
            new_event_type_record=new_type_record,
        )
    except EventModuleConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _meals_enabled_flag_matches(meals_in, enabled: bool) -> None:
    """``meals.enabled`` is a mirror of modules.meals, never a second switch: when sent it must agree."""
    if meals_in.enabled is not None and meals_in.enabled != enabled:
        raise HTTPException(
            status_code=422,
            detail=f"meals.enabled ({str(meals_in.enabled).lower()}) conflicts with modules.meals ({str(enabled).lower()}). "
                   "Meals are switched on or off with modules.meals only.",
        )


def _may_get_default_ticket(db: Session, price, currency, ticket_types, form_version_id) -> bool:
    """Base Price is purchasable (positive, valid currency) AND enabled in the Event's form.

    Configured Ticket Types do not matter: Base Price and Regular/VIP tickets are independent options.
    """
    from app.services.event_form_config_service import core_field_enabled
    from app.utils.event_default_ticket import base_price_is_purchasable

    return base_price_is_purchasable(price, currency, ticket_types) and core_field_enabled(db, form_version_id, "price")


def enable_default_ticket_type(db: Session, event) -> bool:
    """Explicit opt-in for an existing Event: give it a default ticket id if it is eligible and has none.

    Never runs automatically. Returns True when an id was assigned. An existing id is never replaced.
    """
    if event.default_ticket_type_id is not None:
        return False
    if not _may_get_default_ticket(db, event.price, event.currency, event.ticket_types, event.form_configuration_version_id):
        return False
    event.default_ticket_type_id = _uuid.uuid4()
    db.commit()
    return True


def _meals_for_new_event(event_data, modules, event_currency: str) -> dict | None:
    """The ``meals`` value for a new event (None = nothing configured); 422 when meals are off or the options are invalid."""
    meals_in = getattr(event_data, "meals", None)
    if meals_in is None:
        return None
    enabled = bool((modules if isinstance(modules, dict) else legacy_modules(event_data)).get("meals"))
    _meals_enabled_flag_matches(meals_in, enabled)
    try:
        options = normalize_child_currencies(meals_in.option_dicts(), event_currency, "Meal")
        return meals_for_new_event(options, enabled=enabled)
    except (MealConfigError, EventCurrencyConfigError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _plan_event_meals_update(event, update_data, config_changes: dict, event_currency: str | None) -> dict:
    """The ``meals`` column an update changes (empty when it does not touch meals).

    null/omitted = no change, so an unrelated update — or one that only changes modules — keeps the meal options and
    their ids. Meals are judged against the modules AS THEY WILL BE after this same update.
    """
    meals_in = getattr(update_data, "meals", None)
    if meals_in is None:
        return {}
    modules_after = config_changes["modules"] if isinstance(config_changes.get("modules"), dict) else resolve_event_modules(event)
    enabled_after = bool(modules_after.get("meals"))
    _meals_enabled_flag_matches(meals_in, enabled_after)
    if meals_in.option_dicts() is None:
        return {}                                     # `options` omitted / null = no change (an empty list, by contrast, retires every option)
    try:
        options = normalize_child_currencies(meals_in.option_dicts(), event_currency, "Meal")
        stored = plan_meals_update(event, options, enabled_after=enabled_after)
    except (MealConfigError, EventCurrencyConfigError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {} if stored is None else {"meals": stored}


def _accommodation_enabled_flag_matches(accommodation_in, enabled: bool) -> None:
    """``accommodation.enabled`` is a mirror of modules.accommodation, never a second switch: when sent it must agree."""
    if accommodation_in.enabled is not None and accommodation_in.enabled != enabled:
        raise HTTPException(
            status_code=422,
            detail=f"accommodation.enabled ({str(accommodation_in.enabled).lower()}) conflicts with modules.accommodation "
                   f"({str(enabled).lower()}). Accommodation is switched on or off with modules.accommodation only.",
        )


def _accommodation_for_new_event(event_data, modules, event_currency: str) -> dict | None:
    """The ``accommodation`` value for a new event (None = nothing configured); 422 when accommodation is off or the
    options are invalid."""
    accommodation_in = getattr(event_data, "accommodation", None)
    if accommodation_in is None:
        return None
    enabled = bool((modules if isinstance(modules, dict) else legacy_modules(event_data)).get("accommodation"))
    _accommodation_enabled_flag_matches(accommodation_in, enabled)
    try:
        options = normalize_child_currencies(accommodation_in.option_dicts(), event_currency, "Accommodation")
        return accommodation_for_new_event(options, enabled=enabled)
    except (AccommodationConfigError, EventCurrencyConfigError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _plan_event_accommodation_update(event, update_data, config_changes: dict, event_currency: str | None) -> dict:
    """The ``accommodation`` column an update changes (empty when it does not touch accommodation).

    null/omitted = no change, so an unrelated update — or one that only changes modules — keeps the options and their
    ids. Accommodation is judged against the modules AS THEY WILL BE after this same update.
    """
    accommodation_in = getattr(update_data, "accommodation", None)
    if accommodation_in is None:
        return {}
    modules_after = config_changes["modules"] if isinstance(config_changes.get("modules"), dict) else resolve_event_modules(event)
    enabled_after = bool(modules_after.get("accommodation"))
    _accommodation_enabled_flag_matches(accommodation_in, enabled_after)
    if accommodation_in.option_dicts() is None:
        return {}                                     # `options` omitted / null = no change (an empty list, by contrast, retires every option)
    try:
        options = normalize_child_currencies(accommodation_in.option_dicts(), event_currency, "Accommodation")
        stored = plan_accommodation_update(event, options, enabled_after=enabled_after)
    except (AccommodationConfigError, EventCurrencyConfigError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {} if stored is None else {"accommodation": stored}


def _validate_event_media_for_create(db: Session, payload: dict) -> None:
    """Primary image / gallery / videos / documents: verify uploaded-file URLs belong to the owning tenant
    and fit their field, cap counts, and store the canonical https form. Runs on the final payload, once the
    owning tenant/enterprise are known (the form-configuration step can supply them)."""
    from app.models.enterprise_model import Enterprise
    from app.services import event_media_service as media

    values = {f: payload.get(f) for f in media.FIELDS if payload.get(f) not in (None, "", [])}
    if not values:
        return
    tenant_id = payload.get("tenant_id")
    if tenant_id is None and payload.get("enterprise_id"):
        enterprise = db.query(Enterprise).filter(Enterprise.id == payload["enterprise_id"]).first()
        tenant_id = getattr(enterprise, "tenant_id", None)
    try:
        tenant_id = UUID(str(tenant_id)) if tenant_id else None
    except (ValueError, TypeError):
        tenant_id = None
    normalized, _ = media.normalize_event_media(db, tenant_id, values)
    payload.update(normalized)


def _validate_event_media_for_update(db: Session, event, update_data) -> set:
    """Same checks for the media fields an update actually sends. Returns the asset ids the Event used before."""
    from app.repository.event_repo import event_owner_tenant_id
    from app.services import event_media_service as media

    before = media.referenced_asset_ids(event)
    sent = getattr(update_data, "model_fields_set", set())
    values = {f: getattr(update_data, f, None) for f in media.FIELDS if f in sent}
    if not values:
        return before
    owner = event_owner_tenant_id(event)
    try:
        tenant_id = UUID(str(owner)) if owner else None
    except (ValueError, TypeError):
        tenant_id = None
    normalized, _ = media.normalize_event_media(db, tenant_id, values)
    for field, value in normalized.items():
        setattr(update_data, field, value)
    return before


def _sync_event_media_quietly(db: Session, event, before: set) -> None:
    """Mark uploads attached / released after a successful save. The Event is already saved; a failure
    here is harmless because cleanup only deletes files no Event references."""
    try:
        from app.services import event_media_service as media

        media.sync_event_media(db, event, before)
    except Exception:
        db.rollback()


def create_event_service(db: Session, event_data, current_user: dict | None = None, access_token: str | None = None):
    from app.services.event_form_config_service import apply_form_configuration_to_event_data

    # the tenant check comes first: nothing of another business is touched before it. Then an Event without an enterprise is saved under the caller's own business
    from app.core.tenant_scope import enforce_single_tenant
    own_tenant = enforce_single_tenant(db, current_user, enterprise=None, supplied_tenant_id=getattr(event_data, "tenant_id", None), access_token=access_token)
    _validate_references(db, event_data.enterprise_id, event_data.location_id, current_user, access_token, getattr(event_data, "tenant_id", None), known_tenant=own_tenant)
    if own_tenant:                                       # a tenant_id in the body is ignored: the event is the caller's own
        from uuid import UUID as _U
        event_data.tenant_id = _U(own_tenant)
    form_meta = apply_form_configuration_to_event_data(db, event_data, current_user or {})
    from app.services import currency_service
    currency_service.apply_listing_currency(db, event_data, creating=True)
    from app.services import tax_config as _tax_config
    _tax_config.apply_tax_class(db, event_data)
    # Resolve enterprise_id from authenticated tenant if not provided
    if not event_data.enterprise_id and current_user:
        tenant_id = own_tenant or current_user.get("tenant_id") or current_user.get("tenant_id_claim")
        if tenant_id:
            try:
                from app.models.enterprise_model import Enterprise
                ent = db.query(Enterprise).filter(Enterprise.tenant_id == tenant_id).first()
                if ent:
                    event_data.enterprise_id = ent.id
            except Exception:
                pass
    # Soft fallback: coerce status to draft if not allowed on create
    allowed_create_status = ("draft", "pending_approval")
    if event_data.status not in allowed_create_status:
        event_data.status = "draft"
    _validate_references(db, event_data.enterprise_id, event_data.location_id, current_user, access_token, known_tenant=own_tenant)      # again: the enterprise may have been resolved above
    _check_category(db, getattr(event_data, "category", None), getattr(event_data, "subcategory", None))
    _validate_event_config_for_create(event_data)
    # auto-create meeting link if needed
    if is_masked_link(event_data.meeting_link):
        event_data.meeting_link = None  # the "protected" placeholder is not a URL
    if not event_data.meeting_link:
        event_data.meeting_link = _auto_meeting_link(event_data.delivery_mode, event_data.meeting_provider, None)
    payload = event_data.to_model_data()
    try:
        payload["currency"] = normalize_event_currency(payload.get("currency"), required=True)
        payload["ticket_types"] = normalize_child_currencies(
            payload.get("ticket_types"), payload["currency"], "Ticket"
        )
    except EventCurrencyConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    event_type_record = _resolve_event_type_or_422(db, payload.get("event_type"))
    is_paid = is_paid_event(event_data.pricing_type, event_data.price, event_data._normalize_ticket_types())
    try:
        payload["modules"] = modules_for_new_event(
            event_data.modules.overrides() if event_data.modules else None, event_data, event_type_record, is_paid=is_paid
        )
    except EventModuleConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    payload["meals"] = _meals_for_new_event(event_data, payload.get("modules"), payload["currency"])
    payload["accommodation"] = _accommodation_for_new_event(event_data, payload.get("modules"), payload["currency"])
    payload.update(form_meta)
    if _may_get_default_ticket(
        db, payload.get("price"), payload.get("currency"), payload.get("ticket_types"),
        payload.get("form_configuration_version_id"),
    ):
        payload["default_ticket_type_id"] = _uuid.uuid4()
    _validate_event_media_for_create(db, payload)
    speaker_tenant = payload.get("tenant_id")
    if not speaker_tenant and payload.get("enterprise_id"):
        from app.models.enterprise_model import Enterprise as Business
        owner = db.query(Business).filter(Business.id == payload["enterprise_id"]).first()
        speaker_tenant = owner.tenant_id if owner else None
    payload["sessions"] = event_speakers.prepare_list(payload.get("sessions"), [], tenant_id=speaker_tenant, access_token=access_token)
    from app.models.event_model import Event
    created = Event(**payload)
    db.add(created)
    db.flush()  # assigns created.id for the audit row
    audit = _log_audit(db, created.id, "create", None, {"title": created.title, "status": created.status, "form_configuration_version_id": str(created.form_configuration_version_id) if created.form_configuration_version_id else None, "event_type": created.event_type, "modules": created.modules, "meals": created.meals, "accommodation": created.accommodation}, changed_by=_actor_id(current_user), commit=False)
    db.commit()
    db.refresh(created)
    if created.status == "pending_approval":
        try:
            from app.services.event_notification_service import notify_event_approval_workflow
            notify_event_approval_workflow(
                db,
                created,
                previous_status="draft",
                transition_id=getattr(audit, "id", None),
                access_token=access_token,
            )
        except Exception:
            logger.exception("event_submitted notification failed for event %s", created.id)
    _sync_event_media_quietly(db, created, set())
    return EventResponse.model_validate(map_event_write(created))


def get_events_service(
    db: Session,
    *,
    search: str | None = None,
    category: str | None = None,
    tenant_id: UUID | None = None,
    enterprise_id: UUID | None = None,
    location_id: UUID | None = None,
    status_filter: str | None = None,
    delivery_mode: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    min_price: str | None = None,
    max_price: str | None = None,
    page: int = 1,
    page_size: int = 20,
    viewer: EventViewer | None = None,
    include_registration: bool = True,
) -> EventPaginatedResponse:
    # No viewer == anonymous public reader (published events only). Callers that legitimately
    # widen the view (staff of the owning tenant, Platform Super Admin) pass an explicit viewer.
    viewer = viewer or EventViewer()
    items, total = get_events(
        db,
        viewer=viewer,
        search=search,
        category=category,
        tenant_id=tenant_id,
        enterprise_id=enterprise_id,
        location_id=location_id,
        status=status_filter,
        delivery_mode=delivery_mode,
        date_from=date_from,
        date_to=date_to,
        min_price=min_price,
        max_price=max_price,
        page=page,
        page_size=page_size,
    )
    # Management listings (admin queues) pass include_registration=False: the flag is about the caller as an attendee.
    registered = _registered_event_ids(db, (viewer.user or {}).get("email"), [e.id for e in items]) if include_registration else set()
    from app.services.event_wishlist_service import wishlisted_ids
    saved = wishlisted_ids(db, viewer.user, [e.id for e in items]) if include_registration else set()
    stats = _approved_review_stats(db, [e.id for e in items])
    return EventPaginatedResponse(
        items=[
            EventListItemResponse.model_validate(
                {
                    **_redact_event_data(map_event_list_item(e, db), e, viewer),
                    "registration_status": e.id in registered,
                    "is_wishlisted": e.id in saved,
                    "approved_reviews": stats.get(e.id, (None, 0))[1],
                    "average_rating": stats.get(e.id, (None, 0))[0],
                }
            )
            for e in items
        ],
        pagination=build_pagination_meta(total, page, page_size),
    )


def _approved_review_stats(db: Session, event_ids: list) -> dict:
    """{event id: (average rating or None, number of approved reviews)} for a page of events, in one query. Only approved
    reviews count; an event with none is simply missing from the result."""
    if not event_ids:
        return {}
    from app.models.event_aux_models import EventFeedback

    by_event: dict = {}
    for event_id, rating in db.query(EventFeedback.event_id, EventFeedback.rating).filter(
        EventFeedback.event_id.in_(event_ids), EventFeedback.is_review.is_(True), EventFeedback.moderation_status == "approved"
    ).all():
        value = _review_rating(rating)
        if value is not None:
            by_event.setdefault(event_id, []).append(value)
    return {event_id: (_average_rating(ratings), len(ratings)) for event_id, ratings in by_event.items()}


def _registered_event_ids(db: Session, email: str | None, event_ids: list) -> set:
    """Ids (of `event_ids`) the caller holds a live registration for, in one query. Same rule as the event
    detail's `is_registered`: confirmed or attended; cancelled / no_show / never registered do not count."""
    if not email or not event_ids:
        return set()
    from app.models.event_aux_models import EventRegistration
    rows = db.execute(
        sa.select(EventRegistration.event_id).where(
            EventRegistration.event_id.in_(event_ids),
            EventRegistration.participant_email == email,
            EventRegistration.status.in_(("confirmed", "attended")),
        ).distinct()
    )
    return {r[0] for r in rows}


# Internal review/workflow fields: only the owning tenant (or the platform) may read them.
_OWNER_ONLY_EVENT_FIELDS = ("last_admin_notes", "requires_reapproval")
# Organiser contact details are not published to the public. Any authenticated staff member keeps
# them: an owner whose tenant cannot be resolved at that instant must not be handed null and then
# save it back over the stored value through the edit form (EventUpdate accepts organiser_contact).
_STAFF_ONLY_EVENT_FIELDS = ("organiser_contact",)


def _redact_event_data(data: dict, event, viewer: EventViewer) -> dict:
    """Blank non-public fields for readers who may not see them (response shape is unchanged)."""
    if viewer_owns_event(event, viewer):
        return data
    hidden = list(_OWNER_ONLY_EVENT_FIELDS)
    if viewer.role not in (*STAFF_ROLES, "super_admin"):
        hidden.extend(_STAFF_ONLY_EVENT_FIELDS)
    redacted = {**data, **{field: None for field in hidden if field in data}}
    if redacted.get("sessions"):
        redacted["sessions"] = event_speakers.without_links(redacted["sessions"])
    return redacted


def get_event_service(
    db: Session, event_id: UUID, viewer: EventViewer | None = None,
    access_token: str | None = None, current_user: dict | None = None,
) -> EventDetailResponse:
    viewer = viewer or EventViewer()
    event = get_event_by_id(db, event_id)
    # 404 (not 403) for events the reader may not see, so hidden events are indistinguishable from absent ones.
    if not event or not can_view_event(db, event, viewer, access_token=access_token):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    event_holds.expire_stale(db, event_id)          # so seats of unpaid checkouts that ran out do not read as taken
    detail = apply_event_inventory(db, event, map_event_detail(event))
    email = (current_user or {}).get("email")
    registration = None
    if email:
        from app.models.event_aux_models import EventRegistration
        registration = db.query(EventRegistration).filter(
            EventRegistration.event_id == event_id,
            EventRegistration.participant_email == email,
        ).order_by(EventRegistration.created_at.desc()).first()
    detail["registration_status"] = registration.status if registration else None
    detail["is_registered"] = bool(registration) and registration.status in ("confirmed", "attended")
    from app.services.event_wishlist_service import wishlisted_ids
    detail["is_wishlisted"] = event_id in wishlisted_ids(db, current_user, [event_id])
    return EventDetailResponse.model_validate(_redact_event_data(detail, event, viewer))


def _normalize_update_datetimes_to_event_zone(event, update_data) -> None:
    """Convert any offset-bearing timestamp in an update to event-local wall-clock, once, before it is stored.

    Uses the zone the Event will have AFTER this update (a time_zone sent in the same request wins, else the stored
    one). Naive values are already event-local and untouched. Stored timestamps are never rewritten: changing only
    time_zone keeps the existing wall-clock values (they are re-read in the new zone), as documented in
    docs/event-timezone-contract.md.
    """
    from types import SimpleNamespace
    from app.utils.event_utils import EVENT_DATETIME_FIELDS, get_event_timezone, to_event_local_naive

    tz = get_event_timezone(SimpleNamespace(time_zone=getattr(update_data, "time_zone", None) or event.time_zone))
    for name in EVENT_DATETIME_FIELDS:
        if name in update_data.model_fields_set:
            setattr(update_data, name, to_event_local_naive(getattr(update_data, name), tz))


def update_event_service(db: Session, event_id: UUID, update_data, current_user: dict = None, access_token: str | None = None):
    event = get_event_by_id(db, event_id, include_deleted=True)
    if not event or event.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    # Block status change via PUT — must use PATCH /status with proper guards
    if getattr(update_data, "status", None) is not None:
        raise HTTPException(status_code=400, detail="Status cannot be changed via PUT. Use PATCH /{event_id}/status.")
    from app.services import currency_service
    currency_service.apply_listing_currency(db, update_data, creating=False)
    from app.services import tax_config as _tax_config
    _tax_config.apply_tax_class(db, update_data)

    fields = update_data.model_fields_set
    _normalize_update_datetimes_to_event_zone(event, update_data)
    currency_changed = "currency" in fields
    configuration_changed = currency_changed or any(
        getattr(update_data, field, None) is not None for field in ("ticket_types", "meals", "accommodation")
    )
    try:
        event_currency = normalize_event_currency(
            update_data.currency if currency_changed else getattr(event, "currency", None),
            required=configuration_changed,
        )
        if configuration_changed:
            _validate_complete_currency_configuration(event, update_data, event_currency)
            # Canonicalise only the Event code used by the edited configuration;
            # child JSON is never rewritten merely because the Event code changed.
            update_data.currency = event_currency
        if getattr(update_data, "ticket_types", None) is not None:
            update_data.ticket_types = normalize_child_currencies(
                update_data.ticket_types, event_currency, "Ticket"
            )
    except EventCurrencyConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    location_id = update_data.location_id if update_data.location_id is not None else event.location_id
    _validate_references(db, event.enterprise_id, location_id, None)     # an edit keeps the event's own enterprise (ownership was checked at the route): only the location is checked
    # category validation if provided
    if getattr(update_data, "category", None) is not None or getattr(update_data, "subcategory", None) is not None:
        _check_category(db, getattr(update_data, "category", None) or event.category, getattr(update_data, "subcategory", None))

    # auto-create meeting link on update if delivery_mode/provider changed and link missing
    cur_mode = update_data.delivery_mode if getattr(update_data, "delivery_mode", None) is not None else event.delivery_mode
    cur_provider = update_data.meeting_provider if getattr(update_data, "meeting_provider", None) is not None else event.meeting_provider
    cur_link = update_data.meeting_link if getattr(update_data, "meeting_link", None) is not None else event.meeting_link
    if not cur_link and cur_mode in ("online", "hybrid") and cur_provider:
        auto = _auto_meeting_link(cur_mode, cur_provider, None)
        if hasattr(update_data, "meeting_link"):
            try:
                update_data.meeting_link = auto
            except Exception:
                pass

    # Configuration (event_type / modules) is planned against the CURRENT event before anything is mutated.
    # It is deliberately kept out of old_vals below: that dict also drives schedule-change notifications.
    config_changes = _plan_event_config_update(db, event, update_data)
    config_changes.update(_plan_event_meals_update(event, update_data, config_changes, event_currency))
    config_changes.update(_plan_event_accommodation_update(event, update_data, config_changes, event_currency))
    old_config = {key: getattr(event, key) for key in config_changes}

    # capture old values for schedule change detection and audit
    old_vals = {k: getattr(event, k) for k in ["start_date","end_date","venue","meeting_link","time_zone","duration_type","category","subcategory","title","status"] if hasattr(event, k)}
    from app.services.event_form_config_service import apply_form_configuration_to_event_update, validate_form_required_core_fields
    from app.models.event_form_config_model import EventFormConfigurationVersion
    from app.services.event_form_config_service import normalize_sections

    extra = apply_form_configuration_to_event_update(db, event, update_data, current_user or {})
    if event.status != "draft" and extra is None and any(getattr(update_data, f, None) is not None for f in ("title", "description", "category", "start_date", "end_date")):
        version_id = event.form_configuration_version_id
        if version_id:
            version = db.query(EventFormConfigurationVersion).filter(EventFormConfigurationVersion.id == version_id).first()
            if version:
                from types import SimpleNamespace
                merged = {c.key: getattr(event, c.key) for c in event.__table__.columns}
                merged.update(update_data.model_dump(exclude_unset=True))
                validate_form_required_core_fields(SimpleNamespace(model_dump=lambda: merged), normalize_sections(version.sections or [], assign_ids=False))

    target_status = getattr(update_data, "status", None) or event.status
    if target_status in ("pending_approval", "approved", "published"):
        from app.services.event_template_mapping import validate_event_submission
        changes = update_data.to_model_data() if hasattr(update_data, "to_model_data") else update_data.model_dump(exclude_unset=True)
        validate_event_submission(db, event, {**changes, **(extra or {})})
    media_before = _validate_event_media_for_update(db, event, update_data)
    if getattr(update_data, "sessions", None) is not None:
        update_data.sessions = event_speakers.prepare_list(
            update_data.sessions, event.sessions, tenant_id=event_owner_tenant_id(event), access_token=access_token)
    from app.utils.event_default_ticket import base_price_is_purchasable
    was_purchasable = base_price_is_purchasable(event.price, event.currency)
    updated = update_event(db, event, update_data, commit=False)
    if extra:
        for key, val in extra.items():
            setattr(updated, key, val)
    for key, val in config_changes.items():
        setattr(updated, key, val)  # a new dict for modules, so the JSONB change is always detected
    # An id is only ever assigned when THIS update makes the Event eligible (e.g. a draft gets its Base Price);
    # an Event that already was eligible is never silently enabled, and an existing id is never replaced.
    if updated.default_ticket_type_id is None and not was_purchasable and _may_get_default_ticket(
        db, updated.price, updated.currency, updated.ticket_types, updated.form_configuration_version_id
    ):
        updated.default_ticket_type_id = _uuid.uuid4()
    _log_audit(
        db, event.id, "update",
        {**old_vals, **old_config},
        {**{k: getattr(updated, k) for k in old_vals.keys()}, **{k: getattr(updated, k) for k in config_changes}},
        changed_by=_actor_id(current_user), commit=False,
    )
    db.commit()
    db.refresh(updated)
    _sync_event_media_quietly(db, updated, media_before)
    # detect changes
    changes = {}
    for k, old in old_vals.items():
        new = getattr(updated, k, None)
        if old != new:
            changes[k] = f"{old} -> {new}"
    if changes:
        try:
            from app.services.notification_triggers import notify_schedule_change
            notify_schedule_change(db, updated, changes)
        except Exception:
            pass
    from app.services.meeting_service import on_event_updated
    on_event_updated(db, updated, set(changes))
    from app.services import scheduling_sync
    scheduling_sync.event_changed(updated.id)     # schedule / venue change: the business calendar and the attendees' invitations are updated
    return EventResponse.model_validate(map_event_write(updated))


def delete_event_service(db: Session, event_id: UUID, current_user: dict = None):
    event = get_event_by_id(db, event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    _log_audit(db, event.id, "delete", {"status": event.status}, {"is_deleted": True}, changed_by=_actor_id(current_user), commit=False)
    from app.services.meeting_service import on_event_deleted
    on_event_deleted(db, event)            # deletes the generated meeting at the provider; a pasted link is left alone
    result = delete_event(db, event)
    from app.services import scheduling_sync
    scheduling_sync.event_changed(event.id)       # removed from the business calendar; attendees get a cancellation
    return result


def duplicate_event_service(db: Session, event_id: UUID, current_user: dict = None):
    import copy
    import uuid

    event = get_event_by_id(db, event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    # Clone fields, reset id/status
    payload = {c.key: getattr(event, c.key) for c in event.__table__.columns if c.key not in ("id", "created_at", "updated_at")}
    payload["status"] = "draft"
    payload["is_deleted"] = False
    from app.services.meeting_service import is_generated_link
    if is_generated_link(db, event):
        payload["meeting_link"] = None     # the copy must not share the original's generated meeting
    # The clone is a different Event: it gets its own default ticket id (only if the source offered one).
    had_default = payload.pop("default_ticket_type_id", None) is not None
    if had_default and _may_get_default_ticket(
        db, payload.get("price"), payload.get("currency"), payload.get("ticket_types"),
        payload.get("form_configuration_version_id"),
    ):
        payload["default_ticket_type_id"] = _uuid.uuid4()
    # Deep copy sessions and regenerate ids so cloned event sessions are independent and addressable
    if payload.get("sessions"):
        cloned_sessions = copy.deepcopy(payload["sessions"])
        for s in cloned_sessions:
            s["id"] = str(uuid.uuid4())
            # normalize session_date to string if it's date object
            sd = s.get("session_date")
            if hasattr(sd, "isoformat"):
                s["session_date"] = sd.isoformat()
        payload["sessions"] = cloned_sessions

    from app.models.event_model import Event

    clone = Event(**payload)
    db.add(clone)
    db.commit()
    db.refresh(clone)
    return EventResponse.model_validate(map_event_write(clone))


def update_event_status_service(db: Session, event_id: UUID, new_status: str, current_user: dict = None, notes: str | None = None, access_token: str | None = None):
    event = get_event_by_id(db, event_id, include_deleted=True)
    if not event or event.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    # 1) Provider cannot cancel — only Enterprise Admin may cancel
    if new_status == "cancelled" and current_user and current_user.get("role") == "provider":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Enterprise Admin can cancel events. Provider is assigned host only.",
        )

    # Lifecycle as per spec: pending_approval -> approved -> draft -> published -> completed -> archived
    # Added: needs_revision (super admin asks for changes), rejected (super admin rejects)
    VALID_TRANSITIONS = {
        "pending_approval": ["approved", "rejected", "needs_revision", "cancelled"],
        "approved": ["draft", "published", "cancelled", "archived"],
        "draft": ["published", "pending_approval", "cancelled", "archived"],
        "published": ["completed", "cancelled", "suspended", "approved", "archived"],
        "completed": ["archived"],
        "suspended": ["published", "cancelled", "archived"],
        "cancelled": ["draft", "archived"],
        "archived": [],
        "active": ["cancelled", "completed", "inactive"],
        "inactive": ["active", "cancelled"],
        "needs_revision": ["pending_approval", "cancelled"],  # enterprise edits and resubmits
        "rejected": ["draft", "cancelled"],  # enterprise can revise and resubmit via draft -> pending_approval
    }

    current_status = event.status
    allowed_next = VALID_TRANSITIONS.get(current_status, [])

    if new_status not in allowed_next:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot transition from '{current_status}' to '{new_status}'. Allowed: {allowed_next}"
        )

    # 2) Restored cancelled Event must be re-approved: cancelled→draft sets requires_reapproval,
    # then draft→published is blocked until pending_approval→approved clears it
    if event.requires_reapproval and current_status == "draft" and new_status == "published":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Event was previously cancelled and restored. Must go through draft → pending_approval → approved before publishing. Submit for approval first.",
        )

    if new_status in ("pending_approval", "approved", "published"):
        from app.services.event_template_mapping import validate_event_submission
        validate_event_submission(db, event)

    # Set requires_reapproval when restoring cancelled → draft
    if event.status == "cancelled" and new_status == "draft":
        event.requires_reapproval = True

    # Clear requires_reapproval when Enterprise Admin approves (pending_approval → approved) — admin == Enterprise Admin (no Super Admin)
    if event.requires_reapproval and current_status == "pending_approval" and new_status == "approved":
        event.requires_reapproval = False

    # Store admin notes on event when rejecting or requesting changes
    if new_status in ("rejected", "needs_revision") and notes:
        event.last_admin_notes = notes

    previous = event.status
    event.status = new_status
    audit = _log_audit(db, event.id, "status_change", {"status": previous}, {"status": new_status}, changed_by=_actor_id(current_user), notes=notes, commit=False)
    db.commit()
    db.refresh(event)
    if new_status in ("pending_approval", "approved", "rejected", "needs_revision"):
        try:
            from app.services.event_notification_service import notify_event_approval_workflow
            notify_event_approval_workflow(
                db,
                event,
                previous_status=previous,
                reason=notes,
                transition_id=getattr(audit, "id", None),
                access_token=access_token,
            )
        except Exception:
            logger.exception(
                "event workflow notification failed for event %s type=%s",
                event.id,
                new_status,
            )
    if new_status == "cancelled":
        try:
            from app.services.notification_triggers import notify_event_cancelled
            notify_event_cancelled(db, event, previous, reason=notes)
        except Exception:
            pass
        try:   # after the attendees were told: cancel their registrations, release holds, refund paid orders
            cancel_all_registrations(db, event, reason=notes, actor=_actor_id(current_user))
        except Exception:
            logger.exception("cancelling the registrations of event %s failed", event.id)
    from app.services.meeting_service import on_event_status
    on_event_status(db, event, previous, new_status)
    from app.services import scheduling_sync
    scheduling_sync.event_changed(event.id)       # published: written to the calendar; cancelled: removed and the attendees get a cancellation
    return EventResponse.model_validate(map_event_write(event))


# ---- auxiliary ----

def _get_event_or_404(db: Session, event_id: UUID):
    from app.repository.event_repo import get_event_by_id

    event = get_event_by_id(db, event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return event


# ---- Seat accounting / payment / authorization helpers ----

_ACTIVE_REGISTRATION_STATUSES = ["confirmed", "attended"]


def _to_float(value) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def _to_int(value, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _event_is_paid(event) -> bool:
    """A paid event is priced by ``pricing_type``, a top-level ``price`` or any priced ticket type.

    Checking all three matters: events priced only through ``ticket_types`` (or legacy rows whose
    ``pricing_type`` defaulted to "free") must not be treated as free.
    """
    if str(getattr(event, "pricing_type", "") or "").lower() == "paid":
        return True
    if _to_float(getattr(event, "price", None)) > 0:
        return True
    for ticket in getattr(event, "ticket_types", None) or []:
        if isinstance(ticket, dict) and _to_float(ticket.get("price")) > 0:
            return True
    return False


def _orders_taking_seats(db: Session, conditions: list) -> list:
    """The orders matching `conditions` whose seats count: confirmed ones, and pending ones still holding a seat for payment."""
    from app.models.event_aux_models import EventOrder

    return [order for order in db.query(EventOrder).filter(*conditions).all()
            if order.status != "pending" or event_holds.registration_of(db, order, (event_holds.PENDING,)) is not None]


def _seats_taken(db: Session, event_id: UUID, ticket_type_id: str | None = None) -> int:
    """Seats consumed, counting every seat once.

    Each active (confirmed/attended) registration is one seat. A paid checkout creates one order
    AND one registration for the same purchase, so orders are NOT counted on top of registrations
    — only the *extra* seats of a multi-quantity order (an order of N holds N seats but creates a
    single registration) are added.
    """
    from app.models.event_aux_models import EventOrder, EventRegistration

    reg_conditions = [
        EventRegistration.event_id == event_id,
        EventRegistration.status.in_(event_holds.SEAT_STATUSES),
    ]
    order_conditions = [
        EventOrder.event_id == event_id,
        EventOrder.status.in_(("confirmed", "pending")),
        EventOrder.quantity != "1",
    ]
    if ticket_type_id is not None:
        reg_conditions.append(EventRegistration.ticket_type_id == ticket_type_id)
        order_conditions.append(EventOrder.ticket_type_id == ticket_type_id)
    seats = db.query(EventRegistration).filter(*reg_conditions).count()
    for order in _orders_taking_seats(db, order_conditions):
        seats += max(_to_int(order.quantity, 1) - 1, 0)
    return seats


def _seats_taken_grouped(db: Session, event_id: UUID) -> tuple[int, dict[str, int]]:
    """``(event_total, {ticket_type_id: seats})`` in two queries. Grouped twin of ``_seats_taken`` for the read-only detail API: it MUST keep the same
    status filters (parity is asserted in tests/test_event_ticket_inventory.py).

    Registrations without a ticket id (legacy / free sign-ups) count toward the total only. Base-Price (default
    ticket) seats are keyed by the default ticket id like any other, so they count toward the total and are
    simply never looked up by configured tickets.
    """
    from app.models.event_aux_models import EventOrder, EventRegistration

    by_ticket: dict[str, int] = {}
    total = 0
    reg_rows = (
        db.query(EventRegistration.ticket_type_id, sa.func.count(EventRegistration.id))
        .filter(
            EventRegistration.event_id == event_id,
            EventRegistration.status.in_(event_holds.SEAT_STATUSES),
        )
        .group_by(EventRegistration.ticket_type_id)
        .all()
    )
    for ticket_id, count in reg_rows:
        total += count
        if ticket_id is not None:
            by_ticket[str(ticket_id)] = by_ticket.get(str(ticket_id), 0) + count
    order_conditions = [EventOrder.event_id == event_id, EventOrder.status.in_(("confirmed", "pending")), EventOrder.quantity != "1"]
    for order in _orders_taking_seats(db, order_conditions):
        ticket_id = order.ticket_type_id
        extra = max(_to_int(order.quantity, 1) - 1, 0)
        total += extra
        if ticket_id is not None:
            by_ticket[str(ticket_id)] = by_ticket.get(str(ticket_id), 0) + extra
    return total, by_ticket


def _capacity_limit(raw) -> int | None:
    """Configured capacity as checkout reads it: falsy or unparseable means unlimited (None), never zero."""
    if not raw:
        return None
    try:
        return int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return None


def apply_event_inventory(db: Session, event, detail: dict) -> dict:
    """Add read-only dynamic inventory to an Event detail payload (mutates ``detail``, never the Event).

    Uses the same seat definition as checkout (``_seats_taken``, via its grouped twin). Advisory only: it reserves nothing, and checkout
    re-validates under the Event row lock.

    * ``available_seats`` / ``is_full``: event-wide pool (``None`` when the event is unlimited).
    * per configured ticket: ``capacity`` unchanged, ``sold_count``, ``remaining_capacity`` (configured remaining,
      ``None`` = unlimited), ``sold_out`` (configured remaining is 0) and ``available_quantity`` — what can actually
      be bought now, ``min(remaining_capacity, event remaining)``, ``None`` only if both are unlimited.
    """
    total, by_ticket = _seats_taken_grouped(db, event.id)
    event_cap = _capacity_limit(event.capacity)
    event_remaining = None if event_cap is None else max(0, event_cap - total)
    if event_remaining is not None:
        detail["available_seats"] = event_remaining
        detail["is_full"] = event_remaining <= 0

    tickets = []
    for ticket in event.ticket_types or []:
        if not isinstance(ticket, dict):
            tickets.append(ticket)
            continue
        sold = by_ticket.get(str(ticket.get("id")), 0) if ticket.get("id") is not None else 0
        cap = _capacity_limit(ticket.get("capacity"))
        remaining = None if cap is None else max(0, cap - sold)
        limits = [v for v in (remaining, event_remaining) if v is not None]
        tickets.append({
            **ticket,
            "sold_count": sold,
            "remaining_capacity": remaining,
            "sold_out": remaining is not None and remaining <= 0,
            "available_quantity": min(limits) if limits else None,
        })
    detail["ticket_types"] = tickets
    return detail


def _authorize_participant_or_staff(
    db: Session,
    event,
    participant_email: str | None,
    current_user: dict | None,
    *,
    access_token: str | None = None,
    staff_verified: bool = False,
    forbidden_detail: str = "Not authorized",
) -> None:
    """Allow the participant themself (case-insensitive email), or staff who own the Event's tenant.

    Staff are checked *after* the participant test so a provider who registered for another
    tenant's event can still manage their own registration. A customer can never act on someone
    else's registration/order by knowing its id.
    """
    user_email = ((current_user or {}).get("email") or "").strip().lower()
    if user_email and participant_email and participant_email.strip().lower() == user_email:
        return
    if current_user and current_user.get("role") in STAFF_ROLES:
        if staff_verified:
            return
        if event is None:
            raise HTTPException(status_code=404, detail="Event not found")
        assert_event_access(db, event, current_user, access_token=access_token)
        return
    raise HTTPException(status_code=403, detail=forbidden_detail)


def _linked_order_for_registration(db: Session, reg):
    """The order that paid for ``reg``.

    EventOrder has no registration FK, so use the deterministic pairing: same event and participant
    email (``uq_event_reg_active`` allows at most one active registration per event+email), taking
    the latest order placed at or shortly before the registration was created.
    """
    from datetime import datetime, timedelta

    from app.models.event_aux_models import EventOrder

    cutoff = (reg.created_at or datetime.utcnow()) + timedelta(minutes=5)
    return (
        db.query(EventOrder)
        .filter(
            EventOrder.event_id == reg.event_id,
            sa.func.lower(EventOrder.participant_email) == (reg.participant_email or "").strip().lower(),
            EventOrder.created_at <= cutoff,
        )
        .order_by(EventOrder.created_at.desc())
        .first()
    )


def _active_registration_for_order(db: Session, order):
    """The active registration an order paid for (at most one per event+email by uq_event_reg_active)."""
    from app.models.event_aux_models import EventRegistration

    return (
        db.query(EventRegistration)
        .filter(
            EventRegistration.event_id == order.event_id,
            sa.func.lower(EventRegistration.participant_email) == (order.participant_email or "").strip().lower(),
            EventRegistration.status.in_(_ACTIVE_REGISTRATION_STATUSES),
        )
        .first()
    )


def _cancel_registration_and_release_seat(db: Session, event, reg, *, actor: str | None, audit_action: str, notes: str | None = None) -> None:
    """Make ``reg`` non-active and offer the freed seat to the waitlist. The caller commits.

    Setting the status is what invalidates the QR for check-in and frees the seat (every capacity
    count is over confirmed/attended registrations). The audit row is staged in the same transaction.
    """
    previous = reg.status
    if previous == event_holds.PENDING:                # nothing was paid: the unpaid order closes with it
        held = event_holds.order_of(db, reg)
        if held is not None:
            held.status, held.payment_status = "cancelled", "cancelled"
    reg.status = "cancelled"
    _log_audit(
        db, event.id, audit_action,
        {"registration_id": str(reg.id), "participant_email": reg.participant_email, "status": previous},
        {"registration_id": str(reg.id), "status": "cancelled"},
        changed_by=actor, notes=notes, commit=False,
    )
    db.flush()  # autoflush is off: the promotion's seat count must see the release
    try:
        with db.begin_nested():  # a promotion failure must not undo the cancellation itself
            _try_promote_from_waitlist(db, event.id, event)
    except Exception:
        logger.exception("Waitlist promotion failed after seat release for event %s", event.id)


def create_registration_service(db: Session, event_id: UUID, payload, current_user: dict | None = None, access_token: str | None = None):
    from datetime import datetime
    from decimal import Decimal
    event = _get_event_or_404(db, event_id)
    from app.models.event_aux_models import EventOrder, EventRegistration
    import uuid

    # Block cancelled/completed/archived/suspended events
    if event.status in ["cancelled", "completed", "archived", "suspended"]:
        raise HTTPException(status_code=400, detail=f"Registrations are closed — event is {event.status}")
    if event.status not in ["published"]:
        raise HTTPException(status_code=400, detail=f"Event not open for registration (status: {event.status})")

    # Registration window enforcement
    from app.utils.event_utils import validate_registration_window
    validate_registration_window(event)

    # Paid events are registered through checkout/payment only. This endpoint must never mint a
    # free confirmed registration (and QR) for an event that charges.
    if _event_is_paid(event):
        raise HTTPException(
            status_code=400,
            detail="This event requires payment. Complete registration through checkout (POST /events/{event_id}/checkout).",
        )

    # Meal/accommodation selections (Phase 2.6/2.7, priced + capacity-checked since Phase 2.8): validated and
    # priced by the SAME shared service checkout uses (event_option_pricing_service.resolve_priced_selections),
    # so a free-ticket registration enforces identical rules — unknown/duplicate/cross-event/inactive/sold-out/
    # out-of-window/mixed-currency — as paid checkout. See create_event_checkout_service for the paid counterpart.
    from app.services.event_option_pricing_service import (
        assert_capacity_available, persist_line_items, resolve_priced_selections,
    )

    requested_meals = getattr(payload, "meal_selections", None)
    requested_accommodation = getattr(payload, "accommodation_selections", None)
    priced_options = resolve_priced_selections(
        event,
        # Only a real list is a selection: a payload object without the field (older callers, mocks) means "none".
        meal_selections=requested_meals if isinstance(requested_meals, list) else None,
        accommodation_selections=requested_accommodation if isinstance(requested_accommodation, list) else None,
        # This endpoint only accepts free tickets.  A free ticket has no
        # payable currency; paid add-ons establish it instead.
        ticket_currency=None,
    )
    meal_selections = [line.option_id for line in priced_options.meal_lines] or None
    accommodation_selections = [line.option_id for line in priced_options.accommodation_lines] or None

    # Group size handling
    group_size = getattr(payload, "group_size", None) or 1
    if group_size < 1:
        group_size = 1

    event_holds.expire_stale(db, event_id)          # before the lock: it commits

    # --- Phase A: Duplicate registration protection ---
    # Normalise email for comparison — strip + lowercase, matching project convention.
    # Only block if an *active* (confirmed/attended) registration already exists.
    # Cancelled registrations allow re-registration (legitimate product behaviour).
    norm_email = payload.participant_email.strip().lower()
    try:
        # `Event` is not imported at module level; without this local import the NameError was swallowed by
        # the broad except below and the row lock (which serializes the capacity/duplicate checks) never ran.
        from app.models.event_model import Event
        db.query(Event).filter(Event.id == event_id).with_for_update().first()
    except Exception:
        pass
    active_reg = (
        db.query(EventRegistration)
        .filter(
            EventRegistration.event_id == event_id,
            sa.func.lower(EventRegistration.participant_email) == norm_email,
            EventRegistration.status.in_(["confirmed", "attended"]),
        )
        .first()
    )
    if active_reg:
        raise HTTPException(
            status_code=409,
            detail="Already registered for this event. Cancel your existing registration before registering again.",
        )
    # --------------------------------------------------

    # Capacity enforcement (lock already acquired above)
    need = group_size
    if event.capacity:
        try:
            max_capacity = int(float(str(event.capacity).strip()))
            current_count = db.query(EventRegistration).filter(
                EventRegistration.event_id == event_id,
                EventRegistration.status.in_(event_holds.SEAT_STATUSES)
            ).count()
            if current_count + need > max_capacity:
                raise HTTPException(
                    status_code=400,
                    detail=f"Event is at full capacity ({max_capacity} participants). Only {max_capacity - current_count} seats left. Please join waitlist."
                )
        except ValueError:
            pass
    if getattr(payload, "ticket_type_id", None) and event.ticket_types:
        for t in event.ticket_types or []:
            if isinstance(t, dict) and str(t.get("id")) == str(payload.ticket_type_id) and t.get("capacity"):
                try:
                    cap = int(float(str(t["capacity"]).strip()))
                    cnt = db.query(EventRegistration).filter(EventRegistration.event_id==event_id, EventRegistration.ticket_type_id==payload.ticket_type_id, EventRegistration.status.in_(event_holds.SEAT_STATUSES)).count()
                    if cnt + need > cap:
                        raise HTTPException(status_code=400, detail=f"Ticket type at capacity ({cap})")
                except ValueError:
                    pass
    if event.max_participants:
        try:
            max_p = int(float(str(event.max_participants).strip()))
            current = db.query(EventRegistration).filter(EventRegistration.event_id==event_id, EventRegistration.status.in_(event_holds.SEAT_STATUSES)).count()
            if current + need > max_p:
                raise HTTPException(status_code=400, detail=f"Maximum participants reached ({max_p})")
        except ValueError:
            pass

    # Phase 2.8: meal/accommodation capacity — same (best-effort on SQLite, real on Postgres) row lock as the
    # capacity checks above, so this is serialized against concurrent purchases of the same option identically
    # to tickets.
    assert_capacity_available(db, event, priced_options)

    # Build custom_fields with group info and participant questions
    cf = dict(payload.custom_fields or {})
    if getattr(payload, "group_members", None):
        cf["group_members"] = payload.group_members
    if group_size > 1:
        cf["group_size"] = group_size

    reg = EventRegistration(
        event_id=event_id,
        participant_name=payload.participant_name,
        participant_email=norm_email,
        custom_fields=cf,
        ticket_type_id=payload.ticket_type_id,
        status="confirmed",
        qr_code=str(uuid.uuid4())[:12].upper(),
        meal_selections=meal_selections,
        accommodation_selections=accommodation_selections,
    )
    from app.services.event_registration_identity import stamp_registration
    stamp_registration(reg, current_user, access_token)   # the registrant's platform user id, when the caller is the registrant
    db.add(reg)
    db.flush()

    # Phase 2.8: "free ≠ zero payable" — a free ticket with paid meal/accommodation selections still needs a
    # real, auditable order (mirrors create_event_checkout_service's EventOrder shape; ticket_subtotal is
    # always 0 here since this endpoint only ever mints free-ticket registrations — see the paid-event guard
    # above). No order at all when every selected option is free too — nothing payable, nothing to audit.
    payable_subtotal = priced_options.meal_subtotal + priced_options.accommodation_subtotal
    order = None
    if payable_subtotal > 0:
        order = EventOrder(
            event_id=event_id,
            participant_name=payload.participant_name,
            participant_email=norm_email,
            ticket_type_id=payload.ticket_type_id,
            quantity="1",
            amount=str(payable_subtotal.quantize(Decimal("0.01"))),
            currency=priced_options.currency or event.currency or _base_currency(),
            payment_status="confirmed",
            status="confirmed",
            payment_provider="marketplace",
            ticket_subtotal="0.00",
            meal_subtotal=str(priced_options.meal_subtotal),
            accommodation_subtotal=str(priced_options.accommodation_subtotal),
        )
        db.add(order)
        db.flush()
    # One immutable snapshot row per selected meal/accommodation option, free or paid (order_id is None for a
    # free-only selection — see the migration's docstring on event_registration_options.order_id).
    persist_line_items(db, event_id=event_id, registration_id=reg.id, order_id=(order.id if order else None), priced=priced_options)

    # Group members: create additional registrations atomically in same transaction
    if getattr(payload, "group_members", None):
        for m in payload.group_members or []:
            try:
                name = m.get("name") or m.get("participant_name") or payload.participant_name
                email = m.get("email") or m.get("participant_email")
                if not email or email.strip().lower() == norm_email:
                    continue
                norm_member_email = email.strip().lower()
                # prevent duplicate email per event (active registrations)
                exists = db.query(EventRegistration).filter(
                    EventRegistration.event_id == event_id,
                    sa.func.lower(EventRegistration.participant_email) == norm_member_email,
                    EventRegistration.status.in_(["confirmed", "attended"]),
                ).first()
                if exists:
                    continue
                extra = EventRegistration(
                    event_id=event_id,
                    participant_name=name,
                    participant_email=norm_member_email,
                    custom_fields={"group_leader": norm_email},
                    ticket_type_id=payload.ticket_type_id,
                    status="confirmed",
                    qr_code=str(uuid.uuid4())[:12].upper(),
                )
                db.add(extra)
            except Exception:
                pass
    db.commit()
    db.refresh(reg)
    # best-effort confirmation notification (in_app, sync, no celery)
    try:
        from app.services.notification_triggers import notify_registration_confirmation
        notify_registration_confirmation(db, event, reg)
    except Exception:
        pass
    from app.services import scheduling_sync
    scheduling_sync.event_changed(event.id)       # the attendee's calendar invitation
    return reg


def get_event_registrations_service(db: Session, event_id: UUID):
    _get_event_or_404(db, event_id)
    from app.models.event_aux_models import EventRegistration

    return db.query(EventRegistration).filter(EventRegistration.event_id == event_id).all()


def create_waitlist_entry_service(db: Session, event_id: UUID, payload):
    """Join event waitlist.

    Phase A hardening:
    - Event must be published and registration window must be open.
    - Waitlist is the overflow mechanism — only available when event is at capacity.
    - Duplicate entries (same event_id + normalised email) are rejected.
    """
    from datetime import datetime
    event = _get_event_or_404(db, event_id)
    from app.models.event_aux_models import EventRegistration, EventWaitlist

    # --- Status validation ---
    # Waitlist only makes sense for published events.
    if event.status in ("cancelled", "completed", "archived", "suspended"):
        raise HTTPException(
            status_code=400,
            detail=f"Waitlist closed — event is {event.status}",
        )
    if event.status != "published":
        raise HTTPException(
            status_code=400,
            detail=f"Waitlist is only available for published events (current status: {event.status})",
        )

    # --- Registration window ---
    from app.utils.event_utils import validate_registration_window
    validate_registration_window(event)

    # --- Capacity gate: waitlist is the overflow mechanism ---
    # Only allow joining when the event is full. If there are still open seats
    # the participant should register directly.
    if event.capacity:
        try:
            max_capacity = int(float(str(event.capacity).strip()))
            current_count = _seats_taken(db, event_id)
            if current_count < max_capacity:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Event still has {max_capacity - current_count} seat(s) available. "
                        "Please register directly instead of joining the waitlist."
                    ),
                )
        except ValueError:
            pass  # capacity not parseable — allow waitlist join

    # --- Duplicate waitlist protection (race-safe with FOR UPDATE on event row) ---
    norm_email = payload.participant_email.strip().lower()
    try:
        # `Event` is not imported at module level; without this local import the NameError was swallowed by
        # the broad except below and the row lock (which serializes the capacity/duplicate checks) never ran.
        from app.models.event_model import Event
        db.query(Event).filter(Event.id == event_id).with_for_update().first()
    except Exception:
        pass
    existing = (
        db.query(EventWaitlist)
        .filter(
            EventWaitlist.event_id == event_id,
            sa.func.lower(EventWaitlist.participant_email) == norm_email,
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=409,
            detail="Already on the waitlist for this event.",
        )

    entry = EventWaitlist(
        event_id=event_id,
        participant_name=payload.participant_name,
        participant_email=norm_email,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def get_event_waitlist_service(db: Session, event_id: UUID):
    _get_event_or_404(db, event_id)
    from app.models.event_aux_models import EventWaitlist

    return db.query(EventWaitlist).filter(EventWaitlist.event_id == event_id).all()


def delete_waitlist_entry_service(
    db: Session,
    event_id: UUID,
    entry_id: UUID,
    current_user: dict | None = None,
    access_token: str | None = None,
):
    """Leave / remove a waitlist entry.

    - The person on the waitlist (case-insensitive email) may always remove their own entry.
    - Staff may remove any entry of an event they own (admin/provider of the owning tenant, or an
      active Platform Super Admin); staff of another tenant are refused.
    - Anyone else gets 404 (not 403) so another user's entry is not revealed.
    """
    from app.models.event_aux_models import EventWaitlist

    entry = (
        db.query(EventWaitlist)
        .filter(EventWaitlist.id == entry_id, EventWaitlist.event_id == event_id)
        .first()
    )
    if not entry:
        raise HTTPException(status_code=404, detail="Waitlist entry not found")

    if current_user:
        user_email = (current_user.get("email") or "").strip().lower()
        entry_email = (entry.participant_email or "").strip().lower()
        if not (user_email and user_email == entry_email):
            if current_user.get("role") in (*STAFF_ROLES, "super_admin"):
                assert_event_access(db, _get_event_or_404(db, event_id), current_user, access_token=access_token)
            else:
                raise HTTPException(status_code=404, detail="Waitlist entry not found")

    entry.status = "left"
    db.commit()
    return {"message": "Removed from waitlist"}

def my_waitlist_service(db: Session, email: str, status: str | None = None):
    from app.models.event_aux_models import EventWaitlist
    import sqlalchemy as sa
    from sqlalchemy.orm import joinedload
    
    email_normalized = email.strip().lower()
    
    q = db.query(EventWaitlist).options(
        joinedload(EventWaitlist.event)
    ).filter(
        sa.func.lower(EventWaitlist.participant_email) == email_normalized
    )
    
    if status:
        q = q.filter(EventWaitlist.status == status)
        
    entries = q.order_by(EventWaitlist.created_at.desc()).all()
    
    results = []
    for w in entries:
        results.append({
            "id": w.id,
            "event_id": w.event_id,
            "event_title": w.event.title if w.event else None,
            "event_status": w.event.status if w.event else None,
            "event_start_date": w.event.start_date if w.event else None,
            "event_time_zone": w.event.time_zone if w.event else None,
            "participant_name": w.participant_name,
            "participant_email": w.participant_email,
            "status": w.status,
            "registration_id": w.registration_id,
            "payment_offer_expires_at": w.payment_offer_expires_at,
            "created_at": w.created_at
        })
    return results


def _mask_session_meeting_links(sessions: list) -> list:
    """Same protection EventResponse/EventSessionResponse apply: never expose a real session URL."""
    masked = []
    for session in sessions or []:
        if isinstance(session, dict) and session.get("meeting_link"):
            session = {**session, "meeting_link": "protected"}
        masked.append(session)
    return masked


def _with_session_ids(sessions: list) -> list:
    """Give any legacy id-less session an id. Called only from paths that already rewrite the list."""
    import uuid

    return [
        {**session, "id": str(uuid.uuid4())} if isinstance(session, dict) and not session.get("id") else session
        for session in (sessions or [])
    ]


def get_sessions_service(db: Session, event_id: UUID, current_user: dict | None = None, access_token: str | None = None):
    """Agenda for an Event.

    Read-only: a GET never writes (legacy id-less sessions are given ids by the next session
    add/update/delete, or by an Event edit that resends the list). Staff of the owning tenant
    get the stored sessions; everyone else gets meeting_link == "protected" and must use the
    protected meeting-link endpoints for the real URL.
    """
    event = _get_event_or_404(db, event_id)
    viewer = build_event_viewer(db, current_user, access_token=access_token)
    if not can_view_event(db, event, viewer, access_token=access_token):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    sessions = list(event.sessions or [])
    if viewer_owns_event(event, viewer):
        return sessions
    return event_speakers.without_links(_mask_session_meeting_links(sessions))


def _validate_session_date(event, session_date):
    if session_date is None:
        return
    ev_start = event.start_date.date() if hasattr(event.start_date, "date") else event.start_date
    ev_end = event.end_date.date() if hasattr(event.end_date, "date") else event.end_date
    if not (ev_start <= session_date <= ev_end):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"session_date {session_date} must be within Event {ev_start}..{ev_end}",
        )


def _sort_sessions(sessions: list) -> list:
    def _key(s):
        sd = s.get("session_date") or ""
        # normalize date string for sorting
        st = s.get("start_time") or ""
        return (str(sd), str(st))

    return sorted(sessions, key=_key)


def add_session_service(db: Session, event_id: UUID, payload, access_token: str | None = None):
    import copy
    import uuid

    from sqlalchemy.orm.attributes import flag_modified

    event = _get_event_or_404(db, event_id)
    _validate_session_date(event, payload.session_date)
    sessions = _with_session_ids(copy.deepcopy(event.sessions or []))
    # model_dump will serialize date as date object; convert to ISO string for JSONB
    data = payload.model_dump()
    if is_masked_link(data.get("meeting_link")):
        data["meeting_link"] = None  # the "protected" placeholder is not a URL
    if data.get("session_date"):
        data["session_date"] = str(data["session_date"])
    new = {"id": str(uuid.uuid4()), **data}
    new = event_speakers.prepare_list([new], [], tenant_id=event_owner_tenant_id(event), access_token=access_token)[0]
    sessions.append(new)
    event.sessions = _sort_sessions(sessions)
    flag_modified(event, "sessions")
    db.commit()
    db.refresh(event)
    from app.services import scheduling_sync
    scheduling_sync.event_changed(event.id)
    return new


def update_session_service(db: Session, event_id: UUID, session_id: str, payload, access_token: str | None = None):
    import copy

    from sqlalchemy.orm.attributes import flag_modified

    event = _get_event_or_404(db, event_id)
    sessions = _with_session_ids(copy.deepcopy(event.sessions or []))
    for s in sessions:
        if s.get("id") == session_id:
            updates = payload.model_dump(exclude_unset=True)
            if is_masked_link(updates.get("meeting_link")):
                updates.pop("meeting_link")  # "protected" means unchanged: keep the stored URL
            if "session_date" in updates and updates["session_date"] is not None:
                _validate_session_date(event, updates["session_date"])
                updates["session_date"] = str(updates["session_date"])
            updates = event_speakers.prepare_update(s, updates, tenant_id=event_owner_tenant_id(event), access_token=access_token)
            for k, v in updates.items():
                s[k] = v
            if s.get(event_speakers.KEY) is None:
                s.pop(event_speakers.KEY, None)
            event.sessions = _sort_sessions(sessions)
            flag_modified(event, "sessions")
            db.commit()
            db.refresh(event)
            # return persisted version, not in-memory stale reference
            from app.services.meeting_service import on_event_session_changed
            on_event_session_changed(db, event, session_id)          # moves the session's meeting if it has one
            from app.services import scheduling_sync
            scheduling_sync.event_changed(event.id)
            for updated in event.sessions:
                if updated.get("id") == session_id:
                    return updated
            return s
    raise HTTPException(status_code=404, detail="Session not found")


def delete_session_service(db: Session, event_id: UUID, session_id: str):
    from sqlalchemy.orm.attributes import flag_modified

    event = _get_event_or_404(db, event_id)
    original_len = len(event.sessions or [])
    sessions = [s for s in _with_session_ids(event.sessions or []) if s.get("id") != session_id]
    if len(sessions) == original_len:
        raise HTTPException(status_code=404, detail="Session not found")
    event.sessions = sessions
    flag_modified(event, "sessions")
    db.commit()
    db.refresh(event)
    from app.services.meeting_service import on_event_session_changed
    on_event_session_changed(db, event, session_id, deleted=True)       # deletes the session's meeting at the provider
    from app.services import scheduling_sync
    scheduling_sync.event_changed(event.id)
    return {"message": "Session deleted"}


def get_event_attendance_service(db: Session, event_id: UUID):
    from app.models.event_aux_models import EventRegistration
    from app.schemas.event_schema import EventAttendanceItem, EventAttendanceResponse

    event = _get_event_or_404(db, event_id)
    regs = db.query(EventRegistration).filter(EventRegistration.event_id == event_id, EventRegistration.status.notin_(event_holds.UNPAID)).all()
    attended = [r for r in regs if r.status == "attended"]
    no_show = [r for r in regs if r.status == "no_show"]

    # Per-session breakdown from the dedicated session attendance records (one entry per session of the
    # event; None when the event has no sessions). EventRegistration.session_id is no longer the source.
    from app.services.event_session_attendance_service import attendance_by_session_view, summarize_session_attendance

    by_session = attendance_by_session_view(summarize_session_attendance(db, event))

    participants = [
        EventAttendanceItem(
            registration_id=r.id,
            participant_name=r.participant_name,
            participant_email=r.participant_email,
            status=r.status,
            checked_in_at=r.checked_in_at.isoformat() if r.checked_in_at else None,
            checked_in_by=r.checked_in_by,
            checked_out_at=r.checked_out_at.isoformat() if r.checked_out_at else None,
            session_id=r.session_id,
            ticket_type_id=r.ticket_type_id
        )
        for r in regs
    ]

    return EventAttendanceResponse(
        event_id=event_id,
        total_registered=len(regs),
        total_attended=len(attended),
        total_no_show=len(no_show),
        attendance_by_session=by_session,
        participants=participants
    )


def send_announcement_service(db: Session, event_id: UUID, payload, current_user: dict | None = None):
    from datetime import datetime
    from app.models.event_aux_models import EventRegistration

    event = _get_event_or_404(db, event_id)
    message = payload.message if hasattr(payload, "message") else payload.get("message", "") if isinstance(payload, dict) else str(payload)
    title = payload.title if hasattr(payload, "title") and payload.title else f"Announcement: {event.title}"

    regs = db.query(EventRegistration).filter(
        EventRegistration.event_id == event_id,
        EventRegistration.status.in_(["confirmed", "attended"])
    ).all()
    recipient_count = len(regs)

    # Channels: what the manager asked for. When the request names none, an announcement goes in-app AND by email: a
    # walk-in attendee usually has no platform account, so email is often the only way to reach them.
    try:
        req_channels = payload.channels if hasattr(payload, "channels") and payload.channels else None
        if not req_channels and isinstance(payload, dict):
            req_channels = payload.get("channels")
    except Exception:
        req_channels = None
    effective_channels = req_channels if req_channels else ["in_app", "email"]
    from app.services.notification_triggers import notify_registrations
    delivery = notify_registrations(
        db, event, regs, title=title, body_for=lambda reg: message, category="event_announcement",
        channels=effective_channels,
    )
    sent_count = delivery["reached"]
    if not delivery["email_requested"]:
        delivery_summary = f"Sent in the app only; no email was requested (channels: {', '.join(effective_channels)})."
    elif recipient_count == 0:
        delivery_summary = "Nobody is registered for this event yet."
    elif delivery["emailed"] == recipient_count:
        delivery_summary = f"Emailed to all {delivery['emailed']} registered people."
    elif delivery["emailed"] == 0:
        first = delivery["failures"][0]["reason"] if delivery["failures"] else "unknown reason"
        delivery_summary = f"No email could be sent to the {recipient_count} registered people. {first}"
    else:
        delivery_summary = f"Emailed {delivery['emailed']} of {recipient_count} registered people; {delivery['failed'] + delivery['skipped']} could not be reached."

    return {"id": str(event_id), "event_id": str(event_id), "sent_by": current_user.get("id") if current_user else None,
            "recipient_count": recipient_count, "sent_count": sent_count, "created_at": datetime.utcnow().isoformat(), "title": title, "message": message,
            "delivery_summary": delivery_summary, "channels": effective_channels, "email_requested": delivery["email_requested"],
            "emailed": delivery["emailed"], "failed": delivery["failed"], "skipped": delivery["skipped"],
            "by_source": delivery["by_source"], "failures": delivery["failures"], "smtp_configured": delivery["smtp_configured"]}

def create_feedback_service(
    db: Session, event_id: UUID, payload: dict, is_review: bool = False, current_user: dict | None = None,
    access_token: str | None = None,
):
    """Free-form feedback (a form's answers). A review goes through create_event_review_service.

    The attendee is the logged-in user: their token's email (and user id) are saved, and a `participant_email` in the body
    is only used when the token has no email. The event's Enterprise Admins and the Super Admins are told
    (event_feedback_submitted) once it is saved."""
    if is_review:
        return create_event_review_service(db, event_id, payload, {"email": payload.get("participant_email")})
    _get_event_or_404(db, event_id)
    from app.models.event_aux_models import EventFeedback
    from app.services import event_feedback_notifications

    token_email = str((current_user or {}).get("email") or "").strip()
    fb = EventFeedback(
        event_id=event_id,
        participant_email=token_email or payload.get("participant_email"),
        user_id=_caller_user_uuid(current_user),
        form_id=payload.get("form_id"),
        answers=payload.get("answers"),
        rating=payload.get("rating"),
        comment=payload.get("comment"),
        is_review=False,
    )
    db.add(fb)
    db.commit()
    db.refresh(fb)
    event_feedback_notifications.notify_feedback_submitted(fb.id, access_token=access_token)
    return fb


def _caller_user_uuid(current_user: dict | None):
    try:
        return UUID(str((current_user or {}).get("id")))
    except (ValueError, TypeError):
        return None


def _own_event_review(db: Session, event_id: UUID, user_id, email: str):
    """The caller's existing review of the event: by user id, or by email for reviews saved before user_id existed."""
    from app.models.event_aux_models import EventFeedback

    match = sa.func.lower(EventFeedback.participant_email) == email.lower()
    if user_id is not None:
        match = sa.or_(EventFeedback.user_id == user_id, match)
    return (
        db.query(EventFeedback)
        .filter(EventFeedback.event_id == event_id, EventFeedback.is_review.is_(True), match)
        .order_by(EventFeedback.created_at.asc())
        .first()
    )


def create_event_review_service(db: Session, event_id: UUID, payload: dict, current_user: dict, *, access_token: str | None = None):
    """Submit or update the caller's review of an Event.

    The reviewer is the logged-in user: the email in the body is ignored, so nobody can review as someone else.
    They need a confirmed or attended registration. One review per person: a new review is approved and public at
    once; sending it again updates it and keeps its status, except that a rejected review goes back to pending.
    Rating is 1 to 5, comment at most 2000 characters.
    """
    from app.models.event_aux_models import EventFeedback, EventRegistration
    from app.services import review_notifications
    from app.services.review_common import NEW_REVIEW_STATUS, after_author_edit, clean_comment, needs_resubmission, validate_rating

    _get_event_or_404(db, event_id)
    email = str((current_user or {}).get("email") or "").strip()
    if not email:
        raise HTTPException(status_code=403, detail="Only registered participants can submit verified reviews")
    rating = validate_rating(payload.get("rating"))
    comment = clean_comment(payload.get("comment"))

    registered = db.query(EventRegistration.id).filter(
        EventRegistration.event_id == event_id,
        sa.func.lower(EventRegistration.participant_email) == email.lower(),
        EventRegistration.status.in_(["confirmed", "attended"]),
    ).first()
    if not registered:
        raise HTTPException(status_code=403, detail="Only registered participants can submit verified reviews")

    user_id = _caller_user_uuid(current_user)
    existing = _own_event_review(db, event_id, user_id, email)
    if existing:
        resubmitted = needs_resubmission(existing.moderation_status)   # rejected, or deleted by a Super Admin
        existing.rating = str(rating)
        existing.comment = comment
        after_author_edit(existing, existing.moderation_status)
        if user_id is not None:
            existing.user_id = user_id
        db.commit()
        db.refresh(existing)
        if resubmitted:
            review_notifications.notify_review_submitted("event", existing.id, access_token=access_token, resubmitted=True)
        return existing

    review = EventFeedback(
        event_id=event_id, participant_email=email, user_id=user_id, rating=str(rating), comment=comment,
        is_review=True, moderation_status=NEW_REVIEW_STATUS,
    )
    db.add(review)
    db.commit()
    db.refresh(review)
    review_notifications.notify_review_submitted("event", review.id, access_token=access_token)
    return review


def get_my_event_review_service(db: Session, event_id: UUID, current_user: dict):
    """The caller's own review of the event (any status), or None."""
    _get_event_or_404(db, event_id)
    email = str((current_user or {}).get("email") or "").strip()
    user_id = _caller_user_uuid(current_user)
    if not email and user_id is None:
        return None
    return _own_event_review(db, event_id, user_id, email)


def _feedback_view(f, names: dict) -> dict:
    return {
        "id": f.id, "event_id": f.event_id,
        "participant_name": names.get((f.participant_email or "").strip().lower()),
        "participant_email": f.participant_email, "form_id": f.form_id, "answers": f.answers,
        "rating": f.rating, "comment": f.comment, "is_review": bool(f.is_review), "created_at": f.created_at,
    }


def get_event_feedbacks_service(db: Session, event_id: UUID, is_review: bool = False):
    """The feedback forms sent for an event, newest first, each with the attendee's name (from their registration; null
    when none) and the answers to the questionnaire. An event with no feedback gives an empty list."""
    _get_event_or_404(db, event_id)
    from app.models.event_aux_models import EventFeedback

    rows = (
        db.query(EventFeedback).filter(EventFeedback.event_id == event_id, EventFeedback.is_review == is_review)
        .order_by(EventFeedback.created_at.desc()).all()
    )
    names = _reviewer_names(db, event_id, rows)
    return [_feedback_view(f, names) for f in rows]


def moderate_review_service(db: Session, review_id: UUID, action: str, event_id: UUID | None = None, *, access_token: str | None = None, actor: dict | None = None, reason: str | None = None):
    from app.models.event_aux_models import EventFeedback
    from app.services import review_notifications
    from app.services.review_access import assert_super_admin_actor
    from app.services.review_common import check_move, moderation_reason_for, set_moderation, validate_action

    validate_action(action)
    assert_super_admin_actor(actor)  # only a Super Admin moderates
    conditions = [EventFeedback.id == review_id, EventFeedback.is_review.is_(True)]
    if event_id is not None:
        # The route already proved ownership of ``event_id``; the review must belong to that event.
        conditions.append(EventFeedback.event_id == event_id)
    fb = db.query(EventFeedback).filter(*conditions).first()
    if not fb:
        raise HTTPException(status_code=404, detail="Review not found")
    previous = fb.moderation_status
    event = None
    reason = moderation_reason_for(action, reason)   # rejecting or holding a review back always says why
    changed = check_move(previous, action)
    if changed:
        event = get_event_by_id(db, fb.event_id, include_deleted=True)
        review_audit.record(
            db, module="event", review_id=fb.id, item_id=fb.event_id, item_name=getattr(event, "title", None),
            tenant_id=event_owner_tenant_id(event) if event else None, from_status=previous, to_status=action,
            actor=actor, actor_role=(actor or {}).get("role"),
            customer_name=review_audit.customer_name_of(db, "event", fb, event) if event else None,
            business_name=review_audit.business_name_of(event) if event else None, reason=reason,
        )
        set_moderation(fb, action, reason)
        db.commit()
        db.refresh(fb)
    if changed:
        review_notifications.notify_review_decision("event", fb.id, action, access_token=access_token, reason=reason)
        review_notifications.notify_review_moderated(
            "event", review_id=fb.id, item_id=fb.event_id, item_name=getattr(event, "title", None),
            tenant_id=event_owner_tenant_id(event) if event else None, previous_status=previous, new_status=action,
            actor=actor, actor_role=(actor or {}).get("role"), access_token=access_token, reason=reason,
        )
    return fb


def delete_event_review_service(db: Session, event_id: UUID, review_id: UUID, current_user: dict, *, access_token: str | None = None, reason: str | None = None):
    """The review's author, or a Super Admin."""
    from app.models.event_aux_models import EventFeedback
    from app.services.review_access import assert_staff_in_tenant

    event = _get_event_or_404(db, event_id)
    fb = db.query(EventFeedback).filter(
        EventFeedback.id == review_id, EventFeedback.event_id == event_id, EventFeedback.is_review.is_(True)
    ).first()
    if not fb:
        raise HTTPException(status_code=404, detail="Review not found")
    user_id = _caller_user_uuid(current_user)
    email = str((current_user or {}).get("email") or "").strip().lower()
    is_author = (user_id is not None and fb.user_id == user_id) or (bool(email) and email == (fb.participant_email or "").strip().lower())
    if not is_author:
        role = str((current_user or {}).get("role") or "").lower()
        if role != "super_admin":
            raise HTTPException(status_code=403, detail="You can only delete your own review")
        owner = event_owner_tenant_id(event)
        assert_staff_in_tenant(db, current_user, access_token, owner)  # an active Super Admin only
        from app.services.review_common import clean_reason, set_moderation

        reason = clean_reason(reason, "delete a review")   # deleting someone else's review always says why
        if fb.moderation_status == "deleted":
            return {"message": "Review deleted"}   # already deleted: nothing to record or announce
        # A Super Admin's delete keeps the row, marked deleted, so the author still sees it in their own review.
        review_audit.record(
            db, module="event", review_id=fb.id, item_id=event.id, item_name=event.title, tenant_id=owner,
            from_status=fb.moderation_status, to_status="deleted", actor=current_user, actor_role=role,
            customer_name=review_audit.customer_name_of(db, "event", fb, event),
            business_name=review_audit.business_name_of(event), reason=reason,
        )
        announce = dict(
            review_id=fb.id, item_id=event.id, item_name=event.title, tenant_id=owner,
            previous_status=fb.moderation_status, actor=current_user, actor_role=role, access_token=access_token, reason=reason,
        )
        set_moderation(fb, "deleted", reason)
        db.commit()
        from app.services import review_notifications

        review_notifications.notify_review_deleted("event", **announce)
        return {"message": "Review deleted"}
    db.delete(fb)   # the author deleting their own review removes it for good
    db.commit()
    return {"message": "Review deleted"}


_REVIEW_STATUSES = ("pending", "approved", "rejected")


def _review_rating(raw) -> int | None:
    """Reviews store the rating as text and nothing validates it on the way in; only 1-5 counts."""
    text = str(raw).strip() if raw is not None else ""
    return int(text) if text.isdigit() and 1 <= int(text) <= 5 else None


def _average_rating(ratings: list[int]) -> float | None:
    return round(sum(ratings) / len(ratings), 2) if ratings else None


def _reviewer_names(db: Session, event_id: UUID, reviews: list) -> dict[str, str | None]:
    """{lower-cased email: name on the attendee's registration}. An email is never used as a name."""
    from app.models.event_aux_models import EventRegistration

    emails = {(r.participant_email or "").strip().lower() for r in reviews if r.participant_email}
    if not emails:
        return {}
    rows = (
        db.query(EventRegistration.participant_email, EventRegistration.participant_name)
        .filter(EventRegistration.event_id == event_id, sa.func.lower(EventRegistration.participant_email).in_(emails))
        .order_by(EventRegistration.created_at.asc())
        .all()
    )
    names: dict[str, str | None] = {}
    for email, name in rows:
        clean = " ".join((name or "").split())
        names.setdefault((email or "").strip().lower(), clean if clean and "@" not in clean else None)
    return names


def _my_review_dict(db: Session, event_id: UUID, own) -> dict:
    """The caller's own review for `my_review`: any status (approved, pending, rejected or deleted), no email address."""
    from app.services.review_common import edit_label, is_public, shown_reason

    names = _reviewer_names(db, event_id, [own])
    return {
        "id": own.id,
        "participant_name": names.get((own.participant_email or "").strip().lower()),
        "rating": _review_rating(own.rating),
        "comment": own.comment,
        "created_at": own.created_at,
        "updated_at": getattr(own, "updated_at", None) or own.created_at,
        "status": own.moderation_status or "pending",
        "moderation_status": own.moderation_status or "pending",
        "reason": shown_reason(own.moderation_status, getattr(own, "moderation_reason", None)),
        "status_label": status_label(own.moderation_status),
        "is_public": is_public(own.moderation_status),
        "edit_label": edit_label(own.moderation_status),
    }


def list_public_event_reviews_service(db: Session, event_id: UUID, opts=None, current_user: dict | None = None):
    """Approved reviews of a published event, newest first. No email addresses.
    `opts` (sort / rating / with_comment / paging) only changes which reviews are listed; the average, count
    and star breakdown cover all approved reviews.

    A signed-in caller also gets `my_review`: their own review in any status, found by their user id (their email only
    for a review saved before user ids were recorded), or null. Their own approved review is not repeated in `reviews`
    (and the paging describes `reviews`), but it still counts in `count`, the average and the star breakdown."""
    from app.models.event_aux_models import EventFeedback

    event = _get_event_or_404(db, event_id)
    if event.status != "published":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    rows = (
        db.query(EventFeedback)
        .filter(
            EventFeedback.event_id == event_id,
            EventFeedback.is_review.is_(True),
            EventFeedback.moderation_status == "approved",
        )
        .order_by(EventFeedback.created_at.desc())
        .all()
    )
    ratings = [rating for rating in (_review_rating(r.rating) for r in rows) if rating is not None]
    own = None
    if current_user:
        email = str(current_user.get("email") or "").strip()
        user_id = _caller_user_uuid(current_user)
        if email or user_id is not None:
            own = _own_event_review(db, event_id, user_id, email)
    others = [r for r in rows if own is None or r.id != own.id]
    shown, pagination = apply_list_options(
        others, opts or ListOptions(),
        rating_of=lambda r: _review_rating(r.rating), created_of=lambda r: r.created_at, comment_of=lambda r: r.comment,
    )
    names = _reviewer_names(db, event_id, shown)
    return {
        "my_review": _my_review_dict(db, event_id, own) if own is not None else None,
        "reviews": [
            {
                "id": r.id,
                "participant_name": names.get((r.participant_email or "").strip().lower()),
                "rating": _review_rating(r.rating),
                "comment": r.comment,
                "created_at": r.created_at,
            }
            for r in shown
        ],
        "average_rating": _average_rating(ratings),
        "count": len(rows),
        "rating_distribution": rating_distribution(ratings),
        "pagination": pagination,
    }


def list_event_reviews_for_managers_service(
    db: Session,
    event_id: UUID,
    *,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
):
    """Every review of an event for its managers, whatever its status, newest first, with the counts per status
    (for Pending / Approved / Rejected tabs). The caller has already proved ownership of the event."""
    from app.models.event_aux_models import EventFeedback

    _get_event_or_404(db, event_id)
    if status_filter is not None and status_filter not in _REVIEW_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Allowed: {list(_REVIEW_STATUSES)}")

    base = db.query(EventFeedback).filter(
        EventFeedback.event_id == event_id, EventFeedback.is_review.is_(True), not_deleted(EventFeedback.moderation_status)
    )
    counts = {s: 0 for s in _REVIEW_STATUSES}
    for review_status, n in (
        db.query(EventFeedback.moderation_status, sa.func.count(EventFeedback.id))
        .filter(EventFeedback.event_id == event_id, EventFeedback.is_review.is_(True), not_deleted(EventFeedback.moderation_status))
        .group_by(EventFeedback.moderation_status)
        .all()
    ):
        counts[review_status if review_status in counts else "pending"] += n

    query = base
    if status_filter:
        # A review saved before the column had a default is pending.
        query = query.filter(
            EventFeedback.moderation_status == status_filter
            if status_filter != "pending"
            else sa.or_(EventFeedback.moderation_status == "pending", EventFeedback.moderation_status.is_(None))
        )
    total = query.count()
    rows = (
        query.order_by(EventFeedback.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    names = _reviewer_names(db, event_id, rows)
    approved = [
        rating
        for rating in (
            _review_rating(r.rating)
            for r in base.filter(EventFeedback.moderation_status == "approved").all()
        )
        if rating is not None
    ]
    return {
        "reviews": [
            {
                "id": r.id,
                "event_id": r.event_id,
                "participant_name": names.get((r.participant_email or "").strip().lower()),
                "participant_email": r.participant_email,
                "rating": _review_rating(r.rating),
                "comment": r.comment,
                "moderation_status": r.moderation_status or "pending",
                "status_label": status_label(r.moderation_status),
                "reason": shown_reason(r.moderation_status, getattr(r, "moderation_reason", None)),
                "created_at": r.created_at,
            }
            for r in rows
        ],
        "counts": counts,
        "average_rating": _average_rating(approved),
        "pagination": build_pagination_meta(total, page, page_size),
    }


def get_event_reports_service(db: Session, event_id: UUID, report_type: str):
    from app.models.event_aux_models import EventFeedback, EventRegistration

    event = _get_event_or_404(db, event_id)
    regs = db.query(EventRegistration).filter(EventRegistration.event_id == event_id, EventRegistration.status.notin_(event_holds.UNPAID)).all()

    if report_type == "registration":
        by_status: dict = {}
        by_ticket: dict = {}
        for r in regs:
            by_status[r.status] = by_status.get(r.status, 0) + 1
            if r.ticket_type_id:
                by_ticket[r.ticket_type_id] = by_ticket.get(r.ticket_type_id, 0) + 1
        data = {"total_registrations": len(regs), "by_status": by_status, "by_ticket_type": by_ticket}
    elif report_type == "attendance":
        attended = sum(1 for r in regs if r.status == "attended")
        no_show = sum(1 for r in regs if r.status == "no_show")
        cancelled = sum(1 for r in regs if r.status == "cancelled")
        from app.services.event_session_attendance_service import attendance_by_session_view, summarize_session_attendance

        by_session = attendance_by_session_view(summarize_session_attendance(db, event)) or {}
        data = {"total": len(regs), "attended": attended, "no_show": no_show, "cancelled": cancelled, "by_session": by_session}
    elif report_type == "feedback":
        feedbacks = db.query(EventFeedback).filter(EventFeedback.event_id == event_id, EventFeedback.is_review.is_(False)).all()
        reviews = db.query(EventFeedback).filter(
            EventFeedback.event_id == event_id, EventFeedback.is_review.is_(True), not_deleted(EventFeedback.moderation_status)
        ).all()
        # Only approved reviews count towards the average; pending and rejected ones must not move it.
        ratings = [
            rating for rating in (_review_rating(r.rating) for r in reviews if r.moderation_status == "approved")
            if rating is not None
        ]
        avg_rating = sum(ratings)/len(ratings) if ratings else None
        feedback_names = _reviewer_names(db, event_id, feedbacks)
        data = {"total_feedbacks": len(feedbacks), "total_reviews": len(reviews),
                "approved_reviews": sum(1 for r in reviews if r.moderation_status == "approved"),
                "average_rating": avg_rating,
                "feedbacks": [
                    {k: (str(v) if k == "id" else v) for k, v in _feedback_view(f, feedback_names).items()
                     if k in ("id", "participant_name", "form_id", "answers", "rating", "comment", "created_at")}
                    for f in sorted(feedbacks, key=lambda x: x.created_at, reverse=True)[:20]
                ]}
    elif report_type == "revenue":
        # Revenue is what was actually paid (EventOrder), not ticket prices x registrations: that counted
        # unpaid/free registrations and ignored quantity and refunds. Same shape as before, sourced from orders.
        from app.services.event_dashboard_service import compute_revenue_report

        data = compute_revenue_report(db, event_id, event.currency)
    elif report_type == "cancellation":
        cancelled = [r for r in regs if r.status == "cancelled"]
        # also orders refund_requested
        try:
            from app.models.event_aux_models import EventOrder
            refunds = db.query(EventOrder).filter(EventOrder.event_id==event_id, EventOrder.status.in_(["refund_requested","refunded"])).all()
            by_reason = {}
            for o in refunds:
                by_reason[o.refund_reason or "unknown"] = by_reason.get(o.refund_reason or "unknown", 0) + 1
            data = {"total_cancelled": len(cancelled), "total_refunds": len(refunds), "by_reason": by_reason, "cancelled": [{"email": r.participant_email, "qr": r.qr_code} for r in cancelled[:20]]}
        except Exception:
            data = {"total_cancelled": len(cancelled), "cancelled": [{"email": r.participant_email} for r in cancelled[:20]]}
    elif report_type == "completion":
        total = len(regs)
        attended = sum(1 for r in regs if r.status=="attended")
        completion_rate = round(attended/total*100 if total else 0,2)
        data = {"total": total, "completed": attended, "completion_rate": completion_rate, "event_status": event.status, "is_completed": event.status=="completed"}
    else:
        by_status = {}
        for r in regs:
            by_status[r.status] = by_status.get(r.status, 0) + 1
        data = {"total_registrations": len(regs), "by_status": by_status}

    return {"event_id": str(event_id), "type": report_type, "data": data}


def get_event_summary_service(
    db: Session,
    enterprise_id: UUID | None = None,
    *,
    tenant_id: UUID | str | None = None,
    platform_wide: bool = False,
):
    """Aggregate dashboard for a tenant.

    Scope comes from the authenticated caller (``tenant_id``) — never from a request
    parameter. ``platform_wide=True`` (explicit, internal, Platform Super Admin only) is the
    only way to aggregate across tenants; omitting both is refused rather than defaulting to "all".
    """
    from sqlalchemy import func
    from app.models.event_aux_models import EventFeedback, EventRegistration
    from app.models.event_model import Event

    q = db.query(Event).filter(Event.is_deleted.is_(False))
    if tenant_id is not None:
        owned = event_tenant_clause(tenant_id)
        if owned is None:
            raise HTTPException(status_code=403, detail="Tenant could not be resolved for this caller")
        q = q.filter(owned)
    elif not platform_wide:
        raise HTTPException(status_code=403, detail="Tenant could not be resolved for this caller")
    if enterprise_id:
        # Narrowing only: combined with the tenant clause above, another tenant's enterprise yields nothing.
        q = q.filter(Event.enterprise_id == enterprise_id)

    # by_status
    status_rows = q.with_entities(Event.status, func.count(Event.id)).group_by(Event.status).all()
    by_status = {row[0]: row[1] for row in status_rows}
    total = sum(by_status.values())

    # by_category
    cat_rows = q.with_entities(Event.category, func.count(Event.id)).group_by(Event.category).all()
    by_category = {row[0]: row[1] for row in cat_rows if row[0]}

    # by_delivery_mode
    del_rows = q.with_entities(Event.delivery_mode, func.count(Event.id)).group_by(Event.delivery_mode).all()
    by_delivery_mode = {row[0]: row[1] for row in del_rows if row[0]}

    from datetime import datetime
    now = datetime.utcnow()
    upcoming = q.filter(Event.start_date > now).count()
    past = q.filter(Event.start_date <= now).count()

    event_ids = [e.id for e in q.all()]
    reg_count = 0
    attended_count = 0
    avg_rating = None
    if event_ids:
        reg_count = db.query(func.count(EventRegistration.id)).filter(EventRegistration.event_id.in_(event_ids)).scalar() or 0
        attended_count = db.query(func.count(EventRegistration.id)).filter(EventRegistration.event_id.in_(event_ids), EventRegistration.status == "attended").scalar() or 0
        # rating is String, cast attempt
        try:
            avg_rating = db.query(func.avg(EventFeedback.rating.cast(sa.Float))).filter(EventFeedback.event_id.in_(event_ids), EventFeedback.is_review.is_(True), EventFeedback.moderation_status == "approved").scalar()
            if avg_rating is not None:
                avg_rating = float(avg_rating)
        except Exception:
            pass

    return {"total_events": total, "by_status": by_status, "by_category": by_category, "by_delivery_mode": by_delivery_mode,
            "upcoming_events": upcoming, "past_events": past, "total_registrations": reg_count, "total_attended": attended_count, "average_rating": avg_rating}


def _resolve_auth_tenant_id(current_user: dict | None) -> str | None:
    if not current_user:
        return None
    return (
        current_user.get("tenant_id")
        or current_user.get("tenantId")
        or current_user.get("tenant_id_claim")
        or current_user.get("org_id")
        or current_user.get("organization_id")
    )


def _validate_payload_tenant_id(payload_tenant_id, auth_tenant_id):
    """Validate supplied tenant_id belongs to authenticated user. Raise 403 if mismatch."""
    if payload_tenant_id and auth_tenant_id and str(payload_tenant_id) != str(auth_tenant_id):
        raise HTTPException(status_code=403, detail="Supplied tenant_id does not belong to authenticated user")


def _template_owner_tenant(db: Session, tmpl) -> str | None:
    """Owning tenant of a template: its own tenant_id, else its Enterprise's tenant (legacy rows)."""
    if tmpl.tenant_id:
        return str(tmpl.tenant_id).strip().lower()
    if tmpl.enterprise_id:
        ent = db.query(Enterprise).filter(Enterprise.id == tmpl.enterprise_id).first()
        if ent is not None and ent.tenant_id:
            return str(ent.tenant_id).strip().lower()
    return None


def _assert_template_access(db: Session, tmpl, current_user: dict | None, access_token: str | None = None) -> str | None:
    """Fail-closed tenant isolation for templates; returns the caller's tenant (None for the platform).

    The caller's tenant is resolved from the token, then the database / identity service — a
    missing tenant claim is a denial, not "access to everything". A template with no
    resolvable owner is reachable only by an active Platform Super Admin.
    """
    if is_platform_super_admin(current_user):
        return None
    caller_tenant = resolve_caller_tenant_id(db, current_user, access_token=access_token)
    owner_tenant = _template_owner_tenant(db, tmpl)
    if not caller_tenant or not owner_tenant or caller_tenant != owner_tenant:
        raise HTTPException(status_code=403, detail="Template does not belong to your tenant")
    return caller_tenant


def _verify_enterprise_in_tenant(db: Session, enterprise_id, tenant_id) -> None:
    """403 when the Enterprise belongs to a different tenant than the caller's."""
    try:
        enterprise_uuid = UUID(str(enterprise_id))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid enterprise_id")
    ent = db.query(Enterprise).filter(Enterprise.id == enterprise_uuid).first()
    if ent is None:
        raise HTTPException(status_code=404, detail="Enterprise not found")
    if ent.tenant_id and str(ent.tenant_id).strip().lower() != str(tenant_id).strip().lower():
        raise HTTPException(status_code=403, detail="enterprise_id does not belong to your tenant")


def create_template_service(db: Session, payload: dict, current_user: dict | None = None, access_token: str | None = None):
    from app.models.event_aux_models import EventTemplate

    # The template is always created under the caller's own tenant. A tenant_id in the body is
    # only accepted when it equals it (never trusted on its own, even when the token lacks the claim).
    auth_tenant_id = resolve_caller_tenant_id(db, current_user, access_token=access_token)
    if not auth_tenant_id:
        raise HTTPException(status_code=403, detail="Tenant could not be resolved for this caller")
    _validate_payload_tenant_id(payload.get("tenant_id"), auth_tenant_id)
    tenant_id = auth_tenant_id

    enterprise_id = payload.get("enterprise_id")
    if enterprise_id:
        _verify_enterprise_in_tenant(db, enterprise_id, tenant_id)
    elif current_user:
        enterprise_id = current_user.get("enterprise_id") or current_user.get("enterpriseId")
        if not enterprise_id and current_user.get("tenant_slug"):
            try:
                ent = db.query(Enterprise).filter(Enterprise.slug == current_user.get("tenant_slug")).first()
                if ent:
                    enterprise_id = str(ent.id)
            except Exception:
                pass
        if enterprise_id:
            try:
                _verify_enterprise_in_tenant(db, enterprise_id, tenant_id)
            except HTTPException:
                enterprise_id = None  # a default that is not the caller's must not be attached

    from app.services.event_template_mapping import template_provenance
    provenance = template_provenance(db, payload)
    tmpl = EventTemplate(
        **provenance,
        name=payload.get("name", "Template"),
        template_data=payload.get("template_data", payload),
        tenant_id=UUID(str(tenant_id)),
        enterprise_id=UUID(str(enterprise_id)) if enterprise_id else None,
    )
    db.add(tmpl)
    db.commit()
    db.refresh(tmpl)
    return tmpl

# ---- Free/Paid: checkout / orders / refund. ----

def _resolve_ticket(event, ticket_type_id: str | None, db: Session | None = None):
    """The ticket a quote / checkout / walk-in will sell, or None for an unknown, stale or ineligible id.

    Thin wrapper over the shared resolver (app.utils.event_default_ticket.resolve_ticket_option): a configured
    Ticket Type id, the Base Price default-ticket id and "no id" (legacy single price) are told apart there.
    """
    from app.utils.event_default_ticket import resolve_ticket_option

    def base_price_enabled() -> bool:
        if db is None:
            return True
        # Current eligibility also needs Base Price to be enabled in the Event's Event Form version.
        from app.services.event_form_config_service import core_field_enabled

        return core_field_enabled(db, event.form_configuration_version_id, "price")

    return resolve_ticket_option(event, ticket_type_id, base_price_enabled).ticket

def _ticket_effective_price(ticket: dict, event) -> str:
    from datetime import datetime
    now = datetime.utcnow()
    # early-bird
    eb_price = ticket.get("early_bird_price")
    eb_until = ticket.get("early_bird_until")
    if eb_price and eb_until:
        try:
            # eb_until may be string
            from datetime import datetime as _dt
            dt = _dt.fromisoformat(str(eb_until).replace("Z", ""))
            if now <= dt:
                return str(eb_price)
        except Exception:
            pass
    if ticket.get("promo_price"):
        return str(ticket["promo_price"])
    return str(ticket.get("price", event.price or "0"))

def create_event_checkout_service(db: Session, event_id: UUID, payload, current_user: dict | None = None, access_token: str | None = None):
    import uuid
    from app.models.event_aux_models import EventOrder, EventRegistration, EventWaitlist
    from app.models.event_model import Event
    import sqlalchemy as sa
    from sqlalchemy.exc import IntegrityError
    from datetime import datetime
    from decimal import Decimal

    # Normalize email as established in Phase A
    participant_email = payload.participant_email.strip().lower()

    event = _get_event_or_404(db, event_id)
    if event.status in ["cancelled", "completed", "archived", "suspended"]:
        raise HTTPException(status_code=400, detail=f"Checkout closed — event is {event.status}")
    if event.status not in ["published"]:
        raise HTTPException(status_code=400, detail=f"Event not open for checkout (status: {event.status})")
    
    # Registration window enforcement (same as free registration)
    from app.utils.event_utils import validate_registration_window
    validate_registration_window(event)
    
    ticket = _resolve_ticket(event, payload.ticket_type_id, db)
    if payload.ticket_type_id and not ticket:
        raise HTTPException(status_code=404, detail="Ticket type not found")

    # Phase 2.8: validate + price meal/accommodation selections BEFORE taking the Event row lock — pure
    # validation (unknown/retired/duplicate/window/currency) never needs the lock, so bad input fails fast.
    from app.services.event_option_pricing_service import (
        assert_capacity_available, persist_line_items, resolve_priced_selections,
    )
    price = _ticket_effective_price(ticket or {}, event)
    try:
        ticket_subtotal_decimal = (Decimal(price) * payload.quantity).quantize(Decimal("0.01"))
    except Exception:
        # Preserve the legacy malformed-price fallback below while ensuring a
        # free/fallback ticket does not impose a currency on paid add-ons.
        ticket_subtotal_decimal = Decimal("0.00")
    ticket_currency = (
        ticket.get("currency") or event.currency if isinstance(ticket, dict) else (event.currency or _base_currency())
    ) or _base_currency()
    ticket_currency = str(ticket_currency).strip().upper()
    priced_options = resolve_priced_selections(
        event,
        meal_selections=getattr(payload, "meal_selections", None),
        accommodation_selections=getattr(payload, "accommodation_selections", None),
        ticket_currency=ticket_currency if ticket_subtotal_decimal > 0 else None,
    )

    # Phase 2.8: grand total = ticket + meal + accommodation. A free ticket (ticket_subtotal 0) with paid extras still
    # produces a payable order — "free event" is a ticket-price concept, not a total-due one.
    currency = priced_options.currency or ticket_currency
    grand_total_decimal = (
        ticket_subtotal_decimal + priced_options.meal_subtotal + priced_options.accommodation_subtotal
    ).quantize(Decimal("0.01"))
    amount = str(grand_total_decimal)
    needs_payment = event_holds.required(payload.payment_provider, grand_total_decimal)
    meal_ids = [line.option_id for line in priced_options.meal_lines]
    accommodation_ids = [line.option_id for line in priced_options.accommodation_lines]
    event_holds.expire_stale(db, event_id)          # before the lock: it commits

    try:
        # capacity per ticket type — lock Event row to prevent race
        db.query(Event).filter(Event.id == event_id).with_for_update().first()
        
        # Duplicate registration protection (Phase A rule)
        existing_reg = db.query(EventRegistration).filter(
            EventRegistration.event_id == event_id,
            sa.func.lower(EventRegistration.participant_email) == participant_email,
            EventRegistration.status.in_(["confirmed", "attended"])
        ).first()
        
        if existing_reg:
            raise HTTPException(status_code=409, detail="Participant is already registered for this event.")

        held = event_holds.current(db, event_id, participant_email) if event_holds.enabled() else None
        if held:
            held_order, held_reg = held
            own = ((current_user or {}).get("email") or "").strip().lower() == participant_email
            if not own and not _is_owning_staff(db, event, current_user or {}, access_token):
                raise HTTPException(status_code=409, detail="A payment is already pending for this participant.")
            if needs_payment and event_holds.same_purchase(
                    held_order, held_reg, ticket_type_id=payload.ticket_type_id, quantity=payload.quantity, amount=amount,
                    currency=currency, meals=meal_ids, accommodation=accommodation_ids):
                db.commit()                                  # releases the lock; the same unpaid order is paid, not a second one
                db.refresh(held_order)
                return held_order
            if event_holds.payment_in_flight(db, held_order):
                raise HTTPException(status_code=409, detail="A payment for this participant's order is being processed.")
            event_holds.release(db, held_order, held_reg, "cancelled", offer="payment_pending")    # the selection changed

        if ticket and ticket.get("capacity"):
            try:
                cap = int(float(str(ticket["capacity"]).strip()))
                # One purchase creates one order AND one registration — count each seat once.
                cnt = _seats_taken(db, event_id, payload.ticket_type_id)
                if cnt + payload.quantity > cap:
                    raise HTTPException(status_code=400, detail=f"Ticket type at capacity ({cap})")
            except ValueError:
                pass

        # Phase 2.8: meal/accommodation capacity — same row lock as ticket capacity above, so this is
        # serialized against concurrent purchases of the same option exactly like tickets already are.
        assert_capacity_available(db, event, priced_options)

        # Waitlist offer processing
        waitlist_entry = None
        waitlist_id = getattr(payload, "waitlist_id", None)
        if waitlist_id:
            # Scoped to THIS event: an offer for another event must never unlock a seat here.
            waitlist_entry = db.query(EventWaitlist).filter(
                EventWaitlist.id == waitlist_id,
                EventWaitlist.event_id == event_id,
            ).with_for_update().first()
            if not waitlist_entry:
                raise HTTPException(status_code=404, detail="Waitlist entry not found")
            if waitlist_entry.participant_email.strip().lower() != participant_email:
                raise HTTPException(status_code=403, detail="Waitlist offer belongs to another user")
            if waitlist_entry.status != "payment_pending":
                raise HTTPException(status_code=400, detail="Waitlist offer is not valid for payment")
            if waitlist_entry.payment_offer_expires_at and waitlist_entry.payment_offer_expires_at < datetime.utcnow():
                raise HTTPException(status_code=400, detail="Waitlist payment offer has expired")
        else:
            # Enforce overall event capacity for normal public checkout
            if event.capacity:
                try:
                    max_capacity = int(float(str(event.capacity).strip()))
                    current_count = _seats_taken(db, event_id)
                    if current_count + payload.quantity > max_capacity:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Event is at full capacity ({max_capacity} participants). Please join waitlist."
                        )
                except ValueError:
                    pass
        # Unpaid until POST /payments is verified; otherwise (free, collected by the merchant, or the switch off) confirmed at once.
        order_state = "pending" if needs_payment else "confirmed"
        order = EventOrder(
            event_id=event_id,
            participant_name=payload.participant_name,
            participant_email=participant_email, # Normalized email
            ticket_type_id=payload.ticket_type_id,
            quantity=str(payload.quantity),
            amount=amount,
            currency=currency,
            payment_status=order_state,
            status=order_state,
            payment_provider=payload.payment_provider or "marketplace",
            ticket_subtotal=str(ticket_subtotal_decimal),
            meal_subtotal=str(priced_options.meal_subtotal),
            accommodation_subtotal=str(priced_options.accommodation_subtotal),
        )
        db.add(order)
        db.flush() # Secure order details without committing

        # also create registration for attendance tracking (Atomic with order)
        reg = EventRegistration(
            event_id=event_id,
            participant_name=payload.participant_name,
            participant_email=participant_email, # Normalized email
            ticket_type_id=payload.ticket_type_id,
            status=event_holds.PENDING if needs_payment else "confirmed",
            qr_code=None if needs_payment else str(uuid.uuid4())[:12].upper(),      # the ticket exists once it is paid
            meal_selections=meal_ids or None,
            accommodation_selections=accommodation_ids or None,
        )
        from app.services.event_registration_identity import stamp_registration
        stamp_registration(reg, current_user, access_token)
        db.add(reg)
        db.flush()

        # Phase 2.8: one immutable snapshot row per purchased meal/accommodation option.
        persist_line_items(db, event_id=event_id, registration_id=reg.id, order_id=order.id, priced=priced_options)

        # If checked out via waitlist offer, fulfill it
        if waitlist_entry:
            waitlist_entry.status = "promoted"
            waitlist_entry.registration_id = reg.id

        # Commit BOTH order and registration (and waitlist update) atomically
        db.commit()
        db.refresh(order)
        
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as e:
        db.rollback()
        logger.error(f"IntegrityError during checkout: {e}")
        # Triggers if race condition bypasses select for unique index
        raise HTTPException(status_code=409, detail="Participant is already registered for this event.")
    except Exception as e:
        db.rollback()
        logger.error(f"Unexpected error during checkout: {e}")
        raise HTTPException(status_code=500, detail="An error occurred during checkout processing.")

    if needs_payment:
        return order          # confirmations and invitations follow the verified payment (payment_payables.after_paid)

    try:
        from app.services.notification_triggers import notify_payment_success
        notify_payment_success(db, event, order)
    except Exception as e:
        logger.warning(f"Failed to send checkout notification: {e}")
    from app.services import scheduling_sync
    scheduling_sync.event_changed(event_id)
    return order


def get_checkout_quote_service(db: Session, event_id: UUID, payload) -> dict:
    """The authoritative price breakdown checkout would charge for this ticket + meal/accommodation selection.
    A pure preview: no registration, order, or line item is created, and no row lock is taken — this is
    advisory, not a reservation. The SAME capacity/pricing rules are re-applied, authoritatively and under
    lock, at actual checkout (create_event_checkout_service); a quote can go stale between the two calls, same
    as any other price preview. Reuses the SAME resolve_priced_selections/assert_capacity_available/
    compute_totals functions checkout itself uses — see event_option_pricing_service.
    """
    from decimal import Decimal
    from app.services.event_option_pricing_service import assert_capacity_available, compute_totals, resolve_priced_selections

    event = _get_event_or_404(db, event_id)
    if event.status in ["cancelled", "completed", "archived", "suspended"]:
        raise HTTPException(status_code=400, detail=f"Checkout closed — event is {event.status}")
    if event.status not in ["published"]:
        raise HTTPException(status_code=400, detail=f"Event not open for checkout (status: {event.status})")

    from app.utils.event_utils import validate_registration_window
    validate_registration_window(event)

    ticket = _resolve_ticket(event, payload.ticket_type_id, db)
    if payload.ticket_type_id and not ticket:
        raise HTTPException(status_code=404, detail="Ticket type not found")

    ticket_currency = (
        ticket.get("currency") or event.currency if isinstance(ticket, dict) else (event.currency or _base_currency())
    ) or _base_currency()
    ticket_currency = str(ticket_currency).strip().upper()
    price = _ticket_effective_price(ticket or {}, event)
    try:
        ticket_subtotal = (Decimal(price) * payload.quantity).quantize(Decimal("0.01"))
    except Exception:
        ticket_subtotal = Decimal("0.00")
    priced_options = resolve_priced_selections(
        event, meal_selections=payload.meal_selections, accommodation_selections=payload.accommodation_selections,
        ticket_currency=ticket_currency if ticket_subtotal > 0 else None,
    )
    assert_capacity_available(db, event, priced_options)  # advisory (no lock) — see docstring

    return compute_totals(ticket_subtotal, priced_options, currency=priced_options.currency or ticket_currency)


def get_event_orders_service(db: Session, event_id: UUID):
    from app.models.event_aux_models import EventOrder
    _get_event_or_404(db, event_id)
    return db.query(EventOrder).filter(EventOrder.event_id==event_id).order_by(EventOrder.created_at.desc()).all()

def create_event_refund_service(
    db: Session,
    event_id: UUID,
    reg_id: UUID,
    payload,
    current_user: dict | None = None,
    access_token: str | None = None,
    staff_verified: bool = False,
):
    """Request a refund for an order (paid) or cancel a registration (free).

    Authorization: the participant themself (case-insensitive email) or staff who own the Event.
    ``staff_verified`` is set only by routes whose dependency already proved ownership.
    """
    from app.models.event_aux_models import EventOrder, EventRegistration
    event = _get_event_or_404(db, event_id)
    actor = _actor_id(current_user)
    reason = payload.reason if payload and getattr(payload, "reason", None) else None
    # Try order first, then registration
    order = db.query(EventOrder).filter(EventOrder.event_id==event_id, EventOrder.id==reg_id).first()
    if order:
        _authorize_participant_or_staff(
            db, event, order.participant_email, current_user,
            access_token=access_token, staff_verified=staff_verified,
            forbidden_detail="Not authorized to refund this order",
        )
        if order.status in ("refunded",):
            raise HTTPException(status_code=400, detail="Already refunded")
        if order.payment_status == "refunded":
            raise HTTPException(status_code=400, detail="Already refunded")
        if order.status in ("pending", "expired"):
            raise HTTPException(status_code=400, detail="This order has not been paid, so there is nothing to refund")
        # if attended, no refund per spec
        # check registration attended
        reg = db.query(EventRegistration).filter(EventRegistration.event_id==event_id, EventRegistration.participant_email==order.participant_email, EventRegistration.status=="attended").first()
        if reg:
            raise HTTPException(status_code=400, detail="Cannot refund after attendance (checked-in)")
        previous = order.status
        order.status = "refund_requested"
        order.payment_status = "refund_requested"
        order.refund_reason = reason
        _log_audit(
            db, event_id, "refund",
            {"order_id": str(order.id), "status": previous},
            {"order_id": str(order.id), "status": "refund_requested"},
            changed_by=actor, notes=reason, commit=False,
        )
        db.commit(); db.refresh(order)
        try:
            from app.services.notification_triggers import notify_refund_status
            notify_refund_status(db, event, order, "refund_requested")
        except Exception:
            pass
        return order
    # fallback: registration refund/cancel
    reg = db.query(EventRegistration).filter(EventRegistration.id==reg_id, EventRegistration.event_id==event_id).first()
    if not reg:
        raise HTTPException(status_code=404, detail="Registration/Order not found")
    _authorize_participant_or_staff(
        db, event, reg.participant_email, current_user,
        access_token=access_token, staff_verified=staff_verified,
        forbidden_detail="Not authorized to refund this registration",
    )
    if reg.status == "attended":
        raise HTTPException(status_code=400, detail="Cannot refund after attendance")
    if reg.status != "cancelled":
        # A paid registration's order must not be left looking settled: record the refund request on it.
        paid_order = _linked_order_for_registration(db, reg)
        if paid_order is not None and paid_order.status == "confirmed":
            paid_order.status = "refund_requested"
            paid_order.payment_status = "refund_requested"
            paid_order.refund_reason = reason
        _cancel_registration_and_release_seat(db, event, reg, actor=actor, audit_action="refund", notes=reason)
    db.commit()
    try:
        from app.services.notification_triggers import notify_refund_status
        notify_refund_status(db, event, reg, "refund_requested")
    except Exception:
        pass
    return {"message": "Refund requested", "registration_id": str(reg.id), "status": reg.status}


# ---- EventCategory CRUD ----


def create_event_category_service(db: Session, payload):
    from app.models.event_aux_models import EventCategory

    name = payload.name.strip()
    existing = db.query(EventCategory).filter(EventCategory.name == name).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Category '{name}' already exists")
    if payload.parent_id:
        parent = db.query(EventCategory).filter(EventCategory.id == payload.parent_id).first()
        if not parent:
            raise HTTPException(status_code=404, detail="Parent category not found")
    cat = EventCategory(name=name, parent_id=payload.parent_id, description=payload.description)
    db.add(cat)
    db.commit()
    db.refresh(cat)
    return cat


def list_event_categories_service(db: Session):
    from app.models.event_aux_models import EventCategory
    return db.query(EventCategory).order_by(EventCategory.name).all()


def update_event_category_service(db: Session, category_id: UUID, payload):
    from app.models.event_aux_models import EventCategory

    cat = db.query(EventCategory).filter(EventCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    if payload.name is not None:
        new_name = payload.name.strip()
        dup = db.query(EventCategory).filter(EventCategory.name == new_name, EventCategory.id != category_id).first()
        if dup:
            raise HTTPException(status_code=400, detail=f"Category '{new_name}' already exists")
        cat.name = new_name
    if payload.description is not None:
        cat.description = payload.description
    db.commit()
    db.refresh(cat)
    return cat


def delete_event_category_service(db: Session, category_id: UUID):
    from app.models.event_aux_models import EventCategory

    cat = db.query(EventCategory).filter(EventCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    # Check if any subcategories exist
    child_count = db.query(EventCategory).filter(EventCategory.parent_id == category_id).count()
    if child_count > 0:
        raise HTTPException(status_code=400, detail=f"Cannot delete: category has {child_count} subcategories. Delete subcategories first.")
    db.delete(cat)
    db.commit()
    return {"message": "Category deleted"}


# ---- Template CRUD (add update/delete) ----


def get_template_service(db: Session, template_id: UUID, current_user: dict | None = None, access_token: str | None = None):
    from app.models.event_aux_models import EventTemplate
    tmpl = db.query(EventTemplate).filter(EventTemplate.id == template_id).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")
    _assert_template_access(db, tmpl, current_user, access_token)
    return tmpl


def update_template_service(db: Session, template_id: UUID, payload: dict, current_user: dict | None = None, access_token: str | None = None):
    from app.models.event_aux_models import EventTemplate
    tmpl = db.query(EventTemplate).filter(EventTemplate.id == template_id).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")
    _assert_template_access(db, tmpl, current_user, access_token)
    from app.services.event_template_mapping import template_provenance
    provenance = template_provenance(db, payload, tmpl)
    for key, value in provenance.items():
        setattr(tmpl, key, value)
    if "name" in payload:
        tmpl.name = payload["name"]
    if "template_data" in payload:
        tmpl.template_data = payload["template_data"]
    db.commit()
    db.refresh(tmpl)
    return tmpl


def delete_template_service(db: Session, template_id: UUID, current_user: dict | None = None, access_token: str | None = None):
    from app.models.event_aux_models import EventTemplate
    tmpl = db.query(EventTemplate).filter(EventTemplate.id == template_id).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")
    _assert_template_access(db, tmpl, current_user, access_token)
    db.delete(tmpl)
    db.commit()
    return {"message": "Template deleted"}


# ---- Batch Check-in ----


def _actor_uuid(current_user: dict | None):
    """The acting user's id as a UUID for ``checked_in_by`` (None when absent or not a UUID)."""
    from uuid import UUID as _UUID

    if not current_user or not current_user.get("id"):
        return None
    try:
        return _UUID(str(current_user["id"]))
    except (ValueError, AttributeError):
        return None


def _validate_session_for_event(event, session_id: str | None) -> None:
    """A session_id supplied to check-in must be one of the Event's own embedded sessions."""
    if not session_id or event is None:
        return
    known = {str(item.get("id")) for item in (event.sessions or []) if isinstance(item, dict) and item.get("id")}
    if str(session_id) not in known:
        raise HTTPException(status_code=400, detail="session_id does not belong to this event")


def _registration_is_refunded(db: Session, reg) -> bool:
    """True when the order that paid for ``reg`` has been refunded (covers rows refunded before
    approval started cancelling the registration)."""
    order = _linked_order_for_registration(db, reg)
    return order is not None and (order.status == "refunded" or order.payment_status == "refunded")


def batch_checkin_service(db: Session, event_id: UUID, participants: list, current_user: dict | None = None):
    from datetime import datetime
    from app.models.event_aux_models import EventRegistration
    from app.models.event_model import Event as Ev

    _get_event_or_404(db, event_id)
    ev_chk = db.query(Ev).filter(Ev.id == event_id).first()
    if ev_chk and ev_chk.status in ["cancelled", "completed", "archived", "suspended"]:
        raise HTTPException(status_code=400, detail=f"Cannot check-in: event is {ev_chk.status}")

    actor_uuid = _actor_uuid(current_user)
    actor = _actor_id(current_user)
    results = []
    succeeded = 0
    failed = 0
    for item in participants:
        reg = None
        if item.registration_id:
            reg = db.query(EventRegistration).filter(
                EventRegistration.id == item.registration_id,
                EventRegistration.event_id == event_id
            ).first()
        elif item.qr_code:
            reg = db.query(EventRegistration).filter(
                EventRegistration.qr_code == item.qr_code,
                EventRegistration.event_id == event_id
            ).first()
        if not reg:
            results.append({
                "registration_id": item.registration_id or item.qr_code,
                "status": "failed",
                "message": "Registration not found"
            })
            failed += 1
            continue
        try:
            _validate_session_for_event(ev_chk, item.session_id)
        except HTTPException as exc:
            results.append({
                "registration_id": reg.id,
                "participant_name": reg.participant_name,
                "participant_email": reg.participant_email,
                "status": "failed",
                "message": exc.detail,
            })
            failed += 1
            continue
        if reg.status == "cancelled":
            results.append({
                "registration_id": reg.id,
                "participant_name": reg.participant_name,
                "participant_email": reg.participant_email,
                "status": "failed",
                "message": "Registration is cancelled"
            })
            failed += 1
            continue
        if reg.status in event_holds.UNPAID:
            results.append({
                "registration_id": reg.id,
                "participant_name": reg.participant_name,
                "participant_email": reg.participant_email,
                "status": "failed",
                "message": "Registration is not paid"
            })
            failed += 1
            continue
        if reg.status == "attended":
            results.append({
                "registration_id": reg.id,
                "participant_name": reg.participant_name,
                "participant_email": reg.participant_email,
                "status": "already_checked_in",
                "checked_in_at": reg.checked_in_at.isoformat() if reg.checked_in_at else None,
                "message": "Already checked in"
            })
            succeeded += 1
            continue
        if _registration_is_refunded(db, reg):
            results.append({
                "registration_id": reg.id,
                "participant_name": reg.participant_name,
                "participant_email": reg.participant_email,
                "status": "failed",
                "message": "Registration was refunded"
            })
            failed += 1
            continue
        reg.status = "attended"
        reg.checked_in_at = datetime.utcnow()
        reg.checked_in_by = actor_uuid  # the operator who ran the batch
        if item.session_id:
            reg.session_id = item.session_id
        _log_audit(
            db, event_id, "batch_check_in", None,
            {"registration_id": str(reg.id), "participant_email": reg.participant_email, "session_id": item.session_id},
            changed_by=actor, commit=False,
        )
        results.append({
            "registration_id": reg.id,
            "participant_name": reg.participant_name,
            "participant_email": reg.participant_email,
            "status": "attended",
            "checked_in_at": reg.checked_in_at.isoformat(),
            "message": "Checked in"
        })
        succeeded += 1
    db.commit()
    return {"total": len(participants), "succeeded": succeeded, "failed": failed, "results": results}


# ---- Waitlist Auto-Promote ----


def cancel_registration_service(db: Session, event_id: UUID, reg_id: UUID, current_user: dict, access_token: str | None = None,
                                reason: str | None = None):
    """Cancel a registration: by the participant themself or by staff who own the Event.

    The business cancelling one attendee ("Cancelled by Merchant") must give a reason. The seat is released, the attendee's QR stops
    working, the order is fully refunded when it was paid online (an unpaid one is closed, one paid outside the payments module is marked
    refund_requested) and the attendee is told why. Other attendees and the Event itself are not affected."""
    from datetime import datetime

    from app.models.event_aux_models import EventRegistration

    reg = db.query(EventRegistration).filter(EventRegistration.id == reg_id, EventRegistration.event_id == event_id).first()
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")
    event = get_event_by_id(db, event_id)
    _authorize_participant_or_staff(
        db, event, reg.participant_email, current_user,
        access_token=access_token, forbidden_detail="Not authorized to cancel this registration",
    )
    user_email = ((current_user or {}).get("email") or "").strip().lower()
    by_customer = bool(user_email) and user_email == (reg.participant_email or "").strip().lower()
    reason = (reason or "").strip() or None
    if not by_customer and not reason:
        raise HTTPException(status_code=422, detail={"code": "CANCELLATION_REASON_REQUIRED",
                                                     "message": "Enter the reason for cancelling this registration. The attendee will see it"})
    if reg.status == "attended":
        raise HTTPException(status_code=400, detail="Cannot cancel: already attended (use refund flow)")
    if reg.status == "cancelled":
        return {"message": "Registration already cancelled", "cancelled_by": cancelled_by_label(reg)}
    reg.cancel_reason, reg.cancelled_at = reason, datetime.utcnow()
    reg.cancelled_by, reg.cancelled_by_role = _actor_id(current_user), "customer" if by_customer else "merchant"
    if event is not None:
        _cancel_registration_and_release_seat(db, event, reg, actor=_actor_id(current_user), audit_action="registration_cancel",
                                              notes=None if by_customer else f"Cancelled by the organizer: {reason}")
    else:  # orphaned registration of a removed event: nothing to promote into
        reg.status = "cancelled"
    db.commit()
    refund = None
    if not by_customer and event is not None:
        refund = _settle_order_after_merchant_cancel(db, _linked_order_for_registration(db, reg), f"Registration cancelled by the organizer: {reason}")
    if event is not None:
        try:
            from app.services.notification_triggers import notify_single_cancellation
            notify_single_cancellation(db, event, reg, reason=None if by_customer else reason, by_organizer=not by_customer)
        except Exception:
            logger.warning("Cancellation notification failed for registration %s", reg_id, exc_info=True)
    if event is not None:
        from app.services import scheduling_sync
        scheduling_sync.event_changed(event.id)   # the attendee's invitation is cancelled
    return {"message": "Registration cancelled", "cancelled_by": cancelled_by_label(reg), "cancel_reason": reg.cancel_reason, "refund": refund}


def cancelled_by_label(reg) -> str | None:
    """cancelled_by_customer | cancelled_by_merchant | cancelled_by_system (null for a registration cancelled before this was recorded)."""
    if getattr(reg, "status", None) != "cancelled" or not getattr(reg, "cancelled_by_role", None):
        return None
    return f"cancelled_by_{reg.cancelled_by_role}"


def _settle_order_after_merchant_cancel(db: Session, order, reason: str) -> dict | None:
    """After the business cancelled: an online payment is refunded in full; an unpaid order is closed; an order paid outside the payments
    module is marked refund_requested so the business refunds it (POST /events/{id}/orders/{order_id}/refund)."""
    if order is None or order.status in ("cancelled", "refunded"):
        return None
    from decimal import Decimal

    from app.services import booking_refunds

    try:
        refund = booking_refunds.refund_purchase(db, "event_order", order.id, reason=reason)
        if refund is None:
            paid = Decimal(str(order.amount or "0")) > 0
            if order.payment_status in ("pending", "failed"):
                order.status, order.payment_status = "cancelled", "cancelled"
            elif paid and order.payment_status != "refunded":
                order.status, order.refund_reason = "refund_requested", reason[:500]
            else:
                order.status = "cancelled"
        else:
            order.refund_reason = reason[:500]
        db.commit()
        return refund
    except Exception:
        db.rollback()
        logger.exception("could not settle event order %s after a cancellation", order.id)
        return None


def cancel_all_registrations(db: Session, event, *, reason: str | None, actor: str | None) -> dict:
    """The whole Event is cancelled: every active registration is cancelled (by the organizer, with the reason), seat holds and waitlist
    offers are released, open payments are closed and paid orders refunded. Attendance already recorded is kept."""
    from datetime import datetime

    from app.models.event_aux_models import EventOrder, EventRegistration, EventWaitlist

    reason = (reason or "").strip() or "The event was cancelled"
    now = datetime.utcnow()
    regs = db.query(EventRegistration).filter(EventRegistration.event_id == event.id,
                                              EventRegistration.status.in_(("confirmed", event_holds.PENDING))).all()
    for reg in regs:
        reg.status, reg.cancel_reason, reg.cancelled_at, reg.cancelled_by, reg.cancelled_by_role = "cancelled", reason, now, actor, "merchant"
    waiting = db.query(EventWaitlist).filter(EventWaitlist.event_id == event.id, EventWaitlist.status.in_(("waiting", "payment_pending"))).all()
    for entry in waiting:
        entry.status = "cancelled"
    _log_audit(db, event.id, "event_cancel_registrations", None, {"registrations_cancelled": len(regs), "waitlist_closed": len(waiting), "reason": reason},
               changed_by=actor, notes=reason, commit=False)
    db.commit()
    orders = db.query(EventOrder).filter(EventOrder.event_id == event.id, EventOrder.status.in_(("confirmed", "pending"))).all()
    refunds = [r for r in (_settle_order_after_merchant_cancel(db, order, f"Event cancelled: {reason}") for order in orders) if r]
    return {"registrations_cancelled": len(regs), "waitlist_closed": len(waiting), "orders": len(orders), "refunds": len(refunds)}


def _try_promote_from_waitlist(db: Session, event_id: UUID, event=None):
    """If a seat has opened, promote the oldest waiting entry (FIFO).

    Free event -> a confirmed registration is created. Paid event (top-level price OR ticket types)
    -> the entry becomes ``payment_pending`` with a 15-minute offer redeemed through checkout
    (``waitlist_id``); ``expire_waitlist_offer_task`` releases it and offers the next person.
    Only flushes — the caller owns the transaction. Seats already promised to a live payment offer
    count as taken, so repeated triggers can never offer more seats than exist.
    """
    import uuid
    from datetime import datetime, timedelta
    from app.models.event_aux_models import EventRegistration, EventWaitlist

    if event is None:
        event = get_event_by_id(db, event_id)
    # Never promote into an event that is not open (cancelled/suspended/completed/archived/draft).
    if event is None or event.status != "published" or not event.capacity:
        return
    try:
        max_capacity = int(float(str(event.capacity).strip()))
    except ValueError:
        return

    live_offers = db.query(EventWaitlist).filter(
        EventWaitlist.event_id == event_id,
        EventWaitlist.status == "payment_pending",
        sa.or_(
            EventWaitlist.payment_offer_expires_at.is_(None),
            EventWaitlist.payment_offer_expires_at > datetime.utcnow(),
        ),
    ).count()
    if _seats_taken(db, event_id) + live_offers >= max_capacity:
        return

    # Lock the oldest waitlist entry using with_for_update(skip_locked=True)
    next_in_line = (
        db.query(EventWaitlist)
        .filter(EventWaitlist.event_id == event_id, EventWaitlist.status == "waiting")
        .order_by(EventWaitlist.created_at.asc())
        .with_for_update(skip_locked=True)
        .first()
    )

    if not next_in_line:
        return

    # Verify they don't already have a confirmed registration (Phase A check)
    existing_reg = db.query(EventRegistration).filter(
        EventRegistration.event_id == event_id,
        sa.func.lower(EventRegistration.participant_email) == next_in_line.participant_email.strip().lower(),
        EventRegistration.status.in_(["confirmed", "attended"])
    ).first()

    if existing_reg:
        # If they somehow registered already, just mark waitlist as left and abort promotion
        next_in_line.status = "left"
        db.flush()
        return

    if _event_is_paid(event):
        # Set payment offer
        next_in_line.status = "payment_pending"
        next_in_line.payment_offer_expires_at = datetime.utcnow() + timedelta(minutes=15)
        _log_audit(
            db, event_id, "waitlist_offer", None,
            {"waitlist_id": str(next_in_line.id), "participant_email": next_in_line.participant_email, "expires_at": next_in_line.payment_offer_expires_at},
            changed_by="system:waitlist", commit=False,
        )
        db.flush()

        # We must trigger celery task in a way that respects the current transaction.
        # It's better for the caller to commit, but if we dispatch now it might run before commit.
        # But 15 minutes is plenty of time for the commit to finish.
        try:
            from app.tasks.event_tasks import expire_waitlist_offer_task
            expire_waitlist_offer_task.apply_async(
                args=[str(next_in_line.id)],
                countdown=15 * 60
            )
        except Exception:
            pass

        # Notify the person of the payment offer (notify_generic never existed, so this used to be
        # silently skipped by the broad except below — the offer was made but nobody was told).
        try:
            from app.services.notification_triggers import _safe_notify
            _safe_notify(
                db,
                "Spot Available!",
                f"A spot is now available for {event.title}. Complete payment within 15 minutes to secure your place.",
                "event_waitlist_offer",
                event.tenant_id,
                {"event_id": str(event_id), "waitlist_id": str(next_in_line.id)},
                participant_email=next_in_line.participant_email,
                channels=["in_app", "push", "email"],
            )
        except Exception:
            logger.warning("Waitlist offer notification failed for %s", next_in_line.participant_email, exc_info=True)

    else:
        # Auto-promote (Free flow)
        reg = EventRegistration(
            event_id=event_id,
            participant_name=next_in_line.participant_name,
            participant_email=next_in_line.participant_email,
            status="confirmed",
            qr_code=str(uuid.uuid4())[:12].upper(),
        )
        db.add(reg)
        db.flush() # ensure reg.id is available

        # Update waitlist entry instead of deleting
        next_in_line.status = "promoted"
        next_in_line.registration_id = reg.id
        _log_audit(
            db, event_id, "waitlist_promoted", None,
            {"waitlist_id": str(next_in_line.id), "registration_id": str(reg.id), "participant_email": next_in_line.participant_email},
            changed_by="system:waitlist", commit=False,
        )
        db.flush()

        # The caller manages the db.commit() for the transaction.

        # Notify
        try:
            from app.services.notification_triggers import notify_registration_confirmation
            notify_registration_confirmation(db, event, reg)
        except Exception:
            pass


# ---- Event Auto-Complete ----


def auto_complete_past_events_service(
    db: Session,
    enterprise_id: UUID | None = None,
    *,
    tenant_id: UUID | str | None = None,
    current_user: dict | None = None,
):
    """Transition published events past their end_date to completed.

    ``tenant_id`` (the caller's tenant) restricts the sweep to that tenant's events; only a
    Platform Super Admin call leaves it ``None`` and sweeps every tenant.
    """
    from app.models.event_model import Event as Ev
    from datetime import datetime
    now = datetime.utcnow()
    q = db.query(Ev).filter(
        Ev.status == "published",
        Ev.end_date < now,
        Ev.is_deleted.is_(False)
    )
    if tenant_id is not None:
        owned = event_tenant_clause(tenant_id)
        if owned is None:
            raise HTTPException(status_code=403, detail="Tenant could not be resolved for this caller")
        q = q.filter(owned)
    if enterprise_id:
        q = q.filter(Ev.enterprise_id == enterprise_id)
    events = q.all()
    updated = 0
    for ev in events:
        previous = ev.status
        ev.status = "completed"
        _log_audit(db, ev.id, "auto_complete", {"status": previous}, {"status": "completed"}, changed_by=_actor_id(current_user), commit=False)
        updated += 1
    if updated:
        db.commit()
    return {"auto_completed": updated}


# ---- Check-in / Uncheck-in / Check-out / QR Validation ----


def _find_registration(db: Session, event_id: UUID, registration_id: UUID | None, qr_code: str | None):
    """Find a registration by ID or QR code within an event."""
    from app.models.event_aux_models import EventRegistration

    if registration_id:
        reg = db.query(EventRegistration).filter(
            EventRegistration.id == registration_id,
            EventRegistration.event_id == event_id,
        ).first()
    elif qr_code:
        reg = db.query(EventRegistration).filter(
            EventRegistration.qr_code == qr_code,
            EventRegistration.event_id == event_id,
        ).first()
    else:
        raise HTTPException(status_code=400, detail="registration_id or qr_code is required")
    return reg


def check_in_service(db: Session, event_id: UUID, payload, current_user: dict | None = None, *, commit: bool = True):
    """Check-in a participant by registration_id or qr_code.

    ``commit=False`` only stages the check-in (and its audit row) in the caller's transaction, so a caller that
    also created the registration (walk-in) can commit everything atomically. The default is unchanged.
    """
    from app.models.event_aux_models import EventRegistration
    from app.models.event_model import Event as Ev
    from app.schemas.event_schema import EventCheckInResponse

    reg = _find_registration(db, event_id, payload.registration_id, payload.qr_code)
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")

    ev_chk = db.query(Ev).filter(Ev.id == event_id).first()
    if ev_chk and ev_chk.status in ["cancelled", "completed", "archived", "suspended"]:
        raise HTTPException(status_code=400, detail=f"Cannot check-in: event is {ev_chk.status}")
    _validate_session_for_event(ev_chk, payload.session_id)
    if reg.status in event_holds.UNPAID:
        raise HTTPException(status_code=400, detail="Cannot check-in: registration is not paid")
    if reg.status == "cancelled":
        raise HTTPException(status_code=400, detail="Cannot check-in: registration is cancelled")
    if reg.status == "attended":
        return EventCheckInResponse(
            message="Already checked in",
            registration_id=reg.id,
            participant_name=reg.participant_name,
            participant_email=reg.participant_email,
            status=reg.status,
            checked_in_at=reg.checked_in_at.isoformat() if reg.checked_in_at else None,
            session_id=payload.session_id,
        )
    if _registration_is_refunded(db, reg):
        raise HTTPException(status_code=400, detail="Cannot check-in: registration was refunded")

    reg.status = "attended"
    reg.checked_in_at = datetime.utcnow()
    reg.checked_in_by = _actor_uuid(current_user)
    if payload.session_id:
        reg.session_id = payload.session_id
    _log_audit(
        db, event_id, "check_in", {"registration_id": str(reg.id), "status": "confirmed"},
        {"registration_id": str(reg.id), "participant_email": reg.participant_email, "status": "attended", "session_id": payload.session_id, "method": getattr(payload, "method", None)},
        changed_by=_actor_id(current_user), commit=False,
    )
    if commit:
        db.commit()
        db.refresh(reg)
    else:
        db.flush()

    return EventCheckInResponse(
        message="Checked in successfully",
        registration_id=reg.id,
        participant_name=reg.participant_name,
        participant_email=reg.participant_email,
        status=reg.status,
        checked_in_at=reg.checked_in_at.isoformat() if reg.checked_in_at else None,
        session_id=reg.session_id,
    )


def uncheck_in_service(db: Session, event_id: UUID, payload, current_user: dict | None = None):
    """Undo a check-in, restoring registration to 'confirmed'."""
    from app.schemas.event_schema import EventUncheckInResponse

    reg = _find_registration(db, event_id, payload.registration_id, payload.qr_code)
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")
    if reg.status != "attended":
        raise HTTPException(
            status_code=400,
            detail=f"Cannot undo: registration status is '{reg.status}', not 'attended'",
        )

    reg.status = "confirmed"
    reg.checked_in_at = None
    reg.checked_in_by = None
    reg.checked_out_at = None  # a participant who is not checked in cannot be checked out
    reg.session_id = None
    _log_audit(
        db, event_id, "uncheck_in", {"registration_id": str(reg.id), "status": "attended"},
        {"registration_id": str(reg.id), "participant_email": reg.participant_email, "status": "confirmed"},
        changed_by=_actor_id(current_user), notes=getattr(payload, "reason", None), commit=False,
    )
    db.commit()
    db.refresh(reg)

    return EventUncheckInResponse(
        message="Check-in undone",
        registration_id=reg.id,
        participant_name=reg.participant_name,
        participant_email=reg.participant_email,
        status=reg.status,
        restored_to="confirmed",
    )


def check_out_service(db: Session, event_id: UUID, payload, current_user: dict | None = None):
    """Check-out a participant by registration_id or qr_code."""
    from app.schemas.event_schema import EventCheckOutResponse

    reg = _find_registration(db, event_id, payload.registration_id, payload.qr_code)
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")
    if reg.status == "cancelled":
        raise HTTPException(status_code=400, detail="Cannot check-out: registration is cancelled")
    if reg.status == "no_show":
        raise HTTPException(status_code=400, detail="Cannot check-out: registration is marked as no_show")
    if reg.status != "attended" or not reg.checked_in_at:
        raise HTTPException(status_code=400, detail="Cannot check-out: participant has not been checked in")
    if reg.checked_out_at:
        return EventCheckOutResponse(
            message="Already checked out",
            registration_id=reg.id,
            participant_name=reg.participant_name,
            participant_email=reg.participant_email,
            status=reg.status,
            checked_in_at=reg.checked_in_at.isoformat() if reg.checked_in_at else None,
            checked_out_at=reg.checked_out_at.isoformat() if reg.checked_out_at else None,
            session_id=reg.session_id,
        )

    reg.checked_out_at = datetime.utcnow()
    _log_audit(
        db, event_id, "check_out", None,
        {"registration_id": str(reg.id), "participant_email": reg.participant_email},
        changed_by=_actor_id(current_user), commit=False,
    )
    db.commit()
    db.refresh(reg)

    return EventCheckOutResponse(
        message="Checked out successfully",
        registration_id=reg.id,
        participant_name=reg.participant_name,
        participant_email=reg.participant_email,
        status=reg.status,
        checked_in_at=reg.checked_in_at.isoformat() if reg.checked_in_at else None,
        checked_out_at=reg.checked_out_at.isoformat() if reg.checked_out_at else None,
        session_id=reg.session_id,
    )


def validate_qr_service(db: Session, event_id: UUID, qr_code: str | None):
    """Validate a QR code against event registrations."""
    from app.models.event_aux_models import EventRegistration
    from app.schemas.event_schema import EventQRValidateResponse

    if not qr_code:
        raise HTTPException(status_code=400, detail="qr_code is required")

    reg = db.query(EventRegistration).filter(
        EventRegistration.qr_code == qr_code,
        EventRegistration.event_id == event_id,
    ).first()

    if not reg:
        return EventQRValidateResponse(valid=False, message="QR code not found for this event")

    from app.models.event_model import Event
    event = db.query(Event).filter(Event.id == event_id).first()

    identity = dict(
        registration_id=reg.id,
        participant_name=reg.participant_name,
        participant_email=reg.participant_email,
        status=reg.status,
        event_id=event_id,
        event_title=event.title if event else None,
        ticket_type_id=reg.ticket_type_id,
    )
    # A cancelled (or refunded) registration is not a valid ticket, even though the QR still resolves.
    if reg.status in event_holds.UNPAID:
        return EventQRValidateResponse(valid=False, message="Registration is not paid", **identity)
    if reg.status == "cancelled":
        return EventQRValidateResponse(valid=False, message="Registration is cancelled", **identity)
    if _registration_is_refunded(db, reg):
        return EventQRValidateResponse(valid=False, message="Registration was refunded", **identity)

    return EventQRValidateResponse(
        valid=True,
        message=f"Valid ticket: {reg.participant_name} ({reg.status})",
        **identity,
    )


# ---- My Registrations ----


def _events_with_feedback(db: Session, event_ids: list, email: str, user_id) -> set:
    """Ids (of `event_ids`) the caller has already sent feedback for, in one query: a review (by user id, or by email for a
    review saved before user ids existed) or a feedback form (by email). A review a Super Admin deleted does not count:
    its author can write a new one."""
    from app.models.event_aux_models import EventFeedback
    from app.services.review_common import not_deleted

    if not event_ids:
        return set()
    mine = sa.func.lower(EventFeedback.participant_email) == (email or "").strip().lower()
    if user_id is not None:
        mine = sa.or_(EventFeedback.user_id == user_id, mine)
    rows = (
        db.query(EventFeedback.event_id)
        .filter(EventFeedback.event_id.in_(event_ids), mine, not_deleted(EventFeedback.moderation_status))
        .distinct().all()
    )
    return {r[0] for r in rows}


def my_registrations_service(db: Session, email: str, status_filter: str | None = None, user_id=None):
    """List registrations for a user by email, with bulk event lookup.

    Phase 2.8: also exposes each registration's meal/accommodation selections, with a purchase-time price/
    currency snapshot and ``status`` ("confirmed" when an EventRegistrationOption row backs the selection —
    i.e. it went through checkout/registration/walk-in after Phase 2.8 — else "selected" for a pre-2.8
    selection with no such row). This is the fix for the gap Mobile's Meals/Accommodation phases documented:
    until now, no participant-readable endpoint returned a registration's confirmed purchased options at all;
    the authenticated ticket/QR screen had nothing to read them from.
    """
    from app.models.event_aux_models import EventRegistration, EventRegistrationOption
    from app.models.event_model import Event
    from app.services.event_accommodation_service import attendee_accommodation_selections
    from app.services.event_meal_service import attendee_meal_selections
    from app.utils.event_accommodation import stored_accommodation_options
    from app.utils.event_meals import stored_options

    # Registrations store the email lower-cased, so compare case-insensitively (mixed-case token emails).
    q = db.query(EventRegistration).filter(sa.func.lower(EventRegistration.participant_email) == email.strip().lower())
    if status_filter:
        q = q.filter(EventRegistration.status == status_filter)
    regs = q.order_by(EventRegistration.created_at.desc()).all()

    event_ids = [r.event_id for r in regs]
    ev_map = (
        {e.id: e for e in db.query(Event).filter(Event.id.in_(event_ids)).all()}
        if event_ids
        else {}
    )

    # One bulk query for every registration's purchased option rows (no N+1 as the list grows).
    reg_ids = [r.id for r in regs]
    purchased_by_reg: dict = {}
    if reg_ids:
        for row in db.query(EventRegistrationOption).filter(EventRegistrationOption.registration_id.in_(reg_ids)).all():
            purchased_by_reg.setdefault(row.registration_id, {"meal": {}, "accommodation": {}})[row.option_type][row.option_id] = row

    feedback_sent = _events_with_feedback(db, event_ids, email, user_id)

    out = []
    for r in regs:
        ev = ev_map.get(r.event_id)
        purchased = purchased_by_reg.get(r.id, {"meal": {}, "accommodation": {}})
        out.append({
            "registration_id": str(r.id),
            "event_id": str(r.event_id),
            "event_title": ev.title if ev else None,
            "event_status": ev.status if ev else None,
            "event_start": ev.start_date.isoformat() if ev and ev.start_date else None,
            # event_start is naive wall-clock in this zone (docs/event-timezone-contract.md); clients need it to read it.
            "event_time_zone": ev.time_zone if ev else None,
            "registration_status": r.status,
            # true once the caller has sent feedback for this event (a review or a feedback form); the app uses it to show
            # "feedback sent" instead of the feedback button
            "feedback_status": r.event_id in feedback_sent,
            "qr_code": r.qr_code,
            "checked_in_at": r.checked_in_at.isoformat() if r.checked_in_at else None,
            "meal_selections": (
                [s.model_dump() for s in attendee_meal_selections(stored_options(ev), r.meal_selections, purchased["meal"])]
                if ev else []
            ),
            "accommodation_selections": (
                [s.model_dump() for s in attendee_accommodation_selections(
                    stored_accommodation_options(ev), r.accommodation_selections, purchased["accommodation"])]
                if ev else []
            ),
        })
    return out


# ---- Template CRUD ----


def list_templates_service(db: Session, current_user: dict | None = None, access_token: str | None = None):
    from app.models.event_aux_models import EventTemplate
    q = db.query(EventTemplate)
    if is_platform_super_admin(current_user):
        return q.all()
    # Fail closed: an unresolvable tenant must never widen the list to every tenant's templates.
    tenant_id = resolve_caller_tenant_id(db, current_user, access_token=access_token)
    tenant_uuid = None
    try:
        tenant_uuid = UUID(str(tenant_id)) if tenant_id else None
    except ValueError:
        tenant_uuid = None
    if tenant_uuid is None:
        raise HTTPException(status_code=403, detail="Tenant could not be resolved for this caller")
    return q.filter(
        sa.or_(
            EventTemplate.tenant_id == tenant_uuid,
            sa.and_(
                EventTemplate.tenant_id.is_(None),
                EventTemplate.enterprise_id.in_(sa.select(Enterprise.id).where(Enterprise.tenant_id == tenant_uuid)),
            ),
        )
    ).all()


def apply_template_service(db: Session, template_id: UUID, payload: dict, current_user: dict | None = None, access_token: str | None = None):
    from app.models.event_aux_models import EventTemplate
    from app.models.event_model import Event as Ev
    import copy
    import uuid

    tmpl = db.query(EventTemplate).filter(EventTemplate.id == template_id).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")

    # Tenant isolation (fail closed): the template must belong to the caller's tenant, resolved
    # from the token / database — never from a request payload.
    auth_tenant_id = _assert_template_access(db, tmpl, current_user, access_token)
    supplied_tenant_id = payload.get("tenant_id")
    _validate_payload_tenant_id(supplied_tenant_id, auth_tenant_id)

    from app.services.event_form_config_service import _resolve_active_form_configuration
    from app.services.event_template_mapping import map_template_values
    from app.models.event_form_config_model import EventFormConfigurationVersion
    raw = tmpl.template_data or {}
    core_values = raw.get("core_values", raw)
    if not isinstance(core_values, dict):
        raise HTTPException(400, "core_values must be an object")
    data = dict(core_values)

    # Resolve tenant_id: payload explicit > template > auth context (ownership boundary)
    effective_tenant_id = supplied_tenant_id or tmpl.tenant_id or auth_tenant_id
    # If no tenant_id yet, try enterprise lookup fallback (rare)
    if not effective_tenant_id and current_user and current_user.get("tenant_slug"):
        try:
            from app.models.enterprise_model import Enterprise
            ent = db.query(Enterprise).filter(Enterprise.slug == current_user.get("tenant_slug")).first()
            if ent and ent.tenant_id:
                effective_tenant_id = str(ent.tenant_id)
        except Exception:
            pass

    # Resolve enterprise_id: payload > template > auth context — OPTIONAL
    enterprise_id = payload.get("enterprise_id") or data.get("enterprise_id") or tmpl.enterprise_id
    if enterprise_id and effective_tenant_id:
        # enterprise_id can come from the request or from template JSON — it must be the caller's.
        _verify_enterprise_in_tenant(db, enterprise_id, effective_tenant_id)
    if not enterprise_id and current_user:
        enterprise_id = current_user.get("enterprise_id") or current_user.get("enterpriseId")
        if not enterprise_id and current_user.get("tenant_slug"):
            try:
                from app.models.enterprise_model import Enterprise
                ent = db.query(Enterprise).filter(Enterprise.slug == current_user.get("tenant_slug")).first()
                if ent:
                    enterprise_id = str(ent.id)
            except Exception:
                pass

    # If tenant still null but enterprise supplied, derive tenant from Enterprise.tenant_id; keep null if not found
    if not effective_tenant_id and enterprise_id:
        try:
            from app.models.enterprise_model import Enterprise as _EntForTenant
            _ent = db.query(_EntForTenant).filter(_EntForTenant.id == enterprise_id).first()
            if _ent and getattr(_ent, "tenant_id", None):
                effective_tenant_id = str(_ent.tenant_id)
        except Exception:
            pass  # keep null

    # Current form wins; source provenance is used only for compatibility.
    config, version = _resolve_active_form_configuration(db, effective_tenant_id)
    source_sections = None
    source_version_id = tmpl.configuration_version_id or raw.get("form_configuration_version_id")
    if source_version_id:
        source_version = db.query(EventFormConfigurationVersion).filter(
            EventFormConfigurationVersion.id == source_version_id,
        ).first()
        if not source_version:
            raise HTTPException(400, "Source form configuration version not found")
        source_sections = source_version.sections or []
    data = map_template_values(raw, version.sections or [], source_sections)
    data["form_configuration_id"] = config.id
    data["form_configuration_version_id"] = version.id
    # Explicit NULL avoids populating newly introduced fields with ORM defaults.
    from app.services.event_form_registry import REGISTRY_BY_KEY
    for key in REGISTRY_BY_KEY:
        if key not in data and key in Ev.__table__.columns:
            data[key] = sa.null()

    # enterprise_id is OPTIONAL — tenant ownership is the boundary
    data["enterprise_id"] = enterprise_id if enterprise_id else None

    # Propagate tenant_id for new Event
    data["tenant_id"] = effective_tenant_id

    data["status"] = "draft"

    # Regenerate session ids
    if isinstance(data.get("sessions"), list):
        cloned_sessions = copy.deepcopy(data["sessions"])
        for s in cloned_sessions:
            if isinstance(s, dict):
                s["id"] = str(uuid.uuid4())
                s.pop(event_speakers.KEY, None)  # a template does not assign anyone: the link is set (and checked) on the event
                sd = s.get("session_date")
                if hasattr(sd, "isoformat"):
                    s["session_date"] = sd.isoformat()
        data["sessions"] = cloned_sessions

    # Filter data to only valid Event columns, coerce UUID fields
    try:
        valid_keys = {c.key for c in Ev.__table__.columns}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        # Ensure UUID fields are None or valid UUID string
        for uuid_field in ("tenant_id", "enterprise_id", "location_id"):
            if isinstance(filtered.get(uuid_field), str) and filtered[uuid_field] in ("", "null"):
                filtered[uuid_field] = None
        event = Ev(**filtered)
        db.add(event)
        db.commit()
        db.refresh(event)
    except Exception as e:
        db.rollback()
        # Convert DB constraint errors to 400 instead of 500
        msg = str(e)
        if "null value" in msg.lower() or "not-null" in msg.lower():
            raise HTTPException(status_code=400, detail=f"Missing required field for Event creation from template: {msg}")
        if "violates foreign key" in msg.lower():
            raise HTTPException(status_code=400, detail=f"Invalid reference in template data: {msg}")
        raise HTTPException(status_code=400, detail=f"Failed to create Event from template: {msg}")
    return event


def _is_owning_staff(db: Session, event, current_user: dict, access_token: str | None) -> bool:
    """True when the caller is staff of the Event's tenant (or an active Platform Super Admin)."""
    if current_user.get("role") not in (*STAFF_ROLES, "super_admin"):
        return False
    try:
        assert_event_access(db, event, current_user, access_token=access_token)
        return True
    except HTTPException:
        return False


def get_meeting_link_service(db: Session, event_id: UUID, current_user: dict, access_token: str | None = None):
    """Get meeting link — staff of the owning tenant, or a registered participant only."""
    from app.models.event_aux_models import EventRegistration
    import sqlalchemy as sa

    ev = _get_event_or_404(db, event_id)
    email = current_user.get("email") or ""

    if not _is_owning_staff(db, ev, current_user, access_token):
        reg = db.query(EventRegistration).filter(
            EventRegistration.event_id == event_id,
            sa.func.lower(EventRegistration.participant_email) == email.strip().lower(),
            EventRegistration.status.in_(["confirmed", "attended"]),
        ).first()
        if not reg:
            raise HTTPException(status_code=403, detail="Only registered participants can access meeting link")
            
    return {
        "event_id": str(event_id),
        "meeting_link": ev.meeting_link,
        "meeting_provider": ev.meeting_provider,
        "delivery_mode": ev.delivery_mode,
    }


def get_meeting_links_for_management_service(db: Session, event_id: UUID) -> dict:
    """Every saved meeting link of an Event in one answer, for the edit form: the Event's link and each session's.
    The caller has already proved ownership of the Event (require_event_staff). Event responses show "protected"
    instead; this is the one place the owner reads the stored values together."""
    ev = _get_event_or_404(db, event_id)
    return {
        "event_id": str(event_id),
        "delivery_mode": ev.delivery_mode,
        "meeting_provider": ev.meeting_provider,
        "meeting_link": ev.meeting_link,
        "sessions": [
            {
                "id": s.get("id"), "title": s.get("title"), "session_date": s.get("session_date"),
                "start_time": s.get("start_time"), "meeting_link": s.get("meeting_link"),
            }
            for s in (ev.sessions or []) if isinstance(s, dict)
        ],
    }


def get_session_meeting_link_service(db: Session, event_id: UUID, session_id: str, current_user: dict, access_token: str | None = None):
    """Get meeting link for a specific session — admin/provider or registered participant only."""
    from app.models.event_aux_models import EventRegistration
    import sqlalchemy as sa

    ev = _get_event_or_404(db, event_id)
    
    # Verify session exists
    session = next((s for s in (ev.sessions or []) if isinstance(s, dict) and s.get("id") == session_id), None)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
        
    email = current_user.get("email") or ""

    if not _is_owning_staff(db, ev, current_user, access_token):
        # We need to check if the user is registered for the event.
        # If the event requires session-specific registration, we might need to check that, 
        # but the prompt says: "Authorization must be equivalent in principle to the protected event meeting-link endpoint."
        # Wait, the prompt also says: "Authenticated registered for a specific session: GET protected session meeting endpoint -> authorized session URL."
        # If there's per-session registration, `session_id` on the registration might be set.
        reg_query = db.query(EventRegistration).filter(
            EventRegistration.event_id == event_id,
            sa.func.lower(EventRegistration.participant_email) == email.strip().lower(),
            EventRegistration.status.in_(["confirmed", "attended"]),
        )
        
        regs = reg_query.all()
        if not regs:
            raise HTTPException(status_code=403, detail="Only registered participants can access meeting link")
            
        # Check if they are registered for this specific session, if session-specific registration is enforced
        # Wait, the existing code:
        # Some registrations might have session_id set. If the event is per-session, then reg.session_id must match.
        # Let's see if any registration allows it.
        has_access = False
        for reg in regs:
            if not reg.session_id or reg.session_id == session_id:
                has_access = True
                break
                
        if not has_access:
            raise HTTPException(status_code=403, detail="Not registered for this specific session")
            
    own = session.get("meeting_link")
    return {
        "event_id": str(event_id),
        "session_id": session_id,
        "meeting_provider": ev.meeting_provider, # sessions don't currently have individual providers in the schema, they use event's provider
        "meeting_link": own or ev.meeting_link,          # a session without its own meeting is joined through the event's
        "meeting_scope": "session" if own else ("event" if ev.meeting_link else None),
    }


# ---- Contact Organiser ----
def contact_organiser_service(db: Session, event_id: UUID, payload: dict, current_user: dict):
    ev = _get_event_or_404(db, event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Event not found")
    msg = payload.get("message") or payload.get("text") or ""
    if not msg:
        raise HTTPException(status_code=400, detail="message is required")
    try:
        from app.services.notification_triggers import _safe_notify
        _safe_notify(
            db, f"Message for {ev.title}", msg, "event_contact", ev.tenant_id,
            {"event_id": str(event_id), "from_email": current_user.get("email"), "from_name": current_user.get("name")},
            participant_email=ev.organiser_contact,
        )
    except Exception:
        pass
    return {"message": "Message sent to organiser", "event_id": str(event_id), "organiser": ev.organiser_contact}


# ---- Event Order Status & Refund Approval ----

def update_event_order_status_service(db: Session, event_id: UUID, order_id: UUID, payload, current_user: dict | None = None):
    from app.models.event_aux_models import EventOrder
    VALID_TRANSITIONS = {
        "confirmed": ["cancelled", "completed"],
        "refund_requested": ["refunded", "cancelled"],
        "cancelled": [],
        "refunded": [],
        "completed": [],
        "pending": ["cancelled"],
        "expired": [],
    }
    order = db.query(EventOrder).filter(EventOrder.id == order_id, EventOrder.event_id == event_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    new_status = payload.status
    allowed = VALID_TRANSITIONS.get(order.status, [])
    if new_status not in allowed:
        raise HTTPException(status_code=400, detail=f"Cannot transition from '{order.status}' to '{new_status}'. Allowed: {allowed}")

    # An order that ends refunded/cancelled must not leave its registration valid: release the seat
    # and invalidate the QR. (EventOrder has no registration FK — see _active_registration_for_order.)
    reg = None
    if new_status in ("refunded", "cancelled"):
        reg = _active_registration_for_order(db, order)
        if reg is not None and reg.status == "attended":
            raise HTTPException(status_code=400, detail=f"Cannot mark order {new_status}: participant already attended")
        if order.status == "pending":
            reg = event_holds.registration_of(db, order, (event_holds.PENDING,)) or reg
    previous = order.status
    if previous == "pending":
        order.payment_status = "cancelled"
    order.status = new_status
    if new_status == "refunded":
        order.payment_status = "refunded"
    _log_audit(
        db, event_id, "order_status",
        {"order_id": str(order.id), "status": previous},
        {"order_id": str(order.id), "status": new_status},
        changed_by=_actor_id(current_user), notes=getattr(payload, "reason", None), commit=False,
    )
    if reg is not None:
        _cancel_registration_and_release_seat(
            db, _get_event_or_404(db, event_id), reg,
            actor=_actor_id(current_user), audit_action="registration_cancel",
            notes=f"order {new_status}",
        )
    db.commit()
    db.refresh(order)
    return {"id": str(order.id), "status": order.status, "message": f"Order status updated to '{new_status}'"}


def approve_event_refund_service(db: Session, event_id: UUID, order_id: UUID, payload, current_user: dict | None = None):
    from decimal import Decimal

    from app.models.event_aux_models import EventOrder
    order = db.query(EventOrder).filter(EventOrder.id == order_id, EventOrder.event_id == event_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status != "refund_requested":
        raise HTTPException(status_code=400, detail=f"Order is not in refund_requested state (current: {order.status})")
    action = payload.action
    actor = _actor_id(current_user)
    if action == "approve":
        reg = _active_registration_for_order(db, order)
        if reg is not None and reg.status == "attended":
            raise HTTPException(status_code=400, detail="Cannot approve refund: participant already attended")
        # Paid online: the money goes back through the shared Refund service (gateway refund, tax reversal, credit note). A gateway refusal stops here,
        # with the order unchanged.
        from app.services import booking_refunds
        refund = booking_refunds.settle_approved_refund(db, "event_order", order, reason=getattr(payload, "reason", None) or order.refund_reason or "Refund approved")
        db.refresh(order)
        order.status = "refunded"
        order.payment_status = "refunded"
        _log_audit(
            db, event_id, "refund",
            {"order_id": str(order.id), "status": "refund_requested"},
            {"order_id": str(order.id), "status": "refunded", "decision": "approved", "refund_id": (refund or {}).get("refund_id")},
            changed_by=actor, notes=getattr(payload, "reason", None), commit=False,
        )
        # Never mark an order refunded while its registration stays valid.
        if reg is not None:
            _cancel_registration_and_release_seat(
                db, _get_event_or_404(db, event_id), reg,
                actor=actor, audit_action="registration_cancel", notes="refund approved",
            )
        message = _refund_message(refund, order)
    elif action == "reject":
        refund = None
        order.status = "confirmed"
        order.payment_status = "confirmed"
        order.refund_reason = None
        _log_audit(
            db, event_id, "refund",
            {"order_id": str(order.id), "status": "refund_requested"},
            {"order_id": str(order.id), "status": "confirmed", "decision": "rejected"},
            changed_by=actor, notes=getattr(payload, "reason", None), commit=False,
        )
        message = "Refund rejected — order restored to confirmed"
    else:
        raise HTTPException(status_code=400, detail="action must be approve|reject")
    db.commit()
    db.refresh(order)
    return {"id": str(order.id), "status": order.status, "payment_status": order.payment_status, "message": message, "refund": refund,
            "manual_refund_required": action == "approve" and refund is None and Decimal(str(order.amount or "0")) > 0}


def _refund_message(refund: dict | None, order) -> str:
    from decimal import Decimal

    if refund is not None:
        return "Refund approved and sent to the payment gateway" if refund["status"] != "completed" else "Refund approved and paid back to the customer"
    if Decimal(str(order.amount or "0")) > 0:
        return "Refund approved. This order was not paid online, so refund the customer directly"
    return "Refund approved"


def _base_currency() -> str:
    """The platform base currency: what a listing or order without its own currency is priced in (never a hard-coded one)."""
    from app.services.currency_service import base_currency
    return base_currency()
