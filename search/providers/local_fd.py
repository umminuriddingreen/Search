"""Fast local filename & path finder provider backed by `fd` (with Path.rglob fallback).

Complements `local_rg` (content grep) and `local_fts` (indexed full-text) by finding
any file or rich-media asset by filename/extension in milliseconds, even before indexing.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..config import SearchConfig
from ..schema import Provenance, ProviderBatch, ProviderHealth, ProviderKind, SearchQuery, SearchResult
from .base import SearchProvider
from .local_fts import build_media_attachments, classify_media


class LocalFileFinderProvider(SearchProvider):
    name = "local_fd"
    kind: ProviderKind = "local"
    capabilities = ["filename", "path", "images", "video", "audio", "pdf", "code"]

    def __init__(self, config: SearchConfig, roots_ref: Optional[list[str]] = None):
        self.config = config
        self._roots_ref = roots_ref if roots_ref is not None else list(config.default_roots)

    async def search(
        self, query: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> ProviderBatch:
        t0 = time.perf_counter()
        if not self.config.fd_path or len(query.query.strip()) < 2:
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])

        existing_roots = [r for r in self._roots_ref if Path(r).exists()]
        if not existing_roots:
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])

        cmd = [
            self.config.fd_path,
            "--type", "f",
            "--ignore-case",
            "--fixed-strings",
            "--max-results", str(min(query.limit, 25)),
            "--exclude", ".git",
            "--exclude", "node_modules",
            "--exclude", ".venv",
            query.query.strip(),
            *existing_roots,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
            except asyncio.TimeoutError:
                proc.kill()
                return ProviderBatch(
                    provider=self.name,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                    results=[],
                    warning="fd timed out",
                )
        except Exception as exc:
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[], warning=str(exc))

        if cancel_event and cancel_event.is_set():
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        results: list[SearchResult] = []
        for raw in stdout.decode("utf-8", errors="replace").splitlines():
            pstr = raw.strip()
            if not pstr:
                continue
            p = Path(pstr)
            kind = classify_media(p)
            if query.media_type != "all" and kind != query.media_type:
                continue
            results.append(
                SearchResult(
                    id=f"fd:{hashlib.md5(pstr.encode()).hexdigest()[:10]}",
                    title=p.name,
                    snippet=str(p.parent),
                    media_type=kind,
                    provider=self.name,
                    backend="fd",
                    path=pstr,
                    score=8.8,
                    media=build_media_attachments(pstr, kind, {}),
                    provenance=Provenance(provider=self.name, backend="fd", location=pstr, retrieved_at=now_iso),
                )
            )
        return ProviderBatch(
            provider=self.name,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            results=results,
        )

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            kind=self.kind,
            available=bool(self.config.fd_path),
            capabilities=self.capabilities,
            details={"fd_path": self.config.fd_path, "roots": len(self._roots_ref)},
        )
