"""Prepare and persist a queued run, independently of HTTP and messaging."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID, uuid4

from mic3_api.application.models.catalog import Catalog
from mic3_api.application.runs.fingerprint import fingerprint_of, resolve_payload
from mic3_api.application.runs.status import RunStatus


@dataclass(frozen=True)
class QueuedRun:
    id: UUID
    model_release_id: UUID
    requested_by: UUID | None
    parameters: dict
    fingerprint: str
    fingerprint_payload: dict
    reuse_requested: bool = True
    status: str = RunStatus.QUEUED


class RunSubmissionStore(Protocol):
    def save_requested(self, run: QueuedRun) -> None:
        """Commit run and event together, or roll back both."""
        ...


class SubmitRun:
    """Queue a run. HTTP callers pass the resolved user's ID as requested_by."""

    def __init__(self, catalog: Catalog, store: RunSubmissionStore) -> None:
        self._catalog = catalog
        self._store = store

    def execute(self, release_id: UUID, parameters: object,
                requested_by: UUID | None = None, *, reuse: bool = True) -> QueuedRun:
        """reuse=False never returns a stored result; it may still share a running Job."""
        release = self._catalog.get_release(release_id)
        effective = release.definition.execution_definition.prepare(parameters)
        payload = resolve_payload(release.definition, effective)
        run = QueuedRun(uuid4(), release.id, requested_by, effective,
                        fingerprint_of(payload), payload, reuse)
        self._store.save_requested(run)
        return run
