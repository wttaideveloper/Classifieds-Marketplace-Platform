"""A hand-written notification reaches only the sender's own business.

`admin` is an Enterprise Admin (the business owner) and `provider` its staff. Neither may send to another business; a Platform Super Admin may.
Real SQL on in-memory SQLite; the identity service, delivery and Celery are faked.
"""
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.api.v1.endpoints.platform_notification import router
from app.core.dependencies import get_current_user
from app.db.database import Base, get_db
from app.models.cart_model import Order
from app.models.enterprise_model import Enterprise
from app.models.event_aux_models import EventRegistration
from app.models.event_model import Event
from app.models.notification_model import Notification, NotificationLog, UserNotification
from app.models.payment_model import Payment
from app.models.service_booking_model import ServiceBooking
from app.models.training_model import Training, TrainingEnrolment


@compiles(JSONB, "sqlite")
def _jsonb_as_json(type_, compiler, **kw):  # pragma: no cover
    return "JSON"


MINE, THEIRS = uuid4(), uuid4()
OWNER, STAFF, OUTSIDER = uuid4(), uuid4(), uuid4()


def _row(model, **values):
    """A row with every required column filled, so a test names only what matters to it."""
    for column in model.__table__.columns:
        if column.name in values or column.nullable or column.default is not None or column.server_default is not None:
            continue
        kind = column.type.python_type if column.type.__class__.__name__ not in ("JSONB", "EncryptedJSON") else dict
        values[column.name] = {str: "x", int: 1, float: 1.0, bool: False, Decimal: Decimal("1"), datetime: datetime.utcnow(), UUID: uuid4(), dict: {}, list: []}[kind]
    return model(**values)


@pytest.fixture
def world(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    models = (Enterprise, Event, EventRegistration, Training, TrainingEnrolment, Order, Payment, ServiceBooking, Notification, UserNotification, NotificationLog)
    Base.metadata.create_all(engine, tables=[m.__table__ for m in models])
    db = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    delivered, scheduled = [], []
    members = {MINE: [{"userId": str(OWNER)}, {"userId": str(STAFF)}], THEIRS: [{"userId": str(OUTSIDER)}]}

    monkeypatch.setattr("app.services.notification_service.deliver_notification_to_users", lambda db, **kw: delivered.append(kw) or len(kw["user_ids"]))
    monkeypatch.setattr("app.tasks.notification_tasks.deliver_scheduled_notification_task.apply_async", lambda **kw: scheduled.append(kw))
    monkeypatch.setattr("app.services.event_notification_service.owning_tenant_users", lambda tenant, token: (members.get(tenant, []), "fake"))
    monkeypatch.setattr("app.services.notification_service.list_tenant_user_ids", lambda tenant, *a: [UUID(m["userId"]) for m in members.get(tenant, [])])
    monkeypatch.setattr("app.services.super_admin_identity.resolve_platform_super_admin_user",
                        lambda user, access_token=None: user if user.get("isSuperAdmin") or user.get("role") == "super_admin" else None)
    monkeypatch.setattr("app.services.physician_service.tenant_for_user", lambda db, user_id: None)
    monkeypatch.setattr("app.services.invigorate_auth_client.fetch_tenant_me_profile", lambda token: {"id": str(MINE)} if token == "mine-token" else None)
    monkeypatch.setattr("app.services.invigorate_auth_client.fetch_auth_me_profile", lambda token: None)

    api = FastAPI()
    api.include_router(router, prefix="/notifications")
    api.dependency_overrides[get_db] = lambda: db
    client = TestClient(api)

    class World:
        pass

    w = World()
    w.db, w.client, w.delivered, w.scheduled = db, client, delivered, scheduled

    def sign_in(role="admin", tenant=MINE, user_id=OWNER, **extra):
        user = {"id": str(user_id), "role": role, **({"tenant_id": str(tenant)} if tenant else {}), **extra}
        api.dependency_overrides[get_current_user] = lambda: user
        return client

    def add(row):
        db.add(row)
        db.commit()
        return row

    w.sign_in, w.add = sign_in, add
    sign_in()
    return w


FUTURE = (datetime.utcnow() + timedelta(days=1)).isoformat()
ROUTES = [("send", "user_ids", {}), ("schedule", "user_ids", {"scheduled_at": FUTURE}), ("send-to-users", "user_ids", {}), ("send-to-groups", "group_user_ids", {})]


def send(client, route, field, ids, **extra):
    return client.post(f"/notifications/{route}", json={"title": "Hi", "message": "Body", field: [str(i) for i in ids], **extra})


def nothing_sent(w):
    return not w.delivered and not w.scheduled and w.db.query(Notification).count() == 0


@pytest.mark.parametrize("role", ["admin", "provider"])
@pytest.mark.parametrize("route,field,extra", ROUTES)
def test_another_businesss_user_is_refused_and_nothing_is_sent(world, role, route, field, extra):
    res = send(world.sign_in(role=role), route, field, [STAFF, OUTSIDER], **extra)
    assert res.status_code == 403, res.text
    assert res.json()["detail"]["code"] == "RECIPIENTS_NOT_IN_YOUR_BUSINESS" and res.json()["detail"]["user_ids"] == [str(OUTSIDER)]
    assert nothing_sent(world)


@pytest.mark.parametrize("role", ["admin", "provider"])
@pytest.mark.parametrize("route,field,extra", ROUTES)
def test_another_businesss_tenant_id_is_refused(world, role, route, field, extra):
    res = send(world.sign_in(role=role), route, field, [STAFF], tenant_id=str(THEIRS), **extra)
    assert res.status_code == 403, res.text
    assert nothing_sent(world)


@pytest.mark.parametrize("route,field,extra", ROUTES)
def test_your_own_people_can_be_sent_to(world, route, field, extra):
    res = send(world.client, route, field, [OWNER, STAFF], **extra)
    assert res.status_code == 200, res.text
    assert world.db.query(Notification).one().tenant_id == MINE


@pytest.mark.parametrize("role,tenant", [("admin", MINE), ("provider", MINE), ("provider", None), ("admin", None)])
def test_broadcast_to_another_business_is_refused(world, role, tenant):
    res = world.sign_in(role=role, tenant=tenant).post("/notifications/send-to-tenant", json={"title": "Hi", "message": "Body", "tenant_id": str(THEIRS)})
    assert res.status_code == 403, res.text
    assert nothing_sent(world)


def test_creating_a_notification_for_another_business_is_refused(world):
    res = world.client.post("/notifications", json={"title": "Hi", "message": "Body", "tenant_id": str(THEIRS)})
    assert res.status_code == 403, res.text
    assert nothing_sent(world)


def test_your_own_business_can_be_broadcast_to(world):
    assert world.client.post("/notifications/send-to-tenant", json={"title": "Hi", "message": "Body", "tenant_id": str(MINE)}).status_code == 200
    assert world.client.post("/notifications", json={"title": "Hi", "message": "Body"}).status_code == 201
    assert [sorted(d["user_ids"]) for d in world.delivered] == [sorted([OWNER, STAFF])] * 2


def _cart_order(w, who, tenant):
    w.add(_row(Order, user_id=who, tenant_id=tenant))


def _paid(w, who, tenant):
    w.add(_row(Payment, customer_user_id=who, tenant_id=tenant, status="succeeded"))


def _own_booking(w, who, tenant):
    w.add(_row(ServiceBooking, customer_user_id=who, created_by=who, tenant_id=tenant))


def _enrolment(w, who, tenant):
    training = w.add(_row(Training, tenant_id=tenant))
    w.add(_row(TrainingEnrolment, training_id=training.id, user_id=who))


def _registration(w, who, tenant):
    event = w.add(_row(Event, tenant_id=tenant))
    w.add(_row(EventRegistration, event_id=event.id, user_id=who))


def _registration_on_an_older_event(w, who, tenant):
    enterprise = w.add(_row(Enterprise, tenant_id=tenant))
    event = w.add(_row(Event, tenant_id=None, enterprise_id=enterprise.id))
    w.add(_row(EventRegistration, event_id=event.id, user_id=who))


CUSTOMER_LINKS = [_cart_order, _paid, _own_booking, _enrolment, _registration, _registration_on_an_older_event]


@pytest.mark.parametrize("link", CUSTOMER_LINKS)
def test_your_customers_can_be_sent_to(world, link):
    customer = uuid4()
    link(world, customer, MINE)
    assert send(world.client, "send-to-users", "user_ids", [customer]).status_code == 200


@pytest.mark.parametrize("link", CUSTOMER_LINKS)
def test_another_businesss_customer_is_not_yours(world, link):
    customer = uuid4()
    link(world, customer, THEIRS)
    assert send(world.client, "send-to-users", "user_ids", [customer]).status_code == 403


def test_records_a_business_creates_about_someone_do_not_make_them_a_customer(world):
    """Otherwise a business could name any user id in a manual booking or a payment request, then message them."""
    named_in_a_booking, asked_to_pay = uuid4(), uuid4()
    world.add(_row(ServiceBooking, customer_user_id=named_in_a_booking, created_by=OWNER, tenant_id=MINE))
    world.add(_row(Payment, customer_user_id=asked_to_pay, tenant_id=MINE, status="created"))
    res = send(world.client, "send-to-users", "user_ids", [named_in_a_booking, asked_to_pay])
    assert res.status_code == 403 and len(res.json()["detail"]["user_ids"]) == 2


def test_the_business_is_looked_up_when_the_token_does_not_name_it(world):
    client = world.sign_in(tenant=None)
    auth = {"Authorization": "Bearer mine-token"}
    body = {"title": "Hi", "message": "Body", "user_ids": [str(STAFF)]}
    assert client.post("/notifications/send-to-users", json=body, headers=auth).status_code == 200
    assert client.post("/notifications/send-to-users", json={**body, "user_ids": [str(OUTSIDER)]}, headers=auth).status_code == 403


def test_a_sender_with_no_business_is_refused(world):
    res = send(world.sign_in(tenant=None), "send-to-users", "user_ids", [STAFF])
    assert res.status_code == 403 and nothing_sent(world)


@pytest.mark.parametrize("route,field,extra", ROUTES)
def test_a_platform_super_admin_signed_in_as_admin_is_not_limited(world, route, field, extra):
    res = send(world.sign_in(isSuperAdmin=True), route, field, [OUTSIDER], tenant_id=str(THEIRS), **extra)
    assert res.status_code == 200, res.text


def test_super_admin_behaviour_is_otherwise_unchanged(world):
    client = world.sign_in(role="super_admin", tenant=None)
    assert client.post("/notifications/send-to-tenant", json={"title": "Hi", "message": "Body", "tenant_id": str(THEIRS)}).status_code == 200
    assert send(client, "send-to-users", "user_ids", [OUTSIDER]).status_code == 403      # as before this change: these routes are for tenant roles


def test_the_caller_cannot_write_the_scheduled_recipient_list(world):
    res = send(world.client, "send-to-users", "user_ids", [STAFF], metadata={"recipient_user_ids": [str(OUTSIDER)], "channels": ["push"], "note": "kept"})
    assert res.status_code == 200
    assert world.delivered[0]["metadata"] == {"note": "kept"} and world.db.query(Notification).one().metadata_json == {"note": "kept"}


def _scheduled(w, ids=(STAFF,)):
    res = send(w.client, "schedule", "user_ids", list(ids), scheduled_at=FUTURE)
    assert res.status_code == 200, res.text
    return res.json()["notification_id"]


def test_editing_a_scheduled_notification_cannot_change_who_gets_it(world):
    nid = _scheduled(world)
    res = world.client.put(f"/notifications/{nid}", json={"metadata": {"recipient_user_ids": [str(OUTSIDER)], "note": "edited"}})
    assert res.status_code == 200, res.text
    assert res.json()["metadata"] == {"recipient_user_ids": [str(STAFF)], "channels": ["in_app", "push"], "note": "edited"}


def test_an_old_row_naming_outsiders_cannot_be_scheduled_again(world):
    row = world.add(_row(Notification, tenant_id=MINE, status="sent", metadata_json={"recipient_user_ids": [str(OUTSIDER)]}))
    res = world.client.put(f"/notifications/{row.id}", json={"status": "scheduled", "scheduled_at": FUTURE})
    assert res.status_code == 403, res.text
    assert world.db.query(Notification).one().status == "sent"


@pytest.mark.parametrize("role", ["admin", "provider"])
def test_another_businesss_notification_cannot_be_edited_or_deleted(world, role):
    row = world.add(_row(Notification, tenant_id=THEIRS, title="Theirs", status="scheduled", metadata_json={"recipient_user_ids": [str(OUTSIDER)]}))
    client = world.sign_in(role=role)
    assert client.put(f"/notifications/{row.id}", json={"title": "Changed"}).status_code == 403
    assert client.delete(f"/notifications/{row.id}").status_code == 403
    assert world.db.query(Notification).one().title == "Theirs"


def test_your_own_notification_can_still_be_edited_and_deleted(world):
    nid = _scheduled(world)
    assert world.client.put(f"/notifications/{nid}", json={"title": "Changed"}).status_code == 200
    assert world.client.delete(f"/notifications/{nid}").status_code == 200


def test_a_platform_draft_with_no_business_is_not_a_business_admins_to_change(world):
    row = world.add(_row(Notification, tenant_id=None, title="Platform", status="draft"))
    assert world.client.put(f"/notifications/{row.id}", json={"title": "Changed"}).status_code == 403
    assert world.client.delete(f"/notifications/{row.id}").status_code == 403
    assert world.sign_in(isSuperAdmin=True).delete(f"/notifications/{row.id}").status_code == 200
