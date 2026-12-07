"""The account behind an Event session's speaker (docs/event-session-speakers.md).

A session keeps `speaker` (the name shown) and, optionally, `speaker_user_id`: the person's global application user id
(`userId` of the tenant member list, never the membership `id`). Only the id gives anyone anything, such as the session in
their calendar; a typed name never does.

Rules when sessions are saved:
* a new or changed `speaker_user_id` must be an active staff member of the business that owns the Event;
* `null` or "" removes the link;
* a session sent without the key keeps its link while its speaker name is unchanged, so an older client that only knows
  names does not wipe it, and loses it when a different name is typed.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException

KEY = "speaker_user_id"

# Roles of a tenant member who may be the speaker of a session. A learner / external user may not.
ELIGIBLE_ROLES = {"provider", "internal_user", "staff", "admin", "tenant_admin", "tenant_owner", "enterprise_admin"}


def _refuse(reason: str, message: str, user_id: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": "SPEAKER_NOT_ELIGIBLE", "reason": reason, "message": message, KEY: user_id})


def _same_name(a, b) -> bool:
    return " ".join(str(a or "").split()).casefold() == " ".join(str(b or "").split()).casefold()


def _user_id(value) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError):
        raise _refuse("invalid_id", f"{KEY} must be a user id (UUID)", str(value))


class _Members:
    """The owning business's member list, fetched once and only when an assignment is new or changed."""

    def __init__(self, tenant_id, access_token: str | None):
        self.tenant_id, self.access_token, self._records = tenant_id, access_token, None

    def name_of(self, user_id: str) -> str | None:
        """The member's name; raises unless they may be a speaker."""
        from app.services import chat_user_names
        from app.services import event_notification_service as identity

        if self._records is None:
            try:
                tenant = UUID(str(self.tenant_id))
            except (ValueError, TypeError):
                raise _refuse("event_has_no_business", "This event has no owning business, so a speaker account cannot be linked", user_id)
            self._records = identity.owning_tenant_users(tenant, self.access_token)[0] or []
            if not self._records:  # the lookup returns nothing when it fails; a business with a signed-in manager is never empty
                self._records = None
                raise HTTPException(status_code=503, detail={
                    "code": "SPEAKER_CHECK_UNAVAILABLE", "message": "The business's members could not be checked right now. Try again shortly"})
        wanted = UUID(user_id)
        mine = [r for r in self._records if identity._user_id(r) == wanted]
        if not mine:
            if any(user_id in (str(r.get("id")), str(r.get("membershipId"))) for r in self._records):
                raise _refuse("membership_id_sent", "Send the member's userId, not the membership id", user_id)
            raise _refuse("not_a_member", "This person is not a member of the business that owns the event", user_id)
        active = [r for r in mine if identity._active(r)]
        if not active:
            raise _refuse("membership_inactive", "This person's membership is not active", user_id)
        roles = set()
        for record in active:
            roles |= identity._roles(record) | {str(x).lower() for x in record.get("tenantRbacRoles") or []}
        if not roles & ELIGIBLE_ROLES:
            raise _refuse("role_not_eligible", "Only a provider, staff member or admin of the business can be a speaker", user_id)
        return next((name for name in (chat_user_names.extract_display_name(r) for r in active) if name), None)


def prepare_list(sessions: list | None, stored: list | None, *, tenant_id, access_token: str | None) -> list | None:
    """A whole `sessions[]` about to be saved (event create and edit), with each speaker link checked or carried over."""
    if sessions is None:
        return None
    before = {str(s["id"]): s for s in (stored or []) if isinstance(s, dict) and s.get("id")}
    members = _Members(tenant_id, access_token)
    result = []
    for session in sessions:
        if not isinstance(session, dict):
            result.append(session)
            continue
        session = dict(session)
        old = before.get(str(session.get("id"))) if session.get("id") else None
        linked = (old or {}).get(KEY)
        if KEY not in session:
            if linked and _same_name(session.get("speaker"), old.get("speaker")):
                session[KEY] = linked
        elif session[KEY] in (None, ""):
            session.pop(KEY)
        else:
            session[KEY] = _user_id(session[KEY])
            if session[KEY] != linked:
                name = members.name_of(session[KEY])
                if not str(session.get("speaker") or "").strip():
                    session["speaker"] = name
        result.append(session)
    return result


def prepare_update(stored: dict, updates: dict, *, tenant_id, access_token: str | None) -> dict:
    """The changed fields of one session (session edit). Returns them, ready to merge; a removed link is `None`."""
    updates = dict(updates)
    linked = stored.get(KEY)
    if KEY not in updates:
        if linked and "speaker" in updates and not _same_name(updates["speaker"], stored.get("speaker")):
            updates[KEY] = None  # another name was typed: the old account is no longer the speaker
    elif updates[KEY] in (None, ""):
        updates[KEY] = None
    else:
        updates[KEY] = _user_id(updates[KEY])
        if updates[KEY] != linked:
            name = _Members(tenant_id, access_token).name_of(updates[KEY])
            if not str(updates.get("speaker") or "").strip():
                updates["speaker"] = name
    return updates


def without_links(sessions: list | None) -> list | None:
    """For readers outside the owning business: the speaker's name stays, the account id is left out."""
    if not sessions:
        return sessions
    return [{k: v for k, v in s.items() if k != KEY} if isinstance(s, dict) else s for s in sessions]
