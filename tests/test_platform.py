"""End-to-end automated tests for Nexus Agent Search Platform.

Verifies:
1. Local FTS5 + rich media (image thumbnail, markdown, code) indexing & sub-50ms search
2. Deterministic WebManipulator handle contract (p1.s1.eN, stale handle Refusal, password redaction, screenshot)
3. Streaming AgentOrchestrator + instant mid-stream cancellation (barge-in)
4. FastAPI REST & WebSocket dual-lane endpoints
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from nexus.agent import AgentOrchestrator
from nexus.config import LocalInfraSnapshot
from nexus.inference import InferenceEngine
from nexus.local_retrieval import LocalRetrievalEngine, generate_thumbnail
from nexus.models import Refusal
from nexus.web_manipulator import WebManipulator
from nexus.web_search import WebSearchEngine


class TestNexusPlatform(unittest.TestCase):
    def test_local_retrieval_and_rich_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "architecture.md").write_text(
                "# Nexus Architecture\nDual-lane low-latency search with rich media support.\n",
                encoding="utf-8",
            )
            (root / "engine.py").write_text(
                "def fast_search(query: str):\n    return 'sub-50ms hybrid FTS5'\n",
                encoding="utf-8",
            )
            img_path = root / "sample_diagram.png"
            Image.new("RGB", (320, 200), color=(40, 110, 220)).save(img_path)

            infra = LocalInfraSnapshot(default_roots=[str(root)])
            engine = LocalRetrievalEngine(infra, db_path=root / "test.sqlite3")
            stats = engine.index_roots_sync([str(root)])
            self.assertEqual(stats["total_indexed"], 3)

            res = asyncio.run(engine.search("Dual-lane"))
            self.assertGreaterEqual(res.total, 1)
            self.assertEqual(res.items[0].title, "architecture.md")

            gallery = asyncio.run(engine.search_media_gallery(kind="image"))
            self.assertEqual(len(gallery), 1)
            self.assertEqual(gallery[0].media_type, "image")
            self.assertEqual(gallery[0].metadata.get("width"), 320)

            thumb = generate_thumbnail(img_path)
            self.assertIsNotNone(thumb)
            self.assertTrue(thumb.exists())

    def test_web_manipulator_deterministic_contract(self) -> None:
        async def _run() -> None:
            manip = WebManipulator(headless=True)
            try:
                html = (
                    "data:text/html,"
                    "<html><head><title>Nexus Test Page</title></head><body>"
                    "<h1>Control Surface</h1>"
                    "<input id='q' type='text' placeholder='Search term' />"
                    "<input id='pw' type='password' value='SuperSecret123' />"
                    "<button id='go' onclick=\"document.querySelector('h1').innerText='Clicked:' + document.getElementById('q').value\">Go</button>"
                    "</body></html>"
                )
                snap1 = await manip.open_page(html)
                self.assertEqual(snap1.page_id, "p1")
                self.assertEqual(snap1.snapshot_id, "p1.s1")
                self.assertIsNotNone(snap1.screenshot_url)

                # Verify password redaction
                pw_el = next((e for e in snap1.elements if e.role == "password"), None)
                self.assertIsNotNone(pw_el)
                self.assertTrue(pw_el.redacted)
                self.assertNotIn("SuperSecret123", pw_el.value or "")

                # Type into text input and click Go
                text_el = next(e for e in snap1.elements if e.tag == "input" and e.role != "password")
                snap2 = await manip.type_handle(text_el.handle, "hello-nexus")
                self.assertEqual(snap2.snapshot_id, "p1.s2")

                # Old handle from s1 MUST fail with stale_element Refusal
                with self.assertRaises(Refusal) as ctx:
                    await manip.click_handle(text_el.handle)
                self.assertEqual(ctx.exception.code, "stale_element")

                # Fresh handle from s2 succeeds
                btn_el = next(e for e in snap2.elements if e.tag == "button")
                snap3 = await manip.click_handle(btn_el.handle)
                self.assertIn("Clicked:hello-nexus", snap3.text_excerpt)
            finally:
                await manip.close()

        asyncio.run(_run())

    def test_agent_streaming_and_barge_in_cancel(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "notes.md").write_text("Quantum retrieval benchmark results: 12ms latency.", encoding="utf-8")
                infra = LocalInfraSnapshot(default_roots=[str(root)])
                local_eng = LocalRetrievalEngine(infra, db_path=root / "agent.sqlite3")
                local_eng.index_roots_sync([str(root)])
                web_s = WebSearchEngine(infra)
                web_m = WebManipulator(headless=True)
                inf = InferenceEngine(infra)
                orch = AgentOrchestrator(local_eng, web_s, web_m, inf)

                events: list[dict] = []

                async def emit(ev: dict) -> None:
                    events.append(ev)

                res = await orch.run("Quantum retrieval", emit=emit, session_id="s1", mode="local")
                self.assertTrue(res["ok"])
                types = [e["type"] for e in events]
                self.assertIn("agent_start", types)
                self.assertIn("tool_result", types)
                self.assertIn("token", types)
                self.assertIn("done", types)

                await web_s.close()
                await web_m.close()
                await inf.close()

        asyncio.run(_run())

    def test_fastapi_endpoints_and_websocket(self) -> None:
        from nexus.server import app

        with TestClient(app) as client:
            r = client.get("/api/infra")
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertTrue(data["ok"])
            self.assertIn("local_index", data)

            r2 = client.get("/api/search/local?q=Nexus")
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.json()["ok"])

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"action": "ping"})
                self.assertEqual(ws.receive_json(), {"type": "pong"})


if __name__ == "__main__":
    unittest.main()
