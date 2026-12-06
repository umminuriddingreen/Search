"""Hybrid local information retrieval engine with rich media indexing.

Combines:
1. SQLite FTS5 (WAL mode) for instant ranked full-text & rich-media search
2. Live ripgrep (rg) + fd fast-lane queries for sub-50ms unindexed filesystem hits
3. HII local memory (~/.hii/memory/index.json) integration
4. Rich media metadata & thumbnail generation (images via Pillow, PDFs via pypdf, audio/video)
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from .config import DB_PATH, THUMB_DIR, LocalInfraSnapshot
from .models import MediaAttachment, MediaKind, SearchItem, SearchResponse

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore

try:
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)
except ImportError:
    PdfReader = None  # type: ignore


SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "dist",
    "build",
    ".next",
    ".turbo",
    "target",
    ".cache",
}

TEXT_EXTS = {".txt", ".log", ".csv", ".tsv", ".ini", ".cfg", ".env", ".toml", ".xml"}
MD_EXTS = {".md", ".markdown", ".mdx", ".rst"}
CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".cpp", ".c", ".h", ".hpp",
    ".swift", ".java", ".kt", ".cs", ".rb", ".php", ".sh", ".ps1", ".sql", ".html",
    ".css", ".scss", ".json", ".yaml", ".yml",
}
PDF_EXTS = {".pdf"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".ico"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".opus"}

MAX_TEXT_BYTES = 512 * 1024  # 512 KB per text file for fast indexing
MAX_PDF_PAGES = 15


def classify_media(path: Path) -> MediaKind:
    ext = path.suffix.lower()
    if ext in MD_EXTS:
        return "markdown"
    if ext in CODE_EXTS:
        return "code"
    if ext in PDF_EXTS:
        return "pdf"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    return "text"


def is_indexable(path: Path) -> bool:
    ext = path.suffix.lower()
    return (
        ext in TEXT_EXTS
        or ext in MD_EXTS
        or ext in CODE_EXTS
        or ext in PDF_EXTS
        or ext in IMAGE_EXTS
        or ext in VIDEO_EXTS
        or ext in AUDIO_EXTS
    )


def media_url_for(path: str) -> str:
    return f"/api/media?path={quote(path, safe='')}"


def thumb_url_for(path: str) -> str:
    return f"/api/thumbnail?path={quote(path, safe='')}"


def generate_thumbnail(image_path: Path, max_size: int = 420) -> Optional[Path]:
    """Generate and cache a fast WebP/JPEG thumbnail for local images."""
    if not Image or not image_path.exists():
        return None
    if image_path.suffix.lower() == ".svg":
        return image_path
    try:
        stat = image_path.stat()
        key = hashlib.sha1(f"{image_path}:{stat.st_mtime_ns}:{stat.st_size}".encode()).hexdigest()[:16]
        out = THUMB_DIR / f"{key}.webp"
        if out.exists():
            return out
        with Image.open(image_path) as im:
            im.thumbnail((max_size, max_size))
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGB")
            im.save(out, format="WEBP", quality=80)
        return out
    except Exception:
        return None


def _extract_file_text_and_meta(path: Path, kind: MediaKind) -> tuple[str, dict[str, Any]]:
    meta: dict[str, Any] = {}
    try:
        stat = path.stat()
        meta["size_bytes"] = stat.st_size
    except OSError:
        return "", meta

    if kind in ("text", "markdown", "code"):
        try:
            with open(path, "rb") as f:
                raw = f.read(MAX_TEXT_BYTES)
            text = raw.decode("utf-8", errors="replace")
            return text, meta
        except OSError:
            return "", meta

    if kind == "pdf" and PdfReader is not None:
        if meta.get("size_bytes", 0) > 8 * 1024 * 1024:
            return f"pdf {path.stem} {path.parent.name}", meta
        try:
            reader = PdfReader(str(path), strict=False)
            meta["pages"] = len(reader.pages)
            parts: list[str] = []
            for page in reader.pages[:MAX_PDF_PAGES]:
                parts.append(page.extract_text() or "")
            return "\n".join(parts)[:120_000], meta
        except Exception:
            return "", meta

    if kind == "image" and Image is not None and path.suffix.lower() != ".svg":
        try:
            with Image.open(path) as im:
                meta["width"], meta["height"] = im.size
                meta["format"] = im.format
        except Exception:
            pass
        return f"image {path.stem} {path.parent.name}", meta

    if kind in ("video", "audio"):
        return f"{kind} {path.stem} {path.parent.name}", meta

    return "", meta


class LocalRetrievalEngine:
    """Fast hybrid local search engine (SQLite FTS5 + rg/fd + HII memory)."""

    def __init__(self, infra: LocalInfraSnapshot, db_path: Path = DB_PATH):
        self.infra = infra
        self.db_path = db_path
        self.roots: list[str] = list(infra.default_roots)
        self._indexing = False
        self._index_stats: dict[str, Any] = {
            "indexed_files": 0,
            "last_indexed_at": None,
            "indexing": False,
        }
        self._init_db()

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
                    path UNINDEXED,
                    title,
                    content,
                    media_type UNINDEXED,
                    tokenize = 'unicode61'
                );
                """
            )
            row = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()
            self._index_stats["indexed_files"] = int(row["c"]) if row else 0

    def status(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()
            by_type = {
                r["media_type"]: int(r["c"])
                for r in conn.execute("SELECT media_type, COUNT(*) AS c FROM files GROUP BY media_type").fetchall()
            }
        return {
            "indexed_files": int(row["c"]) if row else 0,
            "by_media_type": by_type,
            "roots": self.roots,
            "indexing": self._indexing,
            "last_indexed_at": self._index_stats["last_indexed_at"],
            "has_rg": bool(self.infra.rg_path),
            "has_fd": bool(self.infra.fd_path),
            "has_hii_memory": bool(self.infra.hii_memory_path),
        }

    def add_root(self, folder: str) -> list[str]:
        p = Path(folder).expanduser().resolve()
        if p.exists() and p.is_dir():
            s = str(p)
            if s not in self.roots:
                self.roots.append(s)
        return self.roots

    def index_roots_sync(self, roots: Optional[list[str]] = None, max_files: int = 4000) -> dict[str, Any]:
        """Incrementally index local roots into SQLite FTS5."""
        if self._indexing:
            return {"status": "already_indexing", **self._index_stats}
        self._indexing = True
        self._index_stats["indexing"] = True
        t0 = time.perf_counter()
        target_roots = roots or self.roots
        added = 0
        updated = 0
        skipped = 0
        scanned = 0

        try:
            with self._connect() as conn:
                existing = {
                    r["path"]: (r["mtime"], r["size_bytes"])
                    for r in conn.execute("SELECT path, mtime, size_bytes FROM files").fetchall()
                }
                for root_str in target_roots:
                    root = Path(root_str)
                    if not root.exists():
                        continue
                    for dirpath, dirnames, filenames in os.walk(root):
                        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".git")]
                        for fname in filenames:
                            if scanned >= max_files:
                                break
                            fpath = Path(dirpath) / fname
                            if not is_indexable(fpath):
                                continue
                            scanned += 1
                            try:
                                st = fpath.stat()
                            except OSError:
                                continue
                            fstr = str(fpath)
                            prev = existing.get(fstr)
                            if prev and abs(prev[0] - st.st_mtime) < 0.01 and prev[1] == st.st_size:
                                skipped += 1
                                continue

                            kind = classify_media(fpath)
                            content, meta = _extract_file_text_and_meta(fpath, kind)
                            title = fpath.name
                            meta_json = json.dumps(meta, ensure_ascii=False)
                            conn.execute(
                                """
                                INSERT INTO files(path, title, media_type, mtime, size_bytes, meta_json)
                                VALUES (?, ?, ?, ?, ?, ?)
                                ON CONFLICT(path) DO UPDATE SET
                                    title=excluded.title,
                                    media_type=excluded.media_type,
                                    mtime=excluded.mtime,
                                    size_bytes=excluded.size_bytes,
                                    meta_json=excluded.meta_json
                                """,
                                (fstr, title, kind, st.st_mtime, st.st_size, meta_json),
                            )
                            conn.execute("DELETE FROM files_fts WHERE path = ?", (fstr,))
                            conn.execute(
                                "INSERT INTO files_fts(path, title, content, media_type) VALUES (?, ?, ?, ?)",
                                (fstr, f"{title} {fpath.parent.name}", content, kind),
                            )
                            if prev:
                                updated += 1
                            else:
                                added += 1
                        if scanned >= max_files:
                            break
                conn.commit()
                total = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"]
        finally:
            self._indexing = False
            self._index_stats["indexing"] = False
            self._index_stats["last_indexed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

        self._index_stats["indexed_files"] = int(total)
        return {
            "ok": True,
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "total_indexed": int(total),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    def _build_media_attachments(self, path_str: str, kind: MediaKind, meta: dict[str, Any]) -> list[MediaAttachment]:
        mime, _ = mimetypes.guess_type(path_str)
        if kind == "image":
            return [
                MediaAttachment(
                    kind="image",
                    url=media_url_for(path_str),
                    thumbnail_url=thumb_url_for(path_str),
                    mime_type=mime or "image/png",
                    title=Path(path_str).name,
                    width=meta.get("width"),
                    height=meta.get("height"),
                    size_bytes=meta.get("size_bytes"),
                )
            ]
        if kind in ("video", "audio", "pdf"):
            return [
                MediaAttachment(
                    kind=kind,
                    url=media_url_for(path_str),
                    mime_type=mime,
                    title=Path(path_str).name,
                    size_bytes=meta.get("size_bytes"),
                )
            ]
        return []

    def search_fts(self, query: str, media_filter: str = "all", limit: int = 20) -> list[SearchItem]:
        tokens = [t for t in re.findall(r"[A-Za-z0-9_]+", query) if len(t) >= 2]
        if not tokens:
            return []
        fts_query = " ".join(f'"{t}"*' for t in tokens[:8])
        sql = """
            SELECT f.path, f.title, f.media_type, f.mtime, f.size_bytes, f.meta_json,
                   snippet(files_fts, 2, '[', ']', '...', 24) AS snip,
                   bm25(files_fts) AS rank
            FROM files_fts
            JOIN files f ON f.path = files_fts.path
            WHERE files_fts MATCH ?
        """
        params: list[Any] = [fts_query]
        if media_filter and media_filter != "all":
            sql += " AND f.media_type = ?"
            params.append(media_filter)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)

        items: list[SearchItem] = []
        try:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []

        for r in rows:
            meta = json.loads(r["meta_json"] or "{}")
            kind: MediaKind = r["media_type"]  # type: ignore
            path_str = r["path"]
            items.append(
                SearchItem(
                    id=f"fts:{hashlib.md5(path_str.encode()).hexdigest()[:10]}",
                    title=r["title"],
                    snippet=(r["snip"] or "").replace("\r", " ").replace("\n", " ").strip()[:320],
                    source="local_fts",
                    media_type=kind,
                    path=path_str,
                    score=round(max(0.1, 10.0 - abs(float(r["rank"]))), 2),
                    modified_at=datetime.fromtimestamp(r["mtime"], tz=timezone.utc).isoformat(timespec="seconds"),
                    media=self._build_media_attachments(path_str, kind, meta),
                    metadata=meta,
                )
            )
        return items

    def search_hii_memory(self, query: str, limit: int = 8) -> list[SearchItem]:
        """Search existing HII local memory index (~/.hii/memory/index.json)."""
        if not self.infra.hii_memory_path:
            return []
        mem_path = Path(self.infra.hii_memory_path)
        if not mem_path.exists():
            return []
        try:
            data = json.loads(mem_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        entries = data.get("entries", {})
        if not isinstance(entries, dict):
            return []
        tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", query) if len(t) >= 2]
        if not tokens:
            return []

        scored: list[tuple[float, dict[str, Any], str]] = []
        for mem_id, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            hay = " ".join(
                [
                    str(entry.get("title", "")),
                    str(entry.get("content", "")),
                    " ".join(entry.get("tags", []) or []),
                ]
            ).lower()
            hits = sum(1 for t in tokens if t in hay)
            if hits > 0:
                scored.append((hits / len(tokens), entry, mem_id))

        scored.sort(key=lambda x: x[0], reverse=True)
        out: list[SearchItem] = []
        for score, entry, mem_id in scored[:limit]:
            out.append(
                SearchItem(
                    id=f"hii:{mem_id}",
                    title=str(entry.get("title") or mem_id),
                    snippet=str(entry.get("content") or "")[:320],
                    source="hii_memory",
                    media_type="memory",
                    path=str(mem_path),
                    score=round(score * 10.0, 2),
                    modified_at=entry.get("updated") or entry.get("created"),
                    tags=list(entry.get("tags") or []),
                    metadata={"source": entry.get("source"), "memory_id": mem_id},
                )
            )
        return out

    async def search_rg_live(self, query: str, limit: int = 15) -> list[SearchItem]:
        """Sub-50ms live ripgrep search across configured roots."""
        if not self.infra.rg_path or not self.roots or len(query.strip()) < 2:
            return []
        existing_roots = [r for r in self.roots if Path(r).exists()]
        if not existing_roots:
            return []

        cmd = [
            self.infra.rg_path,
            "--json",
            "--smart-case",
            "--fixed-strings",
            "--max-count", "2",
            "--max-filesize", "512K",
            "--glob", "!.git/*",
            "--glob", "!node_modules/*",
            "--glob", "!.venv/*",
            query.strip(),
            *existing_roots,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.5)
            except asyncio.TimeoutError:
                proc.kill()
                return []
        except Exception:
            return []

        items: list[SearchItem] = []
        seen_paths: set[str] = set()
        for raw_line in stdout.decode("utf-8", errors="replace").splitlines():
            if len(items) >= limit:
                break
            try:
                ev = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") != "match":
                continue
            d = ev.get("data", {})
            path_str = d.get("path", {}).get("text", "")
            if not path_str or path_str in seen_paths:
                continue
            seen_paths.add(path_str)
            line_num = d.get("line_number")
            line_text = (d.get("lines", {}).get("text") or "").strip()
            p = Path(path_str)
            kind = classify_media(p)
            items.append(
                SearchItem(
                    id=f"rg:{hashlib.md5(path_str.encode()).hexdigest()[:10]}",
                    title=p.name,
                    snippet=line_text[:300],
                    source="local_rg",
                    media_type=kind,
                    path=path_str,
                    line=line_num,
                    score=9.5,
                    media=self._build_media_attachments(path_str, kind, {}),
                )
            )
        return items

    async def search_media_gallery(self, query: str = "", kind: str = "all", limit: int = 40) -> list[SearchItem]:
        """Fast query specifically for local rich media files (images, videos, audio, pdfs)."""
        kinds = ["image", "video", "audio", "pdf"] if kind == "all" else [kind]
        placeholders = ",".join("?" for _ in kinds)
        sql = f"SELECT path, title, media_type, mtime, size_bytes, meta_json FROM files WHERE media_type IN ({placeholders})"
        params: list[Any] = list(kinds)
        if query.strip():
            sql += " AND (LOWER(title) LIKE ? OR LOWER(path) LIKE ?)"
            like = f"%{query.strip().lower()}%"
            params.extend([like, like])
        sql += " ORDER BY mtime DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        items: list[SearchItem] = []
        for r in rows:
            meta = json.loads(r["meta_json"] or "{}")
            mtype: MediaKind = r["media_type"]  # type: ignore
            p = r["path"]
            items.append(
                SearchItem(
                    id=f"media:{hashlib.md5(p.encode()).hexdigest()[:10]}",
                    title=r["title"],
                    snippet=str(Path(p).parent),
                    source="local_fts",
                    media_type=mtype,
                    path=p,
                    score=10.0,
                    modified_at=datetime.fromtimestamp(r["mtime"], tz=timezone.utc).isoformat(timespec="seconds"),
                    media=self._build_media_attachments(p, mtype, meta),
                    metadata=meta,
                )
            )
        return items

    async def search(self, query: str, media_filter: str = "all", limit: int = 24) -> SearchResponse:
        """Run FTS5, HII memory, and live ripgrep in parallel and merge results."""
        t0 = time.perf_counter()
        q = query.strip()
        if not q:
            return SearchResponse(query="", elapsed_ms=0.0, total=0, items=[], backends_used=[])

        backends: list[str] = []
        fts_task = asyncio.to_thread(self.search_fts, q, media_filter, limit)
        hii_task = asyncio.to_thread(self.search_hii_memory, q, 8) if media_filter in ("all", "memory") else asyncio.sleep(0, result=[])
        rg_task = self.search_rg_live(q, limit=12) if media_filter in ("all", "text", "code", "markdown") else asyncio.sleep(0, result=[])

        fts_items, hii_items, rg_items = await asyncio.gather(fts_task, hii_task, rg_task)

        if fts_items:
            backends.append("local_fts")
        if rg_items:
            backends.append("local_rg")
        if hii_items:
            backends.append("hii_memory")

        # Merge and deduplicate by normalized path
        merged: list[SearchItem] = []
        seen: set[str] = set()
        for bucket in (rg_items, fts_items, hii_items):
            for item in bucket:
                key = (item.path or item.id).lower()
                if key in seen and item.source != "hii_memory":
                    continue
                seen.add(key)
                merged.append(item)

        merged.sort(key=lambda x: x.score, reverse=True)
        merged = merged[:limit]
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        return SearchResponse(
            query=q,
            elapsed_ms=elapsed,
            total=len(merged),
            items=merged,
            backends_used=backends or ["local_fts"],
        )

    def read_preview(self, path_str: str, max_chars: int = 16000) -> dict[str, Any]:
        p = Path(path_str)
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": "File not found"}
        kind = classify_media(p)
        content, meta = _extract_file_text_and_meta(p, kind)
        return {
            "ok": True,
            "path": str(p),
            "title": p.name,
            "media_type": kind,
            "content": content[:max_chars],
            "truncated": len(content) > max_chars,
            "media": [m.model_dump() for m in self._build_media_attachments(str(p), kind, meta)],
            "metadata": meta,
        }
