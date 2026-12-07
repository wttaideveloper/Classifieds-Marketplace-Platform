"""The QA follow-up for group chat: group display names, history visibility, read-only history after leaving or
withdrawing, reaction details and notifications, read receipts, invitation answers, filters, my reports, audit names.
See docs/group-chat-qa-followup.md (the item numbers below are the ones in that document)."""
from datetime import datetime
from uuid import UUID

import pytest

from app.core.config import settings
from app.models.chat_model import ChatAttachment, ConversationParticipant
from app.models.group_chat_model import GroupAuditLog
from app.services import group_chat_access
from tests.group_chat_support import (
    accept, joined_group, make_group, messages_of, say, texts, uid, world,  # noqa: F401
)
from tests.test_group_chat_training import create as create_training_group, tw  # noqa: F401

API = "/api/v1/groups"


@pytest.fixture
def program(world):
    p = world.people
    return joined_group(world, members=[p.mehta, p.priya, p.ravi])


def get(w, user, path, **params):
    return w.as_user(user).get(f"{API}{path}", params=params)


def said(w, user, group_id):
    """The user's visible chat lines, without the system ones."""
    return [m["content"] for m in messages_of(w, user, group_id)["items"] if m["message_type"] != "system"]


def sent(w, category):
    return [n for n in w.notifications if n["category"] == category]


def share_history(w, user, group_id, mode="full_history", **extra):
    return w.as_user(user).patch(f"{API}/{group_id}/settings", json={"history_visibility": mode, **extra})


def react(w, user, group_id, message_id, emoji="👍"):
    return w.as_user(user).put(f"{API}/{group_id}/messages/{message_id}/reactions", json={"emoji": emoji})


def mine(w, user, **params):
    return {g["name"]: g for g in get(w, user, "", **params).json()["items"]}


def attach(w, user, group_id, name="plan.pdf"):
    row = ChatAttachment(conversation_id=UUID(group_id), uploaded_by=uid(user), file_name=name, file_path="x",
                         mime_type="application/pdf", file_size=3, attachment_type="document")
    w.db.add(row)
    w.db.commit()
    message = say(w, user, group_id, "see file", attachment_id=str(row.id), message_type="document").json()
    return str(row.id), message


def can_download(w, user, attachment_id):
    member = {"id": user["id"], "role": user["role"]}
    try:
        group_chat_access.assert_attachment_access(w.db, member, w.db.get(ChatAttachment, UUID(attachment_id)))
    except Exception as exc:
        return getattr(exc, "status_code", None)
    return 200


# ---------------------------------------------------------------- #40 the name chosen for a group

def test_the_chosen_name_is_what_members_and_messages_show(world):
    p = world.people
    group = make_group(world, invitees=[p.mehta, p.priya])
    accept(world, p.mehta, group["id"], display_name="enxoooo")
    accept(world, p.priya, group["id"])
    say(world, p.mehta, group["id"], "hello")

    for viewer in (p.rao, p.priya, p.mehta):
        message = messages_of(world, viewer, group["id"])["items"][-1]
        assert message["sender_name"] == "enxoooo" and message["sender_account_name"] == "Dr Mehta"
        member = [m for m in get(world, viewer, f"/{group['id']}/members").json()["members"] if m["user_id"] == p.mehta["id"]][0]
        assert (member["name"], member["display_name"], member["account_name"]) == ("enxoooo", "enxoooo", "Dr Mehta")


def test_a_patient_never_learns_another_patients_account_name(world):
    p = world.people
    group = make_group(world, invitees=[p.priya, p.ravi])
    accept(world, p.priya, group["id"], display_name="Pri")
    accept(world, p.ravi, group["id"])

    seen = {m["user_id"]: m for m in get(world, p.ravi, f"/{group['id']}/members").json()["members"]}
    assert seen[p.priya["id"]]["name"] == "Pri" and seen[p.priya["id"]]["account_name"] is None
    owner_view = {m["user_id"]: m for m in get(world, p.rao, f"/{group['id']}/members").json()["members"]}
    assert owner_view[p.priya["id"]]["account_name"] == "Priya Sharma"


def test_a_member_can_set_or_clear_their_name_later(world, program):
    p = world.people
    url = f"{API}/{program['id']}/preferences"

    assert world.as_user(p.mehta).patch(url, json={"display_name": "Coach M"}).json()["my_display_name"] == "Coach M"
    assert world.as_user(p.mehta).patch(url, json={"display_name": ""}).json()["my_display_name"] is None
    assert world.as_user(p.mehta).patch(url, json={"display_name": "a@b.com"}).status_code == 422


def test_clearing_a_name_stops_other_patients_seeing_it(world):
    p = world.people
    group = make_group(world, invitees=[p.priya, p.ravi])
    accept(world, p.priya, group["id"], display_name="Pri")
    accept(world, p.ravi, group["id"])

    world.as_user(p.priya).patch(f"{API}/{group['id']}/preferences", json={"display_name": ""})

    seen = {m["user_id"]: m["name"] for m in get(world, p.ravi, f"/{group['id']}/members").json()["members"]}
    assert seen[p.priya["id"]] == "Priya S."


# ---------------------------------------------------------------- #40 / #61 / #81 the inviter hears the answer

def test_only_the_inviter_is_told_about_an_acceptance_or_a_decline(world):
    p = world.people
    group = make_group(world, invitees=[p.priya, p.ravi, p.mehta])
    accept(world, p.mehta, group["id"])
    world.as_user(p.rao).patch(f"{API}/{group['id']}/members/{p.mehta['id']}/role", json={"role": "admin"})
    world.notifications.clear()

    accept(world, p.priya, group["id"], display_name="Pri")
    world.as_user(p.ravi).post(f"{API}/{group['id']}/decline", json={})

    (accepted,), (declined,) = sent(world, "group_invitation_accepted"), sent(world, "group_invitation_declined")
    assert accepted["user_ids"] == [uid(p.rao)] and declined["user_ids"] == [uid(p.rao)]
    assert accepted["metadata"]["member_name"] == "Pri" and declined["metadata"]["member_name"] == "Ravi Kumar"
    assert declined["metadata"]["action"] == "declined" and declined["metadata"]["responded_at"].endswith("Z")
    assert declined["metadata"]["conversation_id"] == group["id"] and declined["metadata"]["deep_link"] == f"/groups/{group['id']}"


def test_a_muted_inviter_is_not_notified(world):
    p = world.people
    group = make_group(world, invitees=[p.priya])
    world.as_user(p.rao).patch(f"{API}/{group['id']}/preferences", json={"muted": True})

    accept(world, p.priya, group["id"])

    assert sent(world, "group_invitation_accepted") == []


def test_a_care_group_answer_stays_inside_the_app(world):
    p = world.people
    group = make_group(world, kind="care", invitees=[p.priya])
    accept(world, p.priya, group["id"])

    assert sent(world, "group_invitation_accepted")[0]["channels"] == ["in_app"]


def test_sent_invitations_show_each_answer(world):
    p = world.people
    group = make_group(world, invitees=[p.priya, p.ravi, p.asha, p.mehta])
    accept(world, p.priya, group["id"])
    world.as_user(p.ravi).post(f"{API}/{group['id']}/decline", json={})
    world.as_user(p.rao).delete(f"{API}/{group['id']}/members/{p.asha['id']}")

    body = get(world, p.rao, "/invitations/sent").json()
    assert body["total"] == 4
    assert {i["recipient_name"]: i["status"] for i in body["items"]} == {
        "Priya Sharma": "accepted", "Ravi Kumar": "declined", "Asha Iyer": "withdrawn", "Dr Mehta": "pending"}
    for status in ("accepted", "declined", "withdrawn", "pending"):
        assert get(world, p.rao, "/invitations/sent", status=status).json()["total"] == 1
    assert len(get(world, p.rao, "/invitations/sent", page=2, page_size=3).json()["items"]) == 1
    assert get(world, p.priya, "/invitations/sent").json()["total"] == 0


# ---------------------------------------------------------------- #42 history before joining

def test_history_from_before_joining_is_shared_only_when_the_group_says_so(world):
    p = world.people
    group = make_group(world, invitees=[p.priya])
    say(world, p.rao, group["id"], "before priya")
    attachment, _ = attach(world, p.rao, group["id"])
    accept(world, p.priya, group["id"])
    assert "before priya" not in said(world, p.priya, group["id"]) and can_download(world, p.priya, attachment) == 404

    changed = share_history(world, p.rao, group["id"])
    assert changed.status_code == 200 and changed.json()["history_visibility"] == "full_history"

    assert "before priya" in said(world, p.priya, group["id"])
    assert get(world, p.priya, f"/{group['id']}/search", q="before").json()["items"]
    assert get(world, p.priya, f"/{group['id']}/files").json()["items"]
    assert can_download(world, p.priya, attachment) == 200
    assert messages_of(world, p.priya, group["id"])["unread_count"] == 0  # old messages do not arrive as unread
    assert any("visible to members" in (t or "") for t in texts(messages_of(world, p.priya, group["id"])))
    assert "history_visibility_changed" in [a["action"] for a in get(world, p.rao, f"/{group['id']}/audit").json()["items"]]

    share_history(world, p.rao, group["id"], "from_join_date")
    assert "before priya" not in said(world, p.priya, group["id"])


def test_history_from_a_date(world):
    p = world.people
    group = make_group(world, invitees=[p.priya])
    say(world, p.rao, group["id"], "old")
    cut = datetime.utcnow()
    say(world, p.rao, group["id"], "recent")
    accept(world, p.priya, group["id"])

    assert share_history(world, p.rao, group["id"], "from_date", history_visible_from=cut.isoformat()).status_code == 200

    assert said(world, p.priya, group["id"]) == ["recent"]
    assert share_history(world, p.rao, group["id"], "from_date").status_code == 422


def test_the_invitation_says_that_earlier_history_is_shared(world):
    p = world.people
    group = make_group(world, invitees=[p.priya])
    share_history(world, p.rao, group["id"])

    assert "before they joined" in get(world, p.priya, f"/invitations/{group['id']}").json()["what_members_can_see"]
    assert get(world, p.priya, f"/{group['id']}/messages").status_code == 403  # invited is not a member


def test_who_may_change_history_visibility(world, program):
    p = world.people
    care = joined_group(world, kind="care", members=[p.priya])

    assert share_history(world, p.priya, program["id"]).status_code == 403
    refused = share_history(world, p.rao, care["id"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "HISTORY_VISIBILITY_NOT_ALLOWED"
    assert get(world, p.rao, f"/{program['id']}").json()["permissions"]["can_change_history_visibility"] is True
    assert get(world, p.rao, f"/{care['id']}").json()["permissions"]["can_change_history_visibility"] is False


# ---------------------------------------------------------------- #46 someone who left

def test_a_departed_member_keeps_read_only_history_up_to_leaving(world, program):
    p = world.people
    first = say(world, p.rao, program["id"], "while here").json()
    attachment, _ = attach(world, p.rao, program["id"])
    world.as_user(p.rao).put(f"{API}/{program['id']}/messages/{first['id']}/pin")
    assert world.as_user(p.priya).post(f"{API}/{program['id']}/leave").status_code == 200
    later = say(world, p.rao, program["id"], "after leaving").json()
    late_attachment, _ = attach(world, p.rao, program["id"], "late.pdf")
    world.as_user(p.rao).patch(f"{API}/{program['id']}/messages/{first['id']}", json={"content": "edited afterwards"})
    react(world, p.ravi, program["id"], first["id"])
    world.as_user(p.rao).put(f"{API}/{program['id']}/messages/{later['id']}/pin")
    world.notifications.clear()
    say(world, p.rao, program["id"], "more")

    group = mine(world, p.priya)["Yoga batch Oct 2026"]
    assert (group["membership_status"], group["consent_status"], group["history_access"]) == ("left", "granted", "read_only")
    assert group["left_at"] and group["unread_count"] == 0 and group["my_role"] is None
    assert group["permissions"]["can_post"] is False and group["permissions"]["can_read_history"] is True
    assert get(world, p.priya, f"/{program['id']}").status_code == 200
    body = messages_of(world, p.priya, program["id"])
    assert said(world, p.priya, program["id"]) == ["while here", "see file"]
    assert body["items"][-2]["reactions"] == {} and body["items"][-2]["is_edited"] is False
    assert [m["content"] for m in get(world, p.priya, f"/{program['id']}/search", q="while").json()["items"]] == ["while here"]
    assert get(world, p.priya, f"/{program['id']}/search", q="afterwards").json()["items"] == []
    assert [m["content"] for m in get(world, p.priya, f"/{program['id']}/pinned").json()["items"]] == ["while here"]
    assert [f["file_name"] for f in get(world, p.priya, f"/{program['id']}/files").json()["items"]] == ["plan.pdf"]
    assert can_download(world, p.priya, attachment) == 200 and can_download(world, p.priya, late_attachment) == 404
    assert say(world, p.priya, program["id"], "hi").status_code == 403
    assert world.as_user(p.priya).post(f"{API}/{program['id']}/read").status_code == 403
    assert get(world, p.priya, f"/{program['id']}/members").status_code == 403
    assert all(uid(p.priya) not in n["user_ids"] for n in world.notifications)


def test_active_and_left_filters(world, program):
    p = world.people
    joined_group(world, members=[p.priya], name="Still in")
    world.as_user(p.priya).post(f"{API}/{program['id']}/leave")

    assert list(mine(world, p.priya)) == ["Still in", "Yoga batch Oct 2026"]  # current groups first
    assert list(mine(world, p.priya, membership="active")) == ["Still in"]
    assert list(mine(world, p.priya, membership="left")) == ["Yoga batch Oct 2026"]
    assert get(world, p.priya, "", membership="left", q="Still").json()["total"] == 0


def test_rejoining_needs_an_invitation_and_hides_the_time_away(world, program):
    p = world.people
    say(world, p.rao, program["id"], "one")
    world.as_user(p.priya).post(f"{API}/{program['id']}/leave")
    say(world, p.rao, program["id"], "while away")
    world.as_user(p.rao).post(f"{API}/{program['id']}/members", json={"invitees": [{"user_id": p.priya["id"]}]})

    pending = mine(world, p.priya)["Yoga batch Oct 2026"]
    assert pending["has_pending_invitation"] is True and said(world, p.priya, program["id"]) == ["one"]

    accept(world, p.priya, program["id"])
    say(world, p.rao, program["id"], "back")

    assert said(world, p.priya, program["id"]) == ["one", "back"]
    assert mine(world, p.priya)["Yoga batch Oct 2026"]["membership_status"] == "active"


def test_removal_gives_no_history_and_can_end_a_leavers_history(world, program):
    p = world.people
    world.as_user(p.rao).delete(f"{API}/{program['id']}/members/{p.ravi['id']}")
    assert get(world, p.ravi, f"/{program['id']}/messages").status_code == 403 and mine(world, p.ravi) == {}

    world.as_user(p.priya).post(f"{API}/{program['id']}/leave")
    assert world.as_user(p.rao).delete(f"{API}/{program['id']}/members/{p.priya['id']}").status_code == 200
    assert get(world, p.priya, f"/{program['id']}/messages").status_code == 403 and mine(world, p.priya) == {}


def test_someone_who_left_before_this_change_gets_the_same_view(world, program):
    p = world.people
    say(world, p.rao, program["id"], "one")
    world.as_user(p.priya).post(f"{API}/{program['id']}/leave")
    row = world.db.query(ConversationParticipant).filter_by(conversation_id=UUID(program["id"]), user_id=uid(p.priya)).one()
    row.past_access, row.former_at = None, None  # as a row written before the migration
    world.db.commit()

    assert said(world, p.priya, program["id"]) == ["one"]
    assert mine(world, p.priya)["Yoga batch Oct 2026"]["membership_status"] == "left"


# ---------------------------------------------------------------- #75 / #123 withdrawn consent

def test_a_withdrawn_group_stays_listed_but_unreadable_by_default(world, program):
    p = world.people
    say(world, p.rao, program["id"], "one")
    assert world.as_user(p.priya).post(f"{API}/{program['id']}/consent/withdraw").json()["status"] == "withdrawn"

    group = mine(world, p.priya)["Yoga batch Oct 2026"]
    assert (group["membership_status"], group["consent_status"], group["history_access"]) == ("left", "withdrawn", "none")
    assert group["withdrawn_at"] and group["last_message_preview"] is None and group["description"] is None
    for path in ("", "/messages", "/pinned", "/files"):
        assert get(world, p.priya, f"/{program['id']}{path}").status_code == 403
    entry = [a for a in get(world, p.rao, f"/{program['id']}/audit").json()["items"] if a["action"] == "consent_withdrawn"][0]
    assert entry["details"]["history_access"] == "none" and entry["details"]["withdrawn_at"]


def test_withdrawn_history_can_be_enabled_with_a_cutoff(world, program, monkeypatch):
    monkeypatch.setattr(settings, "GROUP_WITHDRAWN_HISTORY_ENABLED", True)
    p = world.people
    say(world, p.rao, program["id"], "one")
    world.as_user(p.priya).post(f"{API}/{program['id']}/consent/withdraw")
    say(world, p.rao, program["id"], "two")

    assert said(world, p.priya, program["id"]) == ["one"]
    assert get(world, p.priya, f"/{program['id']}").json()["consent_status"] == "withdrawn"


def test_someone_who_left_can_still_withdraw_consent(world, program):
    p = world.people
    world.as_user(p.priya).post(f"{API}/{program['id']}/leave")
    assert mine(world, p.priya)["Yoga batch Oct 2026"]["permissions"]["can_withdraw_consent"] is True

    assert world.as_user(p.priya).post(f"{API}/{program['id']}/consent/withdraw").status_code == 200

    assert get(world, p.priya, f"/{program['id']}/messages").status_code == 403
    assert world.as_user(p.priya).post(f"{API}/{program['id']}/consent/withdraw").status_code == 404


# ---------------------------------------------------------------- #15 / #121 and #58 reactions

def test_who_reacted_without_changing_anything(world, program):
    p = world.people
    message = say(world, p.rao, program["id"], "hello").json()
    react(world, p.priya, program["id"], message["id"], "👍")
    react(world, p.ravi, program["id"], message["id"], "❤️")

    body = get(world, p.ravi, f"/{program['id']}/messages/{message['id']}/reactions").json()
    assert body["total"] == 2 and body["counts"] == {"👍": 1, "❤️": 1}
    assert [(i["display_name"], i["emoji"]) for i in body["items"]] == [("Priya S.", "👍"), ("Ravi Kumar", "❤️")]
    assert get(world, p.rao, f"/{program['id']}/messages/{message['id']}/reactions", emoji="👍").json()["total"] == 1
    assert get(world, p.stranger, f"/{program['id']}/messages/{message['id']}/reactions").status_code == 403


def test_the_author_hears_of_a_reaction_once(world, program):
    p = world.people
    message = say(world, p.rao, program["id"], "class at 6").json()
    react(world, p.rao, program["id"], message["id"])  # their own
    react(world, p.priya, program["id"], message["id"])
    react(world, p.priya, program["id"], message["id"])
    world.as_user(p.priya).delete(f"{API}/{program['id']}/messages/{message['id']}/reactions", params={"emoji": "👍"})
    react(world, p.priya, program["id"], message["id"])

    (notice,) = sent(world, "group_reaction")
    assert notice["user_ids"] == [uid(p.rao)]
    meta = notice["metadata"]
    # The author is the provider, who sees the full name; another patient would see "Priya S."
    assert (meta["actor_name"], meta["emoji"], meta["message_preview"], meta["message_id"]) == ("Priya Sharma", "👍", "class at 6", message["id"])

    react(world, p.priya, program["id"], message["id"], "❤️")  # a different reaction is news
    assert len(sent(world, "group_reaction")) == 2


# ---------------------------------------------------------------- #77 / #118 who read it

def test_read_status_names_the_readers_and_when(world, program):
    p = world.people
    message = say(world, p.rao, program["id"], "hello").json()
    world.as_user(p.priya).post(f"{API}/{program['id']}/read")

    body = get(world, p.rao, f"/{program['id']}/messages/{message['id']}/read-status").json()
    (reader,) = body["readers"]
    assert (reader["user_id"], reader["display_name"], reader["read_at_is_approximate"]) == (p.priya["id"], "Priya Sharma", False)
    first_time = reader["read_at"]
    say(world, p.rao, program["id"], "again")
    world.as_user(p.priya).post(f"{API}/{program['id']}/read")
    assert get(world, p.rao, f"/{program['id']}/messages/{message['id']}/read-status").json()["readers"][0]["read_at"] == first_time
    assert get(world, p.priya, f"/{program['id']}/messages/{message['id']}/read-status").status_code == 403


# ---------------------------------------------------------------- #111 and #112 / #119 notifications

def test_whoever_closes_or_reopens_is_not_notified(world, program):
    p = world.people
    world.as_user(p.rao).post(f"{API}/{program['id']}/close", json={})
    world.as_user(p.rao).post(f"{API}/{program['id']}/reopen", json={"reason": "follow up"})

    for category in ("group_closed", "group_reopened"):
        recipients = sent(world, category)[0]["user_ids"]
        assert uid(p.rao) not in recipients and uid(p.priya) in recipients


def test_a_report_reaches_the_clinic_even_when_the_identity_lookup_returns_nobody(world):
    p = world.people
    group = joined_group(world, owner=p.admin, members=[p.priya])
    world.recipients.clinic, world.recipients.platform = [], []

    body = {"reason": "spam", "details": "this is the desc"}
    assert world.as_user(p.priya).post(f"{API}/{group['id']}/reports", json=body).status_code == 201
    assert world.as_user(p.priya).post(f"{API}/{group['id']}/reports", json=body).status_code == 201

    (notice,) = sent(world, "group_report_filed")  # one alert for the repeat
    assert notice["user_ids"] == [uid(p.admin)]
    assert notice["metadata"]["report_id"] and notice["metadata"]["deep_link"].startswith("/groups/reports")
    assert "this is the desc" not in str(notice)


# ---------------------------------------------------------------- #64 / #88 my reports

def test_the_reporter_follows_their_report_without_seeing_internal_notes(world, program):
    p = world.people
    report = world.as_user(p.priya).post(f"{API}/{program['id']}/reports", json={"reason": "harassment", "details": "rude"}).json()
    url = f"{API}/reports/{report['id']}"
    world.as_user(p.admin).patch(url, json={"status": "reviewing", "note": "INTERNAL one"})
    world.as_user(p.admin).patch(url, json={"status": "resolved", "note": "INTERNAL two", "public_summary": "The message was removed."})

    response = get(world, p.priya, "/reports/me")
    (item,) = response.json()["items"]
    assert (item["status"], item["report_type"], item["group_name"]) == ("resolved", "group", "Yoga batch Oct 2026")
    assert item["resolution_summary"] == "The message was removed."
    assert [h["status"] for h in item["history"]] == ["open", "reviewing", "resolved"]
    assert "INTERNAL" not in response.text and p.admin["id"] not in response.text
    assert get(world, p.priya, f"/reports/me/{report['id']}").status_code == 200
    assert get(world, p.ravi, "/reports/me").json()["total"] == 0
    assert get(world, p.ravi, f"/reports/me/{report['id']}").status_code == 404
    assert [n["metadata"]["status"] for n in sent(world, "group_report_status")] == ["reviewing", "resolved"]
    assert all(n["user_ids"] == [uid(p.priya)] and "INTERNAL" not in str(n) for n in sent(world, "group_report_status"))

    history = get(world, p.admin, f"/reports/{report['id']}/history").json()["items"]
    assert [h["note"] for h in history][1:] == ["INTERNAL one", "INTERNAL two"] and history[1]["actor_name"] == "Clinic Admin"
    assert get(world, p.priya, f"/reports/{report['id']}/history").status_code == 403


def test_report_status_changes_are_limited(world, program):
    p = world.people
    report = world.as_user(p.priya).post(f"{API}/{program['id']}/reports", json={"reason": "spam"}).json()
    url = f"{API}/reports/{report['id']}"
    world.as_user(p.admin).patch(url, json={"status": "dismissed"})

    jump = world.as_user(p.admin).patch(url, json={"status": "resolved"})
    assert jump.status_code == 409 and jump.json()["detail"]["code"] == "REPORT_TRANSITION_NOT_ALLOWED"
    assert world.as_user(p.admin).patch(url, json={"status": "reviewing"}).status_code == 422
    reopened = world.as_user(p.admin).patch(url, json={"status": "reviewing", "note": "new information"}).json()
    assert reopened["status"] == "reviewing" and reopened["resolved_at"] is None


# ---------------------------------------------------------------- #113 and #71 / #114 audit

def test_compliance_sees_the_report_description_and_the_owner_does_not(world, program):
    p = world.people
    world.as_user(p.priya).post(f"{API}/{program['id']}/reports", json={"reason": "spam", "details": "this is the desc"})

    def filed(user):
        return [a for a in get(world, user, f"/{program['id']}/audit").json()["items"] if a["action"] == "report_filed"][0]

    assert filed(p.admin)["report_description"] == "this is the desc"
    assert filed(p.rao)["report_description"] is None


def test_departed_members_stay_named_in_the_audit_trail(world, program):
    p = world.people
    world.as_user(p.priya).post(f"{API}/{program['id']}/leave")
    world.names.pop(p.priya["id"])  # the identity service no longer knows them

    entries = get(world, p.rao, f"/{program['id']}/audit", target_user_id=p.priya["id"]).json()["items"]
    left = [a for a in entries if a["action"] == "member_left"][0]
    assert left["actor_name"] == "Priya Sharma" and left["target_user_name"] == "Priya Sharma"
    people = {m["name"]: m["membership_status"] for m in get(world, p.rao, f"/{program['id']}/audit/members").json()["items"]}
    assert people["Priya Sharma"] == "left"
    assert get(world, p.priya, f"/{program['id']}/audit/members").status_code == 403


def test_old_audit_rows_without_names_are_still_named(world, program):
    p = world.people
    world.db.query(GroupAuditLog).update({"actor_name": None, "target_name": None})
    world.db.commit()

    entry = get(world, p.rao, f"/{program['id']}/audit").json()["items"][0]
    assert entry["actor_name"]


# ---------------------------------------------------------------- #45 filters and #79 duplicate names

def test_filter_by_training_and_list_the_options(tw):
    p, t = tw.people, tw.training
    create_training_group(tw, p.admin, t.yoga, name="Batch A")
    create_training_group(tw, p.admin, t.yoga, name="Batch B")
    create_training_group(tw, p.admin, t.typed_only, name="Batch A")  # the same name under another training is fine

    body = get(tw, p.admin, "", context_type="training", context_id=str(t.yoga.id), page_size=1).json()
    assert body["total"] == 2 and len(body["items"]) == 1
    options = get(tw, p.admin, "/context-options").json()["items"]
    assert [(o["context_name"], o["group_count"]) for o in options] == [("Breathwork", 1), ("Yoga Basics", 2)]
    assert get(tw, p.outsider_admin, "/context-options").json()["total"] == 0


def test_the_same_name_twice_in_one_training_is_refused(tw):
    p, t = tw.people, tw.training
    create_training_group(tw, p.admin, t.yoga, name="Batch A")
    other = create_training_group(tw, p.admin, t.yoga, name="Batch B").json()

    again = create_training_group(tw, p.admin, t.yoga, name="  batch   a ")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "GROUP_NAME_DUPLICATE"
    renamed = tw.as_user(p.admin).patch(f"{API}/{other['id']}", json={"name": "BATCH A"})
    assert renamed.status_code == 409
    assert tw.as_user(p.admin).patch(f"{API}/{other['id']}", json={"name": "batch b"}).status_code == 200
