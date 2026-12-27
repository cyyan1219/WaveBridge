// WaveBridge viewer — application wiring.
// Connects the HTTP API (src/api.js), the source panel (src/source.js), the
// hierarchy tree (src/tree.js) and the waveform canvas (src/wave.js) into the
// Verdi-style "source ↔ waveform" workbench.  No dependencies, no build step.

import { Api, ApiError } from './src/api.js';
import { WaveView } from './src/wave.js';
import { SourcePanel } from './src/source.js';
import { HierarchyTree } from './src/hierarchy.js';
import { setupLayout } from './src/layout.js';
import { createToaster, showCandidateMenu } from './src/ui.js';
import { createMenuBar } from './src/menubar.js';
import {
  $, el, escapeHtml, isEditable, safeStorageGet, safeStorageSet, fmtTime, fmtFreq,
  icon, unitText, TIME_UNITS, TIME_UNIT_LABEL, formatCursorValue,
} from './src/util.js';
import { initShell } from './src/shell.js';
import { initProjectUI } from './src/project.js';
import { openSimSettings } from './src/simsettings.js';
import { initI18n, t, translateMenus, applyStaticI18n, startDomI18n, selectLanguage, languageList } from './src/i18n.js';
// v0.9 theme (optional module: loaded dynamically so a missing file cannot break the app)
import('./src/theme.js').catch(() => { /* theme.js not present */ });
// v0.11: delayed hover usage tips + draggable dialogs (optional modules)
import('./src/helptip.js').catch(() => { /* helptip not present */ });
import('./src/modaldrag.js').catch(() => { /* modaldrag not present */ });

/* ==========================================================================
 * Boot state
 * ========================================================================== */

const api = new Api('');
const toaster = createToaster($('#toast-host'));
const toast = (msg, type = 'info', opts = {}) => toaster.show(msg, type, opts);

let session = null;
let wave = null;
let source = null;
let tree = null;
let layout = null;
let menubar = null;
let projectUI = null;   // v0.14: manual project modal / convert modal / missing-module banner
let signalList = [];
const signalById = new Map();
let ready = false;          // true once initial restore is finished (enables saving)
let hasWave = false;
let viewKey = '';
let saveTimer = 0;
let logState = { open: false, loading: false, queued: false, uvm: null, lines: [], total: 0 };

const STATUS_LABEL = {
  passed: 'PASS', failed: 'FAIL', compile_error: 'COMPILE ERROR', timeout: 'TIMEOUT', error: 'ERROR',
  manual: '手动',   // v0.14: manual project (no simulator run)
};

/* Desktop-shell integration: the page is loaded by a native window (pywebview)
 * or opened with ?desktop=1 — mark <html>/<body> so CSS can hide browser-ish
 * affordances.  The desktop shell itself is external to web/. */
function applyDesktopMode() {
  const desktop = new URLSearchParams(location.search).get('desktop') === '1' || !!window.pywebview;
  if (!desktop) return;
  document.documentElement.classList.add('desktop');
  document.body.classList.add('desktop');
}
applyDesktopMode();
window.addEventListener('pywebviewready', applyDesktopMode);

/* ==========================================================================
 * Desktop shell bridge (pywebview) — all calls are resolved at click time.
 * The shell is injected dynamically: window.__wavebridgeDesktop=true may
 * appear after app.js runs, and window.pywebview.api may become ready later.
 * ========================================================================== */

function desktopFlag() {
  return !!(window.pywebview || window.__wavebridgeDesktop === true);
}

function hasDesktopApi(name) {
  return !!(window.pywebview && window.pywebview.api && typeof window.pywebview.api[name] === 'function');
}

function desktopApiReady() {
  return !!(window.pywebview && window.pywebview.api);
}

/** Wait (max ~2s) for pywebview.api, then call `api[name](...args)`.
 *  Never throws: resolves `{ok:false, error:'desktop-unavailable'}` when the
 *  desktop bridge is not present. */
async function callDesktop(name, ...args) {
  if (!hasDesktopApi(name)) {
    const w = window;
    if (!desktopApiReady() && desktopFlag()) {
      await new Promise((resolve) => {
        let done = false;
        const finish = () => { if (done) return; done = true; window.removeEventListener('pywebviewready', finish); resolve(); };
        window.addEventListener('pywebviewready', finish);
        setTimeout(finish, 2000);
      });
    }
  }
  const apiObj = window.pywebview && window.pywebview.api;
  if (!apiObj || typeof apiObj[name] !== 'function') {
    return { ok: false, error: 'desktop-unavailable', message: '该功能在桌面版中可用' };
  }
  try {
    const res = await apiObj[name](...args);
    return res == null ? { ok: true } : res;
  } catch (err) {
    return { ok: false, error: String((err && err.message) || err) };
  }
}

function desktopErrorText(res) {
  if (!res) return '未知错误';
  return String(res.error || res.message || '未知错误');
}

/** Run a desktop-shell call and surface cancellation / errors as toasts. */
async function desktopCall(name, { okMsg = '', cancelMsg = '已取消', progress = false } = {}) {
  const res = await callDesktop(name);
  if (res && res.ok === false) {
    if (res.cancelled) { toast(cancelMsg, 'info', { timeout: 2000, key: 'desktop' }); return res; }
    if (res.error === 'desktop-unavailable') { toast('该功能在桌面版中可用', 'warn', { timeout: 2400, key: 'desktop' }); return res; }
    toast(desktopErrorText(res), 'error', { timeout: 4200, key: 'desktop' });
    return res;
  }
  if (okMsg) toast(okMsg, 'success', { timeout: 2200, key: 'desktop' });
  return res;
}

/* --------------------------- simulation progress ------------------------ */

let simPoll = 0;
let simStartedAt = 0;

function simProgressEls() {
  return { box: $('#sim-progress'), phase: $('#sim-progress-phase'), msg: $('#sim-progress-msg'), elapsed: $('#sim-progress-elapsed') };
}

function showSimProgress(phase = '准备中…', message = '', elapsed = 0) {
  const p = simProgressEls();
  if (!p.box) return;
  p.box.hidden = false;
  p.box.classList.add('is-open');
  if (p.phase) p.phase.textContent = phase || '仿真中…';
  if (p.msg) p.msg.textContent = message || '';
  if (p.elapsed) p.elapsed.textContent = `已用 ${Number(elapsed || 0).toFixed(1)} s`;
}

function hideSimProgress() {
  const p = simProgressEls();
  if (!p.box) return;
  p.box.classList.remove('is-open');
  p.box.hidden = true;
}

function readSimProgress() {
  // Preferred: the desktop shell injects window.__wbSimProgress while running.
  const injected = window.__wbSimProgress;
  if (injected && typeof injected === 'object') return injected;
  return null;
}

function startSimProgressPolling() {
  stopSimProgressPolling();
  simStartedAt = Date.now();
  showSimProgress('正在启动仿真…', '', 0);
  simPoll = setInterval(async () => {
    let prog = readSimProgress();
    if (!prog && hasDesktopApi('sim_status')) {
      try {
        const r = await window.pywebview.api.sim_status();
        if (r && typeof r === 'object') prog = r;
      } catch { /* ignore polling errors */ }
    }
    const elapsed = prog && (prog.elapsed_s ?? prog.elapsed) != null
      ? Number(prog.elapsed_s ?? prog.elapsed)
      : (Date.now() - simStartedAt) / 1000;
    const phase = (prog && (prog.phase || prog.status)) || '正在编译 / 仿真…';
    const message = (prog && (prog.message || prog.detail || prog.summary)) || '';
    showSimProgress(String(phase), String(message), elapsed);
  }, 450);
}

function stopSimProgressPolling() {
  if (simPoll) { clearInterval(simPoll); simPoll = 0; }
  hideSimProgress();
}

/* -------------------------------- time unit ----------------------------- */

const TIME_UNIT_OPTS = [['auto', '自动'], ['ps', 'ps'], ['ns', 'ns'], ['us', 'us'], ['ms', 'ms'], ['s', 's']];

function syncTimeUnitUI() {
  const sel = $('#time-unit-select');
  if (sel && wave) sel.value = TIME_UNITS.includes(wave.timeUnit) ? wave.timeUnit : 'auto';
  document.querySelectorAll('#time-unit-select option').forEach((o) => {
    if (o.value === 'auto' && wave && wave.wave && wave.wave.timescale) {
      o.textContent = `自动（${wave.wave.timescale.text || unitText(wave.wave.timescale)}）`;
    }
  });
}

function applyTimeUnit(unit) {
  if (!wave) return;
  wave.setTimeUnit(TIME_UNITS.includes(unit) ? unit : 'auto');
  syncTimeUnitUI();
  toast(`时间显示单位：${unit === 'auto' ? '自动（跟随 timescale）' : unit}`, 'info', { timeout: 1500, key: 'time-unit' });
}

/* ==========================================================================
 * Small helpers
 * ========================================================================== */

function setText(id, text) {
  const n = document.getElementById(id);
  if (n) n.textContent = text;
}

function findSignalByRef(ref) {
  if (ref == null) return null;
  const key = String(ref).trim();
  if (!key) return null;
  if (signalById.has(key)) return signalById.get(key);
  const byPath = signalList.find((s) => s.path === key);
  if (byPath) return byPath;
  const suffix = signalList.filter((s) => s.path.endsWith('.' + key) || s.name === key);
  if (suffix.length === 1) return suffix[0];
  return null;
}

function signalsForTargets(targets) {
  const out = [];
  const seen = new Set();
  for (const id of targets || []) {
    const sig = signalById.get(id) || findSignalByRef(id);
    if (sig && !seen.has(sig.id)) {
      seen.add(sig.id);
      out.push(sig);
    }
  }
  return out;
}

/* ==========================================================================
 * v0.6 — source-origin inference for multi-instance tokens
 *
 * A token such as `q` in rtl/counter.v maps to several waveform signals
 * (tb.dut.q, tb.u_small.q).  Instead of asking the user with a candidate
 * menu, pick the signal that belongs to the instance the user came from:
 *   1. the hierarchy's currently selected instance, when its module definition
 *      file is the source file that is open right now;
 *   2. the origin instance recorded by the source panel (hierarchy double-click
 *      / module badge / waveform-row jump, per file);
 *   3. otherwise no context → the first target (in /api/source targets order).
 * Alt+drag / Alt+double-click keeps the old candidate menu as an escape hatch;
 * Ctrl+click still adds every instance.
 * ========================================================================== */

function normSlashes(p) {
  return String(p == null ? '' : p).replace(/\\/g, '/');
}

function sameSourcePath(a, b) {
  return !!a && !!b && normSlashes(a) === normSlashes(b);
}

/** v0.6: resolve the one signal a token should add, by its source instance. */
function resolveTokenSignals(tok) {
  const sigs = signalsForTargets((tok && tok.targets) || []);
  if (sigs.length <= 1) {
    return { sig: sigs[0] || null, sigs, inferred: false, ctx: null, matched: false, alternatives: [] };
  }
  let ctx = null;
  // 1. hierarchy selection whose module definition is the open source file
  if (tree && source && source.activeFile && tree.selectedPath) {
    const sel = tree.selectedPath;
    const node = tree.nodes.get(sel);
    if (node) {
      const defs = (tree.hierarchy && tree.hierarchy.module_defs) || {};
      const def = defs[node.module] || node.def || null;
      const defFile = def && (def.file || (typeof def === 'string' ? def : ''));
      if (defFile && sameSourcePath(defFile, source.activeFile)) ctx = sel;
    }
  }
  // 2. origin instance remembered by the source panel
  if (!ctx && source && source.instancePath) ctx = source.instancePath;
  // Filter the token's targets to the context instance subtree.
  let hit = null;
  if (ctx) {
    hit = sigs.find((s) => {
      const sc = s.scope || '';
      const p = String(s.path || '');
      return s.scope === ctx || p === ctx || p.startsWith(ctx + '.') || sc.startsWith(ctx + '.');
    }) || null;
  }
  const chosen = hit || sigs[0];
  return {
    sig: chosen, sigs, inferred: true,
    ctx: ctx || null, matched: !!hit,
    alternatives: sigs.filter((s) => s !== chosen),
  };
}

/** v0.6: one-line toast note explaining the inferred choice. */
function inferNote(res, drag = false) {
  if (!res || !res.inferred) return '';
  const alt = res.alternatives && res.alternatives.length
    ? (drag ? '；Alt+拖拽可改选' : '；Alt+双击可改选')
    : '';
  if (res.matched) return `（按来源实例 ${res.ctx} 推断${alt}）`;
  return `（未匹配实例上下文，默认取第一个${alt}）`;
}

/* ==========================================================================
 * Adding signals (from source tokens, tree, drag&drop, URL, suggestions)
 * ========================================================================== */

function refreshAdded() {
  if (!wave) return;
  const ids = new Set(wave.ids());
  if (source) source.setAddedIds(ids);
  if (tree) tree.setAddedIds(ids);
  scheduleSave();
}

function addSignal(sig, { silent = false, insertAt, note = '' } = {}) {
  if (!sig || !wave) return false;
  const { added, existing } = wave.addSignals([sig], { insertAt });
  if (added.length) {
    if (!silent) toast(`已添加 ${sig.path}  [${sig.width} bit]${note || ''}`, 'success', { timeout: 2200, key: 'add-signal' });
    if (Number.isInteger(insertAt)) wave.scrollRowIntoView(sig.id);
    refreshAdded();
    return true;
  }
  if (existing.length) {
    wave.flashRow(sig.id);
    if (!silent) toast(`${sig.path} 已在波形中${note || ''}`, 'info', { timeout: 1800, key: 'add-signal' });
  }
  return false;
}

function addSignals(list, { label = '', silent = false, insertAt, note = '' } = {}) {
  const sigs = (list || []).filter(Boolean);
  if (!sigs.length) return 0;
  const { added, existing } = wave.addSignals(sigs, { insertAt });
  if (added.length) {
    if (!silent) {
      const what = label ? `${label}：` : '';
      toast(`${what}已添加 ${added.length} 个信号${existing.length ? `（${existing.length} 个已存在）` : ''}${note || ''}`, 'success', { timeout: 2200, key: 'add-signal' });
    }
    if (Number.isInteger(insertAt) && added[0]) wave.scrollRowIntoView(added[0].id);
    refreshAdded();
  } else if (existing.length && !silent) {
    toast(`所选信号均已在波形中`, 'info', { timeout: 1600, key: 'add-signal' });
  }
  return added.length;
}

/**
 * Add signals resulting from a source token (targets may map to 1..N instances).
 * v0.6:
 *   - Ctrl+click (`modifier`) on a multi-target token → add every instance;
 *   - Alt+double-click (`alt`) on a multi-target token → candidate menu (escape hatch);
 *   - plain double-click / Enter → auto-pick the signal inferred from the source
 *     origin instance (see resolveTokenSignals), no menu.
 */
function addFromToken(tok, rect, { modifier = false, alt = false } = {}) {
  const sigs = signalsForTargets(tok.targets || []);
  if (!sigs.length) {
    toast(`未在波形中找到 “${tok.text}” 对应的信号（可能未 dump 或被优化）`, 'warn', { timeout: 3000, key: 'add-signal' });
    if (tree) tree.flashPaths([]);
    return;
  }
  if (sigs.length > 1 && modifier) {
    addSignals(sigs, { label: `“${tok.text}”` });
    return;
  }
  if (sigs.length > 1 && alt) {
    const x = rect ? rect.left : window.innerWidth / 2;
    const y = rect ? rect.bottom : window.innerHeight / 2;
    showCandidateMenu({
      x, y, text: tok.text, kind: tok.kind, signals: sigs,
      onPick: (sig) => addSignal(sig),
    });
    return;
  }
  if (sigs.length <= 1) {
    addSignal(sigs[0]);
    return;
  }
  const res = resolveTokenSignals(tok);
  addSignal(res.sig, { note: inferNote(res, false) });
}

/** Click on a source token: highlight linked waveforms / locate in hierarchy. */
function onTokenClick(tok) {
  const sigs = signalsForTargets(tok.targets || []);
  if (!sigs.length) {
    toast(`“${tok.text}” 没有对应的波形信号（可能未 dump 或被优化）`, 'info', { timeout: 2200, key: 'link' });
    return;
  }
  const ids = sigs.map((s) => s.id);
  const added = ids.filter((id) => wave.rowById(id));
  if (added.length) {
    wave.flashLinked(added);
    if (tree) tree.flashPaths(added, { select: false });
  } else if (tree) {
    tree.flashPaths(ids, { select: false });
    toast(`“${tok.text}” 有 ${sigs.length} 个波形实例 — 双击追踪赋值来源；拖拽 / Alt+双击可添加`, 'info', { timeout: 2600, key: 'link' });
  }
}

/* ==========================================================================
 * Source ↔ waveform navigation
 * ========================================================================== */

async function jumpToSource(sig) {
  if (!sig) return false;
  // v0.7: derived (logic-expression) rows have no RTL source location.
  if (sig.direction === 'derived' || sig.scope === 'expr' || String(sig.id || '').startsWith('expr:')) {
    toast('派生信号没有源码位置', 'info', { timeout: 2200, key: 'src-jump' });
    return false;
  }
  if (!sig.src || !sig.src.file) {
    toast(`“${sig.name}” 没有源码位置（所在文件未索引，或信号来自未编译的文件）`, 'warn', { timeout: 2600, key: 'src-jump' });
    return false;
  }
  if (!source) return false;
  // v0.6: remember which instance owns the signal so a later drag/double-click
  // on a same-named token in that file adds this instance's signal first.
  const ownerPath = tree ? tree.ownerPathOf(sig) : null;
  const ok = await source.reveal({
    file: sig.src.file, line: sig.src.line, col: sig.src.col,
    endCol: sig.src.end_col ?? sig.src.endCol ?? null,
    path: ownerPath || sig.scope || null,
  });
  if (!ok) {
    toast(`源码文件 ${sig.src.file} 不在本次运行的源文件列表中`, 'warn', { timeout: 2600, key: 'src-jump' });
    return false;
  }
  return true;
}

/* ==========================================================================
 * Drag & drop: source token / tree signal → waveform area or tree area
 * ========================================================================== */

function dragPayloadFromToken(tok, ev) {
  const sigs = signalsForTargets(tok.targets || []);
  const base = {
    type: 'wavebridge-signal',
    src: 'source',
    text: tok.text,
    name: tok.text,
    kind: tok.kind,
  };
  const alt = !!(ev && ev.altKey);
  // Alt+drag on a multi-instance token → candidate menu (escape hatch).
  if (sigs.length > 1 && alt) {
    return { ...base, ask: true, ids: sigs.map((s) => s.id), path: '', width: null };
  }
  // v0.6: drag no longer asks — the origin instance decides which signal.
  if (sigs.length > 1) {
    const res = resolveTokenSignals(tok);
    return {
      ...base,
      ids: [res.sig.id],
      path: res.sig.path,
      width: res.sig.width,
      inferred: true,
      ctx: res.ctx,
      matched: res.matched,
      alternatives: res.alternatives.map((s) => s.id),
    };
  }
  return {
    ...base,
    ids: sigs.map((s) => s.id),
    path: sigs.length === 1 ? sigs[0].path : '',
    width: sigs.length === 1 ? sigs[0].width : null,
  };
}

function writeDragPayload(ev, payload) {
  try {
    ev.dataTransfer.setData('application/x-wavebridge-signal', JSON.stringify(payload));
    ev.dataTransfer.setData('text/plain', payload.path || payload.text || '');
    ev.dataTransfer.effectAllowed = 'copy';
  } catch { /* ignore */ }
}

function readDragPayload(ev) {
  const dt = ev.dataTransfer;
  if (!dt) return null;
  let raw = '';
  try {
    raw = dt.getData('application/x-wavebridge-signal') || '';
    if (!raw) raw = dt.getData('text/plain') || '';
  } catch { return null; }
  if (!raw) return null;
  if (raw.startsWith('wb-row:')) return null;
  if (raw.startsWith('{')) {
    try {
      const obj = JSON.parse(raw);
      if (obj && obj.type === 'wavebridge-signal') return obj;
    } catch { /* fall through */ }
  }
  // Plain path/id text dropped from outside.
  return { type: 'wavebridge-signal', path: raw.trim(), ids: [], src: 'text' };
}

function isRowReorderDrag(ev) {
  const dt = ev.dataTransfer;
  if (!dt) return false;
  try {
    const types = Array.from(dt.types || []);
    if (types.includes('application/x-wavebridge-row')) return true;
  } catch { /* ignore */ }
  return false;
}

function payloadToSignals(payload) {
  const out = [];
  const seen = new Set();
  const push = (sig) => {
    if (sig && !seen.has(sig.id)) { seen.add(sig.id); out.push(sig); }
  };
  for (const id of payload.ids || []) push(signalById.get(id) || findSignalByRef(id));
  if (!out.length) {
    const sig = findSignalByRef(payload.path) || findSignalByRef(payload.name) || findSignalByRef(payload.text);
    push(sig);
  }
  return out;
}

function handleDropPayload(payload, pos = null) {
  if (!payload) return;
  if (payload.kind === 'param' || payload.kind === 'instance') {
    toast(`“${payload.text || payload.name}” 是${payload.kind === 'param' ? '参数' : '实例'}，不能作为波形信号添加`, 'info', { timeout: 2400, key: 'add-signal' });
    return;
  }
  const sigs = payloadToSignals(payload);
  if (!sigs.length) {
    const label = payload.text || payload.name || payload.path || '该信号';
    toast(`未在波形中找到 “${label}”（可能未 dump、被优化，或来自未索引的实例）`, 'warn', { timeout: 3000, key: 'add-signal' });
    return;
  }
  // v0.5: a drop inserts at the release Y (see wave.insertIndexAtClientY):
  // upper half of a row → before it, lower half → after it, blank/below →
  // append. Non-drag paths (token double-click, ＋ add-all) omit insertAt.
  const insertAt = pos && Number.isFinite(pos.y) && wave ? wave.insertIndexAtClientY(pos.y) : undefined;
  // v0.6: only the explicit Alt+drag escape hatch (`ask`) opens the candidate
  // menu.  Normal token drags already carry the single inferred signal id.
  if (payload.ask && (payload.ids || []).length > 1 && sigs.length > 1) {
    const x = pos && Number.isFinite(pos.x) ? pos.x : window.innerWidth / 2;
    const y = pos && Number.isFinite(pos.y) ? pos.y : window.innerHeight / 2;
    showCandidateMenu({
      x, y, text: payload.text || payload.name || sigs[0].name, kind: payload.kind || 'signal',
      signals: sigs,
      onPick: (sig) => addSignal(sig, { insertAt }),
    });
    return;
  }
  if (sigs.length === 1) {
    const note = payload.inferred
      ? inferNote({
        inferred: true, matched: !!payload.matched, ctx: payload.ctx,
        alternatives: payload.alternatives || [],
      }, true)
      : '';
    addSignal(sigs[0], { insertAt, note });
    return;
  }
  addSignals(sigs, { label: `“${payload.text || payload.name}”`, insertAt });
}

function setupDropZones() {
  // v0.3: hierarchy only lists instances — drag & drop signals onto the
  // waveform panel only (source tokens are the signal source).
  const zones = [$('#wave-panel')].filter(Boolean);
  for (const zone of zones) {
    zone.addEventListener('dragenter', (ev) => {
      // Row-reorder drags (started inside #wave-labels) are handled by the
      // waveform list itself; never treat them as signal drops.
      if (isRowReorderDrag(ev)) return;
      zone.classList.add('is-drop-target');
    });
    zone.addEventListener('dragover', (ev) => {
      if (isRowReorderDrag(ev)) return;
      const dt = ev.dataTransfer;
      if (!dt) return;
      ev.preventDefault();
      try { dt.dropEffect = 'copy'; } catch { /* ignore */ }
      zone.classList.add('is-drop-target');
      // v0.5: live insert-position feedback — labels get drop-before/after,
      // the canvas draws a full-width line at _dropInsertIndex.
      if (wave) wave._setDropInsertIndex(ev.clientY);
    });
    zone.addEventListener('dragleave', (ev) => {
      if (zone.contains(ev.relatedTarget)) return;
      zone.classList.remove('is-drop-target');
      // Only an external signal drag owns the insert indicator; row-reorder
      // drags are handled by #wave-labels' own dragleave.
      if (!isRowReorderDrag(ev) && wave) wave._clearDropIndicator();
    });
    zone.addEventListener('drop', (ev) => {
      zone.classList.remove('is-drop-target');
      if (isRowReorderDrag(ev)) return;
      const payload = readDragPayload(ev);
      if (!payload) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (wave) wave._clearDropIndicator();
      handleDropPayload(payload, { x: ev.clientX, y: ev.clientY });
    });
  }
  // v0.5: an external drag can end outside the panel (or be cancelled) — clear
  // any leftover insert indicator. Row reorder keeps its own dragend cleanup.
  document.addEventListener('dragend', () => {
    const zone = $('#wave-panel');
    if (zone) zone.classList.remove('is-drop-target');
    if (wave && wave._dragRowId == null) wave._clearDropIndicator();
  });
  setupSourceRowDropTarget();
}

/* ==========================================================================
 * v0.12: drag a waveform row onto the source panel → jump to its declaration
 *
 * wave.js owns the row drag (reorder + payload).  We only remember the row in
 * the capture phase (dragstart) and accept the drop on #source-panel.  Dragging
 * inside #wave-labels is untouched: drops there still reorder rows in wave.js.
 * ========================================================================== */

let lastDraggedRowId = null;
let lastDragResult = null;

/** Find a wave row by id (wave.rowById, then a plain scan). */
function lookupWaveRow(rowId) {
  if (rowId == null || rowId === '' || !wave) return null;
  const id = String(rowId);
  let row = null;
  try { row = typeof wave.rowById === 'function' ? wave.rowById(id) : null; } catch { /* ignore */ }
  if (!row) row = (wave.rows || []).find((r) => r && r.id === id) || null;
  return row;
}

/** Row id carried by the drag payload (application/x-wavebridge-row or wb-row:<id>). */
function waveRowIdFromDataTransfer(dt) {
  if (!dt) return null;
  try {
    let raw = dt.getData('application/x-wavebridge-row') || '';
    if (!raw) {
      const txt = dt.getData('text/plain') || '';
      if (txt.startsWith('wb-row:')) raw = txt.slice('wb-row:'.length);
    }
    raw = String(raw || '').trim();
    return raw || null;
  } catch { return null; }
}

/**
 * Is this drag a waveform-row drag (and not a source token / OS file / other)?
 * During dragover Chromium hides getData(), so fall back to the id remembered
 * at dragstart — or wave.js's own _dragRowId (drop happens before dragend).
 */
function isWaveRowDrag(ev) {
  const dt = ev && ev.dataTransfer;
  let types = [];
  try { types = Array.from((dt && dt.types) || []); } catch { /* ignore */ }
  if (types.includes('application/x-wavebridge-row')) return true;
  // Explicitly another payload → never hijack it for the source jump.
  if (types.includes('application/x-wavebridge-signal') || types.includes('application/x-wavebridge-source') || types.includes('Files')) return false;
  if (ev && ev.type === 'drop' && dt) {
    try {
      const txt = dt.getData('text/plain') || '';
      if (txt.startsWith('wb-row:')) return true;
    } catch { /* ignore */ }
  }
  if (lastDraggedRowId != null) return true;
  return !!(wave && wave._dragRowId != null);
}

/** Row id for a drop: payload first, then the dragstart capture / wave.js fallback. */
function waveRowDropId(ev) {
  return waveRowIdFromDataTransfer(ev && ev.dataTransfer)
    || lastDraggedRowId
    || (wave && wave._dragRowId != null ? String(wave._dragRowId) : null);
}

/**
 * Request a copy effect while staying compatible with wave.js's 'move' drags:
 * Chromium rejects the drop when dropEffect is not permitted by effectAllowed.
 */
function setSourceDropEffect(dt) {
  if (!dt) return;
  try {
    const allowed = String(dt.effectAllowed || 'uninitialized').toLowerCase();
    const canCopy = allowed === 'uninitialized' || allowed === 'all' || allowed.includes('copy');
    dt.dropEffect = canCopy ? 'copy' : (allowed.includes('move') ? 'move' : (allowed.includes('link') ? 'link' : 'copy'));
  } catch { /* ignore */ }
}

/** Create the "松开跳转到 …" pill once inside #source-panel (no index.html change). */
function ensureSourceDropHint(panel) {
  let hint = panel.querySelector(':scope > .src-drop-hint');
  if (hint) return hint;
  hint = document.createElement('div');
  hint.id = 'src-drop-hint';
  hint.className = 'src-drop-hint';
  hint.setAttribute('aria-hidden', 'true');
  const ico = document.createElement('span');
  ico.className = 'src-drop-hint-ico';
  ico.innerHTML = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M8 2.2v8.6M4.6 7.6 8 11l3.4-3.4M3 13.3h10" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"></path></svg>';
  const label = document.createElement('span');
  label.className = 'src-drop-hint-label';
  label.textContent = '松开跳转到 ';
  const path = document.createElement('b');
  path.className = 'src-drop-hint-path';
  hint.appendChild(ico);
  hint.appendChild(label);
  hint.appendChild(path);
  panel.appendChild(hint);
  return hint;
}

/** Fill the hover hint for the row being dragged. */
function setSourceDropHint(row) {
  const panel = $('#source-panel');
  if (!panel) return;
  const hint = ensureSourceDropHint(panel);
  const sig = (row && row.sig) || {};
  const src = sig.src || {};
  const label = hint.querySelector('.src-drop-hint-label');
  const path = hint.querySelector('.src-drop-hint-path');
  hint.classList.remove('is-warn');
  if (row && row.expr) {
    label.textContent = '派生信号没有源码位置，无法跳转';
    path.textContent = '';
    hint.classList.add('is-warn');
  } else if (!src.file) {
    label.textContent = '该信号没有源码位置，无法跳转';
    path.textContent = '';
    hint.classList.add('is-warn');
  } else {
    label.textContent = '松开跳转到 ';
    path.textContent = `${src.file}:${src.line}`;
  }
}

function showSourceDropTarget(ev) {
  const panel = $('#source-panel');
  if (!panel) return;
  if (!panel.classList.contains('is-src-drop-target')) {
    setSourceDropHint(lookupWaveRow(waveRowDropId(ev)));
    panel.classList.add('is-src-drop-target');
  }
  setSourceDropEffect(ev && ev.dataTransfer);
}

function clearSourceDropTarget() {
  const panel = $('#source-panel');
  if (panel) panel.classList.remove('is-src-drop-target');
}

/**
 * v0.12 drop logic: jump to the declaration of a waveform row.
 * Shared by the real drop handler and window.__wavebridge.dragWaveRowToSource.
 * @returns {Promise<boolean>} true when the source panel located the declaration.
 */
async function dragWaveRowToSource(rowId) {
  clearSourceDropTarget();
  const id = rowId == null ? null : String(rowId);
  const row = lookupWaveRow(id);
  if (!row || !row.sig) {
    lastDragResult = { ok: false, rowId: id, reason: 'row-not-found', at: Date.now() };
    toast('没有找到对应的波形行，无法跳转到声明', 'warn', { timeout: 2400, key: 'src-jump' });
    return false;
  }
  const sig = row.sig;
  const src = sig.src || {};
  let ok = false;
  try { ok = await jumpToSource(sig); } catch (err) { ok = false; console.error('[WaveBridge] drag jump failed', err); }
  const active = source && source.active;
  const located = !!(ok && source && active && active.file === src.file && Number(active.line) === Number(src.line || 0));
  const derived = !!row.expr || sig.direction === 'derived' || sig.scope === 'expr' || String(sig.id || '').startsWith('expr:');
  // jumpToSource already explains missing source locations via toast
  // (e.g. 「派生信号没有源码位置」); only record the outcome here.
  lastDragResult = {
    ok: located, rowId: id, path: sig.path || sig.name || '',
    file: src.file || null, line: src.line || null, derived,
    reason: located ? 'ok' : (derived ? 'derived' : (src.file ? 'unresolved' : 'no-src')),
    at: Date.now(),
  };
  return located;
}

function setupSourceRowDropTarget() {
  const panel = $('#source-panel');
  if (!panel || panel.dataset.srcRowDrop === '1') return;
  panel.dataset.srcRowDrop = '1';
  ensureSourceDropHint(panel);

  // 1) Capture-phase dragstart: remember the dragged row even if the
  //    dataTransfer cannot be read later (dragover hides getData()).
  document.addEventListener('dragstart', (ev) => {
    const t = ev.target;
    const rowEl = t && t.closest ? t.closest('#wave-labels .wave-row') : null;
    const onButton = !!(t && t.closest && t.closest('button'));
    lastDraggedRowId = rowEl && !onButton ? (rowEl.dataset.id || null) : null;
    if (lastDraggedRowId == null) clearSourceDropTarget();
  }, true);

  // 2) wave.js declares effectAllowed='move' for the row reorder drag.  Widen
  //    it in a bubble listener registered AFTER the WaveView constructor's own
  //    dragstart handler, so dragover can legitimately request dropEffect
  //    'copy' over the source panel without Chromium rejecting the drop.
  const labelsEl = $('#wave-labels');
  if (labelsEl) {
    labelsEl.addEventListener('dragstart', (ev) => {
      try {
        if (ev.dataTransfer && ev.target && ev.target.closest && ev.target.closest('.wave-row')) {
          ev.dataTransfer.effectAllowed = 'copyMove';
        }
      } catch { /* ignore */ }
    });
  }

  // 3) Accept a waveform-row drop anywhere on the source panel.
  panel.addEventListener('dragenter', (ev) => {
    if (!isWaveRowDrag(ev)) return;
    ev.preventDefault();
    ev.stopPropagation();
    showSourceDropTarget(ev);
  });
  panel.addEventListener('dragover', (ev) => {
    if (!isWaveRowDrag(ev)) return;
    ev.preventDefault();
    ev.stopPropagation();
    showSourceDropTarget(ev);
  });
  panel.addEventListener('dragleave', (ev) => {
    // Chrome fires dragleave/dragenter for every child; ignore leaves that
    // only move to another node inside the panel.
    if (ev.relatedTarget && panel.contains(ev.relatedTarget)) return;
    clearSourceDropTarget();
  });
  panel.addEventListener('drop', (ev) => {
    // Never intercept source-token / file drops: only waveform-row drags.
    if (!isWaveRowDrag(ev)) return;
    ev.preventDefault();
    ev.stopPropagation();
    const rowId = waveRowDropId(ev);
    lastDraggedRowId = null;
    clearSourceDropTarget();
    dragWaveRowToSource(rowId).catch((err) => console.error('[WaveBridge] source drop failed', err));
  });

  // 4) A cancelled drag (Esc / release outside) must not leave the highlight on.
  document.addEventListener('dragend', () => {
    clearSourceDropTarget();
    lastDraggedRowId = null;
  }, true);
}

/* ==========================================================================
 * Persistence (localStorage)
 * ========================================================================== */

function scheduleSave() {
  if (!ready || !wave || !hasWave) return;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveView, 260);
}

function saveView() {
  if (!ready || !wave || !hasWave || !viewKey) return;
  try {
    safeStorageSet(viewKey, wave.exportViewState());
  } catch { /* storage disabled */ }
}

function restoreView() {
  const params = new URLSearchParams(location.search);
  const sigParam = params.get('signals');
  if (sigParam != null && sigParam.trim()) {
    const refs = sigParam.split(',').map((s) => s.trim()).filter(Boolean);
    const sigs = refs.map(findSignalByRef).filter(Boolean);
    if (sigs.length) wave.addSignals(sigs);
    return { restored: sigs.length, fromUrl: true };
  }
  const saved = safeStorageGet(viewKey);
  if (saved && typeof saved === 'object' && Array.isArray(saved.rows) && saved.rows.length) {
    const res = wave.restoreViewState(saved, { restoreView: true });
    return { restored: (res && res.length) || 0, fromUrl: false };
  }
  return { restored: 0, fromUrl: false };
}

/* ==========================================================================
 * Quick-add suggestions / empty state
 * ========================================================================== */

function setupEmptyState() {
  const suggestHost = $('#empty-suggest');
  if (!suggestHost) return;
  suggestHost.textContent = '';

  const emptyBox = $('#wave-empty');
  if (emptyBox) emptyBox.classList.toggle('no-wave', !hasWave);
  if (!hasWave) {
    const closed = !!(session && session.wave_closed);
    const title = document.querySelector('#wave-empty .empty-title');
    const sub = document.querySelector('#wave-empty .empty-sub');
    if (title) title.textContent = closed ? '已关闭波形' : '本次运行没有可用的波形';
    if (sub) {
      sub.textContent = '';
      const msg = closed
        ? '当前会话的波形已卸载（没有删除任何文件，也没有修改 run.json / project.json）。载入一个新的波形文件继续查看：'
        : ((session && session.wave_error) || '没有找到波形文件。请确认 testbench 中调用了 $dumpfile / $dumpvars（或 Verilator 使用 --trace）。也可以直接载入一个波形文件：');
      sub.appendChild(el('span', { text: msg }));
      // v0.31.0: no-wave / closed-wave state → 打开波形文件… / 项目设置…
      const row = el('div', { class: 'empty-wave-actions', style: 'margin-top:10px;display:flex;gap:8px;justify-content:center;flex-wrap:wrap;' });
      const bOpen = el('button', { class: 'btn btn-soft btn-sm', id: 'btn-open-wave', type: 'button', text: '打开波形文件…' });
      bOpen.addEventListener('click', () => openWaveFile());
      row.appendChild(bOpen);
      const bProj = el('button', { class: 'btn btn-soft btn-sm', id: 'btn-open-wave-project', type: 'button', text: '项目设置…' });
      bProj.addEventListener('click', () => { if (window.__wbOpenProject) window.__wbOpenProject(); });
      row.appendChild(bProj);
      sub.appendChild(row);
    }
    const hint = document.querySelector('#wave-empty .empty-drop-hint');
    if (hint) hint.hidden = true;
    return;
  }

  const picks = [];
  const has = (name) => picks.some((s) => s.name === name);
  const first = (pred) => signalList.find((s) => pred(s) && !has(s.name));
  for (const s of signalList) {
    const low = s.name.toLowerCase();
    if (s.width === 1 && (low === 'clk' || low === 'clock' || low.endsWith('_clk') || low.endsWith('clk'))) { picks.push(s); break; }
  }
  for (const s of signalList) {
    const low = s.name.toLowerCase();
    if (s.width === 1 && (low === 'rst_n' || low === 'rst' || low === 'reset' || low === 'reset_n' || low === 'rstn')) { picks.push(s); break; }
  }
  const wide = first((s) => s.width > 1 && (s.name.toLowerCase() === 'q' || s.name.toLowerCase().endsWith('_q')));
  if (wide) picks.push(wide);
  const anyBus = first((s) => s.width > 1);
  if (anyBus) picks.push(anyBus);
  const anySig = first((s) => s.width === 1);
  if (anySig && picks.length < 4) picks.push(anySig);

  for (const sig of picks.slice(0, 5)) {
    const btn = el('button', { class: 'suggest-btn', type: 'button', title: `添加 ${sig.path}`, dataset: { id: sig.id } },
      el('span', { class: 'suggest-ico', html: icon(sig.width > 1 ? 'bus' : 'pulse', 12) }),
      el('span', { class: 'suggest-name', text: sig.name }),
      el('span', { class: 'suggest-scope', text: sig.scope }),
      el('span', { class: 'suggest-w', text: `${sig.width}b` }),
    );
    btn.addEventListener('click', () => addSignal(sig));
    suggestHost.appendChild(btn);
  }
}

/* ==========================================================================
 * Log drawer
 * ========================================================================== */

const ERR_RE = /\b(UVM_ERROR|UVM_FATAL|ERROR|FATAL|FAIL(ED)?|Error|Traceback)\b|^%Error|timed? ?out|assertion.*fail|syntax error|Unable to|not found|No such file/i;
const WARN_RE = /\b(UVM_WARNING|WARNING|WARN)\b|^%Warning/i;
// "UVM_ERROR : 0" / "UVM_FATAL : 0" / "UVM_WARNING : 0" are report counters,
// not error events — keep them neutral so "errors/warnings only" does not
// paint a red row for a clean run.
const ZERO_COUNTER_RE = /^\s*UVM_(ERROR|FATAL|WARNING)\s*:\s*0\s*$/;

function logLineClass(text) {
  if (ZERO_COUNTER_RE.test(text)) return '';
  if (ERR_RE.test(text)) return 'is-error';
  if (WARN_RE.test(text)) return 'is-warn';
  if (/^\s*UVM_INFO\b/.test(text)) return 'is-info';
  return '';
}

function drawerEls() {
  return {
    drawer: $('#log-drawer'), scrim: $('#drawer-scrim'), lines: $('#log-lines'),
    grep: $('#log-grep'), errorsOnly: $('#log-errors-only'), count: $('#log-count'),
    uvm: $('#uvm-summary'), path: $('#log-path'),
  };
}

function openLog(opts = {}) {
  const d = drawerEls();
  if (!d.drawer) return;
  const docked = !!(opts && opts.docked);
  logState.docked = docked;
  logState.open = true;
  d.drawer.hidden = false;
  d.drawer.setAttribute('aria-hidden', 'false');
  if (docked) {
    // v0.9: 日志 as a bottom sheet — the same drawer element is moved into the
    // wave panel (docked, no overlay scrim); closing moves it back to <body>.
    const host = $('#wave-panel');
    if (host && d.drawer.parentElement !== host) host.appendChild(d.drawer);
    d.drawer.classList.add('is-docked');
    if (d.scrim) { d.scrim.hidden = true; d.scrim.classList.remove('is-open'); }
    requestAnimationFrame(() => { d.drawer.classList.add('is-open'); });
  } else {
    if (d.drawer.parentElement !== document.body) document.body.appendChild(d.drawer);
    d.drawer.classList.remove('is-docked');
    if (d.scrim) { d.scrim.hidden = false; d.scrim.classList.add('is-open'); }
    requestAnimationFrame(() => {
      d.drawer.classList.add('is-open');
      if (d.scrim) d.scrim.classList.add('is-open');
    });
  }
  fetchLog();
}

function closeLog(opts = {}) {
  const d = drawerEls();
  if (!d.drawer) return;
  // v0.36.1: a DOCKED log sheet is a normal flex child of the bottom panel, not
  // the sliding overlay drawer.  It used to share the 220 ms close timer of the
  // overlay, so after clicking another dock tab (e.g. 日志 → 编译) the log page
  // stayed laid out next to the new sheet for ~220 ms and then vanished — the
  // "log sheet flashes inside the compile sheet" bug.  Hide a docked drawer
  // synchronously (no transition applies to it) and only keep the timer for
  // the overlay drawer, which really does slide out.
  const wasDocked = !!logState.docked;
  logState.open = false;
  d.drawer.classList.remove('is-open');
  if (d.scrim) d.scrim.classList.remove('is-open');
  d.drawer.setAttribute('aria-hidden', 'true');
  const finish = () => {
    if (logState.open) return;
    d.drawer.hidden = true;
    if (d.scrim) d.scrim.hidden = true;
    if (logState.docked) {
      logState.docked = false;
      d.drawer.classList.remove('is-docked');
      if (d.drawer.parentElement !== document.body) document.body.appendChild(d.drawer);
      const sh = window.__wavebridgeShell;
      if (sh && typeof sh.onLogClosed === 'function') { try { sh.onLogClosed(); } catch (e) { /* ignore */ } }
    }
  };
  if (wasDocked) { finish(); return; }
  setTimeout(finish, 220);
}

function toggleLog() {
  if (logState.open) closeLog(); else openLog();
}

/** v0.10: L / 视图菜单 → 底部「日志」sheet（开/关），不再用顶栏 Log 按钮 / 浮层抽屉。 */
function toggleLogSheet() {
  const sh = window.__wavebridgeShell;
  if (!sh || typeof sh.showSheet !== 'function') { toggleLog(); return; }
  if (sh.state.sheet === 'log') sh.showSheet('wave');
  else {
    if (sh.state.waveCollapsed) sh.showSheet('log');
    else sh.showSheet('log');
  }
}

function renderUvmSummary(uvm, payload) {
  const host = $('#uvm-summary');
  if (!host) return;
  host.textContent = '';
  const run = (session && session.run) || {};
  const status = run.status || '';
  const errors = payload && payload.errors ? payload.errors : [];

  if (uvm && uvm.is_uvm) {
    const card = (label, value, cls) => el('div', { class: `uvm-card uvm-${cls}` },
      el('div', { class: 'uvm-num', text: String(value ?? 0) }),
      el('div', { class: 'uvm-label', text: label }),
    );
    host.appendChild(el('div', { class: 'uvm-cards' },
      card('UVM_ERROR', uvm.errors, 'error'),
      card('UVM_FATAL', uvm.fatals, 'fatal'),
      card('UVM_WARNING', uvm.warnings, 'warning'),
      card('UVM_INFO', uvm.infos, 'info'),
    ));
    const tests = (uvm.tests || []).slice(0, 4);
    host.appendChild(el('div', { class: 'uvm-tests' },
      el('span', { class: 'uvm-tests-k', text: 'TEST' }),
      tests.length
        ? el('span', { class: 'uvm-test-list' }, ...tests.map((t) => el('code', { class: 'uvm-test', text: t })))
        : el('span', { class: 'uvm-no-test', text: '未检测到测试名' }),
      el('span', { class: 'uvm-verdict ' + ((uvm.errors || uvm.fatals) ? 'is-fail' : 'is-pass'), text: (uvm.errors || uvm.fatals) ? 'UVM FAIL' : 'UVM PASS' }),
    ));
  } else {
    host.appendChild(el('div', { class: 'log-plain-summary' },
      el('span', { class: 'plain-chip ' + (status === 'passed' ? 'is-pass' : 'is-fail'), text: status === 'passed' ? '运行通过' : '运行未通过' }),
      el('span', { class: 'plain-text', text: `错误/失败行 ${errors.length} 条` }),
    ));
  }
}

function appendHighlightedText(host, text, term) {
  if (!term) { host.textContent = text; return; }
  const low = text.toLowerCase();
  const t = term.toLowerCase();
  let pos = 0;
  while (true) {
    const i = low.indexOf(t, pos);
    if (i < 0) break;
    if (i > pos) host.appendChild(document.createTextNode(text.slice(pos, i)));
    host.appendChild(el('mark', { class: 'log-hit', text: text.slice(i, i + t.length) }));
    pos = i + t.length;
  }
  if (pos < text.length) host.appendChild(document.createTextNode(text.slice(pos)));
}

function renderLog(payload) {
  const d = drawerEls();
  const lines = (payload && payload.lines) || [];
  logState.uvm = (payload && payload.uvm) || null;
  logState.lines = lines;
  logState.total = (payload && payload.total_lines) || 0;
  renderUvmSummary(logState.uvm, payload);
  if (d.path) d.path.textContent = (payload && payload.path) || 'sim.log';
  if (d.count) {
    d.count.textContent = lines.length === logState.total
      ? `${logState.total} 行`
      : `显示 ${lines.length} / ${logState.total} 行`;
  }
  if (!d.lines) return;
  d.lines.textContent = '';
  if (!lines.length) {
    d.lines.appendChild(el('div', { class: 'log-empty' },
      el('div', { class: 'log-empty-title', text: '没有匹配的日志行' }),
      el('div', { class: 'log-empty-sub', text: d.grep && d.grep.value ? '没有过滤结果。' : 'sim.log 为空。' }),
    ));
  } else {
    const frag = document.createDocumentFragment();
    const term = (d.grep && d.grep.value) ? d.grep.value : '';
    for (const ln of lines) {
      const text = ln.text == null ? '' : String(ln.text);
      const cls = logLineClass(text);
      const row = el('div', { class: `log-line ${cls}`.trim(), dataset: { n: String(ln.n) } },
        el('span', { class: 'log-n', text: String(ln.n) }),
        el('span', { class: 'log-text' }),
      );
      appendHighlightedText(row.querySelector('.log-text'), text, term);
      frag.appendChild(row);
    }
    d.lines.appendChild(frag);
    d.lines.scrollTop = d.lines.scrollHeight;
  }
  // error indicator: dock-tab dot (v0.10; the top-bar Log button was removed)
  const uvm = logState.uvm || {};
  const hasErr = (payload && payload.errors && payload.errors.length) || (uvm.errors || 0) + (uvm.fatals || 0) > 0;
  for (const id of ['log-error-dot', 'dock-log-dot']) {
    const dot = document.getElementById(id);
    if (dot) dot.hidden = !hasErr;
  }
}

async function fetchLog() {
  const d = drawerEls();
  if (!d.lines) return;
  // A filter change while a request is in flight must not be dropped:
  // remember it and re-fetch as soon as the current response lands.
  if (logState.loading) { logState.queued = true; return; }
  logState.loading = true;
  logState.queued = false;
  try {
    const grep = (d.grep && d.grep.value || '').trim();
    const errorsOnly = !!(d.errorsOnly && d.errorsOnly.checked);
    // v0.11: keep the ENTIRE log — `all: true` asks the server for every line (no tail cap).
    const payload = await api.getLog({ all: true, grep, errorsOnly });
    renderLog(payload);
  } catch (err) {
    d.lines.textContent = '';
    d.lines.appendChild(el('div', { class: 'log-empty' },
      el('div', { class: 'log-empty-title', text: '加载日志失败' }),
      el('div', { class: 'log-empty-sub', text: String((err && err.message) || err) }),
    ));
  } finally {
    logState.loading = false;
    if (logState.queued) {
      logState.queued = false;
      fetchLog();
    }
  }
}

function setupLogDrawer() {
  const d = drawerEls();
  if (!d.drawer) return;
  const closeBtn = $('#log-close');
  if (closeBtn) closeBtn.addEventListener('click', closeLog);
  if (d.scrim) d.scrim.addEventListener('click', closeLog);
  const refresh = $('#log-refresh');
  if (refresh) refresh.addEventListener('click', () => { if (logState.open) fetchLog(); else openLog(); });
  let timer = 0;
  if (d.grep) {
    d.grep.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (logState.open) fetchLog(); }, 160);
    });
    d.grep.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Escape') return;
      ev.preventDefault();
      ev.stopPropagation();
      // First Esc clears a non-empty filter (and reloads the full log);
      // a second Esc (or Esc on an empty filter) closes the drawer.
      if (d.grep.value) {
        d.grep.value = '';
        clearTimeout(timer);
        if (logState.open) fetchLog();
      } else {
        closeLog();
      }
    });
  }
  if (d.errorsOnly) d.errorsOnly.addEventListener('change', () => { if (logState.open) fetchLog(); });
}

/* ==========================================================================
 * Help / modals
 * ========================================================================== */

function openHelp() {
  const m = $('#help-modal');
  if (!m) return;
  m.hidden = false;
  requestAnimationFrame(() => m.classList.add('is-open'));
}
function closeHelp() {
  const m = $('#help-modal');
  if (!m) return;
  m.classList.remove('is-open');
  setTimeout(() => { m.hidden = true; }, 160);
}
function setupHelp() {
  const m = $('#help-modal');
  if (!m) return;
  const closeBtn = $('#help-close');
  if (closeBtn) closeBtn.addEventListener('click', closeHelp);
  m.addEventListener('pointerdown', (ev) => { if (ev.target === m) closeHelp(); });
  const helpBtn = $('#btn-help');
  if (helpBtn) helpBtn.addEventListener('click', openHelp);
}

/* ==========================================================================
 * Top bar / keyboard / buttons
 * ========================================================================== */

function paintRunMeta() {
  const run = (session && session.run) || {};
  const w = session && session.wave;
  setText('run-project', run.project || 'project');
  setText('run-id', run.run_id || '—');
  const badge = $('#status-badge');
  if (badge) {
    const st = run.status || 'unknown';
    badge.className = `badge badge-${st}`;
    badge.textContent = STATUS_LABEL[st] || String(st).toUpperCase();
    badge.title = `${run.summary || ''}${run.exit_code != null ? ` · exit ${run.exit_code}` : ''}`;
    // v0.35.0: a manual project (no simulator run) has no PASS/FAIL status —
    // the 「手动」 badge was removed from the top bar (user request).
    badge.hidden = (st === 'manual');
  }
  const proj = $('#run-project');
  if (proj) proj.title = run.project_dir || run.project || '';
  const uvm = run.uvm || {};
  const chip = $('#uvm-chip');
  if (chip) {
    if (uvm.is_uvm) {
      chip.hidden = false;
      const bad = (uvm.errors || 0) + (uvm.fatals || 0) > 0;
      chip.className = `uvm-chip ${bad ? 'is-fail' : 'is-pass'}`;
      chip.textContent = `UVM  E${uvm.errors || 0} · F${uvm.fatals || 0} · W${uvm.warnings || 0}`;
      chip.title = `UVM tests: ${(uvm.tests || []).join(', ') || '—'}`;
    } else {
      chip.hidden = true;
    }
  }
  // v0.35.0: the top-right timescale chip was removed — the wave toolbar's
  // 「时间单位」 selector shows the same information.  Keep the element lookup
  // tolerant for old builds.
  setText('index-engine', `index: ${session && session.index_engine || '—'}`);
  // v0.25.0: make indexer problems visible — pyslang diagnostics / include
  // issues land in session.index_notes; append a ⚠ marker + tooltip.
  try {
    const ie = $('#index-engine');
    if (ie) {
      const notes = (session && Array.isArray(session.index_notes)) ? session.index_notes : [];
      const diag = (session && session.index_diag) || null;
      if (notes.length) {
        ie.textContent = `index: ${session.index_engine || '—'} ⚠`;
        ie.title = notes.join('\n');
        ie.classList.add('is-warn');
      } else if (diag && diag.include_missing) {
        ie.textContent = `index: ${session.index_engine || '—'} ⚠`;
        ie.title = `有 ${diag.include_missing} 个 include 文件未找到`;
        ie.classList.add('is-warn');
      } else {
        ie.classList.remove('is-warn');
        ie.title = diag && diag.total ? `pyslang: ${diag.total} 条提示（0 错误）` : '';
      }
    }
  } catch { /* ignore */ }
}

/**
 * v0.14.5: apply a fresh /api/session payload IN PLACE (no page reload).
 * Used when only the top module changes: sources, waveform and the source
 * index are untouched, so only the session-derived UI has to be refreshed
 * (top used by the tree menu, missing-module banner, manual badge).  Keeping
 * the page alive preserves scroll positions, expanded tree nodes, open source
 * tabs and the waveform view — a full reload made the whole window flash.
 */
function applySessionInPlace(sess) {
  if (!sess) return;
  session = sess;
  const next = (sess.sources || []).map((f) => f.path);
  const cur = (source && source.files) ? source.files.map((f) => f.path) : [];
  if (source && (next.length !== cur.length || next.some((p, i) => p !== cur[i]))) source.setFiles(sess.sources || []);
  if (tree && typeof tree.setTop === 'function') tree.setTop(sess.top || '');
  paintRunMeta();
  if (projectUI) projectUI.updateSession(sess);
  // v0.14.6: the top module changed → re-scope / re-render ONLY the hierarchy
  // panel (fetch /api/hierarchy again); everything else stays untouched.
  refreshHierarchyForTop();
}

function setupTopButtons() {
  const on = (id, fn) => { const n = document.getElementById(id); if (n) n.addEventListener('click', fn); };
  on('bb-help', () => openHelp());
  on('empty-help', () => openHelp());
  on('btn-log', toggleLog);
  // v0.7: the top-right GTKWave button was removed — WaveBridge is the waveform
  // viewer itself; the backend /api/gtkwave + CLI `wavebridge gtkw` remain for
  // scripted exports but are no longer exposed in the UI.
  on('btn-zoom-in', () => wave && wave.zoomBy(1 / 1.5));
  on('btn-zoom-out', () => wave && wave.zoomBy(1.5));
  // v0.25.0: pan the waveform view by 30% of the current span per click
  on('btn-pan-left', () => wave && wave.panByFraction(-0.3));
  on('btn-pan-right', () => wave && wave.panByFraction(0.3));
  on('btn-fit', () => wave && wave.fit());
  on('btn-clear-waves', () => {
    if (!wave || !wave.rows.length) return;
    const n = wave.clearRows();
    if (n) toast(`已清空 ${n} 个波形`, 'info', { timeout: 1800, key: 'clear' });
  });
  // v0.31.0: 关闭波形（卸载当前波形 → 空状态 → 可载入新的波形文件）
  on('btn-close-wave', () => closeWave());
  on('sb-delta-clear', () => wave && wave.clearSecondary());
  syncPanButtons();
}

/**
 * v0.25.0: enable/disable the pan-left / pan-right toolbar buttons depending
 * on whether there is anything to shift to (the window is already at the
 * waveform start / end, or the whole range is visible / no waveform loaded).
 */
function syncPanButtons() {
  const left = document.getElementById('btn-pan-left');
  const right = document.getElementById('btn-pan-right');
  if (!left || !right) return;
  let canLeft = false;
  let canRight = false;
  try {
    if (wave && wave.wave && wave.view) {
      const start = Number(wave.wave.start);
      const end = Number(wave.wave.end);
      const t0 = Number(wave.view.t0);
      const t1 = Number(wave.view.t1);
      const eps = Math.max(1e-9, Math.abs(end - start) * 1e-9);
      canLeft = t0 > start + eps;
      canRight = t1 < end - eps;
    }
  } catch { canLeft = false; canRight = false; }
  left.disabled = !canLeft;
  right.disabled = !canRight;
  left.setAttribute('aria-disabled', canLeft ? 'false' : 'true');
  right.setAttribute('aria-disabled', canRight ? 'false' : 'true');
}

/* ==========================================================================
 * Info modals (仿真环境 / 关于) and top application menu bar
 * ========================================================================== */

function closeInfoModal(id) {
  const m = document.getElementById(id);
  if (!m) return;
  m.classList.remove('is-open');
  setTimeout(() => m.remove(), 180);
}

function showInfoModal(id, title, rows, note = '') {
  const prev = document.getElementById(id);
  if (prev) prev.remove();
  const card = el('div', { class: 'modal-card' },
    el('div', { class: 'modal-head' },
      el('div', { class: 'modal-title', text: title }),
      el('button', {
        class: 'tool-btn', type: 'button', 'aria-label': '关闭', html: icon('close', 15),
        on: { click: () => closeInfoModal(id) },
      }),
    ),
    el('div', { class: 'modal-body' },
      el('div', { class: 'info-rows' }, ...rows.map(([k, v, cls]) =>
        el('div', { class: 'info-row', dataset: { k: String(k) } },
          el('span', { class: 'info-k', text: k }),
          el('span', { class: `info-v${cls ? ' ' + cls : ''}`, text: String(v) }),
        ),
      )),
      note ? el('div', { class: 'help-note', text: note }) : null,
    ),
  );
  const m = el('div', {
    class: 'modal', id, role: 'dialog', 'aria-modal': 'true', attrs: { 'aria-label': title },
  }, card);
  m.addEventListener('pointerdown', (ev) => { if (ev.target === m) closeInfoModal(id); });
  document.body.appendChild(m);
  requestAnimationFrame(() => m.classList.add('is-open'));
  return m;
}

async function showSimEnv() {
  // v0.15.0: the old 仿真环境 info box is replaced by 设置 → 仿真器 (paths, scan, selection)
  return openSimSettings({ api, toast });
  // eslint-disable-next-line no-unreachable
  const res = await callDesktop('check_sim_tools');
  if (!res || res.ok === false) {
    if (res && res.error === 'desktop-unavailable') {
      toast('该功能在桌面版中可用', 'warn', { timeout: 2400, key: 'desktop' });
      return;
    }
    showInfoModal('env-modal', '仿真环境', [['检测失败', desktopErrorText(res), 'is-bad']],
      '未能在桌面壳中检测到仿真工具。');
    return;
  }
  const tools = res.tools || res.backends || {};
  const defs = [['iverilog', 'Icarus Verilog'], ['verilator', 'Verilator'], ['uvm', 'UVM 支持']];
  const rows = [];
  for (const [key, label] of defs) {
    const t = tools[key];
    if (!t) continue;
    const avail = typeof t === 'boolean' ? t : !!t.available;
    const version = t && t.version ? ` · ${t.version}` : '';
    const where = t && t.path ? ` · ${t.path}` : '';
    rows.push([label, `${avail ? '可用' : '不可用'}${version}${where}`, avail ? 'is-ok' : 'is-bad']);
  }
  if (!rows.length) rows.push(['后端', '未返回仿真工具信息']);
  showInfoModal('env-modal', '仿真环境', rows, '可在「仿真」菜单选择 Icarus Verilog / Verilator 运行当前项目，或打开项目并运行。');
}

async function showAbout() {
  let info = null;
  if (hasDesktopApi('app_info')) info = await callDesktop('app_info');
  const run = (session && session.run) || {};
  const ver = ((document.getElementById('app-version') || {}).textContent || 'v0.6.0').trim();
  const rows = [
    ['版本', ver],
    ['项目 / Run', `${run.project || '—'} / ${run.run_id || '—'}`],
    ['运行状态', run.status || '—'],
    ['后端 / 索引', `${run.backend || run.tool || run.simulator || run.backend_name || '—'} · index ${session && session.index_engine || '—'}`],
    ['桌面状态', desktopApiReady() ? '桌面版（pywebview 已连接）' : desktopFlag() ? '桌面版（等待 pywebview.api…）' : '浏览器模式（桌面功能不可用）'],
  ];
  if (info && info.ok !== false) {
    for (const [k, label] of [['desktop_version', '桌面壳版本'], ['python', 'Python'], ['run_dir', 'Run 目录']]) {
      if (info[k] != null) rows.push([label, String(info[k])]);
    }
  }
  showInfoModal('about-modal', '关于 WaveBridge', rows,
    'WaveBridge — RTL 仿真 · 波形 · 源码联动工作台。浏览器模式下依赖桌面壳的菜单项不可用。');
}

async function runCurrent(backend) {
  if (!desktopFlag()) {
    toast('该功能在桌面版中可用', 'warn', { timeout: 2400, key: 'desktop' });
    return null;
  }
  let label = backend === 'iverilog' ? 'Icarus Verilog' : backend === 'verilator' ? 'Verilator' : '';
  if (!label) {
    try {
      const sims = await api.simulators();
      if (sims && sims.selected && sims.selected !== 'auto') {
        const hit = (sims.simulators || []).find((x) => x.id === sims.selected);
        label = (hit && hit.name) || sims.selected;
      }
    } catch { /* ignore */ }
    label = label || '自动';
  }
  toast(`正在运行仿真（${label}）…`, 'info', { timeout: 2400, key: 'run' });
  startSimProgressPolling();
  const res = await callDesktop('run_current', backend);
  stopSimProgressPolling();
  if (!res || res.ok === false) {
    if (res && res.error === 'desktop-unavailable') {
      toast('该功能在桌面版中可用', 'warn', { timeout: 2400, key: 'desktop' });
      return res;
    }
    toast(`运行失败：${desktopErrorText(res)}`, 'error', { timeout: 5200, key: 'run' });
    return res;
  }
  const how = res.summary || res.status || '完成';
  const dur = res.duration_s != null && Number.isFinite(Number(res.duration_s)) ? `（${Number(res.duration_s).toFixed(1)} s）` : '';
  toast(`运行完成：${how}${dur}`, 'success', { timeout: 3200, key: 'run' });
  return res;
}

/**
 * v0.14: "打开项目文件夹… / 打开 filelist… / 新建空白项目…".
 * Desktop: native picker via window.pywebview.api.pick_* / new_project.
 * Browser: a small prompt for a local path (the backend runs on this machine).
 */
async function openProjectPath({ pick = 'pick_project' } = {}) {
  if (desktopApiReady() && typeof window.pywebview !== 'undefined') {
    // v0.31.0: the desktop picker blocks inside the native dialog, so show the
    // overlay right before calling it; _start_for_run no longer force-loads the
    // wave/index, and the reloaded page's /api/boot reports the real progress.
    switchUI.show('正在打开项目…', '正在切换项目 / 波形…');
    const fn = { pick_project: 'pick_project', pick_filelist: 'pick_filelist', new_project: 'new_project' }[pick] || 'pick_project';
    try {
      const r = await window.pywebview.api[fn]();
      if (r && r.ok) { if (r.reload) location.reload(); else switchUI.hide(); return r; }
      switchUI.hide();
      return r;
    } catch (err) { switchUI.hide(); toast('打开失败：' + ((err && err.message) || err), 'error'); return null; }
  }
  const hint = pick === 'new_project'
    ? '输入项目文件夹的绝对路径（作为新项目根目录；可留空 = 当前目录）：'
    : (pick === 'pick_filelist' ? '输入 filelist (.f) 的绝对路径：' : '输入项目文件夹的绝对路径：');
  const p = window.prompt(hint, '');
  if (p === null) return null;
  switchUI.show('正在打开项目…', '正在切换项目 / 波形…');
  try {
    // payload:false → the server swaps the session and returns at once; the
    // reloaded page's /api/boot does the heavy load with a visible progress bar.
    const r = await api.projectOpen(p.trim() || null, Object.assign({ payload: false }, pick === 'new_project' ? { force_project: true } : {}));
    if (r && r.ok) { if (r.run_dir && r.reload) location.reload(); else switchUI.hide(); return r; }
    throw new Error((r && r.error) || '无法打开');
  } catch (err) {
    switchUI.hide();
    toast('打开失败：' + ((err && err.message) || err), 'error', { timeout: 4000 });
    return null;
  }
}

/* ==========================================================================
 * v0.31.0 — 关闭波形 / 打开新的波形文件
 *
 * closeWave(): POST /api/wave/close detaches the waveform from the session
 * (in memory only — run.json / project.json are NOT modified), then the page
 * reloads into the "已关闭波形" empty state with 「打开波形文件…」.
 * loadWaveFileByPath(): /api/project/update {wave_file} keeps the current RTL
 * and top (seeds a manual project for the run) and swaps the wave; with
 * payload:false the POST returns at once and the reloaded page's boot tracker
 * loads the new wave behind the progress overlay.
 * ========================================================================== */
async function closeWave() {
  if (!hasWave) return false;
  switchUI.show('正在关闭波形…', '正在卸载当前波形（不会删除文件）…');
  try {
    const res = await api.waveClose();
    if (!res || res.ok === false) throw new Error((res && res.error) || '关闭失败');
    location.reload();
    return true;
  } catch (err) {
    switchUI.hide();
    toast(`关闭波形失败：${(err && err.message) || err}`, 'error', { timeout: 3600, key: 'wave-close' });
    return false;
  }
}

async function loadWaveFileByPath(p) {
  if (!p) return false;
  switchUI.show('正在载入波形…', '正在切换波形文件…');
  try {
    const res = await api.projectUpdate({ wave_file: p, payload: false });
    if (!res || !res.ok) throw new Error((res && res.error) || '载入失败');
    location.reload();
    return true;
  } catch (err) {
    switchUI.hide();
    toast(`载入波形失败：${(err && err.message) || err}`, 'error', { timeout: 4600, key: 'wave-open' });
    return false;
  }
}

async function openWaveFile() {
  let p = null;
  try {
    if (desktopApiReady() && window.pywebview && window.pywebview.api && typeof window.pywebview.api.pick_wave_file === 'function') {
      const r = await window.pywebview.api.pick_wave_file();
      if (r && r.cancelled) return false;
      if (r && r.ok && r.path) p = r.path;
      else if (r && r.error) { toast('打开失败：' + r.error, 'error', { timeout: 3600, key: 'wave-open' }); return false; }
    } else {
      p = window.prompt('输入波形文件路径（VCD / FSDB / FST / GHW / VPD / WLF …）：', '');
    }
  } catch (err) {
    toast('打开失败：' + ((err && err.message) || err), 'error', { timeout: 3600, key: 'wave-open' });
    return false;
  }
  if (!p) return false;
  return loadWaveFileByPath(p);
}

function setupMenubar() {
  const host = $('#menubar');
  if (!host) return;
  const unitChildren = TIME_UNIT_OPTS.map(([u, l]) => ({
    label: u === 'auto' ? '自动（跟随 timescale）' : l,
    checked: () => !!wave && wave.timeUnit === u,
    action: () => applyTimeUnit(u),
  }));
  const menus = [
    {
      id: 'file', label: '文件', items: [
        // ---- v0.14: manual projects (work in both browser and desktop) ----
        { label: '打开项目文件夹…', icon: 'folder', action: () => openProjectPath({ pick: 'pick_project' }) },
        { label: '打开项目并运行…', shortcut: 'Ctrl+Shift+B', icon: 'pulse', desktop: true, action: () => desktopCall('choose_and_run') },
        { label: '打开 filelist…', icon: 'code', action: () => openProjectPath({ pick: 'pick_filelist' }) },
        { label: '项目设置…', shortcut: 'Ctrl+P', icon: 'layers', action: () => projectUI ? projectUI.openProjectModal() : null },
        { label: '新建空白项目…', icon: 'plus', action: () => openProjectPath({ pick: 'new_project' }) },
        { label: '波形转换 (VCD ⇄ FSDB)…', icon: 'wave', action: () => projectUI ? projectUI.openConvert() : null },
        { separator: true },
        // ---- original run-based entries (desktop only) ----
        { label: '打开 Run…', shortcut: 'Ctrl+O', icon: 'folder', desktop: true, action: () => desktopCall('open_run', { cancelMsg: '已取消打开 Run' }) },
        { label: '打开波形文件…', shortcut: 'Ctrl+Shift+W', icon: 'wave', desktop: true, action: () => desktopCall('open_wave_file', { cancelMsg: '已取消打开波形文件' }) },
        { label: '打开 RTL 文件…', icon: 'code', desktop: true, action: () => desktopCall('open_rtl_files', { cancelMsg: '已取消打开 RTL 文件' }) },
        { separator: true },
        { label: '关闭当前 Run', shortcut: 'Ctrl+W', icon: 'close', desktop: true, action: () => desktopCall('close_run') },
        { label: '退出', shortcut: 'Alt+F4', icon: 'close', desktop: true, action: () => desktopCall('quit') },
      ],
    },
    {
      id: 'sim', label: '仿真', items: [
        // v0.18.0: simulator settings moved here from 设置, separated from the run button by a line.
        { label: '运行仿真', shortcut: 'F5', icon: 'pulse', desktop: true, action: () => runCurrent('auto') },
        { separator: true },
        { label: '仿真器…', icon: 'terminal', action: () => openSimSettings({ api, toast }) },
      ],
    },
    {
      id: 'settings', label: '设置', items: [
        {
          label: '语言', icon: 'keyboard',
          children: (() => {
            const out = languageList().map((l) => ({
              label: l.nativeName || l.name || l.code,
              checked: () => l.code === (window.__wbLang && window.__wbLang.code),
              action: () => selectLanguage(api, l.code),
            }));
            if (!out.length) out.push({ label: '中文', checked: () => true, action: () => {} });
            return out;
          })(),
        },
      ],
    },
    {
      id: 'view', label: '视图', items: [
        { label: '日志 / UVM 报告', shortcut: 'L', icon: 'log', action: () => toggleLogSheet() },
        { separator: true },
        {
          label: '主色调', icon: 'layers',
          children: (() => {
            const th = window.__wavebridgeTheme;
            const presets = (th && typeof th.presets === 'function') ? th.presets() : [];
            const out = presets.map((p) => ({
              label: p.name,
              checked: () => { const t = window.__wavebridgeTheme; return !!(t && t.current && t.current.preset === p.id); },
              action: () => { const t = window.__wavebridgeTheme; if (t && t.set) t.set(p.id); },
            }));
            if (out.length) out.push({ separator: true });
            out.push({ label: '自定义颜色…', action: () => { const t = window.__wavebridgeTheme; if (t && t.open) t.open(); } });
            return out;
          })(),
        },
        { label: '界面配置…', shortcut: 'T', icon: 'layers', action: () => { const t = window.__wavebridgeTheme; if (t && t.open) t.open(); else toast('主题模块未加载', 'warn'); } },
        { label: 'Fit 全部范围', shortcut: 'F', icon: 'fit', action: () => { if (wave) wave.fit(); } },
        { label: '时间单位', icon: 'clock', children: unitChildren },
        { label: '重置面板布局', icon: 'refresh', action: () => { if (layout) { layout.reset(); toast('面板布局已重置', 'info', { timeout: 1600, key: 'layout' }); } } },
      ],
    },
    {
      id: 'help', label: '帮助', items: [
        { label: '快捷键与操作指南', shortcut: '?', icon: 'keyboard', action: () => openHelp() },
        { label: '关于 WaveBridge', icon: 'info', action: () => showAbout() },
      ],
    },
  ];
  menubar = createMenuBar({ host, menus: translateMenus(menus), canUseDesktop: desktopFlag });
  const sel = $('#time-unit-select');
  if (sel) {
    sel.textContent = '';
    for (const [u, l] of TIME_UNIT_OPTS) sel.appendChild(el('option', { value: u, text: l }));
    sel.addEventListener('change', () => applyTimeUnit(sel.value));
  }
  syncTimeUnitUI();
}

function setupKeyboard() {
  document.addEventListener('keydown', (ev) => {
    const key = ev.key;
    if (key === 'Escape') {
      if (menubar && menubar.openIndex >= 0) { menubar.close(); return; }
      // v0.7: the logic / search modals manage their own Esc handling, but the
      // global handler must also close them when focus is outside the dialog.
      const searchModal = $('#search-modal');
      if (searchModal && !searchModal.hidden && wave) { wave.closeSearchModal(); return; }
      const logicModal = $('#logic-modal');
      if (logicModal && !logicModal.hidden && wave) { wave.closeLogicDialog(); return; }
      const dyn = document.querySelector('.modal.is-open:not(#help-modal)');
      if (dyn) { dyn.classList.remove('is-open'); setTimeout(() => dyn.remove(), 180); return; }
      const help = $('#help-modal');
      if (help && !help.hidden) { closeHelp(); return; }
      if (logState.open) { closeLog(); return; }
      const sh = window.__wavebridgeShell;
      if (sh && sh.state && sh.state.sheet === 'log') { sh.showSheet('wave'); return; }
      return;
    }
    if (ev.defaultPrevented) return;
    if (isEditable(ev.target)) return;
    // v0.31.0: Alt+← / Alt+→ = source navigation history (back / forward)
    if (ev.altKey && !ev.ctrlKey && !ev.metaKey && (key === 'ArrowLeft' || key === 'ArrowRight')) {
      const src = window.__wavebridge && window.__wavebridge.app && window.__wavebridge.app.source;
      if (src && typeof src.histGo === 'function') {
        ev.preventDefault();
        src.histGo(key === 'ArrowLeft' ? -1 : 1);
      }
      return;
    }
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (!wave) return;

    if (key === 'f' || key === 'F') {
      ev.preventDefault();
      wave.fit();
    } else if (key === 'ArrowLeft' || key === 'ArrowRight') {
      ev.preventDefault();
      wave.nudgeCursor((key === 'ArrowLeft' ? -1 : 1) * (ev.shiftKey ? 10 : 1));
    } else if (key === 'Delete' || key === 'Backspace') {
      ev.preventDefault();
      const removed = wave.removeSelected();
      if (removed) toast('已移除选中的波形行', 'info', { timeout: 1400, key: 'remove' });
    } else if (key === '/' ) {
      ev.preventDefault();
      const s = $('#tree-search');
      if (s) { s.focus(); s.select(); }
    } else if (key === 'l' || key === 'L') {
      ev.preventDefault();
      toggleLogSheet();
    } else if (key === '?' ) {
      ev.preventDefault();
      openHelp();
    }
  });
}

/* ==========================================================================
 * Main
 * ========================================================================== */

/* ==========================================================================
 * v0.9 data-aware tracing (信号追踪) — context for token double-click + row
 * double-click, and the "信号追踪" bottom sheet feed.
 * ========================================================================== */

/** Context for SourcePanel.traceToken(): which waveform row is "the cursor's" row. */
function traceContextFor(text) {
  const w = wave;
  const empty = { tick: null, signalPath: '', signalName: '' };
  if (!w || !text) return empty;
  const baseOf = (r) => {
    let n = (r && r.sig && r.sig.name) || '';
    if (r && r.isBit) n = n.replace(/\[\d+\]$/, '');
    return n;
  };
  const match = (r) => !!(r && r.sig && !r.expr && baseOf(r) === text);
  let sel = null;
  if (w.selectedId != null) {
    sel = (typeof w.rowById === 'function' ? w.rowById(w.selectedId) : null) || (w.rows || []).find((r) => r.id === w.selectedId) || null;
  }
  if (match(sel)) return { tick: w.cursor, signalPath: sel.sig.path, signalName: text };
  const rows = (w.rows || []).filter(match);
  if (rows.length) {
    const pick = rows.find((r) => r.sig.src && r.sig.src.file && !r.hidden) || rows.find((r) => r.sig.src && r.sig.src.file) || rows[0];
    return { tick: w.cursor, signalPath: pick.sig.path, signalName: text };
  }
  return { tick: w.cursor, signalPath: '', signalName: '' };
}

/* ==========================================================================
 * v0.29.0 — source-token hover: signal value at cursor A
 * ========================================================================== */

const _hoverValueCache = new Map(); // `${signalId}@${tick}` -> raw bits string

/** Title for a hovered signal token: "<path> = <value>  @ <time>（游标 A）". */
function tokenHoverTitle(tok) {
  if (!wave || !hasWave || !tok) return null;
  const tick = wave.cursor;
  if (tick == null) return null;
  let sig = null;
  try {
    const res = resolveTokenSignals(tok);
    sig = res && res.sig;
  } catch { sig = null; }
  if (!sig) return null;
  const ts = (wave.wave && wave.wave.timescale) || null;
  const timeTxt = ts ? fmtTime(tick, ts) : String(tick);
  const row = (typeof wave.rowById === 'function' ? wave.rowById(sig.id) : null);
  const radix = row && typeof wave.effectiveRadix === 'function' ? wave.effectiveRadix(row) : 'hex';
  const fmt = (rv) => {
    let text = String(rv);
    try { text = formatCursorValue(rv, sig.width, radix).text; } catch { /* keep raw */ }
    return `${sig.path} = ${text}  @ ${timeTxt}（游标 A）`;
  };
  const key = `${sig.id}@${tick}`;
  let raw;
  if (row && row.series) {
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    raw = wave._rowValueAt(row, tick - off);
  }
  if (raw == null && _hoverValueCache.has(key)) raw = _hoverValueCache.get(key);
  if (raw != null) return fmt(raw);
  // Exact point value from the backend.  cached=1 keeps lazy (13 GB) traces
  // from starting a multi-second scan just to fill a tooltip.
  return api.getValues([sig.id], tick, undefined, { cachedOnly: true }).then((r) => {
    const vals = (r && r.values) || {};
    const v = vals[sig.id];
    if (v != null) {
      _hoverValueCache.set(key, v);
      return fmt(v);
    }
    return `${sig.path} = （尚未提取，未随波形载入）  @ ${timeTxt}（游标 A）`;
  }).catch(() => null);
}

function onTraceData(data, meta) {
  try {
    const sh = window.__wavebridgeShell;
    if (sh && typeof sh.updateTrace === 'function') sh.updateTrace(data || null);
  } catch (e) { /* ignore */ }
}

/** Data-aware trace for a waveform row (1-bit row double-click / "追踪选中行"). */
async function traceFromRow(row, opts = {}) {
  if (!source || !row) return false;
  const sig = row.sig || {};
  if (row.expr) { toast('派生信号没有源码位置', 'info', { timeout: 2200, key: 'trace-data' }); return false; }
  if (typeof source.traceDataAt !== 'function') { jumpToSource(sig); return false; }
  let base = sig.name || '';
  if (row.isBit) base = base.replace(/\[\d+\]$/, '');
  const src = sig.src || {};
  const inst = String(sig.path || '').includes('.') ? String(sig.path).slice(0, String(sig.path).lastIndexOf('.')) : '';
  try {
    const res = await source.traceDataAt({ text: base, file: src.file || '', line: src.line || 0, col: src.col || 0, tick: wave.cursor, signalPath: sig.path, signalName: base, openModal: true, instance: inst });
    if (res && res.data && res.data.best) return true;
  } catch (e) { /* fall through to plain jump */ }
  jumpToSource(sig);
  return false;
}

/**
 * v0.14: a missing module (instantiated but no source) is not part of the
 * elaborated hierarchy (pyslang cannot resolve it, and the regex fallback
 * skips it).  Synthesise hierarchy nodes for the textual instantiation sites
 * reported by modcheck (session.missing_modules) so the tree can show the
 * instance with a 缺源码 badge.
 */
function withMissingInstances(hierarchy, missingInfo) {
  if (!hierarchy || !missingInfo) return hierarchy;
  const missing = missingInfo.missing || [];
  const topMissing = missingInfo.missing_top && missingInfo.top && missingInfo.top.name
    ? [{ module: missingInfo.top.name, sites: [] }] : [];
  if (!missing.length && !topMissing.length) return hierarchy;
  const inst = (hierarchy.instances || []).slice();
  const byPath = new Map(inst.map((n) => [n.path, n]));
  const add = (path, module, parent) => {
    if (!path || byPath.has(path)) return null;
    const node = {
      path, name: path.split('.').pop(), module, parent: parent || null,
      depth: path.split('.').length - 1, def: null, signals: 0, subtree_signals: 0, _missing: true,
    };
    inst.push(node);
    byPath.set(path, node);
    return node;
  };
  for (const m of missing) {
    for (const s of (m.sites || [])) {
      const parents = inst.filter((n) => !n._missing && n.module === (s.parent_module || '') && n.path !== s.instance);
      parents.sort((a, b) => (a.depth || 0) - (b.depth || 0));
      const parent = parents[0];
      if (parent) add(`${parent.path}.${s.instance}`, m.module, parent.path);
      else if (!inst.length || (s.parent_module || '') === (missingInfo.top && missingInfo.top.name)) add(s.instance, m.module, null);
    }
  }
  for (const m of topMissing) {
    if (!inst.some((n) => n.module === m.module || n.path === m.module)) add(m.module, m.module, null);
  }
  if (inst.length === (hierarchy.instances || []).length) return hierarchy;
  const roots = Array.from(new Set(inst.filter((n) => !n.parent).map((n) => n.path)));
  // keep parent links consistent for synthesised children of synthesised nodes
  return Object.assign({}, hierarchy, { instances: inst, roots });
}

/**
 * v0.14.6: scope the hierarchy tree to the configured top module.
 *
 * The elaborated hierarchy always starts at the simulation top (e.g. tb), but
 * the user may declare another module as top (项目设置 / 右键「设为 top 模块」).
 * Then the tree should show the instances OF THAT MODULE (and their subtree)
 * as the roots.  Paths stay full (tb.dut…) so signal scopes still match.
 */
function withTopScope(hierarchy, topName) {
  if (!hierarchy) return hierarchy;
  const top = String(topName || '').trim();
  const inst = hierarchy.instances || [];
  const res = Object.assign({}, hierarchy, { top_scope: null });
  if (!top) return res;
  // only REAL instances: the synthetic “缺源码” placeholder nodes made by
  // withMissingInstances() must not turn a bogus top name into a fake scope
  const matched = inst.filter((i) => i && i.module === top && !i._missing);
  if (!matched.length) {
    res.top_scope = { name: top, applied: false, instances: 0 };
    return res;
  }
  const keep = new Set();
  for (const m of matched) {
    keep.add(m.path);
    for (const i of inst) if (i.path === m.path || i.path.startsWith(m.path + '.')) keep.add(i.path);
  }
  const roots = new Set(matched.map((m) => m.path));
  res.instances = inst.filter((i) => keep.has(i.path)).map((i) => (roots.has(i.path) ? Object.assign({}, i, { parent: null, depth: 0 }) : i));
  res.roots = matched.map((m) => m.path);
  res.top_scope = { name: top, applied: true, instances: matched.length };
  return res;
}

/**
 * v0.14.7: append source-list modules that do NOT appear in the (top-scoped)
 * instance hierarchy as root-level "仅源码" rows, side by side with the top.
 *
 * After scoping the tree to the chosen top (or for modules that are simply
 * never instantiated, e.g. picorv32_axi / picorv32_wb in the picorv32 demo),
 * their source would otherwise be unreachable from the hierarchy.  They are in
 * the source list, so they are listed next to the top: double-click opens the
 * module source, right-click can set them as top.
 *
 * A synthetic entry has path = module name (module names are unique; instance
 * paths are dotted instance paths), source_only:true, def = module_defs[name].
 */
function withSourceOnlyModules(hierarchy) {
  if (!hierarchy) return hierarchy;
  const inst = (hierarchy.instances || []).slice();
  const defs = hierarchy.module_defs || {};
  const seen = new Set();
  const paths = new Set();
  for (const i of inst) {
    if (!i) continue;
    if (i.module) seen.add(i.module);
    if (i.path) paths.add(i.path);
  }
  const added = [];
  for (const name of Object.keys(defs)) {
    if (seen.has(name) || paths.has(name)) continue;
    const d = defs[name] || {};
    added.push({
      path: name, name, module: name, parent: null, depth: 0,
      def: d, source_only: true, signals: 0, subtree_signals: 0,
    });
    seen.add(name);
    paths.add(name);
  }
  if (!added.length) return hierarchy;
  return Object.assign({}, hierarchy, {
    instances: inst.concat(added),
    source_only_modules: added.map((x) => x.name),
  });
}

/**
 * v0.14.6: refresh ONLY the hierarchy panel (fetch /api/hierarchy again and
 * re-render the tree, scoped to session.top).  Used after the top module is
 * changed — no page reload, no flash: waveform rows, source tabs, scroll
 * positions and the rest of the GUI stay exactly as they are.
 */
async function refreshHierarchyForTop() {
  if (!tree) return;
  let h = null;
  try {
    h = await api.getHierarchy();
  } catch { h = tree.hierarchy || null; }
  const sess = session || {};
  if (h) {
    tree.setData({
      hierarchy: withSourceOnlyModules(withTopScope(withMissingInstances(h, sess.missing_modules), sess.top)),
      signals: signalList,
      preserveView: true,
    });
  }
  if (typeof tree.setTop === 'function') tree.setTop(sess.top || '');
  try {
    const mm = sess.missing_modules || null;
    if (mm && typeof tree.setMissing === 'function') {
      tree.setMissing((mm.missing || []).map((m) => m.module).concat(mm.missing_top && mm.top && mm.top.name ? [mm.top.name] : []));
    }
  } catch { /* ignore */ }
}

/* ==========================================================================
 * v0.29.0 — startup / project-load progress overlay
 *
 * A 13 GB VCD, a 137-file source index or a project switch can take several
 * seconds.  Instead of an unresponsive window the overlay polls GET /api/boot
 * (non-blocking: the first call starts the load in a background thread and
 * reports stage / percent / detail) while /api/session waits for the result.
 * The overlay is dismissed as soon as the workbench is interactive.
 * ========================================================================== */
const bootUI = (() => {
  const STAGES = ['project', 'wave', 'index', 'payload'];
  const TITLE = {
    project: '正在打开项目…', wave: '正在载入波形…', index: '正在建立源码索引…',
    payload: '正在整理信号表…', done: '项目已就绪',
  };
  let t0 = Date.now();
  let pollActive = false;
  let elapsedTimer = null;
  let lastState = null;
  let apiMissing = false;

  function byId(id) { return document.getElementById(id); }
  function setText(id, v) { const n = byId(id); if (n && n.textContent !== v) n.textContent = v; }

  function setElapsed() {
    const n = byId('boot-elapsed');
    if (n) n.textContent = ((Date.now() - t0) / 1000).toFixed(1) + ' s';
  }

  function paint(st) {
    const ov = byId('boot-overlay');
    if (!ov || !st) return;
    lastState = st;
    const err = !!st.error;
    const done = !!st.done;
    ov.classList.toggle('is-error', err);
    ov.classList.toggle('is-done', done && !err);
    const title = err ? '载入失败' : (done ? TITLE.done : (TITLE[st.stage] || '正在打开项目…'));
    setText('boot-title', title);
    setText('boot-text', err ? '请查看下方的错误信息' : (done ? '' : (st.text || '')));
    setText('boot-detail', st.detail || '');
    let pct = Number(st.progress) || 0;
    if (done) pct = 100;
    pct = Math.max(0, Math.min(100, Math.round(pct)));
    const fill = byId('boot-bar-fill');
    if (fill) fill.style.width = pct + '%';
    setText('boot-pct', pct + '%');
    const stageIdx = done ? STAGES.length : Math.max(0, STAGES.indexOf(st.stage));
    document.querySelectorAll('#boot-stage i').forEach((n, i) => {
      n.classList.toggle('is-on', i < stageIdx || (done && i <= stageIdx));
      n.classList.toggle('is-active', !done && !err && i === stageIdx);
    });
    const e = byId('boot-err');
    if (e) { e.hidden = !err; e.textContent = err ? String(st.error || '未知错误') : ''; }
    const hint = byId('boot-hint');
    if (hint) hint.style.display = err ? 'none' : '';
  }

  async function poll() {
    if (pollActive || apiMissing) return;
    pollActive = true;
    try {
      while (pollActive) {
        let st = null;
        try {
          st = await api.getBoot();
        } catch (e) {
          // older backend / mock: no /api/boot — keep a simple animated overlay
          if (e && (e.status === 404 || e.status === 0)) { apiMissing = true; }
          st = null;
        }
        if (st && st.ok !== false) {
          paint(st);
          if (st.done) { pollActive = false; break; }
        } else if (apiMissing) {
          // fall back to a synthetic indeterminate stage
          setText('boot-text', '正在读取项目与波形…');
          const fill = byId('boot-bar-fill');
          if (fill) fill.style.width = '35%';
          setText('boot-pct', '…');
          break;
        }
        await new Promise((r) => setTimeout(r, 260));
      }
    } finally {
      pollActive = false;
    }
  }

  return {
    start() {
      t0 = Date.now();
      const ov = byId('boot-overlay');
      if (ov) { ov.classList.remove('is-hidden', 'is-done', 'is-error'); ov.removeAttribute('aria-hidden'); }
      if (elapsedTimer) clearInterval(elapsedTimer);
      elapsedTimer = setInterval(setElapsed, 250);
      setElapsed();
      poll();
    },
    /** after the server says done, the frontend still builds the DOM: show a final 99%. */
    frontend(text) {
      const ov = byId('boot-overlay');
      if (!ov || ov.classList.contains('is-hidden')) return;
      setText('boot-title', '正在准备界面…');
      setText('boot-text', text || '正在构建信号树与源码面板…');
      const fill = byId('boot-bar-fill');
      if (fill) fill.style.width = '99%';
      setText('boot-pct', '99%');
    },
    hide() {
      pollActive = false;
      if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; }
      const ov = byId('boot-overlay');
      if (ov && !ov.classList.contains('is-hidden')) {
        ov.classList.add('is-hidden');
        ov.setAttribute('aria-hidden', 'true');
      }
    },
    get state() { return lastState; },
  };
})();

/* ==========================================================================
 * v0.31.0 — immediate "switching" overlay
 *
 * The overlay used to appear only after POST /api/project/update|open returned
 * (the server built the whole session payload — 13 GB header read / .wbw index
 * / pyslang source index — inside the POST), so opening a big waveform sat on
 * the old page for several seconds before the progress bar showed up.  Now the
 * overlay is painted BEFORE the request; the POST returns as soon as the
 * session is swapped (`payload:false`) and the reloaded page's boot tracker
 * reports the real stages.
 * ========================================================================== */
const switchUI = {
  show(title, text) {
    const ov = document.getElementById('boot-overlay');
    if (!ov) return;
    ov.classList.remove('is-hidden', 'is-done', 'is-error');
    ov.removeAttribute('aria-hidden');
    const set = (id, v) => { const n = document.getElementById(id); if (n) n.textContent = v; };
    set('boot-title', title || '正在切换项目…');
    set('boot-text', text || '正在准备工作区…');
    set('boot-detail', '');
    set('boot-elapsed', '');
    set('boot-pct', '…');
    const fill = document.getElementById('boot-bar-fill');
    if (fill) { fill.style.width = '6%'; fill.style.transition = 'none'; }
    const err = document.getElementById('boot-err'); if (err) { err.hidden = true; err.textContent = ''; }
    const hint = document.getElementById('boot-hint'); if (hint) hint.style.display = '';
    document.querySelectorAll('#boot-stage i').forEach((n) => n.classList.remove('is-on', 'is-active'));
  },
  hide() {
    const ov = document.getElementById('boot-overlay');
    if (ov) { ov.classList.add('is-hidden'); ov.setAttribute('aria-hidden', 'true'); }
  },
};
window.__wbShowSwitchOverlay = (title, text) => switchUI.show(title, text);
window.__wbHideSwitchOverlay = () => switchUI.hide();

async function boot() {
  showError(null);
  bootUI.start();
  let sess;
  try {
    sess = await api.getSession();
  } catch (err) {
    bootUI.hide();
    showError(err);
    return;
  }
  session = sess;
  const run = sess.run || {};
  const sw = sess.wave || null;
  hasWave = !!sw;
  viewKey = `wavebridge.view.v1:${run.run_id || 'run'}:${run.wave_file || run.waveform || ''}`;

  // ---- signals + design hierarchy (fetched in parallel) -------------------
  // /api/hierarchy needs the elaborated instance tree; older backends (404)
  // and the mock server do not have it → fall back to a scope tree derived
  // from /api/signals inside HierarchyTree.
  let hierarchy = null;
  const [sigRes, hierRes] = await Promise.allSettled([api.getSignals(''), api.getHierarchy()]);
  if (sigRes.status === 'fulfilled') {
    const sg = sigRes.value;
    signalList = Array.isArray(sg && sg.signals) ? sg.signals : [];
  } else {
    signalList = [];
    toast(`加载信号列表失败：${(sigRes.reason && sigRes.reason.message) || sigRes.reason}`, 'error', { timeout: 4000 });
  }
  if (hierRes.status === 'fulfilled') hierarchy = hierRes.value;
  signalById.clear();
  for (const s of signalList) signalById.set(s.id, s);

  // ---- wave view ---------------------------------------------------------
  if (sw) {
    wave = new WaveView({
      api, root: $('#wave-panel'), toast,
      onRowsChanged: (reason) => {
        refreshAdded();
        // v0.20.0: the wave-head '波形 N 行' label is gone; the dock-tab badge is the single
        // visible row count — refresh it right away instead of waiting for the 400ms poll.
        try { if (window.__wavebridgeShell && window.__wavebridgeShell.updateWaveBadge) window.__wavebridgeShell.updateWaveBadge(); } catch { /* ignore */ }
      },
      onRowSelect: (sig) => {
        if (!sig) return;
        if (tree) tree.flashPaths([sig.id]);
      },
      // v0.9: double-click a 1-bit waveform row = 跳转数据来源 (auto-jump to the
      // assignment that produced the value at cursor A; multiple origins open
      // the 信号追踪 view; falls back to the RTL declaration when no source is
      // found).  Multi-bit rows double-click = expand bits (v0.8); analog rows,
      // plain click and Enter keep the v0.6 jump-to-declaration behaviour.
      onRowActivate: (sig, meta) => {
        const from = (meta && meta.from) || '';
        if (from === 'label-dblclick' && sig && sig.width === 1 && sig.direction !== 'derived') {
          const row = (wave.rows || []).find((r) => r.sig === sig || (r.sig && r.sig.path === sig.path && r.sig.id === sig.id));
          if (row && !row.expr) { traceFromRow(row); return; }
        }
        jumpToSource(sig);
      },
      onStateChange: () => { scheduleSave(); syncPanButtons(); },
      onTimeUnitChange: () => { syncTimeUnitUI(); },
    });
    wave.setSignalList(signalList);
    wave.setWave({
      start: sw.start, end: sw.end, timescale: sw.timescale,
      windowed: !!sw.windowed, storage: sw.storage || 'memory', changesTotal: sw.changes_total || 0,
      lazy: !!sw.lazy,
    });
  }

  // ---- resizable pane layout (tree|source splitters, persistence) ---------
  layout = setupLayout({ workbench: $('#workbench'), wave });

  // ---- design hierarchy tree (top-left) -----------------------------------
  tree = new HierarchyTree({
    root: $('#tree-root'),
    search: $('#tree-search'),
    countEl: $('#tree-count'),
    onAdd: (sig) => addSignal(sig),
    onAddMany: (all, path) => addSignals(all, { label: path }),
    onSelect: (sig) => {
      if (!sig) return;
      // Always route through jumpToSource: signals without a source location
      // (e.g. tb.check.expected, or files that were not indexed) get the
      // explanatory warning toast instead of silently doing nothing.
      jumpToSource(sig);
      if (wave && wave.rowById(sig.id)) wave.flashLinked([sig.id]);
    },
    onJump: (sig) => jumpToSource(sig),
    // Double-click an instance / module badge → open the module definition
    // line and flash the module-name token.  A missing file (not in sources[])
    // gets a toast instead of silently doing nothing.
    onOpenSource: async (loc, node) => {
      if (!source) return;
      const ok = await source.reveal(loc);
      if (!ok) {
        toast(`源码文件 ${loc.file} 不在本次运行的源文件列表中，无法打开 ${node.module || node.name || node.path} 的定义`, 'warn', { timeout: 3200, key: 'src-jump' });
      }
    },
    onNotice: (msg, kind) => toast(msg, kind || 'info', { timeout: 2600, key: 'tree' }),
    // v0.14.4: hierarchy right-click → 设为 top 模块 (POST /api/project/update {top})
    onSetTop: async (node, mod) => {
      if (!mod) return;
      try {
        const res = await api.projectUpdate({ top: mod });
        if (!res || !res.ok) throw new Error((res && res.error) || '设置 top 失败');
        // v0.14.5: no location.reload() — flash-free in-place session update
        if (res.session) applySessionInPlace(res.session);
        toast(`已将 ${mod} 设为 top 模块`, 'success', { timeout: 1600, key: 'tree-top' });
      } catch (err) {
        toast(`设置 top 失败：${String((err && err.message) || err)}`, 'error', { timeout: 3600, key: 'tree-top' });
      }
    },
  });
  if (typeof tree.setTop === 'function') tree.setTop(sess.top || '');
  tree.setData({ hierarchy: withSourceOnlyModules(withTopScope(withMissingInstances(hierarchy, sess && sess.missing_modules), sess && sess.top)), signals: signalList });
  // v0.14: mark hierarchy instances whose module has no source (def missing)
  try {
    const mm = (sess && sess.missing_modules) || null;
    if (mm && typeof tree.setMissing === 'function') {
      tree.setMissing((mm.missing || []).map((m) => m.module).concat(mm.missing_top && mm.top && mm.top.name ? [mm.top.name] : []));
    }
  } catch { /* ignore */ }

  // ---- source panel ------------------------------------------------------
  source = new SourcePanel({
    api,
    root: $('#source-panel'),
    onTokenClick: (tok) => onTokenClick(tok),
    onTokenAdd: (tok, rect, opts) => addFromToken(tok, rect, {
      modifier: !!(opts && opts.modifier),
      alt: !!(opts && opts.alt),
    }),
    onTokenDragStart: (tok, ev) => writeDragPayload(ev, dragPayloadFromToken(tok, ev)),
    onFileChange: () => {},
    // v0.7: save / cancel / trace feedback → shared toaster
    onToast: (msg, kind = 'info', opts = {}) => toast(msg, kind, opts),
    // v0.7: add one signal picked from the code-trace modal (never closes it)
    onTraceAdd: (sig) => {
      const full = signalById.get(sig.id) || findSignalByRef(sig.path) || findSignalByRef(sig.name) || sig;
      return addSignal(full);
    },
    // v0.9: data-aware trace context (cursor A + the row the user selected)
    getTraceContext: (text) => traceContextFor(text),
    // v0.9: feed the 信号追踪 bottom sheet with the latest data-trace result
    onTraceData: (data, meta) => onTraceData(data, meta),
    // v0.18.0: source token right-click → copy the signal's waveform hierarchy path
    getTokenSignals: (tok) => signalsForTargets(tok.targets || []),
    // v0.29.0: hover a signal token → value at cursor A (null / no tooltip without a waveform)
    onTokenHover: (tok) => tokenHoverTitle(tok),
    // v0.29.0: instance-aware signal path for a token (centrality for trace)
    resolveTokenSignal: (tok) => { try { const r = resolveTokenSignals(tok); return (r && r.sig && r.sig.path) || ''; } catch { return ''; } },
  });
  source.setFiles(sess.sources || []);

  // ---- misc UI -----------------------------------------------------------
  paintRunMeta();
  setupTopButtons();
  await initI18n(api);
  setupMenubar();
  applyStaticI18n();
  startDomI18n(document.body);
  // the hierarchy count was rendered before the language strings were loaded → repaint it
  try { await refreshHierarchyForTop(); } catch { /* ignore */ }
  setupLogDrawer();
  setupHelp();
  setupEmptyState();
  setupDropZones();
  setupKeyboard();

  // ---- source restore (v0.6): only ?file=&line= opens a file at boot ------
  // No file is opened automatically: the source panel starts empty and shows
  // the guide placeholder until the user double-clicks a hierarchy instance,
  // clicks the module badge, clicks a waveform row, or picks 源文件 ▾.
  const params = new URLSearchParams(location.search);
  const fileParam = params.get('file');
  const lineParam = parseInt(params.get('line') || '', 10);
  const files = (sess.sources || []).map((f) => f.path);
  if (fileParam && files.length) {
    const norm = fileParam.replace(/\\/g, '/');
    let target = files.includes(norm) ? norm : null;
    if (!target) {
      const base = norm.split('/').pop();
      target = files.find((f) => f.split('/').pop() === base) || null;
    }
    if (target) {
      await source.showFile(target);
      if (Number.isFinite(lineParam) && lineParam > 0) {
        await source.reveal({ file: target, line: lineParam, col: null });
      }
    } else {
      toast(`源码文件 ${fileParam} 不在本次运行的源文件列表中`, 'warn', { timeout: 3000, key: 'src-jump' });
    }
  }

  // ---- waveform restore ---------------------------------------------------
  if (hasWave) {
    const res = restoreView();
    refreshAdded();
    if (res.restored === 0 && !res.fromUrl) {
      // First visit: leave the canvas empty but make the empty state inviting.
      tree.setAddedIds(new Set());
    }
  }
  // Display time unit: ?tunit=ps|ns|us|ms|s wins, else the persisted view
  // state (wavebridge.view.v1), else auto (run timescale).
  if (hasWave && wave) {
    const paramsTU = new URLSearchParams(location.search);
    const savedTU = (safeStorageGet(viewKey) || {}).timeUnit;
    const paramTU = paramsTU.get('tunit');
    const tu = TIME_UNITS.includes(paramTU) ? paramTU : (TIME_UNITS.includes(savedTU) ? savedTU : 'auto');
    wave.setTimeUnit(tu);
    syncTimeUnitUI();
  }

  bootUI.frontend('正在构建信号树与源码面板…');
  ready = true;
  $('#app').setAttribute('aria-busy', 'false');
  bootUI.hide();
  syncPanButtons();
  // v0.31.0: only offer 关闭波形 when a waveform is actually loaded
  try { const cw = document.getElementById('btn-close-wave'); if (cw) cw.hidden = !hasWave; } catch { /* ignore */ }
  // v0.9 shell: dock sheets / collapsible wave dock / terminal sidebar
  try { initShell({ api, toast, getWave: () => wave, getSource: () => source, getSession: () => session }); } catch (e) { console.error('[shell] init failed', e); }
  // v0.14: manual projects (项目设置 / filelist / top / 波形), convert modal, missing-module banner
  try {
    projectUI = initProjectUI({ api, toast, getSession: () => session, onSession: (s) => applySessionInPlace(s) });
    projectUI.updateSession(session);
    window.__wbOpenConvert = () => projectUI.openConvert();
    window.__wbOpenProject = () => projectUI.openProjectModal();
  } catch (e) { console.error('[project] init failed', e); }
  // deep links from the welcome hub / CLI: ?project=1 opens the project modal, ?convert=1 the converter
  try {
    const q = new URLSearchParams(location.search);
    if (q.get('project') && projectUI) setTimeout(() => projectUI.openProjectModal(), 120);
    if (q.get('convert') && projectUI) setTimeout(() => projectUI.openConvert(), 150);
    else if (q.get('missing') && projectUI) setTimeout(() => projectUI.openMissing(), 120);
  } catch { /* ignore */ }

  // v0.24.0: first-run onboarding wizard — pick the interface language and the
  // default simulator (the simulator step can be skipped) before using the
  // workbench.  The backend reports `needed: true` until it is completed or
  // skipped once; afterwards this is a cheap no-op.  Failures never block boot.
  try {
    const ob = await api.onboarding();
    if (ob && ob.needed) {
      const mod = await import('./src/onboarding.js');
      await mod.openOnboarding({ api, toast, info: ob });
    }
  } catch (e) { console.warn('[onboarding] skipped:', (e && e.message) || e); }

  // Failed runs: open the log sheet automatically so the error is visible.
  if (['failed', 'compile_error', 'timeout', 'error'].includes(run.status)) {
    const sh = window.__wavebridgeShell;
    const dockable = sh && typeof sh.showSheet === 'function' && !document.getElementById('log-drawer').classList.contains('is-docked');
    if (dockable) sh.showSheet('log');
    else openLog();
  }
}

function showError(err) {
  const screen = $('#error-screen');
  const app = $('#app');
  if (!screen) return;
  if (!err) {
    screen.hidden = true;
    if (app) app.classList.remove('is-hidden');
    return;
  }
  if (app) app.classList.add('is-hidden');
  screen.hidden = false;
  const msg = $('#error-msg');
  if (msg) {
    let text = (err && err.message) || String(err);
    if (err instanceof ApiError && err.isNetwork) {
      text = '连接被拒绝或服务已停止。请确认 `wavebridge view <run-dir>` 正在运行，并且页面地址与终端打印的 URL 一致。';
    }
    msg.textContent = text;
  }
  const retry = $('#error-retry');
  if (retry) retry.onclick = () => location.reload();
}

// Reconnect automatically if the backend was not ready at first load.
window.addEventListener('error', (ev) => {
  if (ev && ev.message) console.error('[WaveBridge]', ev.message);
});

boot().catch((err) => {
  console.error('[WaveBridge] boot failed', err);
  try { bootUI.hide(); } catch { /* ignore */ }
  showError(err);
});

// expose for debugging / e2e tests
window.__wavebridge = {
  get app() { return { wave, source, tree, session, signalList, layout }; },
  get layout() { return layout; },
  get menubar() { return menubar; },
  addSignalByPath: (p) => { const s = findSignalByRef(p); return s ? addSignal(s) : false; },
  // v0.7: raw trace API (debug / e2e) — the modal itself is driven by SourcePanel
  traceToken: (text, file = '', line = 0, col = 0) => api.traceToken(text, file, line, col),
  // v0.7: logic-expression / value-search dialog hooks (debug / e2e)
  openLogicDialog: (id) => { return wave ? wave.openLogicDialog(id || null) : false; },
  openSearchModal: (id) => { return wave ? wave.openSearchModal(id) : false; },
  setTimeUnit: (u) => { applyTimeUnit(u); },
  desktop: { call: callDesktop, flag: desktopFlag, ready: desktopApiReady },
  api,
  // v0.24: first-run setup wizard (language + simulator) — debug / e2e helpers
  onboarding: {
    status: () => api.onboarding(),
    reset: () => api.onboardingReset(),
    state: () => (window.__wbOnboarding && typeof window.__wbOnboarding.state === 'function') ? window.__wbOnboarding.state() : null,
  },
  // v0.14: manual projects / convert / missing modules
  project: {
    open: () => projectUI && projectUI.openProjectModal(),
    convert: () => projectUI && projectUI.openConvert(),
    missing: () => projectUI && projectUI.openMissing(),
    openPath: (p, extra) => api.projectOpen(p, extra || {}),
    update: (patch) => api.projectUpdate(patch),
    get ui() { return projectUI; },
  },
  // v0.31.0: close the loaded waveform (in-memory only) / open another wave file
  waveCtl: {
    close: () => closeWave(),
    openFile: () => openWaveFile(),
    loadPath: (p) => loadWaveFileByPath(p),
  },
  // v0.9
  toast: (msg, kind = 'info', opts = {}) => toast(msg, kind, opts),
  traceFromRow: (row, opts) => traceFromRow(row, opts),
  traceCurrentRow: () => {
    if (!wave || wave.selectedId == null) return null;
    const row = (typeof wave.rowById === 'function' ? wave.rowById(wave.selectedId) : null) || (wave.rows || []).find((r) => r.id === wave.selectedId);
    return row ? traceFromRow(row) : null;
  },
  // v0.12: waveform row → source declaration (also used by the source drop)
  dragWaveRowToSource: (rowId) => dragWaveRowToSource(rowId),
  get lastDragResult() { return lastDragResult; },
  log: {
    open: () => openLog(),
    openDocked: () => openLog({ docked: true }),
    close: () => closeLog(),
    isDocked: () => !!logState.docked,
    isOpen: () => !!logState.open,
    fetch: () => fetchLog(),
  },
};
