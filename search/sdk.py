"""Programmatic Python SDK for centralized search infrastructure.

Usage:
    from search import SearchClient
    client = SearchClient()
    res = await client.search("ripgrep architecture", scope="local")
    async for event in client.stream_search("playwright handles"):
        ...
"""

from __future__ import annotations

import asyncio
from typing import Any, AsyncGenerator, Optional

from .cache import QueryCache
from .config import SearchConfig, load_config
from .providers import (
    BrowserProvider,
    ChatGPTHistoryProvider,
    HiiMemoryProvider,
    LocalFileFinderProvider,
    LocalFTSProvider,
    LocalRipgrepProvider,
    LocalSemanticProvider,
    SearchProvider,
    WebMetasearchProvider,
)
from .router import SearchRouter
from .schema import PageSnapshot, SearchQuery, SearchResponse, SearchResult


class SearchClient:
    """High-level SDK wrapping SearchRouter + default local/web/browser providers."""

    def __init__(self, config: Optional[SearchConfig] = None):
        self.config = config or load_config()
        self.cache = QueryCache(ttl_sec=self.config.cache_ttl_sec, max_entries=self.config.cache_max_entries)
        self.router = SearchRouter(cache=self.cache)

        self.local_fts = LocalFTSProvider(self.config)
        self.local_rg = LocalRipgrepProvider(self.config, roots_ref=self.local_fts.roots)
        self.local_fd = LocalFileFinderProvider(self.config, roots_ref=self.local_fts.roots)
        self.local_semantic = LocalSemanticProvider(self.local_fts)
        self.hii_memory = HiiMemoryProvider(self.config)
        self.chatgpt_history = ChatGPTHistoryProvider()
        self.web = WebMetasearchProvider(self.config)
        self.browser = BrowserProvider(headless=True)

        self.router.register(self.local_fts)
        self.router.register(self.local_rg)
        self.router.register(self.local_fd)
        self.router.register(self.local_semantic)
        self.router.register(self.hii_memory)
        self.router.register(self.chatgpt_history)
        self.router.register(self.web)

    def register_provider(self, provider: SearchProvider) -> None:
        self.router.register(provider)

    def unregister_provider(self, name: str) -> None:
        self.router.unregister(name)

    async def search(
        self,
        query: str,
        *,
        scope: str = "all",
        providers: Optional[list[str]] = None,
        media_type: str = "all",
        category: str = "general",
        channel: str = "auto",
        limit: int = 24,
        use_cache: bool = True,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> SearchResponse:
        q = SearchQuery(
            query=query,
            scope=scope,  # type: ignore
            providers=providers or [],
            media_type=media_type,
            category=category,
            channel=channel,
            limit=limit,
            use_cache=use_cache,
        )
        return await self.router.search(q, cancel_event=cancel_event)

    async def stream_search(
        self,
        query: str,
        *,
        scope: str = "all",
        providers: Optional[list[str]] = None,
        media_type: str = "all",
        category: str = "general",
        channel: str = "auto",
        limit: int = 24,
        use_cache: bool = True,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        q = SearchQuery(
            query=query,
            scope=scope,  # type: ignore
            providers=providers or [],
            media_type=media_type,
            category=category,
            channel=channel,
            limit=limit,
            use_cache=use_cache,
        )
        async for ev in self.router.stream_search(q, cancel_event=cancel_event):
            yield ev

    async def media_gallery(self, query: str = "", kind: str = "all", limit: int = 48) -> list[SearchResult]:
        return await asyncio.to_thread(self.local_fts.media_gallery_sync, query, kind, limit)

    async def read_file(self, path: str, max_chars: int = 16000) -> dict[str, Any]:
        return await asyncio.to_thread(self.local_fts.read_preview, path, max_chars)

    async def index_local(self, roots: Optional[list[str]] = None, add_root: Optional[str] = None) -> dict[str, Any]:
        if add_root:
            self.local_fts.add_root(add_root)
        res = await asyncio.to_thread(self.local_fts.index_roots_sync, roots)
        self.cache.clear()
        return res

    async def open_page(self, url: str, page_id: Optional[str] = None) -> PageSnapshot:
        return await self.browser.open_page(url, page_id=page_id)

    async def read_page(self, page_id: str) -> PageSnapshot:
        return await self.browser.read_page(page_id)

    async def click_handle(self, handle: str) -> PageSnapshot:
        return await self.browser.click_handle(handle)

    async def type_handle(self, handle: str, text: str, submit: bool = False) -> PageSnapshot:
        return await self.browser.type_handle(handle, text, submit=submit)

    def providers_status(self) -> dict[str, Any]:
        healths = [h.model_dump() for h in self.router.health()]
        healths.append(self.browser.health().model_dump())
        return {
            "ok": True,
            "providers": healths,
            "cache": self.cache.stats(),
        }

    async def close(self) -> None:
        await self.router.close()
        await self.browser.close()
