"""Zero-dependency JSON-RPC stdio MCP server for Nexus Agent Search Platform.

Follows the exact stdio MCP contract learned from C:\\Users\\ummin\\Search\\bench-mcp
and C:\\Users\\ummin\\chatgpt-history-mcp so Claude Code, Codex, and HII can call:
- nexus_local_search
- nexus_web_search
- nexus_open_page
- nexus_read_page
- nexus_click_handle
- nexus_type_handle
- nexus_scroll_page
- nexus_media_gallery
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from .config import discover_local_infra
from .local_retrieval import LocalRetrievalEngine
from .models import Refusal
from .web_manipulator import WebManipulator
from .web_search import WebSearchEngine


TOOLS = [
    {
        "name": "nexus_local_search",
        "description": "Fast hybrid local search across SQLite FTS5, live ripgrep, HII memory, and rich media.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "media_filter": {"type": "string", "default": "all"},
                "limit": {"type": "integer", "default": 12},
            },
            "required": ["query"],
        },
    },
    {
        "name": "nexus_web_search",
        "description": "Multi-backend web search (SearXNG, Agent-Reach, DuckDuckGo fallback).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "category": {"type": "string", "default": "general"},
                "channel": {"type": "string", "default": "auto"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "nexus_open_page",
        "description": "Open a URL in the warm Playwright browser and return a deterministic PageSnapshot with element handles.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "page_id": {"type": "string"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "nexus_read_page",
        "description": "Refresh accessible DOM handles, text, rich media, and screenshot for an open page.",
        "inputSchema": {
            "type": "object",
            "properties": {"page_id": {"type": "string"}},
            "required": ["page_id"],
        },
    },
    {
        "name": "nexus_click_handle",
        "description": "Click an element by its snapshot-bound handle (e.g. p1.s1.e4). Fails with stale_element if outdated.",
        "inputSchema": {
            "type": "object",
            "properties": {"handle": {"type": "string"}},
            "required": ["handle"],
        },
    },
    {
        "name": "nexus_type_handle",
        "description": "Type text into an input element handle (e.g. p1.s1.e2) and optionally press Enter.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "handle": {"type": "string"},
                "text": {"type": "string"},
                "submit": {"type": "boolean", "default": False},
            },
            "required": ["handle", "text"],
        },
    },
    {
        "name": "nexus_media_gallery",
        "description": "List indexed local rich media (images, videos, audio, PDFs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "kind": {"type": "string", "default": "all"},
                "limit": {"type": "integer", "default": 24},
            },
        },
    },
]


class NexusMCPServer:
    def __init__(self) -> None:
        self.infra = discover_local_infra()
        self.local_engine = LocalRetrievalEngine(self.infra)
        self.web_search = WebSearchEngine(self.infra)
        self.web_manip = WebManipulator(headless=True)

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "nexus_local_search":
                res = await self.local_engine.search(
                    args["query"],
                    media_filter=args.get("media_filter", "all"),
                    limit=int(args.get("limit", 12)),
                )
                return res.model_dump()
            if name == "nexus_web_search":
                res = await self.web_search.search(
                    args["query"],
                    category=args.get("category", "general"),
                    channel=args.get("channel", "auto"),
                    limit=int(args.get("limit", 10)),
                )
                return res.model_dump()
            if name == "nexus_open_page":
                snap = await self.web_manip.open_page(args["url"], page_id=args.get("page_id"))
                return snap.model_dump()
            if name == "nexus_read_page":
                snap = await self.web_manip.read_page(args["page_id"])
                return snap.model_dump()
            if name == "nexus_click_handle":
                snap = await self.web_manip.click_handle(args["handle"])
                return snap.model_dump()
            if name == "nexus_type_handle":
                snap = await self.web_manip.type_handle(
                    args["handle"], args["text"], submit=bool(args.get("submit", False))
                )
                return snap.model_dump()
            if name == "nexus_media_gallery":
                items = await self.local_engine.search_media_gallery(
                    query=args.get("query", ""),
                    kind=args.get("kind", "all"),
                    limit=int(args.get("limit", 24)),
                )
                return {"ok": True, "items": [i.model_dump() for i in items]}
            return Refusal("unknown_tool", f"Unknown tool: {name}").to_dict()
        except Refusal as ref:
            return ref.to_dict()
        except Exception as exc:
            return {"ok": False, "error": {"code": "internal_error", "message": str(exc)}}

    async def serve_stdio(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                continue

            req_id = req.get("id")
            method = req.get("method")
            params = req.get("params") or {}

            if method == "initialize":
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "nexus-agent-search", "version": "0.1.0"},
                    },
                }
            elif method == "notifications/initialized":
                continue
            elif method == "tools/list":
                resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
            elif method == "tools/call":
                result = await self.call_tool(params.get("name", ""), params.get("arguments") or {})
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]},
                }
            else:
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()

        await self.web_manip.close()
        await self.web_search.close()


def main() -> None:
    server = NexusMCPServer()
    asyncio.run(server.serve_stdio())


if __name__ == "__main__":
    main()
