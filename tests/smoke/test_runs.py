"""Explicit execution or read-only retrieval of an existing reused result."""
import os
from tempfile import SpooledTemporaryFile
import time
from uuid import UUID
from zipfile import ZipFile

import httpx2
import pytest


pytestmark = pytest.mark.smoke


def check_downloads(client, run):
    files = run["artifacts"]
    assert any(f["size_bytes"] > 0 for f in files)
    artifact = min((f for f in files if f["size_bytes"]), key=lambda f: f["size_bytes"])
    base = f"/runs/{run['id']}/artifacts"
    assert artifact["download_url"] == f"{base}/{artifact['id']}"
    with client.stream("GET", artifact["download_url"]) as response:
        assert response.status_code == 200
        assert sum(len(chunk) for chunk in response.iter_bytes()) == artifact["size_bytes"]
    with SpooledTemporaryFile(max_size=8 * 1024 * 1024) as output:
        with client.stream("GET", base + "/download") as response:
            assert response.status_code == 200
            assert response.headers["content-type"] == "application/zip"
            for chunk in response.iter_bytes():
                output.write(chunk)
        with ZipFile(output) as archive:
            assert sorted(f.file_size for f in archive.infolist()) == sorted(f["size_bytes"] for f in files)
            assert archive.testzip() is None


@pytest.mark.skipif(not os.getenv("REUSED_RUN_ID"), reason="Set REUSED_RUN_ID for a read-only download check")
def test_existing_reused_downloads(api_base_url, access_token):
    run_id = UUID(os.environ["REUSED_RUN_ID"])
    with httpx2.Client(base_url=api_base_url, headers={"Authorization": f"Bearer {access_token}"}, timeout=60) as client:
        response = client.get(f"/runs/{run_id}")
        assert response.status_code == 200
        run = response.json()
        assert run["id"] == str(run_id) and run["status"] == "succeeded" and run["reused_from_run_id"]
        check_downloads(client, run)


@pytest.mark.skipif(os.getenv("RUN_EXECUTION_SMOKE") != "1", reason="Explicit live execution only")
def test_authenticated_buildings_execution(api_base_url, access_token):
    release_id = str(UUID(os.environ["RUN_MODEL_RELEASE_ID"]))
    headers = {"Authorization": f"Bearer {access_token}"}
    deadline = time.monotonic() + float(os.getenv("RUN_SMOKE_TIMEOUT_SECONDS", "1800"))
    with httpx2.Client(base_url=api_base_url, headers=headers, timeout=60) as client:
        response = client.post("/runs", json={"model_release_id": release_id, "parameters": {"mode": "buildings"}, "reuse": False})
        assert response.status_code == 202, response.text
        run_id = response.json()["id"]
        print(f"Submitted buildings run {run_id}")
        assert response.headers["location"] == f"/runs/{run_id}"
        listing = client.get("/runs?limit=100")
        assert listing.status_code == 200, listing.text
        assert run_id in {item["id"] for item in listing.json()["items"]}
        while time.monotonic() < deadline:
            response = client.get(f"/runs/{run_id}")
            assert response.status_code == 200, response.text
            run = response.json()
            if run["status"] in ("succeeded", "failed"):
                assert run["status"] == "succeeded", f"Run {run_id}: {run}"
                assert run["finished_at"] and run["reused_from_run_id"] is None, "Attached to another execution"
                check_downloads(client, run)
                return
            time.sleep(5)
        pytest.fail(f"Run {run_id} did not finish before the configured timeout; it remains durable work.")
