"""Centralized Search Router: query routing, parallel retrieval, RRF ranking, caching, and streaming."""

from __future__ import annotations

import asyncio
import time
from typing import Any, AsyncGenerator, Optional

from .cache import QueryCache
from .providers.base import SearchProvider
from .schema import ProviderBatch, ProviderHealth, SearchQuery, SearchResponse, SearchResult


PROVIDER_WEIGHTS = {
    "local_rg": 1.15,
    "local_fts": 1.12,
    "local_semantic": 1.06,
    "local_fd": 1.02,
    "hii_memory": 1.05,
    "chatgpt_history": 1.00,
    "web": 1.00,
}


class SearchRouter:
    """Single entry point coordinating replaceable retrieval providers."""

    def __init__(self, cache: Optional[QueryCache] = None):
        self.providers: dict[str, SearchProvider] = {}
        self.cache = cache or QueryCache()

    def register(self, provider: SearchProvider) -> None:
        self.providers[provider.name] = provider

    def unregister(self, name: str) -> None:
        self.providers.pop(name, None)

    def select_providers(self, q: SearchQuery) -> list[SearchProvider]:
        if q.providers:
            return [self.providers[p] for p in q.providers if p in self.providers]
        if q.scope == "local":
            return [p for p in self.providers.values() if p.kind in ("local", "knowledge")]
        if q.scope == "web":
            return [p for p in self.providers.values() if p.kind == "web"]
        if q.scope == "knowledge":
            return [p for p in self.providers.values() if p.kind == "knowledge"]
        return list(self.providers.values())

    @staticmethod
    def _rank_and_dedupe(batches: list[ProviderBatch], limit: int) -> list[SearchResult]:
        """Reciprocal Rank Fusion (RRF) + provider weighting + location deduplication."""
        rrf_scores: dict[str, float] = {}
        best_item: dict[str, SearchResult] = {}

        for batch in batches:
            weight = PROVIDER_WEIGHTS.get(batch.provider, 1.0)
            for rank, item in enumerate(batch.results, start=1):
                key = (item.path or item.url or item.id).lower()
                if item.provider == "hii_memory":
                    key = item.id
                contrib = weight * (1.0 / (20.0 + rank)) + (item.score * 0.002)
                rrf_scores[key] = rrf_scores.get(key, 0.0) + contrib
                prev = best_item.get(key)
                if prev is None or len(item.media) > len(prev.media) or item.score > prev.score:
                    best_item[key] = item

        ranked_keys = sorted(rrf_scores.keys(), key=lambda k: rrf_scores[k], reverse=True)
        out: list[SearchResult] = []
        for k in ranked_keys[:limit]:
            item = best_item[k]
            out.append(item.model_copy(update={"score": round(rrf_scores[k] * 100.0, 2)}))
        return out

    async def search(
        self, q: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> SearchResponse:
        text = q.query.strip()
        if not text:
            return SearchResponse(query="", elapsed_ms=0.0, total=0)

        cached = self.cache.get(q)
        if cached is not None:
            return cached

        t0 = time.perf_counter()
        selected = self.select_providers(q)
        tasks = [p.search(q, cancel_event=cancel_event) for p in selected]
        raw_batches = await asyncio.gather(*tasks, return_exceptions=True)

        batches: list[ProviderBatch] = []
        timings: dict[str, float] = {}
        warnings: list[str] = []
        used: list[str] = []

        for prov, res in zip(selected, raw_batches):
            if isinstance(res, Exception):
                warnings.append(f"{prov.name}: {res}")
                continue
            batches.append(res)
            timings[prov.name] = res.elapsed_ms
            if res.results:
                used.append(prov.name)
            if res.warning:
                warnings.append(res.warning)

        merged = self._rank_and_dedupe(batches, q.limit)
        resp = SearchResponse(
            ok=True,
            query=text,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            cached=False,
            total=len(merged),
            results=merged,
            providers_used=used,
            provider_timings_ms=timings,
            warnings=warnings,
        )
        self.cache.put(q, resp)
        return resp

    async def stream_search(
        self, q: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Stream normalized results incrementally as each provider finishes."""
        text = q.query.strip()
        if not text:
            yield {"type": "done", "query": "", "total": 0, "elapsed_ms": 0.0, "results": []}
            return

        cached = self.cache.get(q)
        if cached is not None:
            yield {"type": "cache_hit", "elapsed_ms": cached.elapsed_ms, "results": [r.model_dump() for r in cached.results]}
            yield {"type": "done", **cached.model_dump()}
            return

        t0 = time.perf_counter()
        selected = self.select_providers(q)
        yield {"type": "start", "query": text, "providers": [p.name for p in selected]}

        task_map: dict[asyncio.Task[ProviderBatch], SearchProvider] = {
            asyncio.create_task(p.search(q, cancel_event=cancel_event)): p for p in selected
        }
        pending = set(task_map.keys())
        batches: list[ProviderBatch] = []
        timings: dict[str, float] = {}
        warnings: list[str] = []
        used: list[str] = []

        try:
            while pending:
                if cancel_event and cancel_event.is_set():
                    for t in pending:
                        t.cancel()
                    yield {"type": "cancelled", "query": text}
                    return
                done, pending = await asyncio.wait(pending, timeout=0.05, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    prov = task_map[task]
                    try:
                        batch = task.result()
                    except Exception as exc:
                        warnings.append(f"{prov.name}: {exc}")
                        yield {"type": "provider_error", "provider": prov.name, "error": str(exc)}
                        continue
                    batches.append(batch)
                    timings[prov.name] = batch.elapsed_ms
                    if batch.results:
                        used.append(prov.name)
                    if batch.warning:
                        warnings.append(batch.warning)
                    yield {
                        "type": "provider_batch",
                        "provider": prov.name,
                        "elapsed_ms": batch.elapsed_ms,
                        "count": len(batch.results),
                        "results": [r.model_dump() for r in batch.results],
                        "warning": batch.warning,
                    }
        finally:
            for t in pending:
                t.cancel()

        merged = self._rank_and_dedupe(batches, q.limit)
        resp = SearchResponse(
            ok=True,
            query=text,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            cached=False,
            total=len(merged),
            results=merged,
            providers_used=used,
            provider_timings_ms=timings,
            warnings=warnings,
        )
        self.cache.put(q, resp)
        yield {"type": "done", **resp.model_dump()}

    def health(self) -> list[ProviderHealth]:
        return [p.health() for p in self.providers.values()]

    async def close(self) -> None:
        for p in self.providers.values():
            await p.close()
