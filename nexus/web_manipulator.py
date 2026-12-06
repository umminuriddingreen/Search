"""Deterministic Web Manipulation Engine backed by a persistent warm Playwright browser.

Implements the ArcMod / Search bench-mcp contract learned from C:\\Users\\ummin\\Search\\bench-mcp:
- Persistent warm Chromium browser (lazy-launched once, reused across calls for sub-second interaction)
- Page handles (p1, p2, ...) and snapshot-scoped element handles (p1.s1.e12)
- Stale handle detection: every read_page or navigation invalidates prior element handles -> Refusal("stale_element")
- Password & sensitive field redaction: password/card inputs never return raw values
- Rich media extraction: extracts live images, videos, audio, and captures annotated viewport screenshots
- Direct human interaction lane: click_point(x, y), type_raw, press_key, scroll_point for instant live canvas control
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .config import SHOT_DIR
from .models import ElementHandle, MediaAttachment, PageSnapshot, Refusal

try:
    from playwright.async_api import async_playwright, Browser, BrowserContext, Page, Playwright
except ImportError:
    async_playwright = None  # type: ignore
    Browser = BrowserContext = Page = Playwright = Any  # type: ignore


READ_PAGE_JS = r"""
() => {
  const MAX_ELEMENTS = 140;
  const SENSITIVE_RE = /pass|pwd|secret|token|card|cvv|cvc|ssn/i;
  const INTERACTIVE_SELECTOR = [
    'a[href]',
    'button',
    'input',
    'textarea',
    'select',
    '[role="button"]',
    '[role="link"]',
    '[role="textbox"]',
    '[role="searchbox"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[contenteditable="true"]',
    'summary',
    'video',
    'audio'
  ].join(',');

  const elements = [];
  const nodes = Array.from(document.querySelectorAll(INTERACTIVE_SELECTOR));
  let idx = 0;

  for (const el of nodes) {
    if (elements.length >= MAX_ELEMENTS) break;
    const rect = el.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) continue;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || parseFloat(style.opacity) === 0) continue;

    idx += 1;
    el.setAttribute('data-nexus-id', String(idx));

    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const role = el.getAttribute('role') || (
      tag === 'a' ? 'link' :
      tag === 'button' ? 'button' :
      tag === 'textarea' ? 'textbox' :
      tag === 'select' ? 'combobox' :
      tag === 'input' ? (type === 'submit' || type === 'button' ? 'button' : (type || 'textbox')) :
      tag
    );

    const ariaLabel = el.getAttribute('aria-label') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const titleAttr = el.getAttribute('title') || '';
    const textContent = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    const name = (ariaLabel || textContent || placeholder || titleAttr || el.getAttribute('name') || tag).slice(0, 120);

    const isSensitive =
      type === 'password' ||
      SENSITIVE_RE.test(el.getAttribute('name') || '') ||
      SENSITIVE_RE.test(el.getAttribute('autocomplete') || '');

    let value = null;
    if ('value' in el && typeof el.value === 'string' && el.value.length > 0) {
      value = isSensitive ? '••••••••' : el.value.slice(0, 160);
    }

    elements.push({
      idx,
      role,
      name,
      tag,
      value,
      href: el.getAttribute('href') ? el.href : null,
      src: el.getAttribute('src') ? el.src : null,
      redacted: isSensitive,
      box: {
        x: Math.round(rect.x),
        y: Math.round(rect.y),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      }
    });
  }

  // Extract rich media (images, videos, audio)
  const media = [];
  const seenSrc = new Set();

  for (const img of Array.from(document.querySelectorAll('img')).slice(0, 40)) {
    const src = img.currentSrc || img.src;
    if (!src || !src.startsWith('http') || seenSrc.has(src)) continue;
    const r = img.getBoundingClientRect();
    if (r.width < 48 || r.height < 48) continue;
    seenSrc.add(src);
    media.push({
      kind: 'image',
      url: src,
      thumbnail_url: src,
      title: (img.alt || document.title || 'Image').slice(0, 120),
      width: Math.round(img.naturalWidth || r.width),
      height: Math.round(img.naturalHeight || r.height)
    });
    if (media.length >= 16) break;
  }

  for (const vid of Array.from(document.querySelectorAll('video, iframe')).slice(0, 12)) {
    const src = vid.currentSrc || vid.src || (vid.querySelector('source') && vid.querySelector('source').src);
    if (!src || !src.startsWith('http') || seenSrc.has(src)) continue;
    if (vid.tagName.toLowerCase() === 'iframe' && !/youtube|youtu\.be|vimeo|bilibili|player/i.test(src)) continue;
    seenSrc.add(src);
    media.push({
      kind: 'video',
      url: src,
      title: (vid.getAttribute('title') || document.title || 'Video').slice(0, 120)
    });
  }

  for (const aud of Array.from(document.querySelectorAll('audio')).slice(0, 6)) {
    const src = aud.currentSrc || aud.src || (aud.querySelector('source') && aud.querySelector('source').src);
    if (!src || !src.startsWith('http') || seenSrc.has(src)) continue;
    seenSrc.add(src);
    media.push({ kind: 'audio', url: src, title: document.title || 'Audio' });
  }

  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').trim().slice(0, 12000);
  return {
    url: location.href,
    title: document.title || location.href,
    text,
    elements,
    media,
    viewport: { width: window.innerWidth, height: window.innerHeight }
  };
}
"""


@dataclass
class ManagedPage:
    page_id: str
    page: Any
    snapshot_seq: int = 0
    active_handles: dict[str, int] = field(default_factory=dict)  # handle -> data-nexus-id
    last_snapshot: Optional[PageSnapshot] = None


class WebManipulator:
    """Warm Playwright browser controller with deterministic snapshot handles."""

    def __init__(self, headless: bool = True):
        self.headless = headless
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._pages: dict[str, ManagedPage] = {}
        self._page_seq = 0
        self._lock = asyncio.Lock()

    async def _ensure_browser(self) -> None:
        if self._browser is not None and self._context is not None:
            return
        if async_playwright is None:
            raise Refusal(
                "playwright_missing",
                "Playwright is not installed in this Python environment.",
                "Install playwright and run `playwright install chromium`.",
            )
        async with self._lock:
            if self._browser is not None:
                return
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=self.headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                ],
            )
            self._context = await self._browser.new_context(
                viewport={"width": 1280, "height": 800},
                device_scale_factor=1,
            )

    async def close(self) -> None:
        async with self._lock:
            try:
                if self._context:
                    await self._context.close()
                if self._browser:
                    await self._browser.close()
                if self._pw:
                    await self._pw.stop()
            finally:
                self._context = None
                self._browser = None
                self._pw = None
                self._pages.clear()

    def list_tabs(self) -> list[dict[str, Any]]:
        out = []
        for pid, mp in self._pages.items():
            snap = mp.last_snapshot
            out.append(
                {
                    "page_id": pid,
                    "url": mp.page.url if mp.page else "",
                    "title": snap.title if snap else "",
                    "snapshot_id": snap.snapshot_id if snap else None,
                    "screenshot_url": snap.screenshot_url if snap else None,
                }
            )
        return out

    def _get_page(self, page_id: str) -> ManagedPage:
        mp = self._pages.get(page_id)
        if not mp:
            raise Refusal("stale_page", f"Page '{page_id}' does not exist or was closed.", "Call open_page or list_tabs.")
        return mp

    def _resolve_handle(self, handle: str) -> tuple[ManagedPage, int]:
        parts = handle.split(".")
        if len(parts) != 3:
            raise Refusal("bad_handle", f"Invalid element handle '{handle}'.", "Use handles from read_page (e.g. p1.s1.e4).")
        page_id = parts[0]
        mp = self._get_page(page_id)
        if handle not in mp.active_handles:
            raise Refusal(
                "stale_element",
                f"Element handle '{handle}' is stale (current snapshot is {page_id}.s{mp.snapshot_seq}).",
                "Call read_page to get fresh handles.",
            )
        return mp, mp.active_handles[handle]

    async def _capture_screenshot(self, page: Any, page_id: str) -> str:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        fname = f"{page_id}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.jpg"
        fpath = SHOT_DIR / fname
        await page.screenshot(path=str(fpath), type="jpeg", quality=78, full_page=False)
        # Keep screenshot directory tidy (max 40 recent shots)
        try:
            shots = sorted(SHOT_DIR.glob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in shots[40:]:
                old.unlink(missing_ok=True)
        except OSError:
            pass
        return f"/api/shots/{fname}"

    async def open_page(self, url: str, page_id: Optional[str] = None) -> PageSnapshot:
        """Open a URL in a new or existing managed page and return a fresh PageSnapshot."""
        await self._ensure_browser()
        norm_url = url.strip()
        if not norm_url.startswith(("http://", "https://", "about:", "data:")):
            if norm_url.startswith(("localhost", "127.0.0.1")):
                norm_url = "http://" + norm_url
            else:
                norm_url = "https://" + norm_url

        if page_id and page_id in self._pages:
            mp = self._pages[page_id]
        else:
            self._page_seq += 1
            pid = f"p{self._page_seq}"
            page = await self._context.new_page()
            mp = ManagedPage(page_id=pid, page=page)
            self._pages[pid] = mp

        try:
            await mp.page.goto(norm_url, wait_until="domcontentloaded", timeout=15000)
            await asyncio.sleep(0.25)
        except Exception as exc:
            raise Refusal("navigation_failed", f"Failed to open {norm_url}: {exc}", "Check the URL or try again.") from None

        return await self.read_page(mp.page_id, take_screenshot=True)

    async def read_page(self, page_id: str, take_screenshot: bool = True) -> PageSnapshot:
        """Capture an accessible element snapshot (invalidating prior handles) + rich media + screenshot."""
        t0 = time.perf_counter()
        mp = self._get_page(page_id)
        raw = await mp.page.evaluate(READ_PAGE_JS)

        mp.snapshot_seq += 1
        snap_id = f"{mp.page_id}.s{mp.snapshot_seq}"
        mp.active_handles.clear()

        elements: list[ElementHandle] = []
        for el in raw.get("elements", []):
            h = f"{snap_id}.e{el['idx']}"
            mp.active_handles[h] = int(el["idx"])
            elements.append(
                ElementHandle(
                    handle=h,
                    role=el["role"],
                    name=el["name"],
                    tag=el["tag"],
                    value=el.get("value"),
                    href=el.get("href"),
                    src=el.get("src"),
                    redacted=bool(el.get("redacted")),
                    box=el.get("box"),
                )
            )

        media = [MediaAttachment(**m) for m in raw.get("media", [])]
        shot_url = await self._capture_screenshot(mp.page, mp.page_id) if take_screenshot else None

        snap = PageSnapshot(
            page_id=mp.page_id,
            snapshot_id=snap_id,
            url=raw.get("url", mp.page.url),
            title=raw.get("title", ""),
            text_excerpt=raw.get("text", ""),
            elements=elements,
            media=media,
            screenshot_url=shot_url,
            viewport=raw.get("viewport") or {"width": 1280, "height": 800},
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
        )
        mp.last_snapshot = snap
        return snap

    async def click_handle(self, handle: str) -> PageSnapshot:
        """Click an element by its deterministic snapshot handle."""
        mp, idx = self._resolve_handle(handle)
        locator = mp.page.locator(f'[data-nexus-id="{idx}"]').first
        try:
            await locator.click(timeout=6000)
            await asyncio.sleep(0.35)
        except Exception as exc:
            raise Refusal("click_failed", f"Could not click {handle}: {exc}", "Call read_page to refresh element state.") from None
        return await self.read_page(mp.page_id, take_screenshot=True)

    async def type_handle(self, handle: str, text: str, submit: bool = False) -> PageSnapshot:
        """Type text into an element handle and optionally press Enter."""
        mp, idx = self._resolve_handle(handle)
        locator = mp.page.locator(f'[data-nexus-id="{idx}"]').first
        try:
            await locator.click(timeout=4000)
            await locator.fill(text, timeout=5000)
            if submit:
                await mp.page.keyboard.press("Enter")
                await asyncio.sleep(0.6)
            else:
                await asyncio.sleep(0.15)
        except Exception as exc:
            raise Refusal("type_failed", f"Could not type into {handle}: {exc}", "Call read_page and verify the field is editable.") from None
        return await self.read_page(mp.page_id, take_screenshot=True)

    async def click_point(self, page_id: str, x: float, y: float) -> PageSnapshot:
        """Direct human-lane viewport click at (x, y) coordinates."""
        mp = self._get_page(page_id)
        await mp.page.mouse.click(x, y)
        await asyncio.sleep(0.3)
        return await self.read_page(mp.page_id, take_screenshot=True)

    async def scroll(self, page_id: str, delta_y: int = 520) -> PageSnapshot:
        mp = self._get_page(page_id)
        await mp.page.mouse.wheel(0, delta_y)
        await asyncio.sleep(0.2)
        return await self.read_page(mp.page_id, take_screenshot=True)

    async def press_key(self, page_id: str, key: str) -> PageSnapshot:
        mp = self._get_page(page_id)
        await mp.page.keyboard.press(key)
        await asyncio.sleep(0.25)
        return await self.read_page(mp.page_id, take_screenshot=True)

    async def type_raw(self, page_id: str, text: str, submit: bool = False) -> PageSnapshot:
        mp = self._get_page(page_id)
        await mp.page.keyboard.type(text, delay=10)
        if submit:
            await mp.page.keyboard.press("Enter")
            await asyncio.sleep(0.45)
        return await self.read_page(mp.page_id, take_screenshot=True)

    async def go_back(self, page_id: str) -> PageSnapshot:
        mp = self._get_page(page_id)
        await mp.page.go_back(wait_until="domcontentloaded", timeout=8000)
        await asyncio.sleep(0.2)
        return await self.read_page(mp.page_id, take_screenshot=True)

    async def close_page(self, page_id: str) -> dict[str, Any]:
        mp = self._get_page(page_id)
        await mp.page.close()
        del self._pages[page_id]
        return {"ok": True, "closed": page_id}
