"""Enterprise form configurations: the Super Admin's lifecycle (create, edit, publish, activate, retire, history).

The same lifecycle as the Event and Training forms. The `_get_*`, `_actor`, `_audit`, `normalize_sections` and `validate_sections_for_publish`
names are what the common form builder (form_common_write) calls, so fields and sections are built with the same operations.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.form_builder.concurrency import current_if_match
from app.models.enterprise_form_model import (
    EnterpriseFormAssignment as Assignment,
    EnterpriseFormAudit as Audit,
    EnterpriseFormConfiguration as Configuration,
    EnterpriseFormConfigurationVersion as Version,
)
from app.services.enterprise_form_registry import (  # noqa: F401  (the builder reads these from this module)
    BASIC_KEYS,
    DEFAULT_CONFIGURATION_ID,
    DEFAULT_VERSION_ID,
    build_default_sections,
    normalize_sections,
    validate_sections_for_publish,
)


def _err(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _actor(current_user: dict | None) -> str | None:
    if not current_user:
        return None
    return str(current_user.get("id") or current_user.get("email") or "")


def _audit(db: Session, *, configuration_id, version_id, action: str, actor_id, before=None, after=None):
    db.add(Audit(configuration_id=configuration_id, version_id=version_id, actor_id=actor_id, action=action, before=before, after=after))


def default_rows() -> tuple[dict, dict]:
    """The default form every installation starts with (the four fields setup asked before), as (configuration, version) column values."""
    now = datetime.utcnow()
    configuration = {"id": UUID(DEFAULT_CONFIGURATION_ID), "name": "Default Enterprise form", "description": "Basic business details", "scope": "global",
                     "status": "published", "is_active": True, "current_version": 1, "created_by": "system", "published_at": now, "created_at": now, "updated_at": now}
    version = {"id": UUID(DEFAULT_VERSION_ID), "configuration_id": UUID(DEFAULT_CONFIGURATION_ID), "version": 1, "status": "published",
               "sections": build_default_sections(only=BASIC_KEYS), "created_by": "system", "created_at": now, "published_at": now}
    return configuration, version


def seed_default(db: Session) -> None:
    if db.get(Configuration, UUID(DEFAULT_CONFIGURATION_ID)) is None:
        configuration, version = default_rows()
        db.add(Configuration(**configuration))
        db.flush()
        db.add(Version(**version))
        db.commit()


def _get_config_or_404(db: Session, config_id: UUID) -> Configuration:
    config = db.query(Configuration).filter(Configuration.id == config_id).first()
    if not config:
        raise _err(404, "FORM_NOT_FOUND", "Enterprise form not found")
    return config


def _get_draft_version(db: Session, config_id: UUID) -> Version | None:
    return db.query(Version).filter(Version.configuration_id == config_id, Version.status == "draft").order_by(Version.version.desc()).first()


def _get_published_version(db: Session, config_id: UUID, version_num: int | None = None) -> Version | None:
    query = db.query(Version).filter(Version.configuration_id == config_id, Version.status == "published")
    if version_num is not None:
        query = query.filter(Version.version == version_num)
    return query.order_by(Version.version.desc()).first()


def version_out(version: Version) -> dict:
    return {"id": version.id, "configuration_id": version.configuration_id, "version": version.version, "status": version.status,
            "sections": version.sections or [], "created_by": version.created_by, "created_at": version.created_at, "published_at": version.published_at}


def _summary(db: Session, config: Configuration) -> dict:
    published = _get_published_version(db, config.id)
    return {"id": config.id, "name": config.name, "description": config.description, "scope": config.scope, "is_default": config.scope == "global" and bool(config.is_active),
            "status": config.status, "is_active": bool(config.is_active), "current_version": config.current_version,
            "published_version_number": published.version if published else None, "created_by": config.created_by, "created_at": config.created_at,
            "updated_at": config.updated_at, "published_at": config.published_at}


def list_configurations(db: Session, *, status: str | None = None, search: str | None = None, page: int = 1, page_size: int = 20) -> list[dict]:
    query = db.query(Configuration)
    if status == "active":
        query = query.filter(Configuration.is_active.is_(True))
    elif status:
        query = query.filter(Configuration.status == ("retired" if status == "archived" else status))
    if search:
        query = query.filter(Configuration.name.ilike(f"%{search.strip()}%"))
    rows = query.order_by(Configuration.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return [_summary(db, row) for row in rows]


def get_configuration(db: Session, config_id: UUID) -> dict:
    config = _get_config_or_404(db, config_id)
    draft, published = _get_draft_version(db, config_id), _get_published_version(db, config_id)
    return {**_summary(db, config), "draft_version": version_out(draft) if draft else None, "published_version": version_out(published) if published else None,
            "etag": _etag(draft or published)}


def _etag(version: Version | None) -> str | None:
    from app.services.form_common_write import content_hash

    return content_hash(version.sections) if version else None


def _check_if_match(db: Session, config_id: UUID) -> None:
    expected = current_if_match()
    if expected and expected != _etag(_get_draft_version(db, config_id) or _get_published_version(db, config_id)):
        raise _err(409, "VERSION_CONFLICT", "The form changed since you loaded it. Load it again.")


def _sections_in(payload_sections) -> list[dict]:
    return normalize_sections([s.model_dump() for s in payload_sections])


def create_configuration(db: Session, payload, user: dict) -> dict:
    sections = _sections_in(payload.sections) if payload.sections else build_default_sections()
    config = Configuration(name=payload.name, description=payload.description, scope=payload.scope, status="draft", is_active=False,
                           current_version=1, created_by=_actor(user))
    db.add(config)
    db.flush()
    version = Version(configuration_id=config.id, version=1, status="draft", sections=sections, created_by=_actor(user))
    db.add(version)
    db.flush()
    _audit(db, configuration_id=config.id, version_id=version.id, action="configuration_created", actor_id=_actor(user), after={"name": config.name, "scope": config.scope})
    db.commit()
    return get_configuration(db, config.id)


def update_configuration(db: Session, config_id: UUID, payload, user: dict) -> dict:
    """Edits the draft. Editing a published form starts a new draft from it; published versions never change."""
    from app.services.form_common_write import ensure_draft
    from app.services.form_common_view import spec

    config = _get_config_or_404(db, config_id)
    if config.status == "retired":
        raise _err(409, "FORM_RETIRED", "A retired form cannot be edited")
    _check_if_match(db, config_id)
    before = {"name": config.name}
    draft = _get_draft_version(db, config_id)
    if payload.sections is not None:
        draft = ensure_draft(db, spec("enterprise"), config, user)
        draft.sections = _sections_in(payload.sections)
        draft.reviewed_hash = None
    if payload.name is not None:
        config.name = payload.name
    if payload.description is not None:
        config.description = payload.description
    config.updated_at = datetime.utcnow()
    _audit(db, configuration_id=config.id, version_id=draft.id if draft else None, action="draft_changed", actor_id=_actor(user), before=before, after={"name": config.name})
    db.commit()
    return get_configuration(db, config_id)


def delete_configuration(db: Session, config_id: UUID, user: dict) -> dict:
    config = _get_config_or_404(db, config_id)
    if _get_published_version(db, config_id) is not None:
        raise _err(409, "FORM_PUBLISHED", "A published form cannot be deleted: deactivate or retire it, so that values saved with it stay readable")
    db.delete(_get_draft_version(db, config_id))
    db.query(Audit).filter(Audit.configuration_id == config_id).delete(synchronize_session=False)
    db.flush()
    db.delete(config)
    db.commit()
    return {"message": "Form deleted"}


def publish_configuration(db: Session, config_id: UUID, user: dict) -> dict:
    from app.services.form_common_write import assert_reviewed_if_required

    config = _get_config_or_404(db, config_id)
    draft = _get_draft_version(db, config_id)
    if not draft:
        raise _err(400, "NO_DRAFT", "There is no draft to publish")
    _check_if_match(db, config_id)
    assert_reviewed_if_required(draft)
    sections = normalize_sections(draft.sections or [], assign_ids=False)
    validate_sections_for_publish(sections, scope=config.scope)
    now = datetime.utcnow()
    draft.status, draft.published_at, draft.sections = "published", now, deepcopy(sections)
    config.status, config.published_at, config.current_version = "published", now, draft.version
    _audit(db, configuration_id=config.id, version_id=draft.id, action="configuration_published", actor_id=_actor(user), after={"version": draft.version})
    db.commit()
    return version_out(draft)


def activate_configuration(db: Session, config_id: UUID, user: dict) -> dict:
    """An active published form can be assigned. Only one global (default) form is active at a time."""
    config = _get_config_or_404(db, config_id)
    if config.status == "retired" or _get_published_version(db, config_id) is None:
        raise _err(409, "NOT_PUBLISHED", "Only a published form that is not retired can be activated")
    if config.scope == "global":
        for other in db.query(Configuration).filter(Configuration.scope == "global", Configuration.is_active.is_(True), Configuration.id != config_id).all():
            other.is_active = False
            _audit(db, configuration_id=other.id, version_id=None, action="deactivated", actor_id=_actor(user), after={"reason": "another default form was activated"})
    config.is_active = True
    _audit(db, configuration_id=config.id, version_id=None, action="activated", actor_id=_actor(user))
    db.commit()
    return _summary(db, config)


def deactivate_configuration(db: Session, config_id: UUID, user: dict) -> dict:
    """Stops new assignments. Businesses already given this form keep it."""
    config = _get_config_or_404(db, config_id)
    config.is_active = False
    _audit(db, configuration_id=config.id, version_id=None, action="deactivated", actor_id=_actor(user))
    db.commit()
    return _summary(db, config)


def retire_configuration(db: Session, config_id: UUID, user: dict) -> dict:
    config = _get_config_or_404(db, config_id)
    if str(config.id) == DEFAULT_CONFIGURATION_ID:
        raise _err(409, "DEFAULT_FORM", "The built-in default form cannot be retired; activate another default instead")
    config.status, config.is_active = "retired", False
    _audit(db, configuration_id=config.id, version_id=None, action="retired", actor_id=_actor(user))
    db.commit()
    return _summary(db, config)


def list_versions(db: Session, config_id: UUID) -> list[dict]:
    _get_config_or_404(db, config_id)
    return [version_out(v) for v in db.query(Version).filter(Version.configuration_id == config_id).order_by(Version.version.desc()).all()]


def get_version(db: Session, config_id: UUID, version_id: UUID) -> dict:
    _get_config_or_404(db, config_id)
    version = db.query(Version).filter(Version.configuration_id == config_id, Version.id == version_id).first()
    if not version:
        raise _err(404, "VERSION_NOT_FOUND", "Version not found")
    return version_out(version)


def list_audit(db: Session, config_id: UUID) -> list[dict]:
    _get_config_or_404(db, config_id)
    rows = db.query(Audit).filter(Audit.configuration_id == config_id).order_by(Audit.created_at.asc()).all()
    return [{"id": r.id, "version_id": r.version_id, "actor_id": r.actor_id, "action": r.action, "before": r.before, "after": r.after, "created_at": r.created_at} for r in rows]
