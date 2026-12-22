"""Diagnostic result validation requires only the public inspection record."""
from io import BytesIO
from unittest.mock import Mock
from uuid import uuid4

import pytest

from scripts import deployment_check as check


@pytest.mark.parametrize("change,reason", [
    ({"status": "failed"}, "Diagnostic run failed"),
    ({"accepted_at": None}, "no acceptance"),
    ({"artifacts": []}, "exactly one"),
    ({}, "bytes differ"),
])
def test_invalid_result(change, reason):
    storage = Mock()
    storage.get_object.return_value = {"Body": BytesIO(b"wrong")}
    with pytest.raises(RuntimeError, match=reason):
        check.verify_result(result() | change, storage, "bucket")


def result():
    run_id = uuid4()
    return dict(id=run_id, status="succeeded", accepted_at=True, job_uid="job",
                artifacts=[dict(bucket="bucket", size_bytes=len(check.EXPECTED),
                                object_key=f"model/{run_id}/outputs/result.txt")],
                events=[dict(event_type=t, published_at=True) for t in ("run.requested", "run.succeeded")])


def test_unpublished_terminal_event_waits_without_storage_access():
    pending = result()
    pending["events"][-1]["published_at"] = None
    storage = Mock()
    assert check.verify_result(pending, storage, "bucket") is False
    storage.get_object.assert_not_called()
