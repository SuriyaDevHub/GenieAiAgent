"""Chat / completions client for the AI platform (OpenAI-compatible) – transport and authentication only.

The prompt, the token budget, the leak gate and the JSON answer check live in genie_ai/triage/llm.py (core);
they run before and after this call. Contract (docs/CONNECTORS.md): complete() returns ChatReply or raises
ChatError / AiAuthError with a safe message.
"""

from __future__ import annotations

import time

import httpx

from genie_ai.config import Settings
from genie_ai.connectors.ai_auth import get_ai_auth
from genie_ai.contracts import AiAuthError, ChatError, ChatReply


class ChatClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.s = settings
        self.model = settings.llm_model
        self.client = client or httpx.Client(timeout=settings.llm_timeout_s,
                                             verify=settings.ca_bundle or settings.verify_tls)
        self.auth = get_ai_auth(settings)

    def _url(self) -> str:
        base = (self.s.llm_base_url or self.s.embedding_base_url).rstrip("/")
        return f"{base}/chat/completions"

    def complete(self, system: str, user: str, *, max_tokens: int, temperature: float,
                 json_mode: bool) -> ChatReply:
        body: dict = {
            "model": self.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        resp = None
        for attempt in range(3):
            try:
                resp = self.client.post(self._url(), json=body, headers=self.auth.headers(self.model))
            except httpx.TransportError as e:
                if attempt == 2:
                    raise ChatError(f"AI platform unreachable: {type(e).__name__}") from None
                time.sleep(2 ** attempt)
                continue
            except AiAuthError:
                raise
            if resp.status_code == 401 and attempt == 0:
                self.auth.invalidate(self.model)
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            break
        assert resp is not None
        if resp.status_code >= 400:
            raise ChatError(f"AI platform error: HTTP {resp.status_code}")

        payload = resp.json()
        usage = payload.get("usage") or {}
        content = ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return ChatReply(content=content, tokens_in=int(usage.get("prompt_tokens") or 0),
                         tokens_out=int(usage.get("completion_tokens") or 0))
