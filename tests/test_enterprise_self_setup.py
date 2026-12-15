"""Self-service Enterprise setup: an approved tenant owner creates and links the business's Enterprise without Swagger, and the tenant-isolation holes
on PUT/DELETE/POST /enterprises are closed.

The tenant is always the owner's session; approval is always Auth's /tenant/me answer. Auth is faked here (no network)."""
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import enterprise as enterprise_endpoints
from app.core.config import settings
from app.core.dependencies import get_current_user
from app.db.database import get_db
from app.models.enterprise_model import Enterprise
from app.services import enterprise_onboarding
from tests.pay_support import TENANT_A, TENANT_B, person, world  # noqa: F401

TENANT_C = uuid4()
TOKEN = {"Authorization": "Bearer session-token"}
BODY = {"business_short_name": "Tester Shop", "business_legal_name": "Tester Shop Pvt Ltd", "business_email": "owner@testershop.com"}


@pytest.fixture
def s(world, monkeypatch):  # noqa: F811
    """A small app with only the Enterprise router; `as_user` sets the signed-in user; `auth(...)` sets what Auth's /tenant/me answers."""
    app = FastAPI()
    app.include_router(enterprise_endpoints.router, prefix="/api/v1/enterprises")
    state = {"user": None, "profile": None, "calls": 0}
    app.dependency_overrides[get_db] = lambda: world.db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    client = TestClient(app, raise_server_exceptions=False)

    def fake_profile(token):
        state["calls"] += 1
        return state["profile"]

    monkeypatch.setattr("app.services.invigorate_auth_client.fetch_tenant_me_profile", fake_profile)

    def as_user(user):
        state["user"] = user
        return client

    def auth(profile):
        state["profile"] = profile

    owner = {**person("Olivia Owner", "admin", TENANT_C), "tenant_role": "tenant_owner"}
    staff = {**person("Sam Staff", "provider", TENANT_C), "tenant_role": "internal_user"}
    ns = type("S", (), {})()
    ns.w, ns.as_user, ns.auth, ns.state, ns.owner, ns.staff = world, as_user, auth, state, owner, staff
    ns.rows = lambda tenant=TENANT_C: world.db.query(Enterprise).filter(Enterprise.tenant_id == tenant).all()
    auth({"id": str(TENANT_C), "name": "Tester Shop", "status": "active"})
    return ns


def test_an_owner_with_no_enterprise_is_offered_a_prefilled_setup(s):
    got = s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN).json()

    assert got["state"] == "setup_required" and got["setup_allowed"] is True
    assert got["tenant"]["id"] == str(TENANT_C) and got["tenant"]["status"] == "active"
    assert got["prefill"] == {"business_short_name": "Tester Shop", "business_legal_name": "Tester Shop", "business_email": s.owner["email"],
                              "primary_contact_name": "Olivia Owner"}
    assert s.rows() == []                                                    # looking never creates anything


def test_an_existing_enterprise_is_returned_without_asking_auth(s):
    s.state["profile"] = None                                                # Auth is down; an already-linked business does not need it
    got = s.as_user({**s.owner, "tenant_id": str(TENANT_A)}).get("/api/v1/enterprises/me").json()

    assert got["state"] == "ready" and got["enterprise"]["business_short_name"] == "Calm Clinic"
    assert s.state["calls"] == 0


def test_the_owner_sets_up_the_enterprise_from_the_session_alone(s):
    resp = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json={**BODY, "base_currency": "inr"}, headers=TOKEN)

    assert resp.status_code == 201, resp.text
    made = resp.json()
    assert made["created"] is True and made["enterprise"]["tenant_id"] == str(TENANT_C)
    assert made["enterprise"]["status"] == "active" and made["enterprise"]["base_currency"] == "INR"
    (row,) = s.rows()
    assert str(row.id) == made["enterprise"]["id"] and row.primary_contact_name == "Olivia Owner"
    assert s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN).json()["state"] == "ready"


def test_a_retry_or_double_submit_returns_the_same_enterprise_unchanged(s):
    first = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)
    again = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json={**BODY, "business_short_name": "Renamed", "business_email": "other@testershop.com"}, headers=TOKEN)

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["created"] is False and again.json()["enterprise"]["id"] == first.json()["enterprise"]["id"]
    assert again.json()["enterprise"]["business_short_name"] == "Tester Shop"            # nothing from the retry was applied
    assert len(s.rows()) == 1


def test_a_submit_that_loses_a_race_gets_the_winners_enterprise(s, monkeypatch):
    """Another request creates the business's Enterprise between this one's check and its insert (the moment the advisory lock guards)."""
    real_lock = enterprise_onboarding._lock_tenant

    def competitor_wins(db, tenant):
        real_lock(db, tenant)
        db.add(Enterprise(tenant_id=tenant, business_short_name="Winner", business_legal_name="Winner Ltd", business_email="winner@testershop.com", status="active"))
        db.commit()

    monkeypatch.setattr(enterprise_onboarding, "_lock_tenant", competitor_wins)
    resp = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)

    assert resp.status_code == 200 and resp.json()["created"] is False and resp.json()["enterprise"]["business_short_name"] == "Winner"
    assert len(s.rows()) == 1


def test_the_tenant_can_never_come_from_the_body(s):
    resp = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json={**BODY, "tenant_id": str(TENANT_B)}, headers=TOKEN)

    assert resp.status_code == 422 and s.rows() == [] and len(s.rows(TENANT_B)) == 1


def test_only_the_owner_creates_staff_can_only_look(s):
    state = s.as_user(s.staff).get("/api/v1/enterprises/me", headers=TOKEN).json()
    assert state["state"] == "setup_required" and state["setup_allowed"] is False and state["reason"] == "OWNER_REQUIRED"

    denied = s.as_user(s.staff).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "OWNER_REQUIRED"
    assert s.as_user(person("Cara Customer", "customer")).get("/api/v1/enterprises/me").status_code == 403
    assert s.as_user({**s.owner, "tenant_role": "tenant_admin"}).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN).status_code == 403
    assert s.rows() == []


@pytest.mark.parametrize("status", ["suspended", "pending", "rejected", None, ""])
def test_a_tenant_auth_has_not_activated_gets_nothing(s, status):
    s.auth({"id": str(TENANT_C), "name": "Tester Shop", "status": status})

    got = s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN).json()
    assert got["state"] == "tenant_not_active" and got["setup_allowed"] is False
    refused = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "TENANT_NOT_ACTIVE"
    assert s.rows() == []


def test_when_auth_cannot_confirm_the_business_the_answer_is_a_retryable_503(s):
    s.auth(None)

    for resp in (s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN), s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)):
        assert resp.status_code == 503 and resp.json()["detail"]["code"] == "TENANT_LOOKUP_FAILED" and resp.json()["detail"]["retryable"] is True
        assert resp.headers["retry-after"]
    assert s.rows() == []

    s.auth({"id": str(TENANT_C), "name": "Tester Shop", "status": "active"})                # Auth is back: the same request now works
    assert s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN).status_code == 201


def test_a_session_whose_business_differs_from_auths_is_refused(s):
    s.auth({"id": str(TENANT_B), "name": "Someone else", "status": "active"})

    resp = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)

    assert resp.status_code == 403 and resp.json()["detail"]["code"] == "TENANT_MISMATCH"
    assert s.rows() == [] and len(s.rows(TENANT_B)) == 1


def test_a_session_without_a_tenant_claim_uses_the_business_auth_reports(s):
    no_claim = {**s.owner, "tenant_id": None}

    got = s.as_user(no_claim).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)

    assert got.status_code == 201 and got.json()["enterprise"]["tenant_id"] == str(TENANT_C)


def test_a_business_email_that_belongs_to_another_enterprise_is_refused(s):
    s.w.db.add(Enterprise(tenant_id=TENANT_B, business_short_name="Other", business_legal_name="Other", business_email="taken@testershop.com"))
    s.w.db.commit()

    resp = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json={**BODY, "business_email": "TAKEN@testershop.com"}, headers=TOKEN)

    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "BUSINESS_EMAIL_IN_USE" and s.rows() == []


def test_a_currency_the_platform_has_not_enabled_is_refused(s):
    resp = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json={**BODY, "base_currency": "GBP"}, headers=TOKEN)

    assert resp.status_code in (400, 422) and s.rows() == []


def test_several_enterprises_are_listed_never_silently_picked(s):
    for n in (1, 2):
        s.w.db.add(Enterprise(tenant_id=TENANT_C, business_short_name=f"Branch {n}", business_legal_name=f"Branch {n}", business_email=f"b{n}@testershop.com"))
    s.w.db.commit()

    got = s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN).json()
    assert got["state"] == "multiple" and got["enterprise"] is None and len(got["enterprises"]) == 2
    refused = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "MULTIPLE_ENTERPRISES" and len(refused.json()["detail"]["enterprise_ids"]) == 2
    assert len(s.rows()) == 2


def test_a_business_whose_only_enterprise_was_deactivated_is_not_given_a_new_one(s):
    s.w.db.add(Enterprise(tenant_id=TENANT_C, business_short_name="Old", business_legal_name="Old", business_email="old@testershop.com",
                          status="inactive", is_deleted=True))
    s.w.db.commit()

    assert s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN).json()["state"] == "deactivated"
    refused = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "ENTERPRISE_DEACTIVATED" and len(s.rows()) == 1


def test_the_status_a_new_enterprise_gets_is_a_setting(s, monkeypatch):
    monkeypatch.setattr(settings, "ENTERPRISE_SELF_SETUP_STATUS", "draft")

    made = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN).json()

    assert made["enterprise"]["status"] == "draft"


def test_the_tenant_status_values_that_allow_setup_are_a_setting(s, monkeypatch):
    s.auth({"id": str(TENANT_C), "name": "Tester Shop", "status": "approved"})
    monkeypatch.setattr(settings, "ENTERPRISE_SETUP_TENANT_STATUSES", "active, approved")

    assert s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=BODY, headers=TOKEN).status_code == 201


# ---------------------------------------------------------------- the isolation holes this closes

def enterprise_of(s, tenant):
    return s.w.db.query(Enterprise).filter(Enterprise.tenant_id == tenant).first()


def test_a_business_cannot_edit_or_deactivate_another_businesss_enterprise(s):
    bela = s.w.people.bela
    theirs = enterprise_of(s, TENANT_A)

    assert s.as_user(bela).put(f"/api/v1/enterprises/{theirs.id}", json={"business_short_name": "Hijacked"}).status_code == 403
    assert s.as_user(bela).delete(f"/api/v1/enterprises/{theirs.id}").status_code == 403
    s.w.db.refresh(theirs)
    assert theirs.business_short_name == "Calm Clinic" and not theirs.is_deleted and theirs.status != "inactive"


def test_a_business_edits_its_own_enterprise_but_cannot_give_it_away(s):
    asha = s.w.people.asha
    mine = enterprise_of(s, TENANT_A)

    assert s.as_user(asha).put(f"/api/v1/enterprises/{mine.id}", json={"tagline": "Calm"}).status_code == 200
    assert s.as_user(asha).put(f"/api/v1/enterprises/{mine.id}", json={"tenant_id": str(TENANT_B)}).status_code == 403
    s.w.db.refresh(mine)
    assert mine.tagline == "Calm" and mine.tenant_id == TENANT_A


def test_a_business_that_cannot_be_determined_cannot_write(s):
    mine = enterprise_of(s, TENANT_A)
    nobody = {**s.w.people.asha, "tenant_id": None}                       # no claim and no token to ask Auth with

    assert s.as_user(nobody).put(f"/api/v1/enterprises/{mine.id}", json={"tagline": "x"}).status_code == 403


def test_a_super_admin_can_still_manage_any_enterprise(s):
    root = s.w.people.root
    mine = enterprise_of(s, TENANT_A)

    assert s.as_user(root).put(f"/api/v1/enterprises/{mine.id}", json={"tagline": "By root"}).status_code == 200
    assert s.as_user(root).put(f"/api/v1/enterprises/{mine.id}", json={"tenant_id": str(TENANT_A)}).status_code == 200


def test_an_enterprise_a_business_creates_is_saved_under_that_business(s):
    resp = s.as_user({**s.owner}).post("/api/v1/enterprises/", json={**BODY, "tenant_id": str(TENANT_B)})

    assert resp.status_code == 201 and resp.json()["tenant_id"] == str(TENANT_C)         # a tenant in the body never wins
    root_made = s.as_user(s.w.people.root).post("/api/v1/enterprises/", json={**BODY, "business_email": "root@testershop.com", "tenant_id": str(TENANT_B)})
    assert root_made.json()["tenant_id"] == str(TENANT_B)                                  # only a Super Admin names the business


def test_me_is_not_mistaken_for_an_enterprise_id(s):
    resp = s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN)

    assert resp.status_code == 200 and UUID(resp.json()["tenant"]["id"]) == TENANT_C
