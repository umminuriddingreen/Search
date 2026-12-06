/* Lightweight streaming client for centralized `search` infrastructure. */

const state = {
  scope: 'all',
  media: 'all',
  ws: null,
  reqId: 0,
  results: [],
  activePageId: null,
  snapshot: null,
  timer: null,
};

const $ = (id) => document.getElementById(id);

function esc(s) {
  const d = document.createElement('div');
  d.textContent = s == null ? '' : String(s);
  return d.innerHTML;
}

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${proto}//${location.host}/v1/ws/search`);
  state.ws = ws;
  ws.onmessage = (ev) => onStreamEvent(JSON.parse(ev.data));
  ws.onclose = () => setTimeout(connectWS, 1000);
}

function runSearch(qText) {
  const query = (qText ?? $('queryInput').value).trim();
  if (!query) {
    state.results = [];
    $('resultsList').innerHTML = '';
    $('timingBar').innerHTML = '';
    $('resultSummary').textContent = 'Type to search local + web providers in parallel.';
    return;
  }
  state.reqId += 1;
  const id = String(state.reqId);
  state.results = [];
  $('timingBar').innerHTML = '';
  $('cancelBtn').classList.remove('hidden');
  $('latencyBadge').textContent = 'Searching…';

  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({
      action: 'search',
      id,
      query,
      scope: state.scope,
      media_type: state.media,
      channel: $('webChannel').value,
      limit: 30,
    }));
  } else {
    // REST fallback if WS is reconnecting
    fetch(`/v1/search?q=${encodeURIComponent(query)}&scope=${state.scope}&media=${state.media}&channel=${$('webChannel').value}`)
      .then((r) => r.json())
      .then((data) => onStreamEvent({ id, type: 'done', ...data }));
  }
}

function cancelSearch() {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({ action: 'cancel' }));
  }
  $('cancelBtn').classList.add('hidden');
  $('latencyBadge').textContent = 'Cancelled';
}

function onStreamEvent(ev) {
  if (ev.id && ev.id !== String(state.reqId)) return;

  if (ev.type === 'provider_batch') {
    const pill = document.createElement('span');
    pill.className = 'pill pill-ok';
    pill.textContent = `${ev.provider} · ${ev.elapsed_ms}ms (${ev.count})`;
    $('timingBar').appendChild(pill);
    if (ev.results && ev.results.length) {
      state.results = state.results.concat(ev.results);
      renderResults(state.results);
    }
  } else if (ev.type === 'cache_hit') {
    const pill = document.createElement('span');
    pill.className = 'pill pill-accent';
    pill.textContent = `cache hit · ${ev.elapsed_ms}ms`;
    $('timingBar').appendChild(pill);
  } else if (ev.type === 'done') {
    $('cancelBtn').classList.add('hidden');
    state.results = ev.results || [];
    renderResults(state.results);
    $('latencyBadge').textContent = `${ev.elapsed_ms}ms${ev.cached ? ' (cached)' : ''}`;
    $('resultSummary').textContent = `${ev.total} results · ${(ev.providers_used || []).join(', ') || 'none'}`;
  } else if (ev.type === 'cancelled') {
    $('cancelBtn').classList.add('hidden');
  }
}

function renderResults(items) {
  const list = $('resultsList');
  if (!items.length) {
    list.innerHTML = '<div class="hint">No results found.</div>';
    return;
  }
  list.innerHTML = '';
  for (const r of items) {
    const card = document.createElement('div');
    card.className = 'card';
    const m = (r.media || [])[0];
    if (m && (m.thumbnail_url || m.kind === 'image')) {
      const img = document.createElement('img');
      img.className = 'thumb';
      img.loading = 'lazy';
      img.src = m.thumbnail_url || m.url;
      img.onclick = (e) => { e.stopPropagation(); openLightbox(m); };
      card.appendChild(img);
    }

    const body = document.createElement('div');
    body.className = 'card-body';
    body.innerHTML = `
      <div class="card-top">
        <span class="pill pill-accent">${esc(r.provider)}</span>
        <span class="pill pill-muted">${esc(r.media_type)}</span>
        <span class="card-title">${esc(r.title)}</span>
      </div>
      <div class="card-meta">${esc(r.path || r.url || '')}</div>
      <div class="card-snip">${esc(r.snippet || '')}</div>
    `;
    card.appendChild(body);

    if (r.url) {
      const btn = document.createElement('button');
      btn.className = 'btn-small';
      btn.textContent = 'Extract';
      btn.onclick = (e) => { e.stopPropagation(); openInBrowser(r.url); };
      card.appendChild(btn);
    }

    card.onclick = () => {
      if (r.path) inspectFile(r);
      else if (r.url) openInBrowser(r.url);
    };
    list.appendChild(card);
  }
}

async function inspectFile(item) {
  switchPanel('preview');
  const box = $('previewBody');
  box.innerHTML = '<div class="hint">Loading…</div>';
  const res = await fetch(`/v1/file/preview?path=${encodeURIComponent(item.path)}`);
  const d = await res.json();
  if (!d.ok) {
    box.innerHTML = `<div class="hint">${esc(d.error || 'Preview unavailable')}</div>`;
    return;
  }
  let mediaHtml = '';
  const m = (d.media || [])[0];
  if (d.media_type === 'image' && m) mediaHtml = `<img class="media-el" style="object-fit:contain;cursor:zoom-in;" src="${m.url}" onclick="window._lb('${m.url}','image','${esc(d.title)}')" />`;
  else if (d.media_type === 'video' && m) mediaHtml = `<video class="media-el" controls src="${m.url}"></video>`;
  else if (d.media_type === 'audio' && m) mediaHtml = `<audio style="width:100%;margin-top:10px;" controls src="${m.url}"></audio>`;
  else if (d.media_type === 'pdf' && m) mediaHtml = `<iframe class="media-el" style="height:460px;border:none;" src="${m.url}"></iframe>`;

  box.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <div><strong>${esc(d.title)}</strong><div class="card-meta">${esc(d.path)}</div></div>
      <span class="pill pill-accent">${esc(d.media_type)}</span>
    </div>
    ${mediaHtml}
    ${d.content ? `<pre class="code-box">${esc(d.content)}</pre>` : ''}
  `;
}

window._lb = (url, kind, title) => openLightbox({ url, kind, title });

function openLightbox(m) {
  $('lbTitle').textContent = m.title || m.url;
  const b = $('lbBody');
  if (m.kind === 'video') b.innerHTML = `<video controls autoplay src="${m.url}"></video>`;
  else if (m.kind === 'audio') b.innerHTML = `<audio controls autoplay style="width:100%;" src="${m.url}"></audio>`;
  else if (m.kind === 'pdf') b.innerHTML = `<iframe src="${m.url}"></iframe>`;
  else b.innerHTML = `<img src="${m.url}" />`;
  $('lightbox').classList.remove('hidden');
}

function closeLightbox() {
  $('lightbox').classList.add('hidden');
  $('lbBody').innerHTML = '';
}

async function loadGallery() {
  const q = $('gallerySearch').value.trim();
  const kind = $('galleryKind').value;
  const res = await fetch(`/v1/media/gallery?q=${encodeURIComponent(q)}&kind=${kind}&limit=60`);
  const d = await res.json();
  const grid = $('galleryGrid');
  grid.innerHTML = '';
  for (const it of d.results || []) {
    const m = (it.media || [])[0];
    const card = document.createElement('div');
    card.className = 'mcard';
    card.innerHTML = `
      <div class="mcard-thumb">${m && it.media_type === 'image' ? `<img loading="lazy" src="${m.thumbnail_url || m.url}" />` : `<span class="pill pill-accent">${esc(it.media_type.toUpperCase())}</span>`}</div>
      <div class="mcard-name" title="${esc(it.path || '')}">${esc(it.title)}</div>
    `;
    card.onclick = () => (m ? openLightbox(m) : inspectFile(it));
    grid.appendChild(card);
  }
}

async function openInBrowser(url) {
  switchPanel('browser');
  $('brUrl').value = url;
  $('brMeta').textContent = 'Loading…';
  const res = await fetch('/v1/browser/open', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url, page_id: state.activePageId }),
  });
  const d = await res.json();
  if (d.ok && d.snapshot) renderSnapshot(d.snapshot);
}

function renderSnapshot(snap) {
  state.activePageId = snap.page_id;
  state.snapshot = snap;
  $('brUrl').value = snap.url || '';
  $('brMeta').textContent = `${snap.snapshot_id} · ${(snap.elements || []).length} handles · ${snap.elapsed_ms}ms`;
  if (snap.screenshot_url) {
    $('brEmpty').classList.add('hidden');
    $('brViewport').classList.remove('hidden');
    $('brImg').src = snap.screenshot_url + '?t=' + Date.now();
  }
  renderOverlay();
  const list = $('brHandles');
  list.innerHTML = '';
  for (const el of (snap.elements || []).slice(0, 60)) {
    const btn = document.createElement('button');
    btn.className = 'hchip';
    btn.title = `${el.handle} [${el.role}] ${el.name}`;
    btn.textContent = `${el.handle.split('.').pop()} · ${el.name || el.role}`;
    btn.onclick = () => clickHandle(el.handle);
    list.appendChild(btn);
  }
}

function renderOverlay() {
  const ov = $('brOverlay');
  ov.innerHTML = '';
  const snap = state.snapshot;
  if (!snap || !$('brBoxes').checked) return;
  const vw = snap.viewport?.width || 1280;
  const vh = snap.viewport?.height || 800;
  for (const el of (snap.elements || []).slice(0, 50)) {
    if (!el.box) continue;
    const div = document.createElement('div');
    div.className = 'box';
    div.style.left = `${(el.box.x / vw) * 100}%`;
    div.style.top = `${(el.box.y / vh) * 100}%`;
    div.style.width = `${(el.box.width / vw) * 100}%`;
    div.style.height = `${(el.box.height / vh) * 100}%`;
    div.innerHTML = `<span>${esc(el.handle.split('.').pop())}</span>`;
    div.onclick = (e) => { e.stopPropagation(); clickHandle(el.handle); };
    ov.appendChild(div);
  }
}

async function clickHandle(handle) {
  const res = await fetch('/v1/browser/click', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ handle }),
  });
  const d = await res.json();
  if (d.ok && d.snapshot) renderSnapshot(d.snapshot);
}

function switchPanel(name) {
  document.querySelectorAll('.panel-tab').forEach((b) => b.classList.toggle('active', b.dataset.panel === name));
  $('panelPreview').classList.toggle('active', name === 'preview');
  $('panelGallery').classList.toggle('active', name === 'gallery');
  $('panelBrowser').classList.toggle('active', name === 'browser');
  if (name === 'gallery') loadGallery();
}

async function refreshProviders() {
  const res = await fetch('/v1/providers');
  const d = await res.json();
  $('providersJson').textContent = JSON.stringify(d, null, 2);
}

document.addEventListener('DOMContentLoaded', () => {
  connectWS();

  $('scopePills').onclick = (e) => {
    const b = e.target.closest('.scope-btn');
    if (!b) return;
    state.scope = b.dataset.scope;
    document.querySelectorAll('.scope-btn').forEach((x) => x.classList.toggle('active', x === b));
    runSearch();
  };

  $('mediaChips').onclick = (e) => {
    const c = e.target.closest('.chip');
    if (!c) return;
    state.media = c.dataset.media;
    document.querySelectorAll('.chip').forEach((x) => x.classList.toggle('active', x === c));
    runSearch();
  };

  $('queryInput').addEventListener('input', () => {
    clearTimeout(state.timer);
    // Debounced fast local search as you type
    state.timer = setTimeout(() => {
      if (state.scope === 'local' || state.scope === 'knowledge') runSearch();
    }, 60);
  });
  $('queryInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') runSearch();
  });

  $('searchBtn').onclick = () => runSearch();
  $('cancelBtn').onclick = () => cancelSearch();
  $('webChannel').onchange = () => runSearch();

  document.querySelectorAll('.panel-tab').forEach((b) => {
    b.onclick = () => switchPanel(b.dataset.panel);
  });

  $('galleryRefresh').onclick = loadGallery;
  $('galleryKind').onchange = loadGallery;
  $('gallerySearch').oninput = loadGallery;

  $('brGo').onclick = () => openInBrowser($('brUrl').value);
  $('brUrl').addEventListener('keydown', (e) => { if (e.key === 'Enter') openInBrowser($('brUrl').value); });
  $('brBoxes').onchange = renderOverlay;
  $('brBack').onclick = async () => {
    if (!state.activePageId) return;
    const d = await (await fetch(`/v1/browser/back/${state.activePageId}`, { method: 'POST' })).json();
    if (d.ok && d.snapshot) renderSnapshot(d.snapshot);
  };
  $('brReload').onclick = async () => {
    if (!state.activePageId) return;
    const d = await (await fetch(`/v1/browser/read/${state.activePageId}`, { method: 'POST' })).json();
    if (d.ok && d.snapshot) renderSnapshot(d.snapshot);
  };
  $('brImg').onclick = async (e) => {
    if (!state.snapshot) return;
    const r = e.target.getBoundingClientRect();
    const x = Math.round(((e.clientX - r.left) / r.width) * (state.snapshot.viewport?.width || 1280));
    const y = Math.round(((e.clientY - r.top) / r.height) * (state.snapshot.viewport?.height || 800));
    const d = await (await fetch('/v1/browser/click_point', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ page_id: state.activePageId, x, y }),
    })).json();
    if (d.ok && d.snapshot) renderSnapshot(d.snapshot);
  };

  $('indexBtn').onclick = async () => {
    $('indexBtn').textContent = 'Indexing…';
    await fetch('/v1/index', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    $('indexBtn').textContent = 'Index';
  };
  $('providersBtn').onclick = () => { refreshProviders(); $('providersModal').classList.remove('hidden'); };
  $('provClose').onclick = () => $('providersModal').classList.add('hidden');
  $('provBack').onclick = () => $('providersModal').classList.add('hidden');
  $('addRootBtn').onclick = async () => {
    const root = $('newRootInput').value.trim();
    if (!root) return;
    await fetch('/v1/index', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ add_root: root }) });
    $('newRootInput').value = '';
    refreshProviders();
  };
  $('clearCacheBtn').onclick = async () => {
    await fetch('/v1/cache/clear', { method: 'POST' });
    refreshProviders();
  };

  $('lbClose').onclick = closeLightbox;
  $('lbBack').onclick = closeLightbox;

  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      $('queryInput').focus();
      $('queryInput').select();
    } else if (e.key === 'Escape') {
      if (!$('lightbox').classList.contains('hidden')) closeLightbox();
      else if (!$('providersModal').classList.contains('hidden')) $('providersModal').classList.add('hidden');
      else cancelSearch();
    }
  });
});
