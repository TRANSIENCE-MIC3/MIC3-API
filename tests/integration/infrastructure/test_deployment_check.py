"""Real migrated persistence plus simulated object storage for delivery checks."""
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from mic3_api.infrastructure.persistence.execution import Run, RunArtifact, OutboxEvent
from mic3_api.infrastructure.persistence.run_inspection import SqlAlchemyRunInspection

from scripts import deployment_check as check


def test_submit_uses_atomic_application_path_and_distinct_runs(migrated_engine, capsys):
    with Session(migrated_engine) as session:
        first = check.register_and_submit(session, 'example.test/api@sha256:'+'a'*64)
        second = check.register_and_submit(session, 'example.test/api@sha256:'+'a'*64)
        assert first != second
        with session.begin():
            assert session.get(Run, first).reuse_requested is False
        result = SqlAlchemyRunInspection(session).show(first)
        assert result['status'] == 'queued' and result['requested_by'] is None
        assert [event['event_type'] for event in result['events']] == ['run.requested']
        assert str(first) in capsys.readouterr().out


def test_inspected_result_verifies_against_storage(migrated_engine):
    with Session(migrated_engine) as session:
        run_id = check.register_and_submit(session, 'example.test/api@sha256:'+'a'*64)
        with session.begin():
            run = session.get(Run, run_id)
            run.status = "succeeded"
            run.accepted_at = datetime.now(timezone.utc)
            run.job_uid = "job-uid"
            session.add(RunArtifact(run_id=run_id, bucket="bucket",
                object_key=f"model/sha256-digest/{run_id}/outputs/result.txt", size_bytes=len(check.EXPECTED)))
            for event in session.scalars(select(OutboxEvent)):
                event.published_at = datetime.now(timezone.utc)
            session.add(OutboxEvent(run_id=run_id, event_type="run.succeeded", published_at=datetime.now(timezone.utc)))
        result = SqlAlchemyRunInspection(session).show(run_id)
        storage = Mock()
        storage.get_object.return_value = {"Body": BytesIO(check.EXPECTED)}
        assert check.verify_result(result, storage, "bucket")


def test_timeout_preserves_queued_run(migrated_engine):
    with Session(migrated_engine) as session:
        run_id = check.register_and_submit(session, 'example.test/api@sha256:'+'a'*64)
        store = SqlAlchemyRunInspection(session)
        times = iter([0, 0, 1, 2])
        with pytest.raises(TimeoutError):
            check.wait_for_run(lambda: store.show(run_id), Mock(), 'bucket', timeout=1,
                               clock=lambda: next(times), sleep=lambda _: None)
        result = store.show(run_id)
        assert result['status'] == 'queued' and len(result['events']) == 1
