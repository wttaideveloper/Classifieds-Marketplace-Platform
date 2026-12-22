"""Individual providers: who is told what, the delivery records and e-mail retries, the reviewer's sendable reason, the approval / reinstatement
checks and the audit trail. E-mail and the platform feed are faked: nothing leaves the process."""
import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.core.config import settings
from app.models.notification_model import NotificationLog
from app.models.payment_model import Payment, PaymentTransaction
from app.models.physician_model import PhysicianApplication, ProviderNotificationAttempt
from app.services import provider_notifications
from tests.test_physician_onboarding import P, ph  # noqa: F401
from tests.test_provider_identity import PAN, approve, doc, new_user, on, physician_form, save, sent, submit, submitted_physician, verify  # noqa: F401
from tests.test_service_bookings import w  # noqa: F401


def attempts(c, **where):
    c.db.expire_all()
    return c.db.query(ProviderNotificationAttempt).filter_by(**where).order_by(ProviderNotificationAttempt.created_at).all()


def application(c, app_id) -> PhysicianApplication:
    c.db.expire_all()
    return c.db.get(PhysicianApplication, UUID(app_id))


def approved(on):
    user, app = submitted_physician(on)
    verify(on, app["id"])
    assert approve(on, app["id"]).status_code == 200
    return user, app


def review(c, app_id, action, **body):
    return c.as_user(c.people.root).post(f"{P}/applications/{app_id}/{action}", json=body)


def test_platform_admins_are_emailed_about_a_new_application_and_it_is_recorded(on, sent, monkeypatch):
    monkeypatch.setattr("app.services.event_notification_service.resolve_platform_admin_emails", lambda token=None: ["root@platform.test"])
    monkeypatch.setattr(settings, "PROVIDER_ADMIN_ALERT_EMAILS", " Ops@platform.test ,root@platform.test")

    user, app = submitted_physician(on)

    assert sorted(to for to, _, _ in sent["mail"]) == ["meera@example.test", "ops@platform.test", "root@platform.test"]
    rows = attempts(on, event_type="provider_application_queued")
    assert {(r.recipient_email, r.channel, r.result, r.attempt, r.actor_role) for r in rows} == {
        ("ops@platform.test", "email", "sent", 1, "applicant"), ("root@platform.test", "email", "sent", 1, "applicant")}
    assert {r.actor_id for r in rows} == {UUID(user["id"])}


def test_a_failed_email_is_retried_with_a_growing_wait_and_then_given_up(on, sent, monkeypatch):
    outcomes = []
    monkeypatch.setattr(provider_notifications, "_send_email", lambda to, title, message: outcomes.pop(0) if outcomes else "failed")
    monkeypatch.setattr(settings, "PROVIDER_EMAIL_MAX_ATTEMPTS", 3)
    submitted_physician(on)

    now = datetime.utcnow()
    assert provider_notifications.retry_failed_emails(on.db, now=now) == 0                       # too soon
    assert provider_notifications.retry_failed_emails(on.db, now=now + timedelta(minutes=6)) == 1
    assert provider_notifications.retry_failed_emails(on.db, now=now + timedelta(minutes=8)) == 0  # second wait is ten minutes
    assert provider_notifications.retry_failed_emails(on.db, now=now + timedelta(hours=1)) == 1
    assert provider_notifications.retry_failed_emails(on.db, now=now + timedelta(days=2)) == 0     # three attempts in all

    rows = attempts(on, event_type="provider_application_submitted", channel="email")
    assert [(r.attempt, r.result) for r in rows] == [(1, "failed"), (2, "failed"), (3, "failed")] and rows[0].error


def test_a_retry_that_works_is_not_sent_again_and_no_smtp_account_is_not_retried(on, sent, monkeypatch):
    outcomes = ["failed"]
    monkeypatch.setattr(provider_notifications, "_send_email", lambda to, title, message: outcomes.pop(0) if outcomes else "sent")
    submitted_physician(on)
    later = datetime.utcnow() + timedelta(days=1)
    assert [provider_notifications.retry_failed_emails(on.db, now=later) for _ in range(2)] == [1, 0]

    monkeypatch.setattr(provider_notifications, "_send_email", lambda to, title, message: "skipped")
    provider_notifications.deliver(on.db, recipients=[], emails=["a@b.test"], category="x", title="t", message="m", application_id=uuid4(), link="/", key="k-skip")
    assert attempts(on, delivery_key="k-skip")[0].result == "skipped" and provider_notifications.retry_failed_emails(on.db, now=later) == 0


def test_the_feed_channels_are_recorded_per_channel(on, sent, monkeypatch):
    NotificationLog.__table__.create(bind=on.db.get_bind(), checkfirst=True)

    def feed(db, *, user_ids, **kw):
        note = SimpleNamespace(id=uuid4())
        for channel, status in (("in_app", "sent"), ("push", "failed")):
            db.add(NotificationLog(notification_id=note.id, recipient_id=user_ids[0], channel=channel, status=status,
                                   error_message="no device" if status == "failed" else None))
        db.commit()
        return note

    monkeypatch.setattr("app.services.notification_service.create_automatic_notification", feed)
    user, app = submitted_physician(on)

    rows = attempts(on, event_type="provider_application_submitted")
    assert {(r.channel, r.result) for r in rows} == {("in_app", "sent"), ("push", "failed"), ("email", "sent")}
    assert {r.recipient_user_id for r in rows if r.channel != "email"} == {UUID(user["id"])}


@pytest.mark.parametrize("unsafe", ["Licence KA-12345 is unreadable", "ka 12345 again", "See https://example.test/doc", "Your PAN " + PAN,
                                    "Account 98 76 54 32 is wrong", "Mail someone@clinic.test"])
def test_a_reason_with_an_identifier_or_link_is_not_sent_and_nothing_changes(on, sent, unsafe):
    on.as_user(on.people.root).put(f"{P}/countries/IN", json={**on.rule, "requires_personal_id": True})
    user = new_user()
    save(on, user, **physician_form(on, user, personal_id_type="pan", personal_id_number=PAN), personal_id_document_id=doc(on, user, "personal_id"))
    app = submit(on, user).json()
    before = len(sent["mail"])

    refused = review(on, app["id"], "reject", reason="internal", notification_reason=unsafe)

    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "UNSAFE_NOTIFICATION_REASON"
    assert application(on, app["id"]).status == "submitted" and len(sent["mail"]) == before


def test_only_the_sendable_reason_reaches_the_applicant(on, sent):
    _, app = submitted_physician(on)
    done = review(on, app["id"], "request-changes", reason="Licence KA-12345 scan is cut off", notification_reason="The licence scan is cut off; upload it again before 2027-01-31.")
    assert done.status_code == 200
    to, _, message = sent["mail"][-1]
    assert to == "meera@example.test" and "upload it again" in message and "KA-12345" not in message
    row = attempts(on, event_type="provider_application_changes_requested", channel="email")[0]
    assert row.actor_role == "super_admin" and row.actor_id == UUID(on.people.root["id"])


def test_an_expired_personal_id_blocks_reinstatement(on, sent):
    _, app = approved(on)
    assert review(on, app["id"], "suspend", reason="Checking").status_code == 200
    application(on, app["id"]).personal_id_expires_on = datetime.utcnow().date()
    on.db.commit()

    refused = review(on, app["id"], "reinstate")

    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "PERSONAL_ID_EXPIRED"
    assert application(on, app["id"]).status == "suspended"


def test_approval_checks_again_for_a_duplicate_licence(on, sent):
    _, first = submitted_physician(on)
    verify(on, first["id"])
    on.db.execute(sa.text("DROP INDEX uq_physician_one_live_licence"))       # the database refuses duplicates itself; this is the second line
    on.db.execute(sa.text("DROP INDEX uq_physician_one_live_personal_id"))
    original = application(on, first["id"])
    copy = {c.name: getattr(original, c.name) for c in PhysicianApplication.__table__.columns}
    on.db.add(PhysicianApplication(**{**copy, "id": uuid4(), "user_id": uuid4()}))
    on.db.commit()

    refused = approve(on, first["id"])

    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "LICENSE_ALREADY_REGISTERED"


def test_the_audit_trail_is_one_timeline_for_the_super_admin_only(on, sent):
    for model in (Payment, PaymentTransaction):
        model.__table__.create(bind=on.db.get_bind(), checkfirst=True)
    user, app = approved(on)
    record = application(on, app["id"])
    link = on.as_user(on.people.root).get(f"{P}/documents/{record.license_document_id}/link").json()
    assert on.client.get(link["url"]).status_code == 200

    trail = on.as_user(on.people.root).get(f"{P}/applications/{app['id']}/audit", params={"page_size": 200})

    assert trail.status_code == 200, trail.text
    items = trail.json()["items"]
    assert {"application", "document", "notification"} <= {i["source"] for i in items}
    assert {"submitted", "verified", "approved", "uploaded", "link_issued", "viewed", "notification_sent"} <= {i["action"] for i in items}
    assert [i["at"] for i in items] == sorted((i["at"] for i in items), reverse=True) and trail.json()["total"] == len(items)
    only = on.as_user(on.people.root).get(f"{P}/applications/{app['id']}/audit", params={"source": "document"}).json()
    assert only["items"] and {i["source"] for i in only["items"]} == {"document"}
    assert on.as_user(user).get(f"{P}/applications/{app['id']}/audit").status_code == 403


def test_the_migration_creates_the_table_the_model_describes():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "t9e4a7c2d5b1_provider_notification_attempts.py"
    spec = importlib.util.spec_from_file_location("attempts_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE physician_applications (id CHAR(32) PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            built = {c["name"] for c in sa.inspect(connection).get_columns(migration.TABLE)}
            assert built == {c.name for c in ProviderNotificationAttempt.__table__.columns}
            migration.downgrade()
            assert migration.TABLE not in sa.inspect(connection).get_table_names()
