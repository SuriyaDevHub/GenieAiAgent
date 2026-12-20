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


class ExtractIn(BaseModel):
    import_ids: list[int] | None = None
    doc_ids: list[int] | None = None
    force: bool = False


class SearchIn(BaseModel):
    text: str = Field(..., min_length=3, max_length=50_000)
    top_k: int | None = Field(None, ge=1, le=20)
    bot: str = Field("", max_length=100)  # optional: rank tickets that name this bot / task first
    task: str = Field("", max_length=150)


class JiraQueryIn(BaseModel):
    epic_names: list[str] = Field(default_factory=list, max_length=50)
    summary_text: str = Field("", max_length=200)
    extra_jql: str = Field("", max_length=1000)
    max_comments: int = Field(0, ge=0, le=500)
    project_key: str = Field("", max_length=50)


class ReviewIn(BaseModel):
    action: str = Field(..., pattern="^(approve|reject|reset)$")
    root_cause: str | None = Field(None, max_length=2000)
    resolution: str | None = Field(None, max_length=3000)
    user_message: str | None = Field(None, max_length=400)  # "What to tell the user" – plain words for Business Ops
    user_steps: list[str] | None = Field(None, max_length=5)
