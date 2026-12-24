// WaveBridge viewer — shared utilities (no dependencies, plain ES module).
// DOM helpers, safe escaping, time/value radix formatting, binary search, icons.

/* ------------------------------ DOM helpers ------------------------------ */

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/**
 * Create an element. Text children are always inserted via textContent, so
 * dynamic strings (signal names, log lines, source text) can never inject HTML.
 * `attrs.html` is reserved for static, developer-authored icon markup.
 */
export function el(tag, attrs = null, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'html') node.innerHTML = v; // static icon markup only
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else if (k === 'on' && typeof v === 'object') {
        for (const [ev, fn] of Object.entries(v)) node.addEventListener(ev, fn);
      } else if (k === 'attrs' && typeof v === 'object') {
        for (const [ak, av] of Object.entries(v)) {
          if (av != null && av !== false) node.setAttribute(ak, av === true ? '' : String(av));
        }
      } else if (v === true) node.setAttribute(k, '');
      else node.setAttribute(k, String(v));
    }
  }
  append(node, children);
  return node;
}

export function append(parent, children) {
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false) continue;
    parent.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return parent;
}

export function clear(node) {
  while (node && node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function debounce(fn, ms = 120) {
  let timer = 0;
  return function debounced(...args) {
    clearTimeout(timer);
    timer = setTimeout(() => fn.apply(this, args), ms);
  };
}

export function isEditable(target) {
  if (!target || !(target instanceof Element)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (tag === 'INPUT') {
    const type = (target.getAttribute('type') || 'text').toLowerCase();
    return !['button', 'checkbox', 'radio', 'submit', 'range'].includes(type);
  }
  return false;
}

export function safeStorageGet(key) {
  try {
    const raw = window.localStorage.getItem(key);
    return raw == null ? null : JSON.parse(raw);
  } catch {
    return null;
  }
}

export function safeStorageSet(key, value) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

export function safeStorageRemove(key) {
  try {
    window.localStorage.removeItem(key);
  } catch {
    /* storage may be disabled — ignore */
  }
}

export function nextFrame() {
  return new Promise((resolve) => requestAnimationFrame(() => resolve()));
}

/* --------------------------------- Icons --------------------------------- */

const ICON_PATHS = {
  fit: '<path d="M2.2 6V3.6c0-.8.6-1.4 1.4-1.4H6M10 2.2h2.4c.8 0 1.4.6 1.4 1.4V6M13.8 10v2.4c0 .8-.6 1.4-1.4 1.4H10M6 13.8H3.6c-.8 0-1.4-.6-1.4-1.4V10"/>',
  zoomIn: '<circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2l3.4 3.4M7 5.1v3.8M5.1 7h3.8"/>',
  zoomOut: '<circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2l3.4 3.4M5.1 7h3.8"/>',
  log: '<path d="M2.5 3.2h11v9.6h-11z"/><path d="M5 6.2l2 1.7-2 1.7M8.3 9.8h2.8"/>',
  external: '<path d="M9.2 2.4h4.4v4.4M13.6 2.4L7.2 8.8M11.8 9.4v2.8c0 .9-.7 1.6-1.6 1.6H3.8c-.9 0-1.6-.7-1.6-1.6V5.8c0-.9.7-1.6 1.6-1.6h2.8"/>',
  help: '<circle cx="8" cy="8" r="6"/><path d="M6.1 6.2a1.95 1.95 0 1 1 3 1.65c-.75.45-1.1.9-1.1 1.65"/><path d="M8 11.35v.3"/>',
  close: '<path d="M3.6 3.6l8.8 8.8M12.4 3.6l-8.8 8.8"/>',
  search: '<circle cx="7" cy="7" r="4.3"/><path d="M10.3 10.3l3.4 3.4"/>',
  chevron: '<path d="M6 3.6L10.4 8 6 12.4"/>',
  chevronDown: '<path d="M3.6 6L8 10.4 12.4 6"/>',
  plus: '<path d="M8 3v10M3 8h10"/>',
  minus: '<path d="M3 8h10"/>',
  trash: '<path d="M2.6 4.6h10.8M6 4.6V3.1h4v1.5M4.1 4.6l.55 8.1c.04.7.6 1.2 1.3 1.2h4.1c.7 0 1.26-.5 1.3-1.2l.55-8.1M6.6 7.1v4.1M9.4 7.1v4.1"/>',
  up: '<path d="M8 12.6V3.6M4.2 7.2L8 3.4l3.8 3.8"/>',
  down: '<path d="M8 3.4v9M4.2 8.8L8 12.6l3.8-3.8"/>',
  eye: '<path d="M1.6 8S4 3.7 8 3.7 14.4 8 14.4 8 12 12.3 8 12.3 1.6 8 1.6 8z"/><circle cx="8" cy="8" r="2"/>',
  eyeOff: '<path d="M2.2 2.2l11.6 11.6M6.4 4.1c.5-.2 1-.4 1.6-.4 4 0 6.4 4.3 6.4 4.3a11 11 0 0 1-1.9 2.4M9.7 9.9A2.2 2.2 0 0 1 6.1 6.3M4.2 4.9A11.5 11.5 0 0 0 1.6 8s2.4 4.3 6.4 4.3c.8 0 1.6-.2 2.3-.5"/>',
  file: '<path d="M4 1.8h5.1l3 3v9.4H4z"/><path d="M9 1.8v3.1h3.1"/>',
  folder: '<path d="M1.8 4.2c0-.6.5-1.1 1.1-1.1h3.3l1.4 1.6h5.5c.6 0 1.1.5 1.1 1.1v6c0 .6-.5 1.1-1.1 1.1H2.9c-.6 0-1.1-.5-1.1-1.1z"/>',
  pulse: '<path d="M1.4 8h2.7l1.7-4.6 3.3 9.2 1.6-4.6h4.1"/>',
  bus: '<path d="M2 5.2h12M2 10.8h12M4.4 5.2v5.6M8 5.2v5.6M11.6 5.2v5.6"/>',
  clock: '<circle cx="8" cy="8" r="5.8"/><path d="M8 4.6V8l2.4 1.5"/>',
  refresh: '<path d="M13.4 8a5.4 5.4 0 1 1-1.6-3.85M13.7 2.4v3.2h-3.2"/>',
  warn: '<path d="M8 2.3l6.1 10.6H1.9z"/><path d="M8 6.2v3.1M8 11.3v.2"/>',
  error: '<circle cx="8" cy="8" r="6"/><path d="M8 4.8v3.8M8 11.1v.2"/>',
  check: '<path d="M2.8 8.4l3.3 3.3 7-7.3"/>',
  checkCircle: '<circle cx="8" cy="8" r="6"/><path d="M5.2 8.2l2 2 3.7-4"/>',
  info: '<circle cx="8" cy="8" r="6"/><path d="M8 7.2v3.6M8 4.9v.2"/>',
  copy: '<rect x="5.4" y="5.4" width="8.2" height="8.2" rx="1.4"/><path d="M10.6 5.4V3.8c0-.8-.6-1.4-1.4-1.4H3.8c-.8 0-1.4.6-1.4 1.4v5.4c0 .8.6 1.4 1.4 1.4h1.6"/>',
  layers: '<path d="M8 2.1l5.7 3L8 8.1l-5.7-3z"/><path d="M2.3 8L8 11l5.7-3M2.3 10.7L8 13.7l5.7-3"/>',
  code: '<path d="M5.4 4.4L1.9 8l3.5 3.6M10.6 4.4L14.1 8l-3.5 3.6M9.2 2.8L6.8 13.2"/>',
  wave: '<path d="M1.3 8h2.5l1.7-5 3.4 10 1.7-5h4.1"/>',
  keyboard: '<rect x="1.6" y="4" width="12.8" height="8" rx="1.5"/><path d="M4.2 6.5h.2M6.6 6.5h.2M9 6.5h.2M11.4 6.5h.2M4.5 9.2h7"/>',
  sort: '<path d="M5 3v10M2.3 5.7L5 3l2.7 2.7M11 13V3M8.3 10.3L11 13l2.7-2.7"/>',
  target: '<circle cx="8" cy="8" r="5.6"/><circle cx="8" cy="8" r="1.8"/><path d="M8 1.2v2M8 12.8v2M1.2 8h2M12.8 8h2"/>',
  braces: '<path d="M6 2.5c-1.2 0-1.8.6-1.8 1.8v2.3c0 1-.5 1.4-1.4 1.4.9 0 1.4.4 1.4 1.4v2.3c0 1.2.6 1.8 1.8 1.8M10 2.5c1.2 0 1.8.6 1.8 1.8v2.3c0 1 .5 1.4 1.4 1.4-.9 0-1.4.4-1.4 1.4v2.3c0 1.2-.6 1.8-1.8 1.8"/>',
  terminal: '<path d="M2 3.4h12v9.2H2z"/><path d="M4.8 6.4L7 8.2 4.8 10M8.2 10h3"/>',
  drop: '<path d="M8 2v8M4.8 7.2L8 10.4l3.2-3.2M2.4 13.2h11.2"/>',
};

/** Returns a static, trusted <svg> string (never pass user data here). */
export function icon(name, size = 14, cls = '') {
  const body = ICON_PATHS[name] || ICON_PATHS.info;
  return `<svg class="ico ${cls}" width="${size}" height="${size}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`;
}

export function iconEl(name, size = 14, cls = '') {
  const span = document.createElement('span');
  span.className = 'ico-wrap';
  span.innerHTML = icon(name, size, cls); // static trusted markup
  return span;
}

/* ------------------------------ Time helpers ----------------------------- */

const UNIT_SECONDS = { s: 1, ms: 1e-3, us: 1e-6, ns: 1e-9, ps: 1e-12, fs: 1e-15 };
const UNIT_FS = { s: 1e15, ms: 1e12, us: 1e9, ns: 1e6, ps: 1e3, fs: 1 };

/** Display time units understood by the viewer (auto = run timescale). */
export const TIME_UNITS = ['auto', 'ps', 'ns', 'us', 'ms', 's'];
export const TIME_UNIT_LABEL = { auto: '自动', ps: 'ps', ns: 'ns', us: 'us', ms: 'ms', s: 's' };

let displayUnit = 'auto';

/** Set the display time unit ('auto' | 'ps' | 'ns' | 'us' | 'ms' | 's').
 *  Internal ticks and every calculation stay untouched — only labels change. */
export function setTimeUnit(unit) {
  displayUnit = TIME_UNITS.includes(unit) ? unit : 'auto';
  return displayUnit;
}

export function getTimeUnit() {
  return displayUnit;
}

/** Unit actually used for labels: run timescale for 'auto', selected unit otherwise. */
export function displayUnitName(ts) {
  return displayUnit === 'auto' ? unitText(ts) : displayUnit;
}

export function unitText(ts) {
  return (ts && ts.unit) || 'ns';
}

/** Number of real-world seconds represented by one waveform tick. */
export function tickSeconds(ts) {
  const value = ts && Number.isFinite(Number(ts.value)) ? Number(ts.value) : 1;
  return value * (UNIT_SECONDS[(ts && ts.unit) || 'ns'] ?? 1e-9);
}

/**
 * v0.5: convert an amount expressed in `unit` (ps/ns/us/ms/s/fs) to waveform
 * ticks. One tick = `timescale.value` × `timescale.unit`, e.g. timescale 1ps
 * → 1 ns = 1000 ticks. Returns null for invalid input.
 */
export function displayToTicks(value, unit, ts) {
  const v = Number(value);
  if (!Number.isFinite(v)) return null;
  const tsUnit = (ts && ts.unit) || 'ns';
  const tickFs = (ts && Number.isFinite(Number(ts.value)) ? Number(ts.value) : 1) * (UNIT_FS[tsUnit] ?? 1e6);
  const outFs = UNIT_FS[unit];
  if (!(tickFs > 0) || !outFs) return null;
  return Math.round((v * outFs) / tickFs);
}

function trimNum(n, maxDigits = 6) {
  if (!Number.isFinite(n)) return '—';
  if (Number.isInteger(n)) return String(n);
  let s = n.toFixed(maxDigits);
  s = s.replace(/0+$/, '').replace(/\.$/, '');
  return s === '-0' ? '0' : s;
}

/**
 * Format a tick count using the selected display unit: `<t> <unit>`.
 * `auto` (default) uses the run timescale, e.g. "42 ns"; choosing `ps` with a
 * 1ns timescale renders "42000 ps"; choosing `ns` renders "42 ns".  Ticks are
 * always multiplied by the real tick length first, so conversion is exact for
 * every supported unit.
 */
export function fmtTime(t, ts, { withUnit = true } = {}) {
  if (t == null || !Number.isFinite(Number(t))) return '—';
  const tsUnit = (ts && ts.unit) || 'ns';
  const value = ts && Number.isFinite(Number(ts.value)) ? Number(ts.value) : 1;
  const tickFs = value * (UNIT_FS[tsUnit] ?? 1e6);
  const outUnit = displayUnit === 'auto' ? (UNIT_FS[tsUnit] ? tsUnit : 'ns') : displayUnit;
  const outFs = UNIT_FS[outUnit] ?? 1e6;
  const n = (Number(t) * tickFs) / outFs;
  // decimals needed so integer ticks never get rounded away: ps->ns 3, ps->us 6 ...
  const ratio = outFs / tickFs;
  const decimals = ratio > 1 ? Math.min(12, Math.ceil(Math.log10(ratio) - 1e-9)) : 0;
  let num;
  if (n !== 0 && Math.abs(n) < 1e-6) num = Number(n.toPrecision(4)).toExponential();
  else num = trimNum(n, decimals);
  return withUnit ? `${num} ${outUnit}` : num;
}

/** 1/Δ formatted with an engineering unit, e.g. "33.33 MHz". */
export function fmtFreq(deltaTicks, ts) {
  if (deltaTicks == null || deltaTicks === 0) return '—';
  const seconds = Math.abs(Number(deltaTicks)) * tickSeconds(ts);
  if (!(seconds > 0) || !Number.isFinite(seconds)) return '—';
  const hz = 1 / seconds;
  const units = [[1e12, 'THz'], [1e9, 'GHz'], [1e6, 'MHz'], [1e3, 'kHz'], [1, 'Hz']];
  for (const [scale, name] of units) {
    if (hz >= scale) {
      const v = hz / scale;
      let digits = v >= 100 ? 1 : v >= 10 ? 2 : 3;
      let s = v.toFixed(digits);
      if (Number(s) >= 1000 && name !== 'THz') {
        // rounding pushed us into the next unit — re-run with the larger unit
        const idx = units.findIndex((u) => u[1] === name);
        if (idx > 0) {
          const [s2, n2] = units[idx - 1];
          return `${trimNum((hz / s2), 3)} ${n2}`;
        }
      }
      return `${s.replace(/\.?0+$/, '')} ${name}`;
    }
  }
  return `${hz.toExponential(2)} Hz`;
}

/** Tick label for the ruler: integers with unit, decimals only for tiny steps. */
export function fmtTick(t, ts) {
  return fmtTime(t, ts);
}

/* ----------------------------- Value formatting -------------------------- */

function normalizeRaw(raw, width) {
  let s = String(raw == null ? '' : raw).toLowerCase();
  const w = width || s.length || 1;
  if (s.length < w) s = s.padStart(w, '0');
  else if (s.length > w) s = s.slice(-w);
  return { raw: s, width: w };
}

/** Summarise unknown bits: returns 'x' | 'z' | null (x wins over z). */
export function unknownKind(raw) {
  const s = String(raw || '').toLowerCase();
  if (s.includes('x')) return 'x';
  if (s.includes('z')) return 'z';
  return null;
}

/**
 * Format a binary value string for display.
 * Returns { text, unknown: 'x'|'z'|null, signed?: boolean }.
 * - hex: ceil(width/4) nibbles, nibbles containing x/z render as x/z
 * - bin: raw bits; dec: unsigned decimal; signed: two's-complement decimal
 * - ascii: groups of 8 bits rendered as printable chars, "." otherwise
 */
export function formatValue(raw, width, radix = 'hex') {
  const { raw: bits, width: w } = normalizeRaw(raw, width);
  const unknown = unknownKind(bits);
  const r = radix || 'hex';
  if (w === 1) {
    return { text: bits, unknown };
  }
  if (r === 'bin') {
    return { text: bits, unknown };
  }
  if (r === 'hex') {
    if (unknown && bits.split('').every((c) => c === '0')) return { text: '0', unknown };
    const digits = Math.ceil(w / 4);
    const padded = bits.padStart(digits * 4, '0');
    let out = '';
    for (let i = 0; i < padded.length; i += 4) {
      const nib = padded.slice(i, i + 4);
      if (/^[01]+$/.test(nib)) out += parseInt(nib, 2).toString(16);
      else if (nib.includes('x')) out += 'x';
      else out += 'z';
    }
    return { text: out, unknown };
  }
  if (r === 'ascii') {
    if (unknown) return { text: unknown, unknown };
    const padLen = Math.ceil(w / 8) * 8;
    const padded = bits.padStart(padLen, '0');
    let out = '';
    for (let i = 0; i < padded.length; i += 8) {
      const code = parseInt(padded.slice(i, i + 8), 2);
      out += code >= 0x20 && code <= 0x7e ? String.fromCharCode(code) : '·';
    }
    return { text: out, unknown: null };
  }
  // dec / signed
  if (unknown) return { text: unknown, unknown };
  let big;
  try {
    big = BigInt('0b' + bits);
  } catch {
    return { text: bits, unknown };
  }
  if (r === 'signed' && bits[0] === '1') {
    big -= 1n << BigInt(w);
  }
  return { text: big.toString(), unknown: null };
}

/** Value shown in the label column: Verilog-style literals for hex/bin. */
export function formatCursorValue(raw, width, radix = 'hex') {
  const { raw: bits, width: w } = normalizeRaw(raw, width);
  const fmt = formatValue(bits, w, radix);
  if (w === 1) return { ...fmt, text: bits };
  if (radix === 'hex') return { ...fmt, text: `${w}'h${fmt.text}` };
  if (radix === 'bin') return { ...fmt, text: `${w}'b${fmt.text}` };
  if (radix === 'ascii') return { ...fmt, text: `'${fmt.text}'` };
  return fmt;
}

export const RADIX_LABEL = { hex: 'HEX', bin: 'BIN', dec: 'DEC', ascii: 'ASCII', signed: 'SIGNED' };
export const RADIX_ORDER = ['hex', 'bin', 'dec', 'ascii', 'signed'];

/* ----------------------------- Series helpers ---------------------------- */

/** series: [[t, value], ...] sorted by t. Returns the value effective at t. */
export function valueAt(series, t) {
  if (!series || !series.length) return null;
  if (t < series[0][0]) return series[0][1];
  let lo = 0;
  let hi = series.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (series[mid][0] <= t) lo = mid;
    else hi = mid - 1;
  }
  return series[lo][1];
}

/** Index of the last change with time <= t (or -1). */
export function indexAt(series, t) {
  if (!series || !series.length) return -1;
  if (t < series[0][0]) return -1;
  let lo = 0;
  let hi = series.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (series[mid][0] <= t) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

/** Clip a series to the inclusive window [start, end] (keeps the prior value). */
export function clipSeries(series, start, end) {
  if (!series || !series.length) return [];
  const out = [];
  let prior = series[0];
  for (const p of series) {
    if (p[0] <= start) prior = p;
    else break;
  }
  out.push([Math.min(prior[0], start), prior[1]]);
  for (const p of series) {
    if (p[0] > start && p[0] <= end) out.push(p);
  }
  return out;
}

/**
 * Choose human-friendly tick positions for [start, end] in integer ticks.
 * Returns { step, minor, ticks: [t...], decimals }.
 */
export function niceTicks(start, end, targetCount = 7) {
  const span = Math.max(1, end - start);
  const rawStep = span / Math.max(2, targetCount);
  const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
  const norm = rawStep / mag;
  let mult;
  if (norm <= 1) mult = 1;
  else if (norm <= 2) mult = 2;
  else if (norm <= 5) mult = 5;
  else mult = 10;
  let step = mult * mag;
  if (step < 1) step = 1;
  step = Math.max(1, Math.round(step));
  const minor = step % 5 === 0 ? step / 5 : step % 4 === 0 ? step / 4 : step % 2 === 0 ? step / 2 : 0;
  const first = Math.ceil(start / step) * step;
  const ticks = [];
  for (let t = first; t <= end + 1e-9; t += step) {
    ticks.push(Math.round(t));
    if (ticks.length > 200) break;
  }
  return { step, minor, ticks };
}

/** Mix a hex color toward white/black and return rgba() string. */
export function colorAlpha(hex, alpha) {
  const h = String(hex || '#ffffff').replace('#', '');
  const full = h.length === 3 ? h.split('').map((c) => c + c).join('') : h.padEnd(6, '0').slice(0, 6);
  const r = parseInt(full.slice(0, 2), 16);
  const g = parseInt(full.slice(2, 4), 16);
  const b = parseInt(full.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

export function mixColor(hex, target = '#ffffff', amount = 0.3) {
  const h = String(hex || '#ffffff').replace('#', '');
  const full = h.length === 3 ? h.split('').map((c) => c + c).join('') : h.padEnd(6, '0').slice(0, 6);
  const t = String(target).replace('#', '');
  const ch = (i) => {
    const a = parseInt(full.slice(i, i + 2), 16);
    const b = parseInt(t.slice(i, i + 2), 16);
    return Math.round(a + (b - a) * amount).toString(16).padStart(2, '0');
  };
  return `#${ch(0)}${ch(2)}${ch(4)}`;
}

export function basename(path) {
  const s = String(path || '');
  return s.slice(s.lastIndexOf('/') + 1) || s;
}

export function dirname(path) {
  const s = String(path || '');
  const i = s.lastIndexOf('/');
  return i < 0 ? '' : s.slice(0, i);
}
