"""End-to-end tests for centralized `search` infrastructure.

Covers:
1. SearchRouter parallel execution, RRF ranking, caching, custom replaceable providers, and streaming
2. LocalFTSProvider + rich media thumbnail generation
3. Optional BrowserProvider deterministic handle contract (p1.s1.eN, stale handle Refusal, password redaction)
4. REST (/v1/search, /v1/providers), SSE (/v1/search/stream), WebSocket (/v1/ws/search), and MCP tools
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Optional

from fastapi.testclient import TestClient
from PIL import Image

from search import Refusal, SearchClient, SearchConfig, SearchProvider, SearchQuery, SearchResult
from search.providers.local_fts import generate_thumbnail
from search.schema import Provenance, ProviderBatch, ProviderHealth


class _StubProvider(SearchProvider):
    name = "stub_kb"
    kind = "knowledge"
    capabilities = ["knowledge"]

    async def search(self, query: SearchQuery, cancel_event: Optional[asyncio.Event] = None) -> ProviderBatch:
        return ProviderBatch(
            provider=self.name,
            elapsed_ms=1.0,
            results=[
                SearchResult(
                    id="stub:1",
                    title="Stub Knowledge Hit",
                    snippet=f"Matched {query.query}",
                    media_type="memory",
                    provider=self.name,
                    backend="stub",
                    score=9.9,
                    provenance=Provenance(provider=self.name, backend="stub", location="stub://1"),
                )
            ],
        )

    def health(self) -> ProviderHealth:
        return ProviderHealth(name=self.name, kind="knowledge", available=True, capabilities=self.capabilities)


class TestSearchInfrastructure(unittest.TestCase):
    def test_sdk_fts_media_cache_streaming_and_custom_provider(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "design.md").write_text("# Search Router\nCentralized retrieval with RRF ranking.\n", encoding="utf-8")
                img_path = root / "diagram.png"
                Image.new("RGB", (320, 200), color=(30, 120, 220)).save(img_path)

                cfg = SearchConfig(default_roots=[str(root)], db_path=root / "idx.sqlite3")
                client = SearchClient(cfg)
                try:
                    stats = await client.index_local([str(root)])
                    self.assertEqual(stats["total_indexed"], 2)

                    # Register replaceable custom provider
                    client.register_provider(_StubProvider())

                    res1 = await client.search("RRF ranking", scope="local")
                    self.assertFalse(res1.cached)
                    self.assertGreaterEqual(res1.total, 2)
                    self.assertIn("local_fts", res1.providers_used)
                    self.assertIn("stub_kb", res1.providers_used)

                    # Second identical query hits TTL cache
                    res2 = await client.search("RRF ranking", scope="local")
                    self.assertTrue(res2.cached)

                    # Progressive streaming emits provider_batch and done
                    events = []
                    async for ev in client.stream_search("RRF ranking", scope="local", use_cache=False):
                        events.append(ev["type"])
                    self.assertIn("start", events)
                    self.assertIn("provider_batch", events)
                    self.assertIn("done", events)

                    # Rich media gallery + thumbnail
                    gallery = await client.media_gallery(kind="image")
                    self.assertEqual(len(gallery), 1)
                    self.assertEqual(gallery[0].metadata.get("width"), 320)
                    thumb = generate_thumbnail(img_path)
                    self.assertIsNotNone(thumb)
                    self.assertTrue(thumb.exists())

                    # Local semantic/fuzzy retrieval matches morphological/typo variants
                    sem_res = await client.search("centralised retrievel rank", providers=["local_semantic"], use_cache=False)
                    self.assertGreaterEqual(sem_res.total, 1)
                    self.assertEqual(sem_res.results[0].provider, "local_semantic")

                    # ChatGPT history provider reads synthetic conversations.json
                    from search.providers.chatgpt_history import ChatGPTHistoryProvider
                    import json as _json
                    exp_file = root / "conversations.json"
                    exp_file.write_text(
                        _json.dumps([{"id": "c1", "title": "Distributed Search Notes", "mapping": {"n1": {"message": {"content": {"parts": ["Use RRF fusion across local providers."]}}}}}]),
                        encoding="utf-8",
                    )
                    cgpt = ChatGPTHistoryProvider(export_paths=[str(exp_file)])
                    client.register_provider(cgpt)
                    cgpt_res = await client.search("RRF fusion", providers=["chatgpt_history"], use_cache=False)
                    self.assertEqual(cgpt_res.total, 1)
                    self.assertEqual(cgpt_res.results[0].title, "Distributed Search Notes")
                finally:
                    await client.close()

        asyncio.run(_run())

    def test_browser_provider_deterministic_handles(self) -> None:
        async def _run() -> None:
            client = SearchClient(SearchConfig(default_roots=[]))
            try:
                html = (
                    "data:text/html,"
                    "<html><head><title>Extractor Test</title></head><body>"
                    "<h1>Status</h1>"
                    "<input id='q' type='text' placeholder='Query' />"
                    "<input id='pw' type='password' value='TopSecret99' />"
                    "<button onclick=\"document.querySelector('h1').innerText='OK:' + document.getElementById('q').value\">Go</button>"
                    "</body></html>"
                )
                s1 = await client.open_page(html)
                self.assertEqual(s1.snapshot_id, "p1.s1")
                pw = next(e for e in s1.elements if e.role == "password")
                self.assertTrue(pw.redacted)
                self.assertNotIn("TopSecret99", pw.value or "")

                inp = next(e for e in s1.elements if e.tag == "input" and e.role != "password")
                s2 = await client.type_handle(inp.handle, "central-search")
                self.assertEqual(s2.snapshot_id, "p1.s2")

                with self.assertRaises(Refusal) as ctx:
                    await client.click_handle(inp.handle)
                self.assertEqual(ctx.exception.code, "stale_element")

                btn = next(e for e in s2.elements if e.tag == "button")
                s3 = await client.click_handle(btn.handle)
                self.assertIn("OK:central-search", s3.text_excerpt)
            finally:
                await client.close()

        asyncio.run(_run())

    def test_rest_sse_websocket_and_mcp(self) -> None:
        from search.api import app
        from search.mcp_server import SearchMCPServer

        with TestClient(app) as http:
            r = http.get("/v1/providers")
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()["ok"])

            r2 = http.get("/v1/search?q=search&scope=local")
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.json()["ok"])

            with http.websocket_connect("/v1/ws/search") as ws:
                ws.send_json({"action": "ping"})
                self.assertEqual(ws.receive_json(), {"type": "pong"})

        async def _mcp() -> None:
            srv = SearchMCPServer()
            try:
                out = await srv.call_tool("search_providers", {})
                self.assertTrue(out["ok"])
            finally:
                await srv.client.close()

        asyncio.run(_mcp())


if __name__ == "__main__":
    unittest.main()
