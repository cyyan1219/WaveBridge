// WaveBridge viewer — waveform canvas engine (ruler, rows, zoom/pan, cursors).
// Native Canvas 2D with devicePixelRatio backing store; all drawing is merged
// into a single requestAnimationFrame. No dependencies.
import {
  el, clear, icon, clamp, colorAlpha, mixColor, formatValue, formatCursorValue,
  valueAt, indexAt, niceTicks, fmtTime, fmtFreq, unknownKind, RADIX_LABEL, RADIX_ORDER,
  TIME_UNITS, setTimeUnit as setDisplayTimeUnit, displayUnitName, displayToTicks,
} from './util.js';
import { showContextMenu } from './ui.js';

/** High-contrast EDA palette; colours are assigned in add order and persisted. */
export const PALETTE = [
  '#ffd166', '#5ee6a8', '#4cc9f0', '#c792ea', '#ff8fb1', '#ffa94d',
  '#a3e635', '#7aa2ff', '#f78c6c', '#5eead4', '#e879f9', '#facc15',
];

export const X_COLOR = '#ff5d6c';
export const Z_COLOR = '#ff9f43';
export const CURSOR_A_COLOR = '#f4f6fb';
export const CURSOR_B_COLOR = '#ffb454';

/** Context-menu labels: dec = unsigned decimal, signed = two's complement. */
export const RADIX_MENU_LABEL = {
  hex: 'HEX（十六进制）',
  bin: 'BIN（二进制）',
  dec: 'UNSIGNED（无符号十进制）',
  signed: 'SIGNED（有符号十进制）',
  ascii: 'ASCII',
};
export const RADIX_MENU_ORDER = ['hex', 'bin', 'dec', 'signed', 'ascii'];

const RULER_H = 44;
const PAD_L = 14;
const PAD_R = 18;
const HAT = 9;

/**
 * v0.13: 1-bit rows are 36px tall as well (was 26) so a single-bit waveform has
 * the same visual weight as a multi-bit bus box; the high/low levels below use
 * the same 7px inset as the bus box.
 */
export const ROW_H_MULTI = 36;
export const ROW_H_SINGLE = 36;
/** v0.4: click-to-snap threshold in CSS pixels (converted to ticks through xOf/tOf). */
export const SNAP_PX = 6;
/** v0.4: how long the snap highlight (canvas mark + toast + row class) stays visible. */
export const SNAP_FLASH_MS = 520;

/** v0.5: analog rows are taller so traces / dots / bars are readable. */
export const ANALOG_H = 72;
export const ANALOG_HEIGHTS = [48, 72, 96, 128];
export const ANALOG_MODES = ['line', 'step', 'dots', 'line-dots', 'bars'];
export const ANALOG_MODE_LABEL = {
  line: '折线', step: '阶梯', dots: '点阵', 'line-dots': '折线+点', bars: '柱状',
};
export const ANALOG_HEIGHT_LABEL = {
  48: '48 px 紧凑', 72: '72 px 标准', 96: '96 px 高', 128: '128 px 超高',
};

/**
 * v0.5: accept either a row object or a bare signal.
 * - row with `row.analog && width > 1` → row.analogH (default 72, 48/72/96/128)
 * - digital multi-bit → 36, 1-bit → 36 (v0.13: same height as multi-bit)
 */
export function rowHeight(x) {
  const sig = x && x.sig ? x.sig : x;
  if (x && x.sig && x.analog && sig && sig.width > 1) return x.analogH || ANALOG_H;
  return sig && sig.width > 1 ? ROW_H_MULTI : ROW_H_SINGLE;
}

const MONO = '"Cascadia Mono", "JetBrains Mono", "SFMono-Regular", "SF Mono", Consolas, "Liberation Mono", Menlo, monospace';

/** v0.11: value-search results are paginated in the list (ALL matches stay in the model). */
export const SEARCH_PAGE_SIZE = 20;

/** v0.8: single click on an expandable multi-bit row waits this long before
 *  jumping to source, so the second click of a double-click can cancel it. */
const BIT_CLICK_DELAY_MS = 230;

/**
 * v0.9: accent colours come from the active UI theme.  src/theme.js writes
 * --accent / --accent-rgb / --accent-2-rgb on :root and dispatches
 * `wavebridge:theme`; draw() resolves them ONCE per frame (never per row or
 * per sample) into this._accent / this._accentRgb / this._accent2Rgb.
 */
function readThemeVar(name, fallback) {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  } catch { return fallback; }
}

/**
 * v0.8: bit-row styling lives in a small <style> injected by wave.js so
 * style.css / index.html do not need to change for the new row type.
 */
const BIT_STYLE_ID = 'wb-bit-row-style';
function ensureBitRowStyles() {
  if (typeof document === 'undefined') return;
  if (document.getElementById(BIT_STYLE_ID)) return;
  const st = document.createElement('style');
  st.id = BIT_STYLE_ID;
  st.textContent = [
    '/* v0.8 bit rows — injected by wave.js */',
    '#wave-labels .wave-row.is-bit-row .row-main { padding-left: 16px; }',
    '#wave-labels .wave-row.is-bit-row .row-name { font-weight: 500; color: #d3e2f3; }',
    '#wave-labels .wave-row.is-bit-row .row-color { height: 44%; opacity: 0.9; }',
    '#wave-labels .wave-row.is-bit-row .row-scope { color: #8fa6c0; }',
    '#wave-labels .wave-row.is-bit-row .row-scope::after { content: ""; margin: 0; }',
    '#wave-labels .wave-row.has-bits { background: rgba(var(--accent-rgb), 0.045); }',
    '#wave-labels .wave-row.has-bits > .row-color { height: 76%; }',
    '#wave-labels .wave-row .row-bits-toggle { flex: none; align-self: center; display: inline-flex; align-items: center; justify-content: center; width: 15px; height: 16px; margin: 0 1px 0 0; padding: 0; border: 0; border-radius: 3px; background: transparent; color: #8fa6c0; font-family: "Segoe UI Symbol", "Cascadia Mono", Consolas, monospace; font-size: 10px; font-weight: 700; line-height: 1; cursor: pointer; }',
    '#wave-labels .wave-row .row-bits-toggle:hover { color: #eaf2fb; background: rgba(140, 180, 230, 0.18); }',
    '#wave-labels .wave-row .row-bits-toggle:focus-visible { outline: 1px solid var(--blue, #4cc9f0); outline-offset: 1px; }',
    '#wave-labels .wave-row.has-bits .row-bits-toggle { color: var(--accent); }',
    '/* v0.11 multi-select (Ctrl/⌘+click rows) — injected by wave.js so style.css need not change */',
    '#wave-labels .wave-row.is-multi-selected { background: rgba(var(--accent-rgb, 94, 230, 168), 0.10); box-shadow: inset 2px 0 0 var(--accent, #5ee6a8); }',
    '#wave-labels .wave-row.is-multi-selected:hover { background: rgba(var(--accent-rgb, 94, 230, 168), 0.15); }',
    '/* v0.11 search pager (injected by wave.js) */',
    '.search-pager { display: flex; align-items: center; gap: 8px; padding: 6px 12px 4px; flex: none; }',
    '.search-pager[hidden] { display: none; }',
    '.search-pager .btn { flex: none; }',
    '.search-page-info { min-width: 86px; text-align: center; font-size: 12px; color: var(--fg, #dbe6f2); font-variant-numeric: tabular-nums; }',
    '.search-page-size { margin-left: auto; font-size: 11px; color: var(--fg-dim, #8fa6c0); }',
  ].join('\n');
  (document.head || document.documentElement).appendChild(st);
}

export class WaveView {
  /**
   * @param {{api:any, root:HTMLElement, toast:Function, onRowsChanged?:Function,
   *          onRowActivate?:Function, onRowSelect?:Function, onStateChange?:Function,
   *          onRequestAdd?:Function}} opts
   */
  constructor({ api, root, toast, onRowsChanged, onRowActivate, onRowSelect, onStateChange, onTimeUnitChange }) {
    this.api = api;
    this.root = root;
    this.toast = toast || (() => {});
    this.onRowsChanged = onRowsChanged || (() => {});
    this.onRowActivate = onRowActivate || (() => {});
    this.onRowSelect = onRowSelect || (() => {});
    this.onStateChange = onStateChange || (() => {});
    this.onTimeUnitChange = onTimeUnitChange || (() => {});

    this.scrollEl = root.querySelector('#wave-scroll');
    this.labelsEl = root.querySelector('#wave-labels');
    this.plotEl = root.querySelector('#wave-plot');
    this.canvas = root.querySelector('#wave-canvas');
    this.rulerWrap = root.querySelector('#ruler-wrap');
    this.rulerCanvas = root.querySelector('#ruler-canvas');
    this.bodyEl = root.querySelector('#wave-body');
    this.emptyEl = root.querySelector('#wave-empty');
    this.countEl = root.querySelector('#wave-row-count');
    this.cornerLabel = root.querySelector('#value-cursor-label');
    this.radixGroup = null; // v0.3: radix controls live in the context menu only

    this.signalById = new Map();
    this.signals = [];
    this.rows = [];
    this.seriesCache = new Map();
    // v0.12: large traces are served from a disk index — only the visible time
    // window (plus the cursor) is fetched; `row.series` then holds that window.
    this.windowed = false;
    // v0.28.0: very large VCD opened header-only — samples are extracted per
    // signal on the first request (the server sends wave.lazy: true).
    this.lazy = false;
    this.storage = 'memory';
    this.changesTotal = 0;
    this._winSeq = 0;
    this._winBusy = false;     // v0.13: one window request in flight at a time
    this._winAgain = false;    // a newer pass was requested while busy
    this._winTimer = 0;
    this._winLast = null;      // {t0, t1, decimated, budget, raw} of the last window load
    this._exactSeq = 0;
    this.wave = { start: 0, end: 100, timescale: { value: 1, unit: 'ns', text: '1ns' } };
    this.view = { t0: 0, t1: 100 };
    this.cursor = 0;
    this.cursor2 = null;
    this.selectedId = null;
    this.selectedIds = new Set(); // v0.11: multi-selection (Ctrl/⌘+click); selectedId is the primary/last row
    this._batchDepth = 0;          // v0.11: >0 while _applyRows batches per-row mutations
    this._batchReasons = null;
    this.hover = null; // {x, y, tick, rowId}
    this.globalRadix = 'hex';
    this.timeUnit = 'auto'; // 'auto' | 'ps' | 'ns' | 'us' | 'ms' | 's' (display only)
    this.linked = new Set();
    this._linkedTimer = 0;
    this._raf = 0;
    this._dragRowId = null;
    this._dropTarget = null;
    this._dropInsertIndex = null;   // v0.5: external signal drag → insert index
    this._dropInsertY = null;       // v0.5: canvas y of the last drawn insert line
    this._offsetRowId = null;       // v0.5: row being edited in #offset-modal
    this._loadQueue = [];
    this._loadTimer = 0;
    this._loadFirstAt = 0;   // v0.36.0: first-queued timestamp for the lazy merge window
    this._plotW = 0;
    this._viewH = 0;
    this._hatch = new Map();
    this._pan = null;
    this._tip = null;
    this._destroyed = false;
    // v0.4: snap-to-edge state, edge index cache and analog scales
    this.lastSnap = null;      // {tick,rowId,signal,value,pixels} of the last snapped click
    this._snapFlash = null;    // {tick,rowId,until} short-lived highlight drawn on the canvas
    this._snapTimer = 0;
    this._edgeCache = new WeakMap(); // series array -> sorted tick[] of value-change edges
    this._analogScales = new Map();  // row.id -> {min,max,lo,hi,points,unknown} from the last draw
    // v0.7: logic expression dialog state, derived rows and value-search state
    this._exprSeq = 0;
    this._logicBound = false;
    this._logicCandidates = [];
    this._logicValid = null;
    this._searchBound = false;
    this._searchRowId = null;
    this._search = null;        // {rowId, spec, matches:[{tick, raw}], total, index, shown, page, pageSize}
    this._searchTimer = 0;
    this._searchReq = 0;        // v0.12: request token for async (server-side) search
    this._searchMarks = null;   // {rowId, ticks:[displayTick], index} drawn on the canvas
    // v0.8: delayed single-click activation (cancelled by a double-click) and
    // the bit-row expansion state. `_pendingActivate` = {id, sig} or null.
    this._clickTimer = 0;
    this._pendingActivate = null;

    ensureBitRowStyles();
    this._bind();
    // v0.9: re-tint the canvas + row labels as soon as the theme changes
    this._onTheme = () => {
      if (this._destroyed) return;
      this.scheduleDraw();
      this.renderLabels?.();
    };
    document.addEventListener('wavebridge:theme', this._onTheme);
    this.rowHeight = rowHeight; // v0.7: expose for tests / callers (same function used by draw + DOM)
    this._ensureTip();
    // v0.13: watchdog — recover a row left waiting for a window (e.g. after a
    // dropped response) without requiring any pointer interaction.
    this._winWatch = setInterval(() => {
      if (this._destroyed || !this.windowed || this._winBusy) return;
      const now = Date.now();
      const stale = this.rows.some((r) => r && !r.isBit && !r.expr && r.winLoading && !r.win && r._winSince && (now - r._winSince) > 2500);
      if (stale) this._scheduleWindowLoad();
    }, 1500);
    this._ro = new ResizeObserver(() => this.scheduleDraw());
    this._ro.observe(this.scrollEl);
    this._ro.observe(this.plotEl);
  }

  /* ------------------------------ session ------------------------------- */

  setSignalList(signals) {
    this.signals = signals || [];
    this.signalById = new Map(this.signals.map((s) => [s.id, s]));
  }

  setWave(wave) {
    const w = wave || {};
    this.windowed = !!w.windowed;
    this.lazy = !!w.lazy;
    this.storage = w.storage || (this.windowed ? 'disk' : 'memory');
    this.changesTotal = Number(w.changesTotal || 0);
    this._winLast = null;
    this._winSeq++;
    this.wave = {
      start: Number.isFinite(Number(w.start)) ? Number(w.start) : 0,
      end: Number.isFinite(Number(w.end)) ? Number(w.end) : 100,
      timescale: w.timescale || { value: 1, unit: 'ns', text: '1ns' },
    };
    if (this.wave.end <= this.wave.start) this.wave.end = this.wave.start + 1;
    this.view = { t0: this.wave.start, t1: this.wave.end };
    this.cursor = this.wave.start;
    this.cursor2 = null;
    this.hover = null;
    this.scheduleDraw();
    this._updateStatus();
  }

  hasWave() {
    return this.wave.end > this.wave.start;
  }

  /* ------------------------------ binding ------------------------------- */

  _bind() {
    const c = this.canvas;

    c.addEventListener('pointerdown', (ev) => this._onCanvasDown(ev));
    c.addEventListener('pointermove', (ev) => this._onCanvasMove(ev));
    c.addEventListener('pointerup', (ev) => this._onCanvasUp(ev));
    c.addEventListener('pointercancel', (ev) => this._onCanvasUp(ev, true));
    c.addEventListener('pointerleave', () => {
      if (this._pan) return;
      this.hover = null;
      this.scheduleDraw();
    });
    c.addEventListener('dblclick', (ev) => {
      ev.preventDefault();
      this.fit();
    });
    c.addEventListener('contextmenu', (ev) => this._onCanvasContext(ev));

    const rc = this.rulerCanvas;
    rc.addEventListener('pointerdown', (ev) => this._onRulerDown(ev));
    rc.addEventListener('pointermove', (ev) => this._onRulerMove(ev));
    rc.addEventListener('pointerup', (ev) => this._onRulerUp(ev));
    rc.addEventListener('pointercancel', (ev) => this._onRulerUp(ev, true));
    rc.addEventListener('pointerleave', () => {
      if (this._pan) return;
      if (this.hover) {
        this.hover = null;
        this.scheduleDraw();
      }
    });
    rc.addEventListener('dblclick', (ev) => {
      ev.preventDefault();
      this.fit();
    });
    rc.addEventListener('contextmenu', (ev) => this._onRulerContext(ev));

    // v0.4 wheel semantics (one handler on #wave-body covers labels, ruler and
    // canvas; the old duplicate listener on #ruler-wrap was removed):
    //   plain wheel          → vertical scroll of #wave-scroll
    //   Ctrl / ⌘ + wheel     → zoom anchored at the pointer (trackpad pinch)
    //   Shift + wheel / ΔX   → horizontal pan
    this.bodyEl.addEventListener('wheel', (ev) => this._onWheel(ev), { passive: false });

    // Middle button = secondary cursor B. Prevent the browser's autoscroll /
    // paste-on-middle-click behaviour on both the plot and the ruler.
    const blockMiddle = (ev) => { if (ev.button === 1) ev.preventDefault(); };
    c.addEventListener('mousedown', blockMiddle);
    c.addEventListener('auxclick', blockMiddle);
    rc.addEventListener('mousedown', blockMiddle);
    rc.addEventListener('auxclick', blockMiddle);

    this.scrollEl.addEventListener('scroll', () => {
      this.hover = null;
      this._hideTip();
      this.scheduleDraw();
    });

    this.labelsEl.addEventListener('click', (ev) => {
      const rowEl = ev.target.closest('.wave-row');
      if (!rowEl) return;
      const id = rowEl.dataset.id;
      // v0.8: the ▸/▾ button on a multi-bit row toggles its bit rows; never
      // select / jump to source from it.
      if (ev.target.closest('.row-bits-toggle')) {
        ev.preventDefault();
        ev.stopPropagation();
        this.toggleRowBits(id);
        return;
      }
      // The value pill of a failed row doubles as the "retry" button (it is
      // styled as clickable and its tooltip says 点击重试).
      if (ev.target.closest('.row-val.is-error')) {
        const row = this.rows.find((r) => r.id === id);
        if (row && row.expr) this._recomputeDerivedRows();
        else if (row && row.isBit) {
          // v0.8: a bit row has no loader of its own — retry its parent.
          const parent = this.rowById(row.bitOf);
          if (parent) this.loadSeriesForRows([parent], true);
          else this._recomputeBitRows();
        }
        else if (row) this.loadSeriesForRows([row], true);
        return;
      }
      if (this._suppressLabelClick) {
        this._suppressLabelClick = false;
        return;
      }
      // v0.11: Ctrl/⌘+click toggles this row in the multi-selection. It never
      // activates the row (no source jump, no pending delayed activation).
      if (ev.ctrlKey || ev.metaKey) {
        ev.preventDefault();
        this._cancelPendingActivate();
        this.selectRow(id, { additive: true });
        return;
      }
      this.selectRow(id);
      const row = this.rows.find((r) => r.id === id);
      if (!row) return;
      // v0.8: a single click on an expandable multi-bit row is delayed by
      // BIT_CLICK_DELAY_MS so a double-click (expand / collapse) never jumps
      // to source. 1-bit, analog and bit rows keep the immediate jump.
      if (this._canExpandBits(row)) this._scheduleRowActivate(row);
      else this.onRowActivate(row.sig, { from: 'label' });
    });
    this.labelsEl.addEventListener('dblclick', (ev) => {
      if (ev.target.closest('button')) return;
      const rowEl = ev.target.closest('.wave-row');
      if (!rowEl) return;
      const row = this.rows.find((r) => r.id === rowEl.dataset.id);
      if (!row) return;
      // v0.8: double-click the label area of a multi-bit row → expand / collapse
      // its bit rows; double-click a bit row → collapse its parent. The value
      // pill is not part of the label area and keeps the old jump behaviour.
      const onValue = !!ev.target.closest('.row-right');
      if (!onValue && (this._canExpandBits(row) || row.isBit)) {
        ev.preventDefault();
        this._cancelPendingActivate();
        this.toggleRowBits(row.id);
        return;
      }
      this._cancelPendingActivate();
      this.onRowActivate(row.sig, { from: 'label-dblclick' });
    });
    this.labelsEl.addEventListener('contextmenu', (ev) => {
      const rowEl = ev.target.closest('.wave-row');
      if (!rowEl) return;
      ev.preventDefault();
      const id = rowEl.dataset.id;
      // v0.11: right-clicking a row inside a multi-selection keeps the whole
      // selection and makes the clicked row the primary one.
      this._selectForContextMenu(id);
      this._showRowMenu(id, ev.clientX, ev.clientY);
    });
    this.labelsEl.addEventListener('keydown', (ev) => {
      const rowEl = ev.target.closest('.wave-row');
      if (!rowEl) return;
      if (ev.target.closest('button')) return;
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        this._cancelPendingActivate();
        this.selectRow(rowEl.dataset.id);
        const row = this.rows.find((r) => r.id === rowEl.dataset.id);
        if (row) this.onRowActivate(row.sig, { from: 'keyboard' });
      }
    });

    // HTML5 drag & drop row reordering
    this.labelsEl.addEventListener('dragstart', (ev) => {
      const rowEl = ev.target.closest && ev.target.closest('.wave-row');
      if (!rowEl) return;
      if (ev.target.closest('button')) {
        ev.preventDefault();
        return;
      }
      this._dragRowId = rowEl.dataset.id;
      rowEl.classList.add('is-dragging');
      try {
        ev.dataTransfer.effectAllowed = 'move';
        ev.dataTransfer.setData('application/x-wavebridge-row', rowEl.dataset.id);
        ev.dataTransfer.setData('text/plain', 'wb-row:' + rowEl.dataset.id);
      } catch { /* ignore */ }
      this._hideTip();
    });
    this.labelsEl.addEventListener('dragover', (ev) => {
      if (!this._dragRowId) return;
      ev.preventDefault();
      ev.stopPropagation();
      try { ev.dataTransfer.dropEffect = 'move'; } catch { /* ignore */ }
      this._computeDropTarget(ev.clientY);
    });
    this.labelsEl.addEventListener('dragleave', (ev) => {
      if (!this._dragRowId) return;
      if (ev.relatedTarget && this.labelsEl.contains(ev.relatedTarget)) return;
      this._clearDropIndicator();
    });
    this.labelsEl.addEventListener('drop', (ev) => {
      if (!this._dragRowId) return;
      ev.preventDefault();
      ev.stopPropagation();
      const dragId = this._dragRowId;
      const target = this._dropTarget;
      this._dragRowId = null;
      this._clearDropIndicator();
      const before = this.rows.map((r) => r.id).join(',');
      if (target) this.moveRowTo(dragId, target.id, target.after);
      else if (before === this.rows.map((r) => r.id).join(',')) {
        // noop — nothing to persist
      }
    });
    this.labelsEl.addEventListener('dragend', () => {
      this._dragRowId = null;
      this._clearDropIndicator();
      for (const n of this.labelsEl.querySelectorAll('.is-dragging')) n.classList.remove('is-dragging');
    });

  }

  /* ------------------------------ rows API ------------------------------ */

  rowById(id) {
    return this.rows.find((r) => r.id === id) || null;
  }

  ids() {
    return this.rows.map((r) => r.id);
  }

  /* ------------------------- v0.8 bit expansion -------------------------- */

  /**
   * True when `row` is a multi-bit digital row that can expand into bit rows:
   * a real signal (including array elements) or a multi-bit derived row.
   * 1-bit rows, analog rows and bit rows themselves are not expandable.
   */
  _canExpandBits(row) {
    if (!row || !row.sig || row.isBit) return false;
    if (!((row.sig.width || 1) > 1)) return false;
    if (row.analog) return false;
    return true;
  }

  /** Bit rows currently attached to a parent, in row order. */
  bitRowsOf(parentId) {
    return this.rows.filter((r) => r.isBit && r.bitOf === parentId);
  }

  /** Ids of the rows whose bit rows are currently open (debug / tests). */
  expandedBits() {
    return this.rows.filter((r) => r.bitsOpen).map((r) => r.id);
  }

  _sameSeries(a, b) {
    if (a === b) return true;
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) {
      if (!a[i] || !b[i] || a[i][0] !== b[i][0] || a[i][1] !== b[i][1]) return false;
    }
    return true;
  }

  /**
   * Extract one character of a parent sample. `raw` is a fixed-width
   * MSB-first string (may contain x/z); a single x/z stands for the whole
   * vector (VCD collapses fully-unknown values). k = 0 is the LSB.
   */
  _bitChar(raw, width, k) {
    let s = raw == null ? '' : String(raw);
    if (!s) return 'x';
    if (s.length === 1 && (s === 'x' || s === 'X' || s === 'z' || s === 'Z')) return s.toLowerCase();
    if (/^[xX]+$/.test(s)) return 'x';
    if (/^[zZ]+$/.test(s)) return 'z';
    s = s.padStart(width, '0');
    if (s.length > width) s = s.slice(-width);
    const ch = s[width - 1 - k];
    return ch == null ? 'x' : ch.toLowerCase();
  }

  /**
   * v0.8: derive a 1-bit series for bit `k` (0 = LSB) from a parent row's
   * series. Only value changes are recorded; x/z are preserved verbatim.
   * @returns {Array<[number,string]>|null} null while the parent has no series
   */
  _bitSeries(parentRow, k) {
    const series = parentRow && Array.isArray(parentRow.series) ? parentRow.series : null;
    if (!series || !series.length) return null;
    const width = Math.max(1, parentRow.sig.width || 1);
    const out = [];
    let last = null;
    for (const p of series) {
      if (!p) continue;
      const ch = this._bitChar(p[1], width, k);
      if (last === null || ch !== last) { out.push([p[0], ch]); last = ch; }
    }
    if (!out.length) out.push([series[0][0], 'x']);
    return out;
  }

  /**
   * Build one bit row for `parent` at bit index k (0 = LSB).
   * `saved` (restore) may carry color / hidden / radix / offset; when absent
   * the bit row inherits the parent's colour and current offset.
   */
  _makeBitRow(parent, k, saved = null) {
    const width = parent.sig.width || 1;
    const bitIndex = clamp(Math.round(Number(k) || 0), 0, width - 1);
    const bitId = `${parent.id}#b${bitIndex}`;
    const parentPath = parent.sig.path;
    const sig = {
      id: bitId,
      path: `${parentPath}[${bitIndex}]`,
      name: `${parent.sig.name}[${bitIndex}]`,
      width: 1, msb: bitIndex, lsb: bitIndex,
      scope: parent.sig.scope || 'top',
      direction: 'bit', type: 'bit',
      src: parent.sig.src || null,
    };
    const savedOff = saved && saved.offset != null && Number.isFinite(Number(saved.offset))
      ? Math.round(Number(saved.offset)) : null;
    const parentOff = Number.isFinite(Number(parent.offset)) ? Math.round(Number(parent.offset)) : 0;
    return {
      id: bitId, sig,
      color: (saved && saved.color) || parent.color || this.pickColor(),
      hidden: saved ? !!saved.hidden : false,
      radix: saved && saved.radix && RADIX_LABEL[saved.radix] ? saved.radix : null,
      analog: false, analogMode: 'line', analogH: null,
      offset: savedOff == null ? parentOff : savedOff,
      bitOf: parent.id, bitIndex, isBit: true,
      parentRef: { id: parent.id, name: parent.sig.name, path: parentPath },
      series: null, loading: false, error: null, errorCode: '',
    };
  }

  /**
   * v0.8: recompute every bit row from its parent's current series. Runs
   * before `_recomputeDerivedRows` (a formula may reference a bit row) and
   * after every rows / series change.
   */
  _recomputeBitRows({ quiet = false } = {}) {
    let changed = false;
    for (const row of this.rows) {
      if (!row.isBit) continue;
      const parent = this.rowById(row.bitOf);
      let err = null;
      let series = null;
      if (!parent) {
        err = '父信号已移除';
      } else {
        const k = row.bitIndex;
        const name = `${parent.sig.name}[${k}]`;
        const path = `${parent.sig.path}[${k}]`;
        if (row.sig.name !== name) { row.sig.name = name; changed = true; }
        if (row.sig.path !== path) { row.sig.path = path; changed = true; }
        if ((row.sig.src || null) !== (parent.sig.src || null)) { row.sig.src = parent.sig.src || null; changed = true; }
        if ((row.sig.scope || '') !== (parent.sig.scope || '')) { row.sig.scope = parent.sig.scope || 'top'; changed = true; }
        if (parent.error) err = `父信号不可用：${String(parent.error).slice(0, 48)}`;
        else if (parent.series) series = this._bitSeries(parent, k);
      }
      if (err) {
        if (row.error !== err || row.series !== null || row.loading) {
          row.error = err; row.errorCode = 'bit-parent'; row.series = null; row.loading = false;
          changed = true;
        }
      } else if (series) {
        if (!this._sameSeries(row.series, series)) {
          row.series = series; row.error = null; row.errorCode = ''; row.loading = false;
          changed = true;
        } else if (row.error || row.loading) {
          row.error = null; row.errorCode = ''; row.loading = false;
          changed = true;
        }
      } else if (row.series !== null || row.error || row.loading) {
        // parent is still loading (or its series has not arrived yet) → wait
        row.series = null; row.error = null; row.errorCode = ''; row.loading = false;
        changed = true;
      }
    }
    if (changed && !quiet) { this.updateValues(); this.scheduleDraw(); }
    return changed;
  }

  /** Drop transient per-row UI state for rows that are about to be removed. */
  _forgetRows(ids) {
    const set = ids instanceof Set ? ids : new Set(ids || []);
    if (!set.size) return;
    for (const id of set) this.selectedIds.delete(id);
    if (this.selectedId && set.has(this.selectedId)) this.selectedId = null;
    if (!this.selectedId && this.selectedIds.size) this.selectedId = Array.from(this.selectedIds).pop();
    for (const id of set) this.linked.delete(id);
    if (this._searchRowId && set.has(this._searchRowId)) this.closeSearchModal();
    if (this._offsetRowId && set.has(this._offsetRowId)) this._offsetRowId = null;
    if (this._dragRowId && set.has(this._dragRowId)) this._dragRowId = null;
    if (this._pendingActivate && set.has(this._pendingActivate.id)) this._cancelPendingActivate();
  }

  /** v0.8: remove the bit rows of the given parents (used when a row turns analog). */
  _dropBitsOf(parentIds) {
    const want = new Set(parentIds || []);
    if (!want.size) return 0;
    const drop = new Set();
    for (const r of this.rows) {
      if (r.isBit && want.has(r.bitOf)) drop.add(r.id);
      else if (!r.isBit && want.has(r.id)) r.bitsOpen = false;
    }
    if (!drop.size) return 0;
    this.rows = this.rows.filter((r) => !drop.has(r.id));
    this._forgetRows(drop);
    return drop.size;
  }

  _cancelPendingActivate() {
    if (this._clickTimer) { clearTimeout(this._clickTimer); this._clickTimer = 0; }
    this._pendingActivate = null;
  }

  /**
   * Delay a single click's source jump on an expandable multi-bit row. A
   * second click on the same row (double-click → toggle bits) cancels it; a
   * quick click on a different row flushes the earlier jump immediately.
   */
  _scheduleRowActivate(row) {
    const id = row.id;
    const pending = this._pendingActivate;
    if (this._clickTimer) {
      clearTimeout(this._clickTimer);
      this._clickTimer = 0;
      if (pending && pending.id !== id && this.rowById(pending.id)) {
        try { this.onRowActivate(pending.sig, { from: 'label' }); } catch { /* ignore */ }
      }
    }
    this._pendingActivate = { id, sig: row.sig };
    this._clickTimer = setTimeout(() => {
      this._clickTimer = 0;
      const p = this._pendingActivate;
      this._pendingActivate = null;
      if (p && this.rowById(p.id)) {
        try { this.onRowActivate(p.sig, { from: 'label' }); } catch { /* ignore */ }
      }
    }, BIT_CLICK_DELAY_MS);
  }

  /**
   * v0.8: expand one multi-bit row into `width` bit rows inserted right below
   * it, MSB → LSB. Returns false when the row cannot expand or is already open.
   */
  expandRowBits(id) {
    const row = this.rowById(id);
    if (!row || !this._canExpandBits(row)) return false;
    if (row.bitsOpen || this.rows.some((r) => r.isBit && r.bitOf === id)) return false;
    const width = row.sig.width || 1;
    const bits = [];
    for (let k = width - 1; k >= 0; k--) bits.push(this._makeBitRow(row, k));
    const at = this.rows.indexOf(row) + 1;
    this.rows.splice(at, 0, ...bits);
    row.bitsOpen = true;
    this._afterRowsChanged('bits-expand');
    return true;
  }

  /**
   * v0.8: collapse a parent row's bit rows (passing a bit row collapses its
   * parent). The parent row itself keeps its hidden / radix / offset / analog
   * state; bit rows are removed and their transient state dropped.
   */
  collapseRowBits(id) {
    const row = this.rowById(id);
    if (!row) return false;
    const pid = row.isBit ? row.bitOf : id;
    const parent = this.rowById(pid);
    const bits = this.rows.filter((r) => r.isBit && r.bitOf === pid);
    const wasOpen = !!(parent && parent.bitsOpen);
    if (!bits.length && !wasOpen) return false;
    const drop = new Set(bits.map((r) => r.id));
    if (parent) parent.bitsOpen = false;
    if (drop.size) this.rows = this.rows.filter((r) => !drop.has(r.id));
    this._forgetRows(drop);
    this._afterRowsChanged('bits-collapse');
    return true;
  }

  /** v0.8: collapse every expanded parent (全部信号 ▸ 全部折叠位). */
  collapseAllBits() {
    const drop = new Set(this.rows.filter((r) => r.isBit).map((r) => r.id));
    let was = false;
    for (const r of this.rows) if (r.bitsOpen) { r.bitsOpen = false; was = true; }
    if (!drop.size && !was) return 0;
    if (drop.size) this.rows = this.rows.filter((r) => !drop.has(r.id));
    this._forgetRows(drop);
    this._afterRowsChanged('bits-collapse');
    return drop.size;
  }

  /**
   * v0.8: toggle bit rows for a row. On a parent: expand if closed, collapse
   * if open. On a bit row: collapse its parent. Returns true when state changed.
   */
  toggleRowBits(id) {
    const row = this.rowById(id);
    if (!row) return false;
    const pid = row.isBit ? row.bitOf : id;
    const parent = this.rowById(pid);
    if (!parent) return false;
    const open = !!(parent.bitsOpen || this.rows.some((r) => r.isBit && r.bitOf === pid));
    if (open) {
      const ok = this.collapseRowBits(pid);
      if (ok) this.toast(`已折叠 ${parent.sig.path} 的位`, 'info', { timeout: 1700, key: 'row-bits' });
      return ok;
    }
    if (!this._canExpandBits(parent)) return false;
    const ok = this.expandRowBits(pid);
    if (ok) this.toast(`已展开 ${parent.sig.path} 为 ${parent.sig.width} 位`, 'success', { timeout: 1700, key: 'row-bits' });
    return ok;
  }

  effectiveRadix(row) {
    return row.radix || this.globalRadix;
  }

  pickColor() {
    const used = new Map();
    for (const r of this.rows) used.set(r.color, (used.get(r.color) || 0) + 1);
    for (const c of PALETTE) if (!used.has(c)) return c;
    let best = PALETTE[0];
    let min = Infinity;
    for (const c of PALETTE) {
      const n = used.get(c) || 0;
      if (n < min) { min = n; best = c; }
    }
    return best;
  }

  /**
   * Add signals (objects or ids). Duplicates are skipped and reported.
   * v0.5: `opts.insertAt` (0..rows.length) inserts the new rows at that index
   * (keeping the order of `list`); missing / out-of-range → append at the end.
   * @returns {{added:Array, existing:Array, insertAt:number}}
   */
  addSignals(list, opts = {}) {
    const added = [];
    const existing = [];
    const baseLen = this.rows.length;
    let insertAt = baseLen;
    if (Number.isInteger(opts.insertAt)) insertAt = clamp(opts.insertAt, 0, baseLen);
    for (const item of list || []) {
      const sig = typeof item === 'string' ? this.signalById.get(item) : item;
      if (!sig) continue;
      const old = this.rowById(sig.id);
      if (old) {
        existing.push(old);
        continue;
      }
      const row = {
        id: sig.id, sig, color: opts.color || this.pickColor(),
        hidden: !!opts.hidden, radix: opts.radix || null, analog: false,
        analogMode: 'line', analogH: null, offset: 0,
        series: this.seriesCache.get(sig.id) || null,
        loading: false, error: null, errorCode: '',
      };
      added.push(row);
    }
    if (added.length) {
      if (insertAt >= this.rows.length) this.rows.push(...added);
      else this.rows.splice(insertAt, 0, ...added);
    }
    if (added.length) {
      this._afterRowsChanged('add');
      this._queueLoad(added);
    }
    return { added, existing, insertAt };
  }

  /** Restore persisted rows; keeps saved colour and per-row radix. */
  restoreRows(saved, { silent = true } = {}) {
    const added = [];
    const missing = [];
    const derivedAdded = [];
    for (const item of saved || []) {
      if (!item) continue;
      // v0.8: bit rows are rebuilt from their parent row (never via
      // signalById and never through the series loader). Saved order has the
      // parent first; an orphan bit row (missing parent) is skipped.
      if (item.bitOf != null || item.isBit) {
        const parent = this.rowById(item.bitOf);
        if (!parent) continue;
        const width = parent.sig.width || 1;
        if (width <= 1) continue;
        const k = Math.round(Number(item.bitIndex));
        if (!(k >= 0 && k < width)) continue;
        const bitId = `${parent.id}#b${k}`;
        if (this.rowById(bitId)) continue;
        const row = this._makeBitRow(parent, k, item);
        this.rows.push(row);
        added.push(row);
        continue;
      }
      // v0.7: derived rows are rebuilt from their formula (never via signalById).
      if (item.expr && item.expr.text) {
        const row = this._makeDerivedRow(item.id, item);
        if (!row || this.rowById(row.id)) continue;
        this.rows.push(row);
        added.push(row);
        derivedAdded.push(row);
        continue;
      }
      let sig = this.signalById.get(item.id);
      if (!sig && item.path) sig = this.signals.find((s) => s.path === item.path);
      if (!sig) { missing.push(item); continue; }
      if (this.rowById(sig.id)) continue;
      const row = {
        id: sig.id, sig, color: item.color || this.pickColor(),
        hidden: !!item.hidden, radix: item.radix && RADIX_LABEL[item.radix] ? item.radix : null,
        analog: !!item.analog && sig.width > 1,
        analogMode: ANALOG_MODES.includes(item.analogMode) ? item.analogMode : 'line',
        analogH: ANALOG_HEIGHTS.includes(Number(item.analogH)) ? Number(item.analogH) : null,
        offset: Number.isFinite(Number(item.offset)) ? Math.round(Number(item.offset)) : 0,
        bitsOpen: !!item.bitsOpen,
        series: this.seriesCache.get(sig.id) || null, loading: false, error: null, errorCode: '',
      };
      this.rows.push(row);
      added.push(row);
    }
    // v0.8: `bitsOpen` is honoured only when the saved bit rows were restored;
    // a stale flag without bit rows never opens an empty expansion.
    const bitParents = new Set();
    for (const r of this.rows) if (r.isBit) bitParents.add(r.bitOf);
    for (const r of this.rows) if (!r.isBit && r.bitsOpen && !bitParents.has(r.id)) r.bitsOpen = false;
    if (added.length) {
      this._afterRowsChanged('restore', { silent });
      this._queueLoad(added.filter((r) => !r.expr && !r.isBit));
      if (derivedAdded.length) this._recomputeDerivedRows();
    }
    return { added, missing };
  }

  removeRow(id) {
    const idx = this.rows.findIndex((r) => r.id === id);
    if (idx < 0) return false;
    const row = this.rows[idx];
    const drop = new Set([id]);
    // v0.8: removing a parent cascades to its bit rows; removing one bit row
    // leaves the parent and its siblings (and the parent's bitsOpen) alone.
    if (!row.isBit) for (const r of this.rows) if (r.isBit && r.bitOf === id) drop.add(r.id);
    this.rows = this.rows.filter((r) => !drop.has(r.id));
    this._forgetRows(drop);
    this._afterRowsChanged('remove');
    return true;
  }

  removeSelected() {
    // v0.11: Delete removes every selected row (single selection = old behaviour).
    const ids = this.selectedIds && this.selectedIds.size
      ? Array.from(this.selectedIds)
      : (this.selectedId ? [this.selectedId] : []);
    const present = ids.filter((id) => this.rowById(id));
    if (!present.length) return false;
    this._applyRows(present, (id) => this.removeRow(id));
    return true;
  }

  clearRows() {
    if (!this.rows.length) return 0;
    const n = this.rows.length;
    this.rows = [];
    this.selectedId = null;
    this.selectedIds.clear();
    this.linked.clear();
    this._offsetRowId = null;
    this._cancelPendingActivate();
    this.closeSearchModal();
    this._afterRowsChanged('clear');
    return n;
  }

  swapRows(id, delta) {
    const i = this.rows.findIndex((r) => r.id === id);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= this.rows.length) return false;
    [this.rows[i], this.rows[j]] = [this.rows[j], this.rows[i]];
    this._afterRowsChanged('reorder');
    return true;
  }

  moveRowTo(dragId, targetId, after) {
    const from = this.rows.findIndex((r) => r.id === dragId);
    if (from < 0) return false;
    if (dragId === targetId) return false;
    const [row] = this.rows.splice(from, 1);
    let insertAt;
    if (targetId == null) {
      insertAt = this.rows.length;
    } else {
      const ti = this.rows.findIndex((r) => r.id === targetId);
      if (ti < 0) { this.rows.splice(from, 0, row); return false; }
      insertAt = after ? ti + 1 : ti;
    }
    this.rows.splice(insertAt, 0, row);
    if (insertAt === from) return false;
    this._afterRowsChanged('reorder');
    return true;
  }

  toggleHidden(id) {
    const row = this.rowById(id);
    if (!row) return;
    row.hidden = !row.hidden;
    this._afterRowsChanged('visibility');
  }

  /** v0.4: enable/disable analog rendering for one multi-bit row. 1-bit rows are rejected. */
  setRowAnalog(id, on) {
    const row = this.rowById(id);
    if (!row || !(row.sig.width > 1) || row.isBit) return false;
    const next = !!on;
    if (!!row.analog === next) return false;
    row.analog = next;
    if (next) {
      if (!ANALOG_MODES.includes(row.analogMode)) row.analogMode = 'line';
      if (!row.analogH) row.analogH = ANALOG_H;
      // v0.8: analog rows cannot be expanded — close any open bit rows first.
      this._dropBitsOf([id]);
    }
    this._afterRowsChanged('analog');
    return true;
  }

  toggleAnalog(id) {
    const row = this.rowById(id);
    if (!row || !(row.sig.width > 1)) return false;
    return this.setRowAnalog(id, !row.analog);
  }

  /** v0.4: switch every multi-bit row to analog (or back to digital). */
  setAllAnalog(on) {
    let changed = 0;
    const closeBits = [];
    for (const r of this.rows) {
      if (r.isBit || !(r.sig.width > 1)) continue;
      if (!!r.analog !== !!on) { r.analog = !!on; changed++; }
      if (on && r.analog && (r.bitsOpen || this.rows.some((b) => b.isBit && b.bitOf === r.id))) closeBits.push(r.id);
    }
    for (const id of closeBits) this._dropBitsOf([id]);
    if (changed) this._afterRowsChanged('analog');
    return changed;
  }

  /** v0.5: change one analog row's height (48 / 72 / 96 / 128). */
  setRowAnalogHeight(id, h) {
    const row = this.rowById(id);
    const n = Number(h);
    if (!row || !(row.sig.width > 1) || !ANALOG_HEIGHTS.includes(n)) return false;
    if (row.analogH === n) return false;
    row.analogH = n;
    this._afterRowsChanged('analog-height');
    return true;
  }

  /** v0.5: apply one height to every multi-bit row currently shown as analog. */
  setAllAnalogHeight(h) {
    const n = Number(h);
    if (!ANALOG_HEIGHTS.includes(n)) return 0;
    let changed = 0;
    for (const r of this.rows) {
      if (!(r.sig.width > 1) || !r.analog) continue;
      if (r.analogH !== n) { r.analogH = n; changed++; }
    }
    if (changed) this._afterRowsChanged('analog-height');
    return changed;
  }

  /** v0.5: change the trace style of one analog row. */
  setRowAnalogMode(id, mode) {
    const row = this.rowById(id);
    if (!row || !(row.sig.width > 1) || !ANALOG_MODES.includes(mode)) return false;
    if (row.analogMode === mode) return false;
    row.analogMode = mode;
    this._afterRowsChanged('analog-mode');
    return true;
  }

  /** v0.5: apply one trace style to every multi-bit row currently shown as analog. */
  setAllAnalogMode(mode) {
    if (!ANALOG_MODES.includes(mode)) return 0;
    let changed = 0;
    for (const r of this.rows) {
      if (!(r.sig.width > 1) || !r.analog) continue;
      if (r.analogMode !== mode) { r.analogMode = mode; changed++; }
    }
    if (changed) this._afterRowsChanged('analog-mode');
    return changed;
  }

  /* ------------------------- v0.5 per-row time offset ------------------- */

  /** Signed display string for an offset tick count, e.g. "+200 ns" / "−50 ns". */
  fmtOffset(ticks) {
    const n = Math.round(Number(ticks) || 0);
    if (!n) return '0';
    const text = fmtTime(Math.abs(n), this.wave.timescale);
    return `${n > 0 ? '+' : '−'}${text}`;
  }

  /**
   * Set one row's display-only time offset (integer ticks).
   * +N → trace shifts right (delayed), −N → shifts left (advanced).
   */
  setRowOffset(id, ticks, { silent = false } = {}) {
    const row = this.rowById(id);
    if (!row) return false;
    const n = Number(ticks);
    if (!Number.isFinite(n)) return false;
    const next = Math.round(n);
    const prev = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    if (prev === next) return false;
    row.offset = next;
    this._afterRowsChanged('offset');
    if (!silent) {
      if (next === 0) this.toast(`${row.sig.path} 已重置时间偏移`, 'info', { timeout: 1800, key: 'row-offset' });
      else this.toast(`${row.sig.path} 偏移 ${this.fmtOffset(next)}（${next > 0 ? '右移' : '左移'}）`, 'success', { timeout: 2000, key: 'row-offset' });
    }
    return true;
  }

  /** v0.5: shift one row's offset by `delta` ticks (relative to the current value). */
  shiftRowOffset(id, delta) {
    const row = this.rowById(id);
    if (!row) return false;
    const cur = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    return this.setRowOffset(id, cur + Math.round(delta));
  }

  /** v0.5: adaptive step for the offset menu = 1/20 of the visible span (≥ 1 tick). */
  offsetStep() {
    return Math.max(1, Math.round((this.view.t1 - this.view.t0) / 20));
  }

  /** v0.5: reset every row's offset (all rows, including 1-bit). */
  resetAllOffsets({ silent = false } = {}) {
    let changed = 0;
    for (const r of this.rows) {
      if (Number(r.offset) !== 0) { r.offset = 0; changed++; }
    }
    if (changed) {
      this._afterRowsChanged('offset');
      if (!silent) this.toast(`已重置 ${changed} 个信号的时间偏移`, 'info', { timeout: 1800, key: 'row-offset' });
    }
    return changed;
  }

  /** v0.5: shift every row's offset by the same delta ticks. */
  shiftAllOffsets(delta) {
    const d = Math.round(Number(delta) || 0);
    if (!d) return 0;
    let changed = 0;
    for (const r of this.rows) {
      const cur = Number.isFinite(Number(r.offset)) ? Math.round(Number(r.offset)) : 0;
      r.offset = cur + d;
      changed++;
    }
    if (changed) this._afterRowsChanged('offset');
    return changed;
  }

  cycleRowRadix(id) {
    const row = this.rowById(id);
    if (!row) return;
    const cur = this.effectiveRadix(row);
    const next = RADIX_ORDER[(RADIX_ORDER.indexOf(cur) + 1) % RADIX_ORDER.length];
    row.radix = next;
    this._afterRowsChanged('radix');
  }

  /** Set one row's display radix (context menu radio item). */
  setRowRadix(id, radix) {
    const row = this.rowById(id);
    if (!row || !RADIX_LABEL[radix]) return;
    row.radix = radix;
    this._afterRowsChanged('radix');
  }

  /** Set the default radix for every row without an explicit override. */
  setGlobalRadix(radix) {
    if (!RADIX_LABEL[radix]) return;
    if (this.globalRadix === radix) {
      // still re-render so a just-opened menu / override state is consistent
      this.updateValues();
      this.scheduleDraw();
      return;
    }
    this.globalRadix = radix;
    this._syncRadixButtons();
    // Rows without an override follow the new default; overridden rows keep their own.
    this.renderLabels();
    this.updateValues();
    this.scheduleDraw();
    this.onStateChange('radix');
  }

  /** v0.3: no inline radix buttons in the wave head — kept for API parity. */
  _syncRadixButtons() {}

  /** Hide every row (still listed; struck through). */
  hideAll() {
    let changed = false;
    for (const r of this.rows) if (!r.hidden) { r.hidden = true; changed = true; }
    if (changed) this._afterRowsChanged('visibility');
  }

  /** Show every hidden row again. */
  showAll() {
    let changed = false;
    for (const r of this.rows) if (r.hidden) { r.hidden = false; changed = true; }
    if (changed) this._afterRowsChanged('visibility');
  }

  /** Change the display time unit. Internal ticks are never modified. */
  setTimeUnit(unit) {
    const u = TIME_UNITS.includes(unit) ? unit : 'auto';
    this.timeUnit = u;
    setDisplayTimeUnit(u);
    if (typeof this.onTimeUnitChange === 'function') this.onTimeUnitChange(u);
    if (this.cornerLabel || this.labelsEl) this.updateValues();
    this._updateStatus();
    this.scheduleDraw();
    this.onStateChange('timeUnit');
  }

  _afterRowsChanged(reason, extra = {}) {
    // v0.11: inside _applyRows() the individual setters' notifications are
    // recorded and replayed once (with the last reason) when the batch ends.
    if (this._batchDepth) {
      if (!this._batchReasons) this._batchReasons = [];
      this._batchReasons.push(reason);
      return;
    }
    this._pruneSelection();
    // v0.8: bit rows are derived from their parent's series — recompute them
    // first because a logic expression may reference a bit row.
    this._recomputeBitRows({ quiet: true });
    // v0.7: derived rows depend on the current rows / series — refresh them
    // first so the rebuilt labels already show loading / error / result state.
    this._recomputeDerivedRows({ quiet: true });
    this.renderLabels();
    this.updateValues();
    this.scheduleDraw();
    this._updateCount();
    this.onRowsChanged(reason, extra);
  }

  /**
   * v0.11: run a per-row mutation for every id in `ids`, then rebuild / notify
   * ONCE. Each setter keeps its own `_afterRowsChanged(reason)`; while the batch
   * is open those calls are queued and the last reason is replayed at the end.
   */
  _applyRows(ids, fn) {
    const list = (ids || []).filter((id) => this.rowById(id));
    if (!list.length) return 0;
    const outer = !this._batchDepth;
    this._batchDepth = (this._batchDepth || 0) + 1;
    if (outer) this._batchReasons = [];
    let n = 0;
    try {
      for (const id of list) {
        if (!this.rowById(id)) continue;
        if (fn(id)) n += 1;
      }
    } finally {
      this._batchDepth -= 1;
    }
    if (outer) {
      const reasons = this._batchReasons || [];
      this._batchReasons = null;
      if (reasons.length) this._afterRowsChanged(reasons[reasons.length - 1]);
    }
    return n;
  }

  _updateCount() {
    const n = this.rows.length;
    if (this.countEl) this.countEl.textContent = n ? `${n} 行` : '0 行';
    if (this.emptyEl) this.emptyEl.classList.toggle('is-hidden', n > 0);
    this.root.classList.toggle('has-rows', n > 0);
  }

  _queueLoad(rows) {
    // v0.8: bit rows are computed from their parent, never fetched from the API.
    const list = (rows || []).filter((r) => r && !r.isBit);
    if (!list.length) return;
    this._loadQueue.push(...list);
    // v0.36.0 "visible signals merged request" (GPT-6.3-Astra review):
    // on a lazy store every uncached signal costs a full VCD scan (tens of
    // seconds), so a burst of adds (several ＋ clicks / suggestion chips /
    // scripted adds) must go out as ONE /api/wave/changes request → ONE scan.
    // Before, every add fired its own setTimeout(0) request: the first row
    // started scanning immediately and the others waited for it → 2+ batches.
    // Now a queued row waits a short settle window (180 ms debounce, capped at
    // 600 ms from the first queued row); a single add only waits that window
    // before its (typically multi-second) extraction starts.  Non-lazy stores
    // keep the old setTimeout(0) behaviour.
    if (this.windowed && this.lazy) {
      const now = Date.now();
      if (!this._loadFirstAt) this._loadFirstAt = now;
      clearTimeout(this._loadTimer);
      const wait = Math.max(0, Math.min(180, 600 - (now - this._loadFirstAt)));
      this._loadTimer = setTimeout(() => {
        this._loadTimer = 0;
        this._loadFirstAt = 0;
        const batch = this._loadQueue.splice(0);
        this.loadSeriesForRows(batch);
      }, wait);
      return;
    }
    if (this._loadTimer) return;
    this._loadTimer = setTimeout(() => {
      this._loadTimer = 0;
      const batch = this._loadQueue.splice(0);
      this.loadSeriesForRows(batch);
    }, 0);
  }

  /** Fetch full-range changes for rows missing a series, then cache them. */
  async loadSeriesForRows(rows, force = false) {
    if (this.windowed) return this._loadWindow(rows, force);
    const need = (rows || []).filter((r) => r && !r.isBit && this.rows.includes(r) && (force || (!r.series && !r.loading)));
    if (!need.length) return;
    for (const r of need) {
      if (!force && this.seriesCache.has(r.id)) {
        r.series = this.seriesCache.get(r.id);
        continue;
      }
      r.loading = true;
      r.error = null;
      r.errorCode = '';
      r.series = null;
      if (force) this.seriesCache.delete(r.id);
    }
    this.renderLabels();
    this.updateValues();
    this.scheduleDraw();
    const pending = need.filter((r) => r.loading);
    if (!pending.length) { this._recomputeBitRows({ quiet: true }); this._recomputeDerivedRows({ quiet: true }); this.updateValues(); this.scheduleDraw(); return; }
    const ids = [...new Set(pending.map((r) => r.id))];
    // VCD short ids are arbitrary printable ASCII and may contain a comma
    // (the counter demo's tb.load_value has the short id ","), which would
    // collide with the comma-separated `ids` query parameter and silently
    // drop the signal from the response. The backend resolves signal paths
    // too, so request such signals by path (paths never contain commas).
    // The response series is still keyed by canonical id.
    const tokenFor = (id) => {
      const row = pending.find((r) => r.id === id);
      return row && /[,\s]/.test(id) ? row.sig.path : id;
    };
    const reqTokens = [...new Set(ids.map(tokenFor))];
    const { start, end } = this.wave;
    let okAny = false;

    const applySeries = (id, series) => {
      this.seriesCache.set(id, series);
      for (const r of this.rows) {
        if (r.id === id && (r.loading || force)) {
          r.series = series;
          r.loading = false;
          r.error = null;
          r.errorCode = '';
        }
      }
    };

    try {
      const res = await this.api.getChanges(reqTokens, start, end, 500000);
      const series = (res && res.series) || {};
      for (const id of ids) {
        if (Array.isArray(series[id])) applySeries(id, series[id]);
      }
      for (const r of this.rows) {
        if (r.loading && ids.includes(r.id)) {
          r.loading = false;
          r.error = r.error || '后端未返回该信号的波形数据';
          r.errorCode = r.errorCode || 'no_data';
        }
      }
      okAny = true;
    } catch (err) {
      if (err && err.status === 413) {
        // Salvage: retry one-by-one so signals within the limit still load.
        let skipped = 0;
        for (const id of ids) {
          try {
            const one = await this.api.getChanges([tokenFor(id)], start, end, 500000);
            const s = one && one.series && one.series[id];
            if (Array.isArray(s)) applySeries(id, s);
            else {
              for (const r of this.rows) if (r.id === id) { r.loading = false; r.error = '后端未返回该信号的波形数据'; r.errorCode = 'no_data'; }
            }
          } catch (e2) {
            for (const r of this.rows) {
              if (r.id !== id) continue;
              r.loading = false;
              if (e2 && e2.status === 413) {
                r.error = 'too_many_changes';
                r.errorCode = 'too_many_changes';
                skipped++;
              } else {
                r.error = (e2 && e2.message) || '加载失败';
                r.errorCode = (e2 && e2.code) || 'error';
              }
            }
          }
        }
        if (skipped > 0) {
          this.toast(`窗口内变化过多（too_many_changes），${skipped} 个信号未加载：请缩小时间范围后重试`, 'warn', { timeout: 6500, key: 'too-many' });
        } else if (!okAny) {
          this.toast('部分信号加载失败，请查看行内提示', 'warn', { timeout: 4500, key: 'load-partial' });
        }
      } else {
        for (const r of this.rows) {
          if (r.loading && ids.includes(r.id)) {
            r.loading = false;
            r.error = (err && err.message) || '加载失败';
            r.errorCode = (err && err.code) || 'error';
          }
        }
        this.toast(`加载波形失败：${(err && err.message) || err}`, 'error', { timeout: 5000, key: 'load-fail' });
      }
    }
    // v0.7: input series just arrived (or failed) → recompute derived rows.
    this._recomputeBitRows({ quiet: true });
    this._recomputeDerivedRows({ quiet: true });
    this.renderLabels();
    this.updateValues();
    this.scheduleDraw();
    this.onRowsChanged('series');
  }

  /* ------------------------ v0.12 windowed loading ------------------------ */

  /**
   * Time range to keep loaded: the visible view plus a 5% margin on each side.
   * Never leaves the full trace range.
   *
   * v0.27.0: the cursor ticks are NO LONGER unioned into the window.  Doing
   * that meant: zoom into a distant region while cursor A still sits at 0 →
   * window = [0 .. view.t1] → millions of raw changes → the server decimates
   * with huge buckets (first+last per bucket) → a 50% clock collapses into
   * one-tick spikes / an aliased low-frequency square wave until a click
   * moved the cursor into the view and shrank the window again.  The cursor
   * value column stays exact: `_fetchWindowExact()` fetches it per tick from
   * /api/wave/value(s) whenever the cursor is outside the loaded window or the
   * window is decimated.
   */
  _winBounds() {
    const s = this.wave.start;
    const e = this.wave.end;
    const t0 = this.view.t0;
    const t1 = this.view.t1;
    const pad = Math.max(1, (t1 - t0) * 0.05);
    return { t0: Math.max(s, Math.floor(t0 - pad)), t1: Math.min(e, Math.ceil(t1 + pad)) };
  }

  _winCovers(row, t0, t1) {
    const w = row.win;
    if (!w || row.winLoading) return false;
    if (w.t0 === t0 && w.t1 === t1) return true;
    // an exact (non-decimated) window that contains the requested range is enough
    return !w.decimated && w.t0 <= t0 && w.t1 >= t1;
  }

  _scheduleWindowLoad() {
    if (!this.windowed) return;
    if (!this.rows.some((r) => !r.isBit && !r.expr)) return;
    if (this._winBusy) { this._winAgain = true; return; }   // v0.13: single-flight
    if (this._winTimer) clearTimeout(this._winTimer);
    this._winTimer = setTimeout(() => {
      this._winTimer = 0;
      if (this._destroyed) return;
      // watchdog: nothing in flight but some row is still waiting → load again
      const waiting = this.rows.some((r) => r && !r.isBit && !r.expr && r.winLoading && !r.win);
      if (waiting) for (const r of this.rows) if (r && r.winLoading && !r.win) r._winForce = true;
      this._loadWindow(this.rows, false);
    }, 60);
  }

  /**
   * Fetch the changes of the given rows for the current window.  The server
   * may answer with a decimated overview (first + last value per bucket) when
   * the window has more raw changes than the per-row budget.
   */
  async _loadWindow(rows, force = false) {
    if (!this.windowed) return;
    const list = (rows || []).filter((r) => r && !r.isBit && !r.expr && this.rows.includes(r));
    if (!list.length) {
      this._recomputeBitRows({ quiet: true });
      this._recomputeDerivedRows({ quiet: true });
      this.updateValues();
      this.scheduleDraw();
      return;
    }
    // v0.13 fix (stuck "正在加载波形…"): only ONE window request is in flight at
    // a time.  Before, a second request (a signal added a moment later, a cursor
    // change, a zoom…) bumped `_winSeq` and the first response was dropped —
    // the rows that only the first request covered stayed `winLoading` forever,
    // so the canvas showed nothing until some pointer interaction triggered yet
    // another load.  Now a request that arrives while one is running just marks
    // `_winAgain`; the in-flight response is still applied to the rows it
    // fetched, then another pass picks up whatever is still missing.
    if (this._winBusy) {
      this._winAgain = true;
      if (force) for (const r of list) r._winForce = true;
      return;
    }
    const { t0, t1 } = this._winBounds();
    const need = list.filter((r) => force || r._winForce || !this._winCovers(r, t0, t1));
    if (!need.length) { this._fetchWindowExact(); return; }
    this._winBusy = true;
    this._winAgain = false;
    const seq = ++this._winSeq;
    const budget = Math.max(300, Math.min(4000, Math.round(36000 / Math.max(1, need.length))));
    for (const r of need) {
      r._winForce = false;
      const keep = r.series && r.win && !(r.win.t1 < t0 || r.win.t0 > t1);
      if (!keep) { r.series = null; r.loading = true; }
      r.winLoading = true;
      r._winReq = seq;
      // remember when the row started waiting so a watchdog can recover it
      if (!r._winSince) r._winSince = Date.now();
    }
    this.updateValues();
    this.scheduleDraw();
    const ids = [...new Set(need.map((r) => r.id))];
    const tokenFor = (id) => {
      const row = need.find((r) => r.id === id);
      return row && /[,\s]/.test(id) ? row.sig.path : id;
    };
    const reqTokens = [...new Set(ids.map(tokenFor))];
    let res = null;
    let err = null;
    try {
      res = await this.api.getWindow(reqTokens, t0, t1, budget);
    } catch (e) {
      err = e;
    }
    // A newer pass may have been requested while we were waiting; either way
    // this response is valid for `need`, so apply it (never drop it on the floor).
    if (!this._destroyed) {
      if (err) {
        for (const r of need) {
          r.winLoading = false; r.loading = false;
          r._winSince = 0;
          r.error = (err && err.message) || '加载失败';
          r.errorCode = (err && err.code) || 'error';
        }
        this._recomputeBitRows({ quiet: true });
        this._recomputeDerivedRows({ quiet: true });
        this.renderLabels();
        this.updateValues();
        this.scheduleDraw();
        this.toast(`加载波形窗口失败：${(err && err.message) || err}`, 'error', { timeout: 5000, key: 'load-fail' });
      } else {
        const series = (res && res.series) || {};
        const counts = (res && res.counts) || {};
        const decimated = !!(res && res.decimated);
        for (const id of ids) {
          const ev = series[id];
          for (const r of need) {
            if (r.id !== id) continue;
            r.winLoading = false;
            r._winSince = 0;
            if (!Array.isArray(ev)) {
              r.loading = false;
              r.error = '后端未返回该信号的波形数据';
              r.errorCode = 'no_data';
              continue;
            }
            r.series = ev;
            r.win = { t0, t1, raw: Number(counts[id] || ev.length), decimated, budget, seq };
            r.loading = false; r.error = null; r.errorCode = '';
            r.decVal = null; r.decTick = null;
          }
        }
        let rawTotal = 0;
        for (const k of Object.keys(counts)) rawTotal += Number(counts[k] || 0);
        this._winLast = { t0, t1, decimated, budget, raw: rawTotal };
        this._recomputeBitRows({ quiet: true });
        this._recomputeDerivedRows({ quiet: true });
        this.renderLabels();
        this.updateValues();
        this.scheduleDraw();
        this._updateStatus();
        this._fetchWindowExact();
        this.onRowsChanged('series');
      }
    }
    this._winBusy = false;
    // Self-heal: if any normal row still has neither a series nor an error
    // (e.g. it was added while the request was in flight), fetch again.
    const missing = this.rows.some((r) => r && !r.isBit && !r.expr && !r.series && !r.error && !r.winLoading);
    if (this._winAgain || missing) {
      this._winAgain = false;
      this._scheduleWindowLoad();
    }
  }

  /**
   * Exact value at cursor A for every row that cannot read it from its loaded
   * window series: decimated overviews are only approximate, and a window that
   * does not contain the cursor tick (v0.27.0: the window follows the visible
   * view only) has no data there at all.  Fetched from /api/wave/value(s) into
   * `row.decVal` / `row.decTick` so the value column, tooltip, logic sample and
   * search prefill stay bit-exact.
   */
  async _fetchWindowExact() {
    if (!this.windowed || this.cursor == null) return;
    const offOf = (r) => (Number.isFinite(Number(r && r.offset)) ? Math.round(Number(r.offset)) : 0);
    const dec = this.rows.filter((r) => {
      if (!r || r.isBit || r.expr || !r.win || !r.series || r.loading || r.error) return false;
      if (r.win.decimated) return true;
      const t = this.cursor - offOf(r);
      return t < r.win.t0 || t > r.win.t1;
    });
    if (!dec.length) return;
    const seq = ++this._exactSeq;
    const groups = new Map();
    for (const r of dec) {
      const off = Number.isFinite(Number(r.offset)) ? Math.round(Number(r.offset)) : 0;
      const t = this.cursor - off;
      if (!groups.has(t)) groups.set(t, []);
      groups.get(t).push(r);
    }
    for (const [t, list] of groups) {
      const ids = list.map((r) => r.id);
      try {
        const res = await this.api.getValues(ids, t);
        if (seq !== this._exactSeq) return;
        const vals = (res && res.values) || {};
        for (const r of list) {
          if (vals[r.id] != null) { r.decVal = vals[r.id]; r.decTick = t; }
        }
      } catch { /* keep the approximate value */ }
    }
    if (seq !== this._exactSeq) return;
    this.updateValues();
    this.scheduleDraw();
  }

  /**
   * Value of a row at tick `t` (window-aware).
   *
   * v0.27.0: the loaded series only covers the visible window.  For a tick
   * outside it we must NOT fall back to valueAt() (that clamps to the first /
   * last sample and would show a wrong number): use the exact cursor value
   * fetched by `_fetchWindowExact()` when it is for this very tick, otherwise
   * return null ("—").  Bit rows derive it from the parent's exact value;
   * derived (logic) rows re-evaluate their expression from the inputs' exact
   * values at that tick.
   */
  _rowValueAt(row, t) {
    if (this.windowed && row.decVal != null && row.decTick === t) return row.decVal;
    if (!row.series || !row.series.length) return null;
    if (!this.windowed) return valueAt(row.series, t);
    const offOf = (r) => (Number.isFinite(Number(r && r.offset)) ? Math.round(Number(r.offset)) : 0);
    if (row.isBit && row.bitOf != null) {
      const parent = this.rowById(row.bitOf);
      if (parent) {
        const pt = t + offOf(row) - offOf(parent);
        if (parent.decVal != null && parent.decTick === pt) {
          return this._bitChar(parent.decVal, Math.max(1, parent.sig.width || 1), row.bitIndex);
        }
        if (parent.win && (pt < parent.win.t0 || pt > parent.win.t1)) return null;   // exact value pending
      }
      return valueAt(row.series, t);
    }
    if (row.expr) {
      const w = this._winLast;
      if (w && (t < w.t0 || t > w.t1)) return this._exprValueAt(row, t);
      return valueAt(row.series, t);
    }
    if (row.win && (t < row.win.t0 || t > row.win.t1)) return null;   // exact value pending
    return valueAt(row.series, t);
  }

  /**
   * Evaluate a derived (logic) row at one tick from its inputs' values there —
   * used when the cursor sits outside the loaded window (the derived series is
   * only computed for the window).  Returns the bit string, or null if any
   * input's exact value is not available yet.
   */
  _exprValueAt(row, t) {
    const inputs = (row.expr && row.expr.inputs) || [];
    if (!inputs.length) return null;
    const env = {};
    const widths = new Map();
    for (const inp of inputs) {
      const r = this.rowById(inp.id);
      if (!r || !r.series) return null;
      const v = this._rowValueAt(r, t);
      if (v == null) return null;
      env[inp.alias] = v;
      widths.set(inp.alias, Math.max(1, (r.sig && r.sig.width) || 1));
    }
    try {
      const parsed = parseLogicExpression(row.expr.text, widths);
      const width = Math.max(1, row.expr.width || parsed.width);
      let raw = evaluateLogic(parsed.ast, env, width);
      raw = String(raw).padStart(width, '0').slice(-width);
      return raw;
    } catch (e) {
      return null;
    }
  }

  /* ------------------------------ cursor/view --------------------------- */

  clampTick(t) {
    return clamp(Math.round(Number(t) || 0), this.wave.start, this.wave.end);
  }

  /** which: 'a' (primary) | 'b' (secondary) */
  setCursor(t, which = 'a') {
    const tick = this.clampTick(t);
    if (which === 'b') {
      if (this.cursor == null) this.cursor = tick;
      this.cursor2 = tick;
    } else {
      this.cursor = tick;
    }
    this._updateCursorUI();
  }

  clearSecondary() {
    if (this.cursor2 == null) return;
    this.cursor2 = null;
    this._updateCursorUI();
  }

  nudgeCursor(delta) {
    if (this.cursor == null) this.cursor = this.wave.start;
    const base = this.cursor2 != null ? this.cursor2 : this.cursor;
    const next = this.clampTick(base + delta);
    if (this.cursor2 != null) this.cursor2 = next;
    else this.cursor = next;
    this._updateCursorUI();
  }

  resetCursors() {
    this.cursor = this.wave.start;
    this.cursor2 = null;
    this._updateCursorUI();
  }

  _updateCursorUI() {
    this.updateValues();
    this._updateStatus();
    this.scheduleDraw();
    this._scheduleWindowLoad();
    this.onStateChange('cursor');
  }

  fit() {
    this.view = { t0: this.wave.start, t1: this.wave.end };
    this._afterViewChange();
  }

  zoomBy(factor) {
    // v0.29.0: zoom at the mouse position — the last hovered tick inside the
    // plot (so repeated clicks keep the point under the pointer fixed).  When
    // the pointer has never been over the waveform (toolbar click / keyboard),
    // keep the classic view-centre anchor.
    let anchor = null;
    const lastHover = (this.hover && Number.isFinite(Number(this.hover.tick)))
      ? Number(this.hover.tick)
      : (Number.isFinite(Number(this._lastHoverTick)) ? Number(this._lastHoverTick) : null);
    if (lastHover != null && lastHover >= this.view.t0 - 1e-9 && lastHover <= this.view.t1 + 1e-9) anchor = lastHover;
    if (anchor == null) anchor = (this.view.t0 + this.view.t1) / 2;
    this.zoomAt(anchor, factor);
  }

  /**
   * Zoom around `anchorTick` keeping it at the same pixel position.
   * factor < 1 zooms in, > 1 zooms out. Never exceeds the full range or the
   * session boundaries nor zooms below one tick.
   */
  zoomAt(anchorTick, factor) {
    const full = this.wave.end - this.wave.start;
    const curSpan = this.view.t1 - this.view.t0;
    let newSpan = curSpan * factor;
    const minSpan = 1;
    newSpan = clamp(newSpan, Math.min(minSpan, full), full);
    if (newSpan >= full - 1e-9) {
      newSpan = full;
      this.view = { t0: this.wave.start, t1: this.wave.end };
      this._afterViewChange();
      return;
    }
    const anchor = clamp(anchorTick, this.view.t0, this.view.t1);
    const rel = (anchor - this.view.t0) / curSpan;
    let t0 = anchor - rel * newSpan;
    let t1 = t0 + newSpan;
    if (t0 < this.wave.start) { t0 = this.wave.start; t1 = t0 + newSpan; }
    if (t1 > this.wave.end) { t1 = this.wave.end; t0 = t1 - newSpan; }
    this.view = { t0, t1 };
    this._afterViewChange();
  }

  panByPixels(dx) {
    const span = this.view.t1 - this.view.t0;
    if (span >= this.wave.end - this.wave.start - 1e-9) return;
    const dt = (-dx / Math.max(1, this._plotW || 1)) * span;
    this.panByTicks(dt);
  }

  panByTicks(dt) {
    const span = this.view.t1 - this.view.t0;
    let t0 = this.view.t0 + dt;
    let t1 = this.view.t1 + dt;
    if (t0 < this.wave.start) { t0 = this.wave.start; t1 = t0 + span; }
    if (t1 > this.wave.end) { t1 = this.wave.end; t0 = t1 - span; }
    this.view = { t0, t1 };
    this._afterViewChange();
  }

  /**
   * v0.25.0: shift the visible time window by a fraction of the current span.
   * Negative fraction = earlier time (waveform shifts left / view moves left),
   * positive = later time.  Clamped at the waveform boundaries by panByTicks;
   * when the whole range is already visible nothing changes.
   */
  panByFraction(fraction) {
    const f = Number(fraction);
    if (!Number.isFinite(f) || f === 0) return;
    const span = this.view.t1 - this.view.t0;
    if (!(span > 0)) return;
    this.panByTicks(span * f);
  }

  _afterViewChange() {
    this.scheduleDraw();
    this._updateStatus();
    this._scheduleWindowLoad();
    this.onStateChange('view');
  }

  xOf(t) {
    const W = this._plotW || 1;
    const inner = Math.max(1, W - PAD_L - PAD_R);
    const span = Math.max(1e-9, this.view.t1 - this.view.t0);
    return PAD_L + ((t - this.view.t0) / span) * inner;
  }

  tOf(x) {
    const W = this._plotW || 1;
    const inner = Math.max(1, W - PAD_L - PAD_R);
    const span = this.view.t1 - this.view.t0;
    return this.view.t0 + ((x - PAD_L) / inner) * span;
  }

  tickAtClientX(clientX, elm = this.canvas) {
    const rect = elm.getBoundingClientRect();
    const x = clientX - rect.left;
    return clamp(this.tOf(x), this.wave.start, this.wave.end);
  }

  /* ------------------------------ selection ----------------------------- */

  /**
   * v0.11: drop selected ids that no longer reference a row; keep the primary
   * (`selectedId`) inside `selectedIds` and non-null whenever anything is selected.
   */
  _pruneSelection() {
    if (!(this.selectedIds instanceof Set)) this.selectedIds = new Set();
    const valid = new Set(this.rows.map((r) => r.id));
    for (const id of Array.from(this.selectedIds)) if (!valid.has(id)) this.selectedIds.delete(id);
    if (this.selectedId && !valid.has(this.selectedId)) this.selectedId = null;
    if (this.selectedId && !this.selectedIds.has(this.selectedId)) this.selectedIds.add(this.selectedId);
    if (!this.selectedId && this.selectedIds.size) this.selectedId = Array.from(this.selectedIds).pop();
  }

  /** v0.11: reflect selection state on the existing label DOM without rebuilding rows. */
  _applySelectionDom() {
    this._pruneSelection();
    for (const r of this.labelsEl.querySelectorAll('.wave-row')) {
      const id = r.dataset.id;
      const primary = id === this.selectedId;
      const member = this.selectedIds.has(id);
      r.classList.toggle('is-selected', primary);
      r.classList.toggle('is-multi-selected', member && !primary);
      if (member && !primary) r.dataset.multi = '1';
      else delete r.dataset.multi;
    }
  }

  /**
   * v0.11: select a row. `additive: true` toggles it in the multi-selection
   * (Ctrl/⌘+click): removing only happens while more than one row is selected.
   * `selectedId` stays the clicked row when it is still selected, otherwise the
   * last remaining selected row. `onRowSelect` only fires for the primary row.
   */
  selectRow(id, { additive = false } = {}) {
    if (!(this.selectedIds instanceof Set)) this.selectedIds = new Set();
    const prevPrimary = this.selectedId;
    if (id == null || id === '') {
      if (!this.selectedId && !this.selectedIds.size) return;
      this.selectedId = null;
      this.selectedIds.clear();
      this._applySelectionDom();
      this.scheduleDraw();
      this.onRowSelect(null);
      return;
    }
    if (additive) {
      if (this.selectedIds.has(id)) {
        // Never empty the selection via Ctrl+click: a lone selected row stays selected.
        if (this.selectedIds.size > 1) this.selectedIds.delete(id);
      } else {
        this.selectedIds.add(id);
      }
      this.selectedId = this.selectedIds.has(id) ? id : (Array.from(this.selectedIds).pop() || null);
    } else {
      if (this.selectedId === id && this.selectedIds.size === 1 && this.selectedIds.has(id)) return;
      this.selectedIds = new Set([id]);
      this.selectedId = id;
    }
    this._applySelectionDom();
    this.scheduleDraw();
    if (this.selectedId !== prevPrimary) {
      const row = this.selectedId ? this.rowById(this.selectedId) : null;
      this.onRowSelect(row ? row.sig : null);
    }
  }

  /**
   * v0.11: right-click selection. If the row is part of an existing multi-selection
   * the selection is kept (and the row becomes primary); otherwise single-select it.
   */
  _selectForContextMenu(id) {
    this._cancelPendingActivate();
    if (this.selectedIds && this.selectedIds.size > 1 && this.selectedIds.has(id)) {
      if (this.selectedId !== id) {
        this.selectedId = id;
        this._applySelectionDom();
        this.scheduleDraw();
      }
      return;
    }
    this.selectRow(id);
  }

  /**
   * v0.11: ids a row-menu action applies to. When the menu row is part of a
   * multi-selection the whole selection is targeted; otherwise just that row.
   */
  _targetIds(id) {
    if (this.selectedIds && this.selectedIds.size > 1 && this.selectedIds.has(id)) {
      const ids = Array.from(this.selectedIds).filter((x) => this.rowById(x));
      if (ids.length) return ids;
    }
    return [id];
  }

  /** Flash rows linked to a source token / tree click (does not change selection). */
  flashLinked(ids, ms = 1600) {
    const present = new Set((ids || []).filter((id) => this.rowById(id)));
    if (!present.size) return false;
    this.linked = present;
    this._renderLinked();
    let first = null;
    for (const r of this.labelsEl.querySelectorAll('.wave-row')) {
      if (present.has(r.dataset.id) && !first) first = r;
    }
    if (first) first.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    clearTimeout(this._linkedTimer);
    if (this._winWatch) { clearInterval(this._winWatch); this._winWatch = 0; }
    if (this._sizeRetry) { clearTimeout(this._sizeRetry); this._sizeRetry = 0; }
    this._linkedTimer = setTimeout(() => {
      this.linked = new Set();
      this._renderLinked();
      this.scheduleDraw();
    }, ms);
    this.scheduleDraw();
    return true;
  }

  _renderLinked() {
    for (const r of this.labelsEl.querySelectorAll('.wave-row')) {
      const on = this.linked.has(r.dataset.id);
      r.classList.toggle('is-linked', on);
      if (on) {
        r.classList.remove('is-flash');
        void r.offsetWidth;
        r.classList.add('is-flash');
      }
    }
  }

  flashRow(id) {
    const rowEl = this.labelsEl.querySelector(`.wave-row[data-id="${cssEscape(id)}"]`);
    if (!rowEl) return;
    rowEl.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    rowEl.classList.remove('is-flash');
    void rowEl.offsetWidth;
    rowEl.classList.add('is-flash');
    clearTimeout(rowEl._flashTimer);
    rowEl._flashTimer = setTimeout(() => rowEl.classList.remove('is-flash'), 1200);
  }

  /* ------------------------------ labels DOM ---------------------------- */

  renderLabels() {
    clear(this.labelsEl);
    const frag = document.createDocumentFragment();
    for (const row of this.rows) frag.appendChild(this._buildRowEl(row));
    this.labelsEl.appendChild(frag);
    // v0.5: rows are rebuilt while an external drag may be hovering → re-apply
    // the insert-position indicator (drop-before / drop-after) after the rebuild.
    this._applyDropInsertIndicator();
    // total height for the plot column (virtualised canvas stays sticky)
    this._updatePlotHeight();
    this._renderLinked();
  }

  _buildRowEl(row) {
    const sig = row.sig;
    const derived = !!row.expr;
    const isBit = !!row.isBit;
    const bitIdx = isBit ? (row.bitIndex != null ? row.bitIndex : 0) : -1;
    const canExpand = this._canExpandBits(row);
    const bitsOpen = !!row.bitsOpen;
    const h = rowHeight(row);
    const width = sig.width || 1;
    const isAnalog = !!(row.analog && width > 1);
    const mode = ANALOG_MODES.includes(row.analogMode) ? row.analogMode : 'line';
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    // v0.11: non-primary rows of a multi-selection get .is-multi-selected + data-multi="1"
    const isMultiSel = this.selectedIds instanceof Set && this.selectedIds.has(row.id) && this.selectedId !== row.id;
    const range = width > 1 ? `[${sig.msb ?? width - 1}:${sig.lsb ?? 0}]` : '';
    const dir = !derived && !isBit && sig.direction && sig.direction !== 'internal' ? sig.direction : '';
    const scope = isBit ? `${sig.scope || 'top'} · bit ${bitIdx}` : (derived ? 'expr · 派生' : (sig.scope || 'top'));
    // v0.7: derived rows carry their full formula in the tooltip / badge title.
    const exprInputs = derived ? (row.expr.inputs || []).map((i) => `${i.alias} = ${i.path || i.id}`).join('、') : '';
    const exprTip = derived ? `公式：${row.expr.text}\n输入：${exprInputs || '—'}` : '';
    const parentPath = isBit && row.parentRef ? row.parentRef.path : '';
    // v0.8: tell the user that double-clicking the label expands / collapses bits.
    const bitsHint = isBit
      ? `\n双击行名：折叠 ${parentPath || '父信号'} 的位`
      : canExpand
        ? `\n双击行名：${bitsOpen ? '折叠位' : `展开为 ${width} 位`}`
        : '';
    const menuHint = isBit
      ? '右键：时间偏移 / 逻辑运算 / 搜索数值 / 进制 / 隐藏 / 移除该位'
      : '右键：进制 / 有符号·无符号 / 模拟显示 / 时间偏移 / 逻辑运算 / 搜索数值 / 隐藏 / 移除';
    let baseTitle;
    if (isBit) {
      baseTitle = `${sig.path}\n1 bit · ${parentPath || '父信号'} 的第 ${bitIdx} 位${off ? ` · 时间偏移 ${this.fmtOffset(off)}（仅显示）` : ''}${bitsHint}\n${menuHint}`;
    } else if (derived) {
      baseTitle = `ƒ 逻辑运算派生波形\n${exprTip}\n${width} bit · 派生波形${isAnalog ? ` · 模拟波形（${ANALOG_MODE_LABEL[mode]}，${h}px）` : ''}${off ? ` · 时间偏移 ${this.fmtOffset(off)}（仅显示）` : ''}${bitsHint}\n${menuHint}`;
    } else {
      baseTitle = `${sig.path}\n${width} bit${sig.direction ? ` · ${sig.direction}` : ''}${sig.type ? ` · ${sig.type}` : ''}${isAnalog ? ` · 模拟波形（${ANALOG_MODE_LABEL[mode]}，${h}px）` : ''}${off ? ` · 时间偏移 ${this.fmtOffset(off)}（仅显示）` : ''}${bitsHint}\n${menuHint}`;
    }
    // v0.8: ▸/▾ button in front of the name of every expandable multi-bit row.
    const bitsToggle = canExpand
      ? el('button', {
          class: 'row-bits-toggle', type: 'button',
          text: bitsOpen ? '▾' : '▸',
          title: bitsOpen ? '折叠位（再次双击行名）' : `展开为位（双击行名，共 ${width} 位）`,
          attrs: { 'aria-expanded': bitsOpen ? 'true' : 'false', 'aria-label': bitsOpen ? `折叠 ${sig.name} 的位` : `展开 ${sig.name} 为 ${width} 个位行` },
          dataset: { role: 'bits-toggle' },
          tabindex: '-1',
        })
      : null;
    const rowEl = el('div', {
      class: `wave-row${derived ? ' is-derived' : ''}${isBit ? ' is-bit-row' : ''}${bitsOpen ? ' has-bits' : ''}${row.hidden ? ' is-hidden-row' : ''}${this.selectedId === row.id ? ' is-selected' : ''}${isMultiSel ? ' is-multi-selected' : ''}${this.linked.has(row.id) ? ' is-linked' : ''}${isAnalog ? ` is-analog is-analog-${mode}` : ''}${off ? ' has-offset' : ''}`,
      role: 'listitem', tabindex: '0', draggable: 'true',
      'aria-label': isBit
        ? `${sig.path}，1 bit，位行（父信号 ${parentPath || '—'} 第 ${bitIdx} 位）`
        : derived ? `${row.expr.text}，${width} bit，逻辑运算派生波形` : `${sig.path}，${width} bit，${sig.direction || 'internal'}`,
      title: baseTitle,
      dataset: {
        id: row.id, path: sig.path, analog: isAnalog ? '1' : '0', offset: String(off),
        ...(isMultiSel ? { multi: '1' } : {}),
        ...(derived ? { expr: '1' } : {}),
        ...(isBit ? { bit: String(bitIdx), bitOf: String(row.bitOf), bitParentPath: parentPath } : {}),
        ...(isAnalog ? { analogMode: mode, analogHeight: String(h) } : {}),
      },
      style: { height: `${h}px` },
    });
    rowEl.appendChild(el('span', { class: 'row-color', style: { background: row.color } }));
    rowEl.appendChild(el('div', { class: 'row-main' },
      el('div', { class: 'row-l1' },
        bitsToggle,
        el('span', { class: 'row-name', text: sig.name, title: isBit ? `${sig.path}（${parentPath || '父信号'} 的第 ${bitIdx} 位）` : (derived ? exprTip : sig.path) }),
        derived ? el('span', { class: 'row-expr-badge', text: '逻辑', title: `逻辑运算派生波形\n${exprTip}`, dataset: { role: 'expr-badge' } }) : null,
        isAnalog ? el('span', { class: 'row-analog-badge', text: '模拟', title: '模拟波形（右键可切回数字）' }) : null,
        off ? el('span', { class: 'row-offset-badge', text: this.fmtOffset(off), title: '时间偏移（仅显示）', dataset: { offset: String(off), role: 'offset' } }) : null,
        range ? el('span', { class: 'row-range', text: range }) : null,
        dir ? el('span', { class: `row-dir is-${dir}`, text: dir }) : null,
      ),
      el('div', { class: 'row-l2' },
        el('span', { class: 'row-scope', text: scope, title: sig.path }),
        el('span', { class: 'row-width', text: `${width}b` }),
      ),
    ));
    const right = el('div', { class: 'row-right' });
    const val = el('div', { class: 'row-val', dataset: { role: 'value' }, attrs: { 'aria-live': 'off' } });
    if (row.loading) { val.textContent = '…'; val.classList.add('is-muted'); }
    else if (row.error) { val.textContent = 'ERR'; val.classList.add('is-error'); }
    else val.textContent = '—';
    right.appendChild(val);
    rowEl.appendChild(right);
    return rowEl;
  }

  /** Update the value column and header "@ cursor" label without rebuilding DOM. */
  updateValues() {
    const ts = this.wave.timescale;
    const t = this.cursor;
    if (this.cornerLabel) this.cornerLabel.textContent = t == null ? '@ A —' : `@ A ${fmtTime(t, ts)}`;
    for (const rowEl of this.labelsEl.querySelectorAll('.wave-row')) {
      const row = this.rowById(rowEl.dataset.id);
      if (!row) continue;
      const valEl = rowEl.querySelector('.row-val');
      if (!valEl) continue;
      valEl.classList.remove('is-muted', 'is-error', 'is-unknown', 'is-long', 'is-high');
      let text = '—';
      if (row.loading) {
        text = '…';
        valEl.classList.add('is-muted');
      } else if (row.error) {
        if (row.expr) {
          // v0.7: derived row with a missing / broken input → muted dash + explanation
          text = '—';
          valEl.classList.add('is-error');
          valEl.title = `派生波形不可用：${row.error}`;
        } else if (row.isBit) {
          // v0.8: a bit row's data comes from its parent row.
          text = 'ERR';
          valEl.classList.add('is-error');
          valEl.title = `位行不可用：${row.error}（父行加载失败时点击重试）`;
        } else {
          text = 'ERR';
          valEl.classList.add('is-error');
          valEl.title = row.error === 'too_many_changes'
            ? '窗口内变化过多（too_many_changes）— 点击重试或缩小时间范围'
            : `加载失败：${row.error}（点击重试）`;
        }
      } else if (row.series && t != null) {
        const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
        const raw = this._rowValueAt(row, t - off);
        if (raw == null) continue;
        const f = formatCursorValue(raw, row.sig.width, this.effectiveRadix(row));
        text = f.text;
        if (f.unknown) valEl.classList.add('is-unknown');
        else if (f.text === '1') valEl.classList.add('is-high');
        if (text.length > 9) valEl.classList.add('is-long');
      }
      if (valEl.textContent !== text) valEl.textContent = text;
      const offNow = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
      if (!row.error) valEl.title = `${row.sig.path} @ ${t == null ? '—' : fmtTime(t, ts)}${offNow ? `（时间偏移 ${this.fmtOffset(offNow)}，仅显示）` : ''}${row.hidden ? '（已隐藏）' : ''}`;
      rowEl.classList.toggle('has-error', !!row.error);
    }
  }

  /* ------------------------------ status bar ---------------------------- */

  _updateStatus() {
    const ts = this.wave.timescale;
    const set = (id, text) => {
      const n = document.getElementById(id);
      if (n) n.textContent = text;
    };
    const aText = this.cursor == null ? '—' : fmtTime(this.cursor, ts);
    const bText = this.cursor2 == null ? '—' : fmtTime(this.cursor2, ts);
    set('sb-cursor', aText);
    set('sb-cursor-b', bText);
    const hasDelta = this.cursor != null && this.cursor2 != null;
    const delta = hasDelta ? Math.abs(this.cursor2 - this.cursor) : null;
    const deltaText = hasDelta ? fmtTime(delta, ts) : '—';
    const freqText = hasDelta ? (delta === 0 ? '∞' : fmtFreq(delta, ts)) : '—';
    set('sb-delta', deltaText);
    set('sb-freq', freqText);
    // v0.4 cursor readout strip in the wave header (A / B / Δ / 1/Δ)
    set('cur-a', aText);
    set('cur-b', bText);
    set('cur-delta', deltaText);
    set('cur-freq', freqText);
    const span = this.view.t1 - this.view.t0;
    const full = this.wave.end - this.wave.start;
    const pct = full > 0 ? (span / full) * 100 : 100;
    const pctText = pct >= 99.95 ? 'Fit' : `${pct < 1 ? pct.toFixed(1) : pct.toFixed(0)}%`;
    set('sb-view', `${fmtTime(Math.round(this.view.t0 * 10) / 10, ts)} – ${fmtTime(Math.round(this.view.t1 * 10) / 10, ts)}  ·  ${pctText}`);
    // v0.12: where the samples come from — small badge in the status strip
    let badge = document.getElementById('sb-store');
    if (!badge && this.windowed && this.root) {
      const host = this.root.querySelector('.wave-status');
      if (host) { badge = el('span', { class: 'sb-item sb-store', id: 'sb-store' }); host.appendChild(badge); }
    }
    if (badge) {
      if (this.windowed) {
        const dec = !!(this._winLast && this._winLast.decimated);
        const raw = this._winLast ? this._winLast.raw : 0;
        badge.hidden = false;
        badge.classList.toggle('is-decimated', dec);
        if (this.lazy) {
          // v0.28.0: header-only open; each signal's samples are scanned from
          // the VCD on first use (a few seconds) and then cached.
          badge.textContent = dec ? `大波形 · 按需读取（抽稀显示，原始 ${raw} 变化）` : '大波形 · 按需读取';
          badge.title = '大波形（按需读取）：打开时只读取信号表（秒开），不预建索引、不读全部波形；某个信号第一次显示时扫描一次 VCD 提取它的变化（约数秒），之后从缓存读取。当前视图变化太多时按桶抽稀显示，放大后会自动精确加载；游标处数值始终精确。';
        } else {
          badge.textContent = dec ? `大波形 · 窗口抽稀（原始 ${raw} 变化）` : '大波形 · 仅加载窗口';
          badge.title = dec
            ? '大波形（磁盘索引）：当前视图变化太多，已按桶抽稀显示（每桶保留首/末值）；放大后会重新从磁盘精确加载。游标处的数值始终精确。'
            : '大波形（磁盘索引）：只把当前可见时间窗口内的变化加载进内存；平移 / 缩放时按需从磁盘重新读取。';
        }
      } else {
        badge.hidden = true;
        badge.textContent = '';
        badge.title = '';
      }
    }
    const dc = document.getElementById('sb-delta-clear');
    if (dc) dc.hidden = !hasDelta;
    const root = this.root;
    if (root) {
      root.dataset.cursor = this.cursor == null ? '' : String(this.cursor);
      root.dataset.cursor2 = this.cursor2 == null ? '' : String(this.cursor2);
      root.dataset.cursorB = this.cursor2 == null ? '' : String(this.cursor2);
      root.dataset.t0 = String(Math.round(this.view.t0 * 1000) / 1000);
      root.dataset.t1 = String(Math.round(this.view.t1 * 1000) / 1000);
    }
  }

  /* ------------------------------ colors/hatch -------------------------- */

  _hatchPattern(ctx, color) {
    const key = color;
    let pat = this._hatch.get(key);
    if (pat) return pat;
    const c = document.createElement('canvas');
    c.width = HAT;
    c.height = HAT;
    const g = c.getContext('2d');
    g.fillStyle = colorAlpha(color, 0.10);
    g.fillRect(0, 0, HAT, HAT);
    g.strokeStyle = colorAlpha(color, 0.62);
    g.lineWidth = 1.2;
    g.beginPath();
    // diagonal stripes: top-right to bottom-left
    g.moveTo(HAT, 0); g.lineTo(0, HAT);
    g.moveTo(HAT * 1.5, HAT * 0.5); g.lineTo(HAT * 0.5, HAT * 1.5);
    g.moveTo(HAT * 0.5, -HAT * 0.5); g.lineTo(-HAT * 0.5, HAT * 0.5);
    g.stroke();
    pat = ctx.createPattern(c, 'repeat');
    this._hatch.set(key, pat);
    return pat;
  }

  /* ------------------------------ drawing ------------------------------- */

  scheduleDraw() {
    if (this._raf || this._destroyed) return;
    this._raf = requestAnimationFrame(() => {
      this._raf = 0;
      if (!this._destroyed) this.draw();
    });
  }

  _updatePlotHeight() {
    if (!this.scrollEl) return;
    const viewH = this.scrollEl.clientHeight || 300;
    let total = 0;
    for (const r of this.rows) total += rowHeight(r);
    this._totalH = total;
    this.plotEl.style.height = `${Math.max(total, viewH)}px`;
  }

  draw() {
    const W = this.plotEl.clientWidth;
    const viewH = this.scrollEl.clientHeight;
    if (!W || !viewH) {
      // v0.13: not laid out yet / dock hidden — retry a few times so the first
      // frame appears even if no ResizeObserver callback arrives afterwards.
      if (!this._sizeRetry && (this._sizeRetryN = (this._sizeRetryN || 0) + 1) <= 30) {
        this._sizeRetry = setTimeout(() => { this._sizeRetry = 0; this.scheduleDraw(); }, 120);
      }
      return;
    }
    this._sizeRetryN = 0;
    this._plotW = W;
    this._viewH = viewH;
    this._updatePlotHeight();
    const dpr = window.devicePixelRatio || 1;
    const c = this.canvas;
    const bw = Math.max(1, Math.round(W * dpr));
    const bh = Math.max(1, Math.round(viewH * dpr));
    if (c.width !== bw) c.width = bw;
    if (c.height !== bh) c.height = bh;
    c.style.height = `${viewH}px`;
    // fill the sticky canvas area (plot column may be taller than the viewport)
    const scrollTop = this.scrollEl.scrollTop;
    if (this._totalH < viewH) {
      // canvas sticks to the top; nothing else to do
    }
    const ctx = c.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, viewH);

    // v0.9: resolve theme accents once per frame (never per row / per sample)
    this._accent = readThemeVar('--accent', '#5ee6a8');
    this._accentRgb = readThemeVar('--accent-rgb', '94, 230, 168');
    this._accent2Rgb = readThemeVar('--accent-2-rgb', '76, 201, 240');

    const ts = this.wave.timescale;
    const view = this.view;
    const span = Math.max(1e-9, view.t1 - view.t0);

    // horizontal geometry is shared with pointer handlers
    this._plotW = W;

    // ---- background ------------------------------------------------------
    const bg = ctx.createLinearGradient(0, 0, 0, viewH);
    bg.addColorStop(0, '#0c1118');
    bg.addColorStop(1, '#0a0e14');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, viewH);

    // ---- row geometry (content coordinates) ------------------------------
    const geo = [];
    let y = 0;
    for (let i = 0; i < this.rows.length; i++) {
      const r = this.rows[i];
      const h = rowHeight(r);
      geo.push({ row: r, i, y, h });
      y += h;
    }
    const totalH = y;
    // analog auto-range is recomputed for the visible window on every frame
    this._analogScales = new Map();

    // ---- delta band and vertical grid (behind everything) ----------------
    const ticks = niceTicks(view.t0, view.t1, clamp(Math.round(W / 92), 3, 10));
    ctx.save();
    ctx.lineWidth = 1;
    for (const t of ticks.ticks) {
      if (t < view.t0 - 1e-9 || t > view.t1 + 1e-9) continue;
      const x = Math.round(this.xOf(t)) + 0.5;
      ctx.strokeStyle = 'rgba(160, 190, 230, 0.055)';
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, viewH);
      ctx.stroke();
    }
    ctx.restore();

    // row backgrounds (only visible slice)
    for (const g of geo) {
      const yTop = g.y - scrollTop;
      if (yTop + g.h < 0 || yTop > viewH) continue;
      let fill = null;
      if (this.linked.has(g.row.id)) fill = `rgba(${this._accentRgb}, 0.10)`;
      else if (g.row.id === this.selectedId) fill = `rgba(${this._accent2Rgb}, 0.085)`;
      else if (this.selectedIds && this.selectedIds.has(g.row.id)) fill = `rgba(${this._accentRgb}, 0.10)`; // v0.11 multi-selected
      else if (this.hover && this.hover.rowId === g.row.id) fill = 'rgba(160, 190, 230, 0.07)';
      else fill = g.i % 2 === 0 ? 'rgba(255,255,255,0.017)' : 'rgba(0,0,0,0)';
      ctx.fillStyle = fill;
      ctx.fillRect(0, yTop, W, g.h);
      // bottom hairline
      ctx.fillStyle = 'rgba(140, 165, 200, 0.065)';
      ctx.fillRect(0, yTop + g.h - 1, W, 1);
    }

    // delta band
    if (this.cursor != null && this.cursor2 != null && this.cursor !== this.cursor2) {
      const xa = this.xOf(Math.min(this.cursor, this.cursor2));
      const xb = this.xOf(Math.max(this.cursor, this.cursor2));
      const x1 = Math.max(0, Math.min(W, xa));
      const x2 = Math.max(0, Math.min(W, xb));
      if (x2 > x1) {
        ctx.fillStyle = 'rgba(255, 180, 84, 0.055)';
        ctx.fillRect(x1, 0, x2 - x1, viewH);
      }
    }

    // ---- waveforms --------------------------------------------------------
    for (const g of geo) {
      const yTop = g.y - scrollTop;
      if (yTop + g.h < -2 || yTop > viewH + 2) continue;
      this._drawRow(ctx, g.row, g.i, yTop, g.h, W, viewH, span);
    }

    // ---- v0.7 value-search match marks (small triangles + faint guides) ----
    if (this._searchMarks && this._searchMarks.ticks && this._searchMarks.ticks.length) {
      const m = this._searchMarks;
      const g = geo.find((q) => q.row.id === m.rowId);
      if (g) {
        const yTop = g.y - scrollTop;
        if (yTop + g.h >= 0 && yTop <= viewH) {
          ctx.save();
          // v0.12: ticks are sorted → binary-search the visible range and cap
          // the number of marks drawn at full zoom-out (huge match lists).
          const ticks = m.ticks;
          let lo = 0, hi = ticks.length;
          const v0 = this.view.t0, v1 = this.view.t1;
          { let a = 0, b = ticks.length; while (a < b) { const mid = (a + b) >> 1; if (ticks[mid] < v0) a = mid + 1; else b = mid; } lo = a; }
          { let a = lo, b = ticks.length; while (a < b) { const mid = (a + b) >> 1; if (ticks[mid] <= v1) a = mid + 1; else b = mid; } hi = a; }
          const nVis = Math.max(0, hi - lo);
          const step = nVis > 4000 ? Math.ceil(nVis / 4000) : 1;
          const drawMark = (k) => {
            const x = this.xOf(ticks[k]);
            if (x < -2 || x > W + 2) return;
            const cur = k === m.index;
            const cx = Math.round(clamp(x, 0, W)) + 0.5;
            ctx.strokeStyle = cur ? 'rgba(255, 209, 102, 0.95)' : 'rgba(127, 208, 255, 0.5)';
            ctx.lineWidth = cur ? 1.6 : 1;
            ctx.beginPath();
            ctx.moveTo(cx, Math.max(0, yTop + 7));
            ctx.lineTo(cx, Math.min(viewH, yTop + g.h - 1));
            ctx.stroke();
            ctx.fillStyle = cur ? '#ffd166' : 'rgba(127, 208, 255, 0.85)';
            const ty = Math.max(0, yTop) + 1;
            ctx.beginPath();
            ctx.moveTo(cx - 4, ty);
            ctx.lineTo(cx + 4, ty);
            ctx.lineTo(cx, ty + 7);
            ctx.closePath();
            ctx.fill();
          };
          for (let k = lo; k < hi; k += step) drawMark(k);
          if (m.index >= lo && m.index < hi && step > 1 && ((m.index - lo) % step) !== 0) drawMark(m.index);
          ctx.restore();
        }
      }
    }

    // ---- snap-to-edge flash (v0.4) ----------------------------------------
    if (this._snapFlash) {
      const f = this._snapFlash;
      const now = (typeof performance !== 'undefined' ? performance.now() : Date.now());
      if (now <= f.until) {
        const fx = this.xOf(f.tick);
        if (fx >= -2 && fx <= W + 2) {
          const g = geo.find((q) => q.row.id === f.rowId);
          const y0 = g ? Math.max(0, g.y - scrollTop) : 0;
          const y1 = g ? Math.min(viewH, g.y - scrollTop + g.h) : viewH;
          const life = Math.max(0, 1 - (now - (f.until - SNAP_FLASH_MS)) / SNAP_FLASH_MS);
          ctx.save();
          ctx.globalAlpha = 0.35 + 0.65 * life;
          ctx.strokeStyle = this._accent;
          ctx.lineWidth = 1.6;
          ctx.shadowColor = `rgba(${this._accentRgb}, 0.9)`;
          ctx.shadowBlur = 8;
          ctx.beginPath();
          ctx.moveTo(Math.round(fx) + 0.5, y0);
          ctx.lineTo(Math.round(fx) + 0.5, y1);
          ctx.stroke();
          // small downward triangle at the top of the snapped row
          ctx.fillStyle = this._accent;
          ctx.beginPath();
          ctx.moveTo(fx - 4.5, y0 + 1);
          ctx.lineTo(fx + 4.5, y0 + 1);
          ctx.lineTo(fx, y0 + 7.5);
          ctx.closePath();
          ctx.fill();
          ctx.restore();
        }
      }
    }

    // ---- v0.5: insertion line for an external signal drag ------------------
    // The canvas is sticky and covers the viewport: content Y (sum of row
    // heights before the insert index) minus scrollTop = canvas-local Y.
    if (Number.isInteger(this._dropInsertIndex)) {
      const k = clamp(this._dropInsertIndex, 0, geo.length);
      let cy = 0;
      for (let j = 0; j < k; j++) cy += geo[j].h;
      const iy = Math.round(cy - scrollTop) + 0.5;
      this._dropInsertY = iy;
      if (iy >= 0 && iy <= viewH) {
        ctx.save();
        // soft glow band
        const band = ctx.createLinearGradient(0, iy - 9, 0, iy + 9);
        band.addColorStop(0, `rgba(${this._accentRgb}, 0)`);
        band.addColorStop(0.5, `rgba(${this._accentRgb}, 0.16)`);
        band.addColorStop(1, `rgba(${this._accentRgb}, 0)`);
        ctx.fillStyle = band;
        ctx.fillRect(0, iy - 9, W, 18);
        ctx.strokeStyle = this._accent;
        ctx.lineWidth = 2;
        ctx.shadowColor = `rgba(${this._accentRgb}, 0.95)`;
        ctx.shadowBlur = 9;
        ctx.beginPath();
        ctx.moveTo(0, iy);
        ctx.lineTo(W, iy);
        ctx.stroke();
        ctx.shadowBlur = 0;
        // end caps: small triangles pointing at the line + dots
        // lightened accent for the end-cap triangles / dots
        ctx.fillStyle = mixColor(this._accent, '#ffffff', 0.5);
        for (const [ex, dir] of [[0, 1], [W, -1]]) {
          ctx.beginPath();
          ctx.moveTo(ex, iy);
          ctx.lineTo(ex + 9 * dir, iy - 5);
          ctx.lineTo(ex + 9 * dir, iy + 5);
          ctx.closePath();
          ctx.fill();
          ctx.beginPath();
          ctx.arc(ex + 16 * dir, iy, 3.2, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }
    } else {
      this._dropInsertY = null;
    }

    // ---- "more rows below" fade hint when content overflows the viewport ---
    if (totalH > viewH) {
      const remainBelow = totalH - (scrollTop + viewH);
      if (remainBelow > 4) {
        const gr = ctx.createLinearGradient(0, viewH - 20, 0, viewH);
        gr.addColorStop(0, 'rgba(10,14,20,0)');
        gr.addColorStop(1, 'rgba(10,14,20,0.85)');
        ctx.fillStyle = gr;
        ctx.fillRect(0, viewH - 20, W, 20);
      }
    }

    // ---- hover crosshair ---------------------------------------------------
    if (this.hover && !this._pan) {
      const hx = clamp(this.hover.x, 0, W);
      ctx.save();
      ctx.strokeStyle = 'rgba(210, 225, 245, 0.32)';
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(Math.round(hx) + 0.5, 0);
      ctx.lineTo(Math.round(hx) + 0.5, viewH);
      ctx.stroke();
      ctx.setLineDash([]);
      if (this.hover.rowId) {
        const g = geo.find((q) => q.row.id === this.hover.rowId);
        if (g) {
          const hy = Math.round(g.y - scrollTop + g.h / 2) + 0.5;
          ctx.strokeStyle = 'rgba(210, 225, 245, 0.18)';
          ctx.beginPath();
          ctx.moveTo(0, hy);
          ctx.lineTo(W, hy);
          ctx.stroke();
        }
      }
      ctx.restore();
    }

    // ---- cursors -----------------------------------------------------------
    if (this.cursor != null) {
      const x = this.xOf(this.cursor);
      if (x >= -1 && x <= W + 1) {
        ctx.save();
        ctx.strokeStyle = 'rgba(244, 246, 251, 0.82)';
        ctx.lineWidth = 1;
        ctx.setLineDash([5, 4]);
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, 0);
        ctx.lineTo(Math.round(x) + 0.5, viewH);
        ctx.stroke();
        ctx.restore();
      }
    }
    if (this.cursor2 != null) {
      const x = this.xOf(this.cursor2);
      if (x >= -1 && x <= W + 1) {
        ctx.save();
        ctx.strokeStyle = 'rgba(255, 180, 84, 0.9)';
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, 0);
        ctx.lineTo(Math.round(x) + 0.5, viewH);
        ctx.stroke();
        ctx.restore();
      }
    }

    // ---- ruler -------------------------------------------------------------
    this._drawRuler(ticks, W);

    // ---- hover tooltip -----------------------------------------------------
    this._updateTip(ticks);
  }

  _drawRow(ctx, row, idx, yTop, h, W, viewH, span) {
    const sig = row.sig;
    const multi = sig.width > 1;
    if (row.hidden) {
      ctx.save();
      ctx.fillStyle = 'rgba(150, 165, 185, 0.35)';
      ctx.font = `500 11px ${MONO}`;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText('已隐藏 · 点击左侧眼睛图标重新显示', PAD_L + 4, yTop + h / 2);
      ctx.restore();
      return;
    }
    if (!row.series) {
      ctx.save();
      ctx.font = `500 11px ${MONO}`;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      if (row.error) {
        ctx.fillStyle = 'rgba(255, 120, 130, 0.9)';
        const msg = row.expr
          ? `派生波形不可用 — ${String(row.error).slice(0, 60)}`
          : row.isBit
            ? `位行不可用 — ${String(row.error).slice(0, 60)}`
            : row.error === 'too_many_changes'
              ? 'too_many_changes — 窗口内变化过多，点击左侧行重试'
              : `加载失败 — ${String(row.error).slice(0, 60)}`;
        ctx.fillText(msg, PAD_L + 4, yTop + h / 2);
      } else {
        ctx.fillStyle = 'rgba(150, 170, 195, 0.6)';
        const dots = '.'.repeat(1 + (Math.floor(Date.now() / 300) % 3));
        const loadingText = row.expr
          ? '正在计算派生波形'
          : (this.lazy && row.winLoading ? '正在按需提取波形…' : '正在加载波形');
        ctx.fillText(`${loadingText} ${dots}`, PAD_L + 4, yTop + h / 2);
      }
      ctx.restore();
      if (row.loading) {
        // keep a light pulse: schedule another frame while something is loading
        setTimeout(() => { if (this.rows.some((r) => r.loading)) this.scheduleDraw(); }, 320);
      }
      return;
    }

    const view = this.view;
    const series = row.series;
    if (!series.length) return;
    // v0.4: multi-bit rows may be rendered as an analog trace
    if (multi && row.analog) {
      this._drawAnalogRow(ctx, row, yTop, h, W, viewH, span);
      return;
    }

    // v0.5: per-row time offset. A positive offset shifts the trace right
    // (later): display tick = original tick + offset. We therefore read the
    // series over [t0 - off, t1 - off] and map x through xOf(t + off).
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    const v0 = view.t0 - off;
    const v1 = view.t1 - off;
    // build clipped segments for the current view
    let i = indexAt(series, v0);
    if (i < 0) i = 0;
    const segs = [];
    let t = v0;
    let val = series[i][1];
    for (let j = i + 1; j < series.length; j++) {
      const tt = series[j][0];
      if (tt > v1) break;
      if (tt <= v0) { val = series[j][1]; continue; }
      if (tt <= t) { val = series[j][1]; continue; }
      if (series[j][1] !== val) {
        segs.push({ t0: t, t1: tt, val });
        t = tt;
        val = series[j][1];
      }
    }
    segs.push({ t0: t, t1: v1, val });

    const color = row.color;
    const xOf = (tt) => this.xOf(tt + off);
    // v0.12: a decimated overview of a bus (too many changes to show every
    // value) is drawn as a dense activity band instead of illegible 0.3px cells.
    const overview = !!(row.win && row.win.decimated && multi);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, yTop, W, h);
    ctx.clip();
    ctx.lineJoin = 'round';
    ctx.lineCap = 'butt';

    if (!multi) {
      // v0.13: same 7px inset as the multi-bit bus box + thicker strokes, so a
      // 1-bit trace reads as thick as a bus (was inset 8 in a 26px row / 1.9px).
      const yHigh = yTop + 7;
      const yLow = yTop + h - 7;
      const yMid = (yHigh + yLow) / 2;
      const inner = Math.max(1, W - PAD_L - PAD_R);
      let prev = null;
      for (const seg of segs) {
        let x1 = xOf(seg.t0);
        let x2 = xOf(seg.t1);
        if (x2 < 0 || x1 > W) { prev = null; continue; }
        const cx1 = clamp(x1, -2, W + 2);
        const cx2 = clamp(x2, -2, W + 2);
        const v = seg.val.length === 1 ? seg.val : String(seg.val).replace(/^0+/, '') || '0';
        const kind = v === '1' ? '1' : v === '0' ? '0' : (unknownKind(seg.val) || 'x');
        if (kind === '0' || kind === '1') {
          const yy = kind === '1' ? yHigh : yLow;
          ctx.strokeStyle = color;
          ctx.lineWidth = 2.4;
          ctx.beginPath();
          ctx.moveTo(cx1, yy);
          ctx.lineTo(cx2, yy);
          ctx.stroke();
          if (prev) {
            if (prev.kind === '0' || prev.kind === '1') {
              if (prev.yy !== yy) {
                ctx.strokeStyle = colorAlpha(color, 0.9);
                ctx.lineWidth = 2.2;
                ctx.beginPath();
                ctx.moveTo(clamp(x1, 0, W), prev.yy);
                ctx.lineTo(clamp(x1, 0, W), yy);
                ctx.stroke();
              }
            } else {
              ctx.save();
              ctx.strokeStyle = prev.col;
              ctx.lineWidth = 1.2;
              ctx.setLineDash([2, 2]);
              ctx.beginPath();
              ctx.moveTo(clamp(x1, 0, W), yMid);
              ctx.lineTo(clamp(x1, 0, W), yy);
              ctx.stroke();
              ctx.restore();
            }
          }
          prev = { kind, yy };
        } else {
          // unknown level: hatched band with a dashed centre line
          const col = kind === 'z' ? Z_COLOR : X_COLOR;
          const ry = yHigh - 3;
          const rh = yLow - yHigh + 6;
          const w = Math.max(1.5, cx2 - cx1);
          ctx.fillStyle = this._hatchPattern(ctx, col);
          ctx.fillRect(cx1, ry, w, rh);
          ctx.strokeStyle = colorAlpha(col, 0.75);
          ctx.lineWidth = 1;
          ctx.strokeRect(cx1 + 0.5, ry + 0.5, Math.max(1, w - 1), rh - 1);
          ctx.save();
          ctx.strokeStyle = colorAlpha(col, 0.85);
          ctx.setLineDash([3, 3]);
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          ctx.moveTo(cx1, yMid);
          ctx.lineTo(cx2, yMid);
          ctx.stroke();
          ctx.restore();
          if (prev) {
            const colPrev = prev.kind === 'u' ? prev.col : color;
            ctx.save();
            ctx.strokeStyle = prev.kind === 'u' ? colPrev : colorAlpha(color, 0.55);
            ctx.setLineDash([2, 2]);
            ctx.lineWidth = 1.2;
            ctx.beginPath();
            ctx.moveTo(clamp(x1, 0, W), prev.kind === 'u' ? yMid : prev.yy);
            ctx.lineTo(clamp(x1, 0, W), yMid);
            ctx.stroke();
            ctx.restore();
          }
          prev = { kind: 'u', col, yy: yMid };
        }
      }
      ctx.restore();
      return;
    }

    // ---- multi-bit bus ----------------------------------------------------
    const yTopB = yTop + (h > 40 ? 10 : 7);
    const yBotB = yTop + h - (h > 40 ? 10 : 7);
    const yMid = (yTopB + yBotB) / 2;
    const bh = yBotB - yTopB;
    const radix = this.effectiveRadix(row);
    const fontPx = 11;
    ctx.font = `600 ${fontPx}px ${MONO}`;
    ctx.textBaseline = 'middle';

    if (overview) {
      // activity band: alternate two alpha levels by a cheap value hash so the
      // band reads as "bus changing rapidly" (zoom in for exact values/labels)
      for (const seg of segs) {
        const x1 = xOf(seg.t0);
        const x2 = xOf(seg.t1);
        if (x2 < -2 || x1 > W + 2) continue;
        const kind = unknownKind(seg.val);
        if (kind) {
          ctx.fillStyle = this._hatchPattern(ctx, kind === 'z' ? Z_COLOR : X_COLOR);
          ctx.fillRect(x1, yTopB, Math.max(1, Math.min(x2 - x1, W - x1 + 2)), bh);
          continue;
        }
        let hsh = 0;
        const sv = String(seg.val);
        for (let k = 0; k < sv.length; k += 3) hsh = (hsh * 33 + sv.charCodeAt(k)) >>> 0;
        ctx.fillStyle = colorAlpha(color, 0.18 + (hsh % 5) * 0.075);
        ctx.fillRect(x1, yTopB + ((hsh >> 3) % 3), Math.max(1, x2 - x1), bh - ((hsh >> 3) % 3) * 2);
      }
      ctx.restore();
      return;
    }

    for (const seg of segs) {
      const x1 = xOf(seg.t0);
      const x2 = xOf(seg.t1);
      if (x2 < -2 || x1 > W + 2) continue;
      const segW = x2 - x1;
      if (segW < 0.4) continue;
      const kind = unknownKind(seg.val);
      const col = kind === 'z' ? Z_COLOR : kind === 'x' ? X_COLOR : color;
      const skew = segW >= 10 ? Math.min(7, segW * 0.28, bh / 2 - 1) : 0;
      const tiny = segW < 7;
      ctx.beginPath();
      if (tiny || skew < 1.2) {
        ctx.rect(x1, yTopB, Math.max(0.8, segW), bh);
      } else {
        ctx.moveTo(x1, yMid);
        ctx.lineTo(x1 + skew, yTopB);
        ctx.lineTo(x2 - skew, yTopB);
        ctx.lineTo(x2, yMid);
        ctx.lineTo(x2 - skew, yBotB);
        ctx.lineTo(x1 + skew, yBotB);
        ctx.closePath();
      }
      if (kind) {
        ctx.fillStyle = this._hatchPattern(ctx, col);
      } else {
        ctx.fillStyle = colorAlpha(col, segW < 12 ? 0.3 : 0.15);
      }
      ctx.fill();
      if (!tiny) {
        ctx.strokeStyle = kind ? colorAlpha(col, 0.9) : colorAlpha(col, 0.95);
        ctx.lineWidth = 1.4;
        if (kind) ctx.setLineDash([4, 2]);
        ctx.stroke();
        ctx.setLineDash([]);
      }

      // value label, skipped when it doesn't fit
      const f = formatValue(seg.val, sig.width, radix);
      let text = f.text;
      if (radix === 'signed' && f.unknown) text = f.text;
      if (!text) continue;
      const tw = ctx.measureText(text).width;
      const vx1 = Math.max(0, x1);
      const vx2 = Math.min(W, x2);
      const visW = vx2 - vx1;
      if (tw + 10 <= visW && visW >= 26) {
        let cx = (x1 + x2) / 2;
        cx = clamp(cx, vx1 + tw / 2 + 5, vx2 - tw / 2 - 5);
        ctx.fillStyle = kind ? mixColor(col, '#ffffff', 0.18) : 'rgba(236, 242, 250, 0.95)';
        ctx.textAlign = 'center';
        ctx.fillText(text, cx, yMid + 0.5);
      }
    }
    ctx.restore();
  }

  /* ------------------------- v0.4 analog waveform ------------------------ */

  /**
   * Convert one raw bit string to a JS number for analog plotting.
   * `signed` selects two's-complement interpretation; x/z/? yield null (gap).
   */
  _analogNumber(raw, width, signed) {
    const w = Math.max(1, width || 1);
    let bits = String(raw == null ? '' : raw).toLowerCase();
    if (bits.length < w) bits = bits.padStart(w, '0');
    else if (bits.length > w) bits = bits.slice(-w);
    if (/[xz]/.test(bits)) return null;
    let v = parseInt(bits, 2);
    if (!Number.isFinite(v)) return null;
    if (signed && bits[0] === '1') {
      if (w <= 53) v -= Math.pow(2, w);
      else {
        try { v = Number(BigInt('0b' + bits) - (1n << BigInt(w))); } catch { /* keep unsigned */ }
      }
    }
    return v;
  }

  _fmtAnalogBound(v, radix) {
    if (!Number.isFinite(v)) return '—';
    if (radix === 'signed' || radix === 'dec') return String(Math.round(v));
    if (v !== Math.round(v)) return v.toFixed(2);
    return '0x' + Math.round(v).toString(16);
  }

  /**
   * Analog trace for a multi-bit row: each value-change tick is a sample
   * (new value at the change), consecutive numeric samples are joined by a
   * straight line; x/z samples break the line. Auto-range is computed from
   * the numeric samples inside the current view: 5% padding, or ±1 when all
   * values are equal. The scale is stored in `_analogScales` for tests.
   */
  _drawAnalogRow(ctx, row, yTop, h, W, viewH, span) {
    const view = this.view;
    const series = row.series;
    const sig = row.sig;
    const width = sig.width || 1;
    const radix = this.effectiveRadix(row);
    const signed = radix === 'signed';
    const color = row.color;
    const mode = ANALOG_MODES.includes(row.analogMode) ? row.analogMode : 'line';
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    const mono = `600 8.5px ${MONO}`;

    // v0.5: samples live in original time — read [t0 - off, t1 - off] and map
    // x = xOf(t + off), so the trace is shifted by the row's display offset.
    const v0 = view.t0 - off;
    const v1 = view.t1 - off;
    let i = indexAt(series, v0);
    if (i < 0) i = 0;
    let curRaw = series[i][1];
    let cur = this._analogNumber(curRaw, width, signed);
    const samples = [{ t: v0, v: cur }];
    let changes = 0;
    for (let j = i + 1; j < series.length; j++) {
      const tt = series[j][0];
      if (tt > v1) break;
      if (tt <= v0) continue;
      if (series[j][1] !== curRaw) {
        curRaw = series[j][1];
        cur = this._analogNumber(curRaw, width, signed);
        samples.push({ t: tt, v: cur });
        changes++;
      }
    }
    if (samples[samples.length - 1].t < v1) {
      samples.push({ t: v1, v: samples[samples.length - 1].v });
    }

    let min = Infinity, max = -Infinity, numeric = 0, unknownSamples = 0;
    for (const s of samples) {
      if (s.v == null) { unknownSamples++; continue; }
      numeric++;
      if (s.v < min) min = s.v;
      if (s.v > max) max = s.v;
    }
    const tTop = yTop + 3;
    const tBot = yTop + h - 3;

    ctx.save();
    ctx.beginPath();
    ctx.rect(0, yTop, W, h);
    ctx.clip();
    ctx.font = mono;
    ctx.textBaseline = 'middle';
    if (!numeric) {
      ctx.fillStyle = 'rgba(150, 165, 185, 0.55)';
      ctx.textAlign = 'left';
      ctx.fillText('模拟波形 · 当前窗口内无有效数值（x/z）', PAD_L + 4, yTop + h / 2);
      ctx.restore();
      this._analogScales.set(row.id, { min: null, max: null, lo: null, hi: null, points: samples.length, numeric: 0, unknown: unknownSamples, changes, radix, signed, mode, offset: off });
      return;
    }

    let lo, hi;
    if (max === min) { lo = min - 1; hi = min + 1; }
    else { const pad = (max - min) * 0.05; lo = min - pad; hi = max + pad; }
    const yOf = (v) => tBot - ((v - lo) / (hi - lo)) * (tBot - tTop);
    // sample.t is original time; X is the shifted display time.
    const xOf = (t) => this.xOf(t + off);

    // split samples into contiguous runs of numeric values (x/z → gap)
    const runs = [];
    let run = [];
    for (const s of samples) {
      if (s.v == null) { if (run.length) { runs.push(run); run = []; } } else run.push(s);
    }
    if (run.length) runs.push(run);
    const totalPts = runs.reduce((n, r) => n + r.length, 0);
    // Dense traces: subsample dots so they stay readable (lines keep all points).
    const dotStride = totalPts > 420 ? Math.ceil(totalPts / 420) : 1;
    const heightK = clamp((h - 48) / 80, 0, 1);
    const dotR = 2.35 + heightK * 0.85; // ~2.35px at 48px, ~3.2px at 128px

    // ---- bars: one vertical bar per sample segment, baseline → yOf(v) ------
    if (mode === 'bars') {
      for (let k = 0; k + 1 < samples.length; k++) {
        const s = samples[k];
        if (s.v == null) continue;
        const xa = xOf(s.t);
        const xb = xOf(samples[k + 1].t);
        if (xb < 0 || xa > W) continue;
        const bw = xb - xa;
        if (bw < 1.5) continue;
        const gap = bw >= 4 ? 1 : 0;
        const bx = Math.max(0, xa + 0.5);
        const ex = Math.min(W, xb - gap);
        if (ex <= bx) continue;
        const yv = yOf(s.v);
        const g = ctx.createLinearGradient(0, yv, 0, tBot);
        g.addColorStop(0, colorAlpha(color, 0.58));
        g.addColorStop(1, colorAlpha(color, 0.16));
        ctx.fillStyle = g;
        ctx.fillRect(bx, yv, ex - bx, Math.max(1, tBot - yv));
        ctx.fillStyle = colorAlpha(mixColor(color, '#ffffff', 0.35), 0.95);
        ctx.fillRect(bx, yv, ex - bx, Math.max(1, Math.min(1.6, tBot - yv)));
      }
    }

    // ---- area fill for line / line-dots / step -----------------------------
    if (mode === 'line' || mode === 'line-dots' || mode === 'step') {
      const aTop = mode === 'line' ? 0.26 : mode === 'line-dots' ? 0.10 : 0.22;
      const aMid = mode === 'line' ? 0.08 : mode === 'line-dots' ? 0.035 : 0.07;
      const grad = ctx.createLinearGradient(0, tTop, 0, tBot);
      grad.addColorStop(0, colorAlpha(color, aTop));
      grad.addColorStop(0.75, colorAlpha(color, aMid));
      grad.addColorStop(1, colorAlpha(color, 0.012));
      for (const r of runs) {
        if (r.length < 2) continue;
        ctx.beginPath();
        if (mode === 'step') {
          ctx.moveTo(xOf(r[0].t), yOf(r[0].v));
          for (let k = 1; k < r.length; k++) {
            ctx.lineTo(xOf(r[k].t), yOf(r[k - 1].v));
            ctx.lineTo(xOf(r[k].t), yOf(r[k].v));
          }
        } else {
          r.forEach((s, k) => { const y = yOf(s.v); if (k === 0) ctx.moveTo(xOf(s.t), y); else ctx.lineTo(xOf(s.t), y); });
        }
        ctx.lineTo(xOf(r[r.length - 1].t), tBot);
        ctx.lineTo(xOf(r[0].t), tBot);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();
      }
    }

    // x/z gaps: faint dashed marker at mid-height so unknown spans stay visible
    for (let k = 0; k < samples.length; k++) {
      if (samples[k].v != null) continue;
      let e = k;
      while (e + 1 < samples.length && samples[e + 1].v == null) e++;
      const xa = clamp(xOf(samples[k].t), 0, W);
      const xb = clamp(xOf(samples[Math.min(e + 1, samples.length - 1)].t), 0, W);
      if (xb - xa > 1) {
        ctx.save();
        ctx.strokeStyle = 'rgba(255, 130, 140, 0.5)';
        ctx.setLineDash([2, 3]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(xa, yTop + h / 2);
        ctx.lineTo(xb, yTop + h / 2);
        ctx.stroke();
        ctx.restore();
      }
      k = e;
    }

    // ---- polyline (line / line-dots / step) --------------------------------
    if (mode !== 'dots' && mode !== 'bars') {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.7;
      ctx.lineJoin = mode === 'step' ? 'miter' : 'round';
      ctx.lineCap = 'round';
      for (const r of runs) {
        if (r.length < 2) continue;
        ctx.beginPath();
        if (mode === 'step') {
          ctx.moveTo(xOf(r[0].t), yOf(r[0].v));
          for (let k = 1; k < r.length; k++) {
            ctx.lineTo(xOf(r[k].t), yOf(r[k - 1].v));
            ctx.lineTo(xOf(r[k].t), yOf(r[k].v));
          }
        } else {
          r.forEach((s, k) => { const y = yOf(s.v); if (k === 0) ctx.moveTo(xOf(s.t), y); else ctx.lineTo(xOf(s.t), y); });
        }
        ctx.stroke();
      }
    }

    // ---- dots: 'dots' = markers only; 'line-dots' = big markers; 'line' keeps v0.4 sparse markers
    if (mode === 'dots' || mode === 'line-dots' || mode === 'line') {
      const drawDots = mode === 'dots' || mode === 'line-dots' || totalPts <= 140;
      if (drawDots) {
        let idx = 0;
        for (const r of runs) {
          for (const s of r) {
            const k = idx++;
            if (mode !== 'line' && (k % dotStride) !== 0) continue;
            const x = xOf(s.t);
            if (x < -2 || x > W + 2) continue;
            const y = yOf(s.v);
            if (mode === 'dots') {
              ctx.beginPath();
              ctx.fillStyle = color;
              ctx.shadowColor = colorAlpha(color, 0.55);
              ctx.shadowBlur = 4;
              ctx.arc(x, y, dotR, 0, Math.PI * 2);
              ctx.fill();
              ctx.shadowBlur = 0;
              ctx.beginPath();
              ctx.fillStyle = mixColor(color, '#ffffff', 0.45);
              ctx.arc(x, y, Math.max(0.9, dotR * 0.42), 0, Math.PI * 2);
              ctx.fill();
            } else if (mode === 'line-dots') {
              ctx.beginPath();
              ctx.fillStyle = mixColor(color, '#ffffff', 0.62);
              ctx.strokeStyle = colorAlpha(color, 0.95);
              ctx.lineWidth = 1.2;
              ctx.arc(x, y, dotR + 0.2, 0, Math.PI * 2);
              ctx.fill();
              ctx.stroke();
            } else {
              // v0.4 look for sparse line traces: dark halo + small coloured core
              ctx.beginPath();
              ctx.fillStyle = '#0b1118';
              ctx.arc(x, y, 2.2, 0, Math.PI * 2);
              ctx.fill();
              ctx.beginPath();
              ctx.fillStyle = color;
              ctx.arc(x, y, 1.35, 0, Math.PI * 2);
              ctx.fill();
            }
          }
        }
      }
    }

    // tiny auto-range labels at the top-left / bottom-left of the row
    ctx.font = mono;
    ctx.textAlign = 'left';
    ctx.fillStyle = colorAlpha(color, 0.82);
    ctx.textBaseline = 'top';
    ctx.fillText(`max ${this._fmtAnalogBound(max, radix)}`, PAD_L + 3, yTop + 3);
    ctx.textBaseline = 'bottom';
    ctx.fillStyle = 'rgba(150, 170, 195, 0.72)';
    ctx.fillText(`min ${this._fmtAnalogBound(min, radix)}`, PAD_L + 3, yTop + h - 3);
    ctx.restore();

    this._analogScales.set(row.id, {
      min, max, lo, hi, points: samples.length, numeric, unknown: unknownSamples,
      changes, radix, signed, mode, offset: off, yTop: tTop, yBottom: tBot, samples: samples.length,
    });
  }

  /* ---------------------- v0.4 edge index + snap ------------------------- */

  /** Sorted ticks where the row's digital value changes (cached per series). */
  _changeTicks(series) {
    let ticks = this._edgeCache.get(series);
    if (ticks) return ticks;
    ticks = [];
    for (let j = 1; j < series.length; j++) {
      if (series[j][1] !== series[j - 1][1]) ticks.push(series[j][0]);
    }
    this._edgeCache.set(series, ticks);
    return ticks;
  }

  /**
   * Nearest edge/sample tick to a DISPLAY tick for one row.
   * v0.5: the row's time offset is applied here — the search runs on
   * `tick - offset` in original time, and the returned value is an ORIGINAL
   * tick (callers add the offset back to get the display tick).
   */
  _nearestEdgeTick(row, tick) {
    const s = row.series;
    if (!s || !s.length) return null;
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    const local = tick - off;
    let list;
    if (row.analog && row.sig.width > 1) {
      // analog snap target = sampling points (every series point)
      let lo = 0, hi = s.length - 1;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (s[mid][0] < local) lo = mid + 1; else hi = mid; }
      let best = null, bd = Infinity;
      for (const j of [lo - 1, lo]) {
        if (j < 0 || j >= s.length) continue;
        const d = Math.abs(s[j][0] - local);
        if (d < bd) { bd = d; best = s[j][0]; }
      }
      return best;
    }
    list = this._changeTicks(s);
    if (!list.length) return null;
    let lo = 0, hi = list.length - 1;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (list[mid] < local) lo = mid + 1; else hi = mid; }
    let best = null, bd = Infinity;
    for (const j of [lo - 1, lo]) {
      if (j < 0 || j >= list.length) continue;
      const d = Math.abs(list[j] - local);
      if (d < bd) { bd = d; best = list[j]; }
    }
    return best;
  }

  /**
   * Find the nearest visible transition edge within SNAP_PX CSS pixels of x.
   * With a rowId only that row is considered; otherwise the union of all
   * visible rows (non-hidden, with a loaded series) is searched.
   */
  _resolveSnap(x, baseTick, rowId) {
    const view = this.view;
    let best = null;
    const consider = (row) => {
      if (!row || row.hidden || !row.series || !row.series.length) return;
      const et = this._nearestEdgeTick(row, baseTick);
      if (et == null) return;
      // v0.5: `et` is in original time — its on-screen position is et + offset.
      const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
      const dispTick = et + off;
      if (dispTick < view.t0 - 1e-9 || dispTick > view.t1 + 1e-9) return;
      const px = this.xOf(dispTick);
      const dist = Math.abs(px - x);
      if (dist > SNAP_PX + 1e-6) return;
      if (best && dist >= best.pixels) return;
      const raw = valueAt(row.series, et);
      const radix = this.effectiveRadix(row);
      const f = formatValue(raw, row.sig.width, radix);
      // human-friendly literal for the snap toast: 0x08 / 0b00001000 / 8 / -1 / 'A'
      let valueText = f.text;
      if (f.unknown) valueText = String(raw);
      else if (row.sig.width === 1) valueText = String(raw);
      else if (radix === 'hex') valueText = '0x' + f.text;
      else if (radix === 'bin') valueText = '0b' + f.text;
      else if (radix === 'ascii') valueText = `'${f.text}'`;
      best = {
        tick: Math.round(dispTick), originalTick: Math.round(et), offset: off,
        rowId: row.id, signal: row.sig.path, value: valueText,
        valueText, raw: String(raw), pixels: Math.round(dist * 100) / 100, x: Math.round(px * 100) / 100,
      };
    };
    if (rowId) consider(this.rowById(rowId));
    else for (const r of this.rows) consider(r);
    return best;
  }

  _clearSnapFlash() {
    clearTimeout(this._snapTimer);
    this._snapFlash = null;
    this.lastSnap = null;
    if (this.root) delete this.root.dataset.snapped;
    for (const n of this.labelsEl.querySelectorAll('.wave-row.is-snapped')) n.classList.remove('is-snapped');
  }

  _markSnap(snap) {
    this.lastSnap = snap;
    const now = (typeof performance !== 'undefined' ? performance.now() : Date.now());
    this._snapFlash = { tick: snap.tick, rowId: snap.rowId, until: now + SNAP_FLASH_MS };
    const ts = this.wave.timescale;
    this.toast(`已吸附到跳变沿：${snap.signal} = ${snap.value} @ ${fmtTime(snap.tick, ts)}`, 'info', { timeout: 1500, key: 'snap' });
    if (this.root) this.root.dataset.snapped = '1';
    for (const n of this.labelsEl.querySelectorAll('.wave-row.is-snapped')) n.classList.remove('is-snapped');
    const rowEl = this.labelsEl.querySelector(`.wave-row[data-id="${cssEscape(snap.rowId)}"]`);
    if (rowEl) rowEl.classList.add('is-snapped');
    clearTimeout(this._snapTimer);
    this._snapTimer = setTimeout(() => {
      this._snapFlash = null;
      if (this.root) delete this.root.dataset.snapped;
      for (const n of this.labelsEl.querySelectorAll('.wave-row.is-snapped')) n.classList.remove('is-snapped');
      this.scheduleDraw();
    }, SNAP_FLASH_MS + 40);
    this.scheduleDraw();
  }

  /**
   * Resolve a click at local x on `elm` to a cursor tick.
   * Snaps to the nearest transition edge within SNAP_PX unless Alt is held.
   * `rowId` null = ruler / blank canvas → search the union of visible rows.
   */
  _snapOrRaw(x, rowId, altKey) {
    const baseTick = clamp(this.tOf(x), this.wave.start, this.wave.end);
    if (altKey) { this._clearSnapFlash(); return baseTick; }
    const snap = this._resolveSnap(x, baseTick, rowId || null);
    if (!snap) { this._clearSnapFlash(); return baseTick; }
    this._markSnap(snap);
    return snap.tick;
  }

  _drawRuler(ticks, W) {
    const rc = this.rulerCanvas;
    const dpr = window.devicePixelRatio || 1;
    const bw = Math.max(1, Math.round(W * dpr));
    const bh = Math.max(1, Math.round(RULER_H * dpr));
    if (rc.width !== bw) rc.width = bw;
    if (rc.height !== bh) rc.height = bh;
    rc.style.width = `${W}px`;
    rc.style.height = `${RULER_H}px`;
    this.rulerWrap.style.width = `${W}px`;
    const ctx = rc.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, RULER_H);

    const g = ctx.createLinearGradient(0, 0, 0, RULER_H);
    g.addColorStop(0, '#111923');
    g.addColorStop(1, '#0d141c');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, RULER_H);
    // baseline
    ctx.fillStyle = 'rgba(140, 165, 200, 0.18)';
    ctx.fillRect(0, RULER_H - 1, W, 1);

    const ts = this.wave.timescale;
    const view = this.view;
    const font = `500 10.5px ${MONO}`;

    // minor ticks
    if (ticks.minor && ticks.step / ticks.minor <= 10) {
      const mstep = ticks.minor;
      const first = Math.ceil(view.t0 / mstep) * mstep;
      ctx.strokeStyle = 'rgba(150, 175, 205, 0.28)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let t = first; t <= view.t1 + 1e-9; t += mstep) {
        const x = Math.round(this.xOf(t)) + 0.5;
        if (x < 0 || x > W) continue;
        ctx.moveTo(x, RULER_H - 6);
        ctx.lineTo(x, RULER_H - 1);
      }
      ctx.stroke();
    }

    // major ticks + labels
    ctx.font = font;
    ctx.textBaseline = 'middle';
    const placed = [];
    for (const t of ticks.ticks) {
      if (t < view.t0 - 1e-9 || t > view.t1 + 1e-9) continue;
      const x = Math.round(this.xOf(t)) + 0.5;
      if (x < -1 || x > W + 1) continue;
      ctx.strokeStyle = 'rgba(170, 195, 225, 0.55)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, RULER_H - 9);
      ctx.lineTo(x, RULER_H - 1);
      ctx.stroke();
      const label = fmtTime(t, ts);
      const tw = ctx.measureText(label).width;
      let lx = clamp(x, tw / 2 + 6, W - tw / 2 - 6);
      // avoid collisions with a previous label (can happen for tiny views)
      for (const p of placed) {
        if (Math.abs(p - lx) < tw + 12) { lx = p + tw + 12; break; }
      }
      if (lx + tw / 2 > W - 4) continue;
      placed.push(lx);
      ctx.fillStyle = 'rgba(196, 210, 228, 0.92)';
      ctx.textAlign = 'center';
      ctx.fillText(label, lx, RULER_H - 17);
    }

    // cursor flags (v0.4: A = primary white flag, B = secondary amber flag).
    // When the two flags would overlap, B is shifted right of A (or left when
    // that would overflow the plot; as a last resort it stacks on a second row).
    ctx.font = `700 10px ${MONO}`;
    const layoutFlag = (t, letter) => {
      const x = this.xOf(t);
      if (x < -0.5 || x > W + 0.5) return null;
      const label = `${letter} ${fmtTime(t, ts)}`;
      const tw = ctx.measureText(label).width;
      const fw = tw + 12;
      const fh = 16;
      const fx = clamp(x - fw / 2, 2, Math.max(2, W - fw - 2));
      return { t, letter, x, label, tw, fw, fh, fx, fy: 3 };
    };
    const drawFlag = (f, color, textColor) => {
      if (!f) return;
      const { fx, fw, fh, fy, x } = f;
      ctx.save();
      ctx.fillStyle = color;
      roundRect(ctx, fx, fy, fw, fh, 4);
      ctx.fill();
      ctx.beginPath();
      const px = clamp(x, fx + 5, fx + fw - 5);
      ctx.moveTo(px - 4, fy + fh - 0.5);
      ctx.lineTo(px + 4, fy + fh - 0.5);
      ctx.lineTo(px, fy + fh + 4);
      ctx.closePath();
      ctx.fill();
      ctx.restore();
      ctx.fillStyle = textColor;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.font = `700 10px ${MONO}`;
      ctx.fillText(f.label, fx + fw / 2, fy + fh / 2 + 0.5);
    };
    const fa = this.cursor != null ? layoutFlag(this.cursor, 'A') : null;
    const fb = this.cursor2 != null ? layoutFlag(this.cursor2, 'B') : null;
    let shift = 0;
    if (fa && fb && fb.fx < fa.fx + fa.fw + 2 && fb.fx + fb.fw > fa.fx - 2) {
      const natural = fb.fx;
      let nx = fa.fx + fa.fw + 4;
      if (nx + fb.fw > W - 2) nx = fa.fx - fb.fw - 4;
      fb.fx = clamp(nx, 2, Math.max(2, W - fb.fw - 2));
      if (fb.fx < fa.fx + fa.fw + 2 && fb.fx + fb.fw > fa.fx - 2) fb.fy = fa.fy + fa.fh + 3;
      shift = Math.round(fb.fx - natural);
    }
    this._secondFlagShift = shift;
    if (fa) drawFlag(fa, CURSOR_A_COLOR, '#0a0e14');
    if (fb) drawFlag(fb, CURSOR_B_COLOR, '#1a1206');
  }

  /* ------------------------------ hit testing --------------------------- */

  rowAtClientY(clientY) {
    const rect = this.canvas.getBoundingClientRect();
    const y = clientY - rect.top + this.scrollEl.scrollTop;
    let acc = 0;
    for (const r of this.rows) {
      const h = rowHeight(r);
      if (y >= acc && y < acc + h) return r.id;
      acc += h;
    }
    return null;
  }

  rowAtLocalY(localY) {
    const y = localY + this.scrollEl.scrollTop;
    let acc = 0;
    for (const r of this.rows) {
      const h = rowHeight(r);
      if (y >= acc && y < acc + h) return r.id;
      acc += h;
    }
    return null;
  }

  /* ------------------------------ canvas events ------------------------- */

  _localXY(ev, elm = this.canvas) {
    const rect = elm.getBoundingClientRect();
    return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
  }

  _onCanvasDown(ev) {
    if (this._destroyed) return;
    this._hideTip();
    if (ev.button === 2) return;
    const { x } = this._localXY(ev);
    ev.preventDefault();
    try { this.canvas.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
    this._pan = {
      pointerId: ev.pointerId, startX: ev.clientX, startY: ev.clientY, startTick: this.tOf(x),
      moved: false, view0: { ...this.view }, button: ev.button, target: 'canvas',
      rowId: this.rowAtClientY(ev.clientY), shift: ev.shiftKey, alt: ev.altKey,
    };
    this.canvas.classList.add('is-grabbing');
    this._hideTip();
  }

  _onCanvasMove(ev) {
    const { x } = this._localXY(ev);
    const rowId = this.rowAtClientY(ev.clientY);
    const tick = clamp(this.tOf(x), this.wave.start, this.wave.end);
    if (this._pan) {
      const dx = ev.clientX - this._pan.startX;
      const dy = ev.clientY - this._pan.startY;
      if (!this._pan.moved && Math.hypot(dx, dy) > 4) this._pan.moved = true;
      if (this._pan.moved) {
        // Only the left button drags/pans. Middle (B) and Shift/Alt clicks are
        // cursor placement gestures; moving them past the threshold cancels
        // the click instead of panning.
        if (this._pan.button === 0) {
          const span = this._pan.view0.t1 - this._pan.view0.t0;
          const full = this.wave.end - this.wave.start;
          if (span < full - 1e-9) {
            let dt = (-dx / Math.max(1, this._plotW || 1)) * span;
            let t0 = this._pan.view0.t0 + dt;
            let t1 = this._pan.view0.t1 + dt;
            if (t0 < this.wave.start) { t0 = this.wave.start; t1 = t0 + span; }
            if (t1 > this.wave.end) { t1 = this.wave.end; t0 = t1 - span; }
            if (t0 !== this.view.t0 || t1 !== this.view.t1) {
              this.view = { t0, t1 };
              this._afterViewChange();
            }
          }
        }
        this.hover = null;
        this._hideTip();
        return;
      }
    }
    const prev = this.hover;
    this.hover = { x, y: this._localXY(ev).y, tick, rowId };
    this._lastHoverTick = tick;
    this._lastClient = { x: ev.clientX, y: ev.clientY, rowId, tick };
    this._showTipForHover();
    if (!prev || prev.rowId !== rowId) {
      for (const r of this.labelsEl.querySelectorAll('.wave-row.is-hover')) r.classList.remove('is-hover');
      if (rowId) {
        const rowEl = this.labelsEl.querySelector(`.wave-row[data-id="${cssEscape(rowId)}"]`);
        if (rowEl) rowEl.classList.add('is-hover');
      }
    }
    this.scheduleDraw();
  }

  _onCanvasUp(ev, cancelled = false) {
    if (!this._pan) return;
    const pan = this._pan;
    this._pan = null;
    try { this.canvas.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
    this.canvas.classList.remove('is-grabbing');
    if (cancelled) return;
    if (!pan.moved && (pan.button === 0 || pan.button === 1)) {
      const rect = this.canvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const rowId = this.rowAtClientY(ev.clientY);
      // Left = primary A; middle = secondary B; Shift+left is a B alias;
      // Alt disables edge snapping. Snap only applies to the clicked row
      // (blank area → union of all visible rows, see _resolveSnap).
      const which = pan.button === 1 || ev.shiftKey || pan.shift ? 'b' : 'a';
      const tick = this._snapOrRaw(x, rowId, !!ev.altKey);
      this.setCursor(tick, which);
      if (rowId) this.selectRow(rowId);
    }
    this._lastClient = { x: ev.clientX, y: ev.clientY };
    this.scheduleDraw();
  }

  _onRulerDown(ev) {
    if (ev.button === 2) return;
    const x = this._localXY(ev, this.rulerCanvas).x;
    ev.preventDefault();
    try { this.rulerCanvas.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
    this._pan = {
      pointerId: ev.pointerId, startX: ev.clientX, startY: ev.clientY, startTick: this.tOf(x),
      moved: false, view0: { ...this.view }, button: ev.button, target: 'ruler', shift: ev.shiftKey, alt: ev.altKey,
    };
    this.rulerCanvas.classList.add('is-grabbing');
  }

  _onRulerMove(ev) {
    const { x } = this._localXY(ev, this.rulerCanvas);
    const tick = clamp(this.tOf(x), this.wave.start, this.wave.end);
    if (this._pan) {
      const dx = ev.clientX - this._pan.startX;
      if (!this._pan.moved && Math.abs(dx) > 4) this._pan.moved = true;
      if (this._pan.moved) {
        if (this._pan.button === 0) {
          const span = this._pan.view0.t1 - this._pan.view0.t0;
          const full = this.wave.end - this.wave.start;
          if (span < full - 1e-9) {
            let dt = (-dx / Math.max(1, this._plotW || 1)) * span;
            let t0 = this._pan.view0.t0 + dt;
            let t1 = this._pan.view0.t1 + dt;
            if (t0 < this.wave.start) { t0 = this.wave.start; t1 = t0 + span; }
            if (t1 > this.wave.end) { t1 = this.wave.end; t0 = t1 - span; }
            this.view = { t0, t1 };
            this._afterViewChange();
          }
        }
        return;
      }
    }
    this.hover = { x, y: 0, tick, rowId: null };
    this._lastHoverTick = tick;
    this.scheduleDraw();
  }

  _onRulerUp(ev, cancelled = false) {
    if (!this._pan) return;
    const pan = this._pan;
    this._pan = null;
    try { this.rulerCanvas.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
    this.rulerCanvas.classList.remove('is-grabbing');
    if (cancelled) return;
    if (!pan.moved && (pan.button === 0 || pan.button === 1)) {
      const x = ev.clientX - this.rulerCanvas.getBoundingClientRect().left;
      const which = pan.button === 1 || ev.shiftKey || pan.shift ? 'b' : 'a';
      // ruler clicks have no row → snap across the union of all visible rows
      const tick = this._snapOrRaw(x, null, !!ev.altKey);
      this.setCursor(tick, which);
    }
  }

  _onWheel(ev) {
    if (this._destroyed || !this.hasWave()) return;
    ev.preventDefault();
    const unit = ev.deltaMode === 1 ? 30 : ev.deltaMode === 2 ? Math.max(40, this.scrollEl.clientHeight || 300) : 1;
    const dy = ev.deltaY * unit;
    const dx = ev.deltaX * unit;
    // Ctrl / ⌘ + wheel (and Chromium trackpad pinch, which arrives as
    // ctrlKey=true wheel) → zoom anchored at the pointer.
    if (ev.ctrlKey || ev.metaKey) {
      const rect = this.canvas.getBoundingClientRect();
      const px = ev.clientX - rect.left;
      const anchor = clamp(this.tOf(clamp(px, 0, Math.max(1, this._plotW))), this.wave.start, this.wave.end);
      const factor = Math.exp(clamp(dy, -260, 260) * 0.0021);
      this.zoomAt(anchor, factor);
      this._lastHoverTick = anchor;
      // keep hover in sync after zoom
      if (this.hover) {
        this.hover = { ...this.hover, tick: clamp(this.tOf(clamp(px, 0, Math.max(1, this._plotW))), this.wave.start, this.wave.end) };
        this._lastHoverTick = this.hover.tick;
        this.scheduleDraw();
      }
      return;
    }
    // Shift + wheel / horizontal wheel (ΔX dominant) → horizontal pan.
    if (ev.shiftKey || (Math.abs(dx) > Math.abs(dy) && Math.abs(dy) < 4)) {
      const delta = Math.abs(dx) > Math.abs(dy) ? dx : dy;
      this.panByPixels(delta);
      return;
    }
    // Plain wheel → vertical scroll of the row viewport. #wave-scroll is the
    // single scroll container for both #wave-labels and #wave-plot, so
    // scrolling it here keeps labels, ruler and canvas in sync; the handler
    // lives on #wave-body, so the wheel works over labels, ruler and canvas.
    this.scrollEl.scrollTop += dy;
  }

  _onCanvasContext(ev) {
    ev.preventDefault();
    if (this._pan) return;
    const rect = this.canvas.getBoundingClientRect();
    const x = ev.clientX - rect.left;
    const tick = this.clampTick(this.tOf(x));
    const rowId = this.rowAtClientY(ev.clientY);
    if (rowId) {
      // v0.11: right-clicking a row in the plot keeps an existing multi-selection.
      this._selectForContextMenu(rowId);
      this._showRowMenu(rowId, ev.clientX, ev.clientY);
      return;
    }
    const tsText = fmtTime(tick, this.wave.timescale);
    showContextMenu({
      x: ev.clientX, y: ev.clientY, label: '波形画布菜单',
      items: [
        { label: `在此处设置主游标（左键）(${tsText})`, icon: 'target', shortcut: '左键', cmd: 'set-cursor-a', action: () => this.setCursor(tick, 'a') },
        { label: `在此处设置副游标（中键）(${tsText})`, icon: 'sort', shortcut: '中键', cmd: 'set-cursor-b', action: () => this.setCursor(tick, 'b') },
        { label: '清除副游标 (Δ)', icon: 'close', cmd: 'clear-b', disabled: this.cursor2 == null, action: () => this.clearSecondary() },
        { label: '清除所有游标', icon: 'close', cmd: 'reset-cursors', disabled: this.cursor == null && this.cursor2 == null, action: () => this.resetCursors() },
        { separator: true },
        { label: 'Fit 全部范围', icon: 'fit', shortcut: 'F', cmd: 'fit', action: () => this.fit() },
        { label: '放大', icon: 'zoomIn', cmd: 'zoom-in', action: () => this.zoomBy(1 / 1.5) },
        { label: '缩小', icon: 'zoomOut', cmd: 'zoom-out', action: () => this.zoomBy(1.5) },
        { separator: true },
        { label: '隐藏所有信号', icon: 'eyeOff', cmd: 'hide-all', disabled: !this.rows.some((r) => !r.hidden), action: () => this.hideAll() },
        { label: '显示所有信号', icon: 'eye', cmd: 'show-all', disabled: !this.rows.some((r) => r.hidden), action: () => this.showAll() },
        { label: '清除所有信号', icon: 'trash', danger: true, cmd: 'clear-all', disabled: !this.rows.length, action: () => this.clearRows() },
      ],
    });
  }

  _onRulerContext(ev) {
    ev.preventDefault();
    const rect = this.rulerCanvas.getBoundingClientRect();
    const tick = this.clampTick(this.tOf(ev.clientX - rect.left));
    showContextMenu({
      x: ev.clientX, y: ev.clientY, label: '时间轴菜单',
      items: [
        { label: `在此处设置主游标（左键）(${fmtTime(tick, this.wave.timescale)})`, icon: 'target', action: () => this.setCursor(tick, 'a') },
        { label: '在此处设置副游标（中键）(Δ)', icon: 'sort', action: () => this.setCursor(tick, 'b') },
        { label: '清除副游标', icon: 'close', disabled: this.cursor2 == null, action: () => this.clearSecondary() },
        { separator: true },
        { label: 'Fit 全部范围', icon: 'fit', shortcut: 'F', action: () => this.fit() },
        { label: '缩放至游标附近', icon: 'zoomIn', disabled: this.cursor != null && (this.cursor < this.view.t0 || this.cursor > this.view.t1), action: () => { if (this.cursor != null) this.zoomAt(this.cursor, 0.5); } },
      ],
    });
  }

  _showRowMenu(id, clientX, clientY) {
    const row = this.rowById(id);
    if (!row) return;
    // v0.11: right-click inside a multi-selection → the menu applies to ALL selected rows.
    const targets = this._targetIds(id).map((x) => this.rowById(x)).filter(Boolean);
    if (!targets.length) targets.push(row);
    const ids = targets.map((t) => t.id);
    const multiSel = targets.length > 1;
    const idx = this.rows.indexOf(row);
    const sig = row.sig;
    const eff = this.effectiveRadix(row);
    const multi = sig.width > 1;
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    const ts = this.wave.timescale;
    const step = this.offsetStep();
    const half = Math.max(1, Math.round((this.view.t1 - this.view.t0) / 2));
    // v0.8: expand / collapse bit rows from the row menu (primary row only).
    const isBitRow = !!row.isBit;
    const parentRow = isBitRow ? this.rowById(row.bitOf) : null;
    const canExpandRow = this._canExpandBits(row);
    const bitsOpen = !isBitRow && (!!row.bitsOpen || this.rows.some((r) => r.isBit && r.bitOf === id));
    const bitsItem = isBitRow
      ? {
          label: `折叠到父信号${parentRow ? `（${parentRow.sig.name}）` : ''}`, icon: 'sort', cmd: 'row-bits-collapse',
          title: '移除这一行所属父信号的全部位行（父行本身保留）',
          action: () => this.toggleRowBits(id),
        }
      : {
          label: bitsOpen ? '折叠位' : (canExpandRow ? `展开为 ${sig.width} 位` : '展开为位'), icon: 'sort',
          cmd: bitsOpen ? 'row-bits-collapse' : 'row-bits-expand',
          checked: bitsOpen,
          disabled: !canExpandRow && !bitsOpen,
          hint: canExpandRow || bitsOpen ? '' : (row.analog ? '模拟波形行不可展开' : '1-bit 信号无需展开'),
          title: bitsOpen
            ? '折叠当前行下方的全部位行（父行保留；位行各自的偏移 / 隐藏不保留）'
            : (row.analog
              ? '模拟波形行不可展开为位：请先切回数字波形'
              : (multi ? `在该行下方插入 ${sig.width} 个位行（MSB → LSB），位行可单独 offset / 逻辑运算 / 搜索 / 删除` : '1-bit 信号无需展开')),
          action: () => this.toggleRowBits(id),
        };

    // v0.11: per-row setting items now apply to every target when multi-selecting.
    const allHaveRadix = (cur) => targets.every((t) => this.effectiveRadix(t) === cur);
    const rowRadixItem = (cur) => {
      const sign = cur === 'dec' || cur === 'signed';
      return {
        label: RADIX_MENU_LABEL[cur],
        checked: multiSel ? allHaveRadix(cur) : eff === cur,
        radixItem: true,
        cmd: `${sign ? 'row-sign' : 'row-radix'}-${cur}`,
        action: () => {
          this._applyRows(ids, (x) => { this.setRowRadix(x, cur); return true; });
          if (multiSel) this.toast(`已把 ${targets.length} 个信号设为 ${RADIX_MENU_LABEL[cur]}`, 'info', { timeout: 1700, key: 'row-radix' });
        },
      };
    };

    // v0.11 analog items: only multi-bit non-bit rows take part; the toggle sets
    // every eligible target to the same final value (all analog → switch back to
    // digital, otherwise → show as analog).
    const analogEligible = targets.filter((t) => (t.sig.width || 1) > 1 && !t.isBit);
    const analogEligibleIds = analogEligible.map((t) => t.id);
    const analogOn = analogEligible.length > 0 && analogEligible.every((t) => !!t.analog);
    const analogNext = !analogOn;
    const analogLabel = analogNext ? '显示为模拟波形' : '切回数字波形';
    const analogTargets = analogEligible.filter((t) => !!t.analog);
    const analogTargetIds = analogTargets.map((t) => t.id);
    const toggleAnalogAll = () => {
      if (!analogEligibleIds.length) return;
      const n = this._applyRows(analogEligibleIds, (x) => this.setRowAnalog(x, analogNext));
      if (n && multiSel) this.toast(`已把 ${n} 个信号${analogNext ? '显示为模拟波形' : '切回数字波形'}`, 'info', { timeout: 1600, key: 'analog' });
    };
    const curModeOf = (t) => (ANALOG_MODES.includes(t.analogMode) ? t.analogMode : 'line');
    const curHOf = (t) => t.analogH || ANALOG_H;
    const modeItem = (m) => ({
      label: `${ANALOG_MODE_LABEL[m]}（${m}）`,
      checked: analogTargets.length > 0 && analogTargets.every((t) => curModeOf(t) === m),
      disabled: !analogTargets.length,
      cmd: `row-analog-mode-${m}`,
      action: () => {
        const n = this._applyRows(analogTargetIds, (x) => this.setRowAnalogMode(x, m));
        if (!n) return;
        if (multiSel) this.toast(`已把 ${n} 个模拟行的样式设为：${ANALOG_MODE_LABEL[m]}`, 'info', { timeout: 1600, key: 'analog-mode' });
        else this.toast(`${sig.path} 模拟样式：${ANALOG_MODE_LABEL[m]}`, 'info', { timeout: 1600, key: 'analog-mode' });
      },
    });
    const heightItem = (h) => ({
      label: ANALOG_HEIGHT_LABEL[h],
      checked: analogTargets.length > 0 && analogTargets.every((t) => curHOf(t) === h),
      disabled: !analogTargets.length,
      cmd: `row-analog-height-${h}`,
      action: () => {
        const n = this._applyRows(analogTargetIds, (x) => this.setRowAnalogHeight(x, h));
        if (!n) return;
        if (multiSel) this.toast(`已把 ${n} 个模拟行的高度设为：${h}px（${ANALOG_HEIGHT_LABEL[h]}）`, 'info', { timeout: 1600, key: 'analog-height' });
        else this.toast(`${sig.path} 模拟行高：${h}px（${ANALOG_HEIGHT_LABEL[h]}）`, 'info', { timeout: 1600, key: 'analog-height' });
      },
    });

    // v0.11: logic dialog is pre-checked with the selected non-derived rows.
    const logicDisabled = targets.every((t) => !!t.expr);
    const logicHint = logicDisabled ? '派生信号不能作为输入' : '';

    const anyOffset = targets.some((t) => Number(t.offset) !== 0);
    const anyVisible = targets.some((t) => !t.hidden);

    const items = [
      ...(multiSel ? [
        { header: `已选 ${targets.length} 行 — 以下配置同时生效（右键主行：${sig.path}）` },
        { separator: true },
      ] : []),
      { label: sig.src ? '跳转源码声明' : '无源码位置', icon: 'code', cmd: 'jump-src', disabled: !sig.src, action: () => this.onRowActivate(sig, { from: 'menu' }) },
      { label: '复制信号路径', icon: 'copy', cmd: 'copy-path', action: () => this._copyPath(sig.path) },
      { label: '搜索数值…', icon: 'search', cmd: 'row-search', title: '在当前信号中搜索某个数值（0x1F、8\'h1F、31、x、z…）出现的位置，点击结果跳转定位', action: () => this.openSearchModal(id) },
      {
        label: '逻辑运算', icon: 'pulse', cmd: 'row-logic',
        disabled: logicDisabled, hint: logicHint,
        title: logicDisabled
          ? '派生波形由公式计算得到，不能再作为逻辑运算的输入信号'
          : (multiSel ? `用已选的 ${targets.length} 个信号作为输入，编写逻辑公式生成新的派生波形` : '把当前信号作为输入，编写逻辑公式生成新的派生波形'),
        action: () => this.openLogicDialog(ids),
      },
      { separator: true },
      // v0.4: radix and signedness are grouped into separate second-level
      // submenus; the first level no longer flattens HEX/BIN/UNSIGNED/…
      { label: '进制', icon: 'braces', cmd: 'row-radix', children: [rowRadixItem('hex'), rowRadixItem('bin'), rowRadixItem('ascii')] },
      { label: '有符号 / 无符号', icon: 'sort', cmd: 'row-sign', children: [rowRadixItem('dec'), rowRadixItem('signed')] },
      {
        label: analogLabel,
        icon: analogNext ? 'wave' : 'pulse',
        cmd: 'row-analog',
        checked: analogOn,
        disabled: !analogEligible.length,
        hint: analogEligible.length ? '' : '仅多 bit 信号',
        title: !analogEligible.length
          ? '仅多 bit 信号支持模拟波形'
          : (multiSel
            ? (analogNext ? `把已选的 ${analogEligible.length} 个多 bit 信号显示为模拟波形` : `把已选的 ${analogEligible.length} 个多 bit 信号切回数字波形`)
            : (row.analog ? '切回数字波形（当前为模拟波形）' : '显示为模拟波形（仅多 bit；按当前进制解释数值，signed 为补码）')),
        action: toggleAnalogAll,
      },
      {
        label: '模拟显示', icon: 'wave', cmd: 'row-analog-opts',
        disabled: !analogEligible.length,
        hint: analogEligible.length ? '' : '仅多 bit 信号',
        title: analogEligible.length
          ? '模拟波形选项：先开启模拟，再选择样式（折线 / 阶梯 / 点阵 / 折线+点 / 柱状）与高度（48 / 72 / 96 / 128 px）'
          : '仅多 bit 信号支持模拟波形',
        children: [
          {
            label: analogLabel,
            icon: analogNext ? 'wave' : 'pulse',
            cmd: 'row-analog-opts-toggle',
            checked: analogOn,
            disabled: !analogEligible.length,
            action: toggleAnalogAll,
          },
          { separator: true },
          {
            label: '样式', icon: 'wave', cmd: 'row-analog-style', disabled: !analogTargets.length,
            hint: analogTargets.length ? '' : '先开启模拟显示',
            children: ANALOG_MODES.map(modeItem),
          },
          {
            label: '高度', icon: 'sort', cmd: 'row-analog-height', disabled: !analogTargets.length,
            hint: analogTargets.length ? '' : '先开启模拟显示',
            children: ANALOG_HEIGHTS.map(heightItem),
          },
        ],
      },
      bitsItem,
      {
        label: '时间偏移 (Offset)', icon: 'clock', cmd: 'row-offset',
        title: multiSel
          ? `对已选的 ${targets.length} 行同时生效：正值波形右移（延后显示），负值左移（提前显示）；不修改数据`
          : '仅影响显示：正值波形右移（延后显示），负值左移（提前显示）；不修改数据',
        children: [
          { header: multiSel ? `已选 ${targets.length} 行 · 主行偏移：${off ? this.fmtOffset(off) : '无偏移'}` : (off ? `当前偏移：${this.fmtOffset(off)}（${off > 0 ? '右移' : '左移'}）` : '当前偏移：无偏移') },
          { separator: true },
          {
            label: `左移（提前） −${fmtTime(step, ts)}`, cmd: 'row-offset-left-step',
            action: () => this._applyRows(ids, (x) => this.shiftRowOffset(x, -step)),
          },
          {
            label: `右移（延后） +${fmtTime(step, ts)}`, cmd: 'row-offset-right-step',
            action: () => this._applyRows(ids, (x) => this.shiftRowOffset(x, step)),
          },
          {
            label: `左移半屏 −${fmtTime(half, ts)}`, cmd: 'row-offset-left-half',
            action: () => this._applyRows(ids, (x) => this.shiftRowOffset(x, -half)),
          },
          {
            label: `右移半屏 +${fmtTime(half, ts)}`, cmd: 'row-offset-right-half',
            action: () => this._applyRows(ids, (x) => this.shiftRowOffset(x, half)),
          },
          { separator: true },
          { label: '自定义偏移…', icon: 'target', cmd: 'row-offset-custom', action: () => this.openOffsetModal(id) },
          {
            label: '重置偏移 (0)', icon: 'refresh', cmd: 'row-offset-reset', disabled: !anyOffset,
            action: () => this._applyRows(ids, (x) => this.setRowOffset(x, 0)),
          },
        ],
      },
      { separator: true },
      { label: '上移', icon: 'up', cmd: 'move-up', disabled: idx <= 0, action: () => this.swapRows(id, -1) },
      { label: '下移', icon: 'down', cmd: 'move-down', disabled: idx >= this.rows.length - 1, action: () => this.swapRows(id, 1) },
      {
        label: anyVisible ? '隐藏信号' : '显示信号',
        icon: anyVisible ? 'eyeOff' : 'eye',
        cmd: 'toggle-hidden',
        action: () => {
          if (!multiSel) { this.toggleHidden(id); return; }
          this._applyRows(ids, (x) => { this.toggleHidden(x); return true; });
        },
      },
      {
        label: multiSel ? `移除 ${targets.length} 个信号` : (isBitRow ? '移除该位' : '移除信号'),
        icon: 'trash', danger: true, shortcut: 'Del', cmd: 'remove-row',
        action: () => {
          if (!multiSel) { this.removeRow(id); return; }
          this._applyRows(ids, (x) => this.removeRow(x));
        },
      },
      { label: '清除所有信号', icon: 'trash', danger: true, cmd: 'clear-all', disabled: !this.rows.length, action: () => this.clearRows() },
    ];
    showContextMenu({
      x: clientX, y: clientY, label: '波形行菜单',
      items,
    });
  }

  async _copyPath(path) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(path);
        this.toast(`已复制信号路径：${path}`, 'success', { timeout: 1700, key: 'copy-path' });
        return;
      }
    } catch { /* fall back below */ }
    try {
      const ta = document.createElement('textarea');
      ta.value = path;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      this.toast(ok ? `已复制信号路径：${path}` : `复制失败：${path}`, ok ? 'success' : 'warn', { timeout: 1700, key: 'copy-path' });
    } catch {
      this.toast(`复制失败：${path}`, 'warn', { timeout: 1700, key: 'copy-path' });
    }
  }

  /* ------------------------------ drop indicator ------------------------ */

  /**
   * v0.5: insertion index for an external signal drag at `clientY`.
   * Geometry is identical to rowAtClientY: canvas-local y = clientY − canvas.top
   * + scrollTop, accumulating the ACTUAL row heights (analog rows may be 48–128).
   * Upper half of row i (before its midpoint) → i; lower half → i+1; blank /
   * below the last row → rows.length; empty list / above the first row → 0.
   */
  insertIndexAtClientY(clientY) {
    const rect = this.canvas.getBoundingClientRect();
    const y = clientY - rect.top + this.scrollEl.scrollTop;
    let acc = 0;
    for (let i = 0; i < this.rows.length; i++) {
      const h = rowHeight(this.rows[i]);
      if (y < acc + h / 2) return i;
      acc += h;
    }
    return this.rows.length;
  }

  /** v0.5: update the external-drag insert indicator from a clientY. */
  _setDropInsertIndex(clientY) {
    const idx = this.insertIndexAtClientY(clientY);
    if (idx === this._dropInsertIndex) return idx;
    this._dropInsertIndex = idx;
    this._applyDropInsertIndicator();
    this.scheduleDraw();
    return idx;
  }

  /** v0.5: paint label-column insert marks + panel class for `_dropInsertIndex`. */
  _applyDropInsertIndicator() {
    if (!this.labelsEl) return;
    for (const n of this.labelsEl.querySelectorAll('.drop-before, .drop-after')) {
      n.classList.remove('drop-before', 'drop-after');
    }
    const k = this._dropInsertIndex;
    const active = Number.isInteger(k) && k >= 0 && k <= this.rows.length;
    if (this.root) {
      this.root.classList.toggle('is-drop-insert', active);
      if (active) this.root.dataset.dropInsertIndex = String(k);
      else delete this.root.dataset.dropInsertIndex;
    }
    this.labelsEl.classList.toggle('drop-insert-empty', active && this.rows.length === 0);
    if (!active) return;
    const rowEls = Array.from(this.labelsEl.querySelectorAll('.wave-row'));
    if (!rowEls.length) return;
    if (k >= rowEls.length) rowEls[rowEls.length - 1].classList.add('drop-after');
    else rowEls[k].classList.add('drop-before');
  }

  /** v0.5: scroll a row (label + canvas share #wave-scroll) into view if needed. */
  scrollRowIntoView(id) {
    const rowEl = this.labelsEl.querySelector(`.wave-row[data-id="${cssEscape(id)}"]`);
    if (rowEl && typeof rowEl.scrollIntoView === 'function') {
      try { rowEl.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch { /* ignore */ }
    }
  }

  _computeDropTarget(clientY) {
    const rows = Array.from(this.labelsEl.querySelectorAll('.wave-row'));
    let target = null;
    for (const rowEl of rows) {
      const rect = rowEl.getBoundingClientRect();
      if (clientY < rect.top + rect.height / 2) {
        target = { id: rowEl.dataset.id, after: false, el: rowEl };
        break;
      }
      target = { id: rowEl.dataset.id, after: true, el: rowEl };
    }
    const prev = this._dropTarget;
    if (prev && prev.el === (target && target.el) && prev.after === (target && target.after)) return;
    this._clearDropIndicator();
    this._dropTarget = target;
    if (target && target.el) target.el.classList.add(target.after ? 'drop-after' : 'drop-before');
  }

  _clearDropIndicator() {
    this._dropTarget = null;
    const hadInsert = this._dropInsertIndex != null;
    this._dropInsertIndex = null;
    this._dropInsertY = null;
    for (const n of this.labelsEl.querySelectorAll('.drop-before, .drop-after')) {
      n.classList.remove('drop-before', 'drop-after');
    }
    if (this.root) {
      this.root.classList.remove('is-drop-insert');
      delete this.root.dataset.dropInsertIndex;
    }
    if (this.labelsEl) this.labelsEl.classList.remove('drop-insert-empty');
    if (hadInsert) this.scheduleDraw();
  }

  /* ------------------------------ hover tip ----------------------------- */

  _ensureTip() {
    if (this._tip) return;
    const tip = document.createElement('div');
    tip.className = 'wave-tip';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    const t1 = document.createElement('div');
    t1.className = 'tip-time';
    const t2 = document.createElement('div');
    t2.className = 'tip-sub';
    const t3 = document.createElement('div');
    t3.className = 'tip-row';
    tip.append(t1, t2, t3);
    document.body.appendChild(tip);
    this._tip = tip;
    this._tipParts = { time: t1, sub: t2, row: t3 };
  }

  _showTipForHover() {
    if (!this.hover || !this._lastClient) { this._hideTip(); return; }
  }

  _hideTip() {
    if (this._tip) this._tip.hidden = true;
  }

  _updateTip() {
    const tip = this._tip;
    if (!tip) return;
    const h = this.hover;
    if (!h || this._pan || !this._lastClient || this._dropRowActive) {
      tip.hidden = true;
      return;
    }
    const ts = this.wave.timescale;
    const tick = this.clampTick(h.tick);
    const parts = this._tipParts;
    parts.time.textContent = `${fmtTime(tick, ts)}`;
    let rowText = '';
    if (h.rowId) {
      const row = this.rowById(h.rowId);
      if (row) {
        const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
        parts.sub.textContent = `tick ${tick}${off ? ` · 偏移 ${this.fmtOffset(off)}` : ''}`;
        if (row.series && !row.loading && !row.error) {
          // v0.5: the waveform was shifted by the row offset → read original time tick - off
          const raw = this._rowValueAt(row, tick - off);
          const f = formatValue(raw, row.sig.width, this.effectiveRadix(row));
          rowText = `${row.sig.name} = ${f.text}${f.unknown ? '  (x/z)' : ''}`;
        } else {
          rowText = row.sig.name;
        }
      }
    }
    parts.row.textContent = rowText;
    parts.row.hidden = !rowText;
    tip.classList.toggle('is-unknown', /\(x\/z\)/.test(rowText));
    tip.hidden = false;
    const pad = 10;
    const tw = tip.offsetWidth || 120;
    const th = tip.offsetHeight || 40;
    let left = this._lastClient.x + 16;
    let top = this._lastClient.y + 18;
    if (left + tw > window.innerWidth - pad) left = this._lastClient.x - tw - 14;
    if (top + th > window.innerHeight - pad) top = this._lastClient.y - th - 12;
    tip.style.left = `${Math.max(pad, Math.round(left))}px`;
    tip.style.top = `${Math.max(pad, Math.round(top))}px`;
  }

  /* ------------------------------ persistence --------------------------- */

  /* ------------------------- v0.5 offset modal --------------------------- */

  /** Parse an offset input ("100", "-1ns", "0.5us", "2 ms", "−50 ns") → integer ticks | null. */
  parseOffsetInput(text) {
    let raw = String(text == null ? '' : text).trim();
    raw = raw.replace(/[−–—]/g, '-').replace(/＋/g, '+').replace(/[μµ]/g, 'u');
    if (!raw) return null;
    const m = /^([+-]?)\s*(\d+(?:\.\d+)?|\.\d+)\s*([a-zA-Z]+)?$/.exec(raw);
    if (!m) return null;
    let unit = (m[3] || '').toLowerCase();
    if (!unit) unit = displayUnitName(this.wave.timescale);
    if (!['ps', 'ns', 'us', 'ms', 's'].includes(unit)) return null;
    const num = Number(m[2]);
    if (!Number.isFinite(num)) return null;
    const signed = (m[1] === '-' ? -1 : 1) * num;
    const ticks = displayToTicks(signed, unit, this.wave.timescale);
    if (ticks == null || !Number.isFinite(ticks)) return null;
    return ticks;
  }

  _offsetError(msg) {
    const n = document.getElementById('offset-error');
    if (!n) return;
    n.textContent = msg || '';
    n.hidden = !msg;
  }

  _bindOffsetModal() {
    if (this._offsetBound) return;
    const modal = document.getElementById('offset-modal');
    if (!modal) return;
    this._offsetBound = true;
    const close = () => this.closeOffsetModal();
    const apply = () => this._applyOffsetModal();
    const clearAndClose = () => {
      const id = this._offsetRowId;
      this.closeOffsetModal();
      if (!id) return;
      const row = this.rowById(id);
      if (!row) return;
      const cur = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
      if (cur !== 0) this.setRowOffset(id, 0);
      else this.toast(`${row.sig.path} 当前无偏移`, 'info', { timeout: 1500, key: 'row-offset' });
    };
    const on = (id, fn) => { const n = document.getElementById(id); if (n) n.addEventListener('click', fn); };
    on('offset-apply', apply);
    on('offset-clear', clearAndClose);
    on('offset-cancel', close);
    on('offset-close', close);
    modal.addEventListener('pointerdown', (ev) => { if (ev.target === modal) close(); });
    modal.addEventListener('keydown', (ev) => {
      ev.stopPropagation();
      if (ev.key === 'Enter') { ev.preventDefault(); apply(); }
      else if (ev.key === 'Escape') { ev.preventDefault(); close(); }
    });
    modal.addEventListener('input', () => this._offsetError(''));
  }

  /** Open the "时间偏移 — <signal>" modal for one row, prefilled with its current offset. */
  openOffsetModal(id) {
    const row = this.rowById(id);
    if (!row) return false;
    this._bindOffsetModal();
    const modal = document.getElementById('offset-modal');
    if (!modal) return false;
    this._offsetRowId = id;
    const ts = this.wave.timescale;
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    const title = document.getElementById('offset-title');
    if (title) title.textContent = `时间偏移 — ${row.sig.path}`;
    const cur = document.getElementById('offset-current');
    if (cur) cur.textContent = off
      ? `当前偏移：${this.fmtOffset(off)}（${off > 0 ? '右移' : '左移'}，${off} ticks；仅显示）`
      : '当前偏移：无偏移（0）';
    const unitEl = document.getElementById('offset-unit');
    if (unitEl) unitEl.textContent = displayUnitName(ts);
    const input = document.getElementById('offset-input');
    if (input) input.value = off ? `${off > 0 ? '+' : ''}${fmtTime(off, ts, { withUnit: false })}` : '0';
    this._offsetError('');
    modal.hidden = false;
    requestAnimationFrame(() => modal.classList.add('is-open'));
    setTimeout(() => { try { if (input) { input.focus(); input.select(); } } catch { /* ignore */ } }, 30);
    return true;
  }

  closeOffsetModal() {
    const modal = document.getElementById('offset-modal');
    if (modal) {
      modal.classList.remove('is-open');
      modal.hidden = true;
    }
    this._offsetRowId = null;
    this._offsetError('');
  }

  _applyOffsetModal() {
    const id = this._offsetRowId;
    const row = id ? this.rowById(id) : null;
    if (!row) { this.closeOffsetModal(); return; }
    const input = document.getElementById('offset-input');
    const text = input ? input.value : '';
    const ticks = this.parseOffsetInput(text);
    if (ticks == null) {
      const msg = `无效的偏移量 “${String(text).trim() || '（空）'}”：请输入数字，可带 ps / ns / us / ms / s 单位（如 100ns、-1ns、0.5us、2 ms）`;
      this._offsetError(msg);
      this.toast(msg, 'error', { timeout: 3200, key: 'row-offset' });
      try { if (input) input.focus(); } catch { /* ignore */ }
      return;
    }
    const cur = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    this.closeOffsetModal();
    if (ticks !== cur) this.setRowOffset(id, ticks);
    else this.toast(`${row.sig.path} 偏移仍为 ${this.fmtOffset(ticks)}`, 'info', { timeout: 1500, key: 'row-offset' });
  }

  /* ========================================================================
   * v0.7 — logic-expression derived rows
   * ====================================================================== */

  _bumpExprSeq(id) {
    const m = /^expr:(\d+)$/.exec(String(id || ''));
    if (m) this._exprSeq = Math.max(this._exprSeq, Number(m[1]));
  }

  _nextExprId() {
    let id;
    do { this._exprSeq += 1; id = `expr:${this._exprSeq}`; } while (this.rowById(id));
    return id;
  }

  /** Rebuild a derived row object from a persisted `{id, color, expr}` item. */
  _makeDerivedRow(savedId, item) {
    const expr = (item && item.expr) || {};
    const text = String(expr.text == null ? '' : expr.text).trim();
    if (!text) return null;
    const inputs = Array.isArray(expr.inputs)
      ? expr.inputs.filter((i) => i && i.id && i.alias).map((i) => ({ id: String(i.id), alias: String(i.alias), path: i.path ? String(i.path) : '' }))
      : [];
    if (!inputs.length) return null;
    let width = Math.round(Number(expr.width) || 0);
    if (!(width >= 1)) {
      try {
        const widths = new Map();
        for (const inp of inputs) {
          const r = this.rowById(inp.id);
          widths.set(inp.alias, r ? (r.sig.width || 1) : 1);
        }
        width = parseLogicExpression(text, widths).width;
      } catch { width = 1; }
    }
    width = Math.max(1, Math.min(4096, width));
    let id = savedId && /^expr:/.test(String(savedId)) ? String(savedId) : '';
    if (!id || this.rowById(id)) id = this._nextExprId();
    this._bumpExprSeq(id);
    const name = `ƒ ${logicShortText(text)}`;
    const sig = { id, path: id, name, width, msb: width - 1, lsb: 0, scope: 'expr', direction: 'derived', type: 'derived', src: null };
    return {
      id, sig, color: item.color || this.pickColor(), hidden: !!item.hidden,
      radix: item.radix && RADIX_LABEL[item.radix] ? item.radix : null,
      analog: !!item.analog && width > 1,
      analogMode: ANALOG_MODES.includes(item.analogMode) ? item.analogMode : 'line',
      analogH: ANALOG_HEIGHTS.includes(Number(item.analogH)) ? Number(item.analogH) : null,
      offset: Number.isFinite(Number(item.offset)) ? Math.round(Number(item.offset)) : 0,
      series: null, loading: false, error: null, errorCode: '',
      expr: { text, inputs, width },
    };
  }

  /** Add a new derived row (formula + input bindings) and compute its series. */
  addDerivedRow({ text, inputs, width }) {
    const t = String(text == null ? '' : text).trim();
    if (!t || !Array.isArray(inputs) || !inputs.length) return null;
    const w = Math.max(1, Math.round(Number(width) || 1));
    const id = this._nextExprId();
    const name = `ƒ ${logicShortText(t)}`;
    const sig = { id, path: id, name, width: w, msb: w - 1, lsb: 0, scope: 'expr', direction: 'derived', type: 'derived', src: null };
    const row = {
      id, sig, color: this.pickColor(), hidden: false, radix: null,
      analog: false, analogMode: 'line', analogH: null, offset: 0,
      series: null, loading: false, error: null, errorCode: '',
      expr: { text: t, inputs: inputs.map((i) => ({ id: i.id, alias: i.alias, path: i.path || '' })), width: w },
    };
    this.rows.push(row);
    this._afterRowsChanged('add-derived');
    this.scrollRowIntoView(id);
    this.toast(`已添加派生波形：${name}  [${w} bit]`, 'success', { timeout: 2400, key: 'add-derived' });
    return row;
  }

  /**
   * Compute one derived row's full-range series from its input rows.
   * @returns {{pending:true}|{error:string}|{series:Array<[number,string]>}}
   */
  _computeDerivedRow(row) {
    const inputs = (row.expr && row.expr.inputs) || [];
    const byAlias = new Map();
    const seriesList = [];
    for (const inp of inputs) {
      const r = this.rowById(inp.id);
      if (!r || r === row || r.expr) return { error: `输入信号已移除：${inp.alias}（${inp.path || inp.id}）` };
      if (r.error) {
        const why = r.error === 'too_many_changes' ? '变化过多' : String(r.error).slice(0, 40);
        return { error: `输入信号不可用：${inp.alias}（${why}）` };
      }
      if (!r.series) return { pending: true };
      byAlias.set(inp.alias, r);
    }
    let parsed;
    try {
      // v0.7: pass the live input widths so ~x / x & y use the real bit widths
      const widths = new Map();
      for (const inp of inputs) widths.set(inp.alias, this.rowById(inp.id).sig.width || 1);
      parsed = parseLogicExpression(row.expr.text, widths);
    } catch (e) { return { error: `公式无效：${(e && e.message) || e}` }; }
    for (const id of parsed.idents) {
      if (!byAlias.has(id)) return { error: `未知信号 "${id}"` };
    }
    const width = Math.max(1, row.expr.width || parsed.width);
    for (const inp of inputs) seriesList.push(byAlias.get(inp.alias).series);
    // v0.12: in windowed mode derived rows are computed for the loaded window only
    const start = (this.windowed && this._winLast) ? this._winLast.t0 : this.wave.start;
    const end = (this.windowed && this._winLast) ? this._winLast.t1 : this.wave.end;
    // union of every input's change ticks inside [start, end], plus the range start
    const tickSet = new Set([start]);
    for (const s of seriesList) {
      for (const p of s) {
        if (p && p[0] >= start && p[0] <= end) tickSet.add(p[0]);
      }
    }
    const ticks = Array.from(tickSet).sort((a, b) => a - b);
    const out = [];
    let last = null;
    const env = {};
    for (const t of ticks) {
      for (const inp of inputs) env[inp.alias] = valueAt(byAlias.get(inp.alias).series, t);
      let raw;
      try { raw = evaluateLogic(parsed.ast, env, width); } catch (e) { return { error: `求值失败：${(e && e.message) || e}` }; }
      raw = String(raw).padStart(width, '0').slice(-width);
      if (last === null || raw !== last) { out.push([t, raw]); last = raw; }
    }
    if (!out.length) out.push([start, '0'.repeat(width)]);
    return { series: out };
  }

  /**
   * Recompute every derived row from the current rows / series. Rows whose
   * inputs are still loading become `loading`; missing inputs become `error`.
   */
  _recomputeDerivedRows({ quiet = false } = {}) {
    let changed = false;
    for (const row of this.rows) {
      if (!row.expr) continue;
      const res = this._computeDerivedRow(row);
      if (res.pending) {
        if (!row.loading || row.series !== null || row.error) {
          row.loading = true; row.series = null; row.error = null; row.errorCode = '';
          changed = true;
        }
      } else if (res.error) {
        if (row.error !== res.error || row.series !== null || row.loading) {
          row.error = res.error; row.errorCode = 'derived'; row.series = null; row.loading = false;
          changed = true;
        }
      } else if (row.series !== res.series || row.error || row.loading) {
        row.series = res.series; row.error = null; row.errorCode = ''; row.loading = false;
        changed = true;
      }
    }
    if (changed && !quiet) { this.updateValues(); this.scheduleDraw(); }
    return changed;
  }

  /* ------------------------- v0.7 logic dialog --------------------------- */

  _logicError(msg) {
    const n = document.getElementById('logic-error');
    if (!n) return;
    n.textContent = msg || '';
    n.hidden = !msg;
  }

  _bindLogicModal() {
    if (this._logicBound) return;
    const modal = document.getElementById('logic-modal');
    if (!modal) return;
    this._logicBound = true;
    const on = (id, fn) => { const n = document.getElementById(id); if (n) n.addEventListener('click', fn); };
    on('logic-apply', () => this._applyLogicDialog());
    on('logic-cancel', () => this.closeLogicDialog());
    on('logic-close', () => this.closeLogicDialog());
    modal.addEventListener('pointerdown', (ev) => { if (ev.target === modal) this.closeLogicDialog(); });
    modal.addEventListener('keydown', (ev) => {
      ev.stopPropagation();
      if (ev.key === 'Escape') { ev.preventDefault(); this.closeLogicDialog(); return; }
      if (ev.key === 'Enter') {
        const t = ev.target;
        // let Enter/Space activate operator buttons, checkboxes and the other buttons natively
        if (t && t.closest && (t.closest('button') || (t.tagName === 'INPUT' && t.type === 'checkbox'))) return;
        ev.preventDefault();
        this._applyLogicDialog();
      }
    });
    const input = document.getElementById('logic-expr');
    if (input) input.addEventListener('input', () => this._validateLogicInput());
    const ops = document.getElementById('logic-ops');
    if (ops) {
      ops.addEventListener('click', (ev) => {
        const b = ev.target.closest('button[data-op]');
        if (!b) return;
        ev.preventDefault();
        this._insertLogicOp(b.dataset.op);
      });
    }
    const list = document.getElementById('logic-signals');
    if (list) {
      list.addEventListener('change', (ev) => {
        const cb = ev.target.closest('input.logic-sig-check');
        if (!cb) return;
        const id = cb.dataset.id;
        const c = this._logicCandidates.find((x) => x.id === id);
        if (c) c.checked = !!cb.checked;
        this._renderLogicSignals();
        const again = Array.from(document.querySelectorAll('#logic-signals input.logic-sig-check')).find((n) => n.dataset.id === id) || null;
        if (again) { try { again.focus(); } catch { /* ignore */ } }
        this._validateLogicInput();
      });
    }
  }

  /**
   * Assign formula aliases to the currently checked input rows. Default alias
   * is the signal name; same-named inputs are disambiguated with the parent
   * path segment(s): tb.dut.q → dut_q, tb.u_small.q → u_small_q.
   */
  _assignLogicAliases(list) {
    const sanitize = (s) => {
      // v0.8: bit rows (`q[7]` → `q_7`) and array elements (`mem[0][0]` →
      // mem_0_0) must yield valid formula identifiers; collapse runs of
      // separators and trim them so `ƒ q & en[7]` → `q_en_7` (not `__q___en_7_`).
      let n = String(s == null ? '' : s).replace(/[^A-Za-z0-9_]+/g, '_').replace(/_+/g, '_').replace(/^_+|_+$/g, '');
      if (!/^[A-Za-z_]/.test(n)) n = '_' + n;
      return n || 'sig';
    };
    const baseOf = (c) => sanitize(c.sig.name);
    const counts = new Map();
    for (const c of list) counts.set(baseOf(c), (counts.get(baseOf(c)) || 0) + 1);
    const used = new Set();
    const out = new Map();
    const taken = (a) => used.has(a) || a === 'x' || a === 'z';
    for (const c of list) {
      const b = baseOf(c);
      let alias = '';
      if (counts.get(b) === 1 && !taken(b)) alias = b;
      if (!alias) {
        const segs = String(c.sig.path || '').split('.').slice(0, -1).map(sanitize).filter(Boolean);
        for (let k = segs.length - 1; k >= 0; k--) {
          const cand = `${segs[k]}_${b}`;
          if (!taken(cand)) { alias = cand; break; }
        }
        if (!alias) {
          let n = 2;
          alias = `${b}_${n}`;
          while (taken(alias)) { n += 1; alias = `${b}_${n}`; }
        }
      }
      used.add(alias);
      out.set(c.id, alias);
    }
    return out;
  }

  _renderLogicSignals() {
    const list = document.getElementById('logic-signals');
    const empty = document.getElementById('logic-empty');
    const aliases = this._assignLogicAliases(this._logicCandidates.filter((c) => c.checked));
    this._logicAliasMap = aliases;
    if (list) {
      clear(list);
      list.hidden = !this._logicCandidates.length;
      for (const c of this._logicCandidates) {
        const alias = aliases.get(c.id) || '';
        const showAlias = c.checked && alias && alias !== c.sig.name;
        list.appendChild(el('label', { class: `logic-sig${c.checked ? ' is-checked' : ''}`, dataset: { id: c.id, path: c.sig.path, alias: c.checked ? alias : '' }, title: c.sig.path },
          el('input', { class: 'logic-sig-check', type: 'checkbox', checked: c.checked, dataset: { id: c.id, path: c.sig.path }, attrs: { 'aria-label': `选择信号 ${c.sig.name}（${c.sig.path}）` } }),
          el('span', { class: 'logic-sig-dot', style: { background: c.color } }),
          el('span', { class: 'logic-sig-main' },
            el('span', { class: 'logic-sig-name', text: c.sig.name }),
            el('span', { class: 'logic-sig-path', text: `(${c.sig.path})` }),
          ),
          el('span', { class: 'logic-sig-width', text: `${c.sig.width} bit` }),
          showAlias ? el('span', { class: 'logic-sig-alias', text: `= ${alias}`, title: `同名信号去重别名：${alias} → ${c.sig.path}` }) : null,
        ));
      }
    }
    if (empty) empty.hidden = !!this._logicCandidates.length;
    this._renderLogicAliases();
  }

  _renderLogicAliases() {
    const host = document.getElementById('logic-aliases');
    if (!host) return;
    clear(host);
    const checked = this._logicCandidates.filter((c) => c.checked);
    const aliases = this._logicAliasMap || new Map();
    if (!checked.length) { host.appendChild(el('span', { class: 'logic-alias-none', text: '（尚未勾选信号）' })); return; }
    host.appendChild(el('span', { class: 'logic-alias-lead', text: '可用信号：' }));
    for (const c of checked) {
      const alias = aliases.get(c.id) || c.sig.name;
      host.appendChild(el('span', { class: 'logic-alias', title: `${alias} → ${c.sig.path}` },
        el('code', { class: 'logic-alias-name', text: alias }),
        el('span', { class: 'logic-alias-path', text: `（${c.sig.path}）` }),
      ));
    }
  }

  _validateLogicInput() {
    const input = document.getElementById('logic-expr');
    const text = input ? input.value : '';
    const errEl = document.getElementById('logic-error');
    const prev = document.getElementById('logic-preview');
    const apply = document.getElementById('logic-apply');
    const checked = this._logicCandidates.filter((c) => c.checked);
    const aliases = this._logicAliasMap || new Map();
    const fail = (msg) => {
      this._logicValid = null;
      if (errEl) { errEl.textContent = msg; errEl.hidden = !msg; }
      if (prev) { prev.classList.remove('is-ok'); prev.textContent = '输入公式后实时预览结果位宽'; }
      if (apply) apply.disabled = true;
    };
    if (!this._logicCandidates.length) {
      this._logicValid = null;
      if (errEl) { errEl.textContent = ''; errEl.hidden = true; }
      if (prev) { prev.classList.remove('is-ok'); prev.textContent = '请先把信号加入波形'; }
      if (apply) apply.disabled = true;
      return;
    }
    if (!checked.length) { fail('请先勾选至少一个输入信号'); return; }
    if (!text.trim()) { fail(''); return; }
    let parsed;
    try {
      // v0.7: alias → real signal width (needed for ~x and bitwise result widths)
      const widths = new Map();
      for (const c of checked) widths.set(aliases.get(c.id), c.sig.width || 1);
      parsed = parseLogicExpression(text, widths);
    } catch (e) { fail((e && e.message) || String(e)); return; }
    const known = new Set(checked.map((c) => aliases.get(c.id)));
    for (const id of parsed.idents) {
      if (!known.has(id)) { fail(`未知信号 "${id}"`); return; }
    }
    // live example: evaluate at the current cursor when all inputs are loaded
    let sample = '';
    try {
      const env = {};
      let ready = true;
      for (const c of checked) {
        const r = this.rowById(c.id);
        if (!r || !r.series) { ready = false; break; }
        env[aliases.get(c.id)] = this._rowValueAt(r, this.cursor);
      }
      if (ready) {
        const raw = evaluateLogic(parsed.ast, env, parsed.width);
        const f = formatCursorValue(raw, parsed.width, 'hex');
        sample = ` · 游标处示例：${f.text}`;
      }
    } catch { /* the example is optional */ }
    this._logicValid = {
      ok: true, parsed, text: text.trim(),
      inputs: checked.map((c) => ({ id: c.id, alias: aliases.get(c.id), path: c.sig.path })),
    };
    if (errEl) { errEl.textContent = ''; errEl.hidden = true; }
    if (prev) { prev.classList.add('is-ok'); prev.textContent = `结果位宽：${parsed.width} bit${sample}`; }
    if (apply) apply.disabled = false;
  }

  _insertLogicOp(op) {
    const input = document.getElementById('logic-expr');
    if (!input) return;
    const v = input.value || '';
    const s = typeof input.selectionStart === 'number' ? input.selectionStart : v.length;
    const e = typeof input.selectionEnd === 'number' ? input.selectionEnd : s;
    const ins = String(op == null ? '' : op);
    input.value = v.slice(0, s) + ins + v.slice(e);
    const pos = s + ins.length;
    try { input.focus(); input.setSelectionRange(pos, pos); } catch { /* ignore */ }
    this._validateLogicInput();
  }

  /**
   * Open the "信号逻辑运算" dialog.
   * v0.11: `preset` may be an array of row ids (multi-select row menu), a single
   * row id, or null. With null the current selection (`selectedIds` / `selectedId`)
   * is pre-checked. Only non-derived rows in the dialog can be checked.
   */
  openLogicDialog(preset = null) {
    this._bindLogicModal();
    const modal = document.getElementById('logic-modal');
    if (!modal) return false;
    this._logicCandidates = this.rows.filter((r) => !r.expr).map((r) => ({ id: r.id, sig: r.sig, color: r.color, checked: false }));
    const valid = (x) => this._logicCandidates.some((c) => c.id === x);
    let presets = [];
    if (Array.isArray(preset)) {
      // multi-select row menu: every selected non-derived row is pre-checked
      presets = preset.filter(valid);
    } else if (preset != null && preset !== '') {
      if (valid(preset)) presets = [preset];
      else if (this.selectedId && valid(this.selectedId)) presets = [this.selectedId]; // old fallback
    } else {
      // no explicit preset → prefer every selected row (multi-select), else the primary
      const sel = this.selectedIds && this.selectedIds.size
        ? Array.from(this.selectedIds)
        : (this.selectedId ? [this.selectedId] : []);
      presets = sel.filter(valid);
    }
    for (const id of new Set(presets)) {
      const c = this._logicCandidates.find((x) => x.id === id);
      if (c) c.checked = true;
    }
    const input = document.getElementById('logic-expr');
    if (input) input.value = '';
    this._logicAliasMap = new Map();
    this._renderLogicSignals();
    this._validateLogicInput();
    modal.hidden = false;
    requestAnimationFrame(() => modal.classList.add('is-open'));
    setTimeout(() => { try { if (input) input.focus(); } catch { /* ignore */ } }, 30);
    return true;
  }

  closeLogicDialog() {
    const modal = document.getElementById('logic-modal');
    if (modal) { modal.classList.remove('is-open'); modal.hidden = true; }
    this._logicError('');
    this._logicValid = null;
  }

  _applyLogicDialog() {
    const input = document.getElementById('logic-expr');
    // Always re-validate from the live input value so stale state can never submit.
    if (input) this._validateLogicInput();
    const v = this._logicValid;
    if (!v || !v.ok) return false;
    const { text, inputs, parsed } = v;
    this.closeLogicDialog();
    const row = this.addDerivedRow({ text, inputs, width: parsed.width });
    return !!row;
  }

  /* ------------------------- v0.7 value search --------------------------- */

  _searchError(msg) {
    const n = document.getElementById('search-error');
    if (!n) return;
    n.textContent = msg || '';
    n.hidden = !msg;
  }

  _bindSearchModal() {
    if (this._searchBound) return;
    const modal = document.getElementById('search-modal');
    if (!modal) return;
    this._searchBound = true;
    const on = (id, fn) => { const n = document.getElementById(id); if (n) n.addEventListener('click', fn); };
    on('search-close', () => this.closeSearchModal());
    on('search-prev', () => this._searchStep(-1));
    on('search-next', () => this._searchStep(1));
    modal.addEventListener('pointerdown', (ev) => { if (ev.target === modal) this.closeSearchModal(); });
    modal.addEventListener('keydown', (ev) => {
      ev.stopPropagation();
      if (ev.key === 'Escape') { ev.preventDefault(); this.closeSearchModal(); return; }
      if (ev.key === 'Enter') {
        ev.preventDefault();
        this._searchStep(ev.shiftKey ? -1 : 1);
      }
    });
    const input = document.getElementById('search-value');
    if (input) {
      input.addEventListener('input', () => {
        this._searchError('');
        if (this._searchTimer) clearTimeout(this._searchTimer);
        this._searchTimer = setTimeout(() => { this._searchTimer = 0; this._runSearch(); }, 150);
      });
    }
    const results = document.getElementById('search-results');
    if (results) {
      results.addEventListener('click', (ev) => {
        const item = ev.target.closest('.search-result');
        if (!item) return;
        this._searchJumpTo(Number(item.dataset.index));
      });
    }
    // v0.11: pagination controls are injected next to #search-results so
    // index.html does not need to change. All matches stay in the model; the
    // list shows 20 per page and prev/next jump across pages automatically.
    if (!document.getElementById('search-pager')) {
      const pager = el('div', { class: 'search-pager', id: 'search-pager', attrs: { role: 'group', 'aria-label': '搜索结果分页' }, hidden: true },
        el('button', { class: 'btn btn-sm', id: 'search-page-prev', type: 'button', text: '‹ 上一页', title: '上一页（只翻页，不移动游标）' }),
        el('span', { class: 'search-page-info', id: 'search-page-info', role: 'status', text: '第 1 / 1 页' }),
        el('button', { class: 'btn btn-sm', id: 'search-page-next', type: 'button', text: '下一页 ›', title: '下一页（只翻页，不移动游标）' }),
        el('span', { class: 'search-page-size', id: 'search-page-size', text: `每页 ${SEARCH_PAGE_SIZE} 处` }),
      );
      const anchor = results || document.getElementById('search-error');
      const parent = anchor && anchor.parentNode ? anchor.parentNode : modal;
      if (parent && parent.insertBefore) parent.insertBefore(pager, anchor && anchor.nextSibling ? anchor.nextSibling : null);
      else if (parent && parent.appendChild) parent.appendChild(pager);
    }
    on('search-page-prev', () => this._searchPage(-1));
    on('search-page-next', () => this._searchPage(1));
  }

  /** Prefill text for the search input at the current cursor, in the row's radix. */
  _prefillSearchValue(row) {
    if (!row || !row.series) return '';
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    const raw = this._rowValueAt(row, this.cursor - off);
    if (raw == null) return '';
    const width = row.sig.width || 1;
    const bits = String(raw).padStart(width, '0').slice(-width).toLowerCase();
    if (/[xz]/.test(bits)) return 'x';
    const radix = this.effectiveRadix(row);
    if (radix === 'ascii') {
      const padLen = Math.ceil(width / 8) * 8;
      const padded = bits.padStart(padLen, '0');
      const codes = [];
      for (let i = 0; i < padded.length; i += 8) codes.push(parseInt(padded.slice(i, i + 8), 2));
      if (codes.length && codes.every((c) => c >= 0x20 && c <= 0x7e)) return `'${codes.map((c) => String.fromCharCode(c)).join('')}'`;
      return formatCursorValue(bits, width, 'hex').text;
    }
    return formatCursorValue(bits, width, radix).text;
  }

  /** Open the "在 <信号> 中搜索数值" modal for one row. */
  openSearchModal(id) {
    const row = this.rowById(id);
    if (!row) return false;
    this._bindSearchModal();
    const modal = document.getElementById('search-modal');
    if (!modal) return false;
    if (this._searchTimer) { clearTimeout(this._searchTimer); this._searchTimer = 0; }
    this._searchRowId = id;
    this._search = null;
    this._searchMarks = null;
    const title = document.getElementById('search-title');
    if (title) title.textContent = `在 ${row.sig.name} 中搜索数值`;
    const sub = document.getElementById('search-sub');
    if (sub) sub.textContent = `${row.sig.path} · ${row.sig.width} bit · 当前进制 ${RADIX_LABEL[this.effectiveRadix(row)]}`;
    const input = document.getElementById('search-value');
    if (input) input.value = this._prefillSearchValue(row);
    this._searchError('');
    this._renderSearchResults();
    this._updateSearchCount();
    modal.hidden = false;
    requestAnimationFrame(() => modal.classList.add('is-open'));
    setTimeout(() => { try { if (input) { input.focus(); input.select(); } } catch { /* ignore */ } }, 30);
    this._runSearch();
    this.scheduleDraw();
    return true;
  }

  closeSearchModal() {
    const modal = document.getElementById('search-modal');
    if (modal) { modal.classList.remove('is-open'); modal.hidden = true; }
    if (this._searchTimer) { clearTimeout(this._searchTimer); this._searchTimer = 0; }
    this._searchReq++;
    this._searchRowId = null;
    this._search = null;
    this._searchMarks = null;
    this._searchError('');
    this._updateSearchPager();
    this.scheduleDraw();
  }

  _runSearch() {
    if (!this._searchRowId) return;
    const row = this.rowById(this._searchRowId);
    if (!row) { this.closeSearchModal(); return; }
    const reqToken = ++this._searchReq;
    const input = document.getElementById('search-value');
    const text = input ? input.value : '';
    const radix = this.effectiveRadix(row);
    const width = row.sig.width || 1;
    const spec = parseSearchValue(text, width, radix);
    if (!spec.ok) {
      this._search = null;
      this._searchMarks = null;
      this._searchError(spec.error);
      this._renderSearchResults();
      this._updateSearchCount();
      this.scheduleDraw();
      return;
    }
    this._searchError('');
    if (!row.series || row.loading) {
      this._search = null;
      this._searchMarks = null;
      this._searchError(row.error ? `信号数据不可用：${row.error}` : '信号数据尚未加载完成，请稍候再试');
      this._renderSearchResults();
      this._updateSearchCount();
      this.scheduleDraw();
      return;
    }
    const off = Number.isFinite(Number(row.offset)) ? Math.round(Number(row.offset)) : 0;
    // v0.12: for large traces the visible `row.series` is only a (possibly
    // decimated) window — the search runs on the server over the full series.
    if (this.windowed) { this._runServerSearch(row, text, radix, off, spec, reqToken); return; }
    // v0.10: no 500-match cap — every matching segment is kept so prev/next and
    // the canvas marks cover the whole series. v0.11: the result LIST paginates
    // (SEARCH_PAGE_SIZE per page) instead of rendering a 2000-row window.
    const res = searchSeries(row.series, spec, width, off, 0);
    const pageSize = SEARCH_PAGE_SIZE;
    const prevS = this._search;
    const sameQuery = !!(prevS && prevS.rowId === row.id && prevS.text === text && prevS.radix === radix);
    const prev = sameQuery ? prevS.index : -1;
    const index = res.matches.length && prev >= 0 && prev < res.matches.length ? prev : -1;
    const pages = Math.max(1, Math.ceil(res.matches.length / pageSize));
    // a changed query starts on page 1; an unchanged one keeps its page (and
    // always shows the page that contains the current match, if any).
    let page = sameQuery && Number.isFinite(Number(prevS.page)) ? Math.round(Number(prevS.page)) : 0;
    page = clamp(page, 0, pages - 1);
    if (index >= 0) page = Math.floor(index / pageSize);
    this._search = {
      rowId: row.id, spec, text, radix,
      matches: res.matches, total: res.total, shown: res.matches.length, index, page, pageSize,
    };
    this._searchMarks = res.matches.length
      ? { rowId: row.id, ticks: res.matches.map((m) => m.tick), index }
      : null;
    this._renderSearchResults();
    this._updateSearchCount();
    this.scheduleDraw();
  }

  /**
   * v0.12: server-side search over the full (disk-backed) series.  Returns
   * at most `max` matches; `truncated` tells the UI the list was capped.
   */
  async _runServerSearch(row, text, radix, off, spec, reqToken) {
    const maxMatches = 200000;
    let res;
    try {
      res = await this.api.waveSearch(row.id, text, radix, off, maxMatches);
    } catch (err) {
      if (reqToken !== this._searchReq) return;
      this._search = null; this._searchMarks = null;
      this._searchError((err && err.message) || '搜索失败');
      this._renderSearchResults(); this._updateSearchCount(); this.scheduleDraw();
      return;
    }
    if (reqToken !== this._searchReq) return;                 // a newer query / modal closed
    if (!this._searchRowId || this.rowById(this._searchRowId) !== row) return;
    if (res && res.valid === false) {
      this._search = null; this._searchMarks = null;
      this._searchError(res.error || '无法解析数值');
      this._renderSearchResults(); this._updateSearchCount(); this.scheduleDraw();
      return;
    }
    this._searchError('');
    const pageSize = SEARCH_PAGE_SIZE;
    const prevS = this._search;
    const sameQuery = !!(prevS && prevS.rowId === row.id && prevS.text === text && prevS.radix === radix);
    const prev = sameQuery ? prevS.index : -1;
    const matches = Array.isArray(res && res.matches) ? res.matches : [];
    const total = Number(res && res.total != null ? res.total : matches.length);
    const index = matches.length && prev >= 0 && prev < matches.length ? prev : -1;
    const pages = Math.max(1, Math.ceil(matches.length / pageSize));
    let page = sameQuery && Number.isFinite(Number(prevS.page)) ? Math.round(Number(prevS.page)) : 0;
    page = clamp(page, 0, pages - 1);
    if (index >= 0) page = Math.floor(index / pageSize);
    this._search = {
      rowId: row.id, spec, text, radix,
      matches, total, shown: matches.length, index, page, pageSize,
      server: true, truncated: !!(res && res.truncated),
    };
    this._searchMarks = matches.length
      ? { rowId: row.id, ticks: matches.map((m) => m.tick), index }
      : null;
    this._renderSearchResults();
    this._updateSearchCount();
    this.scheduleDraw();
  }

  _updateSearchCount() {
    const elc = document.getElementById('search-count');
    const prev = document.getElementById('search-prev');
    const next = document.getElementById('search-next');
    const s = this._search;
    if (!s) {
      if (elc) { elc.textContent = '—'; elc.classList.remove('is-empty'); }
      if (prev) prev.disabled = true;
      if (next) next.disabled = true;
      return;
    }
    const n = s.matches.length;
    if (prev) prev.disabled = !n;
    if (next) next.disabled = !n;
    if (elc) elc.classList.toggle('is-empty', !n);
    if (!n) { if (elc) elc.textContent = '没有找到匹配'; return; }
    let txt = `共 ${s.total} 处匹配`;
    if (s.index >= 0) txt += ` · 当前 ${s.index + 1} / ${s.total}`;
    if (s.truncated) txt += ' · 已达 200000 条上限（仅保留前 200000 处）';
    if (elc) elc.textContent = txt;
  }

  /** v0.11: reflect `_search.page` on the injected pager (hidden when there are no matches). */
  _updateSearchPager() {
    const pager = document.getElementById('search-pager');
    const info = document.getElementById('search-page-info');
    const prev = document.getElementById('search-page-prev');
    const next = document.getElementById('search-page-next');
    const size = document.getElementById('search-page-size');
    const s = this._search;
    const n = s && s.matches ? s.matches.length : 0;
    const pageSize = (s && s.pageSize) || SEARCH_PAGE_SIZE;
    const pages = Math.max(1, Math.ceil(n / pageSize));
    const page = n ? clamp(Math.round(Number(s.page) || 0), 0, pages - 1) : 0;
    if (s) s.page = page;
    if (info) info.textContent = `第 ${page + 1} / ${pages} 页`;
    if (size) size.textContent = `每页 ${pageSize} 处`;
    if (prev) prev.disabled = !n || page <= 0;
    if (next) next.disabled = !n || page >= pages - 1;
    if (pager) pager.hidden = !n;
  }

  /** v0.11: flip the result list to the previous/next page WITHOUT moving the cursor. */
  _searchPage(dir) {
    const s = this._search;
    if (!s || !s.matches || !s.matches.length) return false;
    const pageSize = s.pageSize || SEARCH_PAGE_SIZE;
    const pages = Math.max(1, Math.ceil(s.matches.length / pageSize));
    const cur = clamp(Math.round(Number(s.page) || 0), 0, pages - 1);
    const next = clamp(cur + (dir < 0 ? -1 : 1), 0, pages - 1);
    if (next === cur) { this._updateSearchPager(); return false; }
    s.page = next;
    this._renderSearchResults();
    this._updateSearchCount();
    try { const host = document.getElementById('search-results'); if (host) host.scrollTop = 0; } catch { /* ignore */ }
    return true;
  }

  _renderSearchResults() {
    const host = document.getElementById('search-results');
    if (!host) return;
    clear(host);
    const s = this._search;
    if (!s || !s.matches || !s.matches.length) { this._updateSearchPager(); return; }
    const row = this.rowById(s.rowId);
    const width = row ? row.sig.width : 1;
    const radix = row ? this.effectiveRadix(row) : 'hex';
    const ts = this.wave.timescale;
    // v0.11: ALL matches stay in the model (prev/next + canvas marks cover all of
    // them); the list builds DOM rows only for the current page (20 per page).
    const pageSize = s.pageSize || SEARCH_PAGE_SIZE;
    const pages = Math.max(1, Math.ceil(s.matches.length / pageSize));
    const page = clamp(Math.round(Number(s.page) || 0), 0, pages - 1);
    s.page = page;
    const startIdx = page * pageSize;
    const endIdx = Math.min(s.matches.length, startIdx + pageSize);
    for (let i = startIdx; i < endIdx; i++) {
      const m = s.matches[i];
      let valText;
      try { valText = formatCursorValue(m.raw, width, radix).text; } catch { valText = String(m.raw); }
      host.appendChild(el('button', {
        class: `search-result${i === s.index ? ' is-current' : ''}`, type: 'button', role: 'option',
        'aria-selected': i === s.index ? 'true' : 'false',
        dataset: { index: String(i), tick: String(m.tick) },
        title: `点击跳转到 ${fmtTime(m.tick, ts)}`,
      },
        el('span', { class: 'sr-idx', text: String(i + 1).padStart(2, '0') }),
        el('span', { class: 'sr-time', text: fmtTime(m.tick, ts) }),
        el('span', { class: 'sr-val', text: valText }),
      ));
    }
    this._updateSearchPager();
  }

  _searchStep(dir) {
    const s = this._search;
    if (!s || !s.matches || !s.matches.length) return;
    const n = s.matches.length;
    const d = dir < 0 ? -1 : 1;
    const idx = s.index < 0 ? (d > 0 ? 0 : n - 1) : (s.index + d + n) % n;
    this._searchJumpTo(idx);
  }

  /** Jump to the i-th match: centre the view when needed, set cursor A, highlight. */
  _searchJumpTo(index) {
    const s = this._search;
    if (!s || !s.matches || !s.matches.length) return false;
    const n = s.matches.length;
    const i = ((Math.round(Number(index) || 0) % n) + n) % n;
    const pageSize = s.pageSize || SEARCH_PAGE_SIZE;
    s.index = i;
    s.page = Math.floor(i / pageSize); // v0.11: jump to a match → show its page
    if (this._searchMarks) this._searchMarks.index = i;
    const tick = s.matches[i].tick;
    const full = Math.max(1, this.wave.end - this.wave.start);
    const curSpan = Math.max(1, this.view.t1 - this.view.t0);
    const inView = tick >= this.view.t0 - 1e-9 && tick <= this.view.t1 + 1e-9;
    // Keep a small current view unchanged; otherwise centre the match in a
    // window of at most 1/8 of the full range (never zoom in beyond curSpan).
    if (!(inView && curSpan <= full / 8 + 1e-9)) {
      const span = Math.max(1, Math.min(curSpan, full / 8));
      const t0 = clamp(tick - span / 2, this.wave.start, this.wave.end - span);
      this.view = { t0, t1: t0 + span };
      this._afterViewChange();
    }
    this.setCursor(tick, 'a');
    this._renderSearchResults();
    this._updateSearchCount();
    this.scrollRowIntoView(s.rowId);
    this.scheduleDraw();
    // keep the current result visible in the scrollable result list
    try {
      const cur = this.labelsEl.ownerDocument.querySelector('#search-results .search-result.is-current');
      if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
    } catch { /* ignore */ }
    return true;
  }

  exportRows() {
    return this.rows.map((r) => {
      const out = {
        id: r.id, path: r.sig.path, color: r.color, hidden: !!r.hidden, radix: r.radix || null,
        analog: !!r.analog,
        analogMode: ANALOG_MODES.includes(r.analogMode) ? r.analogMode : 'line',
        analogH: ANALOG_HEIGHTS.includes(Number(r.analogH)) ? Number(r.analogH) : null,
        offset: Number.isFinite(Number(r.offset)) ? Math.round(Number(r.offset)) : 0,
      };
      // v0.8: bit rows persist their parent binding + index; parents persist
      // bitsOpen (the saved bit rows themselves are the source of truth).
      if (r.isBit) {
        out.bitOf = r.bitOf;
        out.bitIndex = r.bitIndex;
        out.isBit = true;
        out.analog = false;
      } else if (r.bitsOpen) {
        out.bitsOpen = true;
      }
      if (r.expr) {
        // v0.7: derived row — persist the formula + input bindings, never the series
        out.expr = {
          text: r.expr.text,
          inputs: (r.expr.inputs || []).map((i) => ({ id: i.id, alias: i.alias, path: i.path || '' })),
          width: r.expr.width,
        };
      }
      return out;
    });
  }

  exportViewState() {
    return {
      rows: this.exportRows(),
      globalRadix: this.globalRadix,
      timeUnit: this.timeUnit,
      cursor: this.cursor,
      cursor2: this.cursor2,
      view: { t0: Math.round(this.view.t0 * 1000) / 1000, t1: Math.round(this.view.t1 * 1000) / 1000 },
    };
  }

  restoreViewState(state, { restoreView = true } = {}) {
    if (!state) return [];
    if (state.globalRadix && RADIX_LABEL[state.globalRadix]) {
      this.globalRadix = state.globalRadix;
      this._syncRadixButtons();
    }
    if (state.timeUnit && TIME_UNITS.includes(state.timeUnit)) {
      this.setTimeUnit(state.timeUnit);
    }
    if (restoreView && state.view && Number.isFinite(state.view.t0) && Number.isFinite(state.view.t1)) {
      const full = this.wave.end - this.wave.start;
      const span = clamp(state.view.t1 - state.view.t0, 1, full);
      let t0 = clamp(state.view.t0, this.wave.start, this.wave.end - span);
      this.view = { t0, t1: t0 + span };
    }
      // v0.29.0: opening a waveform always starts with cursor A at the wave
      // start (so the source-token hover value points at t=start by default);
      // a saved cursor position from a previous session is intentionally NOT
      // restored.  The saved view window / rows / radix still are.
      if (restoreView) { this.cursor = this.wave.start; this.cursor2 = null; }
    const res = this.restoreRows(state.rows || []);
    this.updateValues();
    this._updateStatus();
    this.scheduleDraw();
    return res.added;
  }

  destroy() {
    this._destroyed = true;
    if (this._onTheme) document.removeEventListener('wavebridge:theme', this._onTheme);
    if (this._ro) this._ro.disconnect();
    if (this._tip) this._tip.remove();
    clearTimeout(this._linkedTimer);
    clearTimeout(this._loadTimer);
    clearTimeout(this._snapTimer);
    clearTimeout(this._clickTimer);
    this._pendingActivate = null;
    if (this._raf) cancelAnimationFrame(this._raf);
  }
}

/* ==========================================================================
 * v0.7 — logic expression engine + value-search parser (pure functions)
 * ========================================================================== */

const LOGIC_OPS2 = ['&&', '||', '==', '!=', '>=', '<='];
const LOGIC_OPS1 = ['&', '|', '^', '~', '!', '>', '<'];

/** Shorten a formula for a derived-row display name (max `max` chars + …). */
export function logicShortText(text, max = 40) {
  const t = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
  return t.length > max ? t.slice(0, max - 1) + '…' : t;
}

function _digitsToBits(digits, base) {
  if (base === 'b') {
    let out = '';
    for (const ch of digits) {
      const c = ch.toLowerCase();
      if (c === '0' || c === '1' || c === 'x' || c === 'z') out += c;
      else throw new Error(`无法解析二进制数字 "${ch}"`);
    }
    return out;
  }
  if (base === 'h' || base === 'o') {
    const w = base === 'h' ? 4 : 3;
    let out = '';
    for (const ch of digits) {
      const c = ch.toLowerCase();
      if (c === 'x') { out += 'x'.repeat(w); continue; }
      if (c === 'z') { out += 'z'.repeat(w); continue; }
      const v = parseInt(c, base === 'h' ? 16 : 8);
      if (Number.isNaN(v)) throw new Error(`无法解析${base === 'h' ? '十六进制' : '八进制'}数字 "${ch}"`);
      out += v.toString(2).padStart(w, '0');
    }
    return out;
  }
  // decimal
  const c = digits.toLowerCase();
  if (/[xz]/.test(c)) {
    if (/^x+$/.test(c)) return 'x';
    if (/^z+$/.test(c)) return 'z';
    throw new Error(`十进制字面量不支持混合 x/z："${digits}"`);
  }
  let big;
  try { big = BigInt(digits); } catch { throw new Error(`无法解析十进制数字 "${digits}"`); }
  return big === 0n ? '0' : big.toString(2);
}

function _makeVerilogNum(base, digits, explicit, rawText) {
  let bits = _digitsToBits(digits, base);
  if (!bits) throw new Error(`无法解析数字字面量 "${rawText}"`);
  let width;
  if (explicit != null) {
    width = explicit;
    if (bits.length > width) bits = bits.slice(bits.length - width);
    else if (bits.length < width) {
      const pc = (bits[0] === 'x' || bits[0] === 'z') ? bits[0] : '0';
      bits = pc.repeat(width - bits.length) + bits;
    }
  } else {
    // unsized literal: minimal width (leading zeros stripped; x/z kept)
    if (/^[01]+$/.test(bits)) bits = bits.replace(/^0+(?=[01])/, '');
    width = Math.max(1, bits.length);
  }
  if (width > 4096) throw new Error(`位宽 ${width} 超出支持范围（1–4096）`);
  return { type: 'num', bits, width, sized: explicit != null, text: rawText, value: /[xz]/.test(bits) ? null : BigInt('0b' + bits) };
}

function _makeDecimalNode(big) {
  const bits = big === 0n ? '0' : big.toString(2);
  if (bits.length > 4096) throw new Error('数字过大（超过 4096 bit）');
  return { type: 'num', bits, width: Math.max(1, bits.length), sized: false, value: big };
}

function _makeRadixNum(prefix, digits) {
  const cleaned = String(digits).replace(/_/g, '');
  let big;
  try { big = BigInt(prefix + cleaned); } catch { throw new Error(`无法解析数字字面量 "${prefix}${digits}"`); }
  return _makeDecimalNode(big);
}

/**
 * Tokenize a logic expression. Number forms: Verilog sized literals
 * (8'hFF, 4'b1010, 8'd31, 8'o17, 8'hx), 0x…/0b…/0o… and decimal integers.
 */
export function tokenizeLogic(text) {
  const src = String(text == null ? '' : text);
  const toks = [];
  const n = src.length;
  let i = 0;
  while (i < n) {
    const ch = src[i];
    if (/\s/.test(ch)) { i += 1; continue; }
    if (ch === "'" || /[0-9]/.test(ch)) {
      const rest = src.slice(i);
      let m;
      if ((m = /^(\d[\d_]*)?'[sS]?([bBoOdDhH])([0-9a-fA-FxXzZ_]+)/.exec(rest))) {
        const explicit = m[1] ? parseInt(m[1].replace(/_/g, ''), 10) : null;
        if (explicit != null && !(explicit >= 1 && explicit <= 4096)) throw new Error(`位宽 ${explicit} 超出支持范围（1–4096）`);
        toks.push({ t: 'num', pos: i, raw: m[0], node: _makeVerilogNum(m[2].toLowerCase(), m[3].replace(/_/g, ''), explicit, m[0]) });
        i += m[0].length;
        continue;
      }
      if ((m = /^0[xX][0-9a-fA-F_]+/.exec(rest))) {
        toks.push({ t: 'num', pos: i, raw: m[0], node: _makeRadixNum('0x', m[0].slice(2)) });
        i += m[0].length;
        continue;
      }
      if ((m = /^0[bB][01_]+/.exec(rest))) {
        toks.push({ t: 'num', pos: i, raw: m[0], node: _makeRadixNum('0b', m[0].slice(2)) });
        i += m[0].length;
        continue;
      }
      if ((m = /^0[oO][0-7_]+/.exec(rest))) {
        toks.push({ t: 'num', pos: i, raw: m[0], node: _makeRadixNum('0o', m[0].slice(2)) });
        i += m[0].length;
        continue;
      }
      if ((m = /^\d[\d_]*/.exec(rest))) {
        const after = rest[m[0].length] || '';
        if (/[A-Za-z_']/.test(after)) throw new Error(`无法解析数字字面量 "${m[0] + after}"（位置 ${i + 1}）`);
        let big;
        try { big = BigInt(m[0].replace(/_/g, '')); } catch { throw new Error(`无法解析数字字面量 "${m[0]}"`); }
        toks.push({ t: 'num', pos: i, raw: m[0], node: _makeDecimalNode(big) });
        i += m[0].length;
        continue;
      }
      throw new Error(`无法解析数字字面量（位置 ${i + 1}）`);
    }
    if (/[A-Za-z_]/.test(ch)) {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_]/.test(src[j])) j += 1;
      const word = src.slice(i, j);
      toks.push({ t: 'ident', v: word, raw: word, pos: i });
      i = j;
      continue;
    }
    const two = src.slice(i, i + 2);
    if (LOGIC_OPS2.includes(two)) { toks.push({ t: 'op', v: two, raw: two, pos: i }); i += 2; continue; }
    if (ch === '(') { toks.push({ t: 'lparen', v: '(', raw: '(', pos: i }); i += 1; continue; }
    if (ch === ')') { toks.push({ t: 'rparen', v: ')', raw: ')', pos: i }); i += 1; continue; }
    if (LOGIC_OPS1.includes(ch)) { toks.push({ t: 'op', v: ch, raw: ch, pos: i }); i += 1; continue; }
    throw new Error(`无法识别的字符 "${ch}"（位置 ${i + 1}）`);
  }
  return toks;
}

class LogicParser {
  constructor(tokens) { this.tokens = tokens; this.i = 0; }
  peek() { return this.tokens[this.i] || null; }
  next() { return this.tokens[this.i++] || null; }
  isOp(tok, ...ops) { return !!tok && tok.t === 'op' && ops.includes(tok.v); }
  parse() {
    if (!this.tokens.length) throw new Error('请输入逻辑表达式');
    const e = this.parseOr();
    const t = this.peek();
    if (t) {
      if (t.t === 'rparen') throw new Error('多余的右括号');
      throw new Error(`意外的符号 "${t.raw || t.v}"（位置 ${t.pos + 1}）`);
    }
    return e;
  }
  parseOr() {
    let l = this.parseAnd();
    while (this.isOp(this.peek(), '||')) { this.next(); l = { type: 'lor', a: l, b: this.parseAnd() }; }
    return l;
  }
  parseAnd() {
    let l = this.parseBitOr();
    while (this.isOp(this.peek(), '&&')) { this.next(); l = { type: 'land', a: l, b: this.parseBitOr() }; }
    return l;
  }
  parseBitOr() {
    let l = this.parseBitXor();
    while (this.isOp(this.peek(), '|')) { this.next(); l = { type: 'bit', op: '|', args: [l, this.parseBitXor()] }; }
    return l;
  }
  parseBitXor() {
    let l = this.parseBitAnd();
    while (this.isOp(this.peek(), '^')) { this.next(); l = { type: 'bit', op: '^', args: [l, this.parseBitAnd()] }; }
    return l;
  }
  parseBitAnd() {
    let l = this.parseEq();
    while (this.isOp(this.peek(), '&')) { this.next(); l = { type: 'bit', op: '&', args: [l, this.parseEq()] }; }
    return l;
  }
  parseEq() {
    let l = this.parseRel();
    while (this.isOp(this.peek(), '==', '!=')) { const op = this.next().v; l = { type: 'cmp', op, a: l, b: this.parseRel() }; }
    return l;
  }
  parseRel() {
    let l = this.parseUnary();
    while (this.isOp(this.peek(), '>', '<', '>=', '<=')) { const op = this.next().v; l = { type: 'cmp', op, a: l, b: this.parseUnary() }; }
    return l;
  }
  parseUnary() {
    const t = this.peek();
    if (this.isOp(t, '!', '~')) { this.next(); return { type: 'unary', op: t.v, arg: this.parseUnary() }; }
    return this.parsePrimary();
  }
  parsePrimary() {
    const t = this.peek();
    if (!t) throw new Error('表达式不完整');
    if (t.t === 'num') { this.next(); return t.node; }
    if (t.t === 'ident') { this.next(); return { type: 'ident', name: t.v, width: 1 }; }
    if (t.t === 'lparen') {
      this.next();
      const e = this.parseOr();
      const c = this.peek();
      if (!c) throw new Error('缺少右括号');
      if (c.t !== 'rparen') throw new Error('缺少右括号');
      this.next();
      return e;
    }
    if (t.t === 'rparen') throw new Error('意外的右括号');
    throw new Error(`意外的符号 "${t.raw || t.v}"（位置 ${t.pos + 1}）`);
  }
}

function _walkLogic(node, fn) {
  if (!node) return;
  fn(node);
  if (node.arg) _walkLogic(node.arg, fn);
  if (node.a) _walkLogic(node.a, fn);
  if (node.b) _walkLogic(node.b, fn);
  if (node.args) for (const k of node.args) _walkLogic(k, fn);
}

/** Result width of a logic AST (bitwise ops: max operand width; comparisons/logic: 1 bit). */
export function logicWidth(node) {
  if (!node) return 1;
  switch (node.type) {
    case 'num': return node.width;
    case 'ident': return node.width || 1;
    case 'unary': return node.op === '!' ? 1 : logicWidth(node.arg);
    case 'cmp': case 'land': case 'lor': return 1;
    case 'bit': {
      const kids = node.args;
      const sizedKids = kids.filter((k) => !(k.type === 'num' && !k.sized));
      const pool = sizedKids.length ? sizedKids : kids;
      return Math.max(1, ...pool.map(logicWidth));
    }
    default: return 1;
  }
}

/**
 * Parse and statically analyse a logic expression.
 * `aliasWidths` maps alias → signal width (needed for width inference).
 * Throws Error with a Chinese message on syntax errors.
 */
export function parseLogicExpression(text, aliasWidths = null) {
  const src = String(text == null ? '' : text);
  const tokens = tokenizeLogic(src);
  if (!tokens.length) throw new Error('请输入逻辑表达式');
  const ast = new LogicParser(tokens).parse();
  const wOf = (name) => {
    if (!aliasWidths) return 1;
    if (aliasWidths instanceof Map) return Math.max(1, Number(aliasWidths.get(name)) || 1);
    return Math.max(1, Number(aliasWidths[name]) || 1);
  };
  const idents = [];
  const seen = new Set();
  _walkLogic(ast, (n) => {
    if (n.type === 'ident') {
      n.width = wOf(n.name);
      if (!seen.has(n.name)) { seen.add(n.name); idents.push(n.name); }
    }
  });
  return { ast, idents, width: logicWidth(ast) };
}

function _alignBits(raw, toWidth) {
  const s = String(raw == null ? '' : raw).toLowerCase();
  if (s.length >= toWidth) return s.slice(s.length - toWidth);
  return s.padStart(toWidth, '0');
}

function _evalLogicNode(node, env) {
  switch (node.type) {
    case 'num': return node.bits;
    case 'ident': {
      const v = env[node.name];
      if (v == null) throw new Error(`未知信号 "${node.name}"`);
      return String(v).toLowerCase();
    }
    case 'unary': {
      const a = _evalLogicNode(node.arg, env);
      if (node.op === '!') {
        if (/[xz]/.test(a)) return 'x';
        return /1/.test(a) ? '0' : '1';
      }
      let out = '';
      for (const ch of a) out += ch === '0' ? '1' : ch === '1' ? '0' : 'x';
      return out;
    }
    case 'bit': {
      const target = logicWidth(node);
      const parts = node.args.map((k) => _alignBits(_evalLogicNode(k, env), target));
      let res = parts[0];
      for (let k = 1; k < parts.length; k++) {
        const b = parts[k];
        let out = '';
        for (let i = 0; i < target; i++) {
          const x = res[i];
          const y = b[i];
          if ((x !== '0' && x !== '1') || (y !== '0' && y !== '1')) { out += 'x'; continue; }
          if (node.op === '&') out += (x === '1' && y === '1') ? '1' : '0';
          else if (node.op === '|') out += (x === '1' || y === '1') ? '1' : '0';
          else out += x === y ? '0' : '1';
        }
        res = out;
      }
      return res;
    }
    case 'cmp': {
      const w = Math.max(logicWidth(node.a), logicWidth(node.b));
      const a = _alignBits(_evalLogicNode(node.a, env), w);
      const b = _alignBits(_evalLogicNode(node.b, env), w);
      if (/[xz]/.test(a) || /[xz]/.test(b)) return 'x';
      let r;
      if (node.op === '==') r = a === b;
      else if (node.op === '!=') r = a !== b;
      else {
        const x = BigInt('0b' + a);
        const y = BigInt('0b' + b);
        r = node.op === '>' ? x > y : node.op === '<' ? x < y : node.op === '>=' ? x >= y : x <= y;
      }
      return r ? '1' : '0';
    }
    case 'land':
    case 'lor': {
      const a = _evalLogicNode(node.a, env);
      const b = _evalLogicNode(node.b, env);
      if (/[xz]/.test(a) || /[xz]/.test(b)) return 'x';
      const ta = /1/.test(a);
      const tb = /1/.test(b);
      return (node.type === 'land' ? ta && tb : ta || tb) ? '1' : '0';
    }
    default:
      throw new Error('不支持的表达式节点');
  }
}

/**
 * Evaluate a parsed logic AST against `env` (alias → raw bit string). Returns a
 * fixed-width raw string (0/1/x/z) of `width` bits (MSB first).
 */
export function evaluateLogic(ast, env, width) {
  const raw = _evalLogicNode(ast, env || {});
  const w = Math.max(1, Math.round(Number(width) || raw.length));
  const s = String(raw).toLowerCase();
  return s.length >= w ? s.slice(s.length - w) : s.padStart(w, '0');
}

/**
 * Parse a value-search input.
 *  - `x` / `z` → match any segment containing that unknown bit
 *  - `8'h1F`, `8'b…`, `8'd…`, `8'o…` → Verilog literal (same width as signal or narrower)
 *  - `0x1F`, `0b1010`, `0o17` → radix prefix
 *  - plain integer → decimal; negative values only in SIGNED rows (two's complement)
 *  - `'A'` / `'AB'` → ASCII bytes (whole bytes for multi-char)
 * Returns {ok:true, pattern, unknown, width} | {ok:false, error}.
 */
export function parseSearchValue(text, width, radix = 'hex') {
  const w = Math.max(1, Math.round(Number(width) || 1));
  const raw0 = String(text == null ? '' : text).trim();
  if (!raw0) return { ok: false, error: '请输入要搜索的数值' };
  const rad = radix || 'hex';
  const low = raw0.toLowerCase();
  if (low === 'x' || low === 'z') return { ok: true, unknown: low, pattern: null, width: w };
  const bigMax = (1n << BigInt(w)) - 1n;
  const rangeErr = () => ({ ok: false, error: `数值超出 ${w} bit 范围` });
  const mk = (bits) => {
    const p = bits.length >= w ? bits.slice(bits.length - w) : bits.padStart(w, '0');
    return { ok: true, unknown: null, pattern: p, width: w };
  };
  const fromBig = (n) => {
    if (n < 0n) {
      if (rad !== 'signed') return { ok: false, error: `数值超出 ${w} bit 范围（负数仅在 SIGNED 有符号进制下按补码匹配）` };
      const min = -(1n << BigInt(w - 1));
      if (n < min) return { ok: false, error: `数值超出 ${w} bit 有符号范围（${min} .. ${bigMax}）` };
      return mk(((n + (1n << BigInt(w))) & bigMax).toString(2));
    }
    if (n > bigMax) return rangeErr();
    return mk(n.toString(2));
  };
  // ASCII literal: 'A' or 'AB' (whole printable bytes)
  let m = /^'([\x20-\x7e]*)'$/.exec(raw0);
  if (m && m[1].length) {
    const chars = m[1];
    if (chars.length > Math.ceil(w / 8)) return rangeErr();
    let bits = '';
    for (const ch of chars) bits += ch.charCodeAt(0).toString(2).padStart(8, '0');
    if (bits.replace(/^0+/, '').length > w) return rangeErr();
    return mk(bits);
  }
  // Verilog literal: 8'h1F / 8'b1010 / 8'd31 / 8'hx / 8'bxx01 …
  m = /^(\d+)?'([sS]?)([bBoOdDhH])([0-9a-fA-FxXzZ_]+)$/.exec(raw0);
  if (m) {
    const explicit = m[1] ? parseInt(m[1], 10) : null;
    const base = m[3].toLowerCase();
    const digits = m[4].replace(/_/g, '');
    let bits;
    try { bits = _digitsToBits(digits, base === 'd' ? 'd' : base); } catch (e) { return { ok: false, error: (e && e.message) || `无法解析数值 "${raw0}"` }; }
    if (base === 'd' && /^[xz]$/.test(bits)) {
      // 8'dx / 8'dz → all unknown
      const n = explicit != null ? explicit : w;
      if (n > w) return rangeErr();
      return { ok: true, unknown: null, pattern: bits.repeat(n).padStart(w, '0'), width: w };
    }
    if (explicit != null) {
      if (explicit > w) return { ok: false, error: `数值超出 ${w} bit 范围（字面量声明 ${explicit} bit）` };
      const pc = (bits[0] === 'x' || bits[0] === 'z') ? bits[0] : '0';
      bits = bits.padStart(explicit, pc);
      return mk(bits);
    }
    const stripped = bits.replace(/^0+(?=[01])/, '');
    if (stripped.length > w) return rangeErr();
    return mk(stripped);
  }
  // 0x / 0b / 0o
  if (/^[+-]?0[xX][0-9a-fA-F_]+$/.test(raw0)) {
    const neg = raw0[0] === '-';
    let n;
    try { n = BigInt('0x' + raw0.replace(/^[+-]?0[xX]/, '').replace(/_/g, '')); } catch { return { ok: false, error: `无法解析数值 "${raw0}"` }; }
    return fromBig(neg ? -n : n);
  }
  if (/^[+-]?0[bB][01_]+$/.test(raw0)) {
    const neg = raw0[0] === '-';
    let n;
    try { n = BigInt('0b' + raw0.replace(/^[+-]?0[bB]/, '').replace(/_/g, '')); } catch { return { ok: false, error: `无法解析数值 "${raw0}"` }; }
    return fromBig(neg ? -n : n);
  }
  if (/^[+-]?0[oO][0-7_]+$/.test(raw0)) {
    const neg = raw0[0] === '-';
    let n;
    try { n = BigInt('0o' + raw0.replace(/^[+-]?0[oO]/, '').replace(/_/g, '')); } catch { return { ok: false, error: `无法解析数值 "${raw0}"` }; }
    return fromBig(neg ? -n : n);
  }
  // plain integer → decimal (regardless of the row's display radix)
  if (/^[+-]?\d+$/.test(raw0)) {
    let n;
    try { n = BigInt(raw0); } catch { return { ok: false, error: `无法解析数值 "${raw0}"` }; }
    return fromBig(n);
  }
  return { ok: false, error: `无法解析数值 "${raw0}"（支持 0x1F、0b1010、8'h1F、31、-1、x、z）` };
}

/**
 * Find every series segment whose value matches a parsed search spec.
 * `offset` is added to each segment tick (row time offset, display-only).
 * Returns {total, matches:[{tick, raw}]}; `limit <= 0` (default, v0.10) keeps
 * ALL matches; a positive `limit` caps the stored list (legacy callers).
 */
export function searchSeries(series, spec, width, offset = 0, limit = 0) {
  const w = Math.max(1, Math.round(Number(width) || 1));
  const limNum = Number(limit);
  const lim = limNum > 0 ? Math.max(1, Math.round(limNum)) : 0;
  const off = Math.round(Number(offset) || 0);
  const out = [];
  let total = 0;
  if (!spec || (!spec.pattern && !spec.unknown) || !Array.isArray(series)) return { total: 0, matches: out };
  const pat = spec.pattern ? String(spec.pattern).padStart(w, '0').slice(-w).toLowerCase() : null;
  const unk = spec.unknown ? String(spec.unknown).toLowerCase() : null;
  for (const p of series) {
    if (!p) continue;
    const bits = String(p[1] == null ? '' : p[1]).padStart(w, '0').slice(-w).toLowerCase();
    let hit = false;
    if (unk) {
      hit = bits.includes(unk);
    } else {
      hit = true;
      for (let i = 0; i < w; i++) {
        const q = pat[i];
        if (q === '0' || q === '1') { if (bits[i] !== q) { hit = false; break; } }
        else if (q === 'x') { if (bits[i] !== 'x') { hit = false; break; } }
        else if (q === 'z') { if (bits[i] !== 'z') { hit = false; break; } }
      }
    }
    if (!hit) continue;
    total += 1;
    if (!lim || out.length < lim) out.push({ tick: Number(p[0]) + off, raw: bits });
  }
  return { total, matches: out };
}

function roundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.lineTo(x + w - rr, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
  ctx.lineTo(x + w, y + h - rr);
  ctx.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
  ctx.lineTo(x + rr, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - rr);
  ctx.lineTo(x, y + rr);
  ctx.quadraticCurveTo(x, y, x + rr, y);
  ctx.closePath();
}

function cssEscape(s) {
  if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(String(s));
  return String(s).replace(/["\\\]]/g, '\\$&');
}
