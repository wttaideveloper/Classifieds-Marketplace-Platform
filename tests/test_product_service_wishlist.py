"""Product and Service wishlists: save / unsave, "My wishlist", and `is_wishlisted` on the list, detail and search responses."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.sqlite.base import SQLiteTypeCompiler
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints import product as product_routes
from app.api.v1.endpoints import search as search_routes
from app.api.v1.endpoints import service as service_routes
from app.core.catalog_access import get_optional_catalog_user
from app.core.dependencies import get_current_user, get_optional_current_user
from app.db.database import Base, get_db
from app.models.enterprise_model import Enterprise
from app.models.location_model import EnterpriseLocation
from app.models.product_model import Product, ProductReview, ProductWishlistItem
from app.models.service_model import Service, ServiceReview, ServiceWishlistItem

ME = {"id": str(uuid4()), "email": "me@example.com", "role": "customer"}
OTHER = {"id": str(uuid4()), "email": "you@example.com", "role": "customer"}
KINDS = ["product", "service"]


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(SQLiteTypeCompiler, "visit_JSONB", lambda *a, **kw: "JSON", raising=False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        Enterprise.__table__, EnterpriseLocation.__table__, Product.__table__, ProductReview.__table__, ProductWishlistItem.__table__,
        Service.__table__, ServiceReview.__table__, ServiceWishlistItem.__table__,
    ])
    sessions = sessionmaker(bind=engine)
    enterprise_id = uuid4()
    ids = {"product": [uuid4(), uuid4()], "service": [uuid4(), uuid4()]}
    with sessions() as db:
        db.add(Enterprise(id=enterprise_id, tenant_id=uuid4(), business_short_name="Acme", business_legal_name="Acme Ltd", business_email="a@a.com"))
        db.add(Product(id=ids["product"][0], enterprise_id=enterprise_id, product_name="Yoga Mat", product_category="Fitness", product_price=49.99,
                       product_images="https://cdn.example.com/mat.jpg,https://cdn.example.com/mat2.jpg", currency="USD", status="active"))
        db.add(Product(id=ids["product"][1], enterprise_id=enterprise_id, product_name="Band", product_category="Fitness", product_price=100, status="active"))
        db.add(Service(id=ids["service"][0], enterprise_id=enterprise_id, service_name="Massage", service_category="Wellness", duration=60,
                       service_price=49.99, banner_image="https://cdn.example.com/massage.jpg", currency="USD", status="active"))
        db.add(Service(id=ids["service"][1], enterprise_id=enterprise_id, service_name="Coaching", service_category="Wellness", duration=30,
                       service_price=100, status="active"))
        db.commit()

    app = FastAPI()
    app.include_router(product_routes.router, prefix="/api/v1/products")
    app.include_router(service_routes.router, prefix="/api/v1/services")
    app.include_router(search_routes.router, prefix="/api/v1/search")

    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database

    def sign_in(user):
        for dependency in (get_current_user, get_optional_current_user, get_optional_catalog_user):
            app.dependency_overrides.pop(dependency, None)
        if user is not None:
            for dependency in (get_current_user, get_optional_current_user, get_optional_catalog_user):
                app.dependency_overrides[dependency] = lambda: user

    with TestClient(app) as client:
        sign_in(ME)
        yield sessions, client, ids, sign_in
    engine.dispose()


def _base(kind):
    return f"/api/v1/{kind}s"


@pytest.mark.parametrize("kind", KINDS)
def test_saving_returns_the_card_and_saving_again_adds_nothing(env, kind):
    sessions, client, ids, _ = env
    item_id = ids[kind][0]

    first = client.post(f"{_base(kind)}/{item_id}/wishlist")
    again = client.post(f"{_base(kind)}/{item_id}/wishlist")

    assert first.status_code == 201, first.text
    assert again.status_code == 200 and again.json() == first.json()
    body = first.json()
    assert set(body) == {"id", f"{kind}_id", "title", "primary_image", "price", "currency", "average_rating", "reviews_count",
                         "added_at", "enterprise_name", "status"}
    assert body[f"{kind}_id"] == str(item_id) and body["title"] == {"product": "Yoga Mat", "service": "Massage"}[kind]
    assert body["primary_image"].endswith({"product": "mat.jpg", "service": "massage.jpg"}[kind])
    assert body["price"] == "49.99" and body["currency"] == "USD" and body["enterprise_name"] == "Acme" and body["status"] == "active"
    assert body["average_rating"] is None and body["reviews_count"] == 0 and body["added_at"].endswith("Z")
    with sessions() as db:
        assert db.query({"product": ProductWishlistItem, "service": ServiceWishlistItem}[kind]).count() == 1


@pytest.mark.parametrize("kind", KINDS)
def test_my_wishlist_is_newest_first_and_only_mine(env, kind):
    sessions, client, ids, sign_in = env
    for item_id in ids[kind]:
        client.post(f"{_base(kind)}/{item_id}/wishlist")
    model = {"product": ProductWishlistItem, "service": ServiceWishlistItem}[kind]
    with sessions() as db:          # make the order unmistakable
        db.query(model).filter(getattr(model, f"{kind}_id") == ids[kind][0]).update({"created_at": datetime.utcnow() - timedelta(days=1)})
        db.commit()

    mine = client.get(f"{_base(kind)}/my/wishlist")

    assert mine.status_code == 200, mine.text
    assert [i[f"{kind}_id"] for i in mine.json()] == [str(ids[kind][1]), str(ids[kind][0])]
    assert mine.json()[0]["price"] == "100.00" and mine.json()[0]["primary_image"] is None
    sign_in(OTHER)
    assert client.get(f"{_base(kind)}/my/wishlist").json() == []


@pytest.mark.parametrize("kind", KINDS)
def test_removing_is_always_a_success(env, kind):
    _, client, ids, _ = env
    url = f"{_base(kind)}/{ids[kind][0]}/wishlist"
    client.post(url)

    first = client.delete(url)
    again = client.delete(url)

    assert first.status_code == 200 and first.json() == {"ok": True, "is_wishlisted": False} and again.status_code == 200
    assert client.delete(f"{_base(kind)}/{uuid4()}/wishlist").status_code == 200
    assert client.get(f"{_base(kind)}/my/wishlist").json() == []


@pytest.mark.parametrize("kind", KINDS)
def test_a_deleted_or_unknown_item_cannot_be_saved_and_drops_out_of_the_list(env, kind):
    sessions, client, ids, _ = env
    client.post(f"{_base(kind)}/{ids[kind][0]}/wishlist")
    client.post(f"{_base(kind)}/{ids[kind][1]}/wishlist")
    model = {"product": Product, "service": Service}[kind]
    with sessions() as db:
        db.query(model).filter(model.id == ids[kind][0]).update({"is_deleted": True})
        db.query(model).filter(model.id == ids[kind][1]).update({"status": "inactive"})
        db.commit()

    listed = client.get(f"{_base(kind)}/my/wishlist").json()

    assert [(i[f"{kind}_id"], i["status"]) for i in listed] == [(str(ids[kind][1]), "inactive")]
    assert client.post(f"{_base(kind)}/{ids[kind][0]}/wishlist").status_code == 404
    assert client.post(f"{_base(kind)}/{uuid4()}/wishlist").status_code == 404


@pytest.mark.parametrize("kind", KINDS)
def test_wishlist_needs_a_login(env, kind):
    _, client, ids, sign_in = env
    sign_in(None)

    assert client.get(f"{_base(kind)}/my/wishlist").status_code == 401
    assert client.post(f"{_base(kind)}/{ids[kind][0]}/wishlist").status_code == 401
    assert client.delete(f"{_base(kind)}/{ids[kind][0]}/wishlist").status_code == 401


@pytest.mark.parametrize("kind", KINDS)
def test_is_wishlisted_on_list_detail_and_search(env, kind):
    _, client, ids, sign_in = env
    saved, unsaved = str(ids[kind][0]), str(ids[kind][1])
    client.post(f"{_base(kind)}/{saved}/wishlist")

    def flags():
        out = []
        for url in (f"{_base(kind)}/", f"/api/v1/search/{kind}s"):
            response = client.get(url)
            assert response.status_code == 200, response.text
            out.append({i["id"]: i["is_wishlisted"] for i in response.json()["items"]})
        out.append({item: client.get(f"{_base(kind)}/{item}").json()["is_wishlisted"] for item in (saved, unsaved)})
        return out

    assert flags() == [{saved: True, unsaved: False}] * 3
    for viewer in (OTHER, None):
        sign_in(viewer)
        assert flags() == [{saved: False, unsaved: False}] * 3
