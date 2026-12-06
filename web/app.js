/* Nexus Agent Search Platform — Dual-Lane Low-Latency Client
 * - Human Fast Lane: 60ms debounced local search, instant media preview, direct browser clicks
 * - Agent Streaming Lane: persistent WebSocket with live tool telemetry + instant Esc barge-in
 */

const state = {
  mode: 'auto',
  mediaFilter: 'all',
  resultTab: 'local',
  localItems: [],
  webItems: [],
  activePageId: null,
  activeSnapshot: null,
  selectedHandle: null,
  agentRunning: false,
  agentBuffer: '',
  ws: null,
  searchTimer: null,
  sessionId: 'ui-' + Math.random().toString(36).slice(2, 8),
};

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  const d = document.createElement('div');
  d.textContent = s == null ? '' : String(s);
  return d.innerHTML;
}

function renderMarkdownLite(md) {
  let html = escapeHtml(md);
  html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');
  html = html.replace(/`([^`]+)`/g, '<code>$1</code>');
  html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return html;
}

// ── WebSocket Agent Streaming Lane ───────────────────────────────────────────

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${proto}//${location.host}/ws/agent`);
  state.ws = ws;

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    handleAgentEvent(msg);
  };
  ws.onclose = () => {
    setTimeout(connectWS, 1200);
  };
}

function setAgentRunning(running) {
  state.agentRunning = running;
  $('stopBtn').classList.toggle('hidden', !running);
  $('agentPulse').className = running ? 'pulse live' : 'pulse idle';
}

function cancelAgent() {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({ action: 'cancel', session_id: state.sessionId }));
  }
  setAgentRunning(false);
}

function runAgent(promptText) {
  const prompt = (promptText ?? $('omnibox').value).trim();
  if (!prompt) return;

  if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
    $('agentOutput').textContent = 'Reconnecting to agent stream…';
    return;
  }

  state.agentBuffer = '';
  $('agentOutput').innerHTML = '';
  $('toolTraceBar').innerHTML = '';
  $('agentMediaStrip').innerHTML = '';
  $('agentMediaStrip').classList.add('hidden');
  setAgentRunning(true);

  state.ws.send(JSON.stringify({
    action: 'run',
    session_id: state.sessionId,
    prompt,
    mode: state.mode,
    active_page_id: state.activePageId,
    llm_base_url: localStorage.getItem('nexus_llm_base_url') || '',
    llm_model: localStorage.getItem('nexus_llm_model') || '',
    llm_api_key: localStorage.getItem('nexus_llm_api_key') || '',
  }));
}

function handleAgentEvent(ev) {
  if (ev.type === 'agent_start') {
    setAgentRunning(true);
  } else if (ev.type === 'tool_start') {
    const pill = document.createElement('span');
    pill.className = 'pill pill-accent';
    pill.id = `trace-${ev.tool}`;
    pill.textContent = `${ev.tool}…`;
    $('toolTraceBar').appendChild(pill);
  } else if (ev.type === 'tool_result') {
    const pill = $(`trace-${ev.tool}`);
    if (pill) {
      pill.className = 'pill pill-ok';
      pill.textContent = `${ev.tool} · ${ev.elapsed_ms}ms`;
    }
    if (ev.tool === 'local_search' && ev.items) {
      state.localItems = ev.items;
      $('localCount').textContent = ev.count ?? ev.items.length;
      if (state.resultTab === 'local') renderResults();
    }
    if (ev.tool === 'web_search' && ev.items) {
      state.webItems = ev.items;
      $('webCount').textContent = ev.count ?? ev.items.length;
      if (state.resultTab === 'web' || state.localItems.length === 0) {
        switchResultTab('web');
      }
    }
    if (ev.snapshot) {
      renderBrowserSnapshot(ev.snapshot);
      switchStage('browser');
    }
  } else if (ev.type === 'tool_error') {
    const pill = $(`trace-${ev.tool}`);
    if (pill) {
      pill.className = 'pill pill-muted';
      pill.textContent = `${ev.tool} ⚠`;
    }
  } else if (ev.type === 'inference_start') {
    $('agentModelBadge').textContent = `${ev.model}`;
  } else if (ev.type === 'token') {
    state.agentBuffer += ev.text;
    $('agentOutput').innerHTML = renderMarkdownLite(state.agentBuffer);
    $('agentOutput').scrollTop = $('agentOutput').scrollHeight;
  } else if (ev.type === 'done') {
    setAgentRunning(false);
    $('latencyBadge').textContent = `Agent ${ev.elapsed_ms}ms`;
    if (ev.media && ev.media.length) {
      const strip = $('agentMediaStrip');
      strip.innerHTML = '';
      ev.media.forEach((m) => {
        if (m.kind === 'image') {
          const img = document.createElement('img');
          img.src = m.thumbnail_url || m.url;
          img.title = m.title || '';
          img.onclick = () => openLightbox(m);
          strip.appendChild(img);
        }
      });
      if (strip.children.length) strip.classList.remove('hidden');
    }
  } else if (ev.type === 'cancelled') {
    setAgentRunning(false);
    $('agentOutput').innerHTML += '\n<em>[Interrupted]</em>';
  }
}

// ── Human Fast Lane: Instant Local & Web Search ──────────────────────────────

async function runInstantLocalSearch(query) {
  const q = query.trim();
  if (!q) {
    state.localItems = [];
    $('localCount').textContent = '0';
    if (state.resultTab === 'local') renderResults();
    return;
  }
  const url = `/api/search/local?q=${encodeURIComponent(q)}&media=${encodeURIComponent(state.mediaFilter)}&limit=24`;
  const res = await fetch(url);
  if (!res.ok) return;
  const data = await res.json();
  state.localItems = data.items || [];
  $('localCount').textContent = data.total ?? state.localItems.length;
  $('latencyBadge').textContent = `Local ${data.elapsed_ms}ms`;
  if (state.resultTab === 'local') renderResults();
}

async function runWebSearch(query) {
  const q = (query ?? $('omnibox').value).trim();
  if (!q) return;
  const channel = $('webChannelSelect').value;
  $('latencyBadge').textContent = 'Web searching…';
  const res = await fetch(`/api/search/web?q=${encodeURIComponent(q)}&channel=${encodeURIComponent(channel)}&limit=14`);
  if (!res.ok) return;
  const data = await res.json();
  state.webItems = data.items || [];
  $('webCount').textContent = data.total ?? state.webItems.length;
  $('latencyBadge').textContent = `Web ${data.elapsed_ms}ms`;
  switchResultTab('web');
}

function switchResultTab(tab) {
  state.resultTab = tab;
  document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.resultTab === tab));
  $('webChannelWrap').classList.toggle('hidden', tab !== 'web');
  renderResults();
}

function renderResults() {
  const items = state.resultTab === 'local' ? state.localItems : state.webItems;
  const list = $('resultsList');
  if (!items.length) {
    list.innerHTML = `<div class="empty-hint" style="padding:12px;">No ${state.resultTab} results yet. Type in the search bar above.</div>`;
    return;
  }
  list.innerHTML = '';
  for (const item of items) {
    const card = document.createElement('div');
    card.className = 'result-card';

    const firstMedia = (item.media || [])[0];
    if (firstMedia && (firstMedia.thumbnail_url || firstMedia.kind === 'image')) {
      const img = document.createElement('img');
      img.className = 'result-thumb';
      img.loading = 'lazy';
      img.src = firstMedia.thumbnail_url || firstMedia.url;
      img.onclick = (e) => { e.stopPropagation(); openLightbox(firstMedia); };
      card.appendChild(img);
    }

    const body = document.createElement('div');
    body.className = 'result-body';
    body.innerHTML = `
      <div class="result-top">
        <span class="pill pill-muted">${escapeHtml(item.media_type)}</span>
        <span class="result-title">${escapeHtml(item.title)}</span>
      </div>
      <div class="result-meta">${escapeHtml(item.source)} · ${escapeHtml(item.path || item.url || '')}</div>
      <div class="result-snip">${escapeHtml(item.snippet || '')}</div>
    `;
    card.appendChild(body);

    const actions = document.createElement('div');
    actions.className = 'result-actions';
    if (item.url) {
      const openBtn = document.createElement('button');
      openBtn.className = 'btn-small';
      openBtn.textContent = 'Drive';
      openBtn.title = 'Open in Live Browser';
      openBtn.onclick = (e) => { e.stopPropagation(); openInBrowser(item.url); };
      actions.appendChild(openBtn);
    }
    card.appendChild(actions);

    card.onclick = () => {
      if (item.path) {
        inspectLocalFile(item);
      } else if (item.url) {
        openInBrowser(item.url);
      }
    };
    list.appendChild(card);
  }
}

// ── File & Rich Media Inspector + Lightbox ───────────────────────────────────

async function inspectLocalFile(item) {
  switchStage('preview');
  const box = $('previewContainer');
  box.innerHTML = '<div class="empty-hint">Loading preview…</div>';
  const res = await fetch(`/api/file/preview?path=${encodeURIComponent(item.path)}`);
  const data = await res.json();
  if (!data.ok) {
    box.innerHTML = `<div class="empty-hint">${escapeHtml(data.error || 'Could not load file')}</div>`;
    return;
  }

  let mediaHtml = '';
  const m = (data.media || [])[0];
  if (data.media_type === 'image' && m) {
    mediaHtml = `<img class="preview-media-player" src="${m.url}" style="object-fit:contain;cursor:zoom-in;" onclick="window._openUrlLightbox('${m.url}','image','${escapeHtml(data.title)}')" />`;
  } else if (data.media_type === 'video' && m) {
    mediaHtml = `<video class="preview-media-player" controls autoplay src="${m.url}"></video>`;
  } else if (data.media_type === 'audio' && m) {
    mediaHtml = `<audio style="width:100%;margin-top:12px;" controls src="${m.url}"></audio>`;
  } else if (data.media_type === 'pdf' && m) {
    mediaHtml = `<iframe class="preview-media-player" style="height:480px;border:none;" src="${m.url}"></iframe>`;
  }

  box.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
      <div>
        <strong>${escapeHtml(data.title)}</strong>
        <div class="result-meta">${escapeHtml(data.path)}</div>
      </div>
      <span class="pill pill-accent">${escapeHtml(data.media_type)}</span>
    </div>
    ${mediaHtml}
    ${data.content ? `<pre class="preview-code">${escapeHtml(data.content)}</pre>` : ''}
  `;
}

window._openUrlLightbox = (url, kind, title) => openLightbox({ url, kind, title });

function openLightbox(media) {
  $('lightboxTitle').textContent = media.title || media.url;
  const body = $('lightboxBody');
  if (media.kind === 'video') {
    body.innerHTML = `<video controls autoplay src="${media.url}"></video>`;
  } else if (media.kind === 'audio') {
    body.innerHTML = `<audio controls autoplay style="width:100%;" src="${media.url}"></audio>`;
  } else if (media.kind === 'pdf') {
    body.innerHTML = `<iframe src="${media.url}"></iframe>`;
  } else {
    body.innerHTML = `<img src="${media.url}" alt="${escapeHtml(media.title || '')}" />`;
  }
  $('lightbox').classList.remove('hidden');
}

function closeLightbox() {
  $('lightbox').classList.add('hidden');
  $('lightboxBody').innerHTML = '';
}

// ── Rich Media Gallery ───────────────────────────────────────────────────────

async function loadMediaGallery() {
  const q = $('gallerySearch').value.trim();
  const kind = $('galleryKind').value;
  const res = await fetch(`/api/media/gallery?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(kind)}&limit=60`);
  if (!res.ok) return;
  const data = await res.json();
  const grid = $('galleryGrid');
  grid.innerHTML = '';
  const items = data.items || [];
  if (!items.length) {
    grid.innerHTML = '<div class="empty-hint">No indexed rich media files match this filter yet. Click Index or add a media folder in Infra.</div>';
    return;
  }
  for (const it of items) {
    const m = (it.media || [])[0];
    const card = document.createElement('div');
    card.className = 'media-card';
    const thumbHtml = m && it.media_type === 'image'
      ? `<img loading="lazy" src="${m.thumbnail_url || m.url}" alt="${escapeHtml(it.title)}" />`
      : `<span class="media-badge">${escapeHtml(it.media_type.toUpperCase())}</span>`;
    card.innerHTML = `
      <div class="media-card-thumb">${thumbHtml}</div>
      <div class="media-card-info" title="${escapeHtml(it.path || '')}">${escapeHtml(it.title)}</div>
    `;
    card.onclick = () => {
      if (m) openLightbox(m);
      else inspectLocalFile(it);
    };
    grid.appendChild(card);
  }
}

// ── Deterministic Live Browser Manipulation ──────────────────────────────────

async function openInBrowser(url) {
  switchStage('browser');
  $('brUrlInput').value = url;
  $('brSnapBadge').textContent = 'Loading…';
  const res = await fetch('/api/browser/open', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url, page_id: state.activePageId }),
  });
  const data = await res.json();
  if (data.ok && data.snapshot) {
    renderBrowserSnapshot(data.snapshot);
  } else {
    $('brSnapBadge').textContent = data.error?.message || 'Error';
  }
}

function renderBrowserSnapshot(snap) {
  state.activePageId = snap.page_id;
  state.activeSnapshot = snap;
  state.selectedHandle = null;

  $('brUrlInput').value = snap.url || '';
  $('brSnapBadge').textContent = `${snap.snapshot_id} · ${snap.elapsed_ms}ms`;
  $('handleCount').textContent = (snap.elements || []).length;

  if (snap.screenshot_url) {
    $('browserPlaceholder').classList.add('hidden');
    $('viewportStage').classList.remove('hidden');
    $('browserScreenshot').src = snap.screenshot_url + '?t=' + Date.now();
  }

  renderHandlesOverlay();
  renderHandlesDrawer();
}

function renderHandlesOverlay() {
  const overlay = $('handleOverlay');
  overlay.innerHTML = '';
  const snap = state.activeSnapshot;
  if (!snap || !$('showBoxesToggle').checked) return;

  const vw = snap.viewport?.width || 1280;
  const vh = snap.viewport?.height || 800;

  for (const el of (snap.elements || []).slice(0, 60)) {
    if (!el.box) continue;
    const tag = document.createElement('div');
    tag.className = 'box-tag';
    tag.style.left = `${(el.box.x / vw) * 100}%`;
    tag.style.top = `${(el.box.y / vh) * 100}%`;
    tag.style.width = `${(el.box.width / vw) * 100}%`;
    tag.style.height = `${(el.box.height / vh) * 100}%`;
    tag.title = `${el.handle} [${el.role}] ${el.name}`;
    const shortId = el.handle.split('.').pop();
    tag.innerHTML = `<span>${escapeHtml(shortId)}</span>`;
    tag.onclick = (e) => {
      e.stopPropagation();
      clickHandle(el.handle);
    };
    overlay.appendChild(tag);
  }
}

function renderHandlesDrawer() {
  const list = $('handlesList');
  list.innerHTML = '';
  const snap = state.activeSnapshot;
  if (!snap) return;
  const filt = $('handleFilter').value.trim().toLowerCase();

  for (const el of snap.elements || []) {
    if (filt && !(`${el.handle} ${el.role} ${el.name}`.toLowerCase().includes(filt))) continue;
    const chip = document.createElement('button');
    chip.className = 'handle-chip' + (state.selectedHandle === el.handle ? ' selected' : '');
    chip.title = `${el.handle} [${el.role}] ${el.name}`;
    chip.innerHTML = `<code>${escapeHtml(el.handle.split('.').pop())}</code><span>${escapeHtml(el.name || el.role)}</span>`;
    chip.onclick = () => {
      if (['textbox', 'searchbox', 'email', 'text', 'textarea'].includes(el.role) || el.tag === 'input' || el.tag === 'textarea') {
        state.selectedHandle = el.handle;
        $('brTypeInput').placeholder = `Type into ${el.handle} (${el.name})…`;
        $('brTypeInput').focus();
        renderHandlesDrawer();
      } else {
        clickHandle(el.handle);
      }
    };
    list.appendChild(chip);
  }
}

async function clickHandle(handle) {
  $('brSnapBadge').textContent = `Clicking ${handle}…`;
  const res = await fetch('/api/browser/click', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ handle }),
  });
  const data = await res.json();
  if (data.ok && data.snapshot) renderBrowserSnapshot(data.snapshot);
}

async function browserAction(endpoint, payload) {
  if (!state.activePageId) return;
  const res = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (data.ok && data.snapshot) renderBrowserSnapshot(data.snapshot);
}

// ── Stage Switching & Infra Status ───────────────────────────────────────────

function switchStage(stage) {
  document.querySelectorAll('.stage-tab').forEach((b) => b.classList.toggle('active', b.dataset.stage === stage));
  $('stageBrowser').classList.toggle('active', stage === 'browser');
  $('stageGallery').classList.toggle('active', stage === 'gallery');
  $('stagePreview').classList.toggle('active', stage === 'preview');
  if (stage === 'gallery') loadMediaGallery();
}

async function refreshInfra() {
  const res = await fetch('/api/infra');
  if (!res.ok) return;
  const data = await res.json();
  const strip = $('infraStrip');
  const flags = [
    ['FTS5', `${data.local_index.indexed_files} files`, data.local_index.indexed_files > 0],
    ['rg', 'rg', data.infra.rg],
    ['HII', 'HII Memory', data.infra.hii_memory],
    ['Reach', 'Agent-Reach', data.infra.agent_reach],
    ['LLM', data.llm.model, data.llm.provider !== 'extractive_fallback'],
  ];
  strip.innerHTML = flags
    .map(([, label, on]) => `<span class="status-pill ${on ? 'on' : ''}">${escapeHtml(label)}</span>`)
    .join('');

  $('agentModelBadge').textContent = data.llm.model;
  $('infraDetails').textContent = JSON.stringify(data, null, 2);
}

// ── Event Wiring & Keyboard Shortcuts ────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  connectWS();
  refreshInfra();

  // Restore saved LLM settings
  $('llmBaseUrlInput').value = localStorage.getItem('nexus_llm_base_url') || '';
  $('llmModelInput').value = localStorage.getItem('nexus_llm_model') || '';
  $('llmApiKeyInput').value = localStorage.getItem('nexus_llm_api_key') || '';

  // Mode pills
  $('modePills').addEventListener('click', (e) => {
    const btn = e.target.closest('.mode-btn');
    if (!btn) return;
    state.mode = btn.dataset.mode;
    document.querySelectorAll('.mode-btn').forEach((b) => b.classList.toggle('active', b === btn));
  });

  // Media filter chips
  $('mediaFilters').addEventListener('click', (e) => {
    const chip = e.target.closest('.chip');
    if (!chip) return;
    state.mediaFilter = chip.dataset.media;
    document.querySelectorAll('.chip').forEach((c) => c.classList.toggle('active', c === chip));
    runInstantLocalSearch($('omnibox').value);
  });

  // Omnibox: instant 60ms debounced local search + Enter for Agent
  $('omnibox').addEventListener('input', () => {
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => {
      runInstantLocalSearch($('omnibox').value);
    }, 60);
  });
  $('omnibox').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      runAgent();
    }
  });

  $('runAgentBtn').onclick = () => runAgent();
  $('stopBtn').onclick = () => cancelAgent();

  // Result tabs
  document.querySelectorAll('.tab-btn').forEach((b) => {
    b.onclick = () => switchResultTab(b.dataset.resultTab);
  });
  $('webSearchNowBtn').onclick = () => runWebSearch();

  // Stage tabs
  document.querySelectorAll('.stage-tab').forEach((b) => {
    b.onclick = () => switchStage(b.dataset.stage);
  });

  // Browser controls
  $('brGoBtn').onclick = () => openInBrowser($('brUrlInput').value);
  $('brUrlInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') openInBrowser($('brUrlInput').value);
  });
  $('brBackBtn').onclick = () => state.activePageId && browserAction(`/api/browser/back/${state.activePageId}`, {});
  $('brReloadBtn').onclick = () => state.activePageId && browserAction(`/api/browser/read/${state.activePageId}`, {});
  $('brScrollUpBtn').onclick = () => browserAction('/api/browser/scroll', { page_id: state.activePageId, delta_y: -500 });
  $('brScrollDownBtn').onclick = () => browserAction('/api/browser/scroll', { page_id: state.activePageId, delta_y: 500 });
  $('showBoxesToggle').onchange = () => renderHandlesOverlay();
  $('handleFilter').oninput = () => renderHandlesDrawer();

  $('brTypeBtn').onclick = async () => {
    const text = $('brTypeInput').value;
    if (!text) return;
    $('brTypeInput').value = '';
    if (state.selectedHandle) {
      await browserAction('/api/browser/type', { handle: state.selectedHandle, text, submit: true });
    } else if (state.activePageId) {
      await browserAction('/api/browser/type_raw', { page_id: state.activePageId, text, submit: true });
    }
  };
  $('brTypeInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') $('brTypeBtn').click();
  });

  // Direct human click on browser screenshot canvas
  $('browserScreenshot').addEventListener('click', (e) => {
    if (!state.activeSnapshot) return;
    const rect = e.target.getBoundingClientRect();
    const vw = state.activeSnapshot.viewport?.width || 1280;
    const vh = state.activeSnapshot.viewport?.height || 800;
    const x = Math.round(((e.clientX - rect.left) / rect.width) * vw);
    const y = Math.round(((e.clientY - rect.top) / rect.height) * vh);
    browserAction('/api/browser/click_point', { page_id: state.activePageId, x, y });
  });

  // Gallery
  $('galleryRefreshBtn').onclick = () => loadMediaGallery();
  $('galleryKind').onchange = () => loadMediaGallery();
  $('gallerySearch').addEventListener('input', () => loadMediaGallery());

  // Reindex & Settings
  $('reindexBtn').onclick = async () => {
    $('reindexBtn').textContent = 'Indexing…';
    await fetch('/api/index', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    $('reindexBtn').textContent = 'Index';
    refreshInfra();
  };
  $('settingsBtn').onclick = () => { refreshInfra(); $('settingsModal').classList.remove('hidden'); };
  $('settingsClose').onclick = () => $('settingsModal').classList.add('hidden');
  $('settingsBackdrop').onclick = () => $('settingsModal').classList.add('hidden');
  $('addRootBtn').onclick = async () => {
    const root = $('newRootInput').value.trim();
    if (!root) return;
    await fetch('/api/index', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ add_root: root }),
    });
    $('newRootInput').value = '';
    refreshInfra();
  };
  $('saveSettingsBtn').onclick = () => {
    localStorage.setItem('nexus_llm_base_url', $('llmBaseUrlInput').value.trim());
    localStorage.setItem('nexus_llm_model', $('llmModelInput').value.trim());
    localStorage.setItem('nexus_llm_api_key', $('llmApiKeyInput').value.trim());
    $('settingsModal').classList.add('hidden');
  };

  // Lightbox
  $('lightboxClose').onclick = closeLightbox;
  $('lightboxBackdrop').onclick = closeLightbox;

  // Global keyboard shortcuts (Ctrl+K focus, Esc barge-in / close modal)
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      $('omnibox').focus();
      $('omnibox').select();
    } else if (e.key === 'Escape') {
      if (!$('lightbox').classList.contains('hidden')) closeLightbox();
      else if (!$('settingsModal').classList.contains('hidden')) $('settingsModal').classList.add('hidden');
      else if (state.agentRunning) cancelAgent();
    }
  });
});
