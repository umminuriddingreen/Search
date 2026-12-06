"""REST, SSE Streaming, and WebSocket API for centralized `search` infrastructure.

Endpoints:
- GET  /v1/search         — Unified normalized search across local, knowledge, and web providers
- GET  /v1/search/stream  — SSE progressive streaming as each provider responds
- WS   /v1/ws/search      — Multiplexed WebSocket search streaming with instant cancellation
- GET  /v1/providers      — Provider health, capabilities, index stats, and cache metrics
- POST /v1/index          — Trigger incremental local FTS5 + rich-media indexing
- POST /v1/cache/clear    — Invalidate query cache
- GET  /v1/media/gallery  — Rich media gallery (images, video, audio, PDFs)
- GET  /v1/media          — Local media streaming with HTTP Range support
- GET  /v1/thumbnail      — Cached WebP image thumbnails
- GET  /v1/file/preview   — Structured file preview & metadata
- POST /v1/browser/*      — Optional deterministic browser extraction & manipulation
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import REPO_ROOT, SHOT_DIR
from .providers.local_fts import generate_thumbnail
from .schema import Refusal
from .sdk import SearchClient


client = SearchClient()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.environ.get("SEARCH_SKIP_AUTO_INDEX") != "1":
        threading.Thread(target=client.local_fts.index_roots_sync, daemon=True).start()
    try:
        yield
    finally:
        await client.close()


app = FastAPI(title="search — Centralized Search Infrastructure", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Refusal)
async def refusal_handler(_request: Request, exc: Refusal):
    return JSONResponse(status_code=400, content=exc.to_dict())


# ── Unified Search (REST + SSE Stream + WebSocket) ────────────────────────────


@app.get("/v1/search")
async def api_search(
    q: str = Query("", description="Search query"),
    scope: str = Query("all", description="all|local|web|knowledge"),
    providers: str = Query("", description="Comma-separated provider names"),
    media: str = Query("all", description="all|text|code|markdown|pdf|image|video|audio|memory"),
    category: str = Query("general", description="general|images|videos|news|science"),
    channel: str = Query("auto", description="auto|web|github|youtube|reddit|bilibili"),
    limit: int = Query(24, ge=1, le=100),
    cache: bool = Query(True),
):
    prov_list = [p.strip() for p in providers.split(",") if p.strip()]
    return await client.search(
        q,
        scope=scope,
        providers=prov_list,
        media_type=media,
        category=category,
        channel=channel,
        limit=limit,
        use_cache=cache,
    )


@app.get("/v1/search/stream")
async def api_search_stream(
    request: Request,
    q: str = Query(""),
    scope: str = Query("all"),
    providers: str = Query(""),
    media: str = Query("all"),
    category: str = Query("general"),
    channel: str = Query("auto"),
    limit: int = Query(24, ge=1, le=100),
    cache: bool = Query(True),
):
    prov_list = [p.strip() for p in providers.split(",") if p.strip()]
    cancel_event = asyncio.Event()

    async def event_gen():
        async for ev in client.stream_search(
            q,
            scope=scope,
            providers=prov_list,
            media_type=media,
            category=category,
            channel=channel,
            limit=limit,
            use_cache=cache,
            cancel_event=cancel_event,
        ):
            if await request.is_disconnected():
                cancel_event.set()
                break
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.websocket("/v1/ws/search")
async def ws_search(websocket: WebSocket):
    """Streaming search over WebSocket with instant cancellation when a new query arrives."""
    await websocket.accept()
    active_cancel: Optional[asyncio.Event] = None
    active_task: Optional[asyncio.Task[Any]] = None
    send_lock = asyncio.Lock()

    async def safe_send(payload: dict[str, Any]) -> None:
        async with send_lock:
            try:
                await websocket.send_json(payload)
            except Exception:
                pass

    try:
        while True:
            msg = await websocket.receive_json()
            action = msg.get("action")
            if action == "ping":
                await safe_send({"type": "pong"})
                continue
            if action == "cancel":
                if active_cancel:
                    active_cancel.set()
                await safe_send({"type": "cancel_ack"})
                continue
            if action == "search":
                if active_cancel:
                    active_cancel.set()
                cancel_ev = asyncio.Event()
                active_cancel = cancel_ev
                req_id = msg.get("id") or ""

                async def _run() -> None:
                    async for ev in client.stream_search(
                        msg.get("query", ""),
                        scope=msg.get("scope", "all"),
                        providers=msg.get("providers") or [],
                        media_type=msg.get("media_type", "all"),
                        category=msg.get("category", "general"),
                        channel=msg.get("channel", "auto"),
                        limit=int(msg.get("limit", 24)),
                        use_cache=bool(msg.get("use_cache", True)),
                        cancel_event=cancel_ev,
                    ):
                        await safe_send({"id": req_id, **ev})

                active_task = asyncio.create_task(_run())
    except WebSocketDisconnect:
        if active_cancel:
            active_cancel.set()
        if active_task and not active_task.done():
            active_task.cancel()


# ── Providers, Indexing, Cache ────────────────────────────────────────────────


@app.get("/v1/providers")
async def api_providers():
    return client.providers_status()


class IndexReq(BaseModel):
    roots: Optional[list[str]] = None
    add_root: Optional[str] = None


@app.post("/v1/index")
async def api_index(req: IndexReq):
    return await client.index_local(roots=req.roots, add_root=req.add_root)


@app.post("/v1/cache/clear")
async def api_cache_clear():
    client.cache.clear()
    return {"ok": True, "cache": client.cache.stats()}


# ── Rich Media & File Preview ─────────────────────────────────────────────────


@app.get("/v1/media/gallery")
async def api_media_gallery(
    q: str = Query(""),
    kind: str = Query("all"),
    limit: int = Query(48, ge=1, le=120),
):
    items = await client.media_gallery(query=q, kind=kind, limit=limit)
    return {"ok": True, "total": len(items), "results": [i.model_dump() for i in items]}


@app.get("/v1/file/preview")
async def api_file_preview(path: str = Query(...)):
    return await client.read_file(path)


@app.get("/v1/media")
async def api_media_stream(request: Request, path: str = Query(...)):
    fpath = Path(path)
    if not fpath.exists() or not fpath.is_file():
        raise HTTPException(status_code=404, detail="Media file not found")
    file_size = fpath.stat().st_size
    mime, _ = mimetypes.guess_type(str(fpath))
    content_type = mime or "application/octet-stream"
    range_header = request.headers.get("range")
    if not range_header:
        return FileResponse(str(fpath), media_type=content_type)
    try:
        byte_range = range_header.strip().lower().replace("bytes=", "")
        start_s, end_s = byte_range.split("-", 1)
        start = int(start_s) if start_s else 0
        end = min(int(end_s) if end_s else start + 1024 * 1024 - 1, file_size - 1)
        if start > end or start >= file_size:
            raise HTTPException(status_code=416, detail="Range not satisfiable")
    except ValueError:
        return FileResponse(str(fpath), media_type=content_type)

    length = end - start + 1

    def _chunks():
        with open(fpath, "rb") as f:
            f.seek(start)
            rem = length
            while rem > 0:
                buf = f.read(min(65536, rem))
                if not buf:
                    break
                rem -= len(buf)
                yield buf

    return StreamingResponse(
        _chunks(),
        status_code=206,
        media_type=content_type,
        headers={"Content-Range": f"bytes {start}-{end}/{file_size}", "Accept-Ranges": "bytes", "Content-Length": str(length)},
    )


@app.get("/v1/thumbnail")
async def api_thumbnail(path: str = Query(...)):
    fpath = Path(path)
    if not fpath.exists() or not fpath.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    thumb = await asyncio.to_thread(generate_thumbnail, fpath)
    if thumb and thumb.exists():
        mime, _ = mimetypes.guess_type(str(thumb))
        return FileResponse(str(thumb), media_type=mime or "image/webp")
    return FileResponse(str(fpath))


@app.get("/v1/shots/{filename}")
async def api_screenshot(filename: str):
    fpath = SHOT_DIR / Path(filename).name
    if not fpath.exists():
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(str(fpath), media_type="image/jpeg")


# ── Optional Browser Extraction & Manipulation ────────────────────────────────


class OpenReq(BaseModel):
    url: str
    page_id: Optional[str] = None


class HandleReq(BaseModel):
    handle: str


class TypeReq(BaseModel):
    handle: str
    text: str
    submit: bool = False


class PointReq(BaseModel):
    page_id: str
    x: float
    y: float


class ScrollReq(BaseModel):
    page_id: str
    delta_y: int = 520


@app.get("/v1/browser/tabs")
async def api_browser_tabs():
    return {"ok": True, "tabs": client.browser.list_tabs()}


@app.post("/v1/browser/open")
async def api_browser_open(req: OpenReq):
    snap = await client.open_page(req.url, page_id=req.page_id)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/v1/browser/read/{page_id}")
async def api_browser_read(page_id: str):
    snap = await client.read_page(page_id)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/v1/browser/click")
async def api_browser_click(req: HandleReq):
    snap = await client.click_handle(req.handle)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/v1/browser/type")
async def api_browser_type(req: TypeReq):
    snap = await client.type_handle(req.handle, req.text, submit=req.submit)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/v1/browser/click_point")
async def api_browser_click_point(req: PointReq):
    snap = await client.browser.click_point(req.page_id, req.x, req.y)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/v1/browser/scroll")
async def api_browser_scroll(req: ScrollReq):
    snap = await client.browser.scroll(req.page_id, req.delta_y)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/v1/browser/back/{page_id}")
async def api_browser_back(page_id: str):
    snap = await client.browser.go_back(page_id)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.delete("/v1/browser/tab/{page_id}")
async def api_browser_close(page_id: str):
    return await client.browser.close_page(page_id)


# ── Lightweight Web UI ────────────────────────────────────────────────────────

WEB_DIR = REPO_ROOT / "web"
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


def main() -> None:
    port = int(os.environ.get("SEARCH_PORT", "8765"))
    uvicorn.run("search.api:app", host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
