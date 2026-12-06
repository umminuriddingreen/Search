"""Fast in-memory TTL + LRU cache for normalized search responses."""

from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from typing import Any, Optional

from .schema import SearchQuery, SearchResponse


class QueryCache:
    def __init__(self, ttl_sec: float = 45.0, max_entries: int = 256):
        self.ttl_sec = ttl_sec
        self.max_entries = max_entries
        self._store: OrderedDict[str, tuple[float, SearchResponse]] = OrderedDict()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def key_for(q: SearchQuery) -> str:
        raw = json.dumps(
            {
                "q": q.query.strip().lower(),
                "providers": sorted(q.providers),
                "scope": q.scope,
                "media": q.media_type,
                "cat": q.category,
                "ch": q.channel,
                "limit": q.limit,
            },
            sort_keys=True,
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def get(self, q: SearchQuery) -> Optional[SearchResponse]:
        if not q.use_cache or self.ttl_sec <= 0:
            return None
        key = self.key_for(q)
        item = self._store.get(key)
        if not item:
            self.misses += 1
            return None
        expires_at, response = item
        if time.monotonic() > expires_at:
            self._store.pop(key, None)
            self.misses += 1
            return None
        self._store.move_to_end(key)
        self.hits += 1
        return response.model_copy(update={"cached": True, "elapsed_ms": 0.2})

    def put(self, q: SearchQuery, response: SearchResponse) -> None:
        if not q.use_cache or self.ttl_sec <= 0:
            return
        key = self.key_for(q)
        self._store[key] = (time.monotonic() + self.ttl_sec, response)
        self._store.move_to_end(key)
        while len(self._store) > self.max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()

    def stats(self) -> dict[str, Any]:
        return {
            "entries": len(self._store),
            "max_entries": self.max_entries,
            "ttl_sec": self.ttl_sec,
            "hits": self.hits,
            "misses": self.misses,
        }
