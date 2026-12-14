"""Computation identity: the hash of a resolved run, never of the template that produced it.

A release mode is a template. Resolving it with the effective parameters yields a
resolved run (image, invocation, inputs). Only the resolved run is hashed, so
templates may change shape without changing these rules. Mode labels, model and
release IDs, requester, registry location, limits and output checks are excluded.
"""

from hashlib import sha256
import json

from mic3_api.application.models.catalog import ReleaseDefinition
from mic3_api.application.models.errors import ModelError

FINGERPRINT_VERSION = 2


def image_content_digest(image_reference: str) -> str:
    """The content digest of a pinned image, independent of its registry location."""
    return "sha256:" + image_reference.split("@sha256:")[1]


def resolve_payload(release: ReleaseDefinition, parameters: dict) -> dict:
    invocation = release.execution_definition.resolve(parameters)
    return {
        "v": FINGERPRINT_VERSION,
        "image": image_content_digest(release.image_digest),
        "run": invocation.computation_dict(),
        "inputs": {},
    }


def fingerprint_of(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False)
    return sha256(canonical.encode("utf-8")).hexdigest()


def fingerprint(release: ReleaseDefinition, parameters: dict) -> str:
    return fingerprint_of(resolve_payload(release, parameters))


def matches_payload(release: ReleaseDefinition, parameters: dict,
                    payload: dict | None, expected: str) -> bool:
    """Whether a stored run still describes what its release resolves to now.

    False for legacy runs without a payload, a payload that no longer hashes to its
    fingerprint, or a release changed since submission (including a removed mode).
    """
    if payload is None or fingerprint_of(payload) != expected:
        return False
    try:
        return resolve_payload(release, parameters) == payload
    except ModelError:
        return False
