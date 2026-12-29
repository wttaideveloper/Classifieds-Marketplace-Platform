"""The scheduled Live lessons of a Training's curriculum (`sections[].lessons[]` with type "live"), as sessions that can have a meeting, appear in
calendars and be invited to. They are separate from the older standalone live sessions (table `training_live_sessions`); both are supported.

A lesson counts when it is type "live" (or "venue": the same rules, but in person, with no meeting), not a draft, and has a start time: `scheduled_at`, else an ISO timestamp in `schedule` (the lesson's, else its
section's). A value without an offset is wall-clock time in the Training's `time_zone`. Length: `duration_minutes`, else a numeric `duration`, else 60.
Instructor: the lesson's `instructor_id`, else the section's, else the Training's.

Its meeting is `meeting_links` (resource_type "training_lesson", resource_id = the Training, scope = the lesson id). The link is also written onto the
lesson (`meeting_link` / `join_url`), which the course content already shows to enrolled learners only.
"""
from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.meeting_model import MeetingLink
from app.services import meeting_capacity
from app.services import meeting_service as ms

logger = logging.getLogger(__name__)

KIND = "training_lesson"
WITHDRAWN = ("unpublished", "suspended", "cancelled", "archived", "rejected")
_locks: dict = {}


@dataclass
class Lesson:
    id: str
    title: str
    description: str | None
    start_utc: datetime              # naive UTC
    minutes: int
    instructor_id: str | None
    own_link: str | None             # the link saved on the lesson itself (not the Training-wide one)
    location: str | None = None      # venue lessons: "venue, address", the lesson's own else the Training's

    @property
    def end_utc(self) -> datetime:
        return self.start_utc + timedelta(minutes=self.minutes)


def _parse(value) -> datetime | None:
    if isinstance(value, dict):
        value = next((value[k] for k in ("scheduled_at", "datetime", "start", "date") if value.get(k)), None)
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or "T" not in value and " " not in value.strip():
        return None                                  # "Tue 7:00 AM" style text is not a moment in time
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _minutes(item: dict) -> int:
    for key in ("duration_minutes", "duration"):
        try:
            value = int(str(item.get(key)).strip())
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 60


def _items(training):
    """(section, lesson dict) for every curriculum item."""
    for section in training.sections or []:
        if not isinstance(section, dict):
            continue
        for item in section.get("lessons") or section.get("items") or []:
            if isinstance(item, dict) and item.get("id"):
                yield section, item


def lessons(training) -> list[Lesson]:
    """The Live lessons: the ones that can have a meeting."""
    return _scheduled(training, "live")


def venue_lessons(training) -> list[Lesson]:
    """The in-person lessons: calendar entries and invitations with a place, never a meeting."""
    return _scheduled(training, "venue")


def _place(item: dict, training) -> str | None:
    own = [item.get("venue"), item.get("address")]
    parts = own if any(own) else [training.venue, training.address]           # never one lesson's room at the Training's address
    return ", ".join(str(p).strip() for p in parts if p and str(p).strip()) or None


def _scheduled(training, kind: str) -> list[Lesson]:
    out = []
    shared = ms._real_link(training.meeting_link)
    for section, item in _items(training):
        if item.get("type") != kind or item.get("is_draft"):
            continue
        when = _parse(item.get("scheduled_at")) or _parse(item.get("schedule")) or _parse(section.get("schedule"))
        if when is None:
            continue
        own = ms._real_link(item.get("meeting_link") or item.get("join_url"))
        instructor = item.get("instructor_id") or section.get("instructor_id") or training.instructor_id
        out.append(Lesson(id=str(item["id"])[:100], title=item.get("title") or ("Live lesson" if kind == "live" else "Venue lesson"), description=item.get("join_meta"), start_utc=ms._utc(when, training),
                          minutes=_minutes(item), instructor_id=str(instructor) if instructor else None, own_link=None if own == shared else own,
                          location=_place(item, training) if kind == "venue" else None))
    return sorted(out, key=lambda lesson: lesson.start_utc)


def find(training, lesson_id: str) -> Lesson | None:
    return next((lesson for lesson in lessons(training) if lesson.id == str(lesson_id)), None)


def lesson_item(training, lesson_id: str) -> dict | None:
    return next((item for _, item in _items(training) if str(item.get("id"))[:100] == str(lesson_id)), None)


def target(db: Session, training, lesson_id: str) -> ms.Target:
    lesson = find(training, lesson_id)
    item = lesson_item(training, lesson_id)

    def store(link, provider):
        if db is not None:
            db.refresh(training, attribute_names=["sections"], with_for_update=True)        # an author may have saved while the provider was answering
        row = lesson_item(training, lesson_id)
        if row is None:
            return
        row["meeting_link"] = row["join_url"] = link
        flag_modified(training, "sections")

    current = lambda: find(training, lesson_id)  # noqa: E731
    return ms.Target(kind=KIND, owner=training, resource_id=training.id, scope=str(lesson_id)[:100], tenant_id=ms.training_tenant(training),
                     title=(lesson.title if lesson else (item or {}).get("title")) or "Live lesson", description=lesson.description if lesson else None,
                     start=lambda: current().start_utc if current() else None, end=lambda: current().end_utc if current() else None, virtual=True,
                     eligible=training.status == "published", stored_link=lambda: current().own_link if current() else None, store=store,
                     notify_target={"training_id": training.id}, label="live lesson", not_virtual_message="A live lesson is always virtual",
                     audience=lambda: meeting_capacity.positive(training.capacity))


def preset_meeting(db: Session, training, lesson_id: str, provider: str | None, auto_generate: bool | None) -> str | None:
    """The provider and automatic switch sent with a lesson's own save. Called BEFORE the lesson is committed, so the first meeting is already made
    with them. "other" = the author supplies the link: nothing is generated. Returns the provider to switch to when a meeting already exists (the
    caller does that after the commit); 409 when that provider cannot be used, so nothing is saved."""
    item = lesson_item(training, lesson_id)
    if (provider is None and auto_generate is None) or item is None or item.get("type") != "live" or ms.training_tenant(training) is None:
        return None
    t = target(db, training, lesson_id)
    row = ms._row(db, t)
    if auto_generate is not None:
        row.auto_generate = auto_generate
    if provider == "other":
        row.auto_generate = False
    elif provider:
        if row.external_id:
            if provider != ms.made_by(db, row):
                ms.require_usable(db, row.tenant_id, provider)
                ms.require_capacity(db, row.tenant_id, provider, meeting_capacity.participants(t, row))
                return provider
        row.provider = provider
    return None


def rows(db: Session, training_id) -> list[MeetingLink]:
    return db.query(MeetingLink).filter(MeetingLink.resource_type == KIND, MeetingLink.resource_id == training_id).all()


def _schedule_key(lesson: Lesson) -> str:
    return hashlib.sha256(f"{lesson.title}|{lesson.start_utc.isoformat()}|{lesson.minutes}".encode()).hexdigest()


def remove_all(db: Session, training, reason: str) -> None:
    for row in rows(db, training.id):
        ms.remove_generated_row(db, row, reason=reason, target=target(db, training, row.scope) if lesson_item(training, row.scope) else None)


def reconcile(db: Session, training) -> None:
    """Bring the lessons' meetings in line with the curriculum: create (published, automatic links on), move, adopt a link the author typed, and delete
    the meetings of lessons that are gone. Runs in the background after a Training changes; never raises."""
    lock = _locks.setdefault(training.id, threading.Lock())
    with lock:
        try:
            _reconcile(db, training)
        except Exception:
            db.rollback()
            logger.exception("live lesson meetings of training %s failed", training.id)


def _reconcile(db: Session, training) -> None:
    existing = {row.scope: row for row in rows(db, training.id)}
    if training.is_deleted or training.status in WITHDRAWN:
        if existing:
            remove_all(db, training, "cancelled" if training.status == "cancelled" else "withdrawn")
        return
    current = {lesson.id: lesson for lesson in lessons(training)}
    for scope, row in existing.items():
        if scope not in current:                                          # deleted, unscheduled, made a draft or no longer "live"
            kept = lesson_item(training, scope) is not None
            ms.remove_generated_row(db, row, reason="withdrawn", target=target(db, training, scope) if kept else None)
            if not kept:                                                  # a lesson that still exists keeps its chosen provider and switch
                db.delete(row)
                db.commit()
    if ms.training_tenant(training) is None:
        return
    for lesson in current.values():
        t = target(db, training, lesson.id)
        row = ms._row(db, t)
        key = _schedule_key(lesson)
        if lesson.own_link and lesson.own_link != (row.join_url or ""):
            row.manual_link = lesson.own_link                             # typed by the author: wins over a generated one
        elif not lesson.own_link and row.manual_link:
            row.manual_link = None                                        # the author cleared it
        ms._apply(row, t)
        db.commit()
        moved = row.status == "created" and row.schedule_key not in (None, key)
        if t.eligible and lesson.end_utc > datetime.utcnow():
            ms.generate(db, t)
        row = ms._row(db, t)
        if moved:
            ms.push_schedule(db, t)
        if row.status == "created":
            row.schedule_key = key
        db.commit()
