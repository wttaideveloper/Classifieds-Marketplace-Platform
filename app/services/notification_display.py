"""Where the app shows a notification: `top` (a banner over the top of the screen), `bottom` (a toast / bottom sheet) or `screen` (only in the notifications screen).

A sender can choose with metadata.placement. Otherwise the category decides: the comma lists in NOTIFICATION_TOP_CATEGORIES / NOTIFICATION_BOTTOM_CATEGORIES (settings)
first, then the built-in defaults below. Every notification is in the notifications screen whatever its placement.
"""
from app.core.config import settings

PLACEMENTS = ("top", "bottom", "screen")
TOP_HINTS = ("reminder", "payment_due", "payment_failed", "meeting_available", "group_message", "group_invitation", "new_message")
BOTTOM_CATEGORIES = ("feedback", "gamification")


def _names(raw: str) -> set[str]:
    return {x.strip() for x in (raw or "").split(",") if x.strip()}


def placement_for(category: str | None, metadata: dict | None = None) -> str:
    chosen = (metadata or {}).get("placement")
    if chosen in PLACEMENTS:
        return chosen
    category = category or ""
    top, bottom = _names(settings.NOTIFICATION_TOP_CATEGORIES), _names(settings.NOTIFICATION_BOTTOM_CATEGORIES)
    if category in top:
        return "top"
    if category in bottom:
        return "bottom"
    if category in BOTTOM_CATEGORIES:
        return "bottom"
    return "top" if any(h in category for h in TOP_HINTS) else "screen"


def with_placement(category: str | None, metadata: dict | None) -> dict:
    """The metadata with its placement filled in, so the live event and the push carry it too. A notification that stays on the notifications screen (the default)
    is left exactly as it was sent, so the payloads of existing notifications do not change."""
    out = dict(metadata or {})
    placement = placement_for(category, out)
    if placement != "screen":
        out["placement"] = placement
    return out
