import httpx2
import pytest


def get_endpoint(api_base_url: str, path: str) -> httpx2.Response:
    url = f"{api_base_url}{path}"
    try:
        return httpx2.get(url, timeout=10.0, follow_redirects=True)
    except httpx2.HTTPError as exc:
        pytest.fail(f"Unable to request {url}: {exc}")


@pytest.mark.smoke
def test_deployed_health_endpoint(api_base_url: str) -> None:
    response = get_endpoint(api_base_url, "/health")

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "healthy"}


@pytest.mark.smoke
def test_deployed_readiness_endpoint(api_base_url: str) -> None:
    response = get_endpoint(api_base_url, "/ready")

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ready"}
