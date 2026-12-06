"""Core schemas, unified search envelope, and structured Refusal errors.

Patterns learned from local infrastructure:
- Agent Reach: unified SearchItem envelope ({title, url, source, media_type, snippet, media, raw})
- Search/bench-mcp: structured Refusal(code, message, hint) for deterministic agent branching
- Search/bench-mcp: snapshot-bound page/element handles (p1, p1.s3.e12)
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class Refusal(Exception):
    """Machine-branchable tool refusal (learned from Search/bench-mcp)."""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "error": {"code": self.code, "message": self.message}}
        if self.hint:
            out["error"]["hint"] = self.hint
        return out


MediaKind = Literal["text", "code", "markdown", "pdf", "image", "video", "audio", "web", "memory"]


class MediaAttachment(BaseModel):
    kind: MediaKind
    url: str  # local /api/media?path=... or remote https://...
    thumbnail_url: Optional[str] = None
    mime_type: Optional[str] = None
    title: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    duration_sec: Optional[float] = None
    size_bytes: Optional[int] = None


class SearchItem(BaseModel):
    id: str
    title: str
    snippet: str = ""
    source: Literal["local_fts", "local_rg", "local_fd", "hii_memory", "searxng", "agent_reach", "web_direct"]
    media_type: MediaKind = "text"
    path: Optional[str] = None
    url: Optional[str] = None
    score: float = 1.0
    line: Optional[int] = None
    modified_at: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    media: list[MediaAttachment] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(BaseModel):
    ok: bool = True
    query: str
    elapsed_ms: float
    total: int
    items: list[SearchItem] = Field(default_factory=list)
    backends_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ElementHandle(BaseModel):
    """Snapshot-bound DOM element handle (p1.s3.e12)."""

    handle: str
    role: str
    name: str
    tag: str
    value: Optional[str] = None
    href: Optional[str] = None
    src: Optional[str] = None
    redacted: bool = False
    box: Optional[dict[str, float]] = None  # {x, y, width, height}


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


class AgentRequest(BaseModel):
    prompt: str
    session_id: str = "default"
    mode: Literal["auto", "local", "web", "browser"] = "auto"
    max_steps: int = 5
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    llm_api_key: Optional[str] = None
