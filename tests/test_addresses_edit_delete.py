"""Saved addresses: edit (PATCH) and delete (DELETE), with the default-address rule."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints import address as endpoint
from app.core.dependencies import get_current_user
from app.db.database import Base, get_db
from app.models.address_model import UserAddress


@pytest.fixture
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[UserAddress.__table__])
    db = sessionmaker(bind=engine)()
    me, other = {"id": str(uuid4())}, {"id": str(uuid4())}
    state = {"user": me}
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/api/v1/addresses")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    client = TestClient(app)

    def as_user(user):
        state["user"] = user
        return client

    yield type("W", (), {"db": db, "as_user": staticmethod(as_user), "me": me, "other": other})
    db.close()


BODY = {"label": "Home", "full_name": "Suresh Inti", "phone": "+91 98765 43210", "line1": "12 MG Road", "city": "Hyderabad", "state": "TG", "zip": "500001", "country": "India"}


def make(w, user=None, **extra):
    resp = w.as_user(user or w.me).post("/api/v1/addresses/", json={**BODY, **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_a_partial_edit_changes_only_what_is_sent_and_returns_the_address(world):
    w = world
    a = make(w, line2="Flat 2")
    done = w.as_user(w.me).patch(f"/api/v1/addresses/{a['id']}", json={"city": "Secunderabad", "line2": None})
    assert done.status_code == 200
    body = done.json()
    assert body["city"] == "Secunderabad" and body["line2"] is None and body["line1"] == "12 MG Road" and body["id"] == a["id"] and set(body) == set(a)
    assert w.as_user(w.me).patch(f"/api/v1/addresses/{a['id']}", json={}).status_code == 422                       # nothing to change
    assert w.as_user(w.me).patch(f"/api/v1/addresses/{a['id']}", json={"city": None}).status_code == 422          # a required field is not clearable
    assert w.as_user(w.me).patch(f"/api/v1/addresses/{a['id']}", json={"phone": "123"}).status_code == 422        # same limits as create
    assert w.as_user(w.me).patch(f"/api/v1/addresses/{a['id']}", json={"unknown": 1}).status_code == 422


def test_making_an_address_the_default_unsets_the_previous_one(world):
    w = world
    first, second = make(w, is_default=True), make(w)
    assert w.as_user(w.me).patch(f"/api/v1/addresses/{second['id']}", json={"is_default": True}).json()["is_default"] is True
    listed = {a["id"]: a["is_default"] for a in w.as_user(w.me).get("/api/v1/addresses/").json()["items"]}
    assert listed == {first["id"]: False, second["id"]: True}


def test_deleting_the_default_promotes_the_most_recently_updated_remaining_address(world):
    w = world
    default, older, newer = make(w, is_default=True), make(w, label="Old"), make(w, label="New")
    row = w.db.get(UserAddress, __import__("uuid").UUID(older["id"]))
    row.updated_at = datetime.utcnow() - timedelta(days=5)
    w.db.commit()

    done = w.as_user(w.me).delete(f"/api/v1/addresses/{default['id']}")
    assert done.status_code == 200 and done.json() == {"id": default["id"], "deleted": True, "new_default_id": newer["id"]}
    items = w.as_user(w.me).get("/api/v1/addresses/").json()["items"]
    assert [a["id"] for a in items] == [newer["id"], older["id"]] and [a["is_default"] for a in items] == [True, False]
    assert w.as_user(w.me).delete(f"/api/v1/addresses/{default['id']}").status_code == 404                        # already gone


def test_deleting_a_non_default_or_the_last_address_changes_no_default(world):
    w = world
    default, other = make(w, is_default=True), make(w)
    gone = w.as_user(w.me).delete(f"/api/v1/addresses/{other['id']}").json()
    assert gone["new_default_id"] is None and [a["id"] for a in w.as_user(w.me).get("/api/v1/addresses/").json()["items"]] == [default["id"]]
    last = w.as_user(w.me).delete(f"/api/v1/addresses/{default['id']}").json()
    assert last["new_default_id"] is None and w.as_user(w.me).get("/api/v1/addresses/").json()["items"] == []


def test_nobody_can_touch_another_users_address(world):
    w = world
    mine = make(w)
    assert w.as_user(w.other).patch(f"/api/v1/addresses/{mine['id']}", json={"city": "X"}).status_code == 404
    assert w.as_user(w.other).delete(f"/api/v1/addresses/{mine['id']}").status_code == 404
    assert w.as_user(w.me).get("/api/v1/addresses/").json()["items"][0]["city"] == "Hyderabad"
