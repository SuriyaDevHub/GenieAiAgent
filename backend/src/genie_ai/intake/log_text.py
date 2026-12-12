"""Turn log bytes into text whatever the bot wrote: UTF-8, UTF-8 with BOM, UTF-16 (common for .NET on Windows), ANSI."""

from __future__ import annotations

import codecs
import re

ERROR_HINT = re.compile(r"\[\s*(error|fatal)\s*\]|\b(error|fatal)\b\s*[:\-|]|exception\b", re.IGNORECASE)


def decode_log(data: bytes) -> str:
    if not data:
        return ""
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    sample = data[:4000]
    if sample.count(b"\x00") > len(sample) // 4:  # UTF-16 without BOM (or the tail of one – may start mid-character)
        even, odd = sample[0::2].count(b"\x00"), sample[1::2].count(b"\x00")
        body = data[1:] if even > odd else data  # a tail read can start on the second byte of a character
        body = body[: len(body) - len(body) % 2]
        return body.decode("utf-16-le", errors="replace").lstrip("\ufeff")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def has_error(text: str) -> bool:
    return bool(ERROR_HINT.search(text))
