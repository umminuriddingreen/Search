"""Optional read-only ChatGPT data export provider (conversations.json or export .zip).

Configured via SEARCH_CHATGPT_EXPORTS (semicolon-separated paths) or CHATGPT_EXPORT_PATH.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..schema import Provenance, ProviderBatch, ProviderHealth, ProviderKind, SearchQuery, SearchResult
from .base import SearchProvider


def _extract_messages(conv: dict[str, Any]) -> str:
    mapping = conv.get("mapping") or {}
    parts: list[str] = []
    for node in mapping.values():
        msg = (node or {}).get("message") or {}
        content = msg.get("content") or {}
        for p in content.get("parts") or []:
            if isinstance(p, str) and p.strip():
                parts.append(p.strip())
    return " ".join(parts)


class ChatGPTHistoryProvider(SearchProvider):
    name = "chatgpt_history"
    kind: ProviderKind = "knowledge"
    capabilities = ["knowledge", "memory", "conversations"]

    def __init__(self, export_paths: Optional[list[str]] = None):
        raw = os.environ.get("SEARCH_CHATGPT_EXPORTS") or os.environ.get("CHATGPT_EXPORT_PATH") or ""
        self.export_paths = export_paths if export_paths is not None else [p.strip() for p in raw.split(";") if p.strip()]
        self._loaded: Optional[list[dict[str, Any]]] = None

    def _load_conversations(self) -> list[dict[str, Any]]:
        if self._loaded is not None:
            return self._loaded
        by_id: dict[str, dict[str, Any]] = {}
        for raw_path in self.export_paths:
            p = Path(raw_path)
            if not p.exists():
                continue
            data: Any = None
            try:
                if p.is_file() and p.suffix.lower() == ".zip":
                    with zipfile.ZipFile(p, "r") as zf:
                        if "conversations.json" in zf.namelist():
                            data = json.loads(zf.read("conversations.json").decode("utf-8"))
                elif p.is_dir() and (p / "conversations.json").exists():
                    data = json.loads((p / "conversations.json").read_text(encoding="utf-8"))
                elif p.is_file() and p.name.endswith(".json"):
                    data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data, list):
                for conv in data:
                    if not isinstance(conv, dict):
                        continue
                    cid = str(conv.get("id") or conv.get("conversation_id") or hashlib.md5(str(conv.get("title", "")).encode()).hexdigest()[:12])
                    by_id[cid] = {
                        "id": cid,
                        "title": str(conv.get("title") or "Untitled Chat"),
                        "text": _extract_messages(conv),
                        "update_time": conv.get("update_time") or conv.get("create_time"),
                        "source": str(p),
                    }
        self._loaded = list(by_id.values())
        return self._loaded

    def _search_sync(self, query: SearchQuery) -> list[SearchResult]:
        if not self.export_paths or query.media_type not in ("all", "memory", "text"):
            return []
        convs = self._load_conversations()
        if not convs:
            return []
        tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", query.query) if len(t) >= 2]
        if not tokens:
            return []

        scored: list[tuple[float, dict[str, Any]]] = []
        for c in convs:
            hay = f"{c['title']} {c['text']}".lower()
            hits = sum(1 for t in tokens if t in hay)
            if hits > 0:
                scored.append((hits / len(tokens), c))
        scored.sort(key=lambda x: x[0], reverse=True)

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out: list[SearchResult] = []
        for ratio, c in scored[: min(query.limit, 12)]:
            ts = c.get("update_time")
            mod = datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds") if isinstance(ts, (int, float)) else None
            out.append(
                SearchResult(
                    id=f"cgpt:{c['id']}",
                    title=c["title"],
                    snippet=c["text"][:320],
                    media_type="memory",
                    provider=self.name,
                    backend="chatgpt_export",
                    path=c["source"],
                    score=round(ratio * 9.5, 2),
                    modified_at=mod,
                    provenance=Provenance(provider=self.name, backend="chatgpt_export", location=f"{c['source']}#{c['id']}", retrieved_at=now_iso),
                    metadata={"conversation_id": c["id"]},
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
        existing = [p for p in self.export_paths if Path(p).exists()]
        return ProviderHealth(
            name=self.name,
            kind=self.kind,
            available=bool(existing),
            capabilities=self.capabilities,
            details={"configured_exports": existing},
        )
