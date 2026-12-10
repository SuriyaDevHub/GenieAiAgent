"""Error signature: the stable fingerprint of 'the same failure' across runs, users and releases."""

from __future__ import annotations

import hashlib
import re

from genie_ai.parsing.dotnet_trace import ExceptionInfo

_PLACEHOLDER = re.compile(r"<([A-Z_]+?)(?:_\d+)?>")
_GUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-f]{12,}\b")
_PATH = re.compile(r"(?:[A-Za-z]:\\|\\\\)[^\s'\"]+")
# HTTP status codes are kept: "(503)", "HTTP 503", "status code: 503" separate outages (5xx) from access (401/403).
_HTTP_CODE = re.compile(r"(?:\((?=[1-5]\d\d\))|\bHTTP[/ ]?(?:\d\.\d\s+)?|status(?:\s*code)?\s*[:=]?\s*)[1-5]\d\d\b", re.IGNORECASE)
_QUOTED_NUM = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")


def normalise_message(message: str) -> str:
    s = _PLACEHOLDER.sub(lambda m: f"<{m.group(1)}>", message)
    s = _GUID.sub("<GUID>", s)
    s = _PATH.sub("<PATH>", s)
    s = _HEX.sub("<HEX>", s)
    keep: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        keep.append(m.group(0))
        return chr(0xE000 + len(keep) - 1)  # private-use char: no digits, survives the number pass

    s = _HTTP_CODE.sub(_stash, s)
    s = _QUOTED_NUM.sub("<N>", s)
    s = re.sub("[\ue000-\uf8ff]", lambda m: keep[ord(m.group(0)) - 0xE000], s)
    return _SPACES.sub(" ", s).strip().rstrip(";.")


def compute_signature(exc: ExceptionInfo, top_frames: int = 3) -> str:
    frames = exc.own_frames or exc.frames
    parts = [exc.type, normalise_message(exc.message)] + [f.method for f in frames[:top_frames]]
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()
