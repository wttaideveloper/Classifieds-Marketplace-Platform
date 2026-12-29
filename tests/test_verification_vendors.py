"""Verification vendors and automated checks. No vendor is contacted: the sandbox and a fake adapter stand in."""
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from app.core.config import settings
from app.models.physician_model import PhysicianApplication, ProviderVerificationCheck, VerificationVendor, VerificationVendorAudit
from app.services import verification_adapters, verification_vendors
from tests.test_provider_verification import P, applicant, application_id, consent, root, vw, world  # noqa: F401

V = f"{P}/verification-vendors"


@pytest.fixture
def v(vw, monkeypatch):  # noqa: F811
    for model in (VerificationVendor, VerificationVendorAudit):
        model.__table__.create(bind=vw.db.get_bind(), checkfirst=True)
    monkeypatch.setattr(settings, "PROVIDER_VERIFICATION_SANDBOX_ENABLED", True)
    vw.queued = []
    monkeypatch.setattr(verification_vendors, "_dispatch", vw.queued.append)     # the background thread, run by the test when it wants
    return vw


def sandbox(v, outcome="verified", key="sandbox", **extra):
    body = {"label": "Test sandbox", "kind": "licence", "adapter": "sandbox", "enabled": True, "config": {"outcome": outcome}, **extra}
    resp = root(v).put(f"{V}/{key}", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def person(v, *, agreed=True):
    user = applicant(v)
    if agreed:
        consent(v, user, "credential_verification")
    return user, f"{P}/applications/{application_id(v, user)}/checks"


def start(v, url, *, vendor="sandbox", key=None, **extra):
    return root(v).post(url, json={"vendor": vendor, "credential_type": "licence", **extra}, headers={"Idempotency-Key": key} if key else {})


def finish(v):
    while v.queued:
        verification_vendors.run(v.db, v.queued.pop(0))


def test_only_a_super_admin_configures_or_runs_anything(v):
    user, url = person(v)

    for method, path, body in (("get", V, None), ("put", f"{V}/x1", {"label": "X", "kind": "licence"}), ("post", f"{V}/x1/test", None),
                               ("get", f"{V}/audit", None), ("get", url, None), ("post", url, {"vendor": "x1", "credential_type": "licence"})):
        kwargs = {"json": body} if body else {}
        assert getattr(v.as_user(user), method)(path, **kwargs).status_code == 403, path


def test_a_vendor_with_no_integration_is_not_configured(v):
    made = root(v).put(f"{V}/wes", json={"label": "WES", "kind": "education", "enabled": True, "limitations": "Education only"}).json()
    _, url = person(v)

    assert made["status"] == "not_configured" and made["adapter"] == "none"
    listed = root(v).get(url).json()
    assert [(x["vendor"], x["status"], x["availability"]) for x in listed["vendors"]] == [("wes", "not_configured", "not_configured")]
    refused = start(v, url, vendor="wes")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "VENDOR_NOT_CONFIGURED" and refused.json()["detail"]["check_status"] == "not_configured"


def test_the_sandbox_is_refused_unless_the_server_allows_it_and_never_runs_in_production_mode(v, monkeypatch):
    wrong = root(v).put(f"{V}/sandbox", json={"label": "S", "kind": "licence", "adapter": "sandbox", "mode": "production"})
    assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "MODE_NOT_SUPPORTED"

    monkeypatch.setattr(settings, "PROVIDER_VERIFICATION_SANDBOX_ENABLED", False)

    assert root(v).put(f"{V}/sandbox", json={"label": "S", "kind": "licence", "adapter": "sandbox"}).json()["detail"]["code"] == "UNKNOWN_ADAPTER"
    assert root(v).get(V).json()["adapters"] == []


@pytest.mark.parametrize("outcome", ["verified", "not_verified", "unable_to_verify", "error"])
def test_a_check_is_pending_then_has_the_vendors_status_and_changes_nothing_else(v, outcome):
    sandbox(v, outcome)
    user, url = person(v)
    before = v.db.query(PhysicianApplication).filter_by(user_id=UUID(user["id"])).one().status

    started = start(v, url, credential_track="Standard")

    assert started.status_code == 202, started.text
    assert started.json()["status"] == "pending" and started.json()["test"] is True and started.json()["consent"]["given"] is True
    finish(v)
    done = root(v).get(f"{url}/{started.json()['check_id']}").json()
    assert done["status"] == outcome and done["source"] == "automated" and done["vendor"] == "sandbox" and done["completed_at"] and done["advisory"] is True
    assert done["can_retry"] is (outcome in ("unable_to_verify", "error"))
    assert bool(done["reference_id"]) is (outcome != "error")
    v.db.expire_all()
    assert v.db.query(PhysicianApplication).filter_by(user_id=UUID(user["id"])).one().status == before


def test_consent_is_needed_to_start_and_again_when_the_data_would_be_sent(v):
    sandbox(v)
    user, url = person(v, agreed=False)
    assert start(v, url).json()["detail"]["code"] == "CONSENT_REQUIRED"

    consent(v, user, "credential_verification")
    check_id = start(v, url).json()["check_id"]
    assert v.as_user(user).delete(f"{P}/applications/me/consents/credential_verification").status_code == 200
    finish(v)

    done = root(v).get(f"{url}/{check_id}").json()
    assert done["status"] == "unable_to_verify" and "withdrew consent" in done["error"]


def test_the_same_idempotency_key_gives_the_same_check_and_one_runs_at_a_time(v):
    sandbox(v)
    _, url = person(v)

    first, again = start(v, url, key="k-1").json(), start(v, url, key="k-1").json()

    assert first["check_id"] == again["check_id"] and len(v.queued) == 1
    assert start(v, url, key="k-1", credential_track="other").json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    busy = start(v, url, key="k-2")
    assert busy.status_code == 409 and busy.json()["detail"]["code"] == "CHECK_IN_PROGRESS" and busy.json()["detail"]["check_id"] == first["check_id"]


def test_a_check_that_never_answers_becomes_an_error_that_can_be_retried(v):
    sandbox(v)
    _, url = person(v)
    first = start(v, url).json()
    row = v.db.get(ProviderVerificationCheck, UUID(first["check_id"]))
    row.created_at = datetime.utcnow() - timedelta(seconds=settings.PROVIDER_VERIFICATION_TIMEOUT_SECONDS + 5)
    v.db.commit()

    assert root(v).get(f"{url}/{first['check_id']}").json()["status"] == "error"
    second = root(v).post(f"{url}/{first['check_id']}/retry").json()
    assert second["status"] == "pending" and second["retry_of"] == first["check_id"] and second["attempt"] == 2
    finish(v)                                                       # the late first answer is dropped, the retry completes
    assert root(v).get(f"{url}/{first['check_id']}").json()["status"] == "error"
    assert root(v).get(f"{url}/{second['check_id']}").json()["status"] == "verified"
    assert root(v).post(f"{url}/{second['check_id']}/retry").json()["detail"]["code"] == "NOT_RETRYABLE"


def test_scope_limits_which_applications_a_vendor_serves(v):
    sandbox(v, countries=["GB"])
    sandbox(v, key="india", countries=["in"], credential_types=["qualification"], credential_tracks=["nursing"])
    _, url = person(v)

    assert [x["vendor"] for x in root(v).get(url).json()["vendors"]] == ["india"]
    assert start(v, url).json()["detail"]["reason"] == "country"
    assert start(v, url, vendor="india").json()["detail"]["reason"] == "credential_type"
    assert start(v, url, vendor="india", credential_type="qualification").json()["detail"]["reason"] == "credential_track"
    assert start(v, url, vendor="india", credential_type="qualification", credential_track="nursing").status_code == 202
    assert root(v).put(f"{V}/india", json={"enabled": False}).json()["status"] == "disabled"
    assert start(v, url, vendor="india").json()["detail"]["code"] == "VENDOR_DISABLED"


def test_recording_by_hand_still_works_and_stays_separate(v, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_CREDENTIAL_PROVIDER", "manual")
    sandbox(v)
    user, url = person(v)
    by_hand = {"status": "inconclusive", "source": "Medical Council", "reference_id": "R-1", "credential_type": "registration"}
    assert root(v).post(url.replace("/checks", "/credential-check"), json=by_hand).status_code == 200
    start(v, url)
    finish(v)

    items = root(v).get(url).json()["items"]

    assert {(i["source"], i["status"], i["credential_type"]) for i in items} == {("automated", "verified", "licence"), ("manual", "unable_to_verify", "registration")}
    old = root(v).get(url.replace("/checks", "/verification")).json()                  # the earlier screen is unchanged
    assert [h["kind"] for h in old["history"]] == ["credential"] and old["credential"]["status"] == "inconclusive"


class FakeRegistry(verification_adapters.VendorAdapter):
    key, label = "fake", "Fake registry"
    fields = ({"key": "account", "label": "Account", "secret": False, "required": True}, {"key": "api_key", "label": "Key", "secret": True, "required": True})
    shared_fields = ("full_name", "registration_number")
    sent: list = []

    def test(self, config, secrets, mode):
        if secrets["api_key"] != "new-key":
            raise verification_adapters.VendorError("The key was refused")
        return "Signed in"

    def check(self, config, secrets, mode, request):
        self.sent.append(request.data)
        return verification_adapters.CheckResult("verified", "F-1", "Registered")


def test_credentials_are_encrypted_never_returned_rotated_and_audited(v, monkeypatch):
    monkeypatch.setitem(verification_adapters.ADAPTERS, "fake", FakeRegistry())
    body = {"label": "Registry", "kind": "licence", "adapter": "fake", "enabled": True, "config": {"account": "acme"}}
    assert root(v).put(f"{V}/reg", json=body).json()["status"] == "not_configured"                # no key yet

    saved = root(v).put(f"{V}/reg", json={"secrets": {"api_key": "old-key"}})
    assert saved.json()["status"] == "ready" and saved.json()["secrets_set"] == ["api_key"] and "old-key" not in saved.text
    assert "old-key" not in v.db.get(VerificationVendor, "reg").secrets
    failed = root(v).post(f"{V}/reg/test").json()
    assert failed["ok"] is False and failed["message"] == "The key was refused"

    root(v).put(f"{V}/reg", json={"secrets": {"api_key": "new-key"}})
    assert root(v).post(f"{V}/reg/test").json()["ok"] is True
    _, url = person(v)
    start(v, url, vendor="reg")
    finish(v)
    assert FakeRegistry.sent == [{"full_name": "Dr Meera Rao", "registration_number": "KA-12345"}]      # only the declared fields

    trail = root(v).get(f"{V}/audit", params={"vendor": "reg"}).text
    assert "credentials_changed" in trail and "old-key" not in trail and "new-key" not in trail
