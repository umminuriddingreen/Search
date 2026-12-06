"""Unified, normalized schemas for centralized search infrastructure.

Every provider (local filesystem, FTS5, HII memory, SearXNG, Agent-Reach, browser)
normalizes into SearchResult with structured provenance and rich-media attachments.
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class Refusal(Exception):
    """Machine-branchable error with actionable hint (from Search/bench-mcp)."""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        return {"ok": False, "error": err}


MediaKind = Literal["text", "code", "markdown", "pdf", "image", "video", "audio", "web", "memory"]
ProviderKind = Literal["local", "web", "knowledge", "browser"]


class MediaAttachment(BaseModel):
    kind: MediaKind
    url: str
    thumbnail_url: Optional[str] = None
    mime_type: Optional[str] = None
    title: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    duration_sec: Optional[float] = None
    size_bytes: Optional[int] = None


class Provenance(BaseModel):
    provider: str
    backend: str
    location: str  # filesystem path, URL, or memory store ID
    retrieved_at: Optional[str] = None


class SearchResult(BaseModel):
    id: str
    title: str
    snippet: str = ""
    media_type: MediaKind = "text"
    provider: str
    backend: str
    path: Optional[str] = None
    url: Optional[str] = None
    score: float = 1.0
    line: Optional[int] = None
    modified_at: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    media: list[MediaAttachment] = Field(default_factory=list)
    provenance: Optional[Provenance] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchQuery(BaseModel):
    query: str
    providers: list[str] = Field(default_factory=list)  # empty => router auto-selects
    scope: Literal["all", "local", "web", "knowledge"] = "all"
    media_type: str = "all"
    category: str = "general"  # web category: general|images|videos|news|science
    channel: str = "auto"  # web channel: auto|web|github|youtube|reddit|bilibili
    limit: int = 24
    use_cache: bool = True


class ProviderBatch(BaseModel):
    provider: str
    elapsed_ms: float
    results: list[SearchResult] = Field(default_factory=list)
    warning: Optional[str] = None


class SearchResponse(BaseModel):
    ok: bool = True
    query: str
    elapsed_ms: float
    cached: bool = False
    total: int
    results: list[SearchResult] = Field(default_factory=list)
    providers_used: list[str] = Field(default_factory=list)
    provider_timings_ms: dict[str, float] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class ProviderHealth(BaseModel):
    name: str
    kind: ProviderKind
    available: bool
    capabilities: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class ElementHandle(BaseModel):
    """Snapshot-bound DOM element handle (p1.s1.e4)."""

    handle: str
    role: str
    name: str
    tag: str
    value: Optional[str] = None
    href: Optional[str] = None
    src: Optional[str] = None
    redacted: bool = False
    box: Optional[dict[str, float]] = None


class PageSnapshot(BaseModel):
    page_id: str
    snapshot_id: str
    url: str
    title: str
    text_excerpt: str
    elements: list[ElementHandle] = Field(default_factory=list)
    media: list[MediaAttachment] = Field(default_factory=list)
    screenshot_url: Optional[str] = None
    viewport: dict[str, int] = Field(default_factory=lambda: {"width": 1280, "height": 800})
    elapsed_ms: float = 0.0
