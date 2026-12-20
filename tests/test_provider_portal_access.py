"""Enterprise Admin access for approved individual providers: the organisation in the identity service, its tenant id in Marketplace, retries and the
manual link. The identity service is a fake behind `requests.request`, so the real client code runs; its shapes follow the service's published API."""
import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import requests
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from app.core.config import settings
from app.models.enterprise_model import Enterprise
from app.models.physician_model import PhysicianApplication, PhysicianApplicationEvent
from app.models.service_model import Service
from app.services import identity_provisioning_client as identity
from app.services import payment_jobs, physician_service, provider_notifications
from app.services import provider_portal_access as portal
from tests.test_physician_onboarding import P, new_user, ph, submitted  # noqa: F401
from tests.test_service_bookings import w  # noqa: F401


class Response:
    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body


class FakeIdentity:
    def __init__(self):
        self.users, self.tenants, self.members = [], [], {}
        self.calls, self.created = [], []
        self.down = None                      # a status code every call answers with
        self.lose_create_answer = False       # the organisation is made but the caller never hears
        self.owner_user_id = None             # who Identity makes owner, when not the account with that e-mail
        self.membership = "pending"

    def account(self, user, email=None):
        self.users.append({"id": user["id"], "email": email or user["email"], "fullName": user["name"]})

    def organisation(self, owner_user_id, slug="made-by-hand", status=None, **extra):
        tenant = {"id": str(uuid4()), "slug": slug, "isDeleted": False, **extra}
        self.tenants.append(tenant)
        self.members[tenant["id"]] = [{"userId": str(owner_user_id), "role": "tenant_owner", "membershipStatus": status or self.membership}]
        return tenant

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        path = url.split("/api/v1/internal/", 1)[1]
        self.calls.append((method, path, headers))
        if self.down:
            return Response(self.down, {"detail": "unavailable"})
        if method == "POST" and path == "tenants":
            self.created.append(json)
            owner = self.owner_user_id or next(u["id"] for u in self.users if u["email"] == json["ownerEmail"])
            tenant = self.organisation(owner, slug=json["tenantSlug"])
            if self.lose_create_answer:
                self.lose_create_answer = False
                raise requests.Timeout()
            return Response(201, {"message": "ok", "data": {"tenant": tenant}})
        if path == "users":
            return Response(200, {"data": self.users})
        if path == "tenants":
            return Response(200, {"data": self.tenants})
        return Response(200, {"data": self.members.get(path.split("/")[1], [])})


@pytest.fixture
def pa(ph, monkeypatch):  # noqa: F811
    fake = FakeIdentity()
    monkeypatch.setattr(identity.requests, "request", fake.request)
    monkeypatch.setattr(settings, "INVIGORATE_INTERNAL_API_KEY", "test-internal-key")
    monkeypatch.setattr(settings, "PROVIDER_PORTAL_PROVISIONING_ENABLED", True)
    ph.ready, ph.failed = [], []
    monkeypatch.setattr(provider_notifications, "portal_access_ready", lambda app_id, status: ph.ready.append((app_id, status)))
    monkeypatch.setattr(provider_notifications, "portal_access_failed", lambda app_id, access_token=None: ph.failed.append(app_id))
    monkeypatch.setattr(portal, "start", lambda app_id, token: portal.attempt(ph.db, app_id, access_token=token))   # the background thread, run in line
    ph.identity = fake
    return ph


def approve(pa, *, account=True, **form):
    user = new_user()
    if account:
        pa.identity.account(user)
    _, sent = submitted(pa, user, **form)
    resp = pa.as_user(pa.people.root).post(f"{P}/applications/{sent['id']}/approve", json={})
    assert resp.status_code == 200, resp.text
    return user, UUID(sent["id"]), resp.json()


def row(pa, app_id) -> PhysicianApplication:
    pa.db.expire_all()
    return pa.db.get(PhysicianApplication, app_id)


def due(pa, app_id):
    row(pa, app_id).portal_access_next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    pa.db.commit()
    return portal.run_due(pa.db)


def post(pa, app_id, tail="", user=None, **body):
    return pa.as_user(user or pa.people.root).post(f"{P}/applications/{app_id}/portal-access{tail}", json=body or None)


# ---------------------------------------------------------------- switched off

def test_switched_off_approval_calls_nothing_and_says_access_is_not_set_up(pa, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_PORTAL_PROVISIONING_ENABLED", False)
    _, app_id, approved = approve(pa)
    assert approved["status"] == "approved" and approved["portal_access"] == "not_set_up" and pa.identity.calls == []
    queue = pa.as_user(pa.people.root).get(f"{P}/applications", params={"portal_access": "not_set_up"}).json()
    assert [i["id"] for i in queue["items"]] == [str(app_id)] and queue["items"][0]["portal_access"] == "not_set_up"
    refused = post(pa, app_id)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "PORTAL_PROVISIONING_OFF"
    assert portal.run_due(pa.db) == {"skipped": "portal provisioning is off"} and pa.identity.calls == []


# ---------------------------------------------------------------- the automatic route

def test_approval_creates_the_organisation_for_the_sign_in_account_and_takes_its_tenant_id(pa):
    user, app_id, approved = approve(pa, email="someone.else@example.test")      # the application's e-mail is the applicant's to change
    sent = pa.identity.created[0]
    assert sent["ownerEmail"] == user["email"] and sent["actorUserId"] == pa.people.root["id"]
    assert sent["tenantSlug"] == f"provider-{app_id.hex}" and sent["module"] == "enterprise" and sent["country"] == "IN"
    assert all(h["X-Internal-Api-Key"] == "test-internal-key" for _, _, h in pa.identity.calls)
    tenant = UUID(pa.identity.tenants[0]["id"])
    app = row(pa, app_id)
    assert app.tenant_id == app.identity_tenant_id == tenant and pa.db.get(Enterprise, app.enterprise_id).tenant_id == tenant
    assert physician_service.tenant_for_user(pa.db, user["id"]) == tenant
    assert app.portal_access_status == "invited" and app.portal_access_next_attempt_at > datetime.utcnow() and app.portal_access_locked_until is None
    assert approved["portal_access"] in ("pending", "invited") and pa.ready == [(app_id, "invited")]
    mine = pa.as_user(user).get(f"{P}/applications/me").json()
    assert mine["portal_access"] == "invited" and mine["portal_access_error"] is None


def test_invited_becomes_active_after_the_first_sign_in(pa):
    _, app_id, _ = approve(pa)
    pa.identity.members[pa.identity.tenants[0]["id"]][0]["membershipStatus"] = "active"
    assert due(pa, app_id) == {"attempted": 1}
    app = row(pa, app_id)
    assert app.portal_access_status == "active" and app.portal_access_next_attempt_at is None and len(pa.identity.created) == 1
    assert portal.run_due(pa.db) == {"attempted": 0}


def test_a_later_check_that_cannot_be_made_does_not_undo_invited(pa):
    _, app_id, _ = approve(pa)
    pa.identity.down = 503
    due(pa, app_id)
    app = row(pa, app_id)
    assert app.portal_access_status == "invited" and "503" in app.portal_access_error and app.portal_access_attempts == 0


def test_retrying_an_active_provider_while_identity_is_down_keeps_them_active(pa):
    pa.identity.membership = "active"
    _, app_id, _ = approve(pa)
    pa.identity.down = 503
    answer = post(pa, app_id).json()
    assert answer["portal_access"] == "active" and "503" in answer["portal_access_error"] and portal.run_due(pa.db) == {"attempted": 0}


def test_a_removed_membership_is_reported_as_failed(pa):
    _, app_id, _ = approve(pa)
    pa.identity.members[pa.identity.tenants[0]["id"]][0]["membershipStatus"] = "archived"
    due(pa, app_id)
    assert row(pa, app_id).portal_access_status == "failed" and pa.failed == [app_id]


def test_identity_down_is_retried_then_reported_and_a_super_admin_can_retry(pa, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_PORTAL_MAX_ATTEMPTS", 3)
    pa.identity.down = 503
    user, app_id, approved = approve(pa)
    assert approved["status"] == "approved"                                      # the approval itself stands
    app = row(pa, app_id)
    first_wait = app.portal_access_next_attempt_at - datetime.utcnow()
    assert app.portal_access_status == "pending" and app.portal_access_attempts == 1 and timedelta(minutes=4) < first_wait <= timedelta(minutes=5)
    assert portal.run_due(pa.db) == {"attempted": 0}                              # not before its time
    due(pa, app_id)
    assert pa.failed == []
    due(pa, app_id)
    app = row(pa, app_id)
    assert app.portal_access_status == "failed" and app.portal_access_next_attempt_at is None and pa.failed == [app_id] and pa.ready == []
    seen = pa.as_user(pa.people.root).get(f"{P}/applications/{app_id}").json()
    assert "HTTP 503" in seen["portal_access_error"]
    mine = pa.as_user(user).get(f"{P}/applications/me").json()
    assert mine["portal_access"] == "failed" and mine["portal_access_error"] is None
    assert all("503" not in (h["note"] or "") for h in mine["history"])

    pa.identity.down = None
    done = post(pa, app_id)
    assert done.status_code == 200 and done.json()["portal_access"] == "invited" and row(pa, app_id).portal_access_error is None


def test_a_lost_answer_does_not_create_a_second_organisation(pa):
    pa.identity.lose_create_answer = True
    _, app_id, _ = approve(pa)
    assert row(pa, app_id).portal_access_status == "pending"
    due(pa, app_id)
    assert row(pa, app_id).portal_access_status == "invited" and len(pa.identity.created) == len(pa.identity.tenants) == 1


def test_an_owner_that_is_another_account_is_never_linked(pa):
    pa.identity.owner_user_id = str(uuid4())
    _, app_id, approved = approve(pa)
    app = row(pa, app_id)
    assert app.portal_access_status == "failed" and app.identity_tenant_id is None and "different account" in app.portal_access_error
    assert str(app.tenant_id) != pa.identity.tenants[0]["id"] and pa.failed == [app_id]


def test_without_a_sign_in_account_nothing_is_created(pa):
    _, app_id, _ = approve(pa, account=False)
    assert row(pa, app_id).portal_access_status == "failed" and pa.identity.created == []


def test_a_refused_request_is_not_retried_and_keeps_no_personal_data(pa, monkeypatch):
    real = pa.identity.request

    def refuse(method, url, **kw):
        if method == "POST":
            return Response(422, {"detail": [{"loc": ["body", "companySize"], "msg": "not an allowed value", "input": "meera@example.test"}]})
        return real(method, url, **kw)

    monkeypatch.setattr(identity.requests, "request", refuse)
    _, app_id, _ = approve(pa)
    app = row(pa, app_id)
    assert app.portal_access_status == "failed" and "companySize: not an allowed value" in app.portal_access_error
    assert "example.test" not in app.portal_access_error


def test_only_one_attempt_runs_at_a_time(pa):
    _, app_id, _ = approve(pa)
    row(pa, app_id).portal_access_locked_until = datetime.utcnow() + timedelta(minutes=2)
    pa.db.commit()
    busy = post(pa, app_id)
    assert busy.status_code == 409 and busy.json()["detail"]["code"] == "PORTAL_ACCESS_IN_PROGRESS"


def test_only_a_super_admin_can_retry_or_link(pa):
    user, app_id, _ = approve(pa)
    for who in (user, pa.people.admin):
        assert post(pa, app_id, user=who).status_code == 403
        assert post(pa, app_id, "/link", user=who, identity_tenant_id=str(uuid4())).status_code == 403


def test_the_scheduled_jobs_include_it(pa):
    assert "portal_access" in payment_jobs.JOBS
    assert payment_jobs.run_jobs(pa.db, ("portal_access",)) == {"portal_access": {"attempted": 0}}


# ---------------------------------------------------------------- the manual route, and what moves with the tenant id

def test_a_hand_made_organisation_is_linked_and_the_providers_records_move(pa, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_PORTAL_PROVISIONING_ENABLED", False)    # linking does not need it
    user, app_id, _ = approve(pa)
    old = row(pa, app_id).tenant_id
    enterprise = pa.db.get(Enterprise, row(pa, app_id).enterprise_id)
    mine = pa.make_service(name="Consultation", enterprise=enterprise, tenant_id=old, provider=False).id
    theirs = pa.make_service(name="Somebody else's").id
    tenant = pa.identity.organisation(user["id"], status="active")

    linked = post(pa, app_id, "/link", identity_tenant_id=tenant["id"])
    assert linked.status_code == 200, linked.text
    assert linked.json()["portal_access"] == "active" and pa.identity.created == []
    pa.db.expire_all()
    assert pa.db.get(Service, mine).tenant_id == pa.db.get(Enterprise, enterprise.id).tenant_id == row(pa, app_id).tenant_id == UUID(tenant["id"])
    assert pa.db.get(Service, theirs).tenant_id == pa.tenant
    assert "portal_access_linked" in [e.action for e in pa.db.query(PhysicianApplicationEvent).filter_by(application_id=app_id)]

    another = pa.identity.organisation(user["id"], slug="second")
    again = post(pa, app_id, "/link", identity_tenant_id=another["id"])
    assert again.status_code == 409 and again.json()["detail"]["code"] == "ALREADY_LINKED"
    assert post(pa, app_id, "/link", identity_tenant_id=tenant["id"]).status_code == 200      # repeating it is harmless


def test_linking_is_refused_unless_the_applicant_owns_a_free_organisation(pa, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_PORTAL_PROVISIONING_ENABLED", False)
    user, app_id, _ = approve(pa)
    before = row(pa, app_id).tenant_id
    not_theirs = pa.identity.organisation(uuid4())
    refused = post(pa, app_id, "/link", identity_tenant_id=not_theirs["id"])
    assert refused.status_code == 422 and "different account" in refused.json()["detail"]["message"]
    pa.identity.members[str(pa.tenant)] = [{"userId": user["id"], "role": "tenant_owner", "membershipStatus": "active"}]
    taken = post(pa, app_id, "/link", identity_tenant_id=str(pa.tenant))             # already another business's tenant
    assert taken.status_code == 422 and "another business" in taken.json()["detail"]["message"]
    pa.identity.down = 500
    assert post(pa, app_id, "/link", identity_tenant_id=not_theirs["id"]).status_code == 502
    app = row(pa, app_id)
    assert app.tenant_id == before and app.identity_tenant_id is None and app.portal_access_locked_until is None


def test_tenant_ids_kept_in_coupon_lists_move_too(pa):
    from app.db.database import Base

    coupons = Base.metadata.tables["pay_coupons"]
    coupons.create(bind=pa.db.get_bind(), checkfirst=True)
    old, new, other = uuid4(), uuid4(), uuid4()
    required = {c.name: (datetime.utcnow() if "DateTime" in type(c.type).__name__ else 1 if type(c.type).__name__ in ("Integer", "Numeric") else "x")
                for c in coupons.columns if not c.nullable and c.default is None and c.server_default is None and not c.primary_key}
    pa.db.execute(coupons.insert().values(**{**required, "id": uuid4(), "tenant_id": old, "tenant_ids": [str(old), str(other)]}))
    assert portal.move_tenant(pa.db, old, new) >= 2
    saved = pa.db.execute(coupons.select()).mappings().one()
    assert saved["tenant_id"] == new and saved["tenant_ids"] == [str(new), str(other)]


# ---------------------------------------------------------------- what is said, and to whom

def test_the_messages_and_who_gets_them(ph, monkeypatch):  # noqa: F811
    _, sent = submitted(ph)
    app_id = UUID(sent["id"])
    row(ph, app_id).reviewed_by = UUID(ph.people.root["id"])
    ph.db.commit()

    class Session:
        def __enter__(self):
            return ph.db

        def __exit__(self, *a):
            return False

    told = []
    monkeypatch.setattr("app.db.database.SessionLocal", Session)
    monkeypatch.setattr(provider_notifications, "deliver", lambda db, **kw: told.append(kw))
    monkeypatch.setattr("app.services.event_notification_service.resolve_platform_admin_user_ids", lambda token=None: [])
    provider_notifications._deliver_portal_ready(str(app_id), "invited")
    provider_notifications._deliver_portal_ready(str(app_id), "active")
    provider_notifications._deliver_portal_failed(str(app_id), None)
    assert told[0]["key"] == told[1]["key"] and "invitation" in told[0]["message"] and "sign in again" in told[1]["message"]
    assert told[2]["recipients"] == [UUID(ph.people.root["id"])] and str(app_id) in told[2]["link"]     # no admin list without a token: the approver


def test_the_migration_adds_and_removes_the_columns():
    path = Path(__file__).parents[1] / "alembic" / "versions" / "r7c2e5a9b3d6_provider_portal_access.py"
    spec = importlib.util.spec_from_file_location("portal_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    added = {"portal_access_status", "portal_access_error", "portal_access_attempts", "portal_access_checked_at", "portal_access_next_attempt_at",
             "portal_access_locked_until", "identity_tenant_id"}
    assert added <= set(PhysicianApplication.__table__.columns.keys())
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE physician_applications (id INTEGER PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            assert added <= {c["name"] for c in inspect(conn).get_columns("physician_applications")}
            migration.downgrade()
        assert {c["name"] for c in inspect(conn).get_columns("physician_applications")} == {"id"}
