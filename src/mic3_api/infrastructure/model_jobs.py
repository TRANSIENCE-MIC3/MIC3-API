"""Translate a catalog invocation into values for the existing manual Job chart."""

from uuid import UUID

from mic3_api.application.models.catalog import ReleaseDefinition


def model_job_values(release: ReleaseDefinition, parameters: dict, run_id: UUID, fingerprint: str) -> dict:
    """The fingerprint is the run's stored one; it is never recomputed here."""
    effective = release.execution_definition.prepare(parameters)
    invocation = release.execution_definition.resolve(effective)
    return {"runId": str(run_id), "runFingerprint": fingerprint, "model": {
        "id": release.model_id, "mode": effective["mode"], "image": release.image_digest,
        "command": list(invocation.arguments), "workingDir": invocation.working_directory,
        "outputPath": invocation.output_directory,
    }}
