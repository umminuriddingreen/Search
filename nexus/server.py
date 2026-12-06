"""FastAPI + WebSocket Dual-Lane Server for Nexus Agent Search Platform.

- Human Fast Lane: sub-50ms local search, rich media streaming (with HTTP Range), instant browser controls
- Agent Streaming Lane: /ws/agent WebSocket with token streaming, live tool telemetry, and instant barge-in cancel
"""

from __future__ import annotations

import asyncio
import mimetypes
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent import AgentOrchestrator
from .config import PROJECT_ROOT, SHOT_DIR, discover_local_infra
from .inference import InferenceEngine
from .local_retrieval import LocalRetrievalEngine, generate_thumbnail
from .models import Refusal
from .web_manipulator import WebManipulator
from .web_search import WebSearchEngine


infra = discover_local_infra()
local_engine = LocalRetrievalEngine(infra)
web_search = WebSearchEngine(infra)
web_manip = WebManipulator(headless=True)
inference = InferenceEngine(infra)
agent = AgentOrchestrator(local_engine, web_search, web_manip, inference)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Kick off non-blocking daemon FTS5 indexing on startup so startup & shutdown are instant
    if os.environ.get("NEXUS_SKIP_AUTO_INDEX") != "1":
        import threading
        threading.Thread(target=local_engine.index_roots_sync, daemon=True).start()
    try:
        yield
    finally:
        await web_manip.close()
        await web_search.close()
        await inference.close()


app = FastAPI(title="Nexus Agent Search Platform", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Refusal)
async def refusal_handler(_request: Request, exc: Refusal):
    return JSONResponse(status_code=400, content=exc.to_dict())


# ── System & Infra Status ─────────────────────────────────────────────────────


@app.get("/api/infra")
async def get_infra_status():
    llm = await inference.detect_llm(force_refresh=True)
    return {
        "ok": True,
        "local_index": local_engine.status(),
        "infra": {
            "rg": bool(infra.rg_path),
            "fd": bool(infra.fd_path),
            "ffmpeg": bool(infra.ffmpeg_path),
            "agent_reach": bool(infra.agent_reach_path),
            "llama_server": bool(infra.llama_server_path),
            "hii_memory": bool(infra.hii_memory_path),
            "searxng_url": infra.searxng_url,
        },
        "llm": {
            "provider": llm.provider,
            "model": llm.model,
            "base_url": llm.base_url,
        },
        "browser_tabs": web_manip.list_tabs(),
    }


class IndexRequest(BaseModel):
    roots: Optional[list[str]] = None
    add_root: Optional[str] = None


@app.post("/api/index")
async def trigger_index(req: IndexRequest):
    if req.add_root:
        local_engine.add_root(req.add_root)
    result = await asyncio.to_thread(local_engine.index_roots_sync, req.roots)
    return result


# ── Human Fast Lane: Local & Web Search ───────────────────────────────────────


@app.get("/api/search/local")
async def api_search_local(
    q: str = Query("", description="Search query"),
    media: str = Query("all", description="Filter: all|text|code|markdown|pdf|image|video|audio|memory"),
    limit: int = Query(24, ge=1, le=100),
):
    return await local_engine.search(q, media_filter=media, limit=limit)


@app.get("/api/search/web")
async def api_search_web(
    q: str = Query("", description="Search query"),
    category: str = Query("general", description="general|images|videos|news|science"),
    channel: str = Query("auto", description="auto|web|github|youtube|bilibili|reddit"),
    limit: int = Query(12, ge=1, le=40),
):
    return await web_search.search(q, category=category, channel=channel, limit=limit)


@app.get("/api/media/gallery")
async def api_media_gallery(
    q: str = Query(""),
    kind: str = Query("all"),
    limit: int = Query(48, ge=1, le=120),
):
    items = await local_engine.search_media_gallery(query=q, kind=kind, limit=limit)
    return {"ok": True, "total": len(items), "items": [i.model_dump() for i in items]}


@app.get("/api/file/preview")
async def api_file_preview(path: str = Query(...)):
    return await asyncio.to_thread(local_engine.read_preview, path)


# ── Rich Media Streaming (HTTP Range Support for Video/Audio/PDF/Images) ──────


@app.get("/api/media")
async def stream_local_media(request: Request, path: str = Query(...)):
    fpath = Path(path)
    if not fpath.exists() or not fpath.is_file():
        raise HTTPException(status_code=404, detail="Media file not found")

    file_size = fpath.stat().st_size
    mime, _ = mimetypes.guess_type(str(fpath))
    content_type = mime or "application/octet-stream"
    range_header = request.headers.get("range")

    if not range_header:
        return FileResponse(str(fpath), media_type=content_type)

    # Parse Range: bytes=start-end for smooth video/audio seeking
    try:
        byte_range = range_header.strip().lower().replace("bytes=", "")
        start_str, end_str = byte_range.split("-", 1)
        start = int(start_str) if start_str else 0
        end = int(end_str) if end_str else min(start + 1024 * 1024 - 1, file_size - 1)
        end = min(end, file_size - 1)
        if start > end or start >= file_size:
            raise HTTPException(status_code=416, detail="Range not satisfiable")
    except ValueError:
        return FileResponse(str(fpath), media_type=content_type)

    chunk_len = end - start + 1

    def _iter_file():
        with open(fpath, "rb") as f:
            f.seek(start)
            remaining = chunk_len
            while remaining > 0:
                data = f.read(min(65536, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(chunk_len),
    }
    return StreamingResponse(_iter_file(), status_code=206, media_type=content_type, headers=headers)


@app.get("/api/thumbnail")
async def get_thumbnail(path: str = Query(...)):
    fpath = Path(path)
    if not fpath.exists() or not fpath.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    thumb = await asyncio.to_thread(generate_thumbnail, fpath)
    if thumb and thumb.exists():
        mime, _ = mimetypes.guess_type(str(thumb))
        return FileResponse(str(thumb), media_type=mime or "image/webp")
    return FileResponse(str(fpath))


@app.get("/api/shots/{filename}")
async def get_screenshot(filename: str):
    safe = Path(filename).name
    fpath = SHOT_DIR / safe
    if not fpath.exists():
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(str(fpath), media_type="image/jpeg")


# ── Deterministic Web Manipulation Endpoints ──────────────────────────────────


class OpenPageReq(BaseModel):
    url: str
    page_id: Optional[str] = None


class HandleClickReq(BaseModel):
    handle: str


class HandleTypeReq(BaseModel):
    handle: str
    text: str
    submit: bool = False


class PointClickReq(BaseModel):
    page_id: str
    x: float
    y: float


class ScrollReq(BaseModel):
    page_id: str
    delta_y: int = 520


class KeyReq(BaseModel):
    page_id: str
    key: str


class TypeRawReq(BaseModel):
    page_id: str
    text: str
    submit: bool = False


@app.get("/api/browser/tabs")
async def api_browser_tabs():
    return {"ok": True, "tabs": web_manip.list_tabs()}


@app.post("/api/browser/open")
async def api_browser_open(req: OpenPageReq):
    snap = await web_manip.open_page(req.url, page_id=req.page_id)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/read/{page_id}")
async def api_browser_read(page_id: str):
    snap = await web_manip.read_page(page_id, take_screenshot=True)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/click")
async def api_browser_click(req: HandleClickReq):
    snap = await web_manip.click_handle(req.handle)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/type")
async def api_browser_type(req: HandleTypeReq):
    snap = await web_manip.type_handle(req.handle, req.text, submit=req.submit)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/click_point")
async def api_browser_click_point(req: PointClickReq):
    snap = await web_manip.click_point(req.page_id, req.x, req.y)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/scroll")
async def api_browser_scroll(req: ScrollReq):
    snap = await web_manip.scroll(req.page_id, req.delta_y)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/key")
async def api_browser_key(req: KeyReq):
    snap = await web_manip.press_key(req.page_id, req.key)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/type_raw")
async def api_browser_type_raw(req: TypeRawReq):
    snap = await web_manip.type_raw(req.page_id, req.text, submit=req.submit)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.post("/api/browser/back/{page_id}")
async def api_browser_back(page_id: str):
    snap = await web_manip.go_back(page_id)
    return {"ok": True, "snapshot": snap.model_dump()}


@app.delete("/api/browser/tab/{page_id}")
async def api_browser_close(page_id: str):
    return await web_manip.close_page(page_id)


# ── Agent Streaming Lane (WebSocket with Instant Barge-In) ────────────────────


@app.websocket("/ws/agent")
async def ws_agent(websocket: WebSocket):
    await websocket.accept()
    current_task: Optional[asyncio.Task[Any]] = None
    session_id = "default"
    send_lock = asyncio.Lock()

    async def safe_emit(payload: dict[str, Any]) -> None:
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
                await safe_emit({"type": "pong"})
                continue

            if action == "cancel":
                sid = msg.get("session_id") or session_id
                agent.cancel_session(sid)
                await safe_emit({"type": "cancel_ack", "session_id": sid})
                continue

            if action == "run":
                session_id = msg.get("session_id") or "default"
                prompt = (msg.get("prompt") or "").strip()
                if not prompt:
                    continue
                # Cancel any running task immediately so the new prompt starts without delay
                agent.cancel_session(session_id)
                current_task = asyncio.create_task(
                    agent.run(
                        prompt=prompt,
                        emit=safe_emit,
                        session_id=session_id,
                        mode=msg.get("mode", "auto"),
                        active_page_id=msg.get("active_page_id"),
                        llm_base_url=msg.get("llm_base_url") or None,
                        llm_model=msg.get("llm_model") or None,
                        llm_api_key=msg.get("llm_api_key") or None,
                    )
                )
    except WebSocketDisconnect:
        agent.cancel_session(session_id)
        if current_task and not current_task.done():
            current_task.cancel()


# ── Static Frontend UI ────────────────────────────────────────────────────────

WEB_DIR = PROJECT_ROOT / "web"
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


def main() -> None:
    port = int(os.environ.get("NEXUS_PORT", "8765"))
    uvicorn.run("nexus.server:app", host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
