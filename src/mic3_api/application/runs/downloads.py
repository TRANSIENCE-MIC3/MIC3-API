"""Authorize the submitted run before selecting any source files."""
from collections.abc import Iterator
from typing import Protocol
from uuid import UUID

from mic3_api.application.errors import NotFound
from mic3_api.application.runs.queries import GetRun, RunDetail, RunFile
from mic3_api.application.runs.status import RunStatus
from mic3_api.application.users import CurrentUser


class ArtifactReader(Protocol):
    def check(self, file: RunFile) -> None: ...
    def open(self, file: RunFile) -> Iterator[bytes]: ...


class Downloads:
    def __init__(self, get: GetRun, reader: ArtifactReader):
        self.get = get
        self.reader = reader

    def _run(self, user: CurrentUser, run_id: UUID) -> RunDetail:
        run = self.get.execute(user, run_id)
        if run.status != RunStatus.SUCCEEDED or not run.artifacts:
            raise NotFound("This run has no downloadable results.")
        return run

    def single(self, user: CurrentUser, run_id: UUID, artifact_id: UUID) -> tuple[RunFile, Iterator[bytes]]:
        for file in self._run(user, run_id).artifacts:
            if file.id == artifact_id:
                return file, self.reader.open(file)
        raise NotFound("File does not exist for this run.")

    def archive(self, user: CurrentUser, run_id: UUID) -> tuple[tuple[RunFile, ...], UUID]:
        run = self._run(user, run_id)
        # Catch missing objects before HTTP headers are sent.
        for file in run.artifacts:
            self.reader.check(file)
        return run.artifacts, run.reused_from_run_id or run.id
