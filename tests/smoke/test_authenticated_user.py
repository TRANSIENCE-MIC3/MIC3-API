import httpx2
import pytest


@pytest.mark.smoke
def test_access_token_resolves_one_member_profile(
    api_base_url: str,
    access_token: str,
) -> None:
    headers = {"Authorization": f"Bearer {access_token}"}
    first = httpx2.get(f"{api_base_url}/users/me", headers=headers, timeout=10.0)
    second = httpx2.get(f"{api_base_url}/users/me", headers=headers, timeout=10.0)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json() == second.json()
    assert first.json()["roles"] == sorted(first.json()["roles"])
    assert "member" in first.json()["roles"]
