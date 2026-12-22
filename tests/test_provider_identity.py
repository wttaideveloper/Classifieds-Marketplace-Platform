"""Individual onboarding: LinkedIn, personal ID by country (encrypted, masked, unique), certification for professions without a licence, private
documents with signed links and an access log, approval checks, the queue filter, notifications and expiry reminders, and the Stripe account request."""
from contextlib import contextmanager
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import pytest

from app.core.config import settings
from app.models.physician_model import PhysicianApplication, ProviderDocument, ProviderDocumentAccess
from app.services import kyc_crypto, payment_connections, provider_notifications
from app.services.payment_gateways.stripe_gateway import form as stripe_form
from tests.test_physician_onboarding import FUTURE, P, form, new_user, ph, w  # noqa: F401

PDF = b"%PDF-1.4 certificate"
PAN = "ABCDE1234F"


@pytest.fixture
def on(ph, monkeypatch, tmp_path):  # noqa: F811
    """The physician world as it now runs by default: private documents only, verification required."""
    for model in (ProviderDocument, ProviderDocumentAccess):
        model.__table__.create(bind=ph.db.get_bind(), checkfirst=True)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "PROVIDER_ALLOW_PUBLIC_DOCUMENT_URLS", False)
    monkeypatch.setattr(settings, "PROVIDER_APPROVAL_REQUIRES_VERIFICATION", True)
    ph.tmp = tmp_path
    return ph


def upload(on, user, kind, data=PDF, name="scan.pdf"):
    return on.as_user(user).post(f"{P}/documents", files={"file": (name, data, "application/pdf")}, data={"kind": kind})


def doc(on, user, kind):
    resp = upload(on, user, kind)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def save(on, user, **body):
    return on.as_user(user).put(f"{P}/applications/me", json=body)


def physician_form(on, user, **extra):
    data = form(**extra)
    data.pop("license_document_url")
    data["license_document_id"] = doc(on, user, "license")
    return data


def coach_form(on, user, **extra):
    return {"profession": "coach", "country": "IN", "full_name": "Asha Coach", "email": f"{uuid4().hex[:8]}@example.test", "phone": "9000000000",
            "specialty": "Life coaching", "qualification": "Diploma", "identity_document_id": doc(on, user, "identity"), **extra}


def certification(on, user, **extra):
    return {"certification_name": "Certified Coach", "issuing_organization": "Coaching Federation", "certification_issued_on": "2024-01-10",
            "certificate_document_id": doc(on, user, "certificate"), **extra}


def submit(on, user):
    return on.as_user(user).post(f"{P}/applications/me/submit")


def approve(on, application_id):
    return on.as_user(on.people.root).post(f"{P}/applications/{application_id}/approve")


def verify(on, application_id):
    return on.as_user(on.people.root).post(f"{P}/applications/{application_id}/verify", json={"identity_verified": True, "credentials_verified": True})


def submitted_physician(on, **extra):
    user = new_user()
    assert save(on, user, **physician_form(on, user, **extra)).status_code == 200
    resp = submit(on, user)
    assert resp.status_code == 200, resp.text
    return user, resp.json()


# ---------------------------------------------------------------- LinkedIn

def test_a_linkedin_address_is_optional_and_checked(on):
    user = new_user()
    assert save(on, user, linkedin_url="https://www.linkedin.com/in/meera-rao").json()["linkedin_url"] == "https://www.linkedin.com/in/meera-rao"
    for bad in ("https://example.com/in/x", "https://linkedin.com.evil.example/in/x", "linkedin.com/in/x", "https://www.linkedin.com/", "javascript:alert(1)"):
        assert save(on, user, linkedin_url=bad).status_code == 422, bad
    assert save(on, user, linkedin_url="").json()["linkedin_url"] is None


# ---------------------------------------------------------------- personal ID

def test_the_id_types_depend_on_the_country_and_a_super_admin_can_change_them(on):
    def codes(country):
        return [t["code"] for t in on.as_user(new_user()).get(f"{P}/id-types", params={"country": country}).json()["id_types"]]

    assert codes("in") == ["pan", "passport", "driving_licence"] and codes("US")[:2] == ["ssn", "ein"] and codes("FR") == ["passport", "national_id"]

    custom = [{"code": "voter_id", "label": "Voter ID", "pattern": "[A-Z]{3}[0-9]{7}"}]
    assert on.as_user(on.people.root).put(f"{P}/countries/IN", json={**on.rule, "requires_personal_id": True, "id_types": custom}).status_code == 200
    assert codes("IN") == ["voter_id"] and on.as_user(new_user()).get(f"{P}/id-types", params={"country": "IN"}).json()["required"] is True
    on.as_user(on.people.root).put(f"{P}/countries/IN", json=on.rule)                    # an older form that does not send the new fields
    assert codes("IN") == ["voter_id"]
    assert on.as_user(on.people.root).put(f"{P}/countries/IN", json={**on.rule, "id_types": [{"code": "x1", "label": "X", "pattern": "["}]}).status_code == 422


def test_an_id_number_is_checked_encrypted_and_only_ever_shown_masked(on):
    user = new_user()
    save(on, user, country="IN")
    assert save(on, user, personal_id_type="ssn", personal_id_number="123456789").json()["detail"]["code"] == "INVALID_ID_TYPE"
    assert save(on, user, personal_id_type="pan", personal_id_number="12345").json()["detail"]["code"] == "INVALID_ID_NUMBER"

    resp = save(on, user, personal_id_type="pan", personal_id_number="abcde 1234f")
    assert resp.status_code == 200, resp.text
    assert resp.json()["personal_id_number_masked"] == "XXXXXX234F" and PAN not in resp.text
    row = on.db.query(PhysicianApplication).filter(PhysicianApplication.id == UUID(resp.json()["id"])).one()
    assert PAN not in row.personal_id_number_enc and row.personal_id_hash and PAN not in row.personal_id_hash
    assert kyc_crypto.decrypt_text(row.personal_id_number_enc, f"personal-id:{row.id}") == PAN


def test_one_id_number_serves_one_live_application(on):
    first, second = new_user(), new_user("Other Person")
    save(on, first, country="IN", personal_id_type="pan", personal_id_number=PAN)
    save(on, second, country="IN")

    clash = save(on, second, personal_id_type="pan", personal_id_number=PAN.lower())

    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "ID_ALREADY_REGISTERED"
    assert on.as_user(second).get(f"{P}/applications/me").json()["personal_id_number_masked"] is None


def test_an_id_belongs_to_its_country(on):
    user = new_user()
    on.as_user(on.people.root).put(f"{P}/countries/US", json={**on.rule, "country_name": "United States"})
    save(on, user, country="IN", personal_id_type="pan", personal_id_number=PAN)

    changed = save(on, user, country="US").json()

    assert changed["personal_id_type"] is None and changed["personal_id_number_masked"] is None


def test_a_country_can_require_a_personal_id(on):
    on.as_user(on.people.root).put(f"{P}/countries/IN", json={**on.rule, "requires_personal_id": True})
    user = new_user()
    save(on, user, **physician_form(on, user))

    missing = {e["field"] for e in submit(on, user).json()["detail"]["errors"]}
    assert {"personal_id_type", "personal_id_number"} <= missing

    save(on, user, personal_id_type="pan", personal_id_number=PAN)
    assert [e["field"] for e in submit(on, user).json()["detail"]["errors"]] == ["personal_id_document_id"]
    save(on, user, personal_id_document_id=doc(on, user, "personal_id"))
    assert submit(on, user).status_code == 200


def test_production_refuses_to_store_identity_data_without_a_key(on, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "KYC_ENCRYPTION_KEY", "")
    user = new_user()
    save(on, user, country="IN")

    resp = save(on, user, personal_id_type="pan", personal_id_number=PAN)

    assert resp.status_code == 503 and resp.json()["detail"]["code"] == "ENCRYPTION_NOT_CONFIGURED"


# ---------------------------------------------------------------- certification

def test_a_coach_cannot_complete_onboarding_with_identity_only(on):
    user = new_user("Asha Coach")
    assert save(on, user, **coach_form(on, user)).status_code == 200
    missing = {e["field"] for e in submit(on, user).json()["detail"]["errors"]}
    assert missing == {"certification_name", "issuing_organization", "certification_issued_on", "certificate_document_id"}

    save(on, user, **certification(on, user, certification_expires_on=(date.today() - timedelta(days=1)).isoformat()))
    assert [e["field"] for e in submit(on, user).json()["detail"]["errors"]] == ["certification_expires_on"]
    save(on, user, certification_expires_on=FUTURE)
    assert submit(on, user).status_code == 200


# ---------------------------------------------------------------- private documents

def test_public_and_outside_addresses_are_refused(on):
    user = new_user()
    assert save(on, user, license_document_url="https://elsewhere.example/x.pdf").json()["detail"]["code"] == "DOCUMENT_NOT_UPLOADED"
    assert save(on, user, license_document_url="/api/v1/uploads/documents/licence.pdf").json()["detail"]["code"] == "DOCUMENT_UPLOAD_REQUIRED"


def test_a_document_is_stored_encrypted_and_read_only_through_a_signed_link(on):
    user, stranger = new_user(), new_user("Stranger")
    document = doc(on, user, "license")
    stored = on.tmp / "private" / "provider_documents" / UUID(document).hex
    assert stored.is_file() and PDF not in stored.read_bytes() and not (on.tmp / "generic").exists()

    link = on.as_user(user).get(f"{P}/documents/{document}/link").json()
    opened = on.client.get(link["url"])
    assert opened.status_code == 200 and opened.content == PDF
    assert opened.headers["cache-control"] == "private, no-store" and opened.headers["content-disposition"].startswith("inline")
    download = on.as_user(on.people.root).get(f"{P}/documents/{document}/link", params={"download": True}).json()
    assert on.client.get(download["url"]).headers["content-disposition"].startswith("attachment")

    assert on.as_user(stranger).get(f"{P}/documents/{document}/link").status_code == 404
    query = parse_qs(urlparse(link["url"]).query)
    forged = link["url"].replace(query["signature"][0], "0" * 64)
    assert on.client.get(forged).status_code == 404
    assert on.client.get(link["url"].replace(query["expires"][0], str(int(query["expires"][0]) + 3600))).status_code == 404

    log = on.as_user(on.people.root).get(f"{P}/documents/{document}/access-log").json()
    assert [e["action"] for e in log] == ["uploaded", "link_issued", "viewed", "link_issued", "downloaded"]
    assert on.as_user(user).get(f"{P}/documents/{document}/access-log").status_code == 403


def test_a_link_stops_working_when_it_expires(on, monkeypatch):
    user = new_user()
    document = doc(on, user, "license")
    monkeypatch.setattr(settings, "PROVIDER_DOCUMENT_URL_SECONDS", -1)

    assert on.client.get(on.as_user(user).get(f"{P}/documents/{document}/link").json()["url"]).status_code == 404


def test_only_your_own_document_of_the_right_kind_can_be_attached(on):
    user, stranger = new_user(), new_user("Stranger")
    theirs, mine = doc(on, stranger, "license"), doc(on, user, "identity")

    for wrong in (theirs, mine, str(uuid4())):
        assert save(on, user, license_document_id=wrong).json()["detail"]["code"] == "DOCUMENT_NOT_FOUND"


def test_only_real_pdfs_and_images_of_a_sensible_size_are_stored(on, monkeypatch):
    user = new_user()
    assert upload(on, user, "license", b"<html>not a pdf</html>").json()["detail"]["code"] == "UNSUPPORTED_DOCUMENT_TYPE"
    assert upload(on, user, "selfie").json()["detail"]["code"] == "INVALID_DOCUMENT_KIND"
    monkeypatch.setattr(settings, "PROVIDER_DOCUMENT_MAX_MB", 0)
    assert upload(on, user, "license").status_code == 413


# ---------------------------------------------------------------- approval safeguards and the queue

def test_nothing_is_approved_until_the_checks_are_recorded_and_a_change_clears_them(on):
    user, app = submitted_physician(on)
    assert approve(on, app["id"]).json()["detail"]["code"] == "VERIFICATION_REQUIRED"
    assert verify(on, app["id"]).json()["credentials_verified"] is True

    on.as_user(on.people.root).post(f"{P}/applications/{app['id']}/request-changes", json={"reason": "Certificate is unreadable"})
    changed = save(on, user, license_document_id=doc(on, user, "license")).json()
    assert changed["credentials_verified"] is False                               # the check was about the old certificate
    submit(on, user)

    assert approve(on, app["id"]).status_code == 409
    verify(on, app["id"])
    assert approve(on, app["id"]).status_code == 200


def test_the_queue_can_be_filtered_by_profession(on):
    submitted_physician(on)
    coach = new_user("Asha Coach")
    save(on, coach, **coach_form(on, coach), **certification(on, coach))
    assert submit(on, coach).status_code == 200

    def total(profession):
        return on.as_user(on.people.root).get(f"{P}/applications", params={"profession": profession}).json()["total"]

    assert (total("coach"), total("physician"), total("dietitian")) == (1, 1, 0)


# ---------------------------------------------------------------- notifications and reminders

@pytest.fixture
def sent(on, monkeypatch):
    out = {"app": [], "mail": []}
    admin = uuid4()

    @contextmanager
    def session():
        yield on.db

    monkeypatch.setattr("app.db.database.SessionLocal", session)
    monkeypatch.setattr(provider_notifications, "_dispatch", lambda fn, *a: fn(*a))
    monkeypatch.setattr("app.services.notification_service.create_automatic_notification", lambda _db, **kw: out["app"].append(kw))
    monkeypatch.setattr(provider_notifications, "_send_email", lambda to, title, message: out["mail"].append((to, title, message)))
    monkeypatch.setattr("app.services.event_notification_service.resolve_platform_admin_user_ids", lambda token=None: [admin])
    out["admin"] = admin
    return out


def test_each_step_tells_the_right_people_without_any_private_data(on, sent):
    on.as_user(on.people.root).put(f"{P}/countries/IN", json={**on.rule, "requires_personal_id": True})
    user = new_user()
    save(on, user, **physician_form(on, user, personal_id_type="pan", personal_id_number=PAN), personal_id_document_id=doc(on, user, "personal_id"))
    app = submit(on, user).json()
    on.as_user(on.people.root).post(f"{P}/applications/{app['id']}/request-changes", json={"reason": f"PAN {PAN} and KA-12345 do not match"})
    submit(on, user)
    verify(on, app["id"])
    approve(on, app["id"])
    on.as_user(on.people.root).post(f"{P}/applications/{app['id']}/suspend", json={"reason": "Under investigation"})
    on.as_user(on.people.root).post(f"{P}/applications/{app['id']}/reinstate")

    categories = [n["category"] for n in sent["app"]]
    assert categories == ["provider_application_submitted", "provider_application_queued", "provider_application_changes_requested",
                          "provider_application_submitted", "provider_application_queued", "provider_application_approved",
                          "provider_application_suspended", "provider_application_reinstated"]
    assert sent["app"][1]["user_ids"] == [sent["admin"]] and sent["app"][0]["user_ids"] == [UUID(user["id"])]
    assert len(sent["mail"]) == 6 and {m[0] for m in sent["mail"]} == {"meera@example.test"}
    words = str(sent["app"]) + str(sent["mail"])
    assert PAN not in words and "KA-12345" not in words and "/uploads/" not in words and "/documents/" not in words


def test_expiry_reminders_go_once_at_thirty_and_once_at_seven_days(on, sent):
    user, app = submitted_physician(on)
    verify(on, app["id"])
    assert approve(on, app["id"]).status_code == 200
    sent["app"].clear()
    expires = date.fromisoformat(FUTURE)

    def run(days_before):
        return provider_notifications.send_expiry_reminders(on.db, today=expires - timedelta(days=days_before))["sent"]

    assert [run(d) for d in (40, 30, 29, 8, 7, 6, 0, -1)] == [0, 1, 0, 0, 1, 0, 0, 0]
    assert [n["category"] for n in sent["app"]] == ["provider_credential_expiring", "provider_credential_expiring_admin"] * 2
    assert "professional registration" in sent["app"][0]["message"] and sent["admin"] in sent["app"][1]["user_ids"]


# ---------------------------------------------------------------- Stripe Connect

def test_the_stripe_account_is_described_by_controller_properties_not_the_legacy_type(monkeypatch):
    params = payment_connections.account_params("US", "t1")
    sent = stripe_form(params)

    assert "type" not in params
    assert sent["controller[losses][payments]"] == "stripe" and sent["controller[fees][payer]"] == "account"
    assert sent["controller[stripe_dashboard][type]"] == "full" and str(sent["capabilities[transfers][requested]"]).lower() == "true"
    monkeypatch.setattr(settings, "STRIPE_CONNECT_LOSSES_COLLECTOR", "application")
    other = payment_connections.account_params("US", "t1")["controller"]
    assert other["losses"]["payments"] == "application" and other["stripe_dashboard"]["type"] == "express"
