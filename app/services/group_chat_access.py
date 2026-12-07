"""Which messages of a group a person may read. Every read path (messages, search, pins, files, attachments) asks here.

What someone may read is a list of time ranges (after, up to]:

* An active member: from when they joined, or earlier where the group shares history (`history_visibility`). Care groups
  never widen this: there history is shared one person at a time (share-history).
* Someone who left keeps what they could read, up to the moment they left, and nothing after. If they are invited back
  and accept, those periods stay readable and the time they were away does not (unless the group shares history).
* Someone who withdrew consent: the same, but only when GROUP_WITHDRAWN_HISTORY_ENABLED is on. It is off by default.
* Someone an admin removed, and anyone who only ever was invited, reads nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, false, or_, true
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.chat_model import ChatAttachment, Conversation, ConversationParticipant, Message
from app.models.group_chat_model import GroupConsent
from app.services import group_chat_common as common

FROM_JOIN, FULL_HISTORY, FROM_DATE = "from_join_date", "full_history", "from_date"
LEFT, WITHDRAWN = "left", "consent_withdrawn"


def effective_from(conversation: Conversation, joined: datetime | None) -> datetime | None:
    """Where a member who joined at `joined` may start reading, under the group's current setting. None = the beginning."""
    if joined is None or conversation.group_kind == "care":
        return joined
    mode = conversation.history_visibility or FROM_JOIN
    if mode == FULL_HISTORY:
        return None
    if mode == FROM_DATE and conversation.history_visible_from is not None:
        return min(joined, conversation.history_visible_from)
    return joined


def _later(a: datetime | None, b: datetime | None) -> datetime | None:
    """The more restrictive of two starting points (None is the beginning)."""
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def _parse(value) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _consent_was_withdrawn(db: Session, member: ConversationParticipant) -> bool:
    latest = (
        db.query(GroupConsent.withdrawn_at)
        .filter(GroupConsent.conversation_id == member.conversation_id, GroupConsent.user_id == member.user_id)
        .order_by(GroupConsent.granted_at.desc()).first()
    )
    return latest is not None and latest[0] is not None


def periods(db: Session, member: ConversationParticipant) -> list[dict]:
    """The finished periods this person may read back, oldest first."""
    found = [
        {"joined": _parse(p.get("joined")), "from": _parse(p.get("from")), "to": _parse(p.get("to")), "reason": p.get("reason") or LEFT}
        for p in (member.past_access or [])
    ]
    # someone who left before periods were recorded: their row still says when they joined and when they left
    if member.membership_status == "left" and member.left_at is not None and not any(p["to"] == member.left_at for p in found):
        found.append({"joined": member.history_from, "from": member.history_from, "to": member.left_at,
                      "reason": WITHDRAWN if _consent_was_withdrawn(db, member) else LEFT})
    return found


def _store(member: ConversationParticipant, found: list[dict]) -> None:
    member.past_access = [
        {"joined": _iso(p["joined"]), "from": _iso(p["from"]), "to": _iso(p["to"]), "reason": p["reason"]} for p in found
    ]
    member.former_at = found[-1]["to"] if found else None


def close_period(db: Session, conversation: Conversation, member: ConversationParticipant, ended_at: datetime, reason: str) -> None:
    """The member is leaving: remember what they could read. Call before changing their status."""
    found = periods(db, member)
    found.append({"joined": member.history_from, "from": effective_from(conversation, member.history_from), "to": ended_at, "reason": reason})
    _store(member, found)


def keep_periods(db: Session, member: ConversationParticipant) -> None:
    """Before a former member's row is reused for a new invitation."""
    found = periods(db, member)
    if found:
        _store(member, found)


def mark_withdrawn(db: Session, member: ConversationParticipant) -> None:
    """Consent taken back after leaving: the rule for withdrawn people applies to everything they had."""
    found = periods(db, member)
    if found:
        found[-1]["reason"] = WITHDRAWN
        _store(member, found)


def revoke(member: ConversationParticipant) -> None:
    """Removed by an admin: nothing to read back."""
    member.past_access, member.former_at = [], None


@dataclass
class Standing:
    """Where a person stands in a group they are not, or no longer, an active member of."""
    former: bool = False
    withdrawn: bool = False
    ended_at: datetime | None = None
    readable: bool = False


def standing(db: Session, member: ConversationParticipant | None) -> Standing:
    if member is None or member.membership_status == "active":
        return Standing()
    found = periods(db, member)
    if not found:
        return Standing()
    withdrawn = found[-1]["reason"] == WITHDRAWN
    return Standing(former=True, withdrawn=withdrawn, ended_at=found[-1]["to"],
                    readable=not withdrawn or settings.GROUP_WITHDRAWN_HISTORY_ENABLED)


def ranges(db: Session, conversation: Conversation, member: ConversationParticipant | None) -> list[tuple]:
    """[(after, up_to), ...]; None means no limit on that side. Empty: nothing."""
    if member is None:
        return []
    active = member.membership_status == "active"
    if not active and not standing(db, member).readable:
        return []
    # a finished period never widens when the group's setting does, and narrows when it does
    found = [(_later(p["from"], effective_from(conversation, p["joined"])), p["to"]) for p in periods(db, member)]
    if active:
        found.append((effective_from(conversation, member.history_from), None))
    return found


def sql_filter(found: list[tuple], column=Message.created_at):
    clauses = []
    for after, up_to in found:
        parts = ([column > after] if after is not None else []) + ([column <= up_to] if up_to is not None else [])
        if not parts:
            return true()
        clauses.append(and_(*parts))
    return or_(*clauses) if clauses else false()


def can_see(found: list[tuple], when: datetime) -> bool:
    return any((after is None or when > after) and (up_to is None or when <= up_to) for after, up_to in found)


@dataclass
class Reader:
    member: ConversationParticipant
    ranges: list
    former: bool
    cutoff: datetime | None  # a former member sees things as they were at this moment

    def filter(self, column=Message.created_at):
        return sql_filter(self.ranges, column)

    def sees(self, when: datetime) -> bool:
        return can_see(self.ranges, when)


def reader_for(db: Session, conversation: Conversation, member: ConversationParticipant) -> Reader:
    former = member.membership_status != "active"
    return Reader(member, ranges(db, conversation, member), former, standing(db, member).ended_at if former else None)


def reader(db: Session, conversation: Conversation, current_user: dict, *, detail: str = "You are not a member of this group") -> Reader:
    """The caller as a reader: an active member, or a former one with history to read back. 403 for everyone else."""
    member = common.get_member(db, conversation.id, common.user_uuid(current_user))
    if member is None or (member.membership_status != "active" and not standing(db, member).readable):
        raise HTTPException(status_code=403, detail=detail)
    return reader_for(db, conversation, member)


def as_of(message: Message, cutoff: datetime | None) -> tuple[str | None, bool, datetime | None]:
    """(content, is_edited, edited_at) as they were at `cutoff`: a former member does not get edits made after they left."""
    if cutoff is None or not message.edited_at or message.edited_at <= cutoff:
        return message.content, bool(message.is_edited), message.edited_at
    content, edited_at = message.content, None
    for version in message.edit_history or []:  # oldest first: {"content" before the edit, "edited_at" of that edit}
        if _parse(version.get("edited_at")) > cutoff:
            content = version.get("content")
            break
        edited_at = _parse(version.get("edited_at"))
    return content, edited_at is not None, edited_at


def assert_attachment_access(db: Session, current_user: dict, attachment: ChatAttachment, *, active_only: bool = False) -> bool:
    """For an attachment of a group: 403 / 404 unless the caller may read a message that carries it. False for any other
    conversation (the caller applies its own rule)."""
    conversation = db.query(Conversation).filter(Conversation.id == attachment.conversation_id).first()
    if conversation is None or conversation.conversation_type != common.GROUP_TYPE:
        return False
    refusal = "You are not a participant in this conversation"
    view = reader(db, conversation, current_user, detail=refusal)
    if active_only and view.former:
        raise HTTPException(status_code=403, detail=refusal)
    user_id: UUID = view.member.user_id
    carrying = (
        db.query(Message)
        .filter(Message.conversation_id == conversation.id, Message.attachment_id == attachment.id, Message.is_deleted.is_(False))
        .all()
    )
    if not carrying and not view.former:
        return True  # uploaded and not sent yet
    may_see_hidden = attachment.uploaded_by == user_id or (not view.former and view.member.group_role == "owner")
    if any(view.sees(m.created_at) and (not m.hidden_kind or may_see_hidden) for m in carrying):
        return True
    raise HTTPException(status_code=404, detail="Attachment not found")
