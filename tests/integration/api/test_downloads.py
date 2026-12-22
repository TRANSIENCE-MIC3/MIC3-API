from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from threading import Thread
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from pydantic import SecretStr
from sqlalchemy.orm import Session

from mic3_api.api.dependencies.use_cases import get_artifact_reader
from mic3_api.application.errors import NotFound
from mic3_api.infrastructure.persistence.execution import Run, RunArtifact
from tests.integration.factories import IDENTITY, grant, register, submit


class Files(dict):
    def check(self, file):
        if file.object_key not in self:
            raise NotFound("Result file is missing.")

    def open(self, file):
        self.check(file)
        data = self[file.object_key]
        return iter((data[:2], data[2:]))


@pytest.fixture
def results(client, migrated_engine):
    user = UUID(client.get("/users/me").json()["id"])
    release = register(migrated_engine)
    with Session(migrated_engine) as session:
        run = submit(session, release.id, user)
        files = Files({f"private/{run.id}/outputs/{folder}/result.csv": folder.encode()
                       for folder in ("one", "two")})
        with session.begin():
            session.get(Run, run.id).status = "succeeded"
            for key, data in files.items():
                session.add(RunArtifact(run_id=run.id, bucket=client.app.state.settings.artifact_bucket, object_key=key,
                                        size_bytes=len(data)))
    client.app.dependency_overrides[get_artifact_reader] = lambda: files
    return run, files


def test_downloads(client, results):
    run, _ = results
    base = f"/runs/{run.id}/artifacts"
    a, b = client.get(f"/runs/{run.id}").json()["artifacts"]
    assert a["id"] != b["id"]
    response = client.get(a["download_url"])
    assert response.content == b"one" and response.headers["content-length"] == "3"
    assert "attachment" in response.headers["content-disposition"]
    assert client.get(b["download_url"]).content == b"two"
    response = client.get(base + "/download")
    assert response.headers["content-type"] == "application/zip"
    with ZipFile(BytesIO(response.content)) as archive:
        assert archive.namelist() == ["one/result.csv", "two/result.csv"]
        assert archive.read("two/result.csv") == b"two"
        assert archive.testzip() is None


def test_missing_artifact_or_object(client, results):
    run, files = results
    base = f"/runs/{run.id}/artifacts"
    b = client.get(f"/runs/{run.id}").json()["artifacts"][1]
    assert client.get(f"{base}/{uuid4()}").status_code == 404
    del files[f"private/{run.id}/outputs/two/result.csv"]
    assert client.get(b["download_url"]).status_code == 404
    assert client.get(base + "/download").status_code == 404


def test_reuse_authorizes_requested_run(client, validator, results, migrated_engine):
    run, _ = results
    url = client.get(f"/runs/{run.id}").json()["artifacts"][0]["download_url"]
    validator.identity = replace(IDENTITY, subject="other")
    other = UUID(client.get("/users/me").json()["id"])
    assert client.get(url).status_code == 403
    assert client.get(f"/runs/{run.id}/artifacts/download").status_code == 403
    with Session(migrated_engine) as session:
        unrelated = submit(session, run.model_release_id, other)
        follower = submit(session, run.model_release_id, other)
        with session.begin():
            session.get(Run, unrelated.id).status = "succeeded"
            session.add(RunArtifact(run_id=unrelated.id, bucket=client.app.state.settings.artifact_bucket, object_key="other", size_bytes=1))
        assert client.get(url.replace(str(run.id), str(unrelated.id))).status_code == 404
        with session.begin():
            row = session.get(Run, follower.id)
            row.reused_from_run_id = run.id
            row.status = "succeeded"
    link = client.get(f"/runs/{follower.id}").json()["artifacts"][0]["download_url"]
    assert link == url.replace(str(run.id), str(follower.id))
    assert client.get(link).content == b"one"
    with ZipFile(BytesIO(client.get(f"/runs/{follower.id}/artifacts/download").content)) as archive:
        assert archive.read("one/result.csv") == b"one"
    grant(migrated_engine, other)
    assert client.get(url).content == b"one"


def test_unconfigured_storage(client, results):
    run, _ = results
    url = client.get(f"/runs/{run.id}").json()["artifacts"][0]["download_url"]
    del client.app.dependency_overrides[get_artifact_reader]
    cfg = client.app.state.settings
    assert cfg.artifact_endpoint is cfg.artifact_access_key is cfg.artifact_secret_key is None
    assert client.get(url).status_code == 503


def test_failed_run_blocks_existing_files(client, results, migrated_engine):
    run, _ = results
    url = client.get(f"/runs/{run.id}").json()["artifacts"][0]["download_url"]
    with Session(migrated_engine) as session, session.begin():
        session.get(Run, run.id).status = "failed"
    assert client.get(url).status_code == 404
    assert client.get(f"/runs/{run.id}/artifacts/download").status_code == 404


def test_api_streams_through_s3_client(client, results, monkeypatch):
    """Exercise the real request dependency and boto3 against a local object endpoint."""
    run, files = results
    del client.app.dependency_overrides[get_artifact_reader]
    requests = []

    class Storage(BaseHTTPRequestHandler):
        def do_HEAD(self):
            requests.append((self.command, self.path, self.headers.get("Authorization", "")))
            data = files[self.path.removeprefix(f"/{cfg.artifact_bucket}/")]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(data)

        do_GET = do_HEAD

    with HTTPServer(("127.0.0.1", 0), Storage) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        cfg = client.app.state.settings.model_copy(update={
            "artifact_endpoint": f"http://127.0.0.1:{server.server_port}",
            "artifact_access_key": SecretStr("api-reader"),
            "artifact_secret_key": SecretStr("test-only")})
        monkeypatch.setattr(client.app.state, "settings", cfg)
        try:
            file = client.get(f"/runs/{run.id}").json()["artifacts"][0]
            assert client.get(file["download_url"]).content == b"one"
            response = client.get(f"/runs/{run.id}/artifacts/download")
            with ZipFile(BytesIO(response.content)) as archive:
                assert archive.read("two/result.csv") == b"two"
        finally:
            server.shutdown()
            thread.join()
    assert [verb for verb, _, _ in requests] == ["GET", "HEAD", "HEAD", "GET", "GET"]
    assert all("Credential=api-reader/" in auth for _, _, auth in requests)
