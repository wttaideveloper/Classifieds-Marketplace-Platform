"""Gamification: points for useful actions, badges, levels and a leaderboard (docs/gamification-api.md).

The rules and badges have built-in defaults (app/services/gamification_service.py); a row here overrides the default with the same key.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID

from app.db.database import Base


class GamificationRule(Base):
    """What one kind of event is worth."""

    __tablename__ = "gamification_rules"

    event_key = Column(String(40), primary_key=True)
    label = Column(String(120), nullable=False)
    points = Column(Integer, nullable=False, default=0)
    daily_limit = Column(Integer)                                  # most awards one person can get for it per UTC day; null = no limit
    active = Column(Boolean, nullable=False, default=True)
    updated_by = Column(UUID(as_uuid=True))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class GamificationBadge(Base):
    __tablename__ = "gamification_badges"

    code = Column(String(40), primary_key=True)
    name = Column(String(80), nullable=False)
    description = Column(String(255))
    metric = Column(String(10), nullable=False, default="count")   # count = awards of event_key; points = total points
    event_key = Column(String(40))                                 # needed when metric is count
    threshold = Column(Integer, nullable=False, default=1)
    active = Column(Boolean, nullable=False, default=True)
    updated_by = Column(UUID(as_uuid=True))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class GamificationProfile(Base):
    """One row per person who has earned anything: the running total and whether they appear on the leaderboard."""

    __tablename__ = "gamification_profiles"

    user_id = Column(UUID(as_uuid=True), primary_key=True)
    display_name = Column(String(120))                             # never an email address
    total_points = Column(Integer, nullable=False, default=0, index=True)
    show_on_leaderboard = Column(Boolean, nullable=False, default=True)
    tenant_id = Column(UUID(as_uuid=True), index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class GamificationPoint(Base):
    """The ledger: one row per award. (user, event, source) is unique, so an event that is reported twice counts once."""

    __tablename__ = "gamification_points"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    event_key = Column(String(40), nullable=False)
    source_id = Column(String(64), nullable=False)                 # what earned it: a booking id, a review id ...
    points = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    __table_args__ = (UniqueConstraint("user_id", "event_key", "source_id", name="uq_gamification_points_event"),
                      Index("ix_gamification_points_user_event", "user_id", "event_key"))


class GamificationUserBadge(Base):
    __tablename__ = "gamification_user_badges"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    badge_code = Column(String(40), nullable=False)
    awarded_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "badge_code", name="uq_gamification_user_badge"),)
