"""The applicant's side of individual onboarding forms: which form applies, what was filled in, and what a submit still needs.

Which form applies, first match wins:
    1. an active selective form for the profession and country (and specialty, domain or pillar, when the form restricts them)
    2. an active selective form for the profession with no country restriction
    3. the active global form
    4. no form: the built-in provider fields, as before

A form decides what is asked. It cannot switch off what the profession or the country's registration rule requires (licence, identity
document, personal ID, certification): those are added to the applicant's copy of the form and stay in `missing`.
"""
from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.form_builder.fields import is_empty, validate_value
from app.models.onboarding_form_model import OnboardingForm, OnboardingFormVersion
from app.models.physician_model import EDITABLE, PhysicianApplication, PhysicianCountryRule, ProviderDocument
from app.services import individual_form_fields as ff
from app.services import provider_professions
from app.utils.html_sanitize import clean_html

# the only built-in requirements a published form may relax
FORM_DECIDES = ("phone", "specialty", "qualification")


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


# ---------------------------------------------------------------- which form

def _match(assignment: dict, values: dict) -> tuple | None:
    """How specific the match is, or None when the assignment does not cover these values."""
    if values["profession"] not in (assignment.get("profession_codes") or []):
        return None
    rank = []
    for name, key in (("country_codes", "country"), ("specialty_codes", "specialty"), ("domain_codes", "domain"), ("pillar_codes", "pillar")):
        wanted = assignment.get(name) or []
        if wanted and values[key] not in wanted:
            return None
        rank.append(bool(wanted))
    return tuple(rank)


def resolve(db: Session, *, profession: str | None, country: str | None, specialty: str | None = None, domain: str | None = None,
            pillar: str | None = None) -> tuple[OnboardingForm, OnboardingFormVersion] | None:
    values = {"profession": (profession or "physician").strip().lower(), "country": (country or "").strip().upper(),
              "specialty": (specialty or "").strip().lower(), "domain": (domain or "").strip().lower(), "pillar": (pillar or "").strip().lower()}
    forms = db.query(OnboardingForm).filter(OnboardingForm.registration_type == "individual", OnboardingForm.is_deleted.is_(False),
                                            OnboardingForm.status == "published", OnboardingForm.is_active.is_(True)).all()
    selective, fallback = [], []
    for form in forms:
        if form.scope == "selective":
            rank = _match(form.assignment or {}, values)
            if rank is not None:
                selective.append((rank, form.published_at or datetime.min, str(form.id), form))
        else:
            fallback.append((form.published_at or datetime.min, str(form.id), form))
    ordered = [item[-1] for item in sorted(selective, key=lambda i: i[:3], reverse=True)]
    ordered += [item[-1] for item in sorted(fallback, key=lambda i: i[:2], reverse=True)]
    for form in ordered:
        version = (db.query(OnboardingFormVersion).filter_by(form_id=form.id, status="published")
                   .order_by(OnboardingFormVersion.version.desc()).first())
        if version is not None:
            return form, version
    return None


def _resolve_for(db: Session, app: PhysicianApplication):
    return resolve(db, profession=app.profession, country=app.country, specialty=app.specialty, domain=app.domain, pillar=app.pillar)


def version_for(db: Session, app: PhysicianApplication) -> OnboardingFormVersion | None:
    """The version this application is filled with. Once submitted it is fixed. While editable it keeps the version it started on, as long as
    the same form still applies to it."""
    pinned = db.get(OnboardingFormVersion, app.form_configuration_version_id) if app.form_configuration_version_id else None
    if app.status not in EDITABLE:
        return pinned
    resolved = _resolve_for(db, app)
    if resolved is None:
        return None
    form, current = resolved
    return pinned if pinned is not None and pinned.form_id == form.id else current


# ---------------------------------------------------------------- what the platform itself requires, and the form drawn for an applicant

def _rule(db: Session, country: str | None) -> PhysicianCountryRule | None:
    if not country:
        return None
    return db.query(PhysicianCountryRule).filter(PhysicianCountryRule.country == country.upper(), PhysicianCountryRule.active.is_(True)).first()


def platform_fields(db: Session, profession: str | None, country: str | None) -> tuple[list[str], list[str]]:
    """(core_keys that are required, core_keys that are asked but depend on the answer) from the profession and country rules."""
    required, asked = list(ff.ALWAYS_REQUIRED), []
    rule, credentials = _rule(db, country), provider_professions.requires_credentials(db, profession)
    if credentials:
        required += ["registration_authority", "license_number"]
    if rule is None:
        return required, asked
    if credentials and rule.requires_expiry:
        required.append("registration_expires_on")
    if credentials and rule.requires_license_document:
        required.append("license_document")
    if rule.requires_identity_document or not credentials:
        (asked if rule.requires_personal_id else required).append("identity_document")
    if rule.requires_personal_id:
        required += ["personal_id_type", "personal_id_number"]
        asked += ["personal_id_document", "personal_id_expires_on"]
    if not credentials and settings.PROVIDER_CERTIFICATION_REQUIRED:
        required += ["certification_name", "issuing_organization", "certification_issued_on", "certificate_document"]
    return required, asked


def _built_in(core_key: str, position: int, required: bool) -> dict:
    _, label, renderers = ff.CORE_FIELDS[core_key]
    renderer = renderers[-1] if renderers[0] == "dropdown" and core_key in ("specialty", "domain", "pillar", "registration_authority") else renderers[0]
    return {"id": f"core:{core_key}", "source": "core", "core_key": core_key, "stable_key": None, "label": label, "renderer": renderer,
            "value_type": "string" if renderer in ff.MEDIA else ff.value_type_of(renderer, []), "required": required, "is_enabled": True,
            "position": position, "placeholder": None, "help_text": None, "options": [], "validation": {}, "composite_config": None}


def _section(stable_key: str, label: str, position: int, fields: list[dict]) -> dict:
    return {"id": stable_key, "stable_key": stable_key, "label": label, "description": None, "position": position, "is_enabled": True, "fields": fields}


def default_sections(db: Session, profession: str | None, country: str | None) -> list[dict]:
    required, asked = platform_fields(db, profession, country)
    required = set(required) | set(FORM_DECIDES)
    groups = (("your_details", "Your details", ["full_name", "email", "phone", "country", "profession", "specialty", "qualification",
                                                "years_experience", "bio", "linkedin_url"]),
              ("registration", "Registration and documents", [k for k in ff.CORE_FIELDS if k in required or k in asked]))
    out, seen = [], set()
    for position, (stable_key, label, keys) in enumerate(groups, 1):
        fields = [_built_in(k, i, k in required) for i, k in enumerate((k for k in keys if k not in seen), 1)]
        seen.update(keys)
        if fields:
            out.append(_section(stable_key, label, position, fields))
    return out


def applicant_sections(sections: list[dict]) -> list[dict]:
    """Without what the applicant must not see: switched-off fields and sections, and admin-only fields."""
    out = []
    for section in sections:
        if not section.get("is_enabled", True):
            continue
        fields = [dict(f) for f in section["fields"] if f.get("is_enabled", True) and not ff.is_admin_only(f)]
        out.append({**section, "fields": fields})
    return out


def _with_platform_fields(db: Session, sections: list[dict], profession: str | None, country: str | None) -> list[dict]:
    required, asked = platform_fields(db, profession, country)
    sections = [{**s, "fields": [dict(f) for f in s["fields"]]} for s in sections]
    stored = {f["core_key"]: (s, f) for s in sections for f in s["fields"] if f["source"] == "core"}
    added = []
    for key in required + asked:
        forced = key in required
        if key not in stored:
            added.append({**_built_in(key, len(added) + 1, forced), "system_required": forced, "system_added": True})
            continue
        section, field = stored[key]
        section["is_enabled"] = True
        field["is_enabled"] = True
        if forced:
            field["required"], field["system_required"] = True, True
            composite = field.get("composite_config")
            if composite and composite.get("frontend_settings"):
                kept = {k: v for k, v in composite["frontend_settings"].items() if k not in ("visibility", "content_visibility")}
                field["composite_config"] = {**composite, "frontend_settings": kept}
    view = applicant_sections(sections)
    if added:
        view.append(_section("platform_required", "Required details", max((s["position"] for s in view), default=0) + 1, added))
    return view


def _response(form: OnboardingForm | None, version: OnboardingFormVersion | None, sections: list[dict], *, profession, country,
              platform_required: list[str]) -> dict:
    return {"source": "published" if version else "default", "configuration_id": form.id if form else None,
            "version_id": version.id if version else None, "form_configuration_version_id": version.id if version else None,
            "version": version.version if version else 0, "name": form.name if form else "Provider registration", "scope": form.scope if form else None,
            "profession": profession, "country": country, "sections": sections, "platform_required": platform_required}


def active_form(db: Session, *, profession: str, country: str | None, specialty: str | None = None, domain: str | None = None,
                pillar: str | None = None) -> dict:
    profession = profession.strip().lower()
    provider_professions.require_active(db, profession)
    country = country.strip().upper() if country else None
    resolved = resolve(db, profession=profession, country=country, specialty=specialty, domain=domain, pillar=pillar)
    required = platform_fields(db, profession, country)[0]
    if resolved is None:
        return _response(None, None, default_sections(db, profession, country), profession=profession, country=country, platform_required=required)
    form, version = resolved
    return _response(form, version, _with_platform_fields(db, version.sections, profession, country), profession=profession, country=country,
                     platform_required=required)


def form_of_application(db: Session, app: PhysicianApplication, *, is_admin: bool) -> dict:
    """The form exactly as published, for reviewing or locking an application. The applicant does not get admin-only fields."""
    version = version_for(db, app)
    required = platform_fields(db, app.profession, app.country)[0]
    if version is None:
        return _response(None, None, default_sections(db, app.profession, app.country), profession=app.profession, country=app.country,
                         platform_required=required)
    sections = version.sections if is_admin else applicant_sections(version.sections)
    return _response(db.get(OnboardingForm, version.form_id), version, sections, profession=app.profession, country=app.country,
                     platform_required=required)


# ---------------------------------------------------------------- uploads

def allowed_mimes(field: dict) -> list[str]:
    configured = (ff.settings_of(field).get("upload") or {}).get("allowed_mime_types")
    return list(configured or ff.DEFAULT_MIMES[field["renderer"]])


def max_bytes(field: dict) -> int:
    platform = settings.PROVIDER_VIDEO_MAX_MB if field["renderer"] == "video" else settings.PROVIDER_DOCUMENT_MAX_MB
    configured = (ff.settings_of(field).get("upload") or {}).get("max_file_size_mb")
    return int(min(platform, configured or platform) * 1024 * 1024)


def upload_field(db: Session, version_id, field_id: str | None) -> dict:
    """The upload field of a published form that a file is being sent for."""
    try:
        version = db.get(OnboardingFormVersion, UUID(str(version_id))) if version_id else None
    except ValueError:
        version = None
    if version is None or version.status not in ("published", "superseded"):
        raise _err(422, "FORM_FIELD_REQUIRED", "A custom upload needs form_configuration_version_id (a published version) and field_id")
    for field in ff.all_fields(applicant_sections(version.sections)):
        if field_id in (field["id"], field.get("stable_key")) and field["source"] == "custom" and field["renderer"] in ff.MEDIA:
            return field
    raise _err(422, "NOT_AN_UPLOAD_FIELD", "field_id is not an image, file or video field of this form")


def _document_problem(db: Session, user_id, field: dict, document_id: str) -> str | None:
    try:
        row = db.get(ProviderDocument, UUID(str(document_id)))
    except ValueError:
        row = None
    if row is None or str(row.user_id) != str(user_id) or row.kind != "custom":
        return f"{field['label']}: upload the file with POST /physicians/documents (kind=custom) and send its id"
    if row.content_type not in allowed_mimes(field):
        return f"{field['label']}: a {row.content_type} file is not accepted here"
    if row.size > max_bytes(field):
        return f"{field['label']}: the file is larger than {max_bytes(field) // (1024 * 1024)} MB"
    return None


# ---------------------------------------------------------------- saving what the applicant typed

def _shape(field: dict, value):
    """The value in its stored shape, or ValueError. Rules (required, lengths, ranges) are checked on submit, so a draft can be part-filled."""
    renderer, value_type = field["renderer"], field["value_type"]
    if renderer in ff.MEDIA:
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, list) or len(items) > 50:
            raise ValueError("send the uploaded document's id, or a list of ids")
        return list(dict.fromkeys(items))
    if value_type == "boolean":
        if not isinstance(value, bool):
            raise ValueError("send true or false")
        return value
    if value_type == "string[]":
        if not isinstance(value, list) or len(value) > ff.MAX_OPTIONS:
            raise ValueError("send a list of text values")
        return value
    if value_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)) or len(str(value)) > 40:
            raise ValueError("send a number")
        return value
    if not isinstance(value, str) or len(value) > 100_000:
        raise ValueError("send text")
    return clean_html(value) if renderer == "rich_text" else value.strip()


def _values_from(db: Session, app: PhysicianApplication, version: OnboardingFormVersion, entries: list[dict]) -> dict:
    fields = list(ff.all_fields(version.sections))
    by_id = {f["id"]: f for f in fields}
    by_key = {f["stable_key"]: f for f in fields if f["source"] == "custom"}
    editable = {f["id"] for f in ff.all_fields(applicant_sections(version.sections))}
    out, errors = {}, []
    for entry in entries:
        name = entry.get("stable_key") or entry.get("field_id")
        field = by_id.get(entry.get("field_id")) or by_key.get(entry.get("stable_key"))
        if field is None or field["source"] != "custom":
            errors.append({"field": f"custom.{name}", "code": "UNKNOWN_CUSTOM_FIELD",
                           "message": f"'{name}' is not a custom field of this form (built-in fields are sent as their own properties)"})
            continue
        key = field["stable_key"]
        if field["id"] not in editable:
            errors.append({"field": f"custom.{key}", "code": "FIELD_NOT_EDITABLE", "message": f"{field['label']} is not filled in by the applicant"})
            continue
        value = entry.get("value")
        if is_empty(value):
            continue
        try:
            value = _shape(field, value)
        except ValueError as exc:
            errors.append({"field": f"custom.{key}", "code": "INVALID_TYPE", "message": f"{field['label']}: {exc}"})
            continue
        if field["renderer"] in ff.MEDIA:
            problems = [p for p in (_document_problem(db, app.user_id, field, item) for item in value) if p]
            if problems:
                errors.append({"field": f"custom.{key}", "code": "INVALID_DOCUMENT", "message": problems[0]})
                continue
        if not is_empty(value):
            out[key] = value
    if errors:
        raise _err(422, "INVALID_CUSTOM_VALUE", "Some answers could not be saved", errors=errors)
    return out


def save(db: Session, app: PhysicianApplication, data: dict) -> None:
    """Apply form_configuration_version_id and custom_values of a save, after the built-in fields are set."""
    if "form_configuration_version_id" in data:
        requested = data["form_configuration_version_id"]
        if requested is None:
            app.form_configuration_version_id = None
        else:
            resolved = _resolve_for(db, app)
            chosen = db.get(OnboardingFormVersion, requested)
            if resolved is None or chosen is None or chosen.form_id != resolved[0].id:
                raise _err(409, "FORM_VERSION_MISMATCH", "That form does not apply to this application. Fetch the active form again",
                           expected_version_id=str(resolved[1].id) if resolved else None)
            if chosen.id not in (resolved[1].id, app.form_configuration_version_id):
                raise _err(409, "FORM_VERSION_OUTDATED", "A newer version of the form has been published. Fetch the active form again",
                           expected_version_id=str(resolved[1].id))
            app.form_configuration_version_id = chosen.id
    if "custom_values" not in data:
        return
    entries = data["custom_values"] or []
    if not entries:
        app.custom_values = {}
        return
    version = version_for(db, app)
    if version is None:
        raise _err(422, "NO_ONBOARDING_FORM", "No onboarding form is published for this profession and country, so there are no custom fields")
    app.custom_values = _values_from(db, app, version, entries)
    app.form_configuration_version_id = version.id


# ---------------------------------------------------------------- what a submit needs

def _value_of(app: PhysicianApplication, field: dict):
    if field["source"] == "custom":
        return (app.custom_values or {}).get(field["stable_key"])
    key = field["core_key"]
    if key == "personal_id_number":
        return app.personal_id_hash
    value = getattr(app, ff.CORE_FIELDS[key][0])
    if key == "license_document":
        return value or app.license_document_url
    if key == "identity_document":
        return value or app.identity_document_url or app.personal_id_document_id
    return value


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value.isoformat() if isinstance(value, date) else str(value).strip().lower()


def _visibility(app: PhysicianApplication, sections: list[dict]):
    """A function telling whether the applicant is shown a field, given what is filled in."""
    fields = {ff.key_of(f): f for f in ff.all_fields(sections)}
    enabled = {f["id"] for f in ff.all_fields(applicant_sections(sections))}
    cache: dict[str, bool] = {}

    def shown(field: dict) -> bool:
        if field["id"] in cache:
            return cache[field["id"]]
        cache[field["id"]] = False                       # publishing refuses circles; this stops one from looping anyway
        result = field["id"] in enabled
        rule = ff.settings_of(field).get("visibility")
        if result and rule:
            target = fields.get(ff.CORE_ALIASES.get(rule["field_key"], rule["field_key"]))
            result = target is not None and shown(target)
            if result:
                actual, operator = _value_of(app, target), rule["operator"]
                if operator == "has_value":
                    result = not is_empty(actual)
                elif operator == "is_empty":
                    result = is_empty(actual)
                else:
                    items = actual if isinstance(actual, list) else [actual]
                    equal = not is_empty(actual) and any(_text(i) == _text(rule.get("value")) for i in items)
                    result = equal if operator == "equals" else not equal
        cache[field["id"]] = result
        return result

    return shown


def _value_errors(db: Session, app: PhysicianApplication, field: dict, value, path: str) -> list[dict]:
    """The rules of one filled-in field."""
    errors: list[dict] = []
    renderer, rules, label = field["renderer"], field.get("validation") or {}, field["label"]
    if renderer in ff.MEDIA:
        if field["source"] == "core":
            return errors
        if len(value) > int(rules.get("max", ff.DEFAULT_MAX_FILES[renderer])):
            errors.append({"field": path, "code": "TOO_MANY", "message": f"{label}: at most {int(rules.get('max', ff.DEFAULT_MAX_FILES[renderer]))}"})
        elif len(value) < int(rules.get("min", 0)):
            errors.append({"field": path, "code": "TOO_FEW", "message": f"{label}: add at least {int(rules['min'])}"})
        for item in value:
            problem = _document_problem(db, app.user_id, field, item)
            if problem:
                errors.append({"field": path, "code": "INVALID_DOCUMENT", "message": problem})
                break
        return errors
    if field["source"] == "core":
        # the built-in columns have their own checks (email, LinkedIn, dates, IDs); only the form's rules are added here
        choices = {o["value"] for o in field.get("options") or []}
        if choices and str(value) not in choices:
            return [{"field": path, "code": "INVALID_OPTION", "message": f"{label}: pick one of {', '.join(sorted(choices))}"}]
        if renderer not in ("text", "textarea", "number") or not rules:
            return errors
    if field["value_type"] == "boolean":
        return errors
    validate_value(ff.engine_field(field), value, path, errors, sanitize_html=clean_html)
    return errors


def apply_to_missing(db: Session, app: PhysicianApplication, missing: list[dict]) -> list[dict]:
    """Adds the form's own requirements to what the platform already asks for, and drops the few it has made optional."""
    version = version_for(db, app)
    if version is None:
        return missing
    shown = _visibility(app, version.sections)
    visible = [f for f in ff.all_fields(version.sections) if shown(f)]
    wanted = {f["core_key"] for f in visible if f["source"] == "core" and f.get("required")}
    out = [m for m in missing if m["field"] not in FORM_DECIDES or m["field"] in wanted]
    if app.status not in EDITABLE:
        return out                                       # answers were checked when it was submitted; a later date rule must not block approval
    listed = {m["field"] for m in out}
    for field in visible:
        core = field["source"] == "core"
        path = ff.CORE_FIELDS[field["core_key"]][0] if core else f"custom.{field['stable_key']}"
        if core and (path in listed or path.replace("_id", "_url") in listed):
            continue
        value = _value_of(app, field)
        unticked = field["value_type"] == "boolean" and value is False
        if is_empty(value) or unticked:
            if field.get("required"):
                out.append({"field": path, "message": f"{field['label']} is required", "code": "REQUIRED", "field_id": field["id"]})
            continue
        if not core:
            try:                        # the answer may have been typed on a form whose field of this name was another type
                value = _shape(field, value)
            except ValueError as exc:
                out.append({"field": path, "message": f"{field['label']}: {exc}", "code": "INVALID_TYPE", "field_id": field["id"]})
                continue
        out += [{**e, "field_id": field["id"]} for e in _value_errors(db, app, field, value, path)]
    return out


def finalize(db: Session, app: PhysicianApplication) -> None:
    """At submit: fix the version the application was filled with and keep only the answers to fields that were shown."""
    version = version_for(db, app)
    app.form_configuration_version_id = version.id if version else None
    if version is None:
        app.custom_values = None
        return
    shown = _visibility(app, version.sections)
    keep = {f["stable_key"]: f for f in ff.all_fields(version.sections) if f["source"] == "custom" and shown(f)}
    # shaped again (rich text cleaned): an answer may have been typed while the field of this name was plain text on another form
    app.custom_values = {k: _shape(keep[k], v) for k, v in (app.custom_values or {}).items() if k in keep}


# ---------------------------------------------------------------- in the application response

def answers(db: Session, app: PhysicianApplication) -> tuple[UUID | None, UUID | None, list[dict], list[str]]:
    """(the form, its version, the custom answers as a list, the ids of the files among them). While the application is editable this is the version
    a submit would use, so what comes back can be sent again."""
    version = version_for(db, app) if app.form_configuration_version_id else None
    fields = {f["stable_key"]: f for f in ff.all_fields(version.sections) if f["source"] == "custom"} if version else {}
    values, documents = [], []
    for key, value in (app.custom_values or {}).items():
        field = fields.get(key)
        if field is None:
            continue
        if field["renderer"] == "rich_text" and isinstance(value, str):
            value = clean_html(value)
        values.append({"field_id": field["id"], "stable_key": key, "value": value})
        if field["renderer"] in ff.MEDIA and isinstance(value, list):
            documents += value
    return (version.form_id if version else None), (version.id if version else None), values, documents
