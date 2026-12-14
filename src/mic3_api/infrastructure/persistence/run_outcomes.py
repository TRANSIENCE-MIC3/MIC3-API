"""Shared atomic terminal writes, always inside the caller's transaction."""
from dataclasses import asdict
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from mic3_api.application.runs.execution import Artifact
from mic3_api.application.runs.status import TERMINAL_STATUSES, RunStatus
from mic3_api.infrastructure.persistence.execution import OutboxEvent, Run, RunArtifact


def finish_row(
    session: Session, row: Run, failure_code: str | None,
    artifacts: tuple[Artifact, ...] = (),
) -> None:
    if row.status in TERMINAL_STATUSES:
        return
    _settle(session, row, failure_code, datetime.now(timezone.utc))
    for artifact in artifacts:
        session.add(RunArtifact(run_id=row.id, **asdict(artifact)))
    if row.reused_from_run_id is None:
        # Attached runs end with their executor and keep no artifact rows of their own.
        followers = session.scalars(select(Run).where(
            Run.reused_from_run_id == row.id, Run.status == RunStatus.RUNNING,
        ).order_by(Run.created_at, Run.id).with_for_update())
        for follower in followers:
            _settle(session, follower, failure_code, row.finished_at)


def _settle(session: Session, row: Run, failure_code: str | None, finished_at: datetime) -> None:
    row.status = RunStatus.FAILED if failure_code else RunStatus.SUCCEEDED
    row.failure_code = failure_code
    row.finished_at = finished_at
    session.add(OutboxEvent(run_id=row.id, event_type=f"run.{row.status}"))
