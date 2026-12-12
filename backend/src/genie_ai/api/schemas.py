from __future__ import annotations

from pydantic import BaseModel, Field


class TextIn(BaseModel):
    text: str = Field(..., max_length=2_000_000)


class ParseIn(TextIn):
    write_step_markers: list[str] | None = None


class MappingIn(BaseModel):
    mapping: dict[str, list[str]]
    filters: dict = Field(default_factory=dict)


class DocumentPatch(BaseModel):
    included: bool
    exclude_reason: str = Field("", max_length=200)


class IndexRequest(BaseModel):
    import_ids: list[int] | None = None


class SearchIn(BaseModel):
    text: str = Field(..., min_length=3, max_length=50_000)
    top_k: int | None = Field(None, ge=1, le=20)
    bot: str = Field("", max_length=100)  # optional: rank tickets that name this bot / task first
    task: str = Field("", max_length=150)
