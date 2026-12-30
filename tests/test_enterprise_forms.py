"""Configurable Enterprise setup forms: Super Admin management, assignment, the setup gate and its migration rule, setup, details and editing.

Auth is faked (no network). The tenant is always the signed-in owner's; approval is always Auth's /tenant/me answer."""
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import enterprise as enterprise_endpoints, enterprise_forms, form_common
from app.core.config import settings
from app.core.dependencies import get_current_user
from app.db.database import Base, get_db
from app.exceptions import problem
from app.form_builder.fields import validate_value
from app.models.attribute_model import DynamicAttribute
from app.models.enterprise_model import Enterprise
from app.services import enterprise_form_service
from app.services.enterprise_form_registry import REGISTRY_BY_KEY
from tests.pay_support import TENANT_A, person, world  # noqa: F401

TENANT_C, TENANT_D = uuid4(), uuid4()
TOKEN = {"Authorization": "Bearer session-token"}
ADMIN = "/api/v1/enterprises/form-configuration/admin"
ASSIGNMENTS = "/api/v1/enterprises/form-assignments"
DEFAULT = "00000000-0000-4000-a000-000000000021"
CORE = {"business_short_name": "Tester Shop", "business_legal_name": "Tester Shop Pvt Ltd", "business_email": "owner@testershop.com"}


@pytest.fixture
def s(world, monkeypatch):  # noqa: F811
    world.db.autoflush = False                                                   # as in production
    Base.metadata.create_all(world.db.get_bind(), tables=[DynamicAttribute.__table__])
    enterprise_form_service.seed_default(world.db)
    app = FastAPI()
    problem.install(app)
    app.include_router(enterprise_forms.router, prefix="/api/v1/enterprises")
    app.include_router(enterprise_endpoints.router, prefix="/api/v1/enterprises")
    app.include_router(form_common.router, prefix="/api/v1")
    state = {"user": None, "profile": None}
    app.dependency_overrides[get_db] = lambda: world.db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    client = TestClient(app, raise_server_exceptions=True)
    monkeypatch.setattr("app.services.invigorate_auth_client.fetch_tenant_me_profile", lambda token: state["profile"])
    for name in ("fetch_auth_me_profile", "fetch_internal_user_by_id"):
        monkeypatch.setattr(f"app.services.super_admin_identity.{name}", lambda *a, **kw: None)
    monkeypatch.setattr(settings, "ENTERPRISE_FORM_REQUIRED_FROM", "")

    def as_user(user):
        state["user"] = user
        return client

    def auth(tenant=TENANT_C, **extra):
        state["profile"] = {"id": str(tenant), "name": "Tester Shop", "status": "active", **extra}

    ns = type("S", (), {})()
    ns.w, ns.as_user, ns.auth, ns.state = world, as_user, auth, state
    ns.root = world.people.root
    ns.owner = {**person("Olivia Owner", "admin", TENANT_C), "tenant_role": "tenant_owner"}
    ns.admin = {**person("Ada Admin", "admin", TENANT_C), "tenant_role": "tenant_admin"}
    ns.staff = {**person("Sam Staff", "provider", TENANT_C), "tenant_role": "internal_user"}
    ns.other = {**person("Omar Other", "admin", TENANT_A), "tenant_role": "tenant_owner"}
    ns.root_get = lambda url, **kw: as_user(world.people.root).get(url, **kw)
    ns.root_post = lambda url, **kw: as_user(world.people.root).post(url, **kw)
    ns.root_put = lambda url, **kw: as_user(world.people.root).put(url, **kw)
    auth()
    return ns


def ok(resp, code=200):
    assert resp.status_code == code, f"{resp.status_code} {resp.text}"
    return resp.json()


def code_of(resp):
    return resp.json()["detail"]["code"]


def add_field(s, config_id, section="section_business", **field):
    made = ok(s.root_post(f"{ADMIN}/{config_id}/common/fields", json={"section_id": section, "field": field}), 201)
    return made["change"]["field_id"]


def clinic_form(s, *, activate=True) -> str:
    """A specialized form with a required custom field, a dropdown, a date, a document and a conditional one."""
    config_id = ok(s.root_post(ADMIN, json={"name": "Clinic onboarding"}), 201)["id"]
    add_field(s, config_id, key="licence_number", label="Licence number", type="short_text", required=True, validation={"max_length": 12})
    add_field(s, config_id, key="clinic_kind", label="Kind of clinic", type="dropdown",
              options=[{"value": "dental", "label": "Dental"}, {"value": "physio", "label": "Physiotherapy"}])
    add_field(s, config_id, key="licence_date", label="Licensed on", type="date")
    add_field(s, config_id, key="licence_file", label="Licence copy", type="supporting_document")
    add_field(s, config_id, key="rooms", label="Rooms", type="number")
    ok(s.root_post(f"{ADMIN}/{config_id}/publish"))
    if activate:
        ok(s.root_post(f"{ADMIN}/{config_id}/activate"))
    return config_id


def assign(s, tenant=TENANT_C, **body):
    return s.root_put(f"{ASSIGNMENTS}/{tenant}", json=body)


VALUES = {**CORE, "rooms": 2.5, "licence_number": "KA-1234", "clinic_kind": "dental", "licence_date": "2025-04-01",
          "licence_file": [{"url": "/api/v1/uploads/enterprise/licence.pdf", "name": "licence.pdf", "size": 1200, "content_type": "application/pdf"}]}


def set_up(s, config_id=None, values=None) -> str:
    ok(assign(s, configuration_id=config_id or clinic_form(s)))
    version = ok(s.as_user(s.owner).get("/api/v1/enterprises/me/setup-form", headers=TOKEN))["form"]["version_id"]
    made = ok(s.as_user(s.owner).post("/api/v1/enterprises/me/setup-form", json={"version_id": version, "values": values or VALUES}, headers=TOKEN), 201)
    return made["enterprise"]["id"]


# ---------------------------------------------------------------- management

def test_a_super_admin_builds_publishes_and_versions_a_form(s):
    config_id = clinic_form(s)
    detail = ok(s.root_get(f"{ADMIN}/{config_id}"))
    assert detail["status"] == "published" and detail["is_active"] and detail["published_version_number"] == 1 and detail["draft_version"] is None

    add_field(s, config_id, key="chairs", label="Chairs", type="number")            # editing a published form starts version 2
    assert ok(s.root_post(f"{ADMIN}/{config_id}/publish"))["version"] == 2

    versions = ok(s.root_get(f"{ADMIN}/{config_id}/versions"))
    keys = lambda v: {f["stable_key"] for sec in v["sections"] for f in sec["fields"]}
    assert [v["version"] for v in versions] == [2, 1] and "chairs" in keys(versions[0]) and "chairs" not in keys(versions[1])
    actions = [a["action"] for a in ok(s.root_get(f"{ADMIN}/{config_id}/audit"))]
    assert {"configuration_created", "common_field_added", "configuration_published", "activated"} <= set(actions)
    view = ok(s.root_get(f"{ADMIN}/{config_id}/common"))
    assert view["version"] == 2 and view["field_count"] == len(ok(s.root_get(f"{ADMIN}/field-registry"))) + 6


def test_the_mandatory_fields_cannot_be_dropped(s):
    config_id = ok(s.root_post(ADMIN, json={"name": "Short"}), 201)["id"]
    off = s.as_user(s.root).patch(f"{ADMIN}/{config_id}/common/fields/field_business_email", json={"patch": {"enabled": False}})
    gone = s.as_user(s.root).delete(f"{ADMIN}/{config_id}/common/fields/field_business_legal_name")
    assert (off.status_code, off.json()["code"]) == (409, "PROTECTED_FIELD"), off.text
    assert (gone.status_code, gone.json()["code"]) == (409, "PROTECTED_FIELD"), gone.text

    sections = ok(s.root_get(f"{ADMIN}/{config_id}"))["draft_version"]["sections"]
    for field in sections[0]["fields"]:
        if field["core_key"] == "business_email":
            field["is_enabled"] = field["required"] = False
    saved = ok(s.root_put(f"{ADMIN}/{config_id}", json={"sections": sections}))["draft_version"]["sections"]
    email = next(f for f in saved[0]["fields"] if f["core_key"] == "business_email")
    assert email["is_enabled"] and email["required"]                               # a save cannot switch a mandatory field off either


@pytest.mark.parametrize("who", ["owner", "staff"])
def test_only_a_super_admin_manages_forms_and_assignments(s, who):
    user = getattr(s, who)
    client = s.as_user(user)
    for resp in (client.get(ADMIN), client.post(ADMIN, json={"name": "x"}), client.get(f"{ADMIN}/{DEFAULT}/common"),
                 client.post(f"{ADMIN}/{DEFAULT}/common/sections", json={"title": "x"}), client.get(ASSIGNMENTS),
                 client.put(f"{ASSIGNMENTS}/{TENANT_C}", json={"form": "default"}), client.post(f"{ASSIGNMENTS}/basic", json={"tenant_ids": [str(TENANT_C)]})):
        assert resp.status_code == 403, f"{resp.request.method} {resp.request.url} {resp.status_code}"


def test_a_published_form_is_retired_never_deleted(s):
    config_id = clinic_form(s)
    assert code_of(s.as_user(s.root).delete(f"{ADMIN}/{config_id}")) == "FORM_PUBLISHED"
    assert code_of(s.root_post(f"{ADMIN}/{DEFAULT}/retire")) == "DEFAULT_FORM"
    draft = ok(s.root_post(ADMIN, json={"name": "Scratch"}), 201)["id"]
    ok(s.as_user(s.root).delete(f"{ADMIN}/{draft}"))


def test_a_stale_save_is_refused(s):
    config_id = ok(s.root_post(ADMIN, json={"name": "Two editors"}), 201)["id"]
    stale = s.root_put(f"{ADMIN}/{config_id}", json={"name": "Renamed"}, headers={"If-Match": '"old"'})
    assert stale.status_code == 409 and code_of(stale) == "VERSION_CONFLICT"


def test_the_builder_keeps_and_changes_a_custom_fields_choices(s):
    config_id = ok(s.root_post(ADMIN, json={"name": "Choices"}), 201)["id"]
    field_id = add_field(s, config_id, key="kind", label="Kind", type="dropdown", options=[{"value": "a", "label": "A"}])
    stored = lambda: next(f for sec in ok(s.root_get(f"{ADMIN}/{config_id}"))["draft_version"]["sections"] for f in sec["fields"] if f["stable_key"] == "kind")
    assert stored()["options"] == [{"value": "a", "label": "A"}]
    ok(s.as_user(s.root).patch(f"{ADMIN}/{config_id}/common/fields/{field_id}", json={"patch": {"options": [{"value": "b", "label": "B"}]}}))
    assert stored()["options"] == [{"value": "b", "label": "B"}]


# ---------------------------------------------------------------- assignment

def test_assigning_is_safe_to_retry_and_keeps_the_version(s):
    config_id = clinic_form(s)
    first = ok(assign(s, configuration_id=config_id))
    add_field(s, config_id, key="chairs", label="Chairs", type="number")
    ok(s.root_post(f"{ADMIN}/{config_id}/publish"))

    again = ok(assign(s, configuration_id=config_id))
    assert again["form"]["version"] == 1 and again["assigned_at"] == first["assigned_at"]
    assert ok(assign(s, configuration_id=config_id, use_latest_version=True))["form"]["version"] == 2

    default = ok(assign(s, form="default"))
    assert default["form"]["configuration_id"] == DEFAULT and default["form_type"] == "form"
    assert ok(assign(s, form="basic"))["form_type"] == "basic"
    assert [h["action"] for h in ok(s.root_get(f"{ASSIGNMENTS}/{TENANT_C}"))["history"]] == ["assigned", "reassigned", "reassigned", "reassigned"]


def test_only_an_active_published_form_can_be_assigned(s):
    draft = ok(s.root_post(ADMIN, json={"name": "Not yet"}), 201)["id"]
    assert code_of(assign(s, configuration_id=draft)) == "FORM_NOT_ASSIGNABLE"
    inactive = clinic_form(s, activate=False)
    assert code_of(assign(s, configuration_id=inactive)) == "FORM_NOT_ASSIGNABLE"
    assert code_of(assign(s, configuration_id=str(uuid4()))) == "FORM_NOT_FOUND"
    assert assign(s).status_code == 422 and assign(s, form="default", configuration_id=draft).status_code == 422
    ok(s.root_post(f"{ADMIN}/{DEFAULT}/deactivate"))
    assert code_of(assign(s, form="default")) == "NO_DEFAULT_FORM"


def test_a_business_with_an_enterprise_needs_no_form(s):
    assert code_of(assign(s, tenant=TENANT_A, form="default")) == "ENTERPRISE_ALREADY_EXISTS"


def test_the_form_cannot_be_changed_after_setup(s):
    set_up(s)
    assert code_of(assign(s, form="default")) == "SETUP_ALREADY_COMPLETED"
    assert ok(s.root_get(f"{ASSIGNMENTS}/{TENANT_C}"))["status"] == "completed"


# ---------------------------------------------------------------- the gate and the migration rule

def test_while_no_date_is_set_setup_works_as_before(s):
    assert ok(s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN))["form_type"] == "basic"
    ok(s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=CORE, headers=TOKEN), 201)
    assert ok(s.root_get(ASSIGNMENTS))["total"] == 0


def test_a_new_business_waits_for_its_form_and_cannot_go_around_it(s, monkeypatch):
    monkeypatch.setattr(settings, "ENTERPRISE_FORM_REQUIRED_FROM", "2026-01-01T00:00:00Z")
    s.auth(createdAt="2026-06-01T10:00:00Z")

    state = ok(s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN))
    assert state["state"] == "awaiting_form_assignment" and state["setup_allowed"] is False and state["prefill"] is None
    screen = ok(s.as_user(s.owner).get("/api/v1/enterprises/me/setup-form", headers=TOKEN))
    assert screen["definition"] is None and screen["form"] is None
    for resp in (s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=CORE, headers=TOKEN),
                 s.as_user(s.owner).post("/api/v1/enterprises/me/setup-form", json={"values": CORE}, headers=TOKEN)):
        assert resp.status_code == 409 and code_of(resp) == "FORM_ASSIGNMENT_PENDING"
    direct = s.as_user(s.owner).post("/api/v1/enterprises/", json={**CORE, "business_email": "direct@testershop.com"}, headers=TOKEN)
    assert direct.status_code == 409 and code_of(direct) == "SETUP_FORM_REQUIRED", direct.text
    assert s.w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_C).count() == 0

    (waiting,) = ok(s.root_get(f"{ASSIGNMENTS}?status=awaiting_assignment"))["items"]
    assert waiting["tenant_id"] == str(TENANT_C) and waiting["business_name"] == "Tester Shop" and waiting["contact_email"] == s.owner["email"]

    ok(assign(s, form="default"))
    assert ok(s.root_get(f"{ASSIGNMENTS}?status=awaiting_assignment"))["total"] == 0
    assert ok(s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN))["state"] == "setup_required"


def test_a_business_created_before_the_date_is_not_stopped(s, monkeypatch):
    monkeypatch.setattr(settings, "ENTERPRISE_FORM_REQUIRED_FROM", "2026-01-01T00:00:00Z")
    s.auth(createdAt="2025-11-30T10:00:00Z")
    ok(s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=CORE, headers=TOKEN), 201)


def test_without_a_creation_date_a_business_is_kept_on_the_basic_form_by_registering_it(s, monkeypatch):
    monkeypatch.setattr(settings, "ENTERPRISE_FORM_REQUIRED_FROM", "2026-01-01T00:00:00Z")   # Auth sends no createdAt
    assert ok(s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN))["state"] == "awaiting_form_assignment"

    result = ok(s.root_post(f"{ASSIGNMENTS}/basic", json={"tenant_ids": [str(TENANT_C), str(TENANT_A), str(TENANT_D)]}))
    assert result["registered"] == [str(TENANT_C), str(TENANT_D)]
    assert result["skipped"] == [{"tenant_id": str(TENANT_A), "reason": "ENTERPRISE_ALREADY_EXISTS"}]
    ok(s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=CORE, headers=TOKEN), 201)
    assert ok(s.root_get(f"{ASSIGNMENTS}/{TENANT_C}"))["status"] == "completed"


# ---------------------------------------------------------------- setup

def test_the_assigned_form_is_what_setup_shows_and_saves(s):
    ok(assign(s, configuration_id=clinic_form(s)))
    assert ok(s.as_user(s.owner).get("/api/v1/enterprises/me", headers=TOKEN))["form_type"] == "form"
    old_way = s.as_user(s.owner).post("/api/v1/enterprises/me/setup", json=CORE, headers=TOKEN)
    assert code_of(old_way) == "ASSIGNED_FORM_REQUIRED"

    screen = ok(s.as_user(s.owner).get("/api/v1/enterprises/me/setup-form", headers=TOKEN))
    fields = {f["key"]: f for sec in screen["definition"]["sections"] for f in sec["fields"]}
    assert set(fields) == set(REGISTRY_BY_KEY) | {"licence_number", "clinic_kind", "licence_date", "licence_file", "rooms"}      # every built-in field is on by default
    assert "INR" in [o["value"] for o in fields["base_currency"]["options"]]
    assert screen["prefill"]["business_short_name"] == "Tester Shop" and set(screen["prefill"]) <= set(fields)

    version = screen["form"]["version_id"]
    post = lambda body: s.as_user(s.owner).post("/api/v1/enterprises/me/setup-form", json=body, headers=TOKEN)
    assert code_of(post({"version_id": str(uuid4()), "values": VALUES})) == "FORM_VERSION_MISMATCH"
    bad = post({"version_id": version, "values": {**CORE, "business_email": "nope", "clinic_kind": "spa", "licence_date": "April", "surprise": 1}})
    assert bad.status_code == 422
    problems = {e["field"]: e["code"] for e in bad.json()["detail"]["errors"]}
    assert set(problems) == {"business_email", "clinic_kind", "licence_date", "surprise", "licence_number"} and problems["licence_number"] == "REQUIRED"
    assert s.w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_C).count() == 0

    made = ok(post({"version_id": version, "values": {**VALUES, "base_currency": "inr"}}), 201)
    assert made["enterprise"]["base_currency"] == "INR" and "licence_number" not in made["enterprise"]
    again = ok(post({"version_id": version, "values": {**VALUES, "business_short_name": "Renamed"}}))
    assert again["created"] is False and again["enterprise"]["business_short_name"] == "Tester Shop"

    public = ok(s.as_user(s.other).get(f"/api/v1/enterprises/{made['enterprise']['id']}"))
    assert "KA-1234" not in str(public)                                              # custom values are never on the public Enterprise


def test_a_reassignment_while_the_owner_is_filling_in_is_noticed(s):
    ok(assign(s, configuration_id=clinic_form(s)))
    version = ok(s.as_user(s.owner).get("/api/v1/enterprises/me/setup-form", headers=TOKEN))["form"]["version_id"]
    ok(assign(s, form="default"))
    resp = s.as_user(s.owner).post("/api/v1/enterprises/me/setup-form", json={"version_id": version, "values": VALUES}, headers=TOKEN)
    assert code_of(resp) == "FORM_VERSION_MISMATCH"


def test_the_setup_form_screen_also_works_for_the_basic_form(s):
    screen = ok(s.as_user(s.owner).get("/api/v1/enterprises/me/setup-form", headers=TOKEN))
    assert screen["form"] is None and {f["key"] for sec in screen["definition"]["sections"] for f in sec["fields"]} == set(CORE) | {"base_currency"}
    ok(s.as_user(s.owner).post("/api/v1/enterprises/me/setup-form", json={"values": CORE}, headers=TOKEN), 201)


def test_a_mistyped_rollout_date_stops_the_server_from_starting():
    from app.core.config import Settings

    with pytest.raises(ValueError, match="ENTERPRISE_FORM_REQUIRED_FROM"):
        Settings(ENTERPRISE_FORM_REQUIRED_FROM="15/01/2027")


def test_only_the_owner_sets_up(s):
    ok(assign(s, form="default"))
    for user in (s.admin, s.staff):
        resp = s.as_user(user).post("/api/v1/enterprises/me/setup-form", json={"values": CORE}, headers=TOKEN)
        assert resp.status_code == 403 and code_of(resp) == "OWNER_REQUIRED"


# ---------------------------------------------------------------- details and editing

def test_details_and_history_are_for_the_business_and_the_super_admin(s):
    enterprise_id = set_up(s)
    url = f"/api/v1/enterprises/{enterprise_id}/form-details"
    for user in (s.owner, s.admin, s.root):
        got = ok(s.as_user(user).get(url, headers=TOKEN))
        assert got["values"]["rooms"] == 2.5 and got["values"]["licence_number"] == "KA-1234" and got["values"]["business_email"] == CORE["business_email"] and got["form"]["version"] == 1
    for user in (s.staff, s.other, {**person("Cora Customer", "customer")}):
        assert s.as_user(user).get(url, headers=TOKEN).status_code == 403
        assert s.as_user(user).patch(url, json={"values": {"tagline": "x"}}, headers=TOKEN).status_code == 403
        assert s.as_user(user).get(url + "/history", headers=TOKEN).status_code == 403
    assert s.as_user(s.root).get(f"/api/v1/enterprises/{uuid4()}/form-details").status_code == 404


def test_editing_uses_the_saved_version_after_the_form_changes_and_retires(s):
    config_id = clinic_form(s)
    enterprise_id = set_up(s, config_id)
    add_field(s, config_id, key="chairs", label="Chairs", type="number", required=True)
    ok(s.root_post(f"{ADMIN}/{config_id}/publish"))
    ok(s.root_post(f"{ADMIN}/{config_id}/retire"))
    url = f"/api/v1/enterprises/{enterprise_id}/form-details"
    patch = lambda user, values: s.as_user(user).patch(url, json={"values": values}, headers=TOKEN)

    got = ok(s.as_user(s.owner).get(url, headers=TOKEN))
    assert got["form"]["version"] == 1 and got["form"]["status"] == "retired" and "chairs" not in got["values"]
    assert patch(s.owner, {"chairs": 4}).status_code == 422
    assert patch(s.owner, {"licence_number": None}).json()["detail"]["errors"][0]["code"] == "REQUIRED"
    assert patch(s.owner, {"business_email": "calm@example.test"}).status_code == 409

    edited = ok(patch(s.admin, {"licence_number": "KA-9999", "clinic_kind": None, "base_currency": "usd"}))
    assert edited["values"]["licence_number"] == "KA-9999" and edited["values"]["clinic_kind"] is None and edited["values"]["base_currency"] == "USD"
    assert edited["values"]["licence_date"] == "2025-04-01"                            # untouched fields stay
    last = ok(s.as_user(s.owner).get(url + "/history", headers=TOKEN))[-1]
    assert last["action"] == "edited" and last["actor_id"] == s.admin["id"]
    assert last["before"]["licence_number"] == "KA-1234" and last["after"]["licence_number"] == "KA-9999"


def test_an_enterprise_from_before_forms_can_be_viewed_and_edited(s):
    enterprise = s.w.db.query(Enterprise).filter(Enterprise.tenant_id == TENANT_A).one()
    url = f"/api/v1/enterprises/{enterprise.id}/form-details"
    got = ok(s.as_user(s.other).get(url, headers=TOKEN))
    assert got["form"] is None and got["values"]["business_short_name"] == "Calm Clinic"
    edited = ok(s.as_user(s.other).patch(url, json={"values": {"tagline": "Breathe", "website": {"url": "https://calm.example"}, "year_founded": 2015,
                                                              "business_phone": "+91 98450 00000",
                                                              "logo_url": [{"url": "/api/v1/uploads/enterprise/logo.png"}]}}, headers=TOKEN))
    s.w.db.refresh(enterprise)
    assert (enterprise.tagline, enterprise.website, enterprise.website_url) == ("Breathe", "https://calm.example/", "https://calm.example/")
    assert enterprise.logo_url == "/api/v1/uploads/enterprise/logo.png" and edited["values"]["logo_url"] == [{"url": enterprise.logo_url}]
    assert enterprise.year_founded == 2015 and edited["values"]["year_founded"] == 2015 and edited["values"]["business_phone"] == "+91 98450 00000"
    assert s.as_user(s.other).patch(url, json={"values": {"year_founded": 1500}}, headers=TOKEN).status_code == 422


def test_a_conditional_field_follows_its_condition(s):
    config_id = ok(s.root_post(ADMIN, json={"name": "Conditional"}), 201)["id"]
    add_field(s, config_id, key="has_licence", label="Licensed?", type="toggle")
    add_field(s, config_id, key="licence_number", label="Licence number", type="short_text", required=True)
    sections = ok(s.root_get(f"{ADMIN}/{config_id}"))["draft_version"]["sections"]
    for field in (f for sec in sections for f in sec["fields"]):
        if field["stable_key"] == "licence_number":
            field["composite_config"] = {"frontend_settings": {"visibility": {"field_key": "has_licence", "operator": "equals", "value": True}}}
    ok(s.root_put(f"{ADMIN}/{config_id}", json={"sections": sections}))
    ok(s.root_post(f"{ADMIN}/{config_id}/publish"))
    ok(s.root_post(f"{ADMIN}/{config_id}/activate"))

    enterprise_id = set_up(s, config_id, {**CORE, "has_licence": False})                # hidden, so not required
    url = f"/api/v1/enterprises/{enterprise_id}/form-details"
    now_shown = s.as_user(s.owner).patch(url, json={"values": {"has_licence": True}}, headers=TOKEN)
    assert now_shown.status_code == 422 and now_shown.json()["detail"]["errors"][0]["field"] == "licence_number"
    ok(s.as_user(s.owner).patch(url, json={"values": {"has_licence": True, "licence_number": "X1"}}, headers=TOKEN))


def test_a_new_form_starts_with_every_built_in_field_on_and_the_default_form_keeps_four(s):
    made = ok(s.root_post(ADMIN, json={"name": "Everything"}), 201)
    fields = [f for section in made["draft_version"]["sections"] for f in section["fields"]]
    assert len(fields) == 22 and all(f["is_enabled"] for f in fields)
    assert sorted(f["core_key"] for f in fields if f["required"]) == ["business_email", "business_legal_name", "business_short_name"]
    default = ok(s.root_get(f"{ADMIN}/{DEFAULT}"))["published_version"]["sections"]
    assert sorted(f["core_key"] for section in default for f in section["fields"] if f["is_enabled"]) == [
        "base_currency", "business_email", "business_legal_name", "business_short_name"]


def test_one_save_can_reorder_and_move_fields_without_losing_anything(s):
    config_id = clinic_form(s)
    before = ok(s.root_get(f"{ADMIN}/{config_id}"))
    sections = before["published_version"]["sections"]
    first, second = sections[0], sections[1]
    moved = next(f for f in first["fields"] if f["stable_key"] == "licence_number")
    first["fields"].remove(moved)
    second["fields"].insert(0, moved)
    sections[0], sections[1] = second, first
    for number, section in enumerate(sections, start=1):
        section["position"] = number
        for place, field in enumerate(section["fields"], start=1):
            field["position"] = place                      # the order is taken from `position`, not from the list

    saved = ok(s.root_put(f"{ADMIN}/{config_id}", json={"sections": sections}, headers={"If-Match": before["etag"]}))

    after = saved["draft_version"]["sections"]                # a published form: the save starts a new draft
    assert [x["id"] for x in after] == [x["id"] for x in sections]
    assert [f["id"] for f in after[0]["fields"]] == [f["id"] for f in second["fields"]] and after[0]["fields"][0] == {**moved, "position": 1}
    plain = lambda tree: {f["id"]: {**f, "options": [(o["value"], o["label"]) for o in f["options"]]} for x in tree for f in x["fields"]}
    assert plain(after) == plain(sections)


def test_a_whole_form_save_keeps_every_rule(s):
    config_id = ok(s.root_post(ADMIN, json={"name": "Rules"}), 201)["id"]
    rules = {"rooms": ("number", {"min": 1, "decimals": 0}), "opened": ("date", {"not_in_future": True}),
             "helpline": ("short_text", {"format": "phone", "max_length": 20}), "papers": ("supporting_document", {"allowed_types": ["pdf"], "max_items": 2})}
    for key, (kind, validation) in rules.items():
        add_field(s, config_id, key=key, label=key.title(), type=kind, validation=validation)
    sections = ok(s.root_get(f"{ADMIN}/{config_id}"))["draft_version"]["sections"]

    saved = ok(s.root_put(f"{ADMIN}/{config_id}", json={"sections": sections}))["draft_version"]["sections"]

    stored = {f["stable_key"]: f["validation"] for section in saved for f in section["fields"] if f["source"] == "custom"}
    assert stored == {key: validation for key, (_, validation) in rules.items()}


def test_a_rule_already_stored_as_null_does_not_break_a_value(s):
    errors: list = []
    field = {"key": "a", "label": "A", "type": "short_text", "validation": {"min_length": None, "max_length": 5, "pattern": None, "format": None}}
    assert validate_value(field, "abc", "a", errors) == "abc" and errors == []
    number = {"key": "n", "label": "N", "type": "number", "validation": {"min": None, "max": None, "decimals": None}}
    assert validate_value(number, 2, "n", errors) == 2 and errors == []


def test_setup_and_editing_work_with_every_built_in_field_filled(s):
    config_id = ok(s.root_post(ADMIN, json={"name": "Full profile"}), 201)["id"]
    ok(s.root_post(f"{ADMIN}/{config_id}/publish"))
    ok(s.root_post(f"{ADMIN}/{config_id}/activate"))
    picture = [{"url": "/api/v1/uploads/enterprise/logo.png", "name": "logo.png", "size": 900, "content_type": "image/png"}]
    text = {"business_category": "Clinic", "business_description": "About us", "tagline": "Be well", "registration_number": "R-1", "primary_contact_name": "Pat",
            "primary_contact_title": "Director", "registered_address": "1 Main St", "business_address": "2 Main St", "communication_address": "3 Main St",
            "suite_unit": "4B", "brand_color": "#112233"}
    values = {**CORE, **text, "base_currency": None, "year_founded": 2001, "business_phone": "+91 98450 00000", "secondary_phone": "+91 98450 11111",
              "secondary_email": "second@testershop.com", "website": {"url": "https://testershop.com/"}, "logo_url": picture, "banner_url": picture}

    enterprise_id = set_up(s, config_id, values)

    def details():
        return ok(s.as_user(s.owner).get(f"/api/v1/enterprises/{enterprise_id}/form-details", headers=TOKEN))["values"]

    got = details()
    assert {k: got[k] for k in text} == text and got["year_founded"] == 2001 and got["website"] == {"url": "https://testershop.com/"}
    assert got["logo_url"] == [{"url": "/api/v1/uploads/enterprise/logo.png"}]
    ok(s.as_user(s.root).patch(f"/api/v1/enterprises/{enterprise_id}/form-details", json={"values": {"logo_url": [{**picture[0], "url": "/api/v1/uploads/enterprise/new.png"}]}}))
    assert details()["logo_url"] == [{"url": "/api/v1/uploads/enterprise/new.png"}]

