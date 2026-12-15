import os

import pytest


@pytest.fixture(autouse=True, scope="session")
def _env(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    os.environ["GENIE_DATA_DIR"] = str(d)
    os.environ["GENIE_DATABASE_URL"] = f"sqlite:///{d}/test.db"
    os.environ["GENIE_EMBEDDING_PROVIDER"] = "local_hash"
    os.environ["GENIE_EMBEDDING_DIMENSIONS"] = "256"
    os.environ["GENIE_PILOT_MODE_DEFAULT"] = "live"  # tests exercise the live behaviour unless they switch
    from genie_ai.config import get_settings
    get_settings.cache_clear()
    yield


@pytest.fixture(autouse=True)
def _no_ai_reuse(monkeypatch):
    """Tests share one database: switch off reuse of earlier AI answers unless a test turns it on."""
    from genie_ai import learning

    monkeypatch.setattr(learning, "REUSE_DAYS", 0)


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        yield c
