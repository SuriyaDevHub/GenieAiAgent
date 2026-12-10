import os

import pytest


@pytest.fixture(autouse=True, scope="session")
def _env(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    os.environ["GENIE_DATA_DIR"] = str(d)
    os.environ["GENIE_DATABASE_URL"] = f"sqlite:///{d}/test.db"
    os.environ["GENIE_EMBEDDING_PROVIDER"] = "local_hash"
    os.environ["GENIE_EMBEDDING_DIMENSIONS"] = "256"
    from genie_ai.config import get_settings
    get_settings.cache_clear()
    yield
