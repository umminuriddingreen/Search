"""Configuration and auto-discovery of local agent search infrastructure.

Discovers and integrates with existing local tools on this system:
- Ripgrep (rg) & fd for sub-50ms live filesystem search
- HII local memory & service (http://127.0.0.1:8000, ~/.hii/memory/index.json)
- Agent Reach CLI (~/.local/bin/agent-reach.exe) for multi-platform search/read
- Local SearXNG instance (http://localhost:8888)
- Local inference runtimes (Ollama :11434, LM Studio :1234, llama-server :8080, or custom OpenAI-compatible endpoint)
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


HOME = Path.home()
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "nexus_index.sqlite3"
THUMB_DIR = DATA_DIR / "thumbnails"
SHOT_DIR = DATA_DIR / "screenshots"


def _find_bin(name: str, extra_paths: Optional[list[Path]] = None) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    for p in extra_paths or []:
        if p.exists():
            return str(p)
    return None


@dataclass
class LocalInfraSnapshot:
    rg_path: Optional[str] = None
    fd_path: Optional[str] = None
    ffmpeg_path: Optional[str] = None
    agent_reach_path: Optional[str] = None
    llama_server_path: Optional[str] = None
    hii_memory_path: Optional[str] = None
    hii_service_url: str = "http://127.0.0.1:8000"
    searxng_url: str = "http://localhost:8888"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    default_roots: list[str] = field(default_factory=list)


def discover_local_infra() -> LocalInfraSnapshot:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    SHOT_DIR.mkdir(parents=True, exist_ok=True)

    rg_path = _find_bin("rg")
    fd_path = _find_bin("fd")
    ffmpeg_path = _find_bin("ffmpeg")
    agent_reach_path = _find_bin(
        "agent-reach",
        [HOME / ".local" / "bin" / "agent-reach.exe"],
    )
    llama_server_path = _find_bin(
        "llama-server",
        [HOME / "llama.cpp" / "llama-server.exe"],
    )

    hii_mem = HOME / ".hii" / "memory" / "index.json"
    hii_memory_path = str(hii_mem) if hii_mem.exists() else None

    # Default roots for local retrieval (safe, high-signal user directories)
    env_roots = os.environ.get("NEXUS_SEARCH_ROOTS", "").strip()
    if env_roots:
        default_roots = [r.strip() for r in env_roots.split(";") if r.strip() and Path(r.strip()).exists()]
    else:
        candidates = [
            HOME / ".gemini" / "antigravity" / "scratch",
            HOME / "Documents",
            HOME / "Search",
            HOME / "searxng-research-site",
            HOME / "chatgpt-history-mcp",
        ]
        default_roots = [str(p) for p in candidates if p.exists()]

    return LocalInfraSnapshot(
        rg_path=rg_path,
        fd_path=fd_path,
        ffmpeg_path=ffmpeg_path,
        agent_reach_path=agent_reach_path,
        llama_server_path=llama_server_path,
        hii_memory_path=hii_memory_path,
        hii_service_url=os.environ.get("NEXUS_HII_URL", "http://127.0.0.1:8000"),
        searxng_url=os.environ.get("NEXUS_SEARXNG_URL", "http://localhost:8888"),
        llm_base_url=os.environ.get("NEXUS_LLM_BASE_URL", ""),
        llm_api_key=os.environ.get("NEXUS_LLM_API_KEY", os.environ.get("OPENAI_API_KEY", "")),
        llm_model=os.environ.get("NEXUS_LLM_MODEL", ""),
        default_roots=default_roots,
    )
