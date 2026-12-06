"""CLI for centralized `search` infrastructure.

Examples:
    python -m search.cli query "ripgrep" --scope local
    python -m search.cli stream "fastapi" --scope all
    python -m search.cli media --kind image
    python -m search.cli providers
    python -m search.cli index --add-root C:\\Users\\ummin\\Documents
    python -m search.cli browser open https://example.com
    python -m search.cli serve --port 8765
    python -m search.cli mcp
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import uvicorn

from .mcp_server import SearchMCPServer
from .sdk import SearchClient


def _print_results(resp: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(resp, indent=2, ensure_ascii=False))
        return
    print(f"Query: {resp.get('query')} | {resp.get('total', 0)} hits | {resp.get('elapsed_ms', 0)}ms | providers: {resp.get('providers_used', [])}")
    for idx, r in enumerate(resp.get("results", []), start=1):
        loc = r.get("path") or r.get("url") or ""
        print(f"  {idx:2d}. [{r.get('provider')}:{r.get('media_type')}] {r.get('title')} — {loc}")
        if r.get("snippet"):
            print(f"      {r['snippet'][:140]}")


async def _run_async(args: argparse.Namespace) -> int:
    if args.cmd == "mcp":
        await SearchMCPServer().serve_stdio()
        return 0

    client = SearchClient()
    try:
        if args.cmd == "query":
            provs = [p.strip() for p in args.providers.split(",") if p.strip()] if args.providers else []
            res = await client.search(
                args.query,
                scope=args.scope,
                providers=provs,
                media_type=args.media,
                channel=args.channel,
                limit=args.limit,
                use_cache=not args.no_cache,
            )
            _print_results(res.model_dump(), args.json)
            return 0

        if args.cmd == "stream":
            provs = [p.strip() for p in args.providers.split(",") if p.strip()] if args.providers else []
            async for ev in client.stream_search(
                args.query, scope=args.scope, providers=provs, media_type=args.media, limit=args.limit
            ):
                if args.json:
                    print(json.dumps(ev, ensure_ascii=False), flush=True)
                elif ev.get("type") == "provider_batch":
                    print(f"[{ev['provider']}] {ev['count']} hits in {ev['elapsed_ms']}ms", flush=True)
                elif ev.get("type") == "done":
                    _print_results(ev, False)
            return 0

        if args.cmd == "media":
            items = await client.media_gallery(query=args.query, kind=args.kind, limit=args.limit)
            payload = {"ok": True, "total": len(items), "results": [i.model_dump() for i in items]}
            _print_results(payload, args.json)
            return 0

        if args.cmd == "providers":
            print(json.dumps(client.providers_status(), indent=2, ensure_ascii=False))
            return 0

        if args.cmd == "index":
            stats = await client.index_local(add_root=args.add_root)
            print(json.dumps(stats, indent=2, ensure_ascii=False))
            return 0

        if args.cmd == "browser":
            if args.browser_cmd == "open":
                snap = await client.open_page(args.url)
                print(json.dumps(snap.model_dump(), indent=2, ensure_ascii=False))
                return 0
    finally:
        await client.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="search", description="Centralized local + web search infrastructure CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_q = sub.add_parser("query", help="Run unified parallel search")
    p_q.add_argument("query")
    p_q.add_argument("--scope", default="all", choices=["all", "local", "web", "knowledge"])
    p_q.add_argument("--providers", default="")
    p_q.add_argument("--media", default="all")
    p_q.add_argument("--channel", default="auto")
    p_q.add_argument("--limit", type=int, default=20)
    p_q.add_argument("--no-cache", action="store_true")
    p_q.add_argument("--json", action="store_true")

    p_s = sub.add_parser("stream", help="Stream results incrementally as providers finish")
    p_s.add_argument("query")
    p_s.add_argument("--scope", default="all", choices=["all", "local", "web", "knowledge"])
    p_s.add_argument("--providers", default="")
    p_s.add_argument("--media", default="all")
    p_s.add_argument("--limit", type=int, default=20)
    p_s.add_argument("--json", action="store_true")

    p_m = sub.add_parser("media", help="Search indexed local rich media")
    p_m.add_argument("query", nargs="?", default="")
    p_m.add_argument("--kind", default="all", choices=["all", "image", "video", "audio", "pdf"])
    p_m.add_argument("--limit", type=int, default=30)
    p_m.add_argument("--json", action="store_true")

    sub.add_parser("providers", help="Show provider health and cache metrics")

    p_i = sub.add_parser("index", help="Index local files and rich media into FTS5")
    p_i.add_argument("--add-root", default=None)

    p_b = sub.add_parser("browser", help="Optional browser extraction")
    bsub = p_b.add_subparsers(dest="browser_cmd", required=True)
    p_bo = bsub.add_parser("open", help="Open URL and return accessible snapshot JSON")
    p_bo.add_argument("url")

    p_srv = sub.add_parser("serve", help="Start REST/SSE/WebSocket server and lightweight UI")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)

    sub.add_parser("mcp", help="Run stdio MCP server for HII, Codex, Claude, Pi")
    sub.add_parser("mcp-config", help="Print MCP registration snippets for HII, Codex, Claude Code, and Pi")

    args = parser.parse_args()
    if args.cmd == "mcp-config":
        py = sys.executable
        print("# Claude Code")
        print(f'claude mcp add search -- "{py}" -m search.mcp_server')
        print("\n# Codex")
        print(f'codex mcp add search -- "{py}" -m search.mcp_server')
        print("\n# HII")
        print(f"/mcp add search {py} -m search.mcp_server")
        print("/mcp refresh search")
        print("\n# Generic MCP JSON (Pi / Cursor / Antigravity)")
        print(json.dumps({"mcpServers": {"search": {"command": py, "args": ["-m", "search.mcp_server"]}}}, indent=2))
        return
    if args.cmd == "serve":
        uvicorn.run("search.api:app", host=args.host, port=args.port, log_level="info")
        return

    sys.exit(asyncio.run(_run_async(args)))


if __name__ == "__main__":
    main()
