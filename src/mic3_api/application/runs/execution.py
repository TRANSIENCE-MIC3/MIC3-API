"""Durable execution coordination; no Kubernetes, storage, or database imports."""
from contextlib import AbstractContextManager
import logging
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from mic3_api.application.models.catalog import ReleaseDefinition
from mic3_api.application.runs.fingerprint import matches_payload

LOG = logging.getLogger(__name__)
# Reuse hits and attachments start no Job, so one tick may settle several of them.
SETTLED_CLAIMS_PER_TICK = 50


def output_prefix(model_id: str, image_digest: str, run_id: UUID) -> str:
    sha = image_digest.split("@sha256:")[1]
    return f"{model_id}/sha256-{sha}/{run_id}/outputs/"


class InfrastructureUnavailable(Exception):
    """Keep work recoverable and retry an infrastructure operation later."""


class ExecutionFailure(Exception):
    def __init__(self, code: str, artifacts=()):
        self.code = code
        self.artifacts = artifacts
        super().__init__(code)


@dataclass(frozen=True)
class ExecutionWork:
    id: UUID
    release: ReleaseDefinition
    parameters: dict
    fingerprint: str
    namespace: str
    job_uid: str | None
    fingerprint_payload: dict | None = None

    @property
    def job_name(self) -> str:
        return f"mic3-run-{self.id}"

    @property
    def output_prefix(self) -> str:
        return output_prefix(self.release.model_id, self.release.image_digest, self.id)


@dataclass(frozen=True)
class JobObservation:
    uid: str
    state: str  # active, succeeded, failed
    failure_code: str | None = None


@dataclass(frozen=True)
class Artifact:
    bucket: str
    object_key: str
    size_bytes: int


@dataclass(frozen=True)
class ReuseSource:
    """A succeeded executor run with the same fingerprint and its recorded files."""
    run_id: UUID
    output_prefix: str
    artifacts: dict[str, int]  # object key -> size in bytes


class ArtifactListing(Protocol):
    def list(self, prefix: str) -> tuple[Artifact, ...]: ...


class ExecutionRecord(Protocol):
    def load(self) -> ExecutionWork | None: ...
    def save_job_uid(self, uid: str) -> None: ...
    def finish(self, failure_code: str | None, artifacts: tuple[Artifact, ...] = ()) -> None: ...


class ClaimTransaction(Protocol):
    """The oldest accepted queued run, locked until the transaction ends."""

    @property
    def run_id(self) -> UUID: ...

    @property
    def parameters(self) -> dict: ...

    @property
    def fingerprint(self) -> str: ...

    @property
    def fingerprint_payload(self) -> dict | None: ...

    @property
    def reuse_requested(self) -> bool: ...

    def load_release(self) -> ReleaseDefinition: ...

    def reuse_sources(self) -> list[ReuseSource]:
        """Succeeded executor runs with this fingerprint, newest first."""
        ...

    def running_executor(self) -> UUID | None:
        """The running executor with this fingerprint, locked so it cannot finish meanwhile."""
        ...

    def running_count(self) -> int:
        """Running runs that own a Job; attached runs take no capacity."""
        ...

    def finish_reused(self, source_id: UUID) -> None: ...

    def attach(self, executor_id: UUID) -> None: ...

    def start(self) -> None: ...

    def fail(self, failure_code: str) -> None: ...


class ExecutionStore(Protocol):
    def running_ids(self) -> list[UUID]: ...

    def claim(self, namespace: str) -> AbstractContextManager[ClaimTransaction | None]:
        """Serialize claims; yield None when nothing is queued; commit on exit."""
        ...

    def locked(self, run_id: UUID) -> AbstractContextManager[ExecutionRecord | None]: ...


class ModelJobs(Protocol):
    def observe_or_create(self, work: ExecutionWork) -> JobObservation: ...


class OutputCollector(Protocol):
    def collect(self, work: ExecutionWork) -> tuple[Artifact, ...]: ...


class ReconcileExecutions:
    def __init__(self, store: ExecutionStore, jobs: ModelJobs, outputs: OutputCollector,
                 namespace: str, capacity: int, inventory: ArtifactListing | None = None) -> None:
        self.store = store
        self.jobs = jobs
        self.outputs = outputs
        self.namespace = namespace
        self.capacity = capacity
        # Without an inventory, stored results cannot be verified and are never reused.
        self.inventory = inventory

    def reconcile(self, run_id: UUID) -> None:
        with self.store.locked(run_id) as record:
            if record is None:
                return
            work = record.load()
            if work is None:
                return
            try:
                if not matches_payload(work.release, work.parameters, work.fingerprint_payload,
                                       work.fingerprint):
                    raise ExecutionFailure("execution_definition_changed")
                observation = self.jobs.observe_or_create(work)
                record.save_job_uid(observation.uid)
                if observation.state == "failed":
                    record.finish(observation.failure_code or "job_failed")
                    LOG.info("Execution failed run=%s reason=%s", work.id, observation.failure_code)
                elif observation.state == "succeeded":
                    record.finish(None, self.outputs.collect(work))
                    LOG.info("Execution succeeded run=%s", work.id)
            except ExecutionFailure as exc:
                record.finish(exc.code, exc.artifacts)
                LOG.info("Execution failed run=%s reason=%s", work.id, exc.code)

    def claim_next(self) -> UUID | None:
        """Settle accepted runs oldest first; return the run whose Job should start, if any.

        Runs that reuse a stored result or attach to a running executor need no Job and
        no capacity, so claiming continues past them.
        """
        for _ in range(SETTLED_CLAIMS_PER_TICK):
            outcome, run_id = self._claim_one()
            if outcome == "started":
                return run_id
            if outcome not in ("reused", "attached"):
                return None
        return None

    def _claim_one(self) -> tuple[str, UUID | None]:
        with self.store.claim(self.namespace) as candidate:
            if candidate is None:
                return "idle", None
            if not matches_payload(candidate.load_release(), candidate.parameters,
                                   candidate.fingerprint_payload, candidate.fingerprint):
                candidate.fail("execution_definition_changed")
                return "failed", candidate.run_id
            if candidate.reuse_requested and self.inventory is not None:
                for source in candidate.reuse_sources():
                    if self._still_stored(source):
                        candidate.finish_reused(source.run_id)
                        LOG.info("Execution reused run=%s source=%s", candidate.run_id, source.run_id)
                        return "reused", candidate.run_id
            # Attaching is not result reuse: the executor is a fresh execution, so
            # reuse=false runs attach too and each fingerprint has at most one Job.
            executor = candidate.running_executor()
            if executor is not None:
                candidate.attach(executor)
                LOG.info("Execution attached run=%s executor=%s", candidate.run_id, executor)
                return "attached", candidate.run_id
            if candidate.running_count() >= self.capacity:
                return "full", None
            candidate.start()
            return "started", candidate.run_id

    def _still_stored(self, source: ReuseSource) -> bool:
        """Every recorded file is still in storage with its recorded size."""
        if not source.artifacts:
            return False
        stored = {a.object_key: a.size_bytes for a in self.inventory.list(source.output_prefix)}
        return all(stored.get(key) == size for key, size in source.artifacts.items())

    def tick(self) -> None:
        # Recover all existing work before allocating another slot.
        for run_id in self.store.running_ids():
            self.reconcile(run_id)
        run_id = self.claim_next()
        if run_id is not None:
            self.reconcile(run_id)
