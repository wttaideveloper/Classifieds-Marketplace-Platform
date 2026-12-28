"""The Super Admin's side of individual onboarding forms: draft, review, publish, versions, assignment, audit.

A form's structure is stored in versions. Editing a published form writes a new draft; publishing freezes it and marks the earlier one superseded.
Published sections are never rewritten, so an application keeps the form it was filled with.
"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.form_builder.lifecycle import lifecycle
from app.models.onboarding_form_model import OnboardingForm, OnboardingFormAudit, OnboardingFormVersion
from app.models.physician_model import PhysicianApplication
from app.schemas.individual_form_schema import AssignmentIn, IndividualFormWrite
from app.services import individual_form_fields as ff
from app.services import provider_professions
from app.utils.countries import country_code

REGISTRATION_TYPE = "individual"
DRAFTS = ("draft", "in_review")


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _actor(user: dict) -> str:
    return str(user.get("id") or "")


def _audit(db: Session, form: OnboardingForm, action: str, user: dict, *, version=None, before=None, after=None) -> None:
    db.add(OnboardingFormAudit(form_id=form.id, version_id=version.id if version else None, actor_id=_actor(user), action=action, before=before,
                               after=after, created_at=datetime.utcnow()))


def get_form(db: Session, form_id: UUID, *, lock: bool = False) -> OnboardingForm:
    query = db.query(OnboardingForm).filter(OnboardingForm.id == form_id, OnboardingForm.is_deleted.is_(False),
                                            OnboardingForm.registration_type == REGISTRATION_TYPE)
    form = query.with_for_update().first() if lock else query.first()
    if form is None:
        raise HTTPException(status_code=404, detail="Onboarding form not found")
    return form


def versions(db: Session, form: OnboardingForm) -> list[OnboardingFormVersion]:
    return db.query(OnboardingFormVersion).filter_by(form_id=form.id).order_by(OnboardingFormVersion.version.desc()).all()


def draft_of(db: Session, form: OnboardingForm) -> OnboardingFormVersion | None:
    return db.query(OnboardingFormVersion).filter(OnboardingFormVersion.form_id == form.id, OnboardingFormVersion.status.in_(DRAFTS)).first()


def published_of(db: Session, form: OnboardingForm) -> OnboardingFormVersion | None:
    return (db.query(OnboardingFormVersion).filter_by(form_id=form.id, status="published")
            .order_by(OnboardingFormVersion.version.desc()).first())


def _legacy_sections(form: OnboardingForm) -> list[dict]:
    """A form made with the earlier builder keeps its fields in the old tables: offered as the starting draft, not live until published."""
    renderers = {"email": "text", "phone": "text"}
    raw = []
    for section in sorted(form.sections, key=lambda s: s.order):
        fields = []
        for old in sorted(section.fields, key=lambda f: f.order):
            key = old.field_key.strip().lower()
            core = ff.CORE_ALIASES.get(key, key)
            is_core = core in ff.CORE_FIELDS
            if not is_core and not ff.KEY_PATTERN.match(key):
                key = ff._slug(key)
            renderer = renderers.get(old.field_type, old.field_type)
            fields.append({
                "source": "core" if is_core else "custom", "core_key": core if is_core else None, "stable_key": None if is_core else key,
                "label": old.label, "renderer": None if is_core else renderer, "required": old.required, "is_enabled": old.visible,
                "position": old.order, "placeholder": old.placeholder, "help_text": old.help_text,
                "options": [str(o) for o in (old.options or [])] if renderer in ("dropdown", "radio", "checkbox") or is_core else [],
            })
        raw.append({"label": section.title, "position": section.order, "fields": fields})
    return ff.normalize_sections(raw)[0]


def _version_view(version: OnboardingFormVersion | None) -> dict | None:
    if version is None:
        return None
    return {"id": version.id, "configuration_id": version.form_id, "version": version.version, "status": version.status, "sections": version.sections,
            "created_by": version.created_by, "created_at": version.created_at, "published_at": version.published_at}


def state_of(db: Session, form: OnboardingForm, draft: OnboardingFormVersion | None = None) -> dict:
    draft = draft or draft_of(db, form)
    if form.status == "archived":
        return {"lifecycle": "archived", "available_actions": []}
    in_use = db.query(PhysicianApplication.id).join(
        OnboardingFormVersion, OnboardingFormVersion.id == PhysicianApplication.form_configuration_version_id
    ).filter(OnboardingFormVersion.form_id == form.id).first() is not None
    return lifecycle(status=form.status, is_active=bool(form.is_active), submitted=bool(draft and draft.status == "in_review"),
                     has_unpublished_changes=bool(draft) and form.status == "published", in_use=in_use)


def view(db: Session, form: OnboardingForm) -> dict:
    draft, published = draft_of(db, form), published_of(db, form)
    legacy = _legacy_sections(form) if draft is None and published is None else None
    return {
        "id": form.id, "name": form.name, "description": form.description, "entity_type": form.entity_type, "enterprise_type": form.enterprise_type,
        "registration_type": REGISTRATION_TYPE, "scope": form.scope or "global", "status": form.status,
        **state_of(db, form, draft), "is_active": bool(form.is_active), "current_version": form.current_version or 0,
        "has_unpublished_changes": bool(draft) and published is not None, "assignment": form.assignment,
        "sections": draft.sections if draft else published.sections if published else legacy,
        "draft_version": _version_view(draft), "published_version": _version_view(published), "created_by": form.created_by,
        "created_at": form.created_at, "updated_at": form.updated_at, "published_at": form.published_at,
    }


# ---------------------------------------------------------------- assignment

def clean_assignment(db: Session, data: AssignmentIn | dict | None) -> dict:
    raw = data.model_dump() if isinstance(data, AssignmentIn) else dict(data or {})
    out = {name: sorted({str(v).strip().lower() for v in raw.get(name) or [] if str(v).strip()})
           for name in ("profession_codes", "specialty_codes", "domain_codes", "pillar_codes")}
    countries = []
    for value in raw.get("country_codes") or []:
        code = country_code(value) if len(str(value).strip()) == 2 else None
        if code is None:
            raise _err(422, "INVALID_COUNTRY", f"'{value}' is not an ISO 3166-1 alpha-2 country code")
        countries.append(code)
    out["country_codes"] = sorted(set(countries))
    known = {p["code"] for p in provider_professions.listing(db, include_inactive=True)}
    unknown = sorted(set(out["profession_codes"]) - known)
    if unknown:
        raise _err(422, "UNKNOWN_PROFESSION", f"Not a profession code: {', '.join(unknown)}. See GET /physicians/professions")
    return out


def _overlaps(a: dict, b: dict) -> bool:
    """Two selective assignments clash when they restrict the same things and at least one applicant matches both."""
    for name in ("profession_codes", "specialty_codes", "domain_codes", "pillar_codes", "country_codes"):
        x, y = set(a.get(name) or []), set(b.get(name) or [])
        if bool(x) != bool(y) or (x and not x & y):
            return False
    return True


def _check_can_be_live(db: Session, form: OnboardingForm) -> None:
    """Only one active form may answer a given applicant."""
    if (form.scope or "global") == "selective" and not (form.assignment or {}).get("profession_codes"):
        raise _err(422, "ASSIGNMENT_REQUIRED", "A selective form needs at least one profession_code before it can be active")
    others = db.query(OnboardingForm).filter(
        OnboardingForm.id != form.id, OnboardingForm.registration_type == REGISTRATION_TYPE, OnboardingForm.is_deleted.is_(False),
        OnboardingForm.status == "published", OnboardingForm.is_active.is_(True)).all()
    for other in others:
        same_scope = (other.scope or "global") == (form.scope or "global")
        if same_scope and ((form.scope or "global") == "global" or _overlaps(form.assignment or {}, other.assignment or {})):
            raise _err(409, "ASSIGNMENT_CONFLICT", f"'{other.name}' is already active for the same applicants. Deactivate it first",
                       conflicting_configuration_id=str(other.id))


# ---------------------------------------------------------------- writing

def _sections_or_422(body_sections, previous) -> list[dict]:
    sections, errors = ff.normalize_sections([s.model_dump() for s in body_sections], previous)
    if errors:
        raise _err(422, "INVALID_FORM", "The form has problems", errors=errors)
    return sections


def _write_draft(db: Session, form: OnboardingForm, sections: list[dict], status: str, user: dict) -> OnboardingFormVersion:
    draft = draft_of(db, form)
    if draft is None:
        latest = db.query(OnboardingFormVersion.version).filter_by(form_id=form.id).order_by(OnboardingFormVersion.version.desc()).first()
        draft = OnboardingFormVersion(form_id=form.id, version=(latest[0] if latest else 0) + 1, created_by=_actor(user), created_at=datetime.utcnow())
        db.add(draft)
    draft.sections, draft.status = sections, status
    db.flush()
    return draft


def _previous_sections(db: Session, form: OnboardingForm) -> list[dict]:
    version = draft_of(db, form) or published_of(db, form)
    return version.sections if version else _legacy_sections(form)


def create(db: Session, user: dict, body: IndividualFormWrite) -> OnboardingForm:
    scope = body.scope or "global"
    form = OnboardingForm(name=body.name, description=body.description, entity_type=body.entity_type, enterprise_type=body.enterprise_type,
                          registration_type=REGISTRATION_TYPE, status="in_review" if body.status == "in_review" else "draft", scope=scope,
                          is_active=False, current_version=0, created_by=_actor(user))
    if body.assignment is not None:
        form.assignment = clean_assignment(db, body.assignment)
    db.add(form)
    db.flush()
    sections = _sections_or_422(body.sections or [], None)
    version = _write_draft(db, form, sections, form.status, user)
    _audit(db, form, "created", user, version=version, after={"name": form.name, "scope": scope, "assignment": form.assignment})
    if body.status == "published":
        _publish(db, form, user)
    db.commit()
    return form


def update(db: Session, user: dict, form_id: UUID, body: IndividualFormWrite) -> OnboardingForm:
    form = get_form(db, form_id, lock=True)
    if form.status == "retired":
        raise _err(409, "FORM_RETIRED", "Restore this form before editing it")
    before = {"name": form.name, "scope": form.scope, "status": form.status, "assignment": form.assignment}
    scope = body.scope or form.scope or "global"
    if scope != (form.scope or "global") and form.is_active:
        raise _err(409, "FORM_ACTIVE", "Deactivate the form before changing its scope")
    form.name, form.description, form.enterprise_type, form.scope = body.name, body.description, body.enterprise_type, scope
    if body.assignment is not None:
        form.assignment = clean_assignment(db, body.assignment)
    version = None
    if body.sections is not None:
        sections = _sections_or_422(body.sections, _previous_sections(db, form))
        version = _write_draft(db, form, sections, "in_review" if body.status == "in_review" else "draft", user)
    else:
        version = draft_of(db, form)
        if version is not None and body.status in DRAFTS:
            version.status = body.status
    if form.status in DRAFTS and body.status in DRAFTS:
        form.status = body.status
    if form.is_active:
        _check_can_be_live(db, form)
    action = "submitted_for_review" if body.status == "in_review" else "draft_updated"
    _audit(db, form, action, user, version=version, before=before,
           after={"name": form.name, "scope": form.scope, "status": form.status, "assignment": form.assignment})
    if body.status == "published":
        _publish(db, form, user)
    form.updated_at = datetime.utcnow()
    db.commit()
    return form


def _publish(db: Session, form: OnboardingForm, user: dict) -> OnboardingFormVersion:
    if form.status == "retired":
        raise _err(409, "FORM_RETIRED", "Restore this form before publishing it")
    draft = draft_of(db, form)
    published = published_of(db, form)
    if draft is None and published is None:                      # a form from the earlier builder
        draft = _write_draft(db, form, _legacy_sections(form), "draft", user)
    target = draft or published
    errors = ff.check_for_publish(target.sections)
    if errors:
        raise _err(422, "INVALID_FORM", "The form cannot be published", errors=errors)
    _check_can_be_live(db, form)
    now = datetime.utcnow()
    before = {"status": form.status, "is_active": bool(form.is_active), "current_version": form.current_version or 0}
    if draft is not None:
        if published is not None:
            published.status = "superseded"
        draft.status, draft.published_at = "published", now
        form.published_at = now
    form.status, form.is_active, form.current_version, form.updated_at = "published", True, target.version, now
    db.flush()
    _audit(db, form, "published", user, version=target, before=before,
           after={"status": "published", "is_active": True, "current_version": target.version})
    return target


def publish(db: Session, user: dict, form_id: UUID) -> dict:
    form = get_form(db, form_id, lock=True)
    version = _publish(db, form, user)
    db.commit()
    return {"id": form.id, "status": form.status, "published_at": form.published_at, "version_id": version.id, "version": version.version,
            "is_active": True, "lifecycle": state_of(db, form)["lifecycle"]}


def _change(db: Session, user: dict, form: OnboardingForm, action: str, *, status: str | None = None, is_active: bool | None = None) -> OnboardingForm:
    before = {"status": form.status, "is_active": bool(form.is_active)}
    if status is not None:
        form.status = status
    if is_active is not None:
        form.is_active = is_active
    form.updated_at = datetime.utcnow()
    _audit(db, form, action, user, before=before, after={"status": form.status, "is_active": bool(form.is_active)})
    db.commit()
    return form


def activate(db: Session, user: dict, form_id: UUID) -> OnboardingForm:
    form = get_form(db, form_id, lock=True)
    if form.status != "published" or published_of(db, form) is None:
        raise _err(409, "NOT_PUBLISHED", "Publish the form before activating it")
    _check_can_be_live(db, form)
    return _change(db, user, form, "activated", is_active=True)


def deactivate(db: Session, user: dict, form_id: UUID) -> OnboardingForm:
    form = get_form(db, form_id, lock=True)
    if form.status != "published":
        raise HTTPException(status_code=400, detail="Only published onboarding forms can be unpublished")
    return _change(db, user, form, "deactivated", is_active=False)


def retire(db: Session, user: dict, form_id: UUID) -> OnboardingForm:
    form = get_form(db, form_id, lock=True)
    return _change(db, user, form, "retired", status="retired", is_active=False)


def restore(db: Session, user: dict, form_id: UUID) -> OnboardingForm:
    form = get_form(db, form_id, lock=True)
    if form.status != "retired":
        raise _err(409, "NOT_RETIRED", "Only a retired form can be restored")
    return _change(db, user, form, "restored", status="published" if published_of(db, form) else "draft", is_active=False)


def archive(db: Session, user: dict, form_id: UUID) -> OnboardingForm:
    """Delete: the form is no longer listed or offered. Its versions stay, so submitted applications can still be read."""
    form = get_form(db, form_id, lock=True)
    form.is_deleted = True
    return _change(db, user, form, "deleted", status="archived", is_active=False)


def duplicate(db: Session, user: dict, form_id: UUID, name: str) -> OnboardingForm:
    source = get_form(db, form_id)
    form = OnboardingForm(name=name, description=source.description, entity_type=source.entity_type, enterprise_type=source.enterprise_type,
                          registration_type=REGISTRATION_TYPE, status="draft", scope=source.scope or "global", is_active=False, current_version=0,
                          assignment=source.assignment, created_by=_actor(user))
    db.add(form)
    db.flush()
    version = _write_draft(db, form, ff.normalize_sections(_previous_sections(db, source))[0], "draft", user)
    _audit(db, form, "duplicated", user, version=version, after={"from_configuration_id": str(source.id)})
    db.commit()
    return form


def set_assignment(db: Session, user: dict, form_id: UUID, body: AssignmentIn) -> OnboardingForm:
    form = get_form(db, form_id, lock=True)
    if (form.scope or "global") != "selective":
        raise _err(409, "NOT_SELECTIVE", "A global form applies to everyone. Change its scope to selective to assign it")
    before = form.assignment
    form.assignment = clean_assignment(db, body)
    if form.is_active:
        _check_can_be_live(db, form)
    form.updated_at = datetime.utcnow()
    _audit(db, form, "assignments_updated", user, before={"assignment": before}, after={"assignment": form.assignment})
    db.commit()
    return form


def audit_entries(db: Session, form_id: UUID) -> list[dict]:
    rows = db.query(OnboardingFormAudit).filter_by(form_id=form_id).order_by(OnboardingFormAudit.created_at.desc()).all()
    return [{"id": r.id, "configuration_id": r.form_id, "version_id": r.version_id, "actor_id": r.actor_id, "action": r.action, "before": r.before,
             "after": r.after, "created_at": r.created_at} for r in rows]


def version_view(db: Session, form_id: UUID, version_id: UUID) -> dict:
    form = get_form(db, form_id)
    version = db.get(OnboardingFormVersion, version_id)
    if version is None or version.form_id != form.id:
        raise HTTPException(status_code=404, detail="Form version not found")
    return _version_view(version)


def version_list(db: Session, form_id: UUID) -> list[dict]:
    return [_version_view(v) for v in versions(db, get_form(db, form_id))]
