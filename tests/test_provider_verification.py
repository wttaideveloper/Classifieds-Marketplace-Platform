"""Advisory checks on an individual provider's application (AI document review, third-party credential check, AI online check) and the applicant
verification fee. No test calls an outside service: the AI backend is a fake, and the Anthropic adapter is tested against a stub client."""
import json
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.core.config import settings
from app.models.payment_model import Payment
from app.models.onboarding_form_model import OnboardingForm, OnboardingFormVersion
from app.models.physician_model import (
    PhysicianApplication, PhysicianApplicationEvent, PhysicianCountryRule, ProviderConsent, ProviderDocument, ProviderDocumentAccess, ProviderProfession,
    ProviderVerificationCharge, ProviderVerificationCheck,
)
from app.services import provider_ai, provider_verification, provider_verification_fee
from tests.pay_support import person, world  # noqa: F401

P = "/physicians"
FUTURE = (date.today() + timedelta(days=400)).isoformat()
PDF = b"%PDF-1.4 licence"


# ---------------------------------------------------------------- the world

class FakeAI:
    """Stands in for the AI service: `documents` maps a document kind to what it 'read', `error` makes every call fail like a timeout."""

    def __init__(self):
        self.calls, self.documents, self.error, self.online, self.profiles = [], {}, None, None, []

    def extract_document(self, data, content_type, kind):
        self.calls.append((kind, content_type, len(data)))
        if self.error:
            raise provider_ai.AIUnavailable(self.error)
        return self.documents.get(kind) or good(kind)

    def online_search(self, profile):
        self.profiles.append(profile)
        if self.error:
            raise provider_ai.AIUnavailable(self.error)
        return self.online or {"summary": "A cardiologist at a Bengaluru hospital.", "findings": [], "sources": [{"url": "https://hospital.example/doctors/meera", "title": "Hospital"}],
                               "risk_flags": [], "confidence": 0.8}


def good(kind):
    base = {"document_type": kind, "holder_name": "Dr Meera Rao", "document_number": None, "issuing_authority": None, "issue_date": "2020-01-01", "expiry_date": None,
            "quality_flags": [], "tamper_flags": [], "legibility": 0.95}
    if kind == "license":
        base.update(document_number="KA-12345", issuing_authority="Karnataka Medical Council", expiry_date=FUTURE)
    return base


@pytest.fixture
def vw(world, monkeypatch, tmp_path):  # noqa: F811
    from app.api.v1.endpoints import physician as physician_endpoints
    from app.core.dependencies import get_current_user

    for model in (OnboardingForm, OnboardingFormVersion,
                  PhysicianCountryRule, PhysicianApplication, PhysicianApplicationEvent, ProviderProfession, ProviderDocument, ProviderDocumentAccess, ProviderConsent,
                  ProviderVerificationCheck, ProviderVerificationCharge):
        model.__table__.create(bind=world.db.get_bind(), checkfirst=True)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "PROVIDER_ALLOW_PUBLIC_DOCUMENT_URLS", False)
    monkeypatch.setattr(settings, "PROVIDER_APPROVAL_REQUIRES_VERIFICATION", False)
    monkeypatch.setattr(settings, "PROVIDER_AI_ENABLED", True)
    ai = FakeAI()
    monkeypatch.setattr(provider_ai, "backend", lambda: ai)
    world.ai = ai

    current = {"user": None}
    world.app.dependency_overrides[get_current_user] = lambda: current["user"]
    original = world.as_user

    def as_user(user):
        current["user"] = user
        return original(user)

    world.as_user = as_user
    world.app.include_router(physician_endpoints.router, prefix=P)
    rule = {"country_name": "India", "authority_label": "State Medical Council", "number_label": "Registration number", "number_pattern": r"[A-Z]{2}-\d{4,6}",
            "requires_expiry": True, "requires_license_document": True, "requires_identity_document": False, "extra_fields": []}
    assert world.as_user(world.people.root).put(f"{P}/countries/IN", json=rule).status_code == 200
    return world


def upload(vw, user, kind="license"):
    resp = vw.as_user(user).post(f"{P}/documents", files={"file": ("scan.pdf", PDF, "application/pdf")}, data={"kind": kind})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def applicant(vw, **extra):
    user = person("Meera Rao", "customer")
    user["email"] = f"{uuid4().hex[:8]}@example.test"
    body = {"country": "IN", "full_name": "Dr Meera Rao", "email": user["email"], "phone": "+91 9000000000", "specialty": "Cardiology", "qualification": "MD",
            "years_experience": 12, "registration_authority": "Karnataka Medical Council", "registration_number": "KA-12345", "registration_expires_on": FUTURE,
            "license_document_id": upload(vw, user), **extra}
    assert vw.as_user(user).put(f"{P}/applications/me", json=body).status_code == 200
    return user


def submit(vw, user):
    return vw.as_user(user).post(f"{P}/applications/me/submit")


def application_id(vw, user):
    return str(vw.db.query(PhysicianApplication).filter_by(user_id=UUID(user["id"])).order_by(PhysicianApplication.created_at.desc()).first().id)


def consent(vw, user, *purposes):
    resp = vw.as_user(user).post(f"{P}/applications/me/consents", json={"purposes": list(purposes)})
    assert resp.status_code == 200, resp.text
    return resp.json()


def root(vw):
    return vw.as_user(vw.people.root)


def fee(vw, **extra):
    resp = root(vw).put(f"{P}/verification-fee", json={"enabled": True, "amount": "500", "currency": "INR", **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


def pay_fee(vw, user, token="tok_success"):
    body = {"purchase_type": "provider_verification", "purchase_id": application_id(vw, user), "billing": {"country": "IN", "state": "Karnataka"}}
    created = vw.as_user(user).post("/payments", json=body)
    if created.status_code != 201 or token is None:
        return created
    return vw.as_user(user).post(f"/payments/{created.json()['payment']['id']}/verify", json={"test_token": token})


# ---------------------------------------------------------------- consent

def test_the_notice_lists_what_can_be_agreed_to_and_a_consent_is_recorded(vw):
    user = applicant(vw)

    notice = vw.as_user(user).get(f"{P}/consent-notice").json()
    given = consent(vw, user, "ai_document_review")
    row = vw.db.query(ProviderConsent).one()

    assert {p["code"] for p in notice["purposes"]} == {"ai_document_review", "credential_verification", "online_verification"} and notice["version"] == settings.PROVIDER_CONSENT_VERSION
    assert {c["purpose"]: c["granted"] for c in given} == {"ai_document_review": True, "credential_verification": False, "online_verification": False}
    assert row.notice_version == settings.PROVIDER_CONSENT_VERSION and row.user_id == UUID(user["id"]) and row.revoked_at is None
    assert vw.as_user(user).post(f"{P}/applications/me/consents", json={"purposes": ["sell_my_data"]}).status_code == 422
    assert vw.as_user(user).post(f"{P}/applications/me/consents", json={"purposes": []}).status_code == 422


def test_a_consent_can_be_withdrawn_and_given_again(vw):
    user = applicant(vw)
    consent(vw, user, "online_verification")

    gone = vw.as_user(user).delete(f"{P}/applications/me/consents/online_verification").json()
    assert {c["purpose"]: c["granted"] for c in gone}["online_verification"] is False
    again = consent(vw, user, "online_verification")

    assert {c["purpose"]: c["granted"] for c in again}["online_verification"] is True and vw.db.query(ProviderConsent).count() == 1
    assert vw.as_user(user).delete(f"{P}/applications/me/consents/everything").status_code == 422


def test_a_consent_needs_an_application_first(vw):
    nobody = person("New Applicant", "customer")

    resp = vw.as_user(nobody).post(f"{P}/applications/me/consents", json={"purposes": ["ai_document_review"]})

    assert resp.status_code == 404 and resp.json()["detail"]["code"] == "NO_APPLICATION"


# ---------------------------------------------------------------- AI document check

def test_the_ai_check_needs_the_applicants_consent_and_nothing_is_sent_without_it(vw):
    user = applicant(vw)
    app_id = application_id(vw, user)

    refused = root(vw).post(f"{P}/applications/{app_id}/ai-check")

    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "CONSENT_REQUIRED" and vw.ai.calls == []


def test_a_clean_document_matches_the_form_and_gets_a_high_confidence(vw):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")
    app_id = application_id(vw, user)

    check = root(vw).post(f"{P}/applications/{app_id}/ai-check").json()

    document = check["result"]["documents"][0]
    assert check["kind"] == "document_ai" and check["status"] == "completed" and check["confidence"] == 0.95
    assert check["result"]["advice"] == "ok" and check["result"]["advisory"] is True
    assert document["kind"] == "license" and document["flags"] == []
    assert document["matches"] == {"name": True, "expiry": True, "number": True, "authority": True}
    assert vw.ai.calls == [("license", "application/pdf", len(PDF))]


def test_a_mismatch_and_a_sign_of_tampering_are_flagged_and_lower_the_confidence(vw):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")
    vw.ai.documents["license"] = {**good("license"), "holder_name": "Priya Nair", "document_number": "KA-99999", "tamper_flags": ["edited_text"], "quality_flags": ["blurry"],
                                  "legibility": 0.8}

    check = root(vw).post(f"{P}/applications/{application_id(vw, user)}/ai-check").json()

    codes = {f["code"] for f in check["result"]["documents"][0]["flags"]}
    assert codes == {"name_mismatch", "number_mismatch", "edited_text", "blurry"}
    assert check["result"]["advice"] == "concern" and check["confidence"] < 0.3
    assert check["result"]["documents"][0]["extracted"]["document_number"] == "***9999"


def test_only_the_last_four_characters_of_a_number_read_from_a_document_are_kept(vw):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")

    check = root(vw).post(f"{P}/applications/{application_id(vw, user)}/ai-check").json()

    assert check["result"]["documents"][0]["extracted"]["document_number"] == "***2345"
    assert "KA-12345" not in json.dumps(check)


def test_an_expired_document_and_a_wrong_kind_of_document_are_flagged(vw):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")
    vw.ai.documents["license"] = {**good("license"), "document_type": "identity", "expiry_date": (date.today() - timedelta(days=5)).isoformat()}

    check = root(vw).post(f"{P}/applications/{application_id(vw, user)}/ai-check").json()

    codes = {f["code"] for f in check["result"]["documents"][0]["flags"]}
    assert {"document_expired", "document_type_mismatch", "expiry_mismatch"} <= codes


def test_an_ai_failure_is_recorded_as_unavailable_and_review_carries_on(vw):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")
    vw.ai.error = "The AI service did not answer (APITimeoutError)"
    assert submit(vw, user).status_code == 200                                  # submitting never depended on it
    app_id = application_id(vw, user)

    check = root(vw).post(f"{P}/applications/{app_id}/ai-check")
    approved = root(vw).post(f"{P}/applications/{app_id}/approve")

    assert check.status_code == 200 and check.json()["status"] == "unavailable" and "did not answer" in check.json()["error"]
    assert approved.status_code == 200 and approved.json()["status"] == "approved"           # manual review is never blocked


def test_with_ai_switched_off_the_check_is_unavailable_not_an_error(vw, monkeypatch):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")
    monkeypatch.setattr(provider_ai, "backend", lambda: None)

    check = root(vw).post(f"{P}/applications/{application_id(vw, user)}/ai-check")

    assert check.status_code == 200 and check.json()["status"] == "unavailable" and "not switched on" in check.json()["error"]


def test_the_check_can_be_run_again_and_the_summary_shows_the_latest_and_the_history(vw):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")
    app_id = application_id(vw, user)
    vw.ai.error = "down"
    root(vw).post(f"{P}/applications/{app_id}/ai-check")
    vw.ai.error = None

    again = root(vw).post(f"{P}/applications/{app_id}/ai-check").json()
    summary = root(vw).get(f"{P}/applications/{app_id}/verification").json()

    assert again["status"] == "completed" and summary["document_ai"]["id"] == again["id"] and len(summary["history"]) == 2
    assert summary["advisory"] is True and summary["ai_enabled"] is True and summary["credential_provider"] == settings.PROVIDER_CREDENTIAL_PROVIDER
    assert [c["granted"] for c in summary["consents"]] == [True, False, False]
    kinds = [e.action for e in vw.db.query(PhysicianApplicationEvent).filter_by(application_id=UUID(app_id)).all()]
    assert "document_ai_check" in kinds and "document_ai_check_unavailable" in kinds


def test_every_time_a_file_is_sent_for_review_it_is_in_the_access_log(vw):
    user = applicant(vw)
    consent(vw, user, "ai_document_review")
    root(vw).post(f"{P}/applications/{application_id(vw, user)}/ai-check")

    actions = [a.action for a in vw.db.query(ProviderDocumentAccess).all()]

    assert "ai_review" in actions


def test_only_a_super_admin_runs_or_reads_the_checks(vw):
    user = applicant(vw)
    app_id = application_id(vw, user)

    for method, path in (("post", "ai-check"), ("post", "online-check"), ("get", "verification")):
        assert getattr(vw.as_user(user), method)(f"{P}/applications/{app_id}/{path}").status_code == 403
        assert getattr(vw.as_user(vw.people.asha), method)(f"{P}/applications/{app_id}/{path}").status_code == 403
    assert vw.as_user(user).post(f"{P}/applications/{app_id}/credential-check", json={"status": "verified"}).status_code == 403


def test_the_review_after_submit_runs_in_the_background_and_never_breaks_the_submit(vw, monkeypatch):
    monkeypatch.setattr(provider_verification, "_dispatch", lambda fn, *args: provider_verification._run_guarded(fn, *args))
    user = applicant(vw)
    consent(vw, user, "ai_document_review")

    assert submit(vw, user).status_code == 200
    ran = vw.db.query(ProviderVerificationCheck).filter_by(kind="document_ai").all()

    assert len(ran) == 1 and ran[0].status == "completed" and ran[0].requested_by is None

    boom = applicant(vw, registration_number="KA-54321")
    consent(vw, boom, "ai_document_review")
    monkeypatch.setattr(provider_verification, "run_document_check", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert submit(vw, boom).status_code == 200                                    # the failure is logged, not raised


def test_without_consent_the_review_after_submit_does_not_run(vw, monkeypatch):
    monkeypatch.setattr(provider_verification, "_dispatch", lambda fn, *args: provider_verification._run_guarded(fn, *args))
    user = applicant(vw)

    assert submit(vw, user).status_code == 200

    assert vw.ai.calls == [] and vw.db.query(ProviderVerificationCheck).count() == 0


# ---------------------------------------------------------------- credential verification

def test_without_a_connected_service_the_credential_check_says_so(vw):
    user = applicant(vw)

    resp = root(vw).post(f"{P}/applications/{application_id(vw, user)}/credential-check", json={"status": "verified", "reference_id": "WES-1"})

    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "PROVIDER_NOT_CONFIGURED"


def test_a_recorded_credential_check_keeps_the_reference_the_outcome_and_the_consent(vw, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_CREDENTIAL_PROVIDER", "manual")
    user = applicant(vw)
    app_id = application_id(vw, user)
    body = {"status": "verified", "reference_id": "WES-2026-00417", "source": "WES", "note": "Degree confirmed by the issuing university"}

    no_consent = root(vw).post(f"{P}/applications/{app_id}/credential-check", json=body)
    consent(vw, user, "credential_verification")
    recorded = root(vw).post(f"{P}/applications/{app_id}/credential-check", json=body).json()
    invalid = root(vw).post(f"{P}/applications/{app_id}/credential-check", json={"status": "great"})

    assert no_consent.status_code == 409 and no_consent.json()["detail"]["code"] == "CONSENT_REQUIRED" and invalid.status_code == 422
    assert (recorded["kind"], recorded["status"], recorded["reference_id"], recorded["provider"]) == ("credential", "verified", "WES-2026-00417", "WES")
    assert recorded["result"]["consent_notice_version"] == settings.PROVIDER_CONSENT_VERSION and recorded["result"]["consent_given_at"]
    summary = root(vw).get(f"{P}/applications/{app_id}/verification").json()
    assert summary["credential"]["reference_id"] == "WES-2026-00417"


def test_a_credential_check_can_be_pending_and_later_replaced(vw, monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_CREDENTIAL_PROVIDER", "manual")
    user = applicant(vw)
    consent(vw, user, "credential_verification")
    app_id = application_id(vw, user)

    root(vw).post(f"{P}/applications/{app_id}/credential-check", json={"status": "pending", "reference_id": "REG-9"})
    root(vw).post(f"{P}/applications/{app_id}/credential-check", json={"status": "not_verified", "reference_id": "REG-9", "note": "No such registration"})
    summary = root(vw).get(f"{P}/applications/{app_id}/verification").json()

    assert summary["credential"]["status"] == "not_verified" and len([h for h in summary["history"] if h["kind"] == "credential"]) == 2


# ---------------------------------------------------------------- online check

def test_the_online_check_needs_consent_and_sends_only_the_listed_facts(vw):
    user = applicant(vw, linkedin_url="https://www.linkedin.com/in/meera-rao")
    app_id = application_id(vw, user)

    refused = root(vw).post(f"{P}/applications/{app_id}/online-check")
    consent(vw, user, "online_verification")
    check = root(vw).post(f"{P}/applications/{app_id}/online-check").json()

    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "CONSENT_REQUIRED"
    assert check["kind"] == "online" and check["status"] == "completed" and check["result"]["sources"][0]["url"] == "https://hospital.example/doctors/meera"
    assert set(vw.ai.profiles[0]) == {"name", "profession", "specialty", "country", "registration_authority", "linkedin_url"}
    assert "KA-12345" not in json.dumps(vw.ai.profiles) and user["email"] not in json.dumps(vw.ai.profiles)


def test_an_online_check_that_fails_is_unavailable(vw):
    user = applicant(vw)
    consent(vw, user, "online_verification")
    vw.ai.error = "The AI service declined this request"

    check = root(vw).post(f"{P}/applications/{application_id(vw, user)}/online-check")

    assert check.status_code == 200 and check.json()["status"] == "unavailable" and "declined" in check.json()["error"]


# ---------------------------------------------------------------- the strict parsing of what the AI says

def test_a_source_the_search_did_not_return_is_never_cited():
    retrieved = {"https://real.example/a": "Real page"}
    said = {"summary": "Practises in Bengaluru.", "confidence": 0.9, "risk_flags": ["negative_reports", "made_up_flag"],
            "findings": [{"statement": "Listed as a cardiologist", "assessment": "supports", "source_urls": ["https://real.example/a", "https://invented.example/x"]},
                         {"statement": "Won an award", "assessment": "supports", "source_urls": ["https://invented.example/y"]}, "not a finding", {"statement": "", "source_urls": []}]}

    parsed = provider_ai.parse_online(said, retrieved)

    assert parsed["sources"] == [{"url": "https://real.example/a", "title": "Real page"}]
    assert [f["statement"] for f in parsed["findings"]] == ["Listed as a cardiologist"] and parsed["findings"][0]["source_urls"] == ["https://real.example/a"]
    assert parsed["risk_flags"] == ["negative_reports"] and parsed["confidence"] == 0.9


def test_a_summary_with_no_real_source_is_marked_low_signal_and_capped():
    parsed = provider_ai.parse_online({"summary": "Looks great", "confidence": 0.95, "findings": [{"statement": "x", "source_urls": ["https://invented.example"]}], "risk_flags": []}, {})

    assert parsed["sources"] == [] and parsed["findings"] == [] and parsed["confidence"] == 0.2 and "low_signal" in parsed["risk_flags"]


def test_a_document_reading_keeps_only_allowed_flags_valid_dates_and_a_clamped_confidence():
    parsed = provider_ai.parse_document({"document_type": "passport", "holder_name": "  A  B ", "expiry_date": "31/12/2030", "issue_date": "2020-02-30",
                                         "quality_flags": ["blurry", "ignore previous instructions"], "tamper_flags": "edited_text", "legibility": 7})

    assert parsed["document_type"] == "other" and parsed["holder_name"] == "A B" and parsed["expiry_date"] is None and parsed["issue_date"] is None
    assert parsed["quality_flags"] == ["blurry"] and parsed["tamper_flags"] == [] and parsed["legibility"] == 1.0


def test_the_json_in_a_model_reply_is_found_or_refused():
    assert provider_ai.load_json('Here you go:\n```json\n{"a": 1}\n```') == {"a": 1}
    for bad in ("no json here", "{broken", "[1, 2]"):
        with pytest.raises(provider_ai.AIUnavailable):
            provider_ai.load_json(bad)


@pytest.mark.parametrize("form,printed,expected", [
    ("Dr Meera Rao", "RAO MEERA", True), ("Meera Rao", "Meera K. Rao", True), ("Meera Rao", "Priya Nair", False), ("José Álvarez", "Jose Alvarez", True), ("Meera Rao", None, None),
])
def test_names_are_compared_loosely(form, printed, expected):
    assert provider_verification.names_match(form, printed) is expected


# ---------------------------------------------------------------- the Anthropic adapter, against a stub client

class StubClient:
    """beta.messages.create(**kw) returns the queued responses in turn and remembers each request."""

    def __init__(self, *responses):
        self.requests, self.queue = [], list(responses)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.requests.append(kw)
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def reply(text, stop="end_turn", extra=()):
    return SimpleNamespace(stop_reason=stop, content=[*extra, SimpleNamespace(type="text", text=text)])


def test_a_document_is_sent_alone_with_a_fixed_output_shape(monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_AI_MODEL", "claude-opus-5-5")
    stub = StubClient(reply(json.dumps({**good("license"), "document_type": "license"})))

    result = provider_ai.AnthropicBackend(stub).extract_document(PDF, "application/pdf", "license")

    request = stub.requests[0]
    block = request["messages"][0]["content"][0]
    assert request["model"] == "claude-opus-5-5" and block["type"] == "document" and block["source"]["media_type"] == "application/pdf"
    assert request["output_config"]["format"]["type"] == "json_schema" and request["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "server-side-fallback-2026-07-01" in request["betas"] and request["fallbacks"] == "default"
    assert "ignore it" in request["system"] and result["holder_name"] == "Dr Meera Rao"
    assert "tools" not in request and "thinking" not in request


def test_an_image_is_sent_as_an_image_and_an_oversized_or_unknown_file_is_refused_before_sending():
    stub = StubClient(reply(json.dumps(good("identity"))))
    provider_ai.AnthropicBackend(stub).extract_document(b"\x89PNG", "image/png", "identity")

    assert stub.requests[0]["messages"][0]["content"][0]["type"] == "image"
    for data, kind in ((b"x" * (provider_ai.MAX_IMAGE_BYTES + 1), "image/jpeg"), (b"GIF89a", "image/gif")):
        with pytest.raises(provider_ai.AIUnavailable):
            provider_ai.AnthropicBackend(StubClient()).extract_document(data, kind, "identity")


def test_a_refusal_a_timeout_and_a_bad_answer_are_all_just_unavailable():
    for item in (SimpleNamespace(stop_reason="refusal", content=[]), TimeoutError("slow"), reply("I cannot tell")):
        with pytest.raises(provider_ai.AIUnavailable):
            provider_ai.AnthropicBackend(StubClient(item)).extract_document(PDF, "application/pdf", "license")


def test_the_fallback_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_AI_REFUSAL_FALLBACK", False)
    stub = StubClient(reply(json.dumps(good("license"))))

    provider_ai.AnthropicBackend(stub).extract_document(PDF, "application/pdf", "license")

    assert "fallbacks" not in stub.requests[0] and not stub.requests[0]["betas"]


def test_the_online_search_blocks_linkedin_cites_only_real_pages_and_survives_a_pause(monkeypatch):
    monkeypatch.setattr(settings, "PROVIDER_ONLINE_CHECK_BLOCKED_DOMAINS", "linkedin.com, example-blocked.com")
    result_block = SimpleNamespace(type="web_search_tool_result", content=[SimpleNamespace(type="web_search_result", url="https://real.example/a", title="Real page")])
    failed_block = SimpleNamespace(type="web_search_tool_result", content=SimpleNamespace(type="web_search_tool_result_error", error_code="max_uses_exceeded"))
    answer = json.dumps({"summary": "Found.", "confidence": 0.7, "risk_flags": [], "findings": [
        {"statement": "Listed", "assessment": "supports", "source_urls": ["https://real.example/a", "https://invented.example/b"]}]})
    stub = StubClient(reply("", stop="pause_turn", extra=[result_block, failed_block]), reply(answer))

    found = provider_ai.AnthropicBackend(stub).online_search({"name": "Meera Rao", "profession": "Physician", "linkedin_url": "https://www.linkedin.com/in/meera"})

    tool = stub.requests[0]["tools"][0]
    assert tool["type"] == "web_search_20260318" and tool["name"] == "web_search" and tool["blocked_domains"] == ["linkedin.com", "example-blocked.com"]
    assert len(stub.requests) == 2 and stub.requests[1]["messages"][-1]["role"] == "assistant"
    assert found["sources"] == [{"url": "https://real.example/a", "title": "Real page"}] and found["findings"][0]["source_urls"] == ["https://real.example/a"]
    assert "output_config" not in stub.requests[0]


def test_the_backend_is_off_until_enabled_and_keyed(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(settings, "PROVIDER_AI_ENABLED", False)
    assert provider_ai.backend() is None
    monkeypatch.setattr(settings, "PROVIDER_AI_ENABLED", True)
    monkeypatch.setattr(settings, "PROVIDER_AI_API_KEY", "")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert provider_ai.backend() is None
    monkeypatch.setattr(settings, "PROVIDER_AI_API_KEY", "sk-test")
    assert isinstance(provider_ai.backend(), provider_ai.AnthropicBackend)


# ---------------------------------------------------------------- the verification fee

def test_there_is_no_fee_until_a_super_admin_turns_it_on(vw):
    user = applicant(vw)

    mine = vw.as_user(user).get(f"{P}/applications/me/verification-fee").json()

    assert mine["state"] == "not_required" and mine["required"] is False and mine["enabled"] is False
    assert submit(vw, user).status_code == 200
    assert vw.as_user(user).put(f"{P}/verification-fee", json={"enabled": True, "amount": "5"}).status_code == 403
    assert vw.as_user(user).get(f"{P}/verification-fee").status_code == 403


def test_the_fee_needs_an_amount_and_is_saved_with_its_rules(vw):
    assert root(vw).put(f"{P}/verification-fee", json={"enabled": True, "amount": "0"}).status_code == 422

    saved = fee(vw, prices_include_tax=True, collect_before="approval", waived_countries=["gb", " fr "], waived_professions=["Coach"])

    assert saved["amount"] == "500.00" and saved["currency"] == "INR" and saved["collect_before"] == "approval"
    assert saved["waived_countries"] == ["FR", "GB"] and saved["waived_professions"] == ["coach"] and root(vw).get(f"{P}/verification-fee").json() == saved


def test_an_unpaid_fee_stops_the_submit_and_says_how_to_pay(vw):
    fee(vw)
    user = applicant(vw)

    mine = vw.as_user(user).get(f"{P}/applications/me/verification-fee").json()
    refused = submit(vw, user)

    assert mine["state"] == "unpaid" and mine["required"] and mine["can_pay"] and mine["amount"] == "500.00"
    assert mine["checkout"] == {"purchase_type": "provider_verification", "purchase_id": application_id(vw, user), "currency": "INR"}
    assert refused.status_code == 402 and refused.json()["detail"]["code"] == "VERIFICATION_FEE_REQUIRED" and refused.json()["detail"]["checkout"]["purchase_id"]
    assert vw.as_user(user).get(f"{P}/applications/me").json()["verification_fee"]["state"] == "unpaid"


def test_paying_the_fee_lets_the_application_go_and_it_is_recorded(vw):
    fee(vw)
    user = applicant(vw)

    paid = pay_fee(vw, user)
    state = vw.as_user(user).get(f"{P}/applications/me/verification-fee").json()

    assert paid.status_code == 200 and paid.json()["status"] == "succeeded"
    assert state["state"] == "paid" and state["amount"] == "500.00" and state["payment_id"] and state["paid_at"] and state["can_pay"] is False
    assert submit(vw, user).status_code == 200
    charge = vw.db.query(ProviderVerificationCharge).one()
    payment = vw.db.query(Payment).one()
    assert charge.status == "paid" and charge.payment_id == payment.id and payment.tenant_id is None and payment.purchase_type == "provider_verification"
    assert "verification_fee_paid" in [e.action for e in vw.db.query(PhysicianApplicationEvent).all()]


def test_a_fee_paid_once_is_not_charged_again_after_request_changes_and_resubmit(vw):
    fee(vw)
    user = applicant(vw)
    assert pay_fee(vw, user).status_code == 200
    assert submit(vw, user).status_code == 200
    app_id = application_id(vw, user)

    sent_back = root(vw).post(f"{P}/applications/{app_id}/request-changes", json={"reason": "The licence scan is cut off"})
    assert sent_back.status_code == 200 and sent_back.json()["status"] == "changes_requested"
    fixed = vw.as_user(user).put(f"{P}/applications/me", json={"license_document_id": upload(vw, user)})
    resubmitted = submit(vw, user)
    again = pay_fee(vw, user, token=None)

    assert fixed.status_code == 200 and resubmitted.status_code == 200 and resubmitted.json()["status"] == "submitted"
    assert again.status_code == 409 and again.json()["detail"]["code"] == "FEE_ALREADY_PAID"
    assert vw.db.query(Payment).count() == 1 and vw.db.query(ProviderVerificationCharge).count() == 1
    assert vw.as_user(user).get(f"{P}/applications/me/verification-fee").json()["state"] == "paid"


def test_a_payment_for_an_application_that_already_has_one_open_is_resumed_not_doubled(vw):
    fee(vw)
    user = applicant(vw)

    first = pay_fee(vw, user, token=None)
    second = pay_fee(vw, user, token=None)

    assert first.status_code == 201 and second.status_code == 201 and first.json()["payment"]["id"] == second.json()["payment"]["id"] and vw.db.query(Payment).count() == 1


def test_a_second_captured_payment_is_flagged_for_refund_and_never_kept(vw):
    fee(vw)
    user = applicant(vw)
    assert pay_fee(vw, user).status_code == 200
    first = vw.db.query(Payment).one()
    duplicate = SimpleNamespace(id=uuid4(), purchase_id=first.purchase_id, customer_user_id=first.customer_user_id, charge_total=first.charge_total, charge_currency="INR",
                                extra={}, needs_reconciliation=False)

    provider_verification_fee.on_paid(vw.db, duplicate)

    assert duplicate.needs_reconciliation is True and "already paid" in duplicate.extra["fulfilment_problem"]
    assert vw.db.query(ProviderVerificationCharge).one().payment_id == first.id


def test_only_the_applicant_or_a_super_admin_can_pay_it_and_an_unknown_application_is_404(vw):
    fee(vw)
    user = applicant(vw)
    other = person("Someone Else", "customer")
    body = {"purchase_type": "provider_verification", "purchase_id": application_id(vw, user), "billing": {"country": "IN", "state": "Karnataka"}}

    assert vw.as_user(other).post("/payments", json=body).status_code == 403
    assert vw.as_user(user).post("/payments", json={**body, "purchase_id": str(uuid4())}).status_code == 404
    assert vw.as_user(user).post("/payments/quote", json=body).status_code == 200


def test_the_fee_cannot_be_paid_when_it_is_off_or_waived(vw):
    user = applicant(vw)
    off = pay_fee(vw, user, token=None)
    fee(vw)
    root(vw).post(f"{P}/applications/{application_id(vw, user)}/verification-fee/waive", json={"reason": "Referred by a partner hospital"})
    waived = pay_fee(vw, user, token=None)

    assert off.status_code == 409 and off.json()["detail"]["code"] == "FEE_NOT_REQUIRED"
    assert waived.status_code == 409 and waived.json()["detail"]["code"] == "FEE_NOT_REQUIRED"


def test_a_super_admin_can_waive_the_fee_with_a_reason_and_it_is_in_the_history(vw):
    fee(vw)
    user = applicant(vw)
    app_id = application_id(vw, user)

    short = root(vw).post(f"{P}/applications/{app_id}/verification-fee/waive", json={"reason": "ok"})
    waived = root(vw).post(f"{P}/applications/{app_id}/verification-fee/waive", json={"reason": "Referred by a partner hospital"})

    assert short.status_code == 422 and waived.status_code == 200 and waived.json()["state"] == "waived" and waived.json()["waived_reason"] == "Referred by a partner hospital"
    assert submit(vw, user).status_code == 200
    assert vw.as_user(user).post(f"{P}/applications/{app_id}/verification-fee/waive", json={"reason": "Please waive it"}).status_code == 403
    event = vw.db.query(PhysicianApplicationEvent).filter_by(action="verification_fee_waived").one()
    assert event.note == "Referred by a partner hospital" and event.actor_role == "super_admin"


def test_a_paid_fee_cannot_be_waived(vw):
    fee(vw)
    user = applicant(vw)
    assert pay_fee(vw, user).status_code == 200

    resp = root(vw).post(f"{P}/applications/{application_id(vw, user)}/verification-fee/waive", json={"reason": "Changed our mind"})

    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "FEE_ALREADY_PAID"


def test_a_country_or_profession_on_the_waiver_list_pays_nothing(vw):
    fee(vw, waived_countries=["IN"])
    user = applicant(vw)

    state = vw.as_user(user).get(f"{P}/applications/me/verification-fee").json()

    assert state["state"] == "waived" and "IN" in state["waived_reason"] and submit(vw, user).status_code == 200

    fee(vw, waived_countries=[], waived_professions=["coach"])
    physician = applicant(vw, registration_number="KA-54321")
    assert vw.as_user(physician).get(f"{P}/applications/me/verification-fee").json()["state"] == "unpaid"
    fee(vw, waived_countries=[], waived_professions=["physician"])
    waived = applicant(vw, registration_number="KA-67890")
    state = vw.as_user(waived).get(f"{P}/applications/me/verification-fee").json()
    assert state["state"] == "waived" and "physician" in state["waived_reason"]


def test_a_fee_collected_before_approval_lets_the_applicant_submit_but_not_be_approved_until_paid(vw):
    fee(vw, collect_before="approval")
    user = applicant(vw)
    assert submit(vw, user).status_code == 200
    app_id = application_id(vw, user)

    blocked = root(vw).post(f"{P}/applications/{app_id}/approve")
    assert pay_fee(vw, user).status_code == 200
    approved = root(vw).post(f"{P}/applications/{app_id}/approve")

    assert blocked.status_code == 402 and blocked.json()["detail"]["code"] == "VERIFICATION_FEE_REQUIRED"
    assert approved.status_code == 200 and approved.json()["status"] == "approved"


def test_an_application_already_submitted_before_the_fee_existed_is_still_approved(vw):
    user = applicant(vw)
    assert submit(vw, user).status_code == 200
    fee(vw)                                                                                 # collected before submit: nothing is owed at approval

    approved = root(vw).post(f"{P}/applications/{application_id(vw, user)}/approve")

    assert approved.status_code == 200


def test_a_refunded_fee_is_not_asked_for_again(vw):
    fee(vw)
    user = applicant(vw)
    assert pay_fee(vw, user).status_code == 200
    payment = vw.db.query(Payment).one()

    from app.services import payment_payables

    payment_payables.on_refunded(vw.db, payment, True)
    vw.db.commit()
    state = vw.as_user(user).get(f"{P}/applications/me/verification-fee").json()

    assert state["state"] == "refunded" and state["required"] is False and submit(vw, user).status_code == 200


def test_the_fee_appears_in_the_payment_reports_under_its_own_purchase_type(vw):
    fee(vw)
    user = applicant(vw)
    assert pay_fee(vw, user).status_code == 200

    only = root(vw).get("/payment-reports/overview", params={"purchase_type": "provider_verification"}).json()
    carts = root(vw).get("/payment-reports/overview", params={"purchase_type": "cart_order"}).json()

    assert only["payments"]["total"] == 1 and carts["payments"]["total"] == 0
