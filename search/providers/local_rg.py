"""Sub-50ms live ripgrep (rg) local filesystem search provider."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..config import SearchConfig
from ..schema import Provenance, ProviderBatch, ProviderHealth, ProviderKind, SearchQuery, SearchResult
from .base import SearchProvider
from .local_fts import build_media_attachments, classify_media


class LocalRipgrepProvider(SearchProvider):
    name = "local_rg"
    kind: ProviderKind = "local"
    capabilities = ["live_grep", "code", "markdown", "text"]

    def __init__(self, config: SearchConfig, roots_ref: Optional[list[str]] = None):
        self.config = config
        self._roots_ref = roots_ref if roots_ref is not None else list(config.default_roots)

    async def search(
        self, query: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> ProviderBatch:
        t0 = time.perf_counter()
        if (
            not self.config.rg_path
            or query.media_type not in ("all", "text", "code", "markdown")
            or len(query.query.strip()) < 2
        ):
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])

        existing_roots = [r for r in self._roots_ref if Path(r).exists()]
        if not existing_roots:
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])

        cmd = [
            self.config.rg_path,
            "--json",
            "--smart-case",
            "--fixed-strings",
            "--max-count", "2",
            "--max-filesize", "512K",
            "--glob", "!.git/*",
            "--glob", "!node_modules/*",
            "--glob", "!.venv/*",
            query.query.strip(),
            *existing_roots,
        ]
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        results: list[SearchResult] = []
        seen: set[str] = set()
        warning: Optional[str] = None

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert proc.stdout is not None
            deadline = time.monotonic() + 2.0
            try:
                while len(results) < query.limit:
                    if cancel_event and cancel_event.is_set():
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        warning = "ripgrep reached latency budget"
                        break
                    raw_bytes = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
                    if not raw_bytes:
                        break
                    try:
                        ev = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if ev.get("type") != "match":
                        continue
                    d = ev.get("data", {})
                    pstr = d.get("path", {}).get("text", "")
                    if not pstr or pstr in seen:
                        continue
                    seen.add(pstr)
                    p = Path(pstr)
                    kind = classify_media(p)
                    line_num = d.get("line_number")
                    snip = (d.get("lines", {}).get("text") or "").strip()[:300]
                    results.append(
                        SearchResult(
                            id=f"rg:{hashlib.md5(pstr.encode()).hexdigest()[:10]}",
                            title=p.name,
                            snippet=snip,
                            media_type=kind,
                            provider=self.name,
                            backend="ripgrep",
                            path=pstr,
                            line=line_num,
                            score=9.5,
                            media=build_media_attachments(pstr, kind, {}),
                            provenance=Provenance(provider=self.name, backend="ripgrep", location=pstr, retrieved_at=now_iso),
                        )
                    )
            except asyncio.TimeoutError:
                warning = "ripgrep reached latency budget"
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        except Exception as exc:
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[], warning=str(exc))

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
            available=bool(self.config.rg_path),
            capabilities=self.capabilities,
            details={"rg_path": self.config.rg_path, "roots": len(self._roots_ref)},
        )
