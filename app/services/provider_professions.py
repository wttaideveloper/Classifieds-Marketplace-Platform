"""The kinds of individual provider that can register (physician, dietitian, coach ...). Built-in defaults; a Super Admin's row overrides one or adds a new one."""
import re

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.physician_model import ProviderProfession

# code: (label, requires_credentials)
DEFAULTS = {
    "physician": ("Physician", True),
    "psychologist": ("Psychologist / therapist", True),
    "physiotherapist": ("Physiotherapist", True),
    "dietitian": ("Dietitian", True),
    "nutritionist": ("Nutritionist", False),
    "coach": ("Coach", False),
    "fitness_trainer": ("Fitness trainer", False),
    "other_healthcare": ("Other healthcare professional", True),
}


def _all(db: Session) -> dict[str, dict]:
    out = {c: {"code": c, "label": v[0], "requires_credentials": v[1], "active": True, "custom": False} for c, v in DEFAULTS.items()}
    for row in db.query(ProviderProfession).all():
        out[row.code] = {"code": row.code, "label": row.label, "requires_credentials": row.requires_credentials, "active": row.active, "custom": True}
    return out


def listing(db: Session, *, include_inactive: bool = False) -> list[dict]:
    return [p for p in _all(db).values() if include_inactive or p["active"]]


def get(db: Session, code: str | None) -> dict | None:
    return _all(db).get(code or "physician")


def label(db: Session, code: str | None) -> str:
    found = get(db, code)
    return found["label"] if found else (code or "Physician")


def requires_credentials(db: Session, code: str | None) -> bool:
    found = get(db, code)
    return True if found is None else found["requires_credentials"]


def require_active(db: Session, code: str) -> None:
    found = get(db, code)
    if found is None or not found["active"]:
        raise HTTPException(422, {"code": "PROFESSION_NOT_SUPPORTED", "message": f"'{code}' is not a profession that can register. See GET /physicians/professions"})


def save(db: Session, actor: dict, code: str, body) -> dict:
    if actor.get("role") != "super_admin":
        raise HTTPException(403, "Only a Super Admin can change professions")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,29}", code):
        raise HTTPException(422, {"code": "INVALID_CODE", "message": "code is 2 to 30 lower case letters, digits and underscores, starting with a letter"})
    row = db.get(ProviderProfession, code)
    if row is None:
        row = ProviderProfession(code=code)
        db.add(row)
    row.label, row.requires_credentials, row.active = body.label, body.requires_credentials, body.active
    try:
        row.updated_by = __import__("uuid").UUID(str(actor.get("id")))
    except (ValueError, TypeError):
        pass
    db.commit()
    return _all(db)[code]
