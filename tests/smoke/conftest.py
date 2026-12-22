"""Only explicitly selected live HTTP tests request these settings."""
import os

import pytest


@pytest.fixture(scope="module")
def api_base_url() -> str:
    base_url = os.getenv("API_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        pytest.fail("API_BASE_URL is required, for example http://localhost:8000")
    return base_url


@pytest.fixture(scope="module")
def access_token() -> str:
    token = os.getenv("OIDC_ACCESS_TOKEN", "").strip()
    if not token:
        pytest.fail("OIDC_ACCESS_TOKEN is required; obtain it through Postman PKCE")
    return token
