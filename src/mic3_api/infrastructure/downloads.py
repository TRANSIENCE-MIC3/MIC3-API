"""Request-scoped AIStor reader. Only one object is open at a time."""
from collections.abc import Iterator

from mic3_api.application.errors import NotFound, StorageUnavailable
from mic3_api.application.runs.queries import RunFile
from mic3_api.core.config import Settings


class S3Reader:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = None
        self.body = None

    def _request(self, file: RunFile, method: str):
        cfg = self.settings
        if not (cfg.artifact_endpoint and cfg.artifact_access_key and cfg.artifact_secret_key
                and file.bucket == cfg.artifact_bucket):
            raise StorageUnavailable("Result storage is unavailable.")

        from boto3.session import Session
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            if self.client is None:
                self.client = Session().client(
                    "s3", endpoint_url=cfg.artifact_endpoint, region_name="us-east-1",
                    aws_access_key_id=cfg.artifact_access_key.get_secret_value(),
                    aws_secret_access_key=cfg.artifact_secret_key.get_secret_value(),
                    config=Config(s3={"addressing_style": "path"}, connect_timeout=5,
                                  read_timeout=60, retries={"total_max_attempts": 2}))
            result = getattr(self.client, method)(Bucket=file.bucket, Key=file.object_key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                raise NotFound("Result file is missing.") from None
            raise StorageUnavailable("Result storage is unavailable.") from None
        except BotoCoreError:
            raise StorageUnavailable("Result storage is unavailable.") from None
        self.body = result.get("Body")
        if result["ContentLength"] != file.size_bytes:
            self.close()
            raise StorageUnavailable("Stored file size differs from the recorded size.")
        return result

    def check(self, file: RunFile) -> None:
        self._request(file, "head_object")

    def open(self, file: RunFile) -> Iterator[bytes]:
        body = self._request(file, "get_object")["Body"]
        return self._chunks(body)

    def _chunks(self, body):
        try:
            yield from body.iter_chunks(chunk_size=256 * 1024)
        finally:
            body.close()
            self.body = None

    def close(self):
        if self.body is not None:
            self.body.close()
        if self.client is not None:
            self.client.close()
