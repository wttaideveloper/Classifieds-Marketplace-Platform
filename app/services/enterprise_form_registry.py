"""The built-in fields of an Enterprise setup form, and the rules of its stored sections.

The stored shape is the Event / Training one (sections of fields with `source`, `core_key`, `renderer`, `position`, `is_enabled` ...), so the common
form builder reads and writes it. A built-in ("core") field is saved on the Enterprise record; anything else is a custom value.
"""
from __future__ import annotations

import copy
import re

from fastapi import HTTPException

from app.form_builder import legacy_sections
from app.form_builder.fields import KEY_PATTERN, TYPES, normalize_field, renderer_of
from app.services import training_form_rules as rules
from app.services.form_common_write import LEGACY_RENDERER

DEFAULT_CONFIGURATION_ID = "00000000-0000-4000-a000-000000000021"
DEFAULT_VERSION_ID = "00000000-0000-4000-a000-000000000022"
MANDATORY = ("business_short_name", "business_legal_name", "business_email")   # always on the form, always required
BASIC_KEYS = MANDATORY + ("base_currency",)                                    # the form used when none is assigned: what setup asked before
URL_KEYS = ("website",)                                                        # stored on the Enterprise as a plain address
IMAGE_KEYS = ("logo_url", "banner_url")                                        # one picture each, stored as its address


def _core(key, label, field_type, section, **validation):
    return {"key": key, "display_name": label, "field_type": field_type, "section": section, "validation": validation}


CORE_FIELDS = [
    _core("business_short_name", "Business name", "short_text", "business", max_length=100),
    _core("business_legal_name", "Legal name", "short_text", "business", max_length=255),
    _core("business_email", "Business email", "short_text", "business", max_length=255, format="email"),
    _core("base_currency", "Base currency", "dropdown", "business"),
    _core("business_category", "Category", "short_text", "business", max_length=100),
    _core("business_description", "Description", "long_text", "business", max_length=5000),
    _core("tagline", "Tagline", "short_text", "business", max_length=255),
    _core("registration_number", "Registration number", "short_text", "business", max_length=100),
    _core("year_founded", "Year founded", "number", "business", min=1800, max=2100, decimals=0),
    _core("business_phone", "Business phone", "short_text", "contact", max_length=30, format="phone"),
    _core("website", "Website", "reference_url", "contact"),
    _core("primary_contact_name", "Primary contact", "short_text", "contact", max_length=255),
    _core("primary_contact_title", "Contact title", "short_text", "contact", max_length=100),
    _core("secondary_email", "Secondary email", "short_text", "contact", max_length=255, format="email"),
    _core("secondary_phone", "Secondary phone", "short_text", "contact", max_length=30, format="phone"),
    _core("registered_address", "Registered address", "long_text", "address", max_length=2000),
    _core("business_address", "Business address", "long_text", "address", max_length=2000),
    _core("communication_address", "Communication address", "long_text", "address", max_length=2000),
    _core("suite_unit", "Suite / unit", "short_text", "address", max_length=100),
    _core("logo_url", "Logo", "additional_images", "branding", max_items=1),
    _core("banner_url", "Banner", "additional_images", "branding", max_items=1),
    _core("brand_color", "Brand colour", "short_text", "branding", max_length=20),
]
SECTIONS = [("business", "Business details"), ("contact", "Contact"), ("address", "Addresses"), ("branding", "Branding")]

REGISTRY_BY_KEY = {
    f["key"]: {**f, "value_type": "number" if f["field_type"] == "number" else "string",
               "default_renderer": LEGACY_RENDERER.get(f["field_type"]) or renderer_of(f["field_type"]),
               "allowed_renderers": [LEGACY_RENDERER.get(f["field_type"]) or renderer_of(f["field_type"])],
               "required_by_domain": f["key"] in MANDATORY, "removable": f["key"] not in MANDATORY, "hideable": f["key"] not in MANDATORY,
               **({"value_source": "currencies"} if f["key"] == "base_currency" else {})}
    for f in CORE_FIELDS
}
DOMAIN_REQUIRED_CORE_KEYS = frozenset(MANDATORY)


def get_field_registry() -> list[dict]:
    return [{k: copy.deepcopy(v) for k, v in entry.items() if k != "section"} for entry in REGISTRY_BY_KEY.values()]


def core_field(key: str, position: int, *, enabled: bool = True, required: bool = False) -> dict:
    meta = REGISTRY_BY_KEY[key]
    mandatory = key in MANDATORY
    return {"id": f"field_{key}", "source": "core", "core_key": key, "stable_key": key, "label": meta["display_name"], "renderer": meta["default_renderer"],
            "value_type": meta["value_type"], "field_type": meta["field_type"], "required": required or mandatory, "is_enabled": enabled or mandatory,
            "position": position, "placeholder": None, "help_text": None, "options": [], "validation": dict(meta["validation"]), "composite_config": None}


def build_default_sections(only: tuple[str, ...] | None = None) -> list[dict]:
    """Every built-in field. A new form starts with all of them switched on (required only for the mandatory three), so the Super Admin switches off
    what is not wanted. `only` switches on just those: the built-in default form keeps the basic four."""
    sections = []
    for position, (key, label) in enumerate(SECTIONS, start=1):
        fields = [core_field(f["key"], i, enabled=only is None or f["key"] in only)
                  for i, f in enumerate((f for f in CORE_FIELDS if f["section"] == key), start=1)]
        sections.append({"id": f"section_{key}", "stable_key": key, "label": label, "description": None, "position": position, "is_enabled": True, "fields": fields})
    return sections


def _key_from(label: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", str(label).lower()).strip("_")[:36] or "field"
    if not base[0].isalpha():
        base = f"f_{base}"[:36]
    key, n = base, 2
    while key in taken or len(key) < 2:
        key, n = f"{base}_{n}", n + 1
    return key


def normalize_sections(sections: list[dict], *, assign_ids: bool = True) -> list[dict]:
    """The stored form of what a client sent. A built-in field keeps its own type, rules and key whatever was sent; a custom field gets a key if it
    has none. Built-in fields that were left out are kept, switched off, so they can be switched on again."""
    from uuid import uuid4

    out, seen_core, taken = [], set(), set(REGISTRY_BY_KEY)
    taken |= {f.get("stable_key") for s in sections or [] for f in s.get("fields") or [] if isinstance(f, dict) and f.get("stable_key")}
    for index, section in enumerate(sorted(sections or [], key=lambda s: int(s.get("position") or 0)), start=1):
        fields = []
        for position, field in enumerate(sorted(section.get("fields") or [], key=lambda f: int(f.get("position") or 0)), start=1):
            if (field.get("source") or "custom") == "core":
                key = field.get("core_key")
                if key not in REGISTRY_BY_KEY:
                    raise HTTPException(400, f"Unknown built-in field: {key}")
                if key in seen_core:
                    raise HTTPException(400, f"Duplicate built-in field: {key}")
                seen_core.add(key)
                base = core_field(key, position, enabled=field.get("is_enabled", True) is not False, required=bool(field.get("required")))
                for name in ("label", "placeholder", "help_text", "composite_config"):
                    base[name] = field.get(name) or base[name]
                fields.append(base)
                continue
            stable = field.get("stable_key") or _key_from(field.get("label") or "field", taken)
            taken.add(stable)
            renderer = field.get("renderer") or "text"
            fields.append({**{k: field[k] for k in ("field_type", "visibility") if field.get(k)},
                           "id": field.get("id") or (f"field_{uuid4().hex[:12]}" if assign_ids else stable), "source": "custom", "core_key": None,
                           "stable_key": stable, "label": field.get("label") or "Field", "renderer": renderer, "value_type": field.get("value_type") or "string",
                           "required": bool(field.get("required")), "is_enabled": field.get("is_enabled", True) is not False, "position": position,
                           "placeholder": field.get("placeholder"), "help_text": field.get("help_text"),
                           "options": [dict(o) for o in field.get("options") or []], "validation": dict(field.get("validation") or {}),
                           "composite_config": field.get("composite_config")})
        out.append({**({"visibility": section["visibility"]} if section.get("visibility") else {}),
                    "id": section.get("id") or (f"section_{uuid4().hex[:12]}" if assign_ids else f"section_{index}"),
                    "stable_key": section.get("stable_key") or f"section_{index}", "label": section.get("label") or f"Section {index}",
                    "description": section.get("description"), "position": index, "is_enabled": section.get("is_enabled", True) is not False,
                    "fields": fields})
    missing = [f["key"] for f in CORE_FIELDS if f["key"] not in seen_core]
    if missing:
        if not out:
            out = [{"id": "section_business", "stable_key": "business", "label": "Business details", "description": None, "position": 1, "is_enabled": True, "fields": []}]
        fields = out[0]["fields"]
        fields.extend(core_field(key, len(fields) + i, enabled=False) for i, key in enumerate(missing, start=1))
    return out


def validate_sections_for_publish(sections: list[dict], *, scope: str) -> None:
    problems: list[str] = []
    enabled = [(s, f) for s in sections if s.get("is_enabled", True) for f in s.get("fields") or [] if f.get("is_enabled", True)]
    core = {f.get("core_key"): f for _, f in enabled if f.get("source") == "core"}
    for key in MANDATORY:
        if key not in core or not core[key].get("required"):
            problems.append(f"'{REGISTRY_BY_KEY[key]['display_name']}' must be on the form and required")
    keys = [f.get("core_key") or f.get("stable_key") for s in sections for f in s.get("fields") or []]
    for key in sorted({k for k in keys if keys.count(k) > 1}):
        problems.append(f"Two fields use the key '{key}'")
    common = legacy_sections.to_common(sections, registry=REGISTRY_BY_KEY, domain_required=DOMAIN_REQUIRED_CORE_KEYS)
    custom = {f["id"]: f for s in common["sections"] for f in s["fields"] if f["kind"] == "custom" and f["enabled"]}
    for field in custom.values():
        errors: list = []
        if field["type"] not in TYPES:
            problems.append(f"'{field['label']}' has a type the Enterprise form does not support: {field['type']}")
        elif not KEY_PATTERN.match(field["key"]):
            problems.append(f"'{field['label']}' needs a key of lowercase letters, digits and underscores")
        else:
            normalize_field(field, path=field["key"], errors=errors)
            problems.extend(f"{field['label']}: {e['message']}" for e in errors)
    for _, field in enabled:
        if field.get("core_key") in MANDATORY and rules.settings(field).get("visibility"):
            problems.append(f"'{field['label']}' is mandatory and cannot be shown conditionally")
    if problems:
        raise HTTPException(400, {"code": "FORM_NOT_PUBLISHABLE", "message": problems[0], "errors": problems})
    rules.validate_settings(sections)
