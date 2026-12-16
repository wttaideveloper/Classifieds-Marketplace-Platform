"""Individual providers beyond physicians (coaches, dietitians ...), the identity / credential checks, and the public directory."""
from uuid import UUID

import pytest

from app.core.config import settings
from app.models.enterprise_model import Enterprise
from app.models.service_model import ServiceReview
from tests.test_physician_onboarding import P, form, new_user, ph, submitted  # noqa: F401
from tests.test_service_bookings import w  # noqa: F401


@pytest.fixture(autouse=True)
def reviews_table(ph, monkeypatch):
    # these cover professions and the directory; the certification a coach now needs is covered in tests/test_provider_identity.py
    monkeypatch.setattr(settings, "PROVIDER_CERTIFICATION_REQUIRED", False)
    ServiceReview.__table__.create(bind=ph.db.get_bind(), checkfirst=True)


def coach_form(**extra):
    base = form(profession="coach", specialty="Weight coaching", qualification="Certified coach", identity_document_url="/api/v1/uploads/documents/id.pdf", **extra)
    for key in ("registration_authority", "registration_number", "registration_expires_on", "license_document_url", "extra"):
        base.pop(key)
    return base


def approve(ph, application_id):
    return ph.as_user(ph.people.root).post(f"{P}/applications/{application_id}/approve", json={})


def directory_ph(ph):
    ph.client.app.dependency_overrides  # the directory is public: nothing to override
    return ph


# ---------------------------------------------------------------- professions

def test_professions_are_listed_and_only_a_super_admin_changes_them(ph):
    listed = {p["code"]: p for p in ph.as_user(new_user()).get(f"{P}/professions").json()}
    assert {"physician", "dietitian", "coach", "fitness_trainer", "nutritionist"} <= set(listed)
    assert listed["physician"]["requires_credentials"] is True and listed["coach"]["requires_credentials"] is False
    body = {"label": "Yoga teacher", "requires_credentials": False, "active": True}
    assert ph.as_user(ph.people.admin).put(f"{P}/professions/yoga_teacher", json=body).status_code == 403
    assert ph.as_user(ph.people.root).put(f"{P}/professions/Bad-Code", json=body).status_code == 422
    assert ph.as_user(ph.people.root).put(f"{P}/professions/yoga_teacher", json=body).json() == {**body, "code": "yoga_teacher", "custom": True}
    assert ph.as_user(ph.people.root).put(f"{P}/professions/nutritionist", json={"label": "Nutritionist", "requires_credentials": True, "active": False}).status_code == 200
    assert "nutritionist" not in {p["code"] for p in ph.as_user(new_user()).get(f"{P}/professions").json()}
    assert ph.as_user(new_user()).get(f"{P}/professions", params={"include_inactive": True}).status_code == 403


def test_a_coach_gives_an_identity_document_not_a_licence(ph):
    user = new_user("Carl Coach")
    assert ph.as_user(user).put(f"{P}/applications/me", json={**coach_form(), "identity_document_url": None}).status_code == 200
    refused = ph.as_user(user).post(f"{P}/applications/me/submit").json()["detail"]
    assert [e["field"] for e in refused["errors"]] == ["identity_document_url"]
    assert ph.as_user(user).put(f"{P}/applications/me", json={"identity_document_url": "/api/v1/uploads/documents/id.pdf"}).status_code == 200
    sent = ph.as_user(user).post(f"{P}/applications/me/submit")
    assert sent.status_code == 200 and sent.json()["profession"] == "coach" and sent.json()["profession_label"] == "Coach"
    done = approve(ph, sent.json()["id"]).json()
    assert done["status"] == "approved" and done["enterprise_id"]
    assert ph.db.get(Enterprise, UUID(done["enterprise_id"])).primary_contact_title == "Weight coaching"


def test_a_physician_still_needs_the_licence_and_an_unknown_profession_is_refused(ph):
    user = new_user()
    assert ph.as_user(user).put(f"{P}/applications/me", json=form(profession="astronaut")).json()["detail"]["code"] == "PROFESSION_NOT_SUPPORTED"
    assert ph.as_user(user).put(f"{P}/applications/me", json=form(registration_number=None, license_document_url=None, extra=None)).status_code == 200
    assert {"registration_number", "license_document_url"} <= {e["field"] for e in ph.as_user(user).post(f"{P}/applications/me/submit").json()["detail"]["errors"]}


# ---------------------------------------------------------------- KYC and credential checks

def test_verification_is_recorded_and_can_be_made_a_condition_of_approval(ph, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_APPROVAL_REQUIRES_VERIFICATION", True)
    user, application = submitted(ph, identity_document_url="/api/v1/uploads/documents/id.pdf")
    refused = approve(ph, application["id"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "VERIFICATION_REQUIRED"
    assert {e["field"] for e in refused.json()["detail"]["errors"]} == {"identity_verified", "credentials_verified"}
    assert ph.as_user(user).post(f"{P}/applications/{application['id']}/verify", json={"identity_verified": True}).status_code == 403
    half = ph.as_user(ph.people.root).post(f"{P}/applications/{application['id']}/verify", json={"identity_verified": True})
    assert half.status_code == 200 and half.json()["identity_verified"] is True and half.json()["credentials_verified"] is False
    assert [e["field"] for e in approve(ph, application["id"]).json()["detail"]["errors"]] == ["credentials_verified"]
    full = ph.as_user(ph.people.root).post(f"{P}/applications/{application['id']}/verify", json={"credentials_verified": True, "note": "Checked with the council site"})
    assert full.json()["credentials_verified"] is True and "verified" in [h["action"] for h in full.json()["history"]]
    assert approve(ph, application["id"]).json()["status"] == "approved"


def test_without_the_switch_approval_does_not_need_the_checks_but_verify_only_works_under_review(ph):
    user, application = submitted(ph)
    assert approve(ph, application["id"]).status_code == 200
    assert ph.as_user(ph.people.root).post(f"{P}/applications/{application['id']}/verify", json={"identity_verified": True}).json()["detail"]["code"] == "NOT_UNDER_REVIEW"


# ---------------------------------------------------------------- the public directory

def approved_provider(ph, name, with_service=True, **extra):
    user, application = submitted(ph, new_user(name), full_name=name, email=f"{name.split()[0].lower()}@example.test", registration_number=f"KA-{abs(hash(name)) % 90000 + 10000}", **extra)
    done = approve(ph, application["id"]).json()
    enterprise = ph.db.get(Enterprise, UUID(done["enterprise_id"]))
    if with_service:
        ph.make_service(f"{name} consultation", price=500.0, provider=False, enterprise=enterprise, tenant_id=enterprise.tenant_id)
    return done


def test_the_directory_lists_only_approved_providers_with_services_and_shows_nothing_private(ph):
    meera = approved_provider(ph, "Meera Rao", bio="Cardiologist")
    approved_provider(ph, "Nina Nobody", with_service=False)
    submitted(ph, new_user("Pending Person"), registration_number="KA-77777")                       # still under review
    out = ph.client.get(f"{P}/directory")                                                          # no sign-in
    assert out.status_code == 200
    body = out.json()
    assert body["total"] == 1 and body["items"][0]["display_name"] == "Meera Rao" and body["items"][0]["enterprise_id"] == meera["enterprise_id"]
    card = body["items"][0]
    assert card["profession"] == "physician" and card["service_count"] == 1 and card["starting_prices"] == [{"currency": "INR", "amount": 500.0}] and card["average_rating"] is None
    for private in ("registration_number", "license_document_url", "identity_document_url", "email", "phone", "user_id", "review_note"):
        assert private not in card
    assert "KA-" not in out.text and "example.test" not in out.text


def test_the_directory_filters_and_a_suspended_provider_disappears(ph):
    meera = approved_provider(ph, "Meera Rao")
    coach_user = new_user("Carl Coach")
    assert ph.as_user(coach_user).put(f"{P}/applications/me", json=coach_form(full_name="Carl Coach", email="carl@example.test")).status_code == 200
    application = ph.as_user(coach_user).post(f"{P}/applications/me/submit").json()
    done = approve(ph, application["id"]).json()
    enterprise = ph.db.get(Enterprise, UUID(done["enterprise_id"]))
    ph.make_service("Coaching call", price=20.0, provider=False, enterprise=enterprise, tenant_id=enterprise.tenant_id, currency="USD")
    assert ph.client.get(f"{P}/directory").json()["total"] == 2
    coaches = ph.client.get(f"{P}/directory", params={"profession": "coach"}).json()
    assert [c["display_name"] for c in coaches["items"]] == ["Carl Coach"] and coaches["items"][0]["starting_prices"] == [{"currency": "USD", "amount": 20.0}]
    assert ph.client.get(f"{P}/directory", params={"q": "weight"}).json()["total"] == 1
    assert ph.client.get(f"{P}/directory", params={"country": "IN", "page_size": 1}).json()["total"] == 2
    suspended = ph.as_user(ph.people.root).post(f"{P}/applications/{meera['id']}/suspend", json={"reason": "Licence under query"})
    assert suspended.status_code == 200
    assert [c["display_name"] for c in ph.client.get(f"{P}/directory").json()["items"]] == ["Carl Coach"]
    assert ph.client.get(f"{P}/directory/{meera['enterprise_id']}").status_code == 404


def test_the_detail_lists_services_and_the_rating_counts_approved_reviews_only(ph):
    meera = approved_provider(ph, "Meera Rao")
    from app.models.service_model import Service

    service = ph.db.query(Service).filter(Service.enterprise_id == UUID(meera["enterprise_id"])).one()
    for rating, status in (("5", "approved"), ("3", "approved"), ("1", "pending")):
        ph.db.add(ServiceReview(service_id=service.id, user_id=__import__("uuid").uuid4(), rating=rating, moderation_status=status))
    ph.db.commit()
    detail = ph.client.get(f"{P}/directory/{meera['enterprise_id']}").json()
    assert detail["average_rating"] == 4.0 and detail["review_count"] == 2
    assert [(s["name"], s["price"], s["currency"], s["duration_minutes"]) for s in detail["services"]] == [("Meera Rao consultation", 500.0, "INR", 60)]
    assert ph.client.get(f"{P}/directory", params={"min_rating": 4.5}).json()["total"] == 0
    assert ph.client.get(f"{P}/directory", params={"min_rating": 4}).json()["total"] == 1
