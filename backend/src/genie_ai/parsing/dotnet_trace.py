""".NET exception and stack-trace extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

EXC_RE = re.compile(
    r"(?P<type>(?:[A-Za-z_][\w`]*\.)+[A-Za-z_]\w*(?:Exception|Error))(?:\s*:\s*(?P<message>[^\r\n]*))?"
)
FRAME_RE = re.compile(
    r"^\s*at\s+(?P<method>[^\s(]+(?:\[[^\]]*\])?(?:`\d+)?)\s*\((?P<args>[^)]*)\)"
    r"(?:\s+in\s+(?P<file>.+?):line\s+(?P<line>\d+))?\s*;?\s*$",
    re.MULTILINE,
)
INNER_SPLIT_RE = re.compile(r"\s--->\s")


@dataclass
class Frame:
    method: str
    args: str = ""
    file: str = ""
    line: int | None = None
    own: bool = True

    @property
    def short(self) -> str:
        return self.method

    @property
    def display(self) -> str:
        if self.own and self.file:
            name = self.file.replace("/", "\\").rsplit("\\", 1)[-1]
            return f"{self.method} ({name}:{self.line})"
        return self.method


@dataclass
class ExceptionInfo:
    type: str
    message: str = ""
    frames: list[Frame] = field(default_factory=list)
    inner: list[tuple[str, str]] = field(default_factory=list)  # (type, message) of inner exceptions

    @property
    def own_frames(self) -> list[Frame]:
        return [f for f in self.frames if f.own]

    @property
    def short_type(self) -> str:
        return self.type.rsplit(".", 1)[-1]


def extract_exception(text: str, library_namespaces: list[str]) -> ExceptionInfo | None:
    """Find the first .NET exception (type, message, frames, inner exceptions) in a block of text."""
    if not text:
        return None
    m = EXC_RE.search(text)
    if not m:
        return None
    message = (m.group("message") or "").strip().rstrip(";")
    inner: list[tuple[str, str]] = []
    # "Outer: msg ---> Inner: msg" on one line
    parts = INNER_SPLIT_RE.split(message)
    if len(parts) > 1:
        message = parts[0].strip()
        for p in parts[1:]:
            im = EXC_RE.search(p)
            if im:
                inner.append((im.group("type"), (im.group("message") or "").strip()))
    frames: list[Frame] = []
    for fm in FRAME_RE.finditer(text[m.end():]):
        method = fm.group("method")
        frames.append(
            Frame(
                method=method,
                args=fm.group("args") or "",
                file=(fm.group("file") or "").strip(),
                line=int(fm.group("line")) if fm.group("line") else None,
                own=not any(method.startswith(ns) for ns in library_namespaces),
            )
        )
    return ExceptionInfo(type=m.group("type"), message=message, frames=frames, inner=inner)
