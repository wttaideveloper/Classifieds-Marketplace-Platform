"""State / union-territory codes for the countries whose tax depends on them (India's GST place of supply, US sales tax).

Stripe Tax wants an ISO 3166-2 subdivision code ("KA", "AK"). A person may type the code or the name; both resolve here. A value that is neither is
refused where it is saved (a business tax profile, the platform registration), so it can never reach Stripe and come back as a generic 503.
"""
from __future__ import annotations

import unicodedata

CHECKED_COUNTRIES = {"IN": "India", "US": "the United States"}
# older codes still in use for states that were renamed or merged
_ALIASES = {"IN": {"OR": "OD", "UA": "UK", "DD": "DH", "DN": "DH"}}


def _plain(text: str) -> str:
    """'Karnātaka' and 'Karnataka' are the same state."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).strip().lower()


def resolve(country: str | None, state: str | None) -> str | None:
    """The subdivision code for a code or a name, or None when it is not one of the country's subdivisions (or the data is unavailable)."""
    if not country or not state or not state.strip():
        return None
    country = country.strip().upper()
    try:
        import pycountry

        subs = list(pycountry.subdivisions.get(country_code=country) or [])
    except Exception:
        return None
    wanted = _plain(state)
    short = state.strip().upper()
    short = _ALIASES.get(country, {}).get(short, short)
    for sub in subs:
        code = sub.code.split("-", 1)[1]
        if code.upper() == short or _plain(sub.name) == wanted:
            return code
    return None


def validate(country: str | None, state: str | None) -> str | None:
    """Raises ValueError when `state` is not a real state of a checked country. Other countries are not checked. Returns the state as given."""
    country = (country or "").strip().upper()
    if not state or not state.strip() or country not in CHECKED_COUNTRIES:
        return state
    try:
        import pycountry  # noqa: F401
    except ImportError:
        return state
    if resolve(country, state) is None:
        raise ValueError(f"'{state.strip()}' is not a state or territory of {CHECKED_COUNTRIES[country]}. Use its name or its code (for example "
                         f"{'KA or Karnataka' if country == 'IN' else 'CA or California'})")
    return state
