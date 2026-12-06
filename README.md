# Search + Nexus Agent Search Platform

This repository unifies:
1. **Nexus Agent Search Platform** (`nexus/`, `web/`, `start.ps1`) — a cross-platform, low-latency **local information retrieval**, **deterministic web manipulation**, **rich media**, and **streaming agent inference** platform.
2. **Search** (`Sources/`, `Engine/`, `bench`, `bench-mcp`) — the small, fast, quiet WebKit browser for macOS by [Office Commun](https://officecommun.com) whose deterministic `bench-mcp` handle contract and streaming `search-ai-engine.cpp` inspired Nexus.

---

## Nexus Agent Search Platform

### Learned & Integrated Local Infrastructure

| Local System | What Nexus Learned & Integrated |
|---|---|
| `bench-mcp` (Search) | Deterministic snapshot-bound handles (`p1.s1.e4`), stale-handle `Refusal(code, message, hint)` errors, accessible DOM snapshots, and password/card redaction |
| `Engine/search-ai-engine.cpp` | Token-by-token streaming inference with instant mid-generation cancellation (`Esc` barge-in) and untrusted web prompt isolation |
| `Agent Reach` (`~/.agent-reach`) | Unified `SearchItem` envelope + live CLI integration for GitHub, YouTube, Reddit, Bilibili, and Web channels |
| `SearXNG` (`~/searxng`) | Local metasearch integration (`http://localhost:8888/search?format=json`) with automatic DuckDuckGo HTML fallback |
| `HII Service` (`~/.hii/service`) | Live read integration with `~/.hii/memory/index.json` + unified FastAPI + MCP server pattern |
| `rg` / `fd` / `SQLite FTS5` | Sub-50ms hybrid local retrieval merging WAL-mode FTS5, live ripgrep, and rich-media indexing |
| Local LLM Runtimes | Auto-probes Ollama (`:11434`), LM Studio (`:1234`), `llama-server` (`:8080`), or custom OpenAI-compatible endpoints, with instant extractive fallback |

### Dual-Lane Zero-Lag Architecture

1. **Human Fast Lane (REST + Debounced UI)**: Typing in the omnibox triggers 60ms local FTS5 + `rg` + HII search without waiting for agent inference. Clicking directly on the live browser canvas or media gallery responds immediately.
2. **Agent Streaming Lane (`/ws/agent` WebSocket)**: Parallel local + web + browser tool execution with live latency telemetry pills, streamed Markdown output, rich-media strip, and **instant `Esc` / new-prompt barge-in cancellation**.

### Quickstart (Windows / Cross-Platform)

```powershell
.\start.ps1
```

Then open **http://127.0.0.1:8765**.

### MCP Server (Claude Code / Codex / HII)

```powershell
python -m nexus.mcp_server
```

---

## Search (macOS Browser)

A small, fast, quiet web browser for the Mac, by [Office Commun](https://officecommun.com).

![Search, with its tabs down the left and a page taking the rest of the window](.github/screenshot.png)

**[Download for macOS →](https://searchbrowser.app)** · macOS 14 or later · free · about 10 MB

Or with [Homebrew](https://brew.sh): `brew install --cask driceroland/tap/search`

- **One field.** Type an address and you go there; type words and you search.
- **Tabs that stay out of the way.** Pin pages, Split View (`⌥⌘N`), Reading mode (`⇧⌘R`), Hide anything (`⇧⌘H`), built-in `WKContentRuleList` ad blocker, Picture-in-Picture (`⇧⌘P`), Keychain passwords, and `WKWebExtension` Chrome extension support.
- **Building on macOS**: `swift build` or `./build.sh` (macOS 14+, Xcode 16 / Swift 6).
- **Agent driving on macOS**: `./bench` and `./bench-mcp` over the local Unix socket.

### License

MIT — see [LICENSE](LICENSE). "Search" and the app icon are Office Commun's; please rename a fork before distributing it under another name.
