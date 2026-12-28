"""Field types and built-in provider fields of the individual onboarding form, and the checks made on a form definition.

The 14 types are the renderers below (`multiselect` is a second way to draw `checkbox`). Text, number, date, time, URL and tag values are
checked by the shared form-builder engine (app/form_builder/fields.py); image, file and video values are ids of private provider documents.
"""
from __future__ import annotations

import re
import uuid

from app.form_builder.fields import TYPES as ENGINE_TYPES
from app.services.training_form_media import SUPPORTED_MIMES

# renderer -> the engine's type (None: handled here as a private document)
RENDERERS = {
    "text": "short_text", "rich_text": "rich_text", "textarea": "long_text", "dropdown": "dropdown", "radio": "radio", "checkbox": "checkbox",
    "multiselect": "checkbox", "number": "number", "date": "date", "time": "time", "url": "reference_url", "image": None, "file": None, "video": None,
    "tags": "tags",
}
ALIASES = {"short_text": "text", "long_text": "textarea", "select": "dropdown", "reference_url": "url", "media_upload": "image",
           "additional_images": "image", "file_upload": "file", "supporting_document": "file"}
MEDIA = ("image", "file", "video")
MEDIA_KIND = {"image": "image", "file": "document", "video": "video"}
OPTION_RENDERERS = ("dropdown", "radio", "multiselect")          # checkbox takes options too, but without any it is one yes / no box
DEFAULT_MAX_FILES = {"image": 10, "file": 10, "video": 3}
DEFAULT_MIMES = {
    "image": ("image/jpeg", "image/png", "image/webp", "image/gif"),
    "file": ("application/pdf", "image/jpeg", "image/png"),          # Office and text files only when the field names them
    "video": ("video/mp4", "video/webm", "video/quicktime"),
}
ALLOWED_MIMES = {
    "image": DEFAULT_MIMES["image"],
    "file": DEFAULT_MIMES["file"] + tuple(m for m, kind in SUPPORTED_MIMES.items() if kind == "document" and m != "application/pdf"),
    "video": DEFAULT_MIMES["video"],
}
OPERATORS = ("equals", "not_equals", "has_value", "is_empty")
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_FIELDS = 150
MAX_OPTIONS = 200

# core_key -> (the application property it is stored in, default label, the renderers it can be drawn with; the first is the default)
_TEXT, _CHOICE = ("text",), ("dropdown", "radio", "text")
CORE_FIELDS = {
    "full_name": ("full_name", "Full name", _TEXT),
    "email": ("email", "Email", _TEXT),
    "phone": ("phone", "Phone", _TEXT),
    "country": ("country", "Country", ("dropdown",)),
    "profession": ("profession", "Profession", ("dropdown", "radio")),
    "domain": ("domain", "Domain", _CHOICE),
    "pillar": ("pillar", "Pillar", _CHOICE),
    "specialty": ("specialty", "Specialty", _CHOICE),
    "qualification": ("qualification", "Qualification", _TEXT),
    "years_experience": ("years_experience", "Years of experience", ("number",)),
    "bio": ("bio", "Bio", ("textarea", "text")),
    "linkedin_url": ("linkedin_url", "LinkedIn profile", ("url", "text")),
    "registration_authority": ("registration_authority", "Issuing authority", _CHOICE),
    "license_number": ("registration_number", "Licence / registration number", _TEXT),
    "registration_issued_on": ("registration_issued_on", "Registration issue date", ("date",)),
    "registration_expires_on": ("registration_expires_on", "Registration expiry date", ("date",)),
    "license_document": ("license_document_id", "Registration certificate", ("file",)),
    "identity_document": ("identity_document_id", "Identity document", ("file",)),
    "personal_id_type": ("personal_id_type", "ID type", ("dropdown", "radio")),
    "personal_id_number": ("personal_id_number", "ID number", _TEXT),
    "personal_id_expires_on": ("personal_id_expires_on", "ID expiry date", ("date",)),
    "personal_id_document": ("personal_id_document_id", "ID document", ("file",)),
    "certification_name": ("certification_name", "Certification name", _TEXT),
    "issuing_organization": ("issuing_organization", "Issuing organisation", _TEXT),
    "certification_issued_on": ("certification_issued_on", "Certification issue date", ("date",)),
    "certification_expires_on": ("certification_expires_on", "Certification expiry date", ("date",)),
    "certificate_document": ("certificate_document_id", "Certificate", ("file",)),
}
CORE_ALIASES = {"registration_number": "license_number"}
CORE_DYNAMIC_OPTIONS = {"country": "/api/v1/physicians/countries", "profession": "/api/v1/physicians/professions",
                        "personal_id_type": "/api/v1/physicians/id-types?country={country}"}
# an applicant cannot be identified without these: they cannot be hidden, conditional or admin only
ALWAYS_REQUIRED = ("full_name", "email", "country", "profession")


def settings_of(field: dict) -> dict:
    return (field.get("composite_config") or {}).get("frontend_settings") or {}


def is_admin_only(field: dict) -> bool:
    return settings_of(field).get("content_visibility") == "admin_only"


def key_of(field: dict) -> str:
    return field.get("core_key") or field.get("stable_key")


def all_fields(sections: list[dict]):
    for section in sections or []:
        yield from section.get("fields", [])


def value_type_of(renderer: str, options: list) -> str:
    if renderer == "number":
        return "number"
    if renderer in ("multiselect", "tags") or renderer in MEDIA or (renderer == "checkbox" and options):
        return "string[]"
    if renderer == "checkbox":
        return "boolean"
    return "string"


def engine_field(field: dict) -> dict:
    """The field in the shared engine's words, for checking a value."""
    renderer, rules, out = field["renderer"], field.get("validation") or {}, {}
    if renderer in ("text", "textarea", "rich_text"):
        out = {k: rules[k] for k in ("min_length", "max_length", "pattern") if rules.get(k) is not None}
    elif renderer == "number":
        out = {k: rules[k] for k in ("min", "max") if rules.get(k) is not None}
    elif renderer in ("checkbox", "multiselect"):
        out = {f"{k}_items": int(rules[k]) for k in ("min", "max") if rules.get(k) is not None}
    elif renderer == "tags":
        out = {"max_items": int(rules["max"])} if rules.get("max") is not None else {}
        if rules.get("max_length") is not None:
            out["max_length"] = rules["max_length"]
    return {"type": RENDERERS[renderer], "label": field["label"], "options": field.get("options") or [], "validation": out}


def describe_types() -> list[dict]:
    return [{"renderer": r, "value_type": value_type_of(r, [True] if r != "number" else []), "supports_options": r in OPTION_RENDERERS or r == "checkbox",
             "validation_rules": sorted(_rules_for(r)),
             **({"upload": {"default_mime_types": list(DEFAULT_MIMES[r]), "allowed_mime_types": list(ALLOWED_MIMES[r]), "default_max_files": DEFAULT_MAX_FILES[r]}}
                if r in MEDIA else {})}
            for r in RENDERERS]


def describe_core_fields() -> list[dict]:
    return [{"core_key": key, "application_property": prop, "label": label, "renderers": list(renderers), "default_renderer": renderers[0],
             "options_source": CORE_DYNAMIC_OPTIONS.get(key), "always_required": key in ALWAYS_REQUIRED}
            for key, (prop, label, renderers) in CORE_FIELDS.items()]


def _rules_for(renderer: str) -> set[str]:
    if renderer in ("text", "textarea", "rich_text", "url"):
        return {"min_length", "max_length", "pattern"}
    if renderer == "number":
        return {"min", "max"}
    if renderer == "tags":
        return {"min", "max", "min_length", "max_length"}
    if renderer in MEDIA or renderer in ("checkbox", "multiselect"):
        return {"min", "max"}
    return set()


def _err(path: str, code: str, message: str) -> dict:
    return {"field": path, "code": code, "message": message}


def _slug(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(label).lower()).strip("_")[:60]
    return slug if slug and slug[0].isalpha() else f"field_{slug}".strip("_")


def _options(raw, path: str, errors: list) -> list[dict]:
    out, seen = [], set()
    if len(raw) > MAX_OPTIONS:
        errors.append(_err(f"{path}.options", "TOO_MANY", f"At most {MAX_OPTIONS} options"))
    for i, item in enumerate(raw[:MAX_OPTIONS]):
        data = item if isinstance(item, dict) else {"value": item}
        value = str(data.get("value") or "").strip()[:100]
        if not value:
            errors.append(_err(f"{path}.options[{i}]", "REQUIRED", "An option needs a value"))
        elif value.lower() in seen:
            errors.append(_err(f"{path}.options[{i}]", "DUPLICATE_OPTION", f"The option '{value}' is listed twice"))
        else:
            seen.add(value.lower())
            out.append({"value": value, "label": str(data.get("label") or value).strip()[:200], "position": data.get("position") or i + 1})
    return sorted(out, key=lambda o: o["position"])


def _frontend_settings(raw, renderer: str, path: str, errors: list) -> dict | None:
    if raw is None:
        return None
    settings = raw.get("frontend_settings")
    if settings is None:
        return raw
    where = f"{path}.composite_config.frontend_settings"
    if not isinstance(settings, dict):
        errors.append(_err(where, "INVALID", "frontend_settings must be an object"))
        return None
    if settings.get("content_visibility") not in (None, "published", "admin_only"):
        errors.append(_err(f"{where}.content_visibility", "INVALID", "content_visibility is published or admin_only"))
    if settings.get("input_mode") not in (None, "text", "tags"):
        errors.append(_err(f"{where}.input_mode", "INVALID", "input_mode is text or tags"))
    visibility = settings.get("visibility")
    if visibility is not None:
        if not isinstance(visibility, dict) or visibility.get("operator") not in OPERATORS or not visibility.get("field_key"):
            errors.append(_err(f"{where}.visibility", "INVALID", f"visibility needs field_key and an operator: {', '.join(OPERATORS)}"))
        elif visibility["operator"] in ("equals", "not_equals") and "value" not in visibility:
            errors.append(_err(f"{where}.visibility", "INVALID", "equals and not_equals need a value"))
    upload = settings.get("upload")
    if upload is not None:
        if renderer not in MEDIA:
            errors.append(_err(f"{where}.upload", "INVALID", "upload settings are for image, file and video fields"))
        elif not isinstance(upload, dict):
            errors.append(_err(f"{where}.upload", "INVALID", "upload must be an object"))
        else:
            mimes = upload.get("allowed_mime_types")
            if mimes is not None and (not isinstance(mimes, list) or not mimes or any(m not in ALLOWED_MIMES[renderer] for m in mimes)):
                errors.append(_err(f"{where}.upload.allowed_mime_types", "INVALID", f"allowed_mime_types can be: {', '.join(ALLOWED_MIMES[renderer])}"))
            cap = upload.get("max_file_size_mb")
            if cap is not None and (isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap <= 1024):
                errors.append(_err(f"{where}.upload.max_file_size_mb", "INVALID", "max_file_size_mb must be a positive number"))
    return raw


def _field(raw: dict, path: str, errors: list, previous: dict) -> dict | None:
    source = raw.get("source")
    core_key = stable_key = None
    if source == "core":
        core_key = CORE_ALIASES.get(raw.get("core_key"), raw.get("core_key"))
        if core_key not in CORE_FIELDS:
            errors.append(_err(f"{path}.core_key", "UNKNOWN_CORE_KEY", f"core_key must be one of: {', '.join(CORE_FIELDS)}"))
            return None
        _, default_label, allowed = CORE_FIELDS[core_key]
        renderer = str(raw.get("renderer") or allowed[0]).strip().lower()
        renderer = ALIASES.get(renderer, renderer)
        if renderer not in allowed:
            errors.append(_err(f"{path}.renderer", "INVALID_RENDERER", f"{core_key} can be drawn as: {', '.join(allowed)}"))
            return None
        label = (raw.get("label") or "").strip() or default_label
    else:
        renderer = str(raw.get("renderer") or "").strip().lower()
        renderer = ALIASES.get(renderer, renderer)
        if renderer not in RENDERERS:
            errors.append(_err(f"{path}.renderer", "INVALID_RENDERER", f"renderer must be one of: {', '.join(RENDERERS)}"))
            return None
        label = (raw.get("label") or "").strip()
        if not label:
            errors.append(_err(f"{path}.label", "REQUIRED", "A custom field needs a label"))
            return None
        stable_key = (raw.get("stable_key") or "").strip() or _slug(label)
        if not KEY_PATTERN.match(stable_key) or stable_key in CORE_FIELDS or stable_key in CORE_ALIASES:
            errors.append(_err(f"{path}.stable_key", "INVALID_KEY",
                               "stable_key starts with a letter, has lowercase letters, digits or underscores, and is not the name of a core field"))
            return None

    options = _options(raw.get("options") or [], path, errors)
    dynamic = core_key in CORE_DYNAMIC_OPTIONS or core_key == "registration_authority" and renderer == "text"
    if renderer in OPTION_RENDERERS and not options and not dynamic:
        errors.append(_err(f"{path}.options", "REQUIRED", f"A {renderer} field needs at least one option"))
    if options and renderer not in OPTION_RENDERERS and renderer != "checkbox":
        errors.append(_err(f"{path}.options", "OPTIONS_NOT_ALLOWED", f"A {renderer} field has no options"))

    validation = {k: v for k, v in (raw.get("validation") or {}).items() if v is not None and v != ""}
    for rule in sorted(set(validation) - _rules_for(renderer)):
        errors.append(_err(f"{path}.validation.{rule}", "INVALID_RULE", f"'{rule}' does not apply to a {renderer} field"))
    for low, high in (("min_length", "max_length"), ("min", "max")):
        if low in validation and high in validation and validation[low] > validation[high]:
            errors.append(_err(f"{path}.validation.{low}", "INVALID_RULE", f"{low} cannot be more than {high}"))
    if "pattern" in validation:
        try:
            re.compile(validation["pattern"])
        except re.error:
            errors.append(_err(f"{path}.validation.pattern", "INVALID_RULE", "pattern is not a valid regular expression"))

    if source == "core" and ((raw.get("composite_config") or {}).get("frontend_settings") or {}).get("upload") is not None:
        errors.append(_err(f"{path}.composite_config.frontend_settings.upload", "INVALID",
                           "Built-in documents always take PDF, JPEG or PNG: upload settings are for custom fields"))
    old = previous.get((source, core_key or stable_key)) or {}
    field_id = old.get("id") or (str(raw["id"])[:64] if raw.get("id") else str(uuid.uuid4()))
    return {
        "id": field_id, "source": source, "core_key": core_key, "stable_key": stable_key, "label": label, "renderer": renderer,
        "value_type": "string" if source == "core" and renderer in MEDIA else value_type_of(renderer, options), "required": bool(raw.get("required")), "is_enabled": bool(raw.get("is_enabled", True)),
        "position": raw.get("position") or 0, "placeholder": raw.get("placeholder"), "help_text": raw.get("help_text"), "options": options,
        "validation": validation, "composite_config": _frontend_settings(raw.get("composite_config"), renderer, path, errors),
    }


def normalize_sections(raw_sections: list[dict], previous: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """(the sections as stored, the problems). `previous` keeps the ids of fields and sections that already exist."""
    errors: list[dict] = []
    old_fields = {(f.get("source"), key_of(f)): f for f in all_fields(previous or [])}
    old_sections = {s.get("stable_key"): s for s in previous or []}
    sections, keys, ids, section_keys, total = [], set(), set(), set(), 0
    for i, raw in enumerate(raw_sections):
        path = f"sections[{i}]"
        stable = (raw.get("stable_key") or "").strip() or _slug(raw.get("label") or f"section_{i + 1}")
        if stable in section_keys:
            errors.append(_err(f"{path}.stable_key", "DUPLICATE_SECTION", f"Two sections are called '{stable}'"))
        section_keys.add(stable)
        fields = []
        for j, item in enumerate(raw.get("fields") or []):
            field = _field(item, f"{path}.fields[{j}]", errors, old_fields)
            if field is None:
                continue
            total += 1
            field["position"] = field["position"] or j + 1
            if key_of(field) in keys:
                errors.append(_err(f"{path}.fields[{j}]", "DUPLICATE_KEY", f"'{key_of(field)}' is on the form twice"))
                continue
            keys.add(key_of(field))
            if field["id"] in ids:
                field["id"] = str(uuid.uuid4())
            ids.add(field["id"])
            fields.append(field)
        sections.append({
            "id": (old_sections.get(stable) or {}).get("id") or raw.get("id") or str(uuid.uuid4()), "stable_key": stable,
            "label": raw.get("label"), "description": raw.get("description"), "position": raw.get("position") or i + 1,
            "is_enabled": bool(raw.get("is_enabled", True)), "fields": sorted(fields, key=lambda f: f["position"]),
        })
    if total > MAX_FIELDS:
        errors.append(_err("sections", "TOO_MANY", f"A form can have at most {MAX_FIELDS} fields"))
    return sorted(sections, key=lambda s: s["position"]), errors


def check_for_publish(sections: list[dict]) -> list[dict]:
    """What would make a saved draft unusable if it went live."""
    errors: list[dict] = []
    enabled = [f for s in sections if s.get("is_enabled", True) for f in s["fields"] if f.get("is_enabled", True)]
    if not enabled:
        errors.append(_err("sections", "EMPTY_FORM", "Add at least one field before publishing"))
    by_key = {key_of(f): f for f in all_fields(sections)}
    edges = {}
    for field in all_fields(sections):
        key, rule = key_of(field), settings_of(field).get("visibility")
        needs_options = field["renderer"] in OPTION_RENDERERS and field.get("core_key") not in (*CORE_DYNAMIC_OPTIONS, "registration_authority")
        if needs_options and not field.get("options"):
            errors.append(_err(key, "REQUIRED", f"{field['label']} needs at least one option"))
        if field.get("core_key") in ALWAYS_REQUIRED and (rule or is_admin_only(field) or not field.get("is_enabled", True)):
            errors.append(_err(key, "ALWAYS_REQUIRED", f"{field['label']} is always asked: it cannot be switched off, conditional or admin only"))
        if field.get("required") and is_admin_only(field):
            errors.append(_err(key, "INVALID", f"{field['label']} is admin only, so the applicant cannot be required to fill it"))
        if not rule:
            continue
        target = by_key.get(CORE_ALIASES.get(rule.get("field_key"), rule.get("field_key")))
        if target is None:
            errors.append(_err(key, "UNKNOWN_FIELD_KEY", f"visibility.field_key '{rule.get('field_key')}' is not on this form"))
        elif target is field:
            errors.append(_err(key, "INVALID", "A field cannot depend on itself"))
        elif is_admin_only(target) and not is_admin_only(field):
            errors.append(_err(key, "INVALID", "A field the applicant sees cannot depend on an admin only field"))
        else:
            edges[key] = key_of(target)
    for start in edges:
        seen, node = set(), start
        while node in edges:
            if node in seen:
                errors.append(_err(start, "CIRCULAR_VISIBILITY", "Visibility conditions depend on each other in a circle"))
                break
            seen.add(node)
            node = edges[node]
    return errors


assert set(filter(None, RENDERERS.values())) <= set(ENGINE_TYPES)
