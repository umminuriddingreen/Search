"""Multi-backend web search and rich-media extraction engine.

Unifies local web search infrastructure:
1. Local SearXNG (http://localhost:8888/search?format=json) - supports general, images, videos, news
2. Agent Reach CLI (agent-reach web/github/youtube/reddit/bilibili search & read)
3. Direct DuckDuckGo HTML fallback when local SearXNG/Agent-Reach are unavailable
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any, Optional
from urllib.parse import quote_plus, unquote, urlparse, parse_qs

import httpx
from bs4 import BeautifulSoup

from .config import LocalInfraSnapshot
from .models import MediaAttachment, MediaKind, SearchItem, SearchResponse


class WebSearchEngine:
    def __init__(self, infra: LocalInfraSnapshot):
        self.infra = infra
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

    async def search_searxng(
        self, query: str, category: str = "general", limit: int = 12
    ) -> list[SearchItem]:
        """Query local SearXNG instance if reachable."""
        url = f"{self.infra.searxng_url.rstrip('/')}/search"
        params = {"q": query, "format": "json", "categories": category}
        try:
            resp = await self._client.get(url, params=params, timeout=3.5)
            if resp.status_code != 200:
                return []
            data = resp.json()
        except Exception:
            return []

        items: list[SearchItem] = []
        for idx, r in enumerate((data.get("results") or [])[:limit]):
            item_url = r.get("url") or ""
            title = r.get("title") or item_url
            snippet = r.get("content") or ""
            img_src = r.get("img_src") or r.get("thumbnail_src") or r.get("thumbnail")
            media: list[MediaAttachment] = []
            mtype: MediaKind = "web"

            if category == "images" and img_src:
                mtype = "image"
                media.append(
                    MediaAttachment(
                        kind="image",
                        url=img_src,
                        thumbnail_url=r.get("thumbnail_src") or img_src,
                        title=title,
                    )
                )
            elif category == "videos" or "youtube.com/watch" in item_url or "youtu.be/" in item_url:
                mtype = "video"
                media.append(
                    MediaAttachment(
                        kind="video",
                        url=item_url,
                        thumbnail_url=img_src,
                        title=title,
                    )
                )
            elif img_src:
                media.append(MediaAttachment(kind="image", url=img_src, thumbnail_url=img_src, title=title))

            items.append(
                SearchItem(
                    id=f"sx:{hashlib.md5(f'{item_url}:{idx}'.encode()).hexdigest()[:10]}",
                    title=title,
                    snippet=snippet[:320],
                    source="searxng",
                    media_type=mtype,
                    url=item_url,
                    score=round(max(1.0, 10.0 - idx * 0.4), 2),
                    modified_at=r.get("publishedDate"),
                    media=media,
                    metadata={"engines": r.get("engines", []), "category": category},
                )
            )
        return items

    async def search_agent_reach(
        self, query: str, channel: str = "web", limit: int = 8
    ) -> tuple[list[SearchItem], Optional[str]]:
        """Invoke installed Agent Reach CLI (read-only single-line JSON output)."""
        if not self.infra.agent_reach_path:
            return [], None

        allowed = {"web", "github", "youtube", "bilibili", "reddit"}
        ch = channel if channel in allowed else "web"
        cmd = [self.infra.agent_reach_path, ch, "search", query, "--limit", str(limit)]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=12.0)
            except asyncio.TimeoutError:
                proc.kill()
                return [], f"agent-reach ({ch}) timed out"
        except Exception as exc:
            return [], f"agent-reach error: {exc}"

        raw = stdout.decode("utf-8", errors="replace").strip()
        if not raw:
            return [], None

        # Agent Reach outputs JSON on the last non-empty line
        parsed: Optional[dict[str, Any]] = None
        for line in reversed(raw.splitlines()):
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

        items: list[SearchItem] = []
        for idx, it in enumerate((parsed.get("items") or [])[:limit]):
            item_url = it.get("url") or ""
            title = it.get("title") or item_url
            text = it.get("text") or it.get("snippet") or ""
            mtype: MediaKind = "video" if ch in ("youtube", "bilibili") else "web"
            media: list[MediaAttachment] = []
            if mtype == "video" and item_url:
                media.append(MediaAttachment(kind="video", url=item_url, title=title))
            items.append(
                SearchItem(
                    id=f"ar:{hashlib.md5(f'{ch}:{item_url}:{idx}'.encode()).hexdigest()[:10]}",
                    title=title,
                    snippet=text[:320],
                    source="agent_reach",
                    media_type=mtype,
                    url=item_url,
                    score=round(max(1.0, 9.8 - idx * 0.4), 2),
                    modified_at=it.get("published_at"),
                    media=media,
                    metadata={"channel": ch, "author": it.get("author"), "backend": parsed.get("backend")},
                )
            )
        return items, None

    async def search_ddg_fallback(self, query: str, limit: int = 10) -> list[SearchItem]:
        """Lightweight DuckDuckGo HTML search fallback (no API key required)."""
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
        try:
            resp = await self._client.get(url, timeout=6.0)
            if resp.status_code != 200:
                return []
        except Exception:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        items: list[SearchItem] = []
        for idx, res in enumerate(soup.select(".result")):
            if len(items) >= limit:
                break
            a = res.select_one(".result__a")
            if not a:
                continue
            href = a.get("href") or ""
            # Unwrap DDG redirect links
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
            media: list[MediaAttachment] = []
            if mtype == "video":
                media.append(MediaAttachment(kind="video", url=href, title=title))
            items.append(
                SearchItem(
                    id=f"web:{hashlib.md5(f'{href}:{idx}'.encode()).hexdigest()[:10]}",
                    title=title,
                    snippet=snippet[:320],
                    source="web_direct",
                    media_type=mtype,
                    url=href,
                    score=round(max(1.0, 9.0 - idx * 0.4), 2),
                    media=media,
                )
            )
        return items

    async def search(
        self,
        query: str,
        category: str = "general",
        channel: str = "auto",
        limit: int = 12,
    ) -> SearchResponse:
        t0 = time.perf_counter()
        q = query.strip()
        if not q:
            return SearchResponse(query="", elapsed_ms=0.0, total=0, items=[], backends_used=[])

        warnings: list[str] = []
        backends_used: list[str] = []
        items: list[SearchItem] = []

        # 1. Explicit Agent-Reach social/platform channel
        if channel in ("github", "youtube", "bilibili", "reddit"):
            ar_items, warn = await self.search_agent_reach(q, channel=channel, limit=limit)
            if warn:
                warnings.append(warn)
            if ar_items:
                backends_used.append(f"agent_reach:{channel}")
                items.extend(ar_items)
        else:
            # 2. Try local SearXNG first (fast, supports images/videos/news)
            sx_items = await self.search_searxng(q, category=category, limit=limit)
            if sx_items:
                backends_used.append("searxng")
                items.extend(sx_items)

            # 3. Fallback to direct DuckDuckGo HTML if SearXNG is offline
            if not items:
                ddg_items = await self.search_ddg_fallback(q, limit=limit)
                if ddg_items:
                    backends_used.append("web_direct")
                    items.extend(ddg_items)

            # 4. If still empty and agent-reach is installed, try agent-reach web
            if not items and self.infra.agent_reach_path:
                ar_items, warn = await self.search_agent_reach(q, channel="web", limit=limit)
                if warn:
                    warnings.append(warn)
                if ar_items:
                    backends_used.append("agent_reach:web")
                    items.extend(ar_items)

        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        return SearchResponse(
            query=q,
            elapsed_ms=elapsed,
            total=len(items),
            items=items[:limit],
            backends_used=backends_used,
            warnings=warnings,
        )

    async def quick_fetch_page(self, url: str) -> dict[str, Any]:
        """Fast lightweight HTTP fetch & rich media extraction (no browser overhead)."""
        t0 = time.perf_counter()
        try:
            resp = await self._client.get(url, timeout=8.0)
            resp.raise_for_status()
        except Exception as exc:
            return {"ok": False, "url": url, "error": str(exc)}

        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else url
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:12000]

        images: list[MediaAttachment] = []
        seen_img: set[str] = set()
        for img in soup.find_all("img", src=True):
            src = img["src"]
            if src.startswith("//"):
                src = "https:" + src
            elif src.startswith("/"):
                parsed = urlparse(url)
                src = f"{parsed.scheme}://{parsed.netloc}{src}"
            if src.startswith("http") and src not in seen_img:
                seen_img.add(src)
                images.append(
                    MediaAttachment(
                        kind="image",
                        url=src,
                        thumbnail_url=src,
                        title=img.get("alt") or title,
                    )
                )
            if len(images) >= 12:
                break

        return {
            "ok": True,
            "url": str(resp.url),
            "title": title,
            "text": text,
            "media": [m.model_dump() for m in images],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
