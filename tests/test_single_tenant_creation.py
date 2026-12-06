"""An Enterprise Admin (or Provider) is single-tenant: they cannot create a Training or an Event under another business's enterprise_id, location_id or
tenant_id (403), and the business is always the one the SERVER derives, never one the request names."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from event_sql_support import API, client_for, make_enterprise, make_session, reset_overrides, silence_side_effects, staff_user
from app.models.enterprise_model import Enterprise
from app.models.event_model import Event
from app.models.location_model import EnterpriseLocation
from app.models.training_model import Training
from tests.test_training_backend_audit import audit  # noqa: F401


def location(db, enterprise, name="HQ"):
    EnterpriseLocation.__table__.create(bind=db.get_bind(), checkfirst=True)
    row = EnterpriseLocation(id=uuid4(), enterprise_id=enterprise.id, location_name=name, latitude=1.0, longitude=1.0)
    db.add(row)
    db.commit()
    return row


# ---------------------------------------------------------------- Events

@pytest.fixture
def env(monkeypatch):
    silence_side_effects(monkeypatch)
    db = make_session()
    mine, theirs = uuid4(), uuid4()
    my_ent, their_ent = make_enterprise(db, mine, "Mine"), make_enterprise(db, theirs, "Theirs")
    my_place, their_place = location(db, my_ent, "My HQ"), location(db, their_ent, "Their HQ")
    monkeypatch.setattr("app.services.event_form_config_service.apply_form_configuration_to_event_data",
                        lambda _db, data, user: {"tenant_id": mine, "enterprise_id": data.enterprise_id, "form_configuration_id": None,
                                                 "form_configuration_version_id": None, "custom_values": []})
    yield SimpleNamespace(db=db, mine=mine, theirs=theirs, my_ent=my_ent, their_ent=their_ent, my_place=my_place, their_place=their_place,
                          admin=staff_user(mine, "admin"), provider=staff_user(mine, "provider"))
    reset_overrides()
    db.close()


def event_body(**extra):
    return {"title": "Wellness Day", "description": "d", "category": "Wellness", "organiser_name": "Org", "organiser_contact": "o@example.com",
            "start_date": (datetime.utcnow() + timedelta(days=7)).isoformat(), "end_date": (datetime.utcnow() + timedelta(days=8)).isoformat(),
            "pricing_type": "free", "currency": "INR", "capacity": "10", **extra}


def events(env):
    env.db.expire_all()
    return env.db.query(Event).count()


@pytest.mark.parametrize("who", ["admin", "provider"])
def test_an_event_cannot_be_created_under_another_business(env, who):
    client = client_for(env.db, getattr(env, who))
    for extra in ({"enterprise_id": str(env.their_ent.id)},                                   # another business's enterprise
                  {"enterprise_id": str(env.my_ent.id), "location_id": str(env.their_place.id)},     # my enterprise, their location
                  {"location_id": str(env.their_place.id)},                                   # no enterprise named, their location
                  ):
        resp = client.post(f"{API}/", json=event_body(**extra))
        assert resp.status_code == 403, (extra, resp.text)
    assert events(env) == 0                                                                  # nothing was saved


def test_an_event_under_my_own_business_is_created_and_saved_under_it(env):
    client = client_for(env.db, env.admin)
    resp = client.post(f"{API}/", json=event_body(enterprise_id=str(env.my_ent.id), location_id=str(env.my_place.id)))
    assert resp.status_code == 201, resp.text
    row = env.db.query(Event).one()
    assert str(row.tenant_id) == str(env.mine) and row.enterprise_id == env.my_ent.id and row.location_id == env.my_place.id
    # no enterprise named: the caller's own enterprise is used, and the event is the caller's
    resp = client.post(f"{API}/", json=event_body(title="Second"))
    assert resp.status_code == 201, resp.text
    assert all(str(e.tenant_id) == str(env.mine) for e in env.db.query(Event).all())
    # a tenant_id in the body is ignored (never a way to move the event to another business)
    resp = client.post(f"{API}/", json=event_body(title="Third", tenant_id=str(env.theirs)))
    assert resp.status_code == 201, resp.text
    assert str(env.db.query(Event).filter(Event.title == "Third").one().tenant_id) == str(env.mine)


def test_a_nonexistent_enterprise_or_location_is_a_404_not_a_403(env):
    client = client_for(env.db, env.admin)
    assert client.post(f"{API}/", json=event_body(enterprise_id=str(uuid4()))).status_code == 404
    assert client.post(f"{API}/", json=event_body(location_id=str(uuid4()))).status_code == 404
    assert client.post(f"{API}/", json=event_body(enterprise_id=str(env.my_ent.id), location_id=str(uuid4()))).status_code == 404


def test_a_caller_whose_business_cannot_be_determined_gets_403(env):
    stranger = {"id": str(uuid4()), "role": "admin", "email": "x@example.com"}              # no tenant claim, no enterprise, no token
    client = client_for(env.db, stranger)
    for extra in ({"enterprise_id": str(env.my_ent.id)}, {}):
        resp = client.post(f"{API}/", json=event_body(**extra))
        assert resp.status_code == 403, (extra, resp.text)


# ---------------------------------------------------------------- Trainings

def two_businesses(db, user):
    mine = user["tenant_id"]
    from uuid import UUID

    my_ent = Enterprise(id=uuid4(), tenant_id=UUID(mine), business_short_name="Mine", business_legal_name="Mine Ltd", business_email="m@example.com", status="approved")
    their_ent = Enterprise(id=uuid4(), tenant_id=uuid4(), business_short_name="Theirs", business_legal_name="Theirs Ltd", business_email="t@example.com", status="approved")
    db.add_all([my_ent, their_ent])
    db.commit()
    return my_ent, their_ent, location(db, my_ent, "My HQ"), location(db, their_ent, "Their HQ")


@pytest.mark.parametrize("role", ["admin", "provider"])
def test_a_training_cannot_be_created_under_another_business(audit, role):  # noqa: F811
    sessions, client, user, tid, _ = audit
    user["role"] = role
    with sessions() as db:
        my_ent, their_ent, my_place, their_place = two_businesses(db, user)
        mine, theirs, my_loc, their_loc = my_ent.id, their_ent.id, my_place.id, their_place.id
        their_tenant = str(their_ent.tenant_id)
        before = db.query(Training).count()
    base = {"title": "Leadership", "category": "Wellness"}
    for extra in ({"enterprise_id": str(theirs)},
                  {"enterprise_id": str(mine), "location_id": str(their_loc)},
                  {"enterprise_id": str(theirs), "tenant_id": user["tenant_id"]}):          # their enterprise, but claiming it as my tenant
        resp = client.post("/api/v1/trainings/", json={**base, **extra})
        assert resp.status_code == 403, (extra, resp.text)
    with sessions() as db:
        assert db.query(Training).count() == before                                          # nothing was saved


def test_a_training_names_a_missing_enterprise_or_location_with_404(audit):  # noqa: F811
    sessions, client, user, tid, _ = audit
    user["role"] = "admin"
    with sessions() as db:
        my_ent, *_rest = two_businesses(db, user)
        mine = my_ent.id
    assert client.post("/api/v1/trainings/", json={"title": "T", "category": "c", "enterprise_id": str(uuid4())}).status_code == 404
    assert client.post("/api/v1/trainings/", json={"title": "T", "category": "c", "enterprise_id": str(mine), "location_id": str(uuid4())}).status_code == 404


# ---------------------------------------------------------------- Programs (the same copied check had the same hole)

def test_a_program_cannot_be_created_under_another_business(audit):  # noqa: F811
    from app.models.program_model import Program

    from app.api.v1.endpoints import program as program_routes

    sessions, client, user, tid, _ = audit
    user["role"] = "admin"
    client.app.include_router(program_routes.router, prefix="/api/v1/programs")
    with sessions() as db:
        Program.__table__.create(bind=db.get_bind(), checkfirst=True)
        my_ent, their_ent, my_place, their_place = two_businesses(db, user)
        mine, theirs, their_loc, their_tenant = my_ent.id, their_ent.id, their_place.id, str(their_ent.tenant_id)
    base = {"title": "Eight weeks", "category": "Wellness"}
    for extra in ({"enterprise_id": str(theirs)}, {"enterprise_id": str(mine), "location_id": str(their_loc)}):
        resp = client.post("/api/v1/programs/", json={**base, **extra})
        assert resp.status_code == 403, (extra, resp.text)
    with sessions() as db:
        assert db.query(Program).count() == 0
