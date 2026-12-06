"""Zero-dependency stdio MCP server exposing centralized `search` infrastructure.

Agent-independent: usable by HII, Codex, Claude Code, Pi, and any MCP client.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from .schema import Refusal
from .sdk import SearchClient


TOOLS = [
    {
        "name": "search_query",
        "description": "Unified parallel search across local FTS5, ripgrep, HII knowledge, and web metasearch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "enum": ["all", "local", "web", "knowledge"], "default": "all"},
                "providers": {"type": "array", "items": {"type": "string"}},
                "media_type": {"type": "string", "default": "all"},
                "channel": {"type": "string", "default": "auto"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_media",
        "description": "Search indexed local rich media (images, videos, audio, PDFs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "kind": {"type": "string", "default": "all"},
                "limit": {"type": "integer", "default": 24},
            },
        },
    },
    {
        "name": "search_read_file",
        "description": "Read a preview and metadata of a local file or PDF.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "search_providers",
        "description": "Inspect registered search providers, index counts, and cache stats.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "browser_open",
        "description": "Open a URL in the optional warm browser and return a deterministic PageSnapshot with element handles.",
        "inputSchema": {
            "type": "object",
            "properties": {"url": {"type": "string"}, "page_id": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "browser_read",
        "description": "Refresh accessible DOM handles, text, rich media, and screenshot for an open page.",
        "inputSchema": {
            "type": "object",
            "properties": {"page_id": {"type": "string"}},
            "required": ["page_id"],
        },
    },
    {
        "name": "browser_click",
        "description": "Click an element by its snapshot-bound handle (e.g. p1.s1.e4).",
        "inputSchema": {
            "type": "object",
            "properties": {"handle": {"type": "string"}},
            "required": ["handle"],
        },
    },
    {
        "name": "browser_type",
        "description": "Type text into an element handle and optionally press Enter.",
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
]


class SearchMCPServer:
    def __init__(self) -> None:
        self.client = SearchClient()

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "search_query":
                res = await self.client.search(
                    args["query"],
                    scope=args.get("scope", "all"),
                    providers=args.get("providers"),
                    media_type=args.get("media_type", "all"),
                    channel=args.get("channel", "auto"),
                    limit=int(args.get("limit", 20)),
                )
                return res.model_dump()
            if name == "search_media":
                items = await self.client.media_gallery(
                    query=args.get("query", ""),
                    kind=args.get("kind", "all"),
                    limit=int(args.get("limit", 24)),
                )
                return {"ok": True, "total": len(items), "results": [i.model_dump() for i in items]}
            if name == "search_read_file":
                return await self.client.read_file(args["path"])
            if name == "search_providers":
                return self.client.providers_status()
            if name == "browser_open":
                return (await self.client.open_page(args["url"], page_id=args.get("page_id"))).model_dump()
            if name == "browser_read":
                return (await self.client.read_page(args["page_id"])).model_dump()
            if name == "browser_click":
                return (await self.client.click_handle(args["handle"])).model_dump()
            if name == "browser_type":
                return (
                    await self.client.type_handle(args["handle"], args["text"], submit=bool(args.get("submit", False)))
                ).model_dump()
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
                        "serverInfo": {"name": "search", "version": "0.2.0"},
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

        await self.client.close()


def main() -> None:
    asyncio.run(SearchMCPServer().serve_stdio())


if __name__ == "__main__":
    main()
