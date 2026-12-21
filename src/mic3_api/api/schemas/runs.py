"""HTTP shapes for runs, shared by the REST routes and the SSE stream."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from mic3_api.application.runs.queries import RunDetail, RunSummary
from mic3_api.application.runs.status import RunStatus


class SubmitRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_release_id: UUID
    parameters: dict
    # Outside parameters: reuse policy is not part of the computation.
    reuse: bool = True


class SubmittedRunResponse(BaseModel):
    id: UUID
    model_release_id: UUID
    parameters: dict
    status: Literal["queued"]


class RunSummaryResponse(BaseModel):
    id: UUID
    model_release_id: UUID
    requested_by: UUID | None
    parameters: dict
    status: RunStatus
    created_at: datetime
    accepted_at: datetime | None
    dispatch_started_at: datetime | None
    finished_at: datetime | None
    failure_code: str | None
    reused_from_run_id: UUID | None

    @classmethod
    def from_summary(cls, run: RunSummary) -> "RunSummaryResponse":
        return cls(**{name: getattr(run, name) for name in cls.model_fields})


class RunFileResponse(BaseModel):
    id: UUID
    download_url: str | None
    name: str
    size_bytes: int


class RunDetailResponse(RunSummaryResponse):
    artifacts: list[RunFileResponse]

    @classmethod
    def from_detail(cls, run: RunDetail) -> "RunDetailResponse":
        base = f"/runs/{run.id}/artifacts"
        files = [RunFileResponse(
            id=file.id, name=file.name, size_bytes=file.size_bytes,
            download_url=f"{base}/{file.id}" if run.status == RunStatus.SUCCEEDED else None,
        ) for file in run.artifacts]
        return cls(**RunSummaryResponse.from_summary(run).model_dump(), artifacts=files)


class RunListResponse(BaseModel):
    items: list[RunSummaryResponse]
    limit: int
    offset: int
