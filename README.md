# search

Centralized, high-performance, **model-independent** and **agent-independent** search infrastructure.

**Search is the product; agents and applications (HII, Codex, Claude, Pi, local models, web apps) are consumers of it.**

```
HII · Codex · Claude · Pi · Local Models · Apps
                      │
      REST · SSE · WebSocket · MCP · CLI · SDK
                      │
                   [search]
   Query Routing · Parallel Retrieval · RRF Ranking
        Caching · Normalization · Streaming
                      │
  ┌──────────┬────────┼────────┬──────────┬────────┐
  Local FTS5  ripgrep  HII Mem  Web/Meta   Browser
  & Media     (live)   (JSON)   SearXNG /  (Opt.)
                                AgentReach
```

---

## Core Capabilities

- **Centralized access, distributed retrieval**: One `SearchRouter` coordinates replaceable providers in parallel, merges results via Reciprocal Rank Fusion (RRF), deduplicates by canonical location, and streams batches progressively as each provider finishes.
- **Model-independent & agent-independent**: Zero LLM dependency. Works identically for humans, scripts, and any agent runtime.
- **Low latency**: WAL-mode SQLite FTS5, sub-50ms live `rg` filesystem search, TTL+LRU query caching, progressive SSE/WebSocket streaming, and instant query cancellation.
- **Rich media**: Indexes and serves images (cached WebP thumbnails), video/audio (HTTP Range streaming), PDFs (`pypdf`), code, and markdown with structured provenance.
- **Optional browser extraction**: Warm Playwright provider implementing deterministic snapshot-bound handles (`p1.s1.e4`), stale-handle `Refusal` errors, and password redaction (modeled after `bench-mcp`).

---

## Consumer Interfaces

| Interface | Entry Point |
|---|---|
| **Python SDK** | `from search import SearchClient` |
| **CLI** | `python -m search.cli query "ripgrep" --scope local` |
| **REST API** | `GET /v1/search`, `GET /v1/providers`, `GET /v1/media/gallery`, `POST /v1/index` |
| **Streaming API** | `GET /v1/search/stream` (SSE) & `WS /v1/ws/search` (WebSocket with cancel) |
| **MCP Server** | `python -m search.mcp_server` (for HII, Codex, Claude Code, Pi) |
| **Lightweight UI** | `.\start.ps1` → `http://127.0.0.1:8765` |

### Quickstart

```powershell
# Start REST/SSE/WS server + lightweight search UI
.\start.ps1

# Query from CLI
python -m search.cli query "router" --scope local
python -m search.cli stream "fastapi" --scope all
python -m search.cli providers
python -m search.cli media --kind image

# Run MCP server over stdio
python -m search.mcp_server
```

---

## macOS Browser (`Sources/`, `Engine/`, `bench-mcp`)

This repository also contains the macOS WebKit `Search` browser source (by Office Commun, MIT License) whose deterministic `bench-mcp` handle contract informed `search/providers/browser.py`. Build on macOS 14+ with `swift build` or `./build.sh`.

### License

MIT — see [LICENSE](LICENSE).
