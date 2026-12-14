"""Claim-time reuse decisions, independent of PostgreSQL and S3."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest

from mic3_api.application.runs.execution import (
    Artifact, InfrastructureUnavailable, ReconcileExecutions, ReuseSource,
)
from mic3_api.application.runs.fingerprint import fingerprint_of, resolve_payload
from tests.catalog_data import PARAMETERS, release_definition

RELEASE = release_definition()
PAYLOAD = resolve_payload(RELEASE, PARAMETERS)


@dataclass
class FakeClaim:
    reuse_requested: bool = True
    sources: list = field(default_factory=list)
    executor: UUID | None = None
    running: int = 0
    run_id: UUID = field(default_factory=uuid4)
    parameters: dict = field(default_factory=lambda: dict(PARAMETERS))
    fingerprint_payload: dict | None = field(default_factory=lambda: dict(PAYLOAD))
    fingerprint: str = fingerprint_of(PAYLOAD)
    outcome: tuple | None = None

    def load_release(self):
        return RELEASE

    def reuse_sources(self):
        return self.sources

    def running_executor(self):
        return self.executor

    def running_count(self):
        return self.running

    def finish_reused(self, source_id):
        self.outcome = ("reused", source_id)

    def attach(self, executor_id):
        self.outcome = ("attached", executor_id)

    def start(self):
        self.outcome = ("started",)

    def fail(self, code):
        self.outcome = ("failed", code)


class FakeStore:
    def __init__(self, *claims):
        self.claims = list(claims)

    @contextmanager
    def claim(self, namespace):
        yield self.claims.pop(0) if self.claims else None


class FakeInventory:
    def __init__(self, stored=None, error=False):
        self.stored, self.error, self.prefixes = stored or {}, error, []

    def list(self, prefix):
        self.prefixes.append(prefix)
        if self.error:
            raise InfrastructureUnavailable("down")
        return tuple(Artifact("bucket", key, size) for key, size in self.stored.items()
                     if key.startswith(prefix))


def source(sizes=None):
    run_id = uuid4()
    prefix = f"eu-mfa/sha256-x/{run_id}/outputs/"
    return ReuseSource(run_id, prefix, {prefix + name: size for name, size in (sizes or {"a.csv": 3}).items()})


def coordinator(store, inventory=None, capacity=1):
    return ReconcileExecutions(store, jobs=None, outputs=None, namespace="test",
                               capacity=capacity, inventory=inventory)


def stored(*sources):
    return {key: size for s in sources for key, size in s.artifacts.items()}


def test_hit_reuses_newest_stored_source_without_capacity():
    newest, older = source(), source()
    claim = FakeClaim(sources=[newest, older], running=5)
    assert coordinator(FakeStore(claim), FakeInventory(stored(newest, older))).claim_next() is None
    assert claim.outcome == ("reused", newest.run_id)


def test_missing_or_resized_files_fall_back_to_older_source_then_fresh_run():
    gone, resized, intact = source(), source(), source()
    files = stored(resized, intact) | {next(iter(resized.artifacts)): 999}
    claim = FakeClaim(sources=[gone, resized, intact])
    coordinator(FakeStore(claim), FakeInventory(files)).claim_next()
    assert claim.outcome == ("reused", intact.run_id)

    claim = FakeClaim(sources=[gone, resized])
    assert coordinator(FakeStore(claim), FakeInventory(files)).claim_next() == claim.run_id
    assert claim.outcome == ("started",)


def test_source_without_recorded_files_is_never_reused():
    empty = ReuseSource(uuid4(), "prefix/", {})
    claim = FakeClaim(sources=[empty])
    coordinator(FakeStore(claim), FakeInventory()).claim_next()
    assert claim.outcome == ("started",)


def test_reuse_false_skips_stored_results_but_still_attaches():
    hit, executor = source(), uuid4()
    inventory = FakeInventory(stored(hit))
    claim = FakeClaim(reuse_requested=False, sources=[hit])
    coordinator(FakeStore(claim), inventory).claim_next()
    assert claim.outcome == ("started",) and inventory.prefixes == []
    claim = FakeClaim(reuse_requested=False, sources=[hit], executor=executor, running=1)
    coordinator(FakeStore(claim), inventory).claim_next()
    assert claim.outcome == ("attached", executor)


def test_attach_needs_no_capacity_and_claiming_continues():
    executor = uuid4()
    attached, fresh = FakeClaim(executor=executor, running=1), FakeClaim()
    assert coordinator(FakeStore(attached, fresh), capacity=2).claim_next() == fresh.run_id
    assert attached.outcome == ("attached", executor) and fresh.outcome == ("started",)


def test_full_capacity_leaves_unshareable_run_queued():
    claim = FakeClaim(running=1)
    assert coordinator(FakeStore(claim), FakeInventory()).claim_next() is None
    assert claim.outcome is None


def test_without_inventory_stored_results_are_not_trusted():
    hit = source()
    claim = FakeClaim(sources=[hit])
    coordinator(FakeStore(claim)).claim_next()
    assert claim.outcome == ("started",)


@pytest.mark.parametrize("change", [
    {"fingerprint_payload": None},
    {"fingerprint": "a" * 64},
    {"parameters": {"mode": "missing"}},
])
def test_stale_or_legacy_runs_fail_before_any_reuse(change):
    claim = FakeClaim(sources=[source()], executor=uuid4(), **change)
    coordinator(FakeStore(claim), FakeInventory()).claim_next()
    assert claim.outcome == ("failed", "execution_definition_changed")


def test_storage_outage_propagates_and_decides_nothing():
    claim = FakeClaim(sources=[source()])
    with pytest.raises(InfrastructureUnavailable):
        coordinator(FakeStore(claim), FakeInventory(error=True)).claim_next()
    assert claim.outcome is None
