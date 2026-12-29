"""Is the connected meeting account big enough? The same rule for Events, Trainings and Services.

    participants   the listing's head count: the event's capacity, the training's capacity or the service's places per time slot.
                   One session of an event or training may set its own (smaller) number on its meeting settings.
    required       participants + the host's seats (MEETING_CAPACITY_HOST_SEATS)
    provider limit what the provider itself reported for the connected account. Nothing typed in by a person counts.

    sufficient        the account holds them
    insufficient      it does not: no meeting is created
    unverified        the provider did not report a limit (Google Meet and Teams have no way to): nothing is blocked
    no_listing_limit  the listing has no capacity (unlimited), so there is nothing to compare
    not_checked       no provider chosen, or its account is not connected
"""
from __future__ import annotations

from app.core.config import settings

SESSION_KINDS = ("event_session", "training_session", "training_lesson")


def positive(value) -> int | None:
    """Capacities are stored as text on events and trainings: a positive whole number, or None for "not limited"."""
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 else None


def event_participants(event) -> int | None:
    limits = [v for v in (positive(getattr(event, "capacity", None)), positive(getattr(event, "max_participants", None))) if v]
    if limits:
        return min(limits)                      # registration enforces both
    tickets = [t for t in (getattr(event, "ticket_types", None) or []) if isinstance(t, dict)]
    per_ticket = [positive(t.get("capacity")) for t in tickets]
    return sum(per_ticket) if per_ticket and all(per_ticket) else None


def participants(target, row) -> int | None:
    """The head count of one listing: its own session limit where it has one, never more than the parent's."""
    parent = target.audience()
    own = getattr(row, "participant_limit", None) if target.kind in SESSION_KINDS else None
    if own:
        return min(own, parent) if parent else own
    return parent


def verdict(head_count: int | None, capabilities: dict | None, *, meeting_type: str = "meeting") -> dict:
    limit = (capabilities or {}).get("webinar_limit" if meeting_type == "webinar" else "participant_limit")
    required = None if head_count is None else head_count + max(settings.MEETING_CAPACITY_HOST_SEATS, 0)
    if not limit:
        status = "unverified"
    elif required is None:
        status = "no_listing_limit"
    else:
        status = "sufficient" if required <= limit else "insufficient"
    return {"status": status, "participants": head_count, "required_seats": required, "provider_limit": limit or None,
            "limit_source": "provider" if limit else "unknown", "meeting_type": meeting_type}


def not_checked(head_count: int | None) -> dict:
    return {**verdict(head_count, None), "status": "not_checked"}


def message(label: str, result: dict) -> str:
    return (f"This needs {result['required_seats']} places ({result['participants']} participants and the host), but the connected {label} account holds "
            f"{result['provider_limit']}. Lower the capacity, upgrade the {label} account, choose another provider or paste a link")
