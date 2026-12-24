// WaveBridge viewer — v0.7 multi-dimensional array view + X/Z legend.
//
// Loaded as a standalone ES module (see index.html). Self-contained on purpose:
// it only reads public globals (window.__wavebridge / window.__wavebridge.api)
// and injects its own DOM + stylesheet, so it does not depend on edits to
// app.js / wave.js.
//
// Backend: GET /api/arrays → {ok, arrays:[{key, scope, base, path, dims, shape,
//   width, count, complete, elements:[{id, path, name, idx, width, msb, lsb}]}]}
// Values at the cursor: POST /api/wave/sample {ids, times:[cursor]} → {values:{id:[raw]}}
import { fmtTime, formatValue, valueAt, unknownKind } from './util.js';

const $ = (sel, root = document) => root.querySelector(sel);

const state = {
  arrays: [],
  groupKey: null,
  open: false,
  cursor: null,
  values: Object.create(null),   // element id -> raw bits at cursor
  added: new Set(),              // wave rows (paths) present in the waveform
  lastFetch: 0,
  fetching: false,
  fetchSeq: 0,
  xCount: 0,
  zCount: 0,
};

function getWave() {
  try { return window.__wavebridge && window.__wavebridge.app && window.__wavebridge.app.wave; } catch { return null; }
}
function getApi() {
  try { return window.__wavebridge && window.__wavebridge.api; } catch { return null; }
}
function toast(msg, kind = 'info') {
  try {
    const w = getWave();
    if (w && typeof w.toast === 'function') { w.toast(msg, kind, { timeout: 2200, key: 'array-panel' }); return; }
  } catch { /* ignore */ }
}

function injectCss(href) {
  if (document.querySelector(`link[data-wb-css="${href}"]`)) return;
  const l = document.createElement('link');
  l.rel = 'stylesheet';
  l.href = href;
  l.dataset.wbCss = href;
  document.head.appendChild(l);
}

/* ----------------------------- X/Z legend ------------------------------- */

function addLegend() {
  const status = $('.wave-status');
  if (!status || $('#xz-legend')) return;
  const spacer = $('.sb-spacer', status);
  const legend = document.createElement('span');
  legend.className = 'xz-legend';
  legend.id = 'xz-legend';
  legend.setAttribute('role', 'group');
  legend.setAttribute('aria-label', 'X / Z 图例（当前游标处）');
  legend.innerHTML = ''
    + '<span class="xz-item xz-x" title="X：未知 / 亚稳态（4 态仿真，如未初始化寄存器、亚稳态采样、含 x 的位）— 画布上为红色斜纹">'
    + '<i class="xz-swatch xz-swatch-x"></i>X 未知/亚稳态<span class="xz-count" id="xz-count-x"></span></span>'
    + '<span class="xz-item xz-z" title="Z：高阻（三态总线未被驱动）— 画布上为橙色斜纹">'
    + '<i class="xz-swatch xz-swatch-z"></i>Z 高阻<span class="xz-count" id="xz-count-z"></span></span>';
  if (spacer && spacer.nextSibling) status.insertBefore(legend, spacer.nextSibling);
  else status.appendChild(legend);
}

function updateXzCounts() {
  const wave = getWave();
  if (!wave || !Array.isArray(wave.rows)) return;
  const cur = wave.cursor;
  let nx = 0, nz = 0;
  if (cur != null) {
    for (const r of wave.rows) {
      if (!r || r.hidden || !r.series || !r.series.length) continue;
      try {
        const off = Number.isFinite(Number(r.offset)) ? Number(r.offset) : 0;
        const raw = valueAt(r.series, cur - off);
        if (raw == null) continue;
        const k = unknownKind(String(raw));
        if (k === 'x') nx++;
        else if (k === 'z') nz++;
      } catch { /* ignore */ }
    }
  }
  state.xCount = nx; state.zCount = nz;
  const ex = $('#xz-count-x'), ez = $('#xz-count-z');
  if (ex) ex.textContent = nx ? String(nx) : '';
  if (ez) ez.textContent = nz ? String(nz) : '';
}

/* ----------------------------- array panel ------------------------------ */

function findGroup(key) {
  return state.arrays.find((a) => a.key === key) || null;
}

function groupLabel(a) {
  const sh = (a.shape || []).join('×');
  return `${a.base}  [${sh}] · ${a.width != null ? a.width + ' bit' : '?'}`;
}

function addToolButton() {
  const tools = $('.wave-tools');
  if (!tools || $('#btn-array-panel')) return;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'tool-btn tool-btn-text arr-tool';
  btn.id = 'btn-array-panel';
  btn.title = state.arrays.length
    ? '多维数组视图：把 mem[0][0]… 按矩阵排列，显示游标处的值；单击格子可加入波形'
    : '当前 run 未检测到多维数组（信号名形如 mem[0][0]；Verilator --trace 会按元素展开）';
  btn.innerHTML = `<span>数组</span><span class="arr-count">${state.arrays.length}</span>`;
  if (!state.arrays.length) btn.classList.add('is-empty');
  btn.addEventListener('click', () => togglePanel());
  const fit = $('#btn-fit', tools);
  if (fit) tools.insertBefore(btn, fit); else tools.appendChild(btn);
}

function buildPanel() {
  if ($('#array-panel')) return;
  const host = $('#wave-panel');
  if (!host) return;
  const panel = document.createElement('div');
  panel.id = 'array-panel';
  panel.className = 'array-panel';
  panel.hidden = true;
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', '多维数组视图');
  panel.innerHTML = ''
    + '<div class="arr-head">'
    + '  <span class="arr-title"><span class="arr-ico">▦</span>多维数组</span>'
    + '  <select id="array-group" aria-label="选择数组"></select>'
    + '  <button class="arr-close" id="array-close" type="button" aria-label="关闭数组视图" title="关闭 (Esc)">×</button>'
    + '</div>'
    + '<div class="arr-meta" id="array-meta"></div>'
    + '<div class="arr-grid-wrap" id="array-grid"></div>'
    + '<div class="arr-foot">'
    + '  <button class="arr-addall" id="array-add-all" type="button">添加全部元素到波形</button>'
    + '  <span class="arr-hint">单击格子 → 添加到波形；游标移动时数值自动更新</span>'
    + '</div>';
  host.appendChild(panel);

  const sel = $('#array-group', panel);
  sel.innerHTML = '';
  for (const a of state.arrays) {
    const o = document.createElement('option');
    o.value = a.key;
    o.textContent = groupLabel(a);
    sel.appendChild(o);
  }
  sel.addEventListener('change', () => {
    state.groupKey = sel.value;
    state.cursor = null;   // force refetch
    renderGrid();
  });
  $('#array-close', panel).addEventListener('click', () => closePanel());
  $('#array-add-all', panel).addEventListener('click', () => addAllOfGroup());
  panel.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closePanel(); }
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && state.open) closePanel();
  });
}

function openPanel() {
  buildPanel();
  const panel = $('#array-panel');
  if (!panel) return;
  state.open = true;
  panel.hidden = false;
  const btn = $('#btn-array-panel');
  if (btn) { btn.classList.add('is-active'); btn.setAttribute('aria-pressed', 'true'); }
  if (!state.groupKey || !findGroup(state.groupKey)) state.groupKey = state.arrays.length ? state.arrays[0].key : null;
  const sel = $('#array-group');
  if (sel && state.groupKey) sel.value = state.groupKey;
  state.cursor = null;
  renderGrid();
  refreshValues(true);
}

function closePanel() {
  state.open = false;
  const panel = $('#array-panel');
  if (panel) panel.hidden = true;
  const btn = $('#btn-array-panel');
  if (btn) { btn.classList.remove('is-active'); btn.setAttribute('aria-pressed', 'false'); }
}

function togglePanel() {
  if (state.open) closePanel(); else openPanel();
}

function renderMeta() {
  const meta = $('#array-meta');
  if (!meta) return;
  const a = findGroup(state.groupKey);
  const wave = getWave();
  if (!a) {
    meta.innerHTML = '<span class="arr-cellnote">未选择数组</span>';
    return;
  }
  const cur = wave && wave.cursor != null ? fmtTime(wave.cursor, wave.wave.timescale) : '—';
  meta.innerHTML = '';
  const mk = (cls, text) => { const s = document.createElement('span'); s.className = cls; s.textContent = text; return s; };
  meta.appendChild(mk('arr-path', a.path));
  meta.appendChild(mk('arr-shape', `形状 ${a.shape.join(' × ')} · ${a.count} 个元素 · 每元素 ${a.width} bit`));
  meta.appendChild(mk('arr-cursor', `@ ${cur}`));
  meta.querySelector('.arr-cursor').id = 'array-cursor';
  if (!a.complete) meta.appendChild(mk('arr-cellnote', `（只 dump 了 ${a.count} / ${a.shape.reduce((x, y) => x * y, 1)} 个元素）`));
}

function cellText(a, elm) {
  const raw = state.values[elm.id];
  if (raw == null) return { text: '—', kind: null };
  const k = unknownKind(String(raw));
  if (k === 'x') return { text: String(raw).toUpperCase().replace(/Z/g, 'Z'), kind: 'x' };
  if (k === 'z') return { text: 'Z', kind: 'z' };
  const f = formatValue(raw, elm.width || a.width || 1, 'hex');
  return { text: f.text, kind: null };
}

function cellIsAdded(a, elm) {
  return !!(getWave() && Array.isArray(getWave().rows) && getWave().rows.some((r) => r.sig && r.sig.path === elm.path));
}

function buildCell(a, elm) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'arr-cell';
  btn.dataset.path = elm.path;
  btn.dataset.id = elm.id;
  btn.dataset.idx = (elm.idx || []).join(',');
  btn.title = `${elm.path}  [${elm.width != null ? elm.width + ' bit' : '?'}] — 单击添加到波形`;
  const { text, kind } = cellText(a, elm);
  if (kind === 'x') btn.classList.add('is-x');
  else if (kind === 'z') btn.classList.add('is-z');
  if (cellIsAdded(a, elm)) btn.classList.add('is-added');
  const v = document.createElement('span');
  v.className = 'arr-val';
  v.textContent = text;
  btn.appendChild(v);
  btn.addEventListener('click', () => {
    const wb = window.__wavebridge;
    let ok = false;
    if (wb && typeof wb.addSignalByPath === 'function') ok = wb.addSignalByPath(elm.path);
    if (!ok) toast(`${elm.path} 已在波形中`, 'info');
    refreshAddedMarks();
  });
  return btn;
}

function buildGrid2D(a, rows, cols, opts = {}) {
  // rows: indices into a.shape[d0], cols: into a.shape[d1]
  const byIdx = new Map();
  for (const e of a.elements) byIdx.set((e.idx || []).join(','), e);
  const wrap = document.createElement('div');
  wrap.className = 'arr-slice';
  if (opts.caption) {
    const cap = document.createElement('div');
    cap.className = 'arr-slice-cap';
    cap.innerHTML = opts.caption;
    wrap.appendChild(cap);
  }
  const grid = document.createElement('div');
  grid.className = 'arr-grid';
  const nc = cols.length + 1;
  grid.style.gridTemplateColumns = `auto repeat(${cols.length}, minmax(62px, auto))`;
  // header row
  grid.appendChild(Object.assign(document.createElement('div'), { className: 'arr-colcap' }));
  for (const c of cols) {
    const h = document.createElement('div');
    h.className = 'arr-colcap';
    h.textContent = `[${c}]`;
    grid.appendChild(h);
  }
  for (const r of rows) {
    const rh = document.createElement('div');
    rh.className = 'arr-rowcap';
    rh.textContent = `[${r}]`;
    grid.appendChild(rh);
    for (const c of cols) {
      const e = byIdx.get(opts.prefix ? `${opts.prefix},${r},${c}` : `${r},${c}`);
      if (e) grid.appendChild(buildCell(a, e));
      else {
        const empty = document.createElement('div');
        empty.className = 'arr-cell';
        empty.style.opacity = '0.35';
        empty.style.cursor = 'default';
        empty.textContent = '—';
        grid.appendChild(empty);
      }
    }
  }
  wrap.appendChild(grid);
  return wrap;
}

function renderGrid() {
  const host = $('#array-grid');
  if (!host) return;
  host.innerHTML = '';
  const a = findGroup(state.groupKey);
  const addAll = $('#array-add-all');
  if (addAll) addAll.disabled = !a;
  if (!a) {
    const d = document.createElement('div');
    d.className = 'arr-empty';
    d.textContent = state.arrays.length
      ? '未选择数组。'
      : '当前 run 没有检测到多维数组。查看器把命名形如 mem[0][0]、cube[1][2][0] 的信号按数组分组；'
        + '用 Verilator --trace 编译的多维数组 demo（examples/array_demo）会这样展开。';
    host.appendChild(d);
    renderMeta();
    return;
  }
  const sh = a.shape || [];
  if (a.dims === 1) {
    const rows = Array.from({ length: sh[0] || 0 }, (_, i) => i);
    host.appendChild(buildGrid2D(a, [0], rows));
  } else if (a.dims === 2) {
    const rows = Array.from({ length: sh[0] || 0 }, (_, i) => i);
    const cols = Array.from({ length: sh[1] || 0 }, (_, i) => i);
    host.appendChild(buildGrid2D(a, rows, cols));
  } else if (a.dims >= 3) {
    // v0.10: any number of dimensions — the LAST two axes are laid out as the
    // rows × cols grid, every combination of the leading dims is one slice.
    // (3-D: one slice per [i]; 4-D: one per [i][j]; … no dimension cap.)
    const leadDims = sh.slice(0, sh.length - 2);
    const dRows = sh[sh.length - 2] || 0, dCols = sh[sh.length - 1] || 0;
    const rows = Array.from({ length: dRows }, (_, i) => i);
    const cols = Array.from({ length: dCols }, (_, i) => i);
    let slices = [[]];
    for (const d of leadDims) {
      const next = [];
      for (const pre of slices) for (let i = 0; i < d; i++) next.push(pre.concat(i));
      slices = next;
    }
    const numSlices = slices.length;
    slices.forEach((pre, si) => {
      const label = pre.map((v) => `[${v}]`).join('');
      host.appendChild(buildGrid2D(a, rows, cols, {
        prefix: pre.join(','),
        caption: `${a.base}<b>${label}</b>[] — 第 ${si} 个切片（${dRows} × ${dCols}）`,
      }));
    });
    if (numSlices > 1) {
      const note = document.createElement('div');
      note.className = 'arr-slice-note';
      note.textContent = `${a.dims} 维数组 ${sh.join(' × ')}：前 ${leadDims.length} 维展开为 ${numSlices} 个切片，每个切片 ${dRows} × ${dCols}（末尾两维）。`;
      host.appendChild(note);
    }
  }
  renderMeta();
}

function refreshAddedMarks() {
  const host = $('#array-grid');
  if (!host) return;
  for (const c of host.querySelectorAll('.arr-cell[data-path]')) {
    const w = getWave();
    const on = !!(w && w.rows && w.rows.some((r) => r.sig && r.sig.path === c.dataset.path));
    c.classList.toggle('is-added', on);
  }
}

function patchCellValues() {
  const host = $('#array-grid');
  const a = findGroup(state.groupKey);
  if (!host || !a) return;
  for (const c of host.querySelectorAll('.arr-cell[data-path]')) {
    const id = c.dataset.id;
    const raw = state.values[id];
    const v = c.querySelector('.arr-val');
    if (!v) continue;
    if (raw == null) { v.textContent = '—'; c.classList.remove('is-x', 'is-z'); continue; }
    const k = unknownKind(String(raw));
    if (k === 'x') { v.textContent = String(raw).toUpperCase(); c.classList.add('is-x'); c.classList.remove('is-z'); }
    else if (k === 'z') { v.textContent = 'Z'; c.classList.add('is-z'); c.classList.remove('is-x'); }
    else {
      const f = formatValue(raw, Number(c.dataset.width) || a.width || 1, 'hex');
      v.textContent = f.text;
      c.classList.remove('is-x', 'is-z');
    }
  }
}

async function refreshValues(force = false) {
  if (!state.open) return;
  const a = findGroup(state.groupKey);
  const wave = getWave();
  const api = getApi();
  if (!a || !wave || !api) return;
  const cur = wave.cursor != null ? wave.cursor : 0;
  if (!force && state.cursor === cur) return;
  if (state.fetching) return;
  state.fetching = true;
  const seq = ++state.fetchSeq;
  state.cursor = cur;
  try {
    const ids = a.elements.map((e) => e.id);
    const res = await api.sample(ids, [cur]);
    if (seq !== state.fetchSeq) return;
    const vals = (res && res.values) || {};
    const next = Object.create(null);
    for (const e of a.elements) {
      const arr = vals[e.id];
      if (Array.isArray(arr) && arr.length) next[e.id] = arr[0];
      else if (vals[e.id] != null && !Array.isArray(vals[e.id])) next[e.id] = vals[e.id];
    }
    state.values = next;
    patchCellValues();
    renderMeta();
  } catch (err) {
    // keep the grid, surface a hint in the meta line
    const meta = $('#array-meta');
    if (meta) {
      const s = document.createElement('span');
      s.className = 'arr-cellnote';
      s.style.color = '#ffb3ba';
      s.textContent = `（读取游标值失败：${(err && err.message) || err}）`;
      meta.appendChild(s);
    }
  } finally {
    state.fetching = false;
  }
}

function addAllOfGroup() {
  const a = findGroup(state.groupKey);
  if (!a) return;
  const wb = window.__wavebridge;
  let n = 0;
  for (const e of a.elements) {
    if (wb && typeof wb.addSignalByPath === 'function' && wb.addSignalByPath(e.path)) n++;
  }
  toast(n ? `已添加数组 ${a.path} 的 ${n} 个元素到波形` : `${a.path} 的元素都已在波形中`, n ? 'success' : 'info');
  refreshAddedMarks();
}

/* ------------------------------- polling -------------------------------- */

function poll() {
  const wave = getWave();
  if (wave) {
    updateXzCounts();
    if (state.open) {
      const cur = wave.cursor;
      if (cur !== state.cursor) refreshValues(false);
      refreshAddedMarks();
    }
  }
  setTimeout(poll, 220);
}

/* --------------------------------- boot --------------------------------- */

async function fetchArrays() {
  try {
    const res = await fetch('/api/arrays', { cache: 'no-store' });
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data.arrays) ? data.arrays : [];
  } catch { return []; }
}

async function boot() {
  injectCss('/src/arraypanel.css');
  addLegend();
  // wait until app.js has booted the session (aria-busy=false)
  for (let i = 0; i < 300; i++) {
    const app = document.getElementById('app');
    if (app && app.getAttribute('aria-busy') === 'false') break;
    await new Promise((r) => setTimeout(r, 100));
  }
  state.arrays = await fetchArrays();
  // v0.20.0: the wave-toolbar 数组 button was removed (not needed);
  // the panel stays reachable through window.__wavebridgeArrays.open().
  buildPanel();
  poll();
  window.__wavebridgeArrays = {
    get state() { return state; },
    open: openPanel, close: closePanel, toggle: togglePanel,
    refresh: () => refreshValues(true),
    groups: () => state.arrays.map((a) => ({ path: a.path, shape: a.shape, dims: a.dims, key: a.key, count: a.count })),
  };
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { boot(); });
else boot();
