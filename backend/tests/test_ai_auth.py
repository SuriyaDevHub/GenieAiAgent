import json

import httpx
import numpy as np
import pytest

from genie_ai.config import Settings
from genie_ai.connectors.ai_auth import AiAuth
from genie_ai.contracts import AiAuthError
from genie_ai.masking.masker import LeakBlocked

SECRET_KEY = "dsp-secret-key-value"


def _settings(**kw) -> Settings:
    base = dict(
        ai_auth_mode="openam_dsp",
        openam_auth_url="https://sso.example/json/authenticate",
        openam_username="svc_genie",
        openam_password="openam-pass",
        dsp_token_url="https://dsp.example/token",
        dsp_use_case_id="UC-123",
        dsp_user_id="svc_genie",
        dsp_key=SECRET_KEY,
        ai_extra_headers={"X-Use-Case-Id": "{use_case_id}"},
        embedding_provider="openai",
        embedding_base_url="https://ai.example/v1",
        embedding_dimensions=4,
    )
    base.update(kw)
    return Settings(**base)


class Platform:
    """Fake OpenAM + DSP + OpenAI endpoints that record every call."""

    def __init__(self, dsp_ttl=1800, fail_model_once=False):
        self.calls: list[httpx.Request] = []
        self.dsp_ttl = dsp_ttl
        self.fail_model_once = fail_model_once
        self.dsp_count = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        if req.url.host == "sso.example":
            assert req.headers["X-OpenAM-Username"] == "svc_genie"
            return httpx.Response(200, json={"tokenId": "SSO-TOKEN"})
        if req.url.host == "dsp.example":
            body = json.loads(req.content)
            assert req.headers.get("cookie") == "iPlanetDirectoryPro=SSO-TOKEN"
            assert body == {"useCaseId": "UC-123", "modelName": body["modelName"], "userId": "svc_genie",
                            "apiKey": SECRET_KEY}
            self.dsp_count += 1
            return httpx.Response(200, json={"access_token": f"AT-{body['modelName']}-{self.dsp_count}",
                                             "expires_in": self.dsp_ttl})
        if req.url.host == "ai.example":
            if self.fail_model_once:
                self.fail_model_once = False
                return httpx.Response(401)
            assert req.headers["Authorization"].startswith("Bearer AT-")
            assert req.headers["X-Use-Case-Id"] == "UC-123"
            n = len(json.loads(req.content)["input"])
            return httpx.Response(200, json={"data": [{"index": i, "embedding": [1, 0, 0, 0]} for i in range(n)],
                                             "usage": {"prompt_tokens": 7 * n}})
        return httpx.Response(404)


def _auth(platform, **kw):
    return AiAuth(_settings(**kw), client=httpx.Client(transport=httpx.MockTransport(platform)))


def test_openam_then_dsp_token_per_model_and_cached():
    p = Platform()
    auth = _auth(p)
    h1 = auth.headers("text-embedding-3-small")
    h2 = auth.headers("text-embedding-3-small")
    h3 = auth.headers("gpt-4o-mini")
    assert h1 == h2 and h1["Authorization"] == "Bearer AT-text-embedding-3-small-1"
    assert h3["Authorization"] == "Bearer AT-gpt-4o-mini-2"
    hosts = [c.url.host for c in p.calls]
    assert hosts.count("sso.example") == 1 and hosts.count("dsp.example") == 2


def test_short_lived_token_is_refreshed():
    p = Platform(dsp_ttl=0)  # already expired → fetched again on the next call
    auth = _auth(p)
    auth.headers("m")
    auth.headers("m")
    assert p.dsp_count == 2


def test_params_as_headers_and_errors_never_show_the_key():
    def deny(req: httpx.Request) -> httpx.Response:
        if req.url.host == "sso.example":
            return httpx.Response(200, json={"tokenId": "SSO"})
        assert req.headers["apiKey"] == SECRET_KEY
        return httpx.Response(403, text=f"bad key {SECRET_KEY}")

    auth = AiAuth(_settings(dsp_params_in="headers"), client=httpx.Client(transport=httpx.MockTransport(deny)))
    with pytest.raises(AiAuthError) as e:
        auth.headers("m")
    assert "403" in str(e.value) and SECRET_KEY not in str(e.value)


def test_unreachable_query_mode_hides_url():
    def boom(req):
        raise httpx.ConnectError(f"cannot reach {req.url}")

    auth = AiAuth(_settings(ai_auth_mode="openam_dsp", dsp_params_in="query"),
                  client=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(AiAuthError) as e:
        auth.headers("m")
    assert SECRET_KEY not in str(e.value) and "unreachable" in str(e.value)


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
    assert p.dsp_count == 2  # 401 → token for this model re-fetched once


def test_embedder_refuses_unmasked_text():
    from genie_ai.connectors.embeddings import HttpEmbedder

    with pytest.raises(LeakBlocked):
        HttpEmbedder(_settings()).embed(["mail jane.doe@example.com"])


def test_valid_token_is_reused_within_lifetime():
    p = Platform(dsp_ttl=30)
    auth = _auth(p)
    auth.headers("m")
    auth.headers("m")
    assert p.dsp_count == 1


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
