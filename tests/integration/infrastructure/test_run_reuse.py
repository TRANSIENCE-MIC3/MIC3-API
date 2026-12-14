"""Reuse of equivalent runs against PostgreSQL: hits, attachment, propagation and reads."""
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from mic3_api.application.runs.execution import Artifact, ReconcileExecutions
from mic3_api.infrastructure.persistence.execution import OutboxEvent, Run, RunArtifact
from mic3_api.infrastructure.persistence.run_execution import SqlAlchemyExecutions
from mic3_api.infrastructure.persistence.run_queries import SqlAlchemyRunQueries
from tests.integration.factories import accept, other_image_config, queued_run, register, submit


class Inventory:
    """Stands in for S3: whatever the test says is stored."""

    def __init__(self):
        self.objects: dict[str, int] = {}

    def list(self, prefix):
        return tuple(Artifact("bucket", key, size) for key, size in self.objects.items() if key.startswith(prefix))


def accepted(engine, config=None, reuse=True):
    release = register(engine, config)
    with Session(engine) as session:
        run = submit(session, release.id, reuse=reuse)
    accept(engine, run.id)
    return run.id


def coordinator(engine, inventory=None, capacity=1):
    return ReconcileExecutions(SqlAlchemyExecutions(engine), jobs=None, outputs=None,
                               namespace="test", capacity=capacity, inventory=inventory)


def succeed(engine, run_id, inventory, files=("a.csv", "b.csv")):
    """Finish a running executor the way the reconciler does, recording stored files."""
    store = SqlAlchemyExecutions(engine)
    with store.locked(run_id) as record:
        prefix = record.load().output_prefix
        artifacts = tuple(Artifact("bucket", prefix + name, 10) for name in files)
        record.finish(None, artifacts)
    inventory.objects.update({a.object_key: a.size_bytes for a in artifacts})
    return artifacts


def row(engine, run_id):
    with Session(engine) as session:
        return session.get(Run, run_id)


def events(engine, run_id):
    with Session(engine) as session:
        return list(session.scalars(select(OutboxEvent.event_type).where(OutboxEvent.run_id == run_id)
                                    .order_by(OutboxEvent.created_at, OutboxEvent.id)))


def test_hit_reuses_stored_files_without_a_job_or_capacity(migrated_engine):
    inventory = Inventory()
    source = accepted(migrated_engine)
    assert coordinator(migrated_engine, inventory).claim_next() == source
    artifacts = succeed(migrated_engine, source, inventory)
    blocker = accepted(migrated_engine, other_image_config())
    assert coordinator(migrated_engine, inventory).claim_next() == blocker  # capacity is now full

    reused = accepted(migrated_engine)
    assert coordinator(migrated_engine, inventory).claim_next() is None
    saved = row(migrated_engine, reused)
    assert saved.status == "succeeded" and saved.reused_from_run_id == source
    assert saved.job_uid is None and saved.dispatch_started_at is None and saved.finished_at
    assert events(migrated_engine, reused) == ["run.requested", "run.succeeded"]
    with Session(migrated_engine) as session:
        assert list(session.scalars(select(RunArtifact).where(RunArtifact.run_id == reused))) == []
    with Session(migrated_engine) as session:
        detail = SqlAlchemyRunQueries(session).find(reused)
    assert [f.name for f in detail.artifacts] == ["a.csv", "b.csv"] and detail.reused_from_run_id == source
    assert len(artifacts) == 2


def test_missing_files_or_forced_rerun_start_a_fresh_job(migrated_engine):
    inventory = Inventory()
    source = accepted(migrated_engine)
    coordinator(migrated_engine, inventory).claim_next()
    artifacts = succeed(migrated_engine, source, inventory)

    del inventory.objects[artifacts[0].object_key]  # deleted by hand
    rerun = accepted(migrated_engine)
    assert coordinator(migrated_engine, inventory).claim_next() == rerun
    assert row(migrated_engine, rerun).reused_from_run_id is None
    succeed(migrated_engine, rerun, inventory)

    forced = accepted(migrated_engine, reuse=False)
    assert coordinator(migrated_engine, inventory).claim_next() == forced
    assert row(migrated_engine, forced).reused_from_run_id is None


def test_failed_runs_are_never_reused(migrated_engine):
    inventory = Inventory()
    failed = accepted(migrated_engine)
    coordinator(migrated_engine, inventory).claim_next()
    with SqlAlchemyExecutions(migrated_engine).locked(failed) as record:
        record.finish("model_failed", (Artifact("bucket", "logs/x", 1),))
    inventory.objects["logs/x"] = 1
    retry = accepted(migrated_engine)
    assert coordinator(migrated_engine, inventory).claim_next() == retry


@pytest.mark.parametrize("failure_code", [None, "model_failed"])
def test_attached_runs_take_no_capacity_and_end_with_their_executor(migrated_engine, failure_code):
    inventory = Inventory()
    executor = accepted(migrated_engine)
    store = SqlAlchemyExecutions(migrated_engine)
    assert coordinator(migrated_engine, inventory).claim_next() == executor
    first, forced = accepted(migrated_engine), accepted(migrated_engine, reuse=False)
    other = accepted(migrated_engine, other_image_config())
    # Both attach without a slot; the different run still waits for capacity.
    assert coordinator(migrated_engine, inventory).claim_next() is None
    for follower in (first, forced):
        saved = row(migrated_engine, follower)
        assert saved.status == "running" and saved.reused_from_run_id == executor
        assert saved.dispatch_started_at and saved.job_uid is None
    assert row(migrated_engine, other).status == "queued"
    assert store.running_ids() == [executor]
    with store.locked(first) as record:
        assert record.load() is None

    with store.locked(executor) as record:
        record.finish(failure_code, (Artifact("bucket", "out/a.csv", 10),))
    status = "failed" if failure_code else "succeeded"
    for follower in (first, forced):
        saved = row(migrated_engine, follower)
        assert saved.status == status and saved.failure_code == failure_code and saved.finished_at
        assert events(migrated_engine, follower) == ["run.requested", f"run.{status}"]
    assert coordinator(migrated_engine, inventory).claim_next() == other


def test_one_running_executor_per_fingerprint(migrated_engine):
    first, second = queued_run(migrated_engine), queued_run(migrated_engine)
    with Session(migrated_engine) as session, session.begin():
        session.execute(update(Run).where(Run.id == first.id).values(status="running"))
    with pytest.raises(IntegrityError), Session(migrated_engine) as session, session.begin():
        session.execute(update(Run).where(Run.id == second.id).values(status="running"))
    with Session(migrated_engine) as session, session.begin():
        session.execute(update(Run).where(Run.id == second.id).values(
            status="running", reused_from_run_id=first.id))
    with pytest.raises(IntegrityError), Session(migrated_engine) as session, session.begin():
        session.execute(update(Run).where(Run.id == first.id).values(reused_from_run_id=first.id))
    with pytest.raises(IntegrityError), Session(migrated_engine) as session, session.begin():
        session.execute(update(Run).where(Run.id == first.id).values(reused_from_run_id=uuid4()))
