// WaveBridge viewer — v0.9 shell: bottom dock sheets, collapsible wave dock,
// right-hand terminal / AI sidebar, compile-log sheet and "信号追踪" sheet.
//
// Self-contained ES module: it injects its DOM into #wave-panel / #workbench
// and its stylesheet (/src/shell.css) so it does not depend on index.html
// edits beyond the #btn-side button and the container panels.
//
// Public bridge: window.__wavebridgeShell = { showSheet, toggleWave, toggleSide,
//   trackSelectedRow, updateTrace, refreshCompile, openSide, closeSide, state }.
import { safeStorageGet, safeStorageSet, fmtTime, icon } from './util.js';

const SHELL_KEY = 'wavebridge.shell.v1';
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  sheet: 'wave',            // wave | log | compile | trace
  waveCollapsed: false,
  sideOpen: false,
  sideW: 440,
  lastTrace: null,
  compile: null,
  compileFile: null,
  term: { id: null, since: 0, alive: false, cwd: '', shell: '', timer: 0, history: [], hi: -1, starting: false, polling: false,
          mode: 'line', xterm: null, fitAddon: null, ptyId: null, ptySince: 0, termReady: null, ptyStarting: false, ptyCols: 0, ptyRows: 0 },
  logWasDocked: false,
};

function wb() { return window.__wavebridge || null; }
function app() { const w = wb(); return (w && w.app) || null; }
function wave() { const a = app(); return (a && a.wave) || null; }
function api() { const w = wb(); return (w && w.api) || null; }
function source() { const a = app(); return (a && a.source) || null; }
function toast(msg, kind = 'info', opts = {}) {
  const w = wb();
  if (w && typeof w.toast === 'function') w.toast(msg, kind, { timeout: 2600, ...opts });
}

function injectCss(href) {
  if (document.querySelector(`link[data-wb-css="${href}"]`)) return;
  const l = document.createElement('link');
  l.rel = 'stylesheet'; l.href = href; l.dataset.wbCss = href;
  document.head.appendChild(l);
}

function loadState() {
  const s = safeStorageGet(SHELL_KEY);
  if (s && typeof s === 'object') {
    if (typeof s.waveCollapsed === 'boolean') state.waveCollapsed = s.waveCollapsed;
    if (typeof s.sideOpen === 'boolean') state.sideOpen = s.sideOpen;
    const w = Number(s.sideW);
    if (Number.isFinite(w) && w >= 280 && w <= 960) state.sideW = Math.round(w);   // v0.14.8: wider max for the resizer
  }
}
function saveState() {
  safeStorageSet(SHELL_KEY, { waveCollapsed: state.waveCollapsed, sideOpen: state.sideOpen, sideW: state.sideW });
}

/* ========================================================================== */
/* Dock tabs + sheet panes                                                    */
/* ========================================================================== */

const SHEETS = [
  { id: 'wave', label: '波形', icon: 'wave', title: '波形视图' },
  { id: 'log', label: '日志', icon: 'terminal', title: '仿真日志 / UVM 报告' },
  { id: 'compile', label: '编译', icon: 'warn', title: '编译 / 构建日志与报错' },
  { id: 'trace', label: '信号追踪', icon: 'target', title: '当前光标数据对应的源码来源' },
];

function buildDock() {
  const panel = $('#wave-panel');
  if (!panel || $('#dock-tabs')) return;
  const bar = document.createElement('div');
  bar.id = 'dock-tabs';
  bar.className = 'dock-tabs';
  bar.setAttribute('role', 'tablist');
  bar.setAttribute('aria-label', '底部面板视图');
  const left = document.createElement('div');
  left.className = 'dock-tabs-left';
  for (const s of SHEETS) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'dock-tab' + (s.id === state.sheet ? ' is-active' : '');
    b.id = `dock-tab-${s.id}`;
    b.dataset.sheet = s.id;
    b.setAttribute('role', 'tab');
    b.setAttribute('aria-selected', s.id === state.sheet ? 'true' : 'false');
    b.title = s.title;
    let ic = '';
    try { ic = icon(s.icon) || ''; } catch { ic = ''; }
    b.innerHTML = `<span class="dock-tab-ic" aria-hidden="true">${ic}</span><span class="dock-tab-label">${s.label}</span>`;
    if (s.id === 'wave') {
      const bd = document.createElement('span'); bd.className = 'dock-badge'; bd.id = 'dock-wave-badge'; bd.textContent = '0 行'; b.appendChild(bd);
    } else if (s.id === 'log') {
      const dot = document.createElement('span'); dot.className = 'dock-dot'; dot.id = 'dock-log-dot'; dot.hidden = true; b.appendChild(dot);
    } else if (s.id === 'compile') {
      const bd = document.createElement('span'); bd.className = 'dock-badge'; bd.id = 'dock-compile-badge'; bd.hidden = true; b.appendChild(bd);
    } else if (s.id === 'trace') {
      const bd = document.createElement('span'); bd.className = 'dock-badge'; bd.id = 'dock-trace-badge'; bd.hidden = true; b.appendChild(bd);
    }
    b.addEventListener('click', () => {
      if (state.waveCollapsed) { state.waveCollapsed = false; applyWaveCollapsed(false); }
      showSheet(s.id);
    });
    left.appendChild(b);
  }
  bar.appendChild(left);

  const right = document.createElement('div');
  right.className = 'dock-tabs-right';
  const info = document.createElement('span');
  info.className = 'dock-info'; info.id = 'dock-info';
  right.appendChild(info);
  const collapseBtn = document.createElement('button');
  collapseBtn.type = 'button';
  collapseBtn.className = 'dock-icon-btn';
  collapseBtn.id = 'btn-dock-collapse';
  collapseBtn.title = '收起底部面板（再次点击展开）';
  collapseBtn.setAttribute('aria-label', '收起或展开底部面板');
  collapseBtn.setAttribute('aria-expanded', 'true');
  collapseBtn.innerHTML = '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M3.5 6l4.5 4.5L12.5 6" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  collapseBtn.addEventListener('click', () => toggleWave());
  right.appendChild(collapseBtn);
  bar.appendChild(right);

  panel.insertBefore(bar, panel.firstChild);

  // compile sheet pane
  const comp = document.createElement('div');
  comp.id = 'sheet-compile';
  comp.className = 'sheet-pane';
  comp.hidden = true;
  comp.setAttribute('role', 'tabpanel');
  comp.setAttribute('aria-label', '编译 / 构建日志');
  comp.innerHTML = ''
    + '<div class="sheet-head">'
    + '  <span class="sheet-ico" aria-hidden="true">⚙</span><span class="sheet-title">编译 / 构建日志</span>'
    + '  <span class="sheet-chip" id="compile-status"></span>'
    + '  <select id="compile-file" class="sheet-select" aria-label="编译日志文件"></select>'
    + '  <span class="sheet-meta" id="compile-meta"></span>'
    + '  <span class="sheet-spacer"></span>'
    + '  <button class="mini-btn" id="compile-refresh" type="button" title="重新读取编译日志">刷新</button>'
    + '</div>'
    + '<div class="sheet-body compile-body" id="compile-body">'
    + '  <div class="sheet-empty" id="compile-empty" hidden></div>'
    + '  <div class="compile-lines" id="compile-lines" tabindex="0"></div>'
    + '</div>';
  panel.appendChild(comp);

  // trace-origin sheet pane
  const tr = document.createElement('div');
  tr.id = 'sheet-trace';
  tr.className = 'sheet-pane';
  tr.hidden = true;
  tr.setAttribute('role', 'tabpanel');
  tr.setAttribute('aria-label', '信号追踪（数据来源）');
  tr.innerHTML = ''
    + '<div class="sheet-head">'
    + '  <span class="sheet-ico" aria-hidden="true">◎</span><span class="sheet-title">信号追踪 · 数据来源</span>'
    + '  <span class="sheet-meta" id="trace-sheet-sub"></span>'
    + '  <span class="sheet-spacer"></span>'
    + '  <button class="mini-btn" id="trace-sheet-track" type="button" title="以当前选中波形行 + 游标 A 做数据来源追踪">追踪选中行</button>'
    + '  <button class="mini-btn" id="trace-sheet-occ" type="button" title="打开旧的「全部出处」列表">全部出处…</button>'
    + '</div>'
    + '<div class="sheet-body" id="trace-sheet-body">'
    + '  <div class="sheet-empty" id="trace-sheet-empty"></div>'
    + '  <div class="trace-sheet-list" id="trace-sheet-list"></div>'
    + '</div>';
  panel.appendChild(tr);

  $('#compile-refresh', comp).addEventListener('click', () => refreshCompile(true));
  $('#compile-file', comp).addEventListener('change', (e) => { state.compileFile = e.target.value; renderCompile(); });
  $('#compile-body', comp).addEventListener('click', (e) => {
    const ln = e.target.closest('.compile-line');
    if (!ln) return;
    const loc = ln._loc;
    if (loc && source()) { source().reveal({ file: loc.file, line: loc.line, col: null }); }
    else if (ln._fullText) {
      try { navigator.clipboard.writeText(ln._fullText); toast('已复制该行日志', 'success', { timeout: 1400 }); } catch { /* ignore */ }
    }
  });
  $('#trace-sheet-track', tr).addEventListener('click', () => trackSelectedRow());
  $('#trace-sheet-occ', tr).addEventListener('click', () => {
    const sel = selectedRow();
    const data = state.lastTrace;
    const text = (data && data.text) || (sel && sel.sig && sel.sig.name) || '';
    if (!text || !source()) return;
    if (typeof source().traceToken === 'function' && state.lastTrace && state.lastTrace._tok) source().traceToken(state.lastTrace._tok, null);
    else toast('请先双击源码中的信号 token 打开追踪', 'info');
  });
  $('#trace-sheet-body', tr).addEventListener('click', (e) => {
    const card = e.target.closest('.tsrc[data-file]');
    if (!card) return;
    const s = source();
    if (s) s.reveal({ file: card.dataset.file, line: Number(card.dataset.line), col: card.dataset.col != null ? Number(card.dataset.col) : null, endCol: card.dataset.endCol != null ? Number(card.dataset.endCol) : null });
  });
  $('#trace-sheet-empty').id = 'trace-sheet-empty';
}

function updateWaveBadge() {
  const w = wave();
  const el = $('#dock-wave-badge');
  if (el) el.textContent = `${w ? w.rows.length : 0} 行`;
  const info = $('#dock-info');
  if (info) {
    if (state.waveCollapsed) {
      const cur = w && w.cursor != null ? fmtTime(w.cursor, w.wave.timescale) : '—';
      info.textContent = `波形 ${w ? w.rows.length : 0} 行 · 游标 A ${cur}`;
    } else info.textContent = '';
  }
}

/* ------------------------------ sheets ---------------------------------- */

function showSheet(id) {
  if (!SHEETS.some((s) => s.id === id)) id = 'wave';
  const prev = state.sheet;
  // leaving the docked log sheet
  if (prev === 'log' && id !== 'log') {
    const w = wb();
    if (w && w.log && w.log.isDocked && w.log.isDocked()) w.log.close();
  }
  state.sheet = id;
  const panel = $('#wave-panel');
  if (panel) {
    // v0.10: data-sheet reflects the active sheet for every sheet, including
    // the docked log (the `.is-sheet-log` class still drives the CSS hiding).
    panel.classList.toggle('is-sheet-log', id === 'log');
    panel.setAttribute('data-sheet', id);
  }
  for (const s of SHEETS) {
    const b = $(`#dock-tab-${s.id}`);
    if (b) { b.classList.toggle('is-active', s.id === id); b.setAttribute('aria-selected', s.id === id ? 'true' : 'false'); }
  }
  const comp = $('#sheet-compile'); if (comp) comp.hidden = id !== 'compile';
  const tr = $('#sheet-trace'); if (tr) tr.hidden = id !== 'trace';
  if (id === 'compile') refreshCompile(false);
  if (id === 'trace') renderTraceSheet();
  if (id === 'log') {
    const w = wb();
    if (w && w.log && typeof w.log.openDocked === 'function') w.log.openDocked();
  }
  // In collapsed mode a tab click expands the dock (handled by caller).
}

function onLogClosed() {
  if (state.sheet === 'log') {
    state.sheet = 'wave';
    const panel = $('#wave-panel');
    if (panel) { panel.classList.remove('is-sheet-log'); panel.setAttribute('data-sheet', 'wave'); }
    for (const s of SHEETS) {
      const b = $(`#dock-tab-${s.id}`);
      if (b) { b.classList.toggle('is-active', s.id === 'wave'); b.setAttribute('aria-selected', s.id === 'wave' ? 'true' : 'false'); }
    }
  }
}

/* ------------------------------ wave collapse ---------------------------- */

function applyWaveCollapsed(v) {
  state.waveCollapsed = !!v;
  const wbEl = $('#workbench');
  const panel = $('#wave-panel');
  if (wbEl) wbEl.classList.toggle('is-wave-collapsed', state.waveCollapsed);
  if (panel) panel.classList.toggle('is-dock-collapsed', state.waveCollapsed);
  const btn = $('#btn-dock-collapse');
  if (btn) {
    btn.setAttribute('aria-expanded', state.waveCollapsed ? 'false' : 'true');
    btn.title = state.waveCollapsed ? '展开底部面板' : '收起底部面板';
    btn.innerHTML = state.waveCollapsed
      ? '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M3.5 10l4.5-4.5L12.5 10" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'
      : '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M3.5 6l4.5 4.5L12.5 6" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  }
  if (state.waveCollapsed && state.sheet === 'log') {
    const w = wb();
    if (w && w.log && w.log.isDocked && w.log.isDocked()) w.log.close();
    state.sheet = 'wave';
    if (panel) { panel.classList.remove('is-sheet-log'); panel.setAttribute('data-sheet', 'wave'); }
    for (const s of SHEETS) {
      const b = $(`#dock-tab-${s.id}`);
      if (b) { b.classList.toggle('is-active', s.id === 'wave'); b.setAttribute('aria-selected', s.id === 'wave' ? 'true' : 'false'); }
    }
  }
  saveState();
  updateWaveBadge();
  // the wave layout depends on its container size → redraw after the transition
  const w = wave();
  if (w && typeof w.scheduleDraw === 'function') {
    setTimeout(() => { try { w.scheduleDraw(); w._updatePlotHeight && w._updatePlotHeight(); } catch { /* ignore */ } }, 60);
    setTimeout(() => { try { w.scheduleDraw(); } catch { /* ignore */ } }, 320);
  }
}
function toggleWave() {
  if (state.waveCollapsed) { state.waveCollapsed = false; applyWaveCollapsed(false); if (state.sheet !== 'wave') showSheet(state.sheet); }
  else { applyWaveCollapsed(true); }
}

/* ------------------------------ compile sheet ---------------------------- */

function levelClass(lvl) { return lvl === 'error' ? 'is-error' : lvl === 'warn' ? 'is-warn' : ''; }

function parseCompileLoc(text) {
  // e.g. "%Warning-WIDTHTRUNC: /mnt/d/.../tb/picorv32_uvm_pkg.sv:621:7: ..." or "rtl/a.v:12: error: ..."
  const m = /([A-Za-z]:[\\/][^\s:]+|[^\s:]+\.(?:sv|svh|v|vh|vhd|vlog|f))[:(](\d+)(?::(\d+))?/.exec(text || '');
  if (!m) return null;
  let f = m[1].replace(/\\/g, '/');
  const a = app();
  const sources = (a && a.session && a.session.sources) || [];
  const names = sources.map((s) => (s.path || '').replace(/\\/g, '/'));
  let rel = null;
  if (names.includes(f)) rel = f;
  else {
    // strip WSL /mnt/<drive>/ prefix
    let f2 = f;
    const mm = /^\/mnt\/([a-z])\/(.*)$/i.exec(f2);
    if (mm) f2 = mm[2];
    for (const n of names) {
      if (f.endsWith('/' + n) || f2.endsWith('/' + n) || n.endsWith('/' + f.split('/').pop())) { rel = n; break; }
    }
  }
  if (!rel) {
    // try by basename
    const base = f.split('/').pop();
    const hit = names.find((n) => n.split('/').pop() === base);
    if (hit) rel = hit;
  }
  return { file: rel || f, line: Number(m[2]), col: m[3] ? Number(m[3]) : null, rawFile: m[1] };
}

async function refreshCompile(force = false) {
  if (!api()) return;
  if (state._compileLoading) return;
  state._compileLoading = true;
  try {
    const data = await api().getCompile();
    state.compile = data || null;
    const files = (data && data.files) || [];
    const names = files.map((f) => f.name);
    if (!state.compileFile || !names.includes(state.compileFile)) {
      state.compileFile = (data && data.primary) || names[0] || null;
    }
    const sel = $('#compile-file');
    if (sel) {
      sel.innerHTML = '';
      for (const n of names) { const o = document.createElement('option'); o.value = n; o.textContent = n; sel.appendChild(o); }
      sel.hidden = names.length <= 1;
      if (state.compileFile) sel.value = state.compileFile;
    }
    renderCompile();
    updateCompileBadge();
  } catch (err) {
    state.compile = null;
    state.compileError = String((err && err.message) || err);
    renderCompile();
  } finally { state._compileLoading = false; }
}

function updateCompileBadge() {
  const b = $('#dock-compile-badge');
  const c = state.compile;
  if (!b) return;
  if (!c || !c.available) { b.hidden = true; b.textContent = ''; b.className = 'dock-badge'; return; }
  const e = (c.counts && c.counts.errors) || 0, w = (c.counts && c.counts.warnings) || 0;
  b.hidden = false;
  b.className = 'dock-badge' + (e ? ' is-error' : w ? ' is-warn' : '');
  b.textContent = e ? `${e} 错` : (w ? `${w} 警` : '');
  b.title = `编译日志：${e} 错误 / ${w} 警告`;
}

function renderCompile() {
  const body = $('#compile-lines');
  const empty = $('#compile-empty');
  const meta = $('#compile-meta');
  const status = $('#compile-status');
  if (!body) return;
  const c = state.compile;
  body.innerHTML = '';
  if (status) { status.textContent = ''; status.className = 'sheet-chip'; }
  if (meta) meta.textContent = '';
  if (!c) {
    if (empty) { empty.hidden = false; empty.innerHTML = `<div class="sheet-empty-title">编译日志加载失败</div><div class="sheet-empty-sub">${escapeHtml(state.compileError || '未知错误')}</div>`; }
    return;
  }
  if (status) {
    const st = c.run_status || '';
    status.textContent = st ? `run: ${st}` : '';
    if (st === 'passed') status.classList.add('is-pass');
    else if (st) status.classList.add('is-fail');
  }
  if (!c.available) {
    if (empty) {
      empty.hidden = false;
      const cmd = c.command || '';
      empty.innerHTML = `<div class="sheet-empty-title">本次 run 没有保存编译日志</div>`
        + `<div class="sheet-empty-sub">${escapeHtml(c.note || '')}</div>`
        + (cmd ? `<div class="sheet-empty-sub">命令：<code>${escapeHtml(String(cmd))}</code></div>` : '')
        + `<div class="sheet-empty-sub">Icarus 后端把编译输出写进 <code>sim.log</code>（切到「日志」sheet 可看）；Verilator / 脚本后端会写 <code>compile.log</code>。可试 <code>examples/picorv32_uvm</code> 或 <code>examples/array_demo</code> 的 run 查看此 sheet。</div>`;
    }
    return;
  }
  if (empty) empty.hidden = true;
  const files = c.files || [];
  const fname = state.compileFile || c.primary;
  // v0.10: prefer c.texts[file] (all compile files), fall back to the primary text
  let text = '';
  if (fname && c.texts && c.texts[fname] != null) text = c.texts[fname];
  else text = c.text || '';
  const lines = text ? text.split(/\r?\n/) : [];
  if (meta) {
    const e = lines.filter((l) => /(^|\b)(error|fatal)\b/i.test(l)).length;
    meta.textContent = `${fname || 'compile.log'} · ${lines.length} 行` + (c.counts ? ` · ${c.counts.errors} 错误 / ${c.counts.warnings} 警告` : '');
  }
  // v0.10: no hard line cap — render every line of the selected compile log.
  // (Logs are a few hundred lines in practice; rows are built into one fragment
  //  so the layout is paid once.)
  const frag = document.createDocumentFragment();
  lines.forEach((ln, i) => {
    const t = ln;
    let lvl = '';
    if (/^\s*%(Error|Fatal)|^%Error|^Error:|^Fatal:|error:|undefined reference|collect2: error|make: \*\*\*|cannot find -l|No such file or directory/i.test(t)) lvl = 'error';
    else if (/^\s*%Warning|warning:|%Warning/i.test(t)) lvl = 'warn';
    if (lvl) {
      // refine error detection (avoid "0 errors")
      if (/\b0 errors?\b|no errors?/i.test(t)) lvl = '';
    }
    const row = document.createElement('div');
    row.className = `compile-line ${levelClass(lvl)}`.trim();
    row.dataset.n = String(i + 1);
    const n = document.createElement('span'); n.className = 'compile-n'; n.textContent = String(i + 1);
    const tx = document.createElement('span'); tx.className = 'compile-text'; tx.textContent = t || ' ';
    row.appendChild(n); row.appendChild(tx);
    const loc = parseCompileLoc(t);
    if (loc && loc.file) {
      row._loc = { file: loc.file, line: loc.line };
      row.classList.add('is-link');
      row.title = `点击跳转到 ${loc.file}:${loc.line}`;
    }
    row._fullText = t;
    frag.appendChild(row);
  });
  body.appendChild(frag);
  // scroll to the first error / warning, else the top
  requestAnimationFrame(() => {
    const first = body.querySelector('.compile-line.is-error') || body.querySelector('.compile-line.is-warn');
    body.scrollTop = first ? Math.max(0, first.offsetTop - 40) : 0;
  });
}

function escapeHtml(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

/* ------------------------------ trace sheet ------------------------------ */

function selectedRow() {
  const w = wave();
  if (!w || w.selectedId == null) return null;
  return (typeof w.rowById === 'function' ? w.rowById(w.selectedId) : null) || w.rows.find((r) => r.id === w.selectedId) || null;
}

/** v0.34.0: reflect which static always-block write is active (写入 i/n). */
function setStaticWriteNav(cur, total) {
  try {
    const el = $('#tsheet-write-pos');
    if (!el) return;
    if (!total) { el.textContent = '写入 0/0'; return; }
    const c = Math.max(1, Math.min(total, Number(cur) || 1));
    el.textContent = `写入 ${c}/${total}`;
    el.dataset.cur = String(c);
    el.dataset.total = String(total);
  } catch { /* ignore */ }
}

function updateTrace(data) {
  state.lastTrace = data || null;
  const badge = $('#dock-trace-badge');
  const n = (data && data.origins && data.origins.length) || 0;
  if (badge) {
    badge.hidden = !data;
    badge.textContent = data ? String(n) : '';
    badge.title = data ? `${n} 个候选来源` : '';
  }
  // v0.10: 双击 token / 行双击 → 自动跳到最优来源；其余候选只显示在底部
  // 「信号追踪」sheet（不再弹 #trace-modal）。有候选时自动切到该 sheet。
  if (data && n > 0) {
    if (state.waveCollapsed) applyWaveCollapsed(false);
    if (state.sheet !== 'trace') showSheet('trace');
  }
  if (state.sheet === 'trace') renderTraceSheet();
}

function renderTraceSheet() {
  const list = $('#trace-sheet-list');
  const empty = $('#trace-sheet-empty');
  const sub = $('#trace-sheet-sub');
  if (!list) return;
  const data = state.lastTrace;
  list.innerHTML = '';
  // v0.29.0: real driver trace payload (mode 'sigtrace') — module-scoped,
  // latest-change statement, port/instance chain, static fallback.
  if (data && data.mode === 'sigtrace') { renderSigtraceSheet(data); return; }
  if (!data) {
    if (empty) {
      empty.hidden = false;
      empty.innerHTML = '<div class="sheet-empty-title">还没有数据来源追踪结果</div>'
        + '<div class="sheet-empty-sub">把游标 A 放到想追的时刻（打开波形后默认在起点），然后在源码里<b>双击信号 token</b>：有波形时先找该信号<b>最近一次数值变化</b>，再定位产生这次变化的赋值语句（if / else if / case 分支按当时的波形值判断是否执行）；没有波形时直接跳到第一个赋值位置。也可以选中波形行后点上方「追踪选中行」。</div>'
        + '<div class="sheet-empty-sub">输入端口会沿父模块的实例化连接向上追，内部线网若由子实例输出驱动会向下钻取；驱动链与全部候选都列在这里。Shift+双击 token 可查看旧的「全部出处」。</div>';
    }
    if (sub) sub.textContent = '';
    return;
  }
  if (empty) empty.hidden = true;
  const tick = data.tick;
  const w = wave();
  const ts = w && w.wave ? w.wave.timescale : null;
  if (sub) sub.textContent = (data.text ? `“${data.text}” · ` : '') + `游标 A = ${tick != null ? fmtTime(tick, ts) : '—'} · ${data.origins ? data.origins.length : 0} 个候选来源`;
  // summary
  const sum = document.createElement('div');
  sum.className = 'tsheet-summary';
  const best = data.best;
  const sigs = data.signals || [];
  const nx = sigs.find((s) => s.path === (best && best.signal_path)) || sigs[0];
  if (best) {
    sum.innerHTML = `<span class="tsheet-ok">✓ 已自动跳转到最佳来源</span> <code>${escapeHtml(best.file)}:${best.line}</code>`
      + (best.reason ? ` <span class="tsheet-reason">— ${escapeHtml(best.reason)}</span>` : '')
      + ` <button class="mini-btn tsheet-goto" type="button">再次跳转</button>`;
    sum.querySelector('.tsheet-goto').addEventListener('click', () => {
      const s = source(); if (s) s.reveal({ file: best.file, line: best.line, col: best.col, endCol: best.end_col });
    });
  } else {
    sum.innerHTML = `<span class="tsheet-warn">未找到数据来源</span> <span class="tsheet-reason">没有能匹配游标处新值的赋值语句（可能是 testbench 直接驱动、端口、数组或暂不支持的语法）。可改用「全部出处」查看所有出现位置。</span>`;
  }
  list.appendChild(sum);

  if (nx && nx.transition) {
    const tr = document.createElement('div');
    tr.className = 'tsheet-trans';
    const trn = nx.transition;
    const tstr = tick != null ? fmtTime(tick, ts) : '';
    const raw = nx.bit != null ? `第 ${nx.bit} 位` : '';
    if (trn.prev != null && trn.prev !== trn.next) {
      tr.innerHTML = `<span class="tsheet-k">游标处</span> <code>${escapeHtml(nx.path)}</code> ${raw ? `<span class="tsheet-k">${raw}</span>` : ''} `
        + `<span class="tsheet-val">${escapeHtml(String(trn.prev))}</span> <span class="tsheet-arrow">→</span> <span class="tsheet-val tsheet-new">${escapeHtml(String(trn.next))}</span> @ <code>${fmtTime(trn.t, ts)}</code>`
        + (trn.t !== tick ? ` <span class="tsheet-k">（最近跳变；游标 ${escapeHtml(tstr)} 在其后 ${fmtTime(Math.max(0, trn.dt || 0), ts)}）</span>` : '');
    } else {
      tr.innerHTML = `<span class="tsheet-k">游标处</span> <code>${escapeHtml(nx.path)}</code> ${raw} = <span class="tsheet-val">${escapeHtml(String(nx.value != null ? nx.value : '—'))}</span> <span class="tsheet-k">— 游标处没有跳变（最近变化 ${trn.t != null ? fmtTime(trn.t, ts) : '—'}）</span>`;
    }
    list.appendChild(tr);
  }

  const multi = (data.origins || []).length;
  if (best && multi > 1) {
    const note = document.createElement('div');
    note.className = 'tsheet-multi';
    note.textContent = `发现 ${multi} 个候选源头（${(data.origins || []).filter((o) => o.match).length} 个匹配）——已自动跳到最佳来源；其余来源如下，点击可跳转：`;
    list.appendChild(note);
  }

  for (const sg of sigs) {
    if (!sg.origins || !sg.origins.length) {
      const grp = document.createElement('div');
      grp.className = 'tsheet-group tsheet-empty-group';
      grp.innerHTML = `<div class="tsheet-group-head"><code>${escapeHtml(sg.path)}</code> <span class="tsheet-k">${sg.width != null ? sg.width + ' bit · ' : ''}没有找到该信号的赋值语句</span></div>`;
      list.appendChild(grp);
      continue;
    }
    const grp = document.createElement('div');
    grp.className = 'tsheet-group';
    const head = document.createElement('div');
    head.className = 'tsheet-group-head';
    const trn = sg.transition || {};
    head.innerHTML = `<code>${escapeHtml(sg.path)}</code> <span class="tsheet-k">${sg.width != null ? sg.width + ' bit' : ''}</span>`
      + (trn.prev != null && trn.prev !== trn.next ? ` <span class="tsheet-k">过渡</span> <span class="tsheet-val">${escapeHtml(String(trn.prev))}</span> → <span class="tsheet-val tsheet-new">${escapeHtml(String(trn.next))}</span> @ <code>${fmtTime(trn.t, ts)}</code>` : '')
      + ` <span class="tsheet-count">${sg.match_count || 0} 匹配 / ${sg.origin_count || 0} 候选</span>`;
    grp.appendChild(head);
    for (const o of sg.origins) {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'tsrc' + (o.match ? ' is-match' : '') + (o.active === true ? ' is-active' : '') + (o.active === false ? ' is-inactive' : '');
      if (best && best.origin_id === o.id) card.classList.add('is-best');
      card.dataset.file = o.file; card.dataset.line = String(o.line); card.dataset.col = String(o.col ?? '');
      card.dataset.endCol = String(o.end_col ?? ''); card.dataset.originId = o.id;
      const badge = o.match ? (best && best.origin_id === o.id ? '★ 最佳来源' : '✓ 匹配') : (o.active === false ? '✗ 未生效' : '候选');
      const conds = (o.conds || []).map((c) => {
        const ok = c.ok === true ? '✓ 成立' : c.ok === false ? '✗ 不成立' : '? 未知';
        return `<span class="tsrc-cond ${c.ok === true ? 'ok' : c.ok === false ? 'no' : 'unk'}">${c.negate ? 'else ' : 'if '}<code>${escapeHtml(c.text)}</code> ${ok}</span>`;
      }).join(' ');
      card.innerHTML = '<span class="tsrc-top">'
        + `<span class="tsrc-badge ${o.match ? 'is-match' : ''}">${badge}</span>`
        + `<span class="tsrc-loc"><code>${escapeHtml(o.file)}:${o.line}:${o.col}</code></span>`
        + `<span class="tsrc-op">${escapeHtml(o.op || '=')}</span>`
        + `<span class="tsrc-rhs">${o.rhs_known ? `RHS = ${escapeHtml(String(o.rhs_value))}` : 'RHS 无法求值'}</span>`
        + '</span>'
        + `<span class="tsrc-stmt"><code>${escapeHtml(o.stmt_text || o.line_text || '')}</code></span>`
        + `<span class="tsrc-meta">${o.block ? `<span class="tsrc-block">${escapeHtml(o.block)}</span>` : ''}${conds}</span>`
        + `<span class="tsrc-reasons">${(o.reasons || []).map((r) => escapeHtml(r)).join(' · ')}</span>`;
      card.title = '点击跳转到该来源';
      grp.appendChild(card);
    }
    list.appendChild(grp);
  }
}

/**
 * v0.29.0 — render the "信号追踪" sheet for a sigtrace payload: which statement
 * last assigned this signal before cursor A (or the first assignment when no
 * waveform / no change yet), plus the port → instance driver chain.
 */
function renderSigtraceSheet(data) {
  const list = $('#trace-sheet-list');
  const empty = $('#trace-sheet-empty');
  const sub = $('#trace-sheet-sub');
  if (!list) return;
  if (empty) empty.hidden = true;
  list.innerHTML = '';
  const w = wave();
  const ts = w && w.wave ? w.wave.timescale : null;
  const tick = data.tick;
  const best = data.best;
  const staticMode = !!data.static;
  const origins = data.origins || [];
  const sigs = data.signals || [];
  const executed = origins.filter((o) => o && o.executed).length;
  const blockJump = !!(staticMode && best && best.kind === 'block');
  if (sub) {
    sub.textContent = (data.text ? `“${data.text}” · ` : '')
      + (blockJump ? '没有可用波形跳变 → 同一 always 块内多处写入：跳到块头并高亮全部写入'
        : staticMode ? '没有可用波形跳变 → 第一个赋值位置'
          : `游标 A = ${tick != null ? fmtTime(tick, ts) : '—'} · 最近一次数值变化对应的赋值语句`);
  }
  const sum = document.createElement('div');
  sum.className = 'tsheet-summary';
  if (best) {
    const label = blockJump ? '已跳到 always 块头（高亮全部写入）'
      : staticMode ? '已定位到第一个赋值位置' : '已跳转到最近一次数值变化的赋值语句';
    const bo = origins.find((o) => o && o.id === best.origin_id) || null;
    const rhsTxt = bo && bo.rhs_known ? ` · RHS 求值 = ${escapeHtml(String(bo.rhs_value))}` : '';
    sum.innerHTML = `<span class="tsheet-ok">✓ ${label}</span> <code>${escapeHtml(best.file)}:${best.line}</code>`
      + (best.reason ? ` <span class="tsheet-reason">— ${escapeHtml(best.reason)}${rhsTxt}</span>` : '')
      + ' <button class="mini-btn tsheet-goto" type="button">再次跳转</button>'
      // v0.34.0 (GPT-6.3-Astra): long always blocks → step through the writes
      // (buttons here; Alt+↓ / Alt+↑ also work).  History is not touched.
      + (blockJump
        ? ' <span class="tsheet-wnav"><span class="tsheet-wpos" id="tsheet-write-pos" title="当前高亮的写入行">写入 1/' + (best.writes || []).length + '</span>'
          + ' <button class="mini-btn tsheet-write-prev" type="button" title="上一个写入（Alt+↑）" aria-label="上一个写入">↑ 写入</button>'
          + ' <button class="mini-btn tsheet-write-next" type="button" title="下一个写入（Alt+↓）" aria-label="下一个写入">↓ 写入</button></span>'
        : '');
    sum.querySelector('.tsheet-goto').addEventListener('click', () => {
      const s = source();
      if (s) {
        s.reveal({ file: best.file, line: best.line, col: best.col, endCol: best.end_col }).then(() => {
          if (blockJump && typeof s._setStaticWrites === 'function') s._setStaticWrites(best.writes || []);
        });
      }
    });
    if (blockJump) {
      const prev = sum.querySelector('.tsheet-write-prev');
      const next = sum.querySelector('.tsheet-write-next');
      const go = (step) => { const s = source(); if (s && typeof s.gotoStaticWrite === 'function') s.gotoStaticWrite(step); };
      if (prev) prev.addEventListener('click', () => go(-1));
      if (next) next.addEventListener('click', () => go(1));
      setStaticWriteNav(1, (best.writes || []).length);
    }
  } else {
    sum.innerHTML = '<span class="tsheet-warn">未找到赋值来源</span> <span class="tsheet-reason">可能是 testbench 直接驱动、端口连接、数组或暂不支持的语法。可改用「全部出处」查看所有出现位置。</span>';
  }
  list.appendChild(sum);

  // ---- v0.30.0 verdict: status (inferred / candidate / unknown) + confidence
  // A VCD records values, not which statement ran — so even a unique RHS match
  // is a waveform-replay *inference*; multi-driver / delayed assigns degrade it.
  if (data.status) {
    const st = document.createElement('div');
    // NOTE: no `tsheet-trans` class here — the transition row below keeps that
    // class (existing code/tests query the first `.tsheet-trans` for the change).
    st.className = 'tsheet-status tsheet-status-' + data.status;
    const label = data.status === 'inferred' ? '推断（波形回放）'
      : data.status === 'candidate' ? '候选（未确认）'
      : data.status === 'pending' ? '按需提取中（暂为静态候选）' : '无法判定';
    const confLabel = data.confidence === 'high' ? '高' : data.confidence === 'medium' ? '中' : '低';
    let html = `<span class="tsheet-k">判定</span> <span class="tsheet-status-badge">${label}</span>`
      + ` <span class="tsheet-k">置信度</span> ${confLabel}`;
    if (data.reason) html += ` <span class="tsheet-reason">— ${escapeHtml(data.reason)}</span>`;
    const ev = data.evidence || {};
    const flags = [];
    if (ev.multi_driver) flags.push('多驱动并列（不同 always/assign）');
    if (ev.delay) flags.push('带 #延迟的赋值');
    if (flags.length) html += ` <span class="tsheet-warn">⚠ ${escapeHtml(flags.join(' · '))}</span>`;
    st.innerHTML = html;
    list.appendChild(st);
  }

  // ---- v0.32.0: two-phase trace — static jump first, waveform refines.
  // When the dynamic replay says a DIFFERENT statement actually ran but the
  // refinement arrived too late (or the user already moved), we did not steal
  // the viewport; offer an explicit jump here instead.
  if (data.refine && data.refine.different && !data.refine.applied && data.best) {
    const rf = document.createElement('div');
    rf.className = 'tsheet-trans tsheet-refine';
    const sb = data.refine.static_best || {};
    rf.innerHTML = `<span class="tsheet-k">按波形细化</span> <span class="tsheet-warn">最近一次变化实际由 <code>${escapeHtml(String(data.best.file || ''))}:${data.best.line}</code> 产生（当前停留在静态候选 ${Number(sb.line) || '—'} 行）</span>`
      + ' <button class="mini-btn tsheet-apply-refine" type="button">跳到实际执行的赋值</button>';
    rf.querySelector('.tsheet-apply-refine').addEventListener('click', () => {
      const s = source();
      if (s && typeof s._applyRefine === 'function') s._applyRefine(data);
    });
    list.appendChild(rf);
  }

  // ---- notes (no change at cursor / signal not in waveform / static fallback)
  for (const note of (data.notes || [])) {
    if (!note) continue;
    const n = document.createElement('div');
    n.className = 'tsheet-trans tsheet-note';
    n.innerHTML = `<span class="tsheet-k">提示</span> ${escapeHtml(note)}`;
    list.appendChild(n);
  }

  // ---- port / instance driver chain (input port → parent connection → child output …)
  if (Array.isArray(data.chain) && data.chain.length) {
    const ch = document.createElement('div');
    ch.className = 'tsheet-trans tsheet-chain';
    let html = '<span class="tsheet-k">驱动链</span> ';
    for (const hop of data.chain) {
      const kind = hop.kind === 'output-port' ? '输出端口' : '输入端口';
      const via = hop.kind === 'output-port'
        ? `由子实例 <code>${escapeHtml(hop.instance || '')}</code>（${escapeHtml(hop.module || '')}）的${kind} <code>${escapeHtml(hop.port || '')}</code> 驱动`
        : `由父模块实例化连接 <code>.${escapeHtml(hop.port || '')} (${escapeHtml(hop.expr || '')})</code> 驱动`;
      html += `<span class="tsheet-chain-step">↳ <code>${escapeHtml(hop.from || '')}</code> ${via} → <code>${escapeHtml(hop.to || '')}</code>`
        + (hop.file ? ` <span class="tsheet-k">@ ${escapeHtml(hop.file)}:${hop.line}</span>` : '') + '</span>';
    }
    ch.innerHTML = html;
    list.appendChild(ch);
  }

  // ---- focus signal transition
  const focusSig = sigs.find((s) => s && best && s.path === best.signal_path) || sigs[0] || null;
  if (focusSig && focusSig.transition) {
    const tr = document.createElement('div');
    tr.className = 'tsheet-trans';
    const trn = focusSig.transition;
    const tstr = tick != null ? fmtTime(tick, ts) : '';
    if (trn.t != null && trn.prev != null && String(trn.prev) !== String(trn.next)) {
      tr.innerHTML = `<span class="tsheet-k">${staticMode ? '信号' : '最近变化'}</span> <code>${escapeHtml(focusSig.path)}</code> `
        + `<span class="tsheet-val">${escapeHtml(String(trn.prev))}</span> <span class="tsheet-arrow">→</span> <span class="tsheet-val tsheet-new">${escapeHtml(String(trn.next))}</span> @ <code>${fmtTime(trn.t, ts)}</code>`
        + (trn.t !== tick ? ` <span class="tsheet-k">（游标 A = ${escapeHtml(tstr)} 在此之后 ${fmtTime(Math.max(0, trn.dt || 0), ts)}）</span>` : '');
    } else {
      tr.innerHTML = `<span class="tsheet-k">信号</span> <code>${escapeHtml(focusSig.path)}</code> = <span class="tsheet-val">${escapeHtml(String(focusSig.value != null ? focusSig.value : '—'))}</span>`
        + ` <span class="tsheet-k">— ${staticMode ? '没有可用波形跳变 → 已定位到第一个赋值' : '游标 A 之前没有数值跳变 → 已定位到第一个赋值'}</span>`;
    }
    list.appendChild(tr);
  }

  // ---- candidate statements (grouped per signal, then by driver process)
  // v0.33.0 (GPT-6.3-Astra): a driver list grouped per always/initial block
  // (or per continuous assign), with the waveform verdict on each write:
  //   ● 实际执行 / ✓ 匹配 / ✗ 未生效 / ○ 候选 · ? 未知
  // Order never changes with the waveform verdict — only the marks do.
  for (const sg of sigs) {
    if (!sg.origins || !sg.origins.length) {
      const grp = document.createElement('div');
      grp.className = 'tsheet-group tsheet-empty-group';
      grp.innerHTML = `<div class="tsheet-group-head"><code>${escapeHtml(sg.path)}</code> <span class="tsheet-k">${sg.width != null ? sg.width + ' bit · ' : ''}没有找到该信号的赋值语句</span></div>`;
      list.appendChild(grp);
      continue;
    }
    const grp = document.createElement('div');
    grp.className = 'tsheet-group';
    const head = document.createElement('div');
    head.className = 'tsheet-group-head';
    const trn = sg.transition || {};
    head.innerHTML = `<code>${escapeHtml(sg.path)}</code> <span class="tsheet-k">${sg.width != null ? sg.width + ' bit' : ''}</span>`
      + (trn.prev != null && trn.prev !== trn.next ? ` <span class="tsheet-k">过渡</span> <span class="tsheet-val">${escapeHtml(String(trn.prev))}</span> → <span class="tsheet-val tsheet-new">${escapeHtml(String(trn.next))}</span> @ <code>${trn.t != null ? fmtTime(trn.t, ts) : '—'}</code>` : '')
      + (staticMode
        ? ` <span class="tsheet-count">${sg.origin_count || 0} 个赋值语句 · 等待波形细化</span>`
        : ` <span class="tsheet-count">${sg.origin_count || 0} 个赋值语句 · ${sg.match_count || 0} 个已执行</span>`);
    grp.appendChild(head);

    // group by driver: one always/initial block = one group (stable order of
    // first appearance); continuous assigns / declarations are each their own.
    const drivers = [];
    const dmap = new Map();
    for (const o of sg.origins) {
      const bl = o.block_line != null ? Number(o.block_line) : null;
      const key = bl != null ? `proc:${bl}` : `cont:${o.order != null ? o.order : (o.line + ':' + o.col)}`;
      let d = dmap.get(key);
      if (!d) {
        d = { key, block: o.block || '', blockLine: bl, clocked: !!o.block_clocked, origins: [] };
        dmap.set(key, d);
        drivers.push(d);
      }
      d.origins.push(o);
    }
    for (const d of drivers) {
      let cardsHost = grp;
      if (drivers.length > 1 || d.block) {
        const dw = document.createElement('div');
        dw.className = 'tsheet-driver' + (d.block ? ' tsheet-driver-proc' : ' tsheet-driver-cont');
        dw.dataset.blockLine = d.blockLine != null ? String(d.blockLine) : '';
        const dh = document.createElement('div');
        dh.className = 'tsheet-driver-head';
        dh.innerHTML = (d.block
          ? `<span class="tsheet-driver-mark" aria-hidden="true">▾</span> <code>${escapeHtml(d.block)}</code>${d.clocked ? ' <span class="tsheet-k">时序</span>' : ' <span class="tsheet-k">组合</span>'}`
            + `<span class="tsheet-k tsheet-driver-loc">L${d.blockLine}</span> <span class="tsheet-k">· ${d.origins.length} 处写入</span>`
          : `<span class="tsheet-driver-mark" aria-hidden="true">▾</span> <span class="tsheet-k">独立驱动（assign / 声明初始化）</span> <span class="tsheet-k">· ${d.origins.length} 处</span>`);
        dw.appendChild(dh);
        cardsHost = document.createElement('div');
        cardsHost.className = 'tsheet-driver-cards';
        dw.appendChild(cardsHost);
        grp.appendChild(dw);
      }
      for (const o of d.origins) {
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'tsrc' + (o.match ? ' is-match' : '') + (o.active === true ? ' is-active' : '') + (o.active === false ? ' is-inactive' : '') + (o.executed ? ' is-executed' : '');
        if (best && best.origin_id === o.id) card.classList.add('is-best');
        card.dataset.file = o.file; card.dataset.line = String(o.line); card.dataset.col = String(o.col ?? '');
        card.dataset.endCol = String(o.end_col ?? ''); card.dataset.originId = o.id;
        card.dataset.blockLine = d.blockLine != null ? String(d.blockLine) : '';
        const badge = o.executed
          ? (best && best.origin_id === o.id ? '★ 已执行 · 最近变化' : '✓ 已执行')
          : (blockJump ? '● 写入'
            : (staticMode && o.static_primary) ? '★ 第一个赋值'
              : (o.active === false ? '✗ 未生效' : (o.match ? '✓ 匹配' : '候选')));
        const conds = (o.conds || []).map((c) => {
          const ok = c.ok === true ? '✓ 成立' : c.ok === false ? '✗ 不成立' : '? 未知';
          return `<span class="tsrc-cond ${c.ok === true ? 'ok' : c.ok === false ? 'no' : 'unk'}">${c.negate ? 'else ' : 'if '}<code>${escapeHtml(c.text)}</code> ${ok}</span>`;
        }).join(' ');
        const kindLabel = o.kind === 'nonblocking' ? '非阻塞赋值' : o.kind === 'blocking' ? '阻塞赋值' : o.kind === 'continuous' ? '连续赋值 assign' : o.kind === 'decl' ? '声明初始化' : (o.kind === 'port-connection' ? '端口连接' : (o.kind || '赋值'));
        const rhsTxt = o.rhs_known ? `RHS = ${escapeHtml(String(o.rhs_value))}` : (o.kind === 'port-connection' ? '端口连接表达式' : 'RHS 无法用已加载波形求值');
        card.innerHTML = '<span class="tsrc-top">'
          + `<span class="tsrc-badge ${o.executed || o.match ? 'is-match' : ''}${blockJump && !o.executed ? ' is-static-write' : ''}">${badge}</span>`
          + `<span class="tsrc-loc"><code>${escapeHtml(o.file)}:${o.line}:${o.col}</code></span>`
          + `<span class="tsrc-op">${escapeHtml(o.op || '=')}</span>`
          + `<span class="tsrc-rhs">${rhsTxt}</span>`
          + '</span>'
          + `<span class="tsrc-stmt"><code>${escapeHtml(o.stmt_text || o.line_text || '')}</code></span>`
          + `<span class="tsrc-meta">${o.block ? `<span class="tsrc-block">${escapeHtml(o.block)}</span>` : ''}<span class="tsrc-kind">${escapeHtml(kindLabel)}</span>${conds}</span>`
          + `<span class="tsrc-reasons">${(o.reasons || []).map((r) => escapeHtml(r)).join(' · ')}</span>`;
        card.title = '点击跳转到该赋值语句';
        cardsHost.appendChild(card);
      }
    }
    list.appendChild(grp);
  }
  if (origins.length > 1) {
    const note = document.createElement('div');
    note.className = 'tsheet-multi';
    note.textContent = blockJump
      ? `同一 always 块内有 ${origins.length} 处写入（${executed} 个已执行）——已跳到 always 块头并高亮全部写入；波形回放会再细化到实际执行的那条，点任意候选可跳转：`
      : (staticMode
        ? `共 ${origins.length} 个赋值候选（静态启发式，等待波形细化）——已跳到第一个赋值；其余候选如下，点击可跳转：`
        : `共 ${origins.length} 个赋值候选（${executed} 个已执行）——已跳到最近一次数值变化对应的赋值语句；其余候选如下，点击可跳转：`);
    list.appendChild(note);
  }
}

async function trackSelectedRow() {
  const row = selectedRow();
  const w = wave();
  if (!row || !w) { toast('请先在波形区点选一行（作为要追踪的信号）', 'info'); return; }
  if (row.expr) { toast('派生信号没有源码位置', 'info'); return; }
  const s = source();
  if (!s || typeof s.traceDataAt !== 'function') { toast('源码面板尚未就绪', 'warn'); return; }
  if (w.cursor == null) { toast('请先在波形上设置游标 A', 'info'); return; }
  const sig = row.sig || {};
  const m = /^(.*)\[(\d+)\]$/.exec(sig.name || '');
  const base = m ? m[1] : sig.name;
  const src = sig.src || {};
  showSheet('trace');
  try {
    // the 信号追踪 sheet is the surface here → no modal popup for this entry point
    const res = await s.traceDataAt({ text: base, file: src.file || '', line: src.line || 0, col: src.col || 0, tick: w.cursor, signalPath: sig.path, signalName: base, openModal: false });
    // the 信号追踪 sheet is the surface here: if the trace flow popped the modal
    // (multi-origin), close it again — the same candidate list is already here.
    if (res && res.multi && s.traceModal && !s.traceModal.hidden && typeof s.closeTraceModal === 'function') {
      try { s.closeTraceModal({ restoreFocus: false }); } catch { /* ignore */ }
    }
    if (!res || !res.data || !res.data.best) toast('未找到该信号在游标处的数据来源（已显示全部候选/出处）', 'info', { timeout: 3200 });
  } catch (err) {
    toast(`数据追踪失败：${(err && err.message) || err}`, 'error');
  }
}

/* ========================================================================== */
/* Right sidebar: plain PowerShell terminal (v0.10)                            */
/*                                                                             */
/* v0.10: no splash card — opening the sidebar auto-starts a PowerShell        */
/* session; the panel is a normal dark terminal (output + inline prompt/input, */
/* Enter to run, ↑/↓ history, Ctrl+L clear). #term-start is now only a small   */
/* one-line failure / restart bar (with #term-start-btn as 重试 / 重新启动).     */
/* Kept ids: #side-close #side-new-window #term-stop #term-input #term-out     */
/*           #term-main #term-start #term-start-btn #term-cwd #term-status.    */
/* ========================================================================== */

const TERM_STARTING = '正在启动 PowerShell…';

/** Shorten a Windows cwd for the prompt: …\\examples\\counter (full path in title). */
function shortCwd(cwd) {
  const s = String(cwd || '').trim();
  if (!s) return '';
  const parts = s.split(/[\\/]+/).filter(Boolean);
  if (parts.length <= 2) return s;
  return '…\\' + parts.slice(-2).join('\\');
}

function buildSidebar() {
  const wbEl = $('#workbench');
  if (!wbEl || $('#side-panel')) return;
  const aside = document.createElement('aside');
  aside.id = 'side-panel';
  aside.className = 'side-panel';
  aside.hidden = true;
  aside.setAttribute('aria-label', '终端');
  aside.innerHTML = ''
    + '<div class="side-head">'
    + '  <div class="side-title"><span class="side-dot" id="side-term-dot" title="未运行"></span><span class="side-name">终端</span><span class="side-sub" id="side-term-sub">PowerShell</span><span class="term-status" id="term-status" role="status" aria-live="polite">已停止</span></div>'
    + '  <div class="side-tools">'
    + '    <button type="button" class="mini-btn side-btn" id="term-pty-toggle" title="切换到交互终端（ConPTY + xterm.js）：可在侧栏里直接运行 opencode / claude / vim / top 等全屏程序">交互终端</button>'
    + '    <button type="button" class="mini-btn side-btn" id="side-new-window" title="在独立的 PowerShell 窗口里打开（适合全屏 AI CLI / 交互式程序）">新窗口</button>'
    + '    <button type="button" class="mini-btn side-btn" id="term-stop" title="结束当前 PowerShell 会话" hidden>停止</button>'
    + '    <button type="button" class="tool-btn" id="side-close" title="关闭终端面板（终端进程保持运行）" aria-label="关闭终端面板"><svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.6 3.6l8.8 8.8M12.4 3.6l-8.8 8.8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg></button>'
    + '  </div>'
    + '</div>'
    + '<div class="side-body">'
    + '  <div class="term-main" id="term-main">'
    + '    <div class="term-out" id="term-out" role="log" aria-label="PowerShell 输出" tabindex="0"></div>'
    + '    <div class="term-pty" id="term-pty" hidden aria-label="交互终端（PTY）"></div>'
    + '    <div class="term-pty-bar" id="term-pty-bar" hidden><span class="term-start-msg" id="term-pty-msg"></span><button type="button" class="mini-btn term-retry" id="term-pty-retry">重试</button></div>'
    + '    <div class="term-start" id="term-start" hidden>'
    + '      <span class="term-start-msg" id="term-start-msg"></span>'
    + '      <button type="button" class="mini-btn term-retry" id="term-start-btn">重试</button>'
    + '    </div>'
    + '    <div class="term-input-row" id="term-input-row">'
    + '      <span class="term-prompt" id="term-prompt" aria-hidden="true">PS <span class="term-cwd" id="term-cwd" title="工作目录">—</span>&gt;</span>'
    + '      <input id="term-input" class="term-input" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" aria-label="PowerShell 命令输入" />'
    + '    </div>'
    + '  </div>'
    + '</div>';
  wbEl.appendChild(aside);
  ensureSideResizer();

  $('#side-close', aside).addEventListener('click', () => closeSide());
  $('#side-new-window', aside).addEventListener('click', () => openTermWindow());
  const ptyBtn = $('#term-pty-toggle', aside);
  if (ptyBtn) ptyBtn.addEventListener('click', () => { if (state.term.mode === 'pty') leavePtyMode(); else enterPtyMode(); });
  const ptyRetry = $('#term-pty-retry', aside);
  if (ptyRetry) ptyRetry.addEventListener('click', () => startPtyTerm());
  $('#term-start-btn', aside).addEventListener('click', () => startTerm());
  $('#term-stop', aside).addEventListener('click', () => stopTerm());
  const inp = $('#term-input', aside);
  inp.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); sendTermInput(); }
    else if (ev.key === 'ArrowUp') { ev.preventDefault(); histMove(1); }
    else if (ev.key === 'ArrowDown') { ev.preventDefault(); histMove(-1); }
    else if (ev.key === 'l' && ev.ctrlKey) { ev.preventDefault(); clearTermOut(); }
  });
  // clicking anywhere in the output focuses the prompt, like a real terminal
  const out = $('#term-out', aside);
  if (out) out.addEventListener('click', () => { const i = $('#term-input'); if (i && !$('#term-input-row').classList.contains('is-off')) i.focus(); });
  const cwd = defaultCwd();
  const cwdEl = $('#term-cwd', aside);
  if (cwdEl) { cwdEl.textContent = shortCwd(cwd); cwdEl.title = cwd; }
}

function defaultCwd() {
  const a = app();
  const r = (a && a.session && a.session.run) || {};
  return r.project_dir || r.run_dir || '(项目目录)';
}

/** Header status: dot (green = running / grey = stopped / red = error) + hidden text for a11y/tests. */
function termStatus(text, kind = '') {
  const el = $('#term-status');
  if (el) { el.textContent = text; el.className = 'term-status ' + kind; }
  const dot = $('#side-term-dot');
  if (dot) { dot.className = 'side-dot ' + (kind === 'ok' ? 'is-ok' : kind === 'err' ? 'is-err' : ''); dot.title = text || ''; }
  const stop = $('#term-stop'); if (stop) stop.hidden = kind !== 'ok';
  const row = $('#term-input-row'); if (row) row.classList.toggle('is-off', kind !== 'ok');
  const prompt = $('#term-prompt'); if (prompt) prompt.classList.toggle('is-off', kind !== 'ok');
  const inp = $('#term-input');
  if (inp) inp.placeholder = kind === 'ok' ? '' : (kind === 'err' ? '启动失败 — 按 Enter 重试' : '会话已结束 — 按 Enter 重新启动');
}

function appendTermText(text, cls = '') {
  const out = $('#term-out');
  if (!out || !text) return;
  const span = document.createElement('span');
  if (cls) span.className = cls;
  span.textContent = text;
  out.appendChild(span);
  // cap DOM size
  while (out.textContent.length > 300000 && out.firstChild) out.removeChild(out.firstChild);
  out.scrollTop = out.scrollHeight;
}

/** Echo of the submitted command, terminal style: blue prompt + white command. */
function appendTermEcho(cmd) {
  const out = $('#term-out');
  if (!out) return;
  const line = document.createElement('span');
  line.className = 'term-echo';
  const t = state.term;
  const p = document.createElement('span'); p.className = 'term-echo-p'; p.textContent = `PS ${shortCwd(t.cwd) || ''}> `;
  line.appendChild(p);
  line.appendChild(document.createTextNode(cmd + '\n'));
  out.appendChild(line);
  out.scrollTop = out.scrollHeight;
}

function clearTermOut() {
  const out = $('#term-out');
  if (out) out.textContent = '';
}

/** Small inline restart bar under the output (not a splash card). */
function showTermRetry(msg, label) {
  const start = $('#term-start');
  if (!start) return;
  start.hidden = false;
  const m = $('#term-start-msg'); if (m) m.textContent = msg || '';
  const b = $('#term-start-btn'); if (b) { b.disabled = false; b.textContent = label || '重试'; }
}
function hideTermRetry() {
  const start = $('#term-start'); if (start) start.hidden = true;
}
function dropStartingLines() {
  $$('#term-out .term-starting').forEach((n) => { if (n.parentNode) n.parentNode.removeChild(n); });
}

async function startTerm() {
  const t = state.term;
  if (t.starting) return;
  if (t.id && t.alive) {
    termStatus('运行中', 'ok');
    const p = $('#side-panel'); if (p && p.hidden) openSide();
    return;
  }
  const a = api();
  if (!a) { showTermRetry('终端服务不可用', '重试'); termStatus('启动失败', 'err'); return; }
  t.starting = true;
  const main = $('#term-main'); if (main) main.hidden = false;
  hideTermRetry();
  const btn = $('#term-start-btn'); if (btn) btn.disabled = true;
  dropStartingLines();
  appendTermText(TERM_STARTING + '\n', 'term-sys term-starting');
  termStatus('正在启动', '');
  try {
    const res = await a.termStart();
    if (!res || !res.ok) throw new Error((res && res.error) || '启动失败');
    t.id = res.id; t.since = 0; t.alive = true; t.cwd = res.cwd || defaultCwd(); t.shell = res.shell || 'powershell';
    dropStartingLines();
    const cwdEl = $('#term-cwd'); if (cwdEl) { cwdEl.textContent = shortCwd(t.cwd); cwdEl.title = t.cwd; }
    termStatus('运行中', 'ok');
    startTermPoll();
    setTimeout(() => { const i = $('#term-input'); if (i && state.sideOpen) i.focus(); }, 60);
  } catch (err) {
    t.starting = false; t.id = null; t.alive = false;
    dropStartingLines();
    const msg = String((err && err.message) || err || '未知错误');
    appendTermText(`启动 PowerShell 失败：${msg}\n`, 'term-err');
    termStatus('启动失败', 'err');
    showTermRetry('启动失败', '重试');
  } finally {
    t.starting = false;
    const b = $('#term-start-btn'); if (b) b.disabled = false;
  }
}

function startTermPoll() {
  const t = state.term;
  if (t.timer) clearInterval(t.timer);
  t.timer = setInterval(pollTerm, 260);
}

async function pollTerm() {
  const t = state.term;
  if (!t.id || !api() || t.polling) return;
  if ($('#side-panel') && $('#side-panel').hidden) return; // paused while sidebar closed
  const pid = t.id;
  t.polling = true;
  try {
    const res = await api().termOutput(pid, t.since);
    if (!res || !res.ok) return;
    if (t.id !== pid) return; // stopped / restarted while the request was in flight
    if (res.text) appendTermText(res.text);
    if (typeof res.next === 'number') t.since = res.next;
    if (t.alive && !res.alive) {
      t.alive = false; t.id = null;
      if (t.timer) { clearInterval(t.timer); t.timer = 0; }
      appendTermText(`\n[PowerShell 会话已结束${res.exit_code != null ? `（exit ${res.exit_code}）` : ''}]\n`, 'term-sys');
      termStatus('已退出', '');
      showTermRetry('会话已结束', '重新启动');
    }
  } catch { /* ignore transient errors */ } finally { t.polling = false; }
}

function histMove(dir) {
  // dir = +1 → ArrowUp (older), -1 → ArrowDown (newer); t.hi = -1 means "not browsing"
  const t = state.term;
  const inp = $('#term-input');
  if (!inp || !t.history.length) return;
  if (dir > 0) {
    t.hi = t.hi < 0 ? t.history.length - 1 : Math.max(0, t.hi - 1);
  } else {
    if (t.hi < 0) return;
    t.hi += 1;
    if (t.hi >= t.history.length) { t.hi = -1; inp.value = ''; return; }
  }
  inp.value = t.history[t.hi];
}

/**
 * v0.13: commands that need a real TTY.  Typing one of these in the plain
 * (line-mode) terminal automatically hands over to the interactive terminal
 * (ConPTY + xterm.js) and runs it there — the line-mode PowerShell has pipes
 * instead of a TTY and such programs would just sit there with no output.
 */
const TUI_CMD_RE = /^\s*(?:"[^"]*\\|'[^']*\\|\S*\\)?\s*(opencode|claude|codex|gemini|aider|goose|crush|qwen|kimi|droid|amp|vim?|nvim|nano|emacs|less|more|man|top|htop|btop|tmux|screen|ssh|sftp|python|python3|ipython|node|irb|pwsh|powershell|cmd|wsl|gitui|lazygit|lazydocker|k9s|mc|ranger|fzf|open|explorer)\b/i;

/* ----------------------- v0.13 interactive terminal (PTY) ----------------- */

let termXtermBoot = null;

/** Lazily load the vendored xterm.js and create the emulator inside #term-pty. */
async function ensureXterm() {
  const t = state.term;
  if (t.xterm) return t;
  if (termXtermBoot) return termXtermBoot;
  termXtermBoot = (async () => {
    injectCss('/src/vendor/xterm/xterm.css');
    const { Terminal } = await import('/src/vendor/xterm/xterm.mjs');
    const { FitAddon } = await import('/src/vendor/xterm/addon-fit.mjs');
    const host = document.getElementById('term-pty');
    const term = new Terminal({
      cursorBlink: true,
      cursorStyle: 'bar',
      fontSize: 12.5,
      lineHeight: 1.25,
      fontFamily: '"Cascadia Mono", "JetBrains Mono", Consolas, "Liberation Mono", monospace',
      allowTransparency: false,
      scrollback: 8000,
      theme: {
        background: '#1e1e1e', foreground: '#cccccc', cursor: '#cccccc', cursorAccent: '#1e1e1e',
        selectionBackground: 'rgba(94, 230, 168, 0.28)',
        black: '#1e1e1e', red: '#f14c4c', green: '#3fb950', yellow: '#e5c07b', blue: '#569cd6',
        magenta: '#c586c0', cyan: '#4ec9b0', white: '#d4d4d4',
        brightBlack: '#6e7681', brightRed: '#f85149', brightGreen: '#56d364', brightYellow: '#f2cc60',
        brightBlue: '#79b8ff', brightMagenta: '#d2a8ff', brightCyan: '#56d4dd', brightWhite: '#ffffff',
      },
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host);
    // v0.15.0: whole-pixel row height (no 1px seam / scanline artifacts at 125%/150% DPI)
    setTimeout(() => { try { tuneXtermLineHeight(); } catch { /* ignore */ } }, 0);
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => { try { tuneXtermLineHeight(); } catch { /* ignore */ } }).catch(() => {});
    }
    term.onData((d) => {
      const st = state.term;
      if (st.mode === 'pty' && st.ptyId && api()) { try { api().termInput(st.ptyId, d, undefined, true).catch(() => {}); } catch { /* ignore */ } }
    });
    term.onResize(({ cols, rows }) => {
      const st = state.term;
      if (st.mode === 'pty' && st.ptyId && api()) { try { api().termResize(st.ptyId, cols, rows).catch(() => {}); } catch { /* ignore */ } }
    });
    t.xterm = term; t.fitAddon = fit;
    return t;
  })().catch((err) => { termXtermBoot = null; throw err; });
  return termXtermBoot;
}

/**
 * v0.23.0: xterm metrics tuning — TUI block/box characters must fill the cell.
 *
 * xterm.js draws each row at floor(charHeightDevice * lineHeight) device px and
 * requires lineHeight >= 1.  The browser's canvas-measured "font box" height is
 * rounded UP to whole device px, so at fractional Windows scaling the row ends
 * up taller than the Cascadia Mono block glyphs actually paint:
 *   DPR 1.75, 12.5px: row 27 dev (15.43 CSS) vs block ink 15 CSS → 1px seam
 *   between every row of opencode's logo / borders (v0.22 got it down from
 *   "one line on, one line off" to this last seam, but it was still visible).
 *
 * The robust fix is to also pick the FONT SIZE: choose one whose natural line
 * box is an exact whole number of both CSS and device pixels and whose block
 * glyph ink is at least that tall, then set lineHeight = 1 so the row equals it.
 *   DPR 1.00 → 12.5px: box 15 CSS = 15 dev, ink 15 CSS  (no change)
 *   DPR 1.25 → 13.5px: box 16 CSS = 20 dev, ink 17 CSS
 *   DPR 1.50 → 13.5px: box 16 CSS = 24 dev, ink 17 CSS
 *   DPR 1.75 → 13.5px: box 16 CSS = 28 dev, ink 17 CSS
 *   DPR 2.00 → 12.5px: box 15 CSS = 30 dev, ink 15 CSS  (no change)
 *   DPR 2.25 → 13.5px: box 16 CSS = 36 dev, ink 17 CSS
 * Falls back to the v0.22 whole-pixel tight lineHeight when no size qualifies.
 */
const XTERM_FONT_DEFAULT = 12.5;
const XTERM_FONT_FRACTIONAL = 14;   // v0.23.0: TUI block glyphs fill the 16 CSS px row at fractional DPRs

/**
 * v0.23.0: pick the xterm font size so TUI block/box glyphs (█ ▀ ▄ ┃ …) fill the
 * row exactly — otherwise a 1px background seam appears between every row of
 * opencode's logo / borders.
 *
 * xterm.js draws rows at floor(charHeightDevice * lineHeight) and requires
 * lineHeight >= 1.  The browser's canvas font-box height is rounded UP to whole
 * device px.  At integer DPR (100%, 200%, 300%) the default 12.5px font gives a
 * 15 CSS px row whose block ink (15 CSS px) exactly fills it — no change.
 * At fractional Windows scaling (125 / 150 / 175 / 225 / 250 / 275%) the
 * rounded-up row (e.g. 23 or 28 device px) is 1–2 device px taller than what
 * Cascadia Mono's block glyphs actually rasterize to, so every TUI row gets a
 * seam.  Measured against real full-block rows: 13.5px helps at 175%/125% but
 * still seams at 150%/200%/225%, while **14px** (font box 16 CSS px, integer in
 * both CSS and device px for every quarter-step DPR) fills the row at ALL
 * fractional DPRs tested (1.25, 1.5, 1.75, 2.25, 2.5, 2.75; 1.0–3.0 overall).
 *
 * So: integer DPR → keep 12.5px; fractional DPR → 14px.  lineHeight stays 1.
 * If the DPR is not a quarter step (exotic zoom), the font is still 14px and
 * the row remains the whole-pixel ceil(); only a rare sub-pixel DPR could still
 * show a seam.
 */
function pickXtermFontSize(dpr) {
  const frac = Math.abs(dpr - Math.round(dpr)) > 0.01;
  return frac ? XTERM_FONT_FRACTIONAL : XTERM_FONT_DEFAULT;
}

function tuneXtermLineHeight() {
  const t = state.term;
  const x = t.xterm;
  if (!x || !t.fitAddon) return;
  try {
    const dpr = window.devicePixelRatio || 1;
    const fs = pickXtermFontSize(dpr);
    let changed = false;
    if (Math.abs((x.options.fontSize || 0) - fs) > 0.001) { x.options.fontSize = fs; changed = true; }
    if (Math.abs((x.options.lineHeight || 0) - 1) > 0.0005) { x.options.lineHeight = 1; changed = true; }
    t._fsTuned = fs;
    t._lhTuned = 1;
    if (changed) {
      try { t.fitAddon.fit(); } catch { /* ignore */ }
      if (x.cols && x.rows) { t.ptyCols = x.cols; t.ptyRows = x.rows; }
    }
  } catch { /* ignore */ }
}

function fitPty() {
  const t = state.term;
  const host = document.getElementById('term-pty');
  if (!t.xterm || !t.fitAddon || !host || host.hidden) return;
  try {
    tuneXtermLineHeight();
    t.fitAddon.fit();
    if (t.xterm.cols && t.xterm.rows) { t.ptyCols = t.xterm.cols; t.ptyRows = t.xterm.rows; }
  } catch { /* ignore */ }
}

function setTermMode(mode) {
  const t = state.term;
  t.mode = mode === 'pty' ? 'pty' : 'line';
  const pty = $('#term-pty'); if (pty) pty.hidden = t.mode !== 'pty';
  const out = $('#term-out'); if (out) out.hidden = t.mode === 'pty';
  const row = $('#term-input-row'); if (row) row.hidden = t.mode === 'pty';
  const retry = $('#term-start'); if (retry && t.mode === 'pty') retry.hidden = true;
  const bar = $('#term-pty-bar'); if (bar && t.mode !== 'pty') bar.hidden = true;
  const btn = $('#term-pty-toggle');
  if (btn) {
    btn.textContent = t.mode === 'pty' ? '普通终端' : '交互终端';
    btn.classList.toggle('is-active', t.mode === 'pty');
    btn.title = t.mode === 'pty'
      ? '回到普通终端（行模式：Type a command, press Enter）'
      : '切换到交互终端（ConPTY + xterm.js）：可在侧栏里直接运行 opencode / claude / vim / top 等全屏程序';
  }
  const main = $('#term-main'); if (main) main.hidden = false;
}

function showPtyBar(msg, label) {
  const bar = $('#term-pty-bar'); if (!bar) return;
  bar.hidden = false;
  const m = $('#term-pty-msg'); if (m) m.textContent = msg || '';
  const b = $('#term-pty-retry'); if (b) { b.disabled = false; b.textContent = label || '重试'; }
}
function hidePtyBar() { const bar = $('#term-pty-bar'); if (bar) bar.hidden = true; }

function stopPtyPoll() {
  const t = state.term;
  if (t.ptyTimer) { clearInterval(t.ptyTimer); t.ptyTimer = 0; }
}
function startPtyPoll() {
  const t = state.term;
  stopPtyPoll();
  t.ptyTimer = setInterval(pollPty, 80);
}

async function pollPty() {
  const t = state.term;
  if (!t.ptyId || !api() || t.ptyPolling || t.mode !== 'pty') return;
  if ($('#side-panel') && $('#side-panel').hidden) return;
  const pid = t.ptyId;
  t.ptyPolling = true;
  try {
    const res = await api().termOutput(pid, t.ptySince);
    if (!res || !res.ok) return;
    if (t.ptyId !== pid) return;
    if (res.b64 && t.xterm) {
      try {
        const bin = atob(res.b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        t.xterm.write(bytes);
      } catch { if (res.text) t.xterm.write(res.text); }
    } else if (res.text && t.xterm) t.xterm.write(res.text);
    if (typeof res.next === 'number') t.ptySince = res.next;
    if (t.ptyAlive && !res.alive) {
      t.ptyAlive = false; t.ptyId = null;
      stopPtyPoll();
      try { t.xterm.write('\r\n\x1b[90m[会话已结束' + (res.exit_code != null ? '（exit ' + res.exit_code + '）' : '') + ']\x1b[0m\r\n'); } catch { /* ignore */ }
      termStatus('已退出', '');
      showPtyBar('交互终端会话已结束', '重新启动');
    }
  } catch { /* ignore transient errors */ } finally { t.ptyPolling = false; }
}

async function startPtyTerm(autoCmd = '') {
  const t = state.term;
  if (t.ptyStarting) return;
  if (t.ptyId && t.ptyAlive) {
    if (autoCmd) { try { await api().termInput(t.ptyId, autoCmd + '\r', undefined, true); } catch { /* ignore */ } }
    return;
  }
  const a = api();
  if (!a) { showPtyBar('终端服务不可用', '重试'); return; }
  t.ptyStarting = true;
  hidePtyBar();
  termStatus('正在启动', '');
  try {
    await ensureXterm();
    setTermMode('pty');
    fitPty();
    // v0.14.8: start the PTY with the REAL xterm grid (cols/rows).  Before this
    // the PTY had a hard-coded 100x28 while xterm rendered e.g. 90x24 →
    // full-screen TUIs (opencode) wrapped at the wrong column and looked
    // misaligned ("错行").
    const size = { cols: t.xterm.cols || 100, rows: t.xterm.rows || 28 };
    const res = await a.termStart(null, undefined, 'pty', size);
    if (!res || !res.ok) throw new Error((res && res.error) || '启动失败');
    t.ptyId = res.id; t.ptySince = 0; t.ptyAlive = true;
    t.ptyCwd = res.cwd || defaultCwd();
    t.ptyCols = res.cols || size.cols; t.ptyRows = res.rows || size.rows;
    termStatus('运行中', 'ok');
    t.xterm.focus();
    startPtyPoll();
    // safety: if the fitted grid changed between measure and start, push it now
    if (t.xterm && (t.xterm.cols !== t.ptyCols || t.xterm.rows !== t.ptyRows)) {
      try { a.termResize(t.ptyId, t.xterm.cols, t.xterm.rows).catch(() => {}); } catch { /* ignore */ }
      t.ptyCols = t.xterm.cols; t.ptyRows = t.xterm.rows;
    }
    if (autoCmd) {
      // give PowerShell a moment to print its first prompt, then type the command
      setTimeout(async () => {
        try { if (t.ptyId && t.ptyAlive) await api().termInput(t.ptyId, autoCmd + '\r', undefined, true); } catch { /* ignore */ }
      }, 450);
    }
  } catch (err) {
    const msg = String((err && err.message) || err || '未知错误');
    termStatus('启动失败', 'err');
    try { if (t.xterm) t.xterm.write('\r\n\x1b[31m' + msg.replace(/[\r\n]/g, ' ') + '\x1b[0m\r\n'); } catch { /* ignore */ }
    showPtyBar('交互终端启动失败：' + msg, '重试');
  } finally {
    t.ptyStarting = false;
  }
}

/** Switch the sidebar to the interactive terminal; optional command to type there. */
async function enterPtyMode(autoCmd = '') {
  const t = state.term;
  // pause the line-mode polling while the pty view is shown (session stays alive)
  if (t.timer) { clearInterval(t.timer); t.timer = 0; }
  try {
    await ensureXterm();
  } catch (err) {
    toast('交互终端组件（xterm.js）加载失败：' + ((err && err.message) || err), 'error', { timeout: 4000 });
    return;
  }
  // a full-screen TUI needs room: widen the sidebar while in PTY mode
  if (t.sideW0 == null) t.sideW0 = state.sideW;
  if (state.sideW < 660) { state.sideW = 680; applySideWidth(); saveState(); }
  setTermMode('pty');
  fitPty();
  await startPtyTerm(autoCmd || '');
  setTimeout(fitPty, 120);
  setTimeout(fitPty, 420);
}

/** Back to the plain line-mode terminal: end the PTY session, resume polling. */
function leavePtyMode() {
  const t = state.term;
  stopPtyPoll();
  const pid = t.ptyId;
  t.ptyId = null; t.ptyAlive = false; t.ptySince = 0;
  if (pid && api()) { try { api().termStop(pid).catch(() => {}); } catch { /* ignore */ } }
  setTermMode('line');
  if (t.sideW0 != null) { state.sideW = t.sideW0; t.sideW0 = null; applySideWidth(); saveState(); }
  if (t.id && t.alive) { startTermPoll(); termStatus('运行中', 'ok'); setTimeout(() => { const i = $('#term-input'); if (i) i.focus(); }, 60); }
  else if (!t.starting) { startTerm(); }
  const w = wave(); if (w && w.scheduleDraw) setTimeout(() => { try { w.scheduleDraw(); } catch { /* ignore */ } }, 60);
}

async function sendTermInput() {
  const inp = $('#term-input');
  if (!inp) return;
  const cmd = inp.value;
  const t = state.term;
  if (cmd.trim() && TUI_CMD_RE.test(cmd.trim())) {
    // v0.13: a full-screen / interactive program → run it in the PTY terminal
    inp.value = '';
    if (cmd.trim()) { t.history.push(cmd); if (t.history.length > 100) t.history.shift(); }
    t.hi = -1;
    appendTermText('（交互式程序 → 已切到「交互终端」运行）\n', 'term-sys');
    await enterPtyMode(cmd.trim());
    return;
  }
  if (!t.id || !t.alive) {
    // a stopped / exited session: Enter starts a fresh one (same as the 重新启动 button)
    if (!t.starting) { appendTermText('正在重新启动 PowerShell…\n', 'term-sys term-starting'); await startTerm(); }
    return;
  }
  if (!api()) return;
  inp.value = '';
  if (cmd.trim()) { t.history.push(cmd); if (t.history.length > 100) t.history.shift(); }
  t.hi = -1;
  appendTermEcho(cmd);
  try {
    const res = await api().termInput(t.id, cmd);
    if (!res || !res.ok) { appendTermText(`[发送失败] ${(res && res.error) || ''}\n`, 'term-err'); }
  } catch (err) {
    appendTermText(`[发送失败] ${(err && err.message) || err}\n`, 'term-err');
  }
  setTimeout(pollTerm, 160);
}

async function stopTerm() {
  const t = state.term;
  if (t.timer) { clearInterval(t.timer); t.timer = 0; }
  if (t.ptyTimer) { clearInterval(t.ptyTimer); t.ptyTimer = 0; }
  const id = t.id;
  const ptyId = t.ptyId;
  t.id = null; t.since = 0; t.alive = false; t.starting = false; t.polling = false;
  t.ptyId = null; t.ptyAlive = false; t.ptySince = 0;
  if (id && api()) { try { await api().termStop(id); } catch { /* ignore */ } }
  if (ptyId && api()) { try { await api().termStop(ptyId); } catch { /* ignore */ } }
  termStatus('已停止', '');
  appendTermText('\n[PowerShell 会话已结束]\n', 'term-sys');
  if (t.mode === 'pty') {
    try { if (t.xterm) t.xterm.write('\r\n\x1b[90m[PowerShell 会话已结束]\x1b[0m\r\n'); } catch { /* ignore */ }
    showPtyBar('交互终端会话已结束', '重新启动');
  } else {
    showTermRetry('会话已结束', '重新启动');
  }
}

async function openTermWindow() {
  if (!api()) return;
  try {
    const res = await api().termWindow();
    if (res && res.ok) toast('已在独立窗口打开 PowerShell（工作目录：' + (res.cwd || '') + '）', 'success', { timeout: 2600 });
    else toast(`打开 PowerShell 窗口失败：${(res && res.error) || ''}`, 'error');
  } catch (err) { toast(`打开 PowerShell 窗口失败：${(err && err.message) || err}`, 'error'); }
}

/** v0.14.8: the sidebar may grow up to 960px but must leave room for the rest. */
function sideMaxW() {
  return Math.max(280, Math.min(960, Math.round(window.innerWidth - 520)));
}

let _sideFitRaf = 0;
/** After a sidebar width change: refit xterm (→ PTY resize) and redraw the wave. */
function scheduleSideFit() {
  if (_sideFitRaf) return;
  _sideFitRaf = requestAnimationFrame(() => {
    _sideFitRaf = 0;
    if (state.term.mode === 'pty') fitPty();
    const w = wave();
    if (w && w.scheduleDraw) { try { w.scheduleDraw(); } catch { /* ignore */ } }
  });
}

function setSideWidth(w) {
  state.sideW = Math.max(280, Math.min(sideMaxW(), Math.round(Number(w) || 440)));
  applySideWidth();
  saveState();
  scheduleSideFit();
}

function applySideWidth() {
  const wbEl = $('#workbench');
  if (!wbEl) return;
  wbEl.style.setProperty('--side-w', state.sideOpen ? `${state.sideW}px` : '0px');
  const rz = $('#side-resizer');
  if (rz) {
    rz.classList.toggle('is-on', !!state.sideOpen);
    rz.setAttribute('aria-hidden', state.sideOpen ? 'false' : 'true');
    rz.tabIndex = state.sideOpen ? 0 : -1;
  }
}

/** v0.14.8: drag the left edge of the sidebar to resize the terminal panel. */
function ensureSideResizer() {
  if ($('#side-resizer')) return;
  const wbEl = $('#workbench');
  if (!wbEl) return;
  const rz = document.createElement('div');
  rz.id = 'side-resizer';
  rz.className = 'side-resizer';
  rz.setAttribute('role', 'separator');
  rz.setAttribute('aria-orientation', 'vertical');
  rz.setAttribute('aria-label', '调整终端侧栏宽度（拖动，双击恢复默认）');
  rz.title = '拖动调整终端宽度 · 双击恢复默认 (440)';
  rz.tabIndex = -1;
  wbEl.appendChild(rz);
  let drag = null;
  rz.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    drag = { x: ev.clientX, w: state.sideW };
    rz.classList.add('is-dragging');
    try { rz.setPointerCapture(ev.pointerId); } catch { /* optional */ }
    ev.preventDefault();
  });
  rz.addEventListener('pointermove', (ev) => {
    if (!drag) return;
    setSideWidth(drag.w + (drag.x - ev.clientX));
  });
  const end = (ev) => {
    if (!drag) return;
    drag = null;
    rz.classList.remove('is-dragging');
    try { rz.releasePointerCapture(ev.pointerId); } catch { /* optional */ }
    scheduleSideFit();
  };
  rz.addEventListener('pointerup', end);
  rz.addEventListener('pointercancel', end);
  rz.addEventListener('dblclick', () => setSideWidth(440));
  rz.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); setSideWidth(state.sideW + 24); }
    else if (ev.key === 'ArrowRight') { ev.preventDefault(); setSideWidth(state.sideW - 24); }
    else if (ev.key === 'Home') { ev.preventDefault(); setSideWidth(280); }
    else if (ev.key === 'End') { ev.preventDefault(); setSideWidth(sideMaxW()); }
    else if (ev.key === 'Enter') { ev.preventDefault(); setSideWidth(440); }
  });
}

function openSide() {
  state.sideOpen = true;
  const p = $('#side-panel'); if (p) p.hidden = false;
  const b = $('#btn-side'); if (b) { b.classList.add('is-active'); b.setAttribute('aria-pressed', 'true'); }
  applySideWidth(); saveState();
  scheduleSideFit();
  const t = state.term;
  const main = $('#term-main'); if (main) main.hidden = false;
  if (t.mode === 'pty') {
    setTimeout(fitPty, 60);
    if (t.ptyId && t.ptyAlive) { startPtyPoll(); termStatus('运行中', 'ok'); }
    else if (!t.ptyStarting) startPtyTerm();
    return;
  }
  if (!t.id && !t.starting) {
    // v0.10: opening the terminal panel is the gesture — start PowerShell right away.
    hideTermRetry();
    termStatus('正在启动', '');
    startTerm();
  } else if (t.id && t.alive) {
    startTermPoll(); termStatus('运行中', 'ok');
  } else if (!t.starting) {
    termStatus('已停止', '');
    showTermRetry('会话已结束', '重新启动');
  }
  const w = wave();
  if (w && w.scheduleDraw) setTimeout(() => { try { w.scheduleDraw(); } catch { /* ignore */ } }, 80);
  if (t.alive) setTimeout(() => { const i = $('#term-input'); if (i) i.focus(); }, 60);
}
function closeSide() {
  state.sideOpen = false;
  const p = $('#side-panel'); if (p) p.hidden = true;
  const b = $('#btn-side'); if (b) { b.classList.remove('is-active'); b.setAttribute('aria-pressed', 'false'); }
  const t = state.term;
  if (t.timer) { clearInterval(t.timer); t.timer = 0; }
  if (t.ptyTimer) { clearInterval(t.ptyTimer); t.ptyTimer = 0; }
  applySideWidth(); saveState();
  scheduleSideFit();
  const w = wave();
  if (w && w.scheduleDraw) setTimeout(() => { try { w.scheduleDraw(); } catch { /* ignore */ } }, 80);
}
function toggleSide() { if (state.sideOpen) closeSide(); else openSide(); }

/* ========================================================================== */
/* Boot                                                                       */
/* ========================================================================== */

function updateLogBadge() {
  // app.js::renderLog() updates both dots (topbar one is gone since v0.10);
  // nothing to poll here — kept for boot-time initialisation only.
}

async function boot() {
  injectCss('/src/shell.css');
  loadState();
  // wait for app.js (aria-busy=false)
  for (let i = 0; i < 400; i++) {
    const appEl = document.getElementById('app');
    if (appEl && appEl.getAttribute('aria-busy') === 'false') break;
    await new Promise((r) => setTimeout(r, 80));
  }
  buildDock();
  buildSidebar();
  // v0.16.0: dock tab labels are created here (after app boot) → translate now
  try { const m = await import('./i18n.js'); m.applyStaticI18n(); } catch { /* ignore */ }
  // initial sheet
  const panel = $('#wave-panel');
  if (panel) panel.setAttribute('data-sheet', 'wave');
  applyWaveCollapsed(state.waveCollapsed);
  if (state.sideOpen) openSide(); else applySideWidth();
  try {
    window.addEventListener('resize', () => { if (state.sideOpen && state.sideW > sideMaxW()) { state.sideW = sideMaxW(); applySideWidth(); } if (state.term.mode === 'pty') fitPty(); });
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(() => { if (state.term.mode === 'pty') fitPty(); });
      const host = document.getElementById('term-pty');
      if (host) ro.observe(host);
    }
  } catch { /* ignore */ }
  // topbar state
  const bs = $('#btn-side');
  if (bs) { bs.classList.toggle('is-active', state.sideOpen); bs.setAttribute('aria-pressed', state.sideOpen ? 'true' : 'false'); bs.addEventListener('click', () => toggleSide()); }
  // wave row count badge + log dot follow app state
  setInterval(() => {
    updateWaveBadge();
    updateLogBadge();
    try { const w = wave(); const el = $('#dock-wave-badge'); if (el && w) el.textContent = `${w.rows.length} 行`; } catch { /* ignore */ }
  }, 400);
  updateWaveBadge();
  // prefetch compile info (for the badge) without switching sheets
  setTimeout(() => { refreshCompile(false).catch(() => {}); }, 400);
  window.__wavebridgeShell = {
    state,
    showSheet, toggleWave, toggleSide, openSide, closeSide,
    refreshCompile: () => refreshCompile(true),
    trackSelectedRow, updateTrace, onLogClosed, setStaticWriteNav,
    updateWaveBadge,
    term: { start: startTerm, stop: stopTerm, send: sendTermInput, window: openTermWindow,
            enterPty: enterPtyMode, leavePty: leavePtyMode },
    get selectedRow() { return selectedRow(); },
  };
  const w = wb();
  if (w) w.shell = window.__wavebridgeShell;
}

let _booted = false;
/** Called by app.js once the workbench is ready (idempotent). */
export function initShell(opts = {}) {
  if (_booted) return Promise.resolve();
  _booted = true;
  return boot().catch((e) => { console.error('[shell] boot failed', e); });
}
