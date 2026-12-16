"""Which personal ID documents an applicant may give, by country, and what each number looks like.

The list comes from the country's registration rule (PhysicianCountryRule.id_types, set by a Super Admin). A country whose rule has none uses the
starting suggestions below (India, the United States) or a generic passport / national ID. These are input formats only: matching one does not show that
a number is real or belongs to the applicant, and nothing here is a statement of any country's law. Numbers are compared upper case, without spaces,
dots or hyphens, and the patterns apply to that form.
"""
from __future__ import annotations

import re


def _type(code, label, pattern, example, *, requires_expiry=False, document_required=True) -> dict:
    return {"code": code, "label": label, "pattern": pattern, "example": example, "requires_expiry": requires_expiry, "document_required": document_required}


GENERIC = [_type("passport", "Passport number", r"[A-Z0-9]{6,12}", "X1234567", requires_expiry=True),
           _type("national_id", "National ID number", r"[A-Z0-9]{5,20}", "123456789")]

DEFAULTS = {
    "IN": [_type("pan", "PAN", r"[A-Z]{5}[0-9]{4}[A-Z]", "ABCDE1234F"),
           _type("passport", "Passport number", r"[A-Z][0-9]{7}", "A1234567", requires_expiry=True),
           _type("driving_licence", "Driving licence number", r"[A-Z]{2}[0-9]{13}", "KA0120110012345", requires_expiry=True)],
    "US": [_type("ssn", "Social Security number", r"(?!000|666|9)[0-9]{3}(?!00)[0-9]{2}(?!0000)[0-9]{4}", "123456789"),
           _type("ein", "Employer Identification Number (EIN)", r"[0-9]{9}", "123456789"),
           _type("itin", "Individual Taxpayer Identification Number (ITIN)", r"9[0-9]{8}", "912345678"),
           _type("passport", "Passport number", r"[A-Z0-9]{9}", "123456789", requires_expiry=True),
           _type("driving_licence", "Driver's license number", r"[A-Z0-9]{4,20}", "D1234567", requires_expiry=True)],
}


def types_for(rule, country: str) -> list[dict]:
    configured = getattr(rule, "id_types", None) if rule is not None else None
    return list(configured) if configured else DEFAULTS.get(country, GENERIC)


def find(rule, country: str, code: str | None) -> dict | None:
    return next((item for item in types_for(rule, country) if item["code"] == code), None)


def normalise(number: str) -> str:
    return re.sub(r"[\s.\-]", "", str(number or "")).upper()


def matches(definition: dict, number: str) -> bool:
    pattern = definition.get("pattern")
    return bool(number) and len(number) <= 40 and (not pattern or re.fullmatch(pattern, number) is not None)


def mask(number: str) -> str:
    shown = 4 if len(number) >= 8 else 2
    return "X" * max(len(number) - shown, 0) + number[-shown:]
