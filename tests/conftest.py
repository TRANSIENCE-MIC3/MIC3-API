import pytest

from mic3_api.core.config import Settings
from mic3_api.core.execution_config import ExecutionSettings
from mic3_api.core.publisher_config import PublisherSettings


@pytest.fixture
def clean_settings(monkeypatch):
    """Clear inherited settings before creating offline test configurations."""
    for cls in (Settings, ExecutionSettings, PublisherSettings):
        for name in cls.model_fields:
            monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    """Return complete settings without reading developer or deployment secrets."""
    with pytest.MonkeyPatch.context() as patch:
        for name in Settings.model_fields:
            patch.delenv(name.upper(), raising=False)
        return Settings(
            _env_file=None,
            app_env="test",
            app_name="mic3-api",
            db_host="localhost",
            db_port=5433,
            db_name="mic3",
            db_user="mic3_api",
            db_password="test-only-password",
            oidc_issuer_url="https://issuer.test/realms/mic3",
            oidc_audience="mic3-api",
        )
