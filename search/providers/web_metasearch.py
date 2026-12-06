"""Web metasearch provider unifying SearXNG, Agent-Reach CLI, and DuckDuckGo HTML fallback."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from ..config import SearchConfig
from ..schema import (
    MediaAttachment,
    MediaKind,
    Provenance,
    ProviderBatch,
    ProviderHealth,
    ProviderKind,
    SearchQuery,
    SearchResult,
)
from .base import SearchProvider


class WebMetasearchProvider(SearchProvider):
    name = "web"
    kind: ProviderKind = "web"
    capabilities = ["web", "images", "videos", "news", "github", "youtube", "reddit", "bilibili"]

    def __init__(self, config: SearchConfig):
        self.config = config
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                )
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _search_searxng(self, query: str, category: str, limit: int) -> list[SearchResult]:
        url = f"{self.config.searxng_url.rstrip('/')}/search"
        try:
            resp = await self._client.get(url, params={"q": query, "format": "json", "categories": category}, timeout=3.5)
            if resp.status_code != 200:
                return []
            data = resp.json()
        except Exception:
            return []

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out: list[SearchResult] = []
        for idx, r in enumerate((data.get("results") or [])[:limit]):
            item_url = r.get("url") or ""
            title = r.get("title") or item_url
            snippet = r.get("content") or ""
            img_src = r.get("img_src") or r.get("thumbnail_src") or r.get("thumbnail")
            media: list[MediaAttachment] = []
            mtype: MediaKind = "web"
            if category == "images" and img_src:
                mtype = "image"
                media.append(MediaAttachment(kind="image", url=img_src, thumbnail_url=r.get("thumbnail_src") or img_src, title=title))
            elif category == "videos" or "youtube.com/watch" in item_url or "youtu.be/" in item_url:
                mtype = "video"
                media.append(MediaAttachment(kind="video", url=item_url, thumbnail_url=img_src, title=title))
            elif img_src:
                media.append(MediaAttachment(kind="image", url=img_src, thumbnail_url=img_src, title=title))

            out.append(
                SearchResult(
                    id=f"sx:{hashlib.md5(f'{item_url}:{idx}'.encode()).hexdigest()[:10]}",
                    title=title,
                    snippet=snippet[:320],
                    media_type=mtype,
                    provider=self.name,
                    backend="searxng",
                    url=item_url,
                    score=round(max(1.0, 10.0 - idx * 0.4), 2),
                    modified_at=r.get("publishedDate"),
                    media=media,
                    provenance=Provenance(provider=self.name, backend="searxng", location=item_url, retrieved_at=now_iso),
                    metadata={"engines": r.get("engines", []), "category": category},
                )
            )
        return out

    async def _search_agent_reach(self, query: str, channel: str, limit: int) -> tuple[list[SearchResult], Optional[str]]:
        if not self.config.agent_reach_path:
            return [], None
        ch = channel if channel in {"web", "github", "youtube", "bilibili", "reddit"} else "web"
        cmd = [self.config.agent_reach_path, ch, "search", query, "--limit", str(limit)]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=12.0)
            except asyncio.TimeoutError:
                proc.kill()
                return [], f"agent-reach ({ch}) timed out"
        except Exception as exc:
            return [], str(exc)

        parsed: Optional[dict[str, Any]] = None
        for line in reversed(stdout.decode("utf-8", errors="replace").splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    parsed = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
        if not parsed:
            return [], None
        if not parsed.get("ok"):
            err = parsed.get("error") or {}
            return [], f"agent-reach ({ch}): {err.get('code', 'ERROR')} - {err.get('message', '')}"

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out: list[SearchResult] = []
        for idx, it in enumerate((parsed.get("items") or [])[:limit]):
            item_url = it.get("url") or ""
            title = it.get("title") or item_url
            text = it.get("text") or it.get("snippet") or ""
            mtype: MediaKind = "video" if ch in ("youtube", "bilibili") else "web"
            media = [MediaAttachment(kind="video", url=item_url, title=title)] if mtype == "video" and item_url else []
            out.append(
                SearchResult(
                    id=f"ar:{hashlib.md5(f'{ch}:{item_url}:{idx}'.encode()).hexdigest()[:10]}",
                    title=title,
                    snippet=text[:320],
                    media_type=mtype,
                    provider=self.name,
                    backend=f"agent_reach:{ch}",
                    url=item_url,
                    score=round(max(1.0, 9.8 - idx * 0.4), 2),
                    modified_at=it.get("published_at"),
                    media=media,
                    provenance=Provenance(provider=self.name, backend=f"agent_reach:{ch}", location=item_url, retrieved_at=now_iso),
                    metadata={"channel": ch, "author": it.get("author")},
                )
            )
        return out, None

    async def _search_ddg(self, query: str, limit: int) -> list[SearchResult]:
        try:
            resp = await self._client.get(f"https://html.duckduckgo.com/html/?q={quote_plus(query)}", timeout=6.0)
            if resp.status_code != 200:
                return []
        except Exception:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out: list[SearchResult] = []
        for idx, res in enumerate(soup.select(".result")):
            if len(out) >= limit:
                break
            a = res.select_one(".result__a")
            if not a:
                continue
            href = a.get("href") or ""
            if "uddg=" in href:
                qs = parse_qs(urlparse(href).query)
                if "uddg" in qs:
                    href = unquote(qs["uddg"][0])
            if not href.startswith("http"):
                continue
            title = a.get_text(" ", strip=True)
            snip_el = res.select_one(".result__snippet")
            snippet = snip_el.get_text(" ", strip=True) if snip_el else ""
            mtype: MediaKind = "video" if ("youtube.com/watch" in href or "youtu.be/" in href) else "web"
            media = [MediaAttachment(kind="video", url=href, title=title)] if mtype == "video" else []
            out.append(
                SearchResult(
                    id=f"web:{hashlib.md5(f'{href}:{idx}'.encode()).hexdigest()[:10]}",
                    title=title,
                    snippet=snippet[:320],
                    media_type=mtype,
                    provider=self.name,
                    backend="ddg_html",
                    url=href,
                    score=round(max(1.0, 9.0 - idx * 0.4), 2),
                    media=media,
                    provenance=Provenance(provider=self.name, backend="ddg_html", location=href, retrieved_at=now_iso),
                )
            )
        return out

    async def search(
        self, query: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> ProviderBatch:
        t0 = time.perf_counter()
        if cancel_event and cancel_event.is_set():
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])

        warning: Optional[str] = None
        results: list[SearchResult] = []
        limit = min(query.limit, 20)

        if query.channel in ("github", "youtube", "bilibili", "reddit"):
            results, warning = await self._search_agent_reach(query.query, query.channel, limit)
        else:
            results = await self._search_searxng(query.query, query.category, limit)
            if not results:
                results = await self._search_ddg(query.query, limit)
            if not results and self.config.agent_reach_path:
                results, warning = await self._search_agent_reach(query.query, "web", limit)

        return ProviderBatch(
            provider=self.name,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            results=results,
            warning=warning,
        )

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            kind=self.kind,
            available=True,
            capabilities=self.capabilities,
            details={
                "searxng_url": self.config.searxng_url,
                "agent_reach": bool(self.config.agent_reach_path),
            },
        )
