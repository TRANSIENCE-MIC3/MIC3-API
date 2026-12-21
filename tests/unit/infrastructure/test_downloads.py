from io import BytesIO
from unittest.mock import Mock
from uuid import uuid4
from zipfile import ZipFile

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber
from pydantic import SecretStr

from mic3_api.api.archive import stream_zip
from mic3_api.application.errors import NotFound, StorageUnavailable
from mic3_api.application.runs.queries import RunFile
from mic3_api.infrastructure.downloads import S3Reader


@pytest.fixture
def storage(test_settings):
    settings = test_settings.model_copy(update=dict(
        artifact_endpoint="http://localhost:9000", artifact_access_key=SecretStr("test"),
        artifact_secret_key=SecretStr("test")))
    reader = S3Reader(settings)
    reader.client = boto3.client("s3", region_name="us-east-1",
                                 aws_access_key_id="test", aws_secret_access_key="test")
    try:
        with Stubber(reader.client) as stub:
            yield reader, stub
            stub.assert_no_pending_responses()
    finally:
        reader.close()


def test_reader_chunks_and_closes(storage):
    reader, stub = storage
    data = b"x" * 600000
    file = RunFile(uuid4(), "mic3-artifacts", "path/result", len(data))
    args = {"Bucket": file.bucket, "Key": file.object_key}
    raw = BytesIO(data)
    stub.add_response("head_object", {"ContentLength": len(data)}, args)
    stub.add_response("get_object", {"ContentLength": len(data), "Body": StreamingBody(raw, len(data))}, args)
    reader.check(file)
    chunks = list(reader.open(file))
    assert len(chunks) > 1 and b"".join(chunks) == data and raw.closed


def test_reader_errors(storage):
    reader, stub = storage
    file = RunFile(uuid4(), "mic3-artifacts", "path/result", 1)
    stub.add_client_error("get_object", "NoSuchKey", http_status_code=404)
    stub.add_client_error("head_object", "AccessDenied", http_status_code=403)
    stub.add_response("head_object", {"ContentLength": 2})
    with pytest.raises(NotFound):
        reader.open(file)
    with pytest.raises(StorageUnavailable):
        reader.check(file)
    with pytest.raises(StorageUnavailable):
        reader.check(file)
    with pytest.raises(StorageUnavailable):
        reader.open(RunFile(uuid4(), "other", "path/result", 1))


def test_zip_safe_paths_and_incremental_reads():
    source = uuid4()
    files = tuple(RunFile(uuid4(), "bucket", path, 1) for path in
                  (f"model/{source}/outputs/../escape", "old/a.csv", "older/a.csv"))
    reader = Mock()
    reader.open.side_effect = lambda _: iter([b"x"])
    chunks = stream_zip(files, source, reader)
    first = next(chunks)
    assert reader.open.call_count == 1
    with ZipFile(BytesIO(first + b"".join(chunks))) as archive:
        assert len(set(archive.namelist())) == 3
        assert all(".." not in name for name in archive.namelist())
        assert archive.testzip() is None
