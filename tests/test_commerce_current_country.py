"""The buyer's current country on the session, and the countries dropdown."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import auth, commerce
from app.core.config import settings


def client():
    app = FastAPI()
    app.include_router(auth.router, prefix="/auth")
    app.include_router(commerce.router, prefix="/commerce")
    return TestClient(app)


def session(headers=None):
    body = client().get("/auth/session", headers=headers or {}).json()
    return body["data"]["current_country"], body["data"]["current_country_source"]


def test_the_session_says_where_the_buyer_is_now(monkeypatch):
    monkeypatch.setattr(settings, "GEO_COUNTRY_HEADER", "CF-IPCountry")
    assert session({"CF-IPCountry": "in", "X-Country-Code": "US"}) == ("IN", "ip")          # the CDN's answer beats what the app says
    assert session({"X-Country-Code": "US"}) == ("US", "client")
    assert session({"CF-IPCountry": "XX"}) == (None, None)

    monkeypatch.setattr(settings, "GEO_COUNTRY_HEADER", "")
    assert session({"CF-IPCountry": "IN"}) == (None, None)                                  # an unconfigured header is not trusted


def test_countries_are_two_letter_codes_with_names():
    items = client().get("/commerce/countries").json()["items"]
    codes = [c["code"] for c in items]
    assert {"IN", "US", "GB", "AE"} <= set(codes) and len(codes) == len(set(codes)) and all(len(c) == 2 for c in codes)
    assert [c["name"] for c in items] == sorted(c["name"] for c in items)
