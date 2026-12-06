"""HII local knowledge & memory index provider (~/.hii/memory/index.json)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..config import SearchConfig
from ..schema import Provenance, ProviderBatch, ProviderHealth, ProviderKind, SearchQuery, SearchResult
from .base import SearchProvider


class HiiMemoryProvider(SearchProvider):
    name = "hii_memory"
    kind: ProviderKind = "knowledge"
    capabilities = ["memory", "knowledge", "tags"]

    def __init__(self, config: SearchConfig):
        self.config = config

    def _search_sync(self, query: SearchQuery) -> list[SearchResult]:
        if not self.config.hii_memory_path or query.media_type not in ("all", "memory"):
            return []
        mem_path = Path(self.config.hii_memory_path)
        if not mem_path.exists():
            return []
        try:
            data = json.loads(mem_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        entries = data.get("entries", {})
        if not isinstance(entries, dict):
            return []

        tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", query.query) if len(t) >= 2]
        if not tokens:
            return []

        scored: list[tuple[float, dict[str, Any], str]] = []
        for mem_id, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            hay = " ".join(
                [str(entry.get("title", "")), str(entry.get("content", "")), " ".join(entry.get("tags") or [])]
            ).lower()
            hits = sum(1 for t in tokens if t in hay)
            if hits > 0:
                scored.append((hits / len(tokens), entry, mem_id))

        scored.sort(key=lambda x: x[0], reverse=True)
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out: list[SearchResult] = []
        for ratio, entry, mem_id in scored[: min(query.limit, 12)]:
            out.append(
                SearchResult(
                    id=f"hii:{mem_id}",
                    title=str(entry.get("title") or mem_id),
                    snippet=str(entry.get("content") or "")[:320],
                    media_type="memory",
                    provider=self.name,
                    backend="hii_memory_json",
                    path=str(mem_path),
                    score=round(ratio * 10.0, 2),
                    modified_at=entry.get("updated") or entry.get("created"),
                    tags=list(entry.get("tags") or []),
                    provenance=Provenance(
                        provider=self.name,
                        backend="hii_memory_json",
                        location=f"{mem_path}#{mem_id}",
                        retrieved_at=now_iso,
                    ),
                    metadata={"memory_id": mem_id, "source": entry.get("source")},
                )
            )
        return out

    async def search(
        self, query: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> ProviderBatch:
        t0 = time.perf_counter()
        if cancel_event and cancel_event.is_set():
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])
        results = await asyncio.to_thread(self._search_sync, query)
        return ProviderBatch(
            provider=self.name,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            results=results,
        )

    def health(self) -> ProviderHealth:
        exists = bool(self.config.hii_memory_path and Path(self.config.hii_memory_path).exists())
        return ProviderHealth(
            name=self.name,
            kind=self.kind,
            available=exists,
            capabilities=self.capabilities,
            details={"path": self.config.hii_memory_path},
        )
