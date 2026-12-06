# Nexus Agent Search Platform

A unified, low-latency **local information retrieval**, **deterministic web manipulation**, **rich media**, and **streaming agent inference** platform built by synthesizing the best patterns from your local agent search infrastructure.

## Learned & Integrated Local Infrastructure

| Local System | What Nexus Learned & Integrated |
|---|---|
| `Search/bench-mcp` | Deterministic snapshot-bound handles (`p1.s1.e4`), stale-handle `Refusal(code, message, hint)` errors, accessible DOM snapshots, and password/card redaction |
| `Search/Engine/search-ai-engine.cpp` | Token-by-token streaming inference with instant mid-generation cancellation (`Esc` barge-in) and untrusted web prompt isolation |
| `Agent Reach` (`~/.agent-reach`) | Unified `SearchItem` envelope + live CLI integration for GitHub, YouTube, Reddit, Bilibili, and Web channels |
| `SearXNG` (`~/searxng`) | Local metasearch integration (`http://localhost:8888/search?format=json`) with automatic DuckDuckGo HTML fallback |
| `HII Service` (`~/.hii/service`) | Live read integration with `~/.hii/memory/index.json` + unified FastAPI + MCP server pattern |
| `rg` / `fd` / `SQLite FTS5` | Sub-50ms hybrid local retrieval merging WAL-mode FTS5, live ripgrep, and rich-media indexing |
| Local LLM Runtimes | Auto-probes Ollama (`:11434`), LM Studio (`:1234`), `llama-server` (`:8080`), or custom OpenAI-compatible endpoints, with instant extractive fallback |

## Dual-Lane Zero-Lag Architecture

1. **Human Fast Lane (REST + Debounced UI)**: Typing in the omnibox triggers 60ms local FTS5 + `rg` + HII search without waiting for agent inference. Clicking directly on the live browser canvas or media gallery responds immediately.
2. **Agent Streaming Lane (`/ws/agent` WebSocket)**: Parallel local + web + browser tool execution with live latency telemetry pills, streamed Markdown output, rich-media strip, and **instant `Esc` / new-prompt barge-in cancellation**.

## Quickstart

```powershell
cd C:\Users\ummin\.gemini\antigravity\scratch\nexus-agent-search
.\start.ps1
```

Then open **http://127.0.0.1:8765**.

## MCP Server (Claude Code / Codex / HII)

```powershell
python -m nexus.mcp_server
```
