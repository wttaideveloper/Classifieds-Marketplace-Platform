"""Individual physician onboarding: country rules, the application and its review, the one-person Enterprise made on approval, and the free consultations."""
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest

from app.api.v1.endpoints import physician as physician_endpoints
from app.core.config import settings
from app.models.commerce_config_model import PlatformSetting
from app.models.enterprise_model import Enterprise
from app.models.onboarding_form_model import OnboardingForm, OnboardingFormAudit, OnboardingFormField, OnboardingFormSection, OnboardingFormVersion
from app.models.physician_model import PhysicianApplication, PhysicianApplicationEvent, PhysicianCountryRule, ProviderConsent, ProviderNotificationAttempt, ProviderProfession, ProviderVerificationCharge, ProviderVerificationCheck
from tests.test_service_bookings import API as BOOKINGS, book, person, w  # noqa: F401

P = "/api/v1/physicians"
FUTURE = (date.today() + timedelta(days=400)).isoformat()


@pytest.fixture
def ph(w, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "PROVIDER_ALLOW_PUBLIC_DOCUMENT_URLS", True)
    monkeypatch.setattr(settings, "PROVIDER_APPROVAL_REQUIRES_VERIFICATION", False)
    for model in (OnboardingForm, OnboardingFormSection, OnboardingFormField, OnboardingFormVersion, OnboardingFormAudit,
                  PhysicianCountryRule, PhysicianApplication, PhysicianApplicationEvent, PlatformSetting, ProviderProfession, ProviderConsent, ProviderVerificationCheck, ProviderVerificationCharge, ProviderNotificationAttempt):
        model.__table__.create(bind=w.db.get_bind(), checkfirst=True)
    w.client.app.include_router(physician_endpoints.router, prefix=P)
    w.rule = {"country_name": "India", "authority_label": "State Medical Council", "number_label": "Registration number", "number_pattern": r"[A-Z]{2}-\d{4,6}",
              "requires_expiry": True, "requires_license_document": True, "requires_identity_document": False,
              "extra_fields": [{"key": "state_council", "label": "State council", "required": True}]}
    assert w.as_user(w.people.root).put(f"{P}/countries/in", json=w.rule).status_code == 200
    return w


def form(**extra):
    return {"country": "IN", "full_name": "Dr Meera Rao", "email": "meera@example.test", "phone": "+91 9000000000", "specialty": "Cardiology",
            "qualification": "MD", "years_experience": 12, "registration_authority": "Karnataka Medical Council", "registration_number": "KA-12345",
            "registration_expires_on": FUTURE, "license_document_url": "/api/v1/uploads/documents/licence.pdf", "extra": {"state_council": "Karnataka"}, **extra}


def new_user(name="Meera Rao"):
    return person(name, "customer")


def submitted(ph, user=None, **extra):
    user = user or new_user()
    assert ph.as_user(user).put(f"{P}/applications/me", json=form(**extra)).status_code == 200
    resp = ph.as_user(user).post(f"{P}/applications/me/submit")
    assert resp.status_code == 200, resp.text
    return user, resp.json()


# ---------------------------------------------------------------- country rules

def test_only_a_super_admin_manages_country_rules_and_a_bad_pattern_is_refused(ph):
    assert ph.as_user(ph.people.admin).put(f"{P}/countries/GB", json=ph.rule).status_code == 403
    assert ph.as_user(ph.people.root).put(f"{P}/countries/GB", json={**ph.rule, "number_pattern": "[unclosed"}).status_code == 422
    assert ph.as_user(ph.people.root).put(f"{P}/countries/GBR", json=ph.rule).status_code == 422
    listed = ph.as_user(new_user()).get(f"{P}/countries").json()
    assert [c["country"] for c in listed] == ["IN"] and listed[0]["extra_fields"][0]["key"] == "state_council"
    assert ph.as_user(new_user()).get(f"{P}/countries", params={"include_inactive": True}).status_code == 403


def test_a_country_without_a_rule_is_not_open(ph):
    resp = ph.as_user(new_user()).put(f"{P}/applications/me", json={"country": "FR"})
    assert resp.status_code == 422 and resp.json()["detail"]["code"] == "COUNTRY_NOT_SUPPORTED"


# ---------------------------------------------------------------- the application

def test_a_draft_saves_part_way_and_says_what_is_missing(ph):
    user = new_user()
    saved = ph.as_user(user).put(f"{P}/applications/me", json={"country": "in", "specialty": "Cardiology"}).json()
    assert saved["status"] == "draft" and saved["country"] == "IN" and saved["can_edit"] and not saved["can_submit"]
    assert saved["email"] == user["email"]                                                    # pre-filled from the account
    fields = {m["field"] for m in saved["missing"]}
    assert {"registration_number", "license_document_url", "registration_expires_on", "extra.state_council"} <= fields
    refused = ph.as_user(user).post(f"{P}/applications/me/submit")
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "APPLICATION_INCOMPLETE" and refused.json()["detail"]["errors"]


def test_country_rules_are_enforced_on_submit(ph):
    user = new_user()
    for bad, field in ((dict(registration_number="12345"), "registration_number"),                          # not the country's format
                       (dict(registration_expires_on=(date.today() - timedelta(days=1)).isoformat()), "registration_expires_on"),   # already expired
                       (dict(registration_expires_on=None), "registration_expires_on"),                       # this country requires an expiry
                       (dict(license_document_url=None), "license_document_url"),
                       (dict(extra={}), "extra.state_council")):
        ph.as_user(user).put(f"{P}/applications/me", json=form())                                           # a good draft first
        ph.as_user(user).put(f"{P}/applications/me", json=bad)
        resp = ph.as_user(user).post(f"{P}/applications/me/submit")
        assert resp.status_code == 422, bad
        assert field in {e["field"] for e in resp.json()["detail"]["errors"]}, bad


def test_documents_must_be_platform_uploads_and_extras_must_be_asked_for(ph):
    user = new_user()
    resp = ph.as_user(user).put(f"{P}/applications/me", json=form(license_document_url="https://elsewhere.example/x.pdf"))
    assert resp.status_code == 422 and resp.json()["detail"]["code"] == "DOCUMENT_NOT_UPLOADED"
    resp = ph.as_user(user).put(f"{P}/applications/me", json=form(extra={"favourite_colour": "blue"}))
    assert resp.status_code == 422 and resp.json()["detail"]["code"] == "UNKNOWN_EXTRA_FIELD"
    assert ph.as_user(ph.people.root).put(f"{P}/applications/me", json=form()).status_code == 403          # a Super Admin does not apply


def test_a_submitted_application_is_locked_and_the_licence_cannot_be_used_twice(ph):
    user, app = submitted(ph)
    assert app["status"] == "submitted" and not app["can_edit"] and app["submitted_at"]
    assert ph.as_user(user).put(f"{P}/applications/me", json={"bio": "x"}).status_code == 409
    other = new_user("Someone Else")
    clash = ph.as_user(other).put(f"{P}/applications/me", json=form(registration_number="ka 12345", email="else@example.test"))     # the same number, spelled differently
    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "LICENSE_ALREADY_REGISTERED"


# ---------------------------------------------------------------- review

def test_only_a_super_admin_reviews(ph):
    user, app = submitted(ph)
    for who in (user, ph.people.admin, ph.people.coach):
        assert ph.as_user(who).get(f"{P}/applications").status_code == 403
        assert ph.as_user(who).get(f"{P}/applications/{app['id']}").status_code == 403
        assert ph.as_user(who).post(f"{P}/applications/{app['id']}/approve").status_code == 403
    queue = ph.as_user(ph.people.root).get(f"{P}/applications", params={"status": "submitted", "q": "meera"}).json()
    assert queue["total"] == 1 and queue["items"][0]["registration_number"] == "KA-12345"


def test_a_draft_is_not_in_the_review_queue(ph):
    ph.as_user(new_user()).put(f"{P}/applications/me", json={"country": "IN"})
    assert ph.as_user(ph.people.root).get(f"{P}/applications").json()["total"] == 0


def test_approval_creates_a_one_person_enterprise_and_the_physicians_tenant(ph):
    from app.core.auth_context import resolve_auth_tenant_id_with_db

    user, app = submitted(ph)
    assert resolve_auth_tenant_id_with_db(ph.db, user) is None                                              # nothing before approval
    done = ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/approve", json={"note": "Verified with the council"})
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["status"] == "approved" and body["enterprise_id"] and body["review_note"] == "Verified with the council"
    ent = ph.db.get(Enterprise, UUID(body["enterprise_id"]))
    assert ent.business_category == "individual_practitioner" and ent.status == "active" and ent.business_email == "meera@example.test" and ent.tenant_id
    assert resolve_auth_tenant_id_with_db(ph.db, user) == str(ent.tenant_id)                                # their session now resolves to their own business
    assert [e["action"] for e in body["history"]] == ["created", "saved", "submitted", "approved"]
    assert ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/approve").status_code == 409     # not twice


def test_changes_requested_then_resubmitted(ph):
    user, app = submitted(ph)
    assert ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/request-changes", json={}).status_code == 422       # a reason is required
    sent_back = ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/request-changes", json={"reason": "Certificate is unreadable"}).json()
    assert sent_back["status"] == "changes_requested"
    mine = ph.as_user(user).get(f"{P}/applications/me").json()
    assert mine["review_note"] == "Certificate is unreadable" and mine["can_edit"]
    assert ph.as_user(user).put(f"{P}/applications/me", json={"license_document_url": "/api/v1/uploads/documents/clear.pdf"}).status_code == 200
    assert ph.as_user(user).post(f"{P}/applications/me/submit").json()["status"] == "submitted"


def test_rejection_needs_a_reason_and_lets_the_physician_start_again(ph):
    user, app = submitted(ph)
    assert ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/reject", json={"reason": "x"}).status_code == 422
    rejected = ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/reject", json={"reason": "Registration not found"}).json()
    assert rejected["status"] == "rejected"
    again = ph.as_user(user).put(f"{P}/applications/me", json=form())                                       # the same licence is free again
    assert again.status_code == 200 and again.json()["id"] != app["id"] and again.json()["status"] == "draft"


def test_a_licence_that_expired_while_waiting_cannot_be_approved(ph):
    user, app = submitted(ph)
    row = ph.db.get(PhysicianApplication, UUID(app["id"]))
    row.registration_expires_on = date.today() - timedelta(days=1)
    ph.db.commit()
    resp = ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/approve")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "APPLICATION_NO_LONGER_VALID"
    assert ph.db.query(Enterprise).filter_by(business_category="individual_practitioner").count() == 0


def test_a_business_email_already_in_use_blocks_approval_without_creating_anything(ph):
    user, app = submitted(ph, email="s@example.test")                                                       # the fixture's existing enterprise
    resp = ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/approve")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "BUSINESS_EMAIL_IN_USE"
    assert ph.db.get(PhysicianApplication, UUID(app["id"])).status == "submitted"


def test_suspend_stops_new_bookings_and_reinstate_restores_them(ph):
    user, app = submitted(ph)
    approved = ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/approve").json()
    ent = ph.db.get(Enterprise, UUID(approved["enterprise_id"]))
    service = ph.make_service(name="Consultation", price=500, provider=False, enterprise=ent, tenant_id=ent.tenant_id, is_consultation=True)
    assert ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/suspend", json={"reason": "Under investigation"}).json()["status"] == "suspended"
    ph.db.refresh(ent)
    assert ent.status == "inactive"
    blocked = book(ph, ph.people.priya, service)
    assert blocked.status_code in (409, 422), blocked.text
    assert ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/reinstate").json()["status"] == "approved"
    ph.db.refresh(ent)
    assert ent.status == "active"
    assert book(ph, ph.people.priya, service).status_code == 201


# ---------------------------------------------------------------- free consultations

@pytest.fixture
def doctor(ph):
    user, app = submitted(ph)
    approved = ph.as_user(ph.people.root).post(f"{P}/applications/{app['id']}/approve").json()
    ent = ph.db.get(Enterprise, UUID(approved["enterprise_id"]))
    ph.consult = ph.make_service(name="Consultation", price=500, provider=False, enterprise=ent, tenant_id=ent.tenant_id, is_consultation=True)
    ph.checkup = ph.make_service(name="Lab review", price=300, provider=False, enterprise=ent, tenant_id=ent.tenant_id)           # not a consultation
    ph.doctor_ent = ent
    return ph


def test_the_allowance_is_a_platform_setting_a_super_admin_changes(doctor):
    assert doctor.as_user(new_user()).get(f"{P}/consultation-policy").json() == {"free_consultations": 1}      # provisional default
    assert doctor.as_user(doctor.people.admin).put(f"{P}/consultation-policy", json={"free_consultations": 2}).status_code == 403
    assert doctor.as_user(doctor.people.root).put(f"{P}/consultation-policy", json={"free_consultations": 3}).status_code == 422       # the brief says 1-2
    assert doctor.as_user(doctor.people.root).put(f"{P}/consultation-policy", json={"free_consultations": 2}).json() == {"free_consultations": 2}
    assert doctor.as_user(new_user()).get(f"{P}/consultation-policy").json() == {"free_consultations": 2}


def test_the_first_consultations_are_free_then_the_patient_pays(doctor):
    doctor.as_user(doctor.people.root).put(f"{P}/consultation-policy", json={"free_consultations": 2})
    priya = doctor.people.priya
    first, second, third = (book(doctor, priya, doctor.consult, hour=h) for h in (9, 10, 11))
    for resp, number in ((first, 1), (second, 2)):
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["amount"] == 0 and body["payment_status"] == "not_required" and body["status"] == "confirmed"
        assert body["free_consultation"] is True and body["free_consultation_number"] == number
    paid = third.json()
    assert third.status_code == 201 and paid["amount"] == 500 and paid["payment_status"] == "unpaid" and paid["free_consultation"] is False


def test_the_allowance_is_per_patient_and_per_physician(doctor):
    priya, ravi = doctor.people.priya, doctor.people.ravi
    assert book(doctor, priya, doctor.consult, hour=9).json()["free_consultation"] is True
    assert book(doctor, priya, doctor.consult, hour=10).json()["amount"] == 500                         # Priya's one free is used
    assert book(doctor, ravi, doctor.consult, hour=11).json()["free_consultation"] is True               # Ravi has his own
    other = doctor.make_service(name="Elsewhere", price=500, provider=False, is_consultation=True)      # the fixture's own (non-physician) business
    assert book(doctor, ravi, other, hour=9).json()["amount"] == 500                                     # a consultation flag alone is not enough: only an individual physician's


def test_only_consultations_are_free(doctor):
    resp = book(doctor, doctor.people.priya, doctor.checkup)
    assert resp.json()["amount"] == 300 and resp.json()["free_consultation"] is False


def test_cancelling_gives_the_free_consultation_back(doctor):
    priya = doctor.people.priya
    first = book(doctor, priya, doctor.consult, hour=9).json()
    assert book(doctor, priya, doctor.consult, hour=10).json()["amount"] == 500
    assert doctor.as_user(priya).post(f"{BOOKINGS}/{first['id']}/cancel", json={}).json()["status"] == "cancelled"
    assert book(doctor, priya, doctor.consult, hour=11).json()["free_consultation"] is True


def test_a_free_allowance_of_zero_turns_it_off(doctor):
    doctor.as_user(doctor.people.root).put(f"{P}/consultation-policy", json={"free_consultations": 0})
    assert book(doctor, doctor.people.priya, doctor.consult).json()["amount"] == 500


def test_the_allowance_endpoint_tells_the_app_what_the_next_booking_costs(doctor):
    priya = doctor.people.priya
    before = doctor.as_user(priya).get(f"{P}/consultation-allowance", params={"service_id": str(doctor.consult.id)}).json()
    assert before["applies"] and before["next_is_free"] and before["remaining"] == 1 and before["price"] == 500 and before["price_to_pay"] == 0
    book(doctor, priya, doctor.consult)
    after = doctor.as_user(priya).get(f"{P}/consultation-allowance", params={"service_id": str(doctor.consult.id)}).json()
    assert after["used"] == 1 and after["remaining"] == 0 and not after["next_is_free"] and after["price_to_pay"] == 500
    plain = doctor.as_user(priya).get(f"{P}/consultation-allowance", params={"service_id": str(doctor.checkup.id)}).json()
    assert plain["applies"] is False and plain["price_to_pay"] == 300


def test_a_booking_made_for_a_customer_by_the_physician_counts_too(doctor):
    admin_like = {**person("Doctor", "admin", doctor.doctor_ent.tenant_id)}
    from app.services.service_booking_service import slots  # noqa: F401  (the slot helper lives with the booking tests)
    from tests.test_service_bookings import slot_start

    when = slot_start(doctor, doctor.consult, 9, 3)
    resp = doctor.as_user(admin_like).post(BOOKINGS, json={"service_id": str(doctor.consult.id), "starts_at": when, "customer_name": "Walk In", "customer_email": "walkin@example.test"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["free_consultation"] is True
    when2 = slot_start(doctor, doctor.consult, 10, 3)
    again = doctor.as_user(admin_like).post(BOOKINGS, json={"service_id": str(doctor.consult.id), "starts_at": when2, "customer_name": "Walk In", "customer_email": "WALKIN@example.test"})
    assert again.json()["amount"] == 500                                                                  # the same email, any case: the free one is used
