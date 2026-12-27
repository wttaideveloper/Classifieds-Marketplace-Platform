"""Who an Enterprise can assign as a Service provider: its provider-role members, and the individual provider whose own business it is."""
from uuid import UUID, uuid4

import pytest

from app.api.v1.endpoints import enterprise as enterprise_endpoints
from app.models.enterprise_model import Enterprise
from app.services import event_notification_service as identity
from tests.test_physician_onboarding import P, ph, submitted, w  # noqa: F401

E = "/enterprises"


def member(role, name, status="active", **extra):
    return {"id": str(uuid4()), "userId": str(uuid4()), "tenant_role": role, "status": status, "name": name, **extra}


@pytest.fixture
def api(ph, monkeypatch):  # noqa: F811
    ph.client.app.include_router(enterprise_endpoints.router, prefix=E)
    ph.members = {}
    monkeypatch.setattr(identity, "owning_tenant_users", lambda tenant_id, token: (ph.members.get(tenant_id, []), "tenant/members"))
    return ph


def business(api) -> Enterprise:
    """The organisation of api.people.admin."""
    return api.db.query(Enterprise).filter(Enterprise.tenant_id == UUID(api.people.admin["tenant_id"])).one()


def owner(tenant_id):
    return {"id": str(uuid4()), "role": "admin", "tenant_role": "tenant_owner", "tenant_id": str(tenant_id), "status": "active"}


def ask(api, user, enterprise_id):
    return api.as_user(user).get(f"{E}/{enterprise_id}/eligible-providers")


def physician(api):
    """An approved individual provider and their one-person business."""
    user, app = submitted(api)
    assert api.as_user(api.people.root).post(f"{P}/applications/{app['id']}/approve").status_code == 200
    enterprise = api.db.query(Enterprise).filter(Enterprise.business_email == "meera@example.test").one()
    return user, app["id"], enterprise, {**user, "role": "admin", "tenant_role": "tenant_owner", "tenant_id": str(enterprise.tenant_id)}


def decide(api, application_id, action):
    body = {} if action == "reinstate" else {"reason": "Licence under review"}
    resp = api.as_user(api.people.root).post(f"{P}/applications/{application_id}/{action}", json=body)
    assert resp.status_code == 200, resp.text


def test_an_organisation_offers_its_provider_members_and_never_a_tenant_owner(api):
    boss, staff, second = member("tenant_owner", "Owner"), member("internal_user", "Zed"), member("tenant_admin", "amy")
    api.members[business(api).tenant_id] = [boss, staff, second, member("internal_user", "Gone", status="inactive"), member("member", "Learner"),
                             member("tenant_owner", "Both", tenantRbacRoles=["provider"])]

    body = ask(api, owner(business(api).tenant_id), business(api).id).json()

    assert body["business_type"] == "organisation" and body["ineligible_reason"] is None and body["team_members_checked"] is True, body
    assert body["providers"] == [{"user_id": second["userId"], "name": "amy", "eligibility": "team_member"},
                                 {"user_id": staff["userId"], "name": "Zed", "eligibility": "team_member"}]


def test_an_approved_individual_is_eligible_in_their_own_business_only(api):
    user, _, enterprise, me = physician(api)
    api.members[business(api).tenant_id] = [member("tenant_owner", "Meera in the company", userId=user["id"]), member("internal_user", "Staff")]

    own = ask(api, me, enterprise.id).json()
    other = ask(api, owner(business(api).tenant_id), business(api).id).json()

    # listed from the application, so it works although the identity service returns no members for the new business
    assert own["business_type"] == "individual_provider" and own["team_members_checked"] is False, own
    assert own["providers"] == [{"user_id": user["id"], "name": "Dr Meera Rao", "eligibility": "individual_provider"}]
    assert [p["name"] for p in other["providers"]] == ["Staff"]                  # owning a company there gives nothing


def test_the_individual_is_listed_once_when_identity_also_returns_them(api):
    user, _, enterprise, me = physician(api)
    api.members[enterprise.tenant_id] = [member("tenant_owner", "Meera", userId=user["id"])]

    body = ask(api, me, enterprise.id).json()

    assert [p["user_id"] for p in body["providers"]] == [user["id"]] and body["team_members_checked"] is True


def test_suspension_removes_everyone_at_once_and_reinstating_restores(api):
    user, application_id, enterprise, me = physician(api)
    api.members[enterprise.tenant_id] = [member("internal_user", "Assistant")]
    assert len(ask(api, me, enterprise.id).json()["providers"]) == 2

    decide(api, application_id, "suspend")
    suspended = ask(api, me, enterprise.id).json()
    decide(api, application_id, "reinstate")

    assert suspended["providers"] == [] and suspended["ineligible_reason"] == "PROVIDER_SUSPENDED", suspended
    assert len(ask(api, me, enterprise.id).json()["providers"]) == 2


def test_a_rejected_application_never_makes_anyone_eligible(api):
    user, app = submitted(api)
    decide(api, app["id"], "reject")
    api.members[business(api).tenant_id] = [member("tenant_owner", "Meera", userId=user["id"])]

    assert ask(api, owner(business(api).tenant_id), business(api).id).json()["providers"] == []
    assert api.db.query(Enterprise).filter(Enterprise.business_email == "meera@example.test").count() == 0


def test_only_the_owning_admin_and_super_admins_may_ask(api):
    api.members[business(api).tenant_id] = [member("internal_user", "Staff")]
    mine = business(api).id
    root = {**api.people.root}

    assert ask(api, owner(api.people.other_admin['tenant_id']), mine).status_code == 403
    assert ask(api, {**owner(business(api).tenant_id), "role": "provider", "tenant_role": "internal_user"}, mine).status_code == 403
    assert ask(api, {"id": str(uuid4()), "role": "customer", "status": "active"}, mine).status_code == 403
    assert ask(api, owner(api.people.other_admin['tenant_id']), uuid4()).status_code == 403
    assert ask(api, root, mine).status_code == 200 and ask(api, root, uuid4()).status_code == 404


def test_an_unreadable_member_list_is_not_reported_as_nobody(api):
    resp = ask(api, owner(business(api).tenant_id), business(api).id)

    assert resp.status_code == 503 and resp.json()["detail"]["code"] == "PROVIDER_CHECK_UNAVAILABLE"
