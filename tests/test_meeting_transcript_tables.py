"""The transcript tables: the migration builds exactly what the models describe, and a transcript takes its segments with it."""
import importlib.util
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.orm import Session

from app.models.meeting_model import MeetingTranscript, MeetingTranscriptSegment

MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "a8b2f6d0e5a7_meeting_transcript_tables.py"
MODELS = (MeetingTranscript, MeetingTranscriptSegment)


def migrated():
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
    spec = importlib.util.spec_from_file_location("transcript_migration", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    return engine


def test_the_migration_matches_the_models():
    found = inspect(migrated())
    for model in MODELS:
        table = model.__table__
        assert {c["name"]: c["nullable"] for c in found.get_columns(table.name)} == {c.name: c.nullable for c in table.columns}, table.name
        assert {i["name"] for i in found.get_indexes(table.name)} == {i.name for i in table.indexes}, table.name


def test_deleting_a_transcript_deletes_what_was_said():
    with Session(migrated()) as db:
        transcript = MeetingTranscript(tenant_id=uuid4(), resource_type="event", resource_id=uuid4(), provider="zoom", provider_meeting_id="1", started_at=datetime(2027, 1, 5, 10))
        db.add(transcript)
        db.flush()
        db.add(MeetingTranscriptSegment(transcript_id=transcript.id, position=0, text="encrypted"))
        db.commit()

        db.delete(transcript)
        db.commit()

        assert db.query(MeetingTranscriptSegment).count() == 0
