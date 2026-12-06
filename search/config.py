"""Auto-discovery and configuration for centralized local search infrastructure.

Model-independent and agent-independent: discovers local binaries, indexes,
metasearch engines, and knowledge stores without coupling to any LLM or agent.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


HOME = Path.home()
REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DB_PATH = DATA_DIR / "search_index.sqlite3"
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
class SearchConfig:
    rg_path: Optional[str] = None
    fd_path: Optional[str] = None
    ffmpeg_path: Optional[str] = None
    agent_reach_path: Optional[str] = None
    hii_memory_path: Optional[str] = None
    searxng_url: str = "http://localhost:8888"
    default_roots: list[str] = field(default_factory=list)
    cache_ttl_sec: float = 45.0
    cache_max_entries: int = 256
    db_path: Path = DB_PATH


def load_config() -> SearchConfig:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    SHOT_DIR.mkdir(parents=True, exist_ok=True)

    rg_path = _find_bin("rg")
    fd_path = _find_bin("fd")
    ffmpeg_path = _find_bin("ffmpeg")
    agent_reach_path = _find_bin("agent-reach", [HOME / ".local" / "bin" / "agent-reach.exe"])

    hii_mem = HOME / ".hii" / "memory" / "index.json"
    hii_memory_path = str(hii_mem) if hii_mem.exists() else None

    env_roots = os.environ.get("SEARCH_ROOTS", "").strip()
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

    return SearchConfig(
        rg_path=rg_path,
        fd_path=fd_path,
        ffmpeg_path=ffmpeg_path,
        agent_reach_path=agent_reach_path,
        hii_memory_path=hii_memory_path,
        searxng_url=os.environ.get("SEARCH_SEARXNG_URL", "http://localhost:8888"),
        default_roots=default_roots,
        cache_ttl_sec=float(os.environ.get("SEARCH_CACHE_TTL", "45")),
        cache_max_entries=int(os.environ.get("SEARCH_CACHE_MAX", "256")),
        db_path=Path(os.environ.get("SEARCH_DB_PATH", str(DB_PATH))),
    )
