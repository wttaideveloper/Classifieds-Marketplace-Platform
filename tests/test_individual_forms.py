"""Configurable, versioned onboarding forms for individual providers: the builder, assignment, what an applicant is shown, and what submit enforces."""
from io import BytesIO

import pytest

from app.api.v1.endpoints import onboarding_form as form_endpoints
from app.core.dependencies import get_optional_current_user
from app.db.database import get_db
from app.models.onboarding_form_model import OnboardingForm, OnboardingFormField, OnboardingFormSection
from tests.test_physician_onboarding import P, form, new_user, ph, w  # noqa: F401
from tests.test_provider_identity import PDF, approve, doc, on, physician_form, save, submit, verify  # noqa: F401

F = "/api/v1/onboarding-forms"
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64


def png() -> bytes:
    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (4, 4), "red").save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def fb(on):  # noqa: F811
    on.db.autoflush = False              # as SessionLocal is configured
    app = on.client.app
    app.include_router(form_endpoints.router, prefix=F)
    current = app.dependency_overrides[get_db]

    def session():                      # like production: what a refused request did not commit is thrown away
        try:
            yield current()
        finally:
            current().rollback()

    app.dependency_overrides[get_db] = session
    on.anonymous = False
    from app.core.dependencies import get_current_user

    app.dependency_overrides[get_optional_current_user] = lambda: None if on.anonymous else app.dependency_overrides[get_current_user]()
    return on


def core(key, **extra):
    return {"source": "core", "core_key": key, **extra}


def custom(key, renderer="text", **extra):
    return {"source": "custom", "stable_key": key, "label": key.replace("_", " ").title(), "renderer": renderer, **extra}


def options(*values):
    return [{"value": v, "label": v.title()} for v in values]


def body(fields, *, name="Global form", scope="global", **extra):
    return {"name": name, "registration_type": "individual", "scope": scope,
            "sections": [{"stable_key": "about", "label": "About you", "fields": fields}], **extra}


def admin(fb):
    return fb.as_user(fb.people.root)


def create(fb, fields, **extra):
    resp = admin(fb).post(f"{F}/", json=body(fields, **extra))
    assert resp.status_code == 201, resp.text
    return resp.json()


def publish(fb, form_id, expect=200):
    resp = admin(fb).put(f"{F}/{form_id}/publish")
    assert resp.status_code == expect, resp.text
    return resp.json()


def published(fb, fields, **extra):
    made = create(fb, fields, **extra)
    return made["id"], publish(fb, made["id"])["version_id"]


def active(fb, user, **params):
    resp = fb.as_user(user).get(f"{P}/form-configuration/active", params={"profession": "physician", "country": "IN", **params})
    assert resp.status_code == 200, resp.text
    return resp.json()


def keys(runtime):
    return [f["core_key"] or f["stable_key"] for s in runtime["sections"] for f in s["fields"]]


def field(runtime, key):
    return next(f for s in runtime["sections"] for f in s["fields"] if key in (f["core_key"], f["stable_key"]))


def missing(response):
    return {m["field"] for m in response.json()["detail"]["errors"]}


def upload_custom(fb, user, version_id, field_id, data, name):
    return fb.as_user(user).post(f"{P}/documents", files={"file": (name, data, "application/octet-stream")},
                                 data={"kind": "custom", "form_configuration_version_id": version_id, "field_id": field_id})


# ---------------------------------------------------------------- who may build

def test_only_a_super_admin_builds_or_reads_an_individual_form(fb):
    made = create(fb, [core("full_name"), custom("note", composite_config={"frontend_settings": {"content_visibility": "admin_only"}})])

    for user in (new_user(), fb.people.admin):
        fb.as_user(user)
        assert fb.client.post(f"{F}/", json=body([core("full_name")])).status_code == 403
        assert fb.client.put(f"{F}/{made['id']}", json=body([core("full_name")])).status_code == 403
        assert fb.client.put(f"{F}/{made['id']}/publish").status_code == 403
        assert fb.client.delete(f"{F}/{made['id']}").status_code == 403
        assert fb.client.get(f"{F}/{made['id']}").status_code == 404
        assert fb.client.get(f"{F}/").json()["items"] == []
        assert fb.client.get(f"{F}/{made['id']}/versions").status_code == 403

    fb.anonymous = True
    assert fb.client.get(f"{F}/{made['id']}").status_code == 404
    assert fb.client.get(f"{F}/").json()["items"] == []
    fb.anonymous = False
    assert admin(fb).get(f"{F}/{made['id']}").json()["lifecycle"] == "draft"


def test_the_builder_offers_fourteen_types_and_the_core_fields(fb):
    types = admin(fb).get(f"{F}/field-types").json()
    assert {t["renderer"] for t in types} == {"text", "rich_text", "textarea", "dropdown", "radio", "checkbox", "multiselect", "number", "date", "time",
                                             "url", "image", "file", "video", "tags"}
    core_keys = {c["core_key"] for c in admin(fb).get(f"{F}/core-fields").json()}
    assert {"full_name", "email", "country", "profession", "license_number", "personal_id_number", "linkedin_url", "bio", "years_experience",
            "domain", "pillar", "specialty"} <= core_keys


def test_every_type_and_its_alias_is_accepted_and_bad_definitions_are_named(fb):
    fields = [custom(f"f_{r}", r, options=options("a", "b") if r in ("select", "radio", "multiselect") else [])
              for r in ("text", "rich_text", "textarea", "select", "radio", "checkbox", "multiselect", "number", "date", "time", "url", "media_upload",
                        "file_upload", "video", "tags")]
    made = create(fb, fields)
    assert [f["renderer"] for f in made["sections"][0]["fields"]][3] == "dropdown"
    assert {f["renderer"] for f in made["sections"][0]["fields"]} >= {"image", "file"}

    bad = admin(fb).post(f"{F}/", json=body([
        custom("a", "dropdown"), custom("b", "slider"), custom("c", "number", validation={"max_length": 3}), custom("email"),
        core("shoe_size"), custom("d"), custom("d")]))

    assert bad.status_code == 422
    assert {e["code"] for e in bad.json()["detail"]["errors"]} == {"REQUIRED", "INVALID_RENDERER", "INVALID_RULE", "INVALID_KEY", "UNKNOWN_CORE_KEY",
                                                                   "DUPLICATE_KEY"}


# ---------------------------------------------------------------- versions and lifecycle

def test_a_published_version_never_changes(fb):
    form_id, first = published(fb, [core("full_name"), custom("clinic_name")])

    edited = admin(fb).put(f"{F}/{form_id}", json=body([core("full_name"), custom("clinic_name", label="Clinic", required=True)])).json()

    assert edited["current_version"] == 1 and edited["has_unpublished_changes"] and edited["draft_version"]["version"] == 2
    assert edited["published_version"]["id"] == first and edited["published_version"]["sections"][0]["fields"][1]["label"] == "Clinic Name"
    assert edited["draft_version"]["sections"][0]["fields"][1]["id"] == edited["published_version"]["sections"][0]["fields"][1]["id"]
    assert active(fb, new_user())["version_id"] == first

    second = publish(fb, form_id)

    assert second["version"] == 2 and active(fb, new_user())["version_id"] == second["version_id"]
    versions = admin(fb).get(f"{F}/{form_id}/versions").json()
    assert [(v["version"], v["status"]) for v in versions] == [(2, "published"), (1, "superseded")]
    assert versions[1]["sections"][0]["fields"][1]["label"] == "Clinic Name"
    actions = [a["action"] for a in admin(fb).get(f"{F}/{form_id}/audit").json()]
    assert actions.count("published") == 2 and "draft_updated" in actions and "created" in actions


def test_review_deactivate_retire_restore_and_delete(fb):
    made = create(fb, [core("full_name")], status="in_review")
    assert made["status"] == "in_review" and made["lifecycle"] == "in_review"
    form_id = made["id"]
    publish(fb, form_id)

    assert admin(fb).put(f"{F}/{form_id}/unpublish").json()["is_active"] is False
    assert active(fb, new_user())["source"] == "default"
    assert admin(fb).put(f"{F}/{form_id}/activate").json()["lifecycle"] == "active"
    assert admin(fb).put(f"{F}/{form_id}/retire").json()["lifecycle"] == "retired"
    assert publish(fb, form_id, expect=409)["detail"]["code"] == "FORM_RETIRED"
    assert admin(fb).put(f"{F}/{form_id}/restore").json()["lifecycle"] == "inactive"
    assert admin(fb).delete(f"{F}/{form_id}").json()["status"] == "archived"
    assert admin(fb).get(f"{F}/{form_id}").status_code == 404


def test_publishing_refuses_a_form_that_could_not_work(fb):
    hidden = {"frontend_settings": {"content_visibility": "admin_only"}}
    loop = lambda other: {"frontend_settings": {"visibility": {"field_key": other, "operator": "has_value"}}}
    made = create(fb, [core("email", composite_config=hidden), custom("a", composite_config=loop("b")), custom("b", composite_config=loop("a")),
                       custom("c", composite_config=loop("nothing")), custom("d", required=True, composite_config=hidden)])

    errors = publish(fb, made["id"], expect=422)["detail"]["errors"]

    assert {e["code"] for e in errors} == {"ALWAYS_REQUIRED", "CIRCULAR_VISIBILITY", "UNKNOWN_FIELD_KEY", "INVALID"}


# ---------------------------------------------------------------- which form applies

def test_the_most_specific_form_wins_and_without_one_the_built_in_fields_are_used(fb):
    user = new_user()
    nothing = active(fb, user)
    assert nothing["source"] == "default" and nothing["version_id"] is None
    assert {"full_name", "specialty", "license_number", "license_document"} <= set(keys(nothing))

    published(fb, [core("full_name"), custom("global_q")])
    published(fb, [core("full_name"), custom("any_country_q")], name="Physicians", scope="selective", assignment={"profession_codes": ["physician"]})
    published(fb, [core("full_name"), custom("india_q")], name="Physicians in India", scope="selective",
              assignment={"profession_codes": ["physician"], "country_codes": ["in"]})
    published(fb, [core("full_name"), custom("cardio_q")], name="Indian cardiologists", scope="selective",
              assignment={"profession_codes": ["physician"], "country_codes": ["IN"], "specialty_codes": ["cardiology"]})

    assert active(fb, user)["name"] == "Physicians in India"
    assert active(fb, user, specialty="Cardiology")["name"] == "Indian cardiologists"
    assert active(fb, user, country="US")["name"] == "Physicians"
    assert active(fb, user, profession="dietitian")["name"] == "Global form"


def test_two_forms_cannot_be_active_for_the_same_applicants(fb):
    published(fb, [core("full_name")])
    second = create(fb, [core("full_name")], name="Another global")
    assert publish(fb, second["id"], expect=409)["detail"]["code"] == "ASSIGNMENT_CONFLICT"

    empty = create(fb, [core("full_name")], name="Selective", scope="selective")
    assert publish(fb, empty["id"], expect=422)["detail"]["code"] == "ASSIGNMENT_REQUIRED"
    assigned = admin(fb).put(f"{F}/{empty['id']}/assignments", json={"profession_codes": ["physician", "coach"]})
    assert assigned.json()["assignment"]["profession_codes"] == ["coach", "physician"]
    publish(fb, empty["id"])

    clash = create(fb, [core("full_name")], name="Coaches", scope="selective", assignment={"profession_codes": ["coach"]})
    assert publish(fb, clash["id"], expect=409)["detail"]["conflicting_configuration_id"] == empty["id"]
    unknown = admin(fb).put(f"{F}/{clash['id']}/assignments", json={"profession_codes": ["astronaut"]})
    assert unknown.status_code == 422 and unknown.json()["detail"]["code"] == "UNKNOWN_PROFESSION"


def test_the_applicants_form_hides_admin_fields_and_keeps_what_the_rules_require(fb):
    published(fb, [
        core("full_name"), core("license_number", required=False, composite_config={"frontend_settings": {"content_visibility": "admin_only"}}),
        custom("internal_note", composite_config={"frontend_settings": {"content_visibility": "admin_only"}}), custom("off", is_enabled=False),
        custom("hello", help_text="Hi")])

    shown = active(fb, new_user())

    assert "internal_note" not in keys(shown) and "off" not in keys(shown) and "hello" in keys(shown)
    assert field(shown, "license_number")["required"] and field(shown, "license_number")["system_required"]
    assert field(shown, "license_document")["system_added"] and field(shown, "registration_expires_on")["required"]
    assert "license_number" in shown["platform_required"]


# ---------------------------------------------------------------- saving and submitting

def filled(fb, user, **extra):
    return {**physician_form(fb, user), **extra}


def test_submit_asks_for_the_forms_required_fields_and_checks_their_rules(fb):
    _, version = published(fb, [
        core("full_name"), core("bio", required=True, validation={"min_length": 10}), core("qualification", required=False),
        core("domain", required=True, renderer="dropdown", options=options("fitness", "mind")),
        custom("clinic_name", required=True, validation={"min_length": 3}), custom("seats", "number", validation={"min": 1, "max": 9}),
        custom("modes", "multiselect", options=options("online", "clinic"), required=True), custom("agree", "checkbox", required=True),
        custom("skills", "tags", validation={"max": 2}), custom("about", "rich_text")])
    user = new_user()
    data = filled(fb, user)
    del data["qualification"]
    assert save(fb, user, **data).status_code == 200

    refused = submit(fb, user)

    assert missing(refused) == {"bio", "domain", "custom.clinic_name", "custom.modes", "custom.agree"}

    bad = save(fb, user, form_configuration_version_id=version, bio="short", domain="space", custom_values=[
        {"stable_key": "clinic_name", "value": "ab"}, {"stable_key": "seats", "value": 12}, {"stable_key": "modes", "value": ["moon"]},
        {"stable_key": "agree", "value": False}, {"stable_key": "skills", "value": ["a", "b", "c"]}])
    assert bad.status_code == 200, bad.text                      # a draft keeps what was typed; submit is what checks it
    assert missing(submit(fb, user)) == {"bio", "domain", "custom.clinic_name", "custom.seats", "custom.modes", "custom.agree", "custom.skills"}

    wrong_shape = save(fb, user, custom_values=[{"stable_key": "agree", "value": "yes"}, {"stable_key": "nope", "value": "x"}])
    assert wrong_shape.status_code == 422 and {e["code"] for e in wrong_shape.json()["detail"]["errors"]} == {"INVALID_TYPE", "UNKNOWN_CUSTOM_FIELD"}

    good = save(fb, user, bio="Twelve years in cardiology", domain="mind", custom_values=[
        {"stable_key": "clinic_name", "value": "Heart Care"}, {"stable_key": "seats", "value": 3}, {"stable_key": "modes", "value": ["online"]},
        {"stable_key": "agree", "value": True}, {"stable_key": "about", "value": '<p onclick="x()">Hi</p><script>alert(1)</script>'}])
    assert good.json()["can_submit"], good.json()["missing"]
    done = submit(fb, user)

    assert done.status_code == 200, done.text
    saved = done.json()
    assert saved["form_configuration_version_id"] == version and saved["domain"] == "mind"
    answers = {v["stable_key"]: v["value"] for v in saved["custom_values"]}
    assert answers["seats"] == 3 and answers["modes"] == ["online"] and answers["about"] == "<p>Hi</p>"
    assert all(v["field_id"] for v in saved["custom_values"])


def test_a_hidden_conditional_field_is_not_required_and_its_old_answer_is_dropped(fb):
    published(fb, [
        core("full_name"), custom("has_clinic", "radio", options=options("yes", "no"), required=True),
        custom("clinic_name", required=True, composite_config={"frontend_settings": {
            "visibility": {"field_key": "has_clinic", "operator": "equals", "value": "yes"}}})])
    user = new_user()
    save(fb, user, **filled(fb, user), custom_values=[{"stable_key": "has_clinic", "value": "yes"}])
    assert missing(submit(fb, user)) == {"custom.clinic_name"}

    save(fb, user, custom_values=[{"stable_key": "has_clinic", "value": "no"}, {"stable_key": "clinic_name", "value": "Old"}])
    done = submit(fb, user)

    assert done.status_code == 200, done.text
    assert [v["stable_key"] for v in done.json()["custom_values"]] == ["has_clinic"]


def test_a_form_cannot_switch_off_the_licence_rules(fb):
    published(fb, [core("full_name")])
    user = new_user()
    save(fb, user, country="IN")

    wanted = missing(submit(fb, user))

    assert {"registration_number", "registration_authority", "license_document_url", "registration_expires_on"} <= wanted
    assert not {"phone", "specialty", "qualification"} & wanted             # the form does not ask for these


def test_an_application_stays_on_the_version_it_was_filled_with(fb):
    form_id, first = published(fb, [core("full_name"), custom("clinic_name", required=True)])
    drafting, late = new_user(), new_user("Late Person")
    save(fb, drafting, **filled(fb, drafting), form_configuration_version_id=first, custom_values=[{"stable_key": "clinic_name", "value": "A"}])
    admin(fb).put(f"{F}/{form_id}", json=body([core("full_name"), custom("clinic_name", required=True), custom("new_question", required=True)]))
    second = publish(fb, form_id)["version_id"]

    stale = save(fb, late, country="IN", form_configuration_version_id=first)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "FORM_VERSION_OUTDATED"
    assert stale.json()["detail"]["expected_version_id"] == second

    done = submit(fb, drafting)

    assert done.status_code == 200, done.text                     # started before the change, so not asked the new question
    application = done.json()
    assert application["form_configuration_version_id"] == first
    verify(fb, application["id"])
    admin(fb).delete(f"{F}/{form_id}")
    assert approve(fb, application["id"]).status_code == 200
    locked = admin(fb).get(f"{P}/applications/{application['id']}/form-configuration").json()
    assert locked["version_id"] == first and keys(locked) == ["full_name", "clinic_name"]
    assert fb.as_user(new_user()).get(f"{P}/applications/{application['id']}/form-configuration").status_code == 404
    assert fb.as_user(drafting).get(f"{P}/applications/{application['id']}/form-configuration").status_code == 200


def test_a_version_of_another_form_cannot_be_used_to_skip_questions(fb):
    _, lax = published(fb, [core("full_name")], name="Coaches", scope="selective", assignment={"profession_codes": ["coach"]})
    published(fb, [core("full_name"), custom("strict", required=True)])
    user = new_user()

    resp = save(fb, user, country="IN", form_configuration_version_id=lax)

    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "FORM_VERSION_MISMATCH"
    save(fb, user, **filled(fb, user))
    assert "custom.strict" in missing(submit(fb, user))           # left out altogether, the form still applies


def test_without_a_published_form_nothing_changes(fb):
    user = new_user()
    assert save(fb, user, **filled(fb, user)).status_code == 200
    refused = save(fb, user, custom_values=[{"stable_key": "x", "value": "y"}])
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "NO_ONBOARDING_FORM"

    done = submit(fb, user)

    assert done.status_code == 200, done.text
    assert done.json()["form_configuration_version_id"] is None and done.json()["custom_values"] == []


# ---------------------------------------------------------------- uploads

def test_custom_files_are_checked_by_content_and_the_fields_policy(fb):
    _, version = published(fb, [
        core("full_name"), custom("photos", "image", validation={"max": 2}), custom("intro", "video", required=True),
        custom("letter", "file", composite_config={"frontend_settings": {"upload": {"allowed_mime_types": ["application/pdf"], "max_file_size_mb": 0.001}}})])
    user, stranger = new_user(), new_user("Stranger")

    photo = upload_custom(fb, user, version, "photos", png(), "me.png")
    clip = upload_custom(fb, user, version, "intro", MP4, "intro.mp4")
    assert photo.status_code == 201 and clip.status_code == 201, (photo.text, clip.text)
    assert clip.json()["content_type"] == "video/mp4" and clip.json()["kind"] == "custom"
    assert upload_custom(fb, user, version, "intro", png(), "fake.mp4").status_code == 422
    assert upload_custom(fb, user, version, "letter", png(), "a.pdf").status_code == 422
    assert upload_custom(fb, user, version, "letter", PDF + b"0" * 2000, "big.pdf").status_code == 413
    assert upload_custom(fb, user, version, "full_name", PDF, "a.pdf").json()["detail"]["code"] == "NOT_AN_UPLOAD_FIELD"
    assert fb.as_user(user).post(f"{P}/documents", files={"file": ("a.mp4", MP4, "video/mp4")}, data={"kind": "license"}).status_code == 422

    save(fb, user, **filled(fb, user))
    not_mine = save(fb, stranger, country="IN", custom_values=[{"stable_key": "intro", "value": clip.json()["id"]}])
    assert not_mine.status_code == 422 and not_mine.json()["detail"]["errors"][0]["code"] == "INVALID_DOCUMENT"
    wrong_field = save(fb, user, custom_values=[{"stable_key": "intro", "value": photo.json()["id"]}])
    assert wrong_field.status_code == 422
    save(fb, user, custom_values=[{"stable_key": "intro", "value": clip.json()["id"]}, {"stable_key": "photos", "value": [photo.json()["id"]]}])
    done = submit(fb, user)

    assert done.status_code == 200, done.text
    assert {clip.json()["id"], photo.json()["id"]} <= {d["id"] for d in done.json()["documents"]}
    link = admin(fb).get(f"{P}/documents/{clip.json()['id']}/link").json()["url"]
    part = fb.client.get(link, headers={"Range": "bytes=4-7"})
    assert part.status_code == 206 and part.content == b"ftyp" and part.headers["content-range"] == f"bytes 4-7/{len(MP4)}"
    assert fb.client.get(link).content == MP4


# ---------------------------------------------------------------- earlier forms keep working

def test_enterprise_forms_work_as_before_and_stay_readable_without_signing_in(fb):
    payload = {"name": "Business", "registration_type": "enterprise", "enterprise_type": "Fitness", "status": "draft",
               "sections": [{"title": "Info", "order": 1, "fields": [{"label": "Name", "field_key": "legal_name", "field_type": "text", "order": 1}]}]}
    made = admin(fb).post(f"{F}/", json=payload)
    assert made.status_code == 201, made.text
    form_id = made.json()["id"]
    assert made.json()["sections"][0]["fields"][0]["field_key"] == "legal_name" and "scope" not in made.json()

    assert admin(fb).put(f"{F}/{form_id}", json={**payload, "name": "Business 2"}).json()["name"] == "Business 2"
    assert admin(fb).put(f"{F}/{form_id}/publish").json()["status"] == "published"
    fb.anonymous = True
    assert fb.client.get(f"{F}/{form_id}").json()["name"] == "Business 2"
    assert [i["id"] for i in fb.client.get(f"{F}/").json()["items"]] == [form_id]
    fb.anonymous = False
    assert admin(fb).put(f"{F}/{form_id}/unpublish").json()["status"] == "draft"
    assert admin(fb).post(f"{F}/{form_id}/duplicate", json={"name": "Copy"}).status_code == 201
    switched = admin(fb).put(f"{F}/{form_id}", json=body([core("full_name")]))
    assert switched.status_code == 409 and switched.json()["detail"]["code"] == "REGISTRATION_TYPE_IMMUTABLE"
    assert admin(fb).delete(f"{F}/{form_id}").json()["status"] == "inactive"
    assert active(fb, new_user())["source"] == "default"


def test_an_individual_form_from_the_earlier_builder_opens_as_a_draft(fb):
    old = OnboardingForm(name="Old individual", entity_type="enterprise", registration_type="individual", status="draft")
    section = OnboardingFormSection(title="Basics", order=1)
    section.fields.append(OnboardingFormField(label="Full name", field_key="full_name", field_type="text", order=1, required=True))
    section.fields.append(OnboardingFormField(label="Clinic", field_key="Clinic-Name", field_type="text", order=2))
    old.sections.append(section)
    fb.db.add(old)
    fb.db.commit()

    opened = admin(fb).get(f"{F}/{old.id}").json()

    assert [(f["source"], f["core_key"] or f["stable_key"]) for f in opened["sections"][0]["fields"]] == [("core", "full_name"), ("custom", "clinic_name")]
    assert active(fb, new_user())["source"] == "default"
    publish(fb, str(old.id))
    assert "clinic_name" in keys(active(fb, new_user()))


def test_answers_from_another_form_are_not_trusted(fb):
    published(fb, [core("full_name"), custom("shared", required=True)])
    published(fb, [core("full_name"), custom("shared", "checkbox", required=True), custom("other", required=True)], name="Coaches", scope="selective",
              assignment={"profession_codes": ["coach"]})
    user = new_user()
    save(fb, user, country="IN", custom_values=[{"stable_key": "shared", "value": "typed as text"}])

    moved = save(fb, user, profession="coach").json()

    assert moved["form_configuration_version_id"] == active(fb, user, profession="coach")["version_id"]
    assert {"custom.shared", "custom.other"} <= {m["field"] for m in moved["missing"]}


def test_the_body_is_read_by_registration_type(fb):
    made = create(fb, [core("full_name"), custom("note")])

    renamed = admin(fb).put(f"{F}/{made['id']}", json={"name": "Renamed", "registration_type": "individual"})

    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Renamed" and len(renamed.json()["sections"][0]["fields"]) == 2            # sections left out are kept
    assert [e["loc"] for e in admin(fb).post(f"{F}/", json={"registration_type": "enterprise"}).json()["detail"]] == [["body", "name"]]
    assert [e["loc"] for e in admin(fb).post(f"{F}/", json={"registration_type": "individual"}).json()["detail"]] == [["body", "name"]]
    empty = admin(fb).post(f"{F}/", json={"name": "Blank", "registration_type": "individual"})
    assert empty.status_code == 201 and empty.json()["lifecycle"] == "draft"


def test_text_typed_on_another_form_is_cleaned_before_it_is_shown_as_rich_text(fb):
    published(fb, [core("full_name"), custom("story")])
    published(fb, [core("full_name"), custom("story", "rich_text")], name="Cardiology", scope="selective",
              assignment={"profession_codes": ["physician"], "specialty_codes": ["cardiology"]})
    user = new_user()
    data = filled(fb, user, specialty="Surgery")
    save(fb, user, **data, custom_values=[{"stable_key": "story", "value": '<img src=x onerror="alert(1)"><b>Hi</b>'}])

    moved = save(fb, user, specialty="Cardiology").json()
    done = submit(fb, user)

    assert "onerror" not in moved["custom_values"][0]["value"]
    assert done.status_code == 200, done.text
    assert "onerror" not in done.json()["custom_values"][0]["value"] and "<b>Hi</b>" in done.json()["custom_values"][0]["value"]
