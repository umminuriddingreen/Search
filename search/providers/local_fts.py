"""SQLite FTS5 (WAL mode) + Rich Media indexing & full-text search provider."""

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
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from ..config import THUMB_DIR, SearchConfig
from ..schema import (
    MediaAttachment,
    MediaKind,
    Provenance,
    ProviderBatch,
    ProviderHealth,
    ProviderKind,
    SearchQuery,
    SearchResult,
)
from .base import SearchProvider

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
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".mypy_cache", "dist", "build", ".next", ".turbo", "target", ".cache",
}
TEXT_EXTS = {".txt", ".log", ".csv", ".tsv", ".ini", ".cfg", ".toml", ".xml"}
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

MAX_TEXT_BYTES = 512 * 1024
MAX_PDF_BYTES = 8 * 1024 * 1024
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
    return ext in (TEXT_EXTS | MD_EXTS | CODE_EXTS | PDF_EXTS | IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS)


def media_url_for(path: str) -> str:
    return f"/v1/media?path={quote(path, safe='')}"


def thumb_url_for(path: str) -> str:
    return f"/v1/thumbnail?path={quote(path, safe='')}"


def generate_thumbnail(image_path: Path, max_size: int = 420) -> Optional[Path]:
    if not Image or not image_path.exists():
        return None
    if image_path.suffix.lower() == ".svg":
        return image_path
    try:
        st = image_path.stat()
        key = hashlib.sha1(f"{image_path}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()[:16]
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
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


def _extract_file(path: Path, kind: MediaKind) -> tuple[str, dict[str, Any]]:
    meta: dict[str, Any] = {}
    try:
        meta["size_bytes"] = path.stat().st_size
    except OSError:
        return "", meta

    if kind in ("text", "markdown", "code"):
        try:
            with open(path, "rb") as f:
                return f.read(MAX_TEXT_BYTES).decode("utf-8", errors="replace"), meta
        except OSError:
            return "", meta

    if kind == "pdf" and PdfReader is not None:
        if meta["size_bytes"] > MAX_PDF_BYTES:
            return f"pdf {path.stem} {path.parent.name}", meta
        try:
            reader = PdfReader(str(path), strict=False)
            meta["pages"] = len(reader.pages)
            parts = [(p.extract_text() or "") for p in reader.pages[:MAX_PDF_PAGES]]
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


def build_media_attachments(path_str: str, kind: MediaKind, meta: dict[str, Any]) -> list[MediaAttachment]:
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


class LocalFTSProvider(SearchProvider):
    name = "local_fts"
    kind: ProviderKind = "local"
    capabilities = ["full_text", "rich_media", "pdf", "images", "video", "audio", "code", "markdown"]

    def __init__(self, config: SearchConfig, db_path: Optional[Path] = None):
        self.config = config
        self.db_path = db_path or config.db_path
        self.roots: list[str] = list(config.default_roots)
        self._indexing = False
        self._last_indexed_at: Optional[str] = None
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

    def add_root(self, folder: str) -> list[str]:
        p = Path(folder).expanduser().resolve()
        if p.exists() and p.is_dir():
            s = str(p)
            if s not in self.roots:
                self.roots.append(s)
        return self.roots

    def index_roots_sync(self, roots: Optional[list[str]] = None, max_files: int = 4000) -> dict[str, Any]:
        if self._indexing:
            return {"ok": True, "status": "already_indexing"}
        self._indexing = True
        t0 = time.perf_counter()
        target_roots = roots or self.roots
        added = updated = skipped = scanned = 0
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
                            content, meta = _extract_file(fpath, kind)
                            meta_json = json.dumps(meta, ensure_ascii=False)
                            conn.execute(
                                """
                                INSERT INTO files(path, title, media_type, mtime, size_bytes, meta_json)
                                VALUES (?, ?, ?, ?, ?, ?)
                                ON CONFLICT(path) DO UPDATE SET
                                    title=excluded.title, media_type=excluded.media_type,
                                    mtime=excluded.mtime, size_bytes=excluded.size_bytes,
                                    meta_json=excluded.meta_json
                                """,
                                (fstr, fpath.name, kind, st.st_mtime, st.st_size, meta_json),
                            )
                            conn.execute("DELETE FROM files_fts WHERE path = ?", (fstr,))
                            conn.execute(
                                "INSERT INTO files_fts(path, title, content, media_type) VALUES (?, ?, ?, ?)",
                                (fstr, f"{fpath.name} {fpath.parent.name}", content, kind),
                            )
                            if prev:
                                updated += 1
                            else:
                                added += 1
                        if scanned >= max_files:
                            break
                total = int(conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"])
        finally:
            self._indexing = False
            self._last_indexed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        return {
            "ok": True,
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "total_indexed": total,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    def _search_sync(self, query: SearchQuery) -> list[SearchResult]:
        tokens = [t for t in re.findall(r"[A-Za-z0-9_]+", query.query) if len(t) >= 2]
        if not tokens:
            return []
        fts_q = " ".join(f'"{t}"*' for t in tokens[:8])
        sql = """
            SELECT f.path, f.title, f.media_type, f.mtime, f.meta_json,
                   snippet(files_fts, 2, '[', ']', '...', 24) AS snip,
                   bm25(files_fts) AS rank
            FROM files_fts
            JOIN files f ON f.path = files_fts.path
            WHERE files_fts MATCH ?
        """
        params: list[Any] = [fts_q]
        if query.media_type and query.media_type != "all":
            sql += " AND f.media_type = ?"
            params.append(query.media_type)
        sql += " ORDER BY rank LIMIT ?"
        params.append(query.limit)

        try:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out: list[SearchResult] = []
        for r in rows:
            meta = json.loads(r["meta_json"] or "{}")
            kind: MediaKind = r["media_type"]  # type: ignore
            pstr = r["path"]
            out.append(
                SearchResult(
                    id=f"fts:{hashlib.md5(pstr.encode()).hexdigest()[:10]}",
                    title=r["title"],
                    snippet=(r["snip"] or "").replace("\r", " ").replace("\n", " ").strip()[:320],
                    media_type=kind,
                    provider=self.name,
                    backend="sqlite_fts5",
                    path=pstr,
                    score=round(max(0.1, 10.0 - abs(float(r["rank"]))), 2),
                    modified_at=datetime.fromtimestamp(r["mtime"], tz=timezone.utc).isoformat(timespec="seconds"),
                    media=build_media_attachments(pstr, kind, meta),
                    provenance=Provenance(provider=self.name, backend="sqlite_fts5", location=pstr, retrieved_at=now_iso),
                    metadata=meta,
                )
            )
        return out

    async def search(
        self, query: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> ProviderBatch:
        t0 = time.perf_counter()
        if cancel_event and cancel_event.is_set():
            return ProviderBatch(provider=self.name, elapsed_ms=0.0, results=[])
        results = await asyncio.to_thread(self._search_sync, query)
        return ProviderBatch(
            provider=self.name,
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            results=results,
        )

    def media_gallery_sync(self, query: str = "", kind: str = "all", limit: int = 48) -> list[SearchResult]:
        kinds = ["image", "video", "audio", "pdf"] if kind == "all" else [kind]
        placeholders = ",".join("?" for _ in kinds)
        sql = f"SELECT path, title, media_type, mtime, meta_json FROM files WHERE media_type IN ({placeholders})"
        params: list[Any] = list(kinds)
        if query.strip():
            sql += " AND (LOWER(title) LIKE ? OR LOWER(path) LIKE ?)"
            like = f"%{query.strip().lower()}%"
            params.extend([like, like])
        sql += " ORDER BY mtime DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out: list[SearchResult] = []
        for r in rows:
            meta = json.loads(r["meta_json"] or "{}")
            mtype: MediaKind = r["media_type"]  # type: ignore
            pstr = r["path"]
            out.append(
                SearchResult(
                    id=f"media:{hashlib.md5(pstr.encode()).hexdigest()[:10]}",
                    title=r["title"],
                    snippet=str(Path(pstr).parent),
                    media_type=mtype,
                    provider=self.name,
                    backend="sqlite_fts5",
                    path=pstr,
                    score=10.0,
                    modified_at=datetime.fromtimestamp(r["mtime"], tz=timezone.utc).isoformat(timespec="seconds"),
                    media=build_media_attachments(pstr, mtype, meta),
                    provenance=Provenance(provider=self.name, backend="sqlite_fts5", location=pstr, retrieved_at=now_iso),
                    metadata=meta,
                )
            )
        return out

    def read_preview(self, path_str: str, max_chars: int = 16000) -> dict[str, Any]:
        p = Path(path_str)
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": "File not found"}
        kind = classify_media(p)
        content, meta = _extract_file(p, kind)
        return {
            "ok": True,
            "path": str(p),
            "title": p.name,
            "media_type": kind,
            "content": content[:max_chars],
            "truncated": len(content) > max_chars,
            "media": [m.model_dump() for m in build_media_attachments(str(p), kind, meta)],
            "metadata": meta,
        }

    def health(self) -> ProviderHealth:
        with self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"])
            by_type = {
                r["media_type"]: int(r["c"])
                for r in conn.execute("SELECT media_type, COUNT(*) AS c FROM files GROUP BY media_type").fetchall()
            }
        return ProviderHealth(
            name=self.name,
            kind=self.kind,
            available=True,
            capabilities=self.capabilities,
            details={
                "indexed_files": total,
                "by_media_type": by_type,
                "roots": self.roots,
                "indexing": self._indexing,
                "last_indexed_at": self._last_indexed_at,
            },
        )
