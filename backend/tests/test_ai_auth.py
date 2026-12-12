import json

import httpx
import numpy as np
import pytest

from genie_ai.config import Settings
from genie_ai.connectors.ai_auth import AiAuth
from genie_ai.contracts import AiAuthError
from genie_ai.masking.masker import LeakBlocked

SECRET = "openam-secret-password"


def _settings(**kw) -> Settings:
    base = dict(
        ai_auth_mode="openam",
        openam_auth_url="https://sso.example/json/authenticate",
        openam_username="svc_genie",
        openam_password=SECRET,
        ai_user="UC0000001",
        ai_extra_headers={"X-Use-Case-Id": "{use_case_id}", "X-Model": "{model}"},
        embedding_provider="openai",
        embedding_base_url="https://ai.example/v1",
        embedding_dimensions=4,
    )
    base.update(kw)
    return Settings(**base)


class Platform:
    """Fake OpenAM + OpenAI-compatible endpoints that record every call."""

    def __init__(self, ttl=3000, fail_model_once=False):
        self.calls: list[httpx.Request] = []
        self.fail_model_once = fail_model_once
        self.logins = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        if req.url.host == "sso.example":
            assert req.headers["X-OpenAM-Username"] == "svc_genie" and req.headers["X-OpenAM-Password"] == SECRET
            self.logins += 1
            return httpx.Response(200, json={"tokenId": f"SSO-{self.logins}"})
        if req.url.host == "ai.example":
            if self.fail_model_once:
                self.fail_model_once = False
                return httpx.Response(401)
            assert req.headers["Authorization"].startswith("Bearer SSO-")
            assert req.headers["X-Use-Case-Id"] == "UC0000001"
            n = len(json.loads(req.content)["input"])
            return httpx.Response(200, json={"data": [{"index": i, "embedding": [1, 0, 0, 0]} for i in range(n)],
                                             "usage": {"prompt_tokens": 7 * n}})
        return httpx.Response(404)


def _auth(platform, **kw):
    return AiAuth(_settings(**kw), client=httpx.Client(transport=httpx.MockTransport(platform)))


def test_openam_token_is_cached_and_sent_with_ai_user_headers():
    p = Platform()
    auth = _auth(p)
    h1 = auth.headers("text-embedding-3-large")
    h2 = auth.headers("gpt-4o")
    assert h1["Authorization"] == h2["Authorization"] == "Bearer SSO-1"
    assert h1["X-Use-Case-Id"] == "UC0000001" and h2["X-Model"] == "gpt-4o"
    assert p.logins == 1


def test_short_lived_token_is_refreshed():
    p = Platform()
    auth = _auth(p, openam_token_ttl_s=0)  # already expired → log in again on the next call
    auth.headers("m")
    auth.headers("m")
    assert p.logins == 2


def test_errors_never_show_the_password():
    def deny(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"bad password {SECRET}")

    auth = AiAuth(_settings(), client=httpx.Client(transport=httpx.MockTransport(deny)))
    with pytest.raises(AiAuthError) as e:
        auth.headers("m")
    assert "401" in str(e.value) and SECRET not in str(e.value)


def test_unreachable_hides_url_and_missing_password_is_explained():
    def boom(req):
        raise httpx.ConnectError(f"cannot reach {req.url}")

    auth = AiAuth(_settings(), client=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(AiAuthError) as e:
        auth.headers("m")
    assert SECRET not in str(e.value) and "unreachable" in str(e.value)
    with pytest.raises(AiAuthError, match="GENIE_OPENAM_PASSKEY"):
        AiAuth(_settings(openam_password=None), client=httpx.Client(transport=httpx.MockTransport(boom))).headers("m")


def test_embedder_full_chain_retries_once_on_401(monkeypatch):
    from genie_ai.connectors import ai_auth
    from genie_ai.connectors.embeddings import HttpEmbedder

    p = Platform(fail_model_once=True)
    settings = _settings()
    transport = httpx.MockTransport(p)
    monkeypatch.setattr(ai_auth, "_instance", AiAuth(settings, client=httpx.Client(transport=transport)))
    emb = HttpEmbedder(settings)
    emb.client = httpx.Client(transport=transport)
    vecs = emb.embed(["masked text <ISIN_1>", "another"])
    assert vecs.shape == (2, 4) and np.allclose(np.linalg.norm(vecs, axis=1), 1)
    assert emb.last_usage_tokens == 14
    assert p.logins == 2  # 401 → OpenAM login again once


def test_embedder_refuses_unmasked_text():
    from genie_ai.connectors.embeddings import HttpEmbedder

    with pytest.raises(LeakBlocked):
        HttpEmbedder(_settings()).embed(["mail jane.doe@example.com"])


def test_core_guard_checks_any_embedding_connector():
    """The core wrapper applies the leak gate and shape check even if a connector does neither."""
    from genie_ai.kb.embedder import GuardedEmbedder

    class Careless:  # a replaced connector that forgot both
        name, model, dimensions, last_usage_tokens = "custom", "m", 4, 0

        def embed(self, texts):
            return np.ones((len(texts), 4))

    g = GuardedEmbedder(Careless())
    with pytest.raises(LeakBlocked):
        g.embed(["mail jane.doe@example.com"])
    assert np.allclose(np.linalg.norm(g.embed(["masked <ISIN_1>"]), axis=1), 1)
    Careless.dimensions = 8
    with pytest.raises(ValueError, match="shape"):
        GuardedEmbedder(Careless()).embed(["x"])
