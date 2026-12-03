"""tax_class on Events and Trainings: validated on edit, saved, and returned (through the real routes)."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from event_sql_support import API, client_for, make_enterprise, make_event, make_session, reset_overrides, silence_side_effects, staff_user
from app.models.event_model import Event
from app.models.training_model import Training
from tests.test_training_backend_audit import audit  # noqa: F401


@pytest.fixture
def env(monkeypatch):
    silence_side_effects(monkeypatch)
    db = make_session()
    tenant = uuid4()
    ent = make_enterprise(db, tenant)
    event = make_event(db, tenant, ent, capacity="20", pricing_type="paid", price="500")
    yield SimpleNamespace(db=db, event=event, owner=staff_user(tenant, "admin"))
    reset_overrides()
    db.close()


def test_an_event_validates_saves_and_returns_its_tax_class(env):
    client = client_for(env.db, env.owner)
    bad = client.put(f"{API}/{env.event.id}", json={"tax_class": "bogus"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "invalid_tax_class"
    done = client.put(f"{API}/{env.event.id}", json={"tax_class": "Event_Ticket"})
    assert done.status_code == 200 and done.json()["tax_class"] == "event_ticket"
    env.db.expire_all()
    assert env.db.get(Event, env.event.id).tax_class == "event_ticket"
    assert client.get(f"{API}/{env.event.id}").json()["tax_class"] == "event_ticket"
    assert client.put(f"{API}/{env.event.id}", json={"title": "Renamed"}).json()["tax_class"] == "event_ticket"        # not mentioned: kept


def test_a_training_validates_saves_and_returns_its_tax_class(audit):  # noqa: F811
    from app.models.enterprise_model import Enterprise

    sessions, client, user, tid, _ = audit
    user["role"] = "admin"
    with sessions() as db:                                                  # an edit checks the training's enterprise: give it a real one
        training = db.get(Training, tid)
        db.add(Enterprise(id=training.enterprise_id, tenant_id=training.tenant_id, business_short_name="Calm Clinic", business_legal_name="Calm Clinic Pvt Ltd",
                          business_email="calm@example.test", status="approved"))
        db.commit()
    bad = client.put(f"/api/v1/trainings/{tid}", json={"tax_class": "bogus"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "invalid_tax_class", bad.text
    done = client.put(f"/api/v1/trainings/{tid}", json={"tax_class": "professional_service"})
    assert done.status_code == 200 and done.json()["tax_class"] == "professional_service"
    with sessions() as db:
        assert db.get(Training, tid).tax_class == "professional_service"
    assert client.get(f"/api/v1/trainings/{tid}").json()["tax_class"] == "professional_service"
