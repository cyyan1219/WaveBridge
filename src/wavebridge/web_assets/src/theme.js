// WaveBridge viewer — v0.9 界面配置：主色调主题引擎.
//
// Self-contained ES module (imported for its side effects from app.js:
//   import './theme.js';
// or loaded with <script type="module" src="/src/theme.js">).  It
//   * applies the saved theme at module top level (before first paint);
//   * injects <link rel="stylesheet" href="/src/theme.css">, the top-bar
//     「界面配置」 button (#btn-theme, before #btn-help) and the settings
//     dialog (#theme-modal), so index.html does not have to change;
//   * persists {preset, accent, accent2} in localStorage['wavebridge.theme.v1'];
//   * dispatches `wavebridge:theme` on document so the canvas (wave.js) can
//     re-tint immediately;
//   * exposes window.__wavebridgeTheme = { current, set, setCustom, reset, presets }.
//
// Only accent colours follow the theme.  Semantic colours (warning amber,
// error red, X red, Z orange, PASS green literals) and the waveform row
// PALETTE stay as they are.

import { isEditable, safeStorageGet, safeStorageSet } from './util.js';

export const THEME_STORAGE_KEY = 'wavebridge.theme.v1';
export const THEME_EVENT = 'wavebridge:theme';

/** Presets — all accents are meant for the dark workbench background. */
export const THEME_PRESETS = [
  { id: 'emerald', name: '翠绿', accent: '#5ee6a8', accent2: '#4cc9f0', onAccent: '#04150e' },
  { id: 'azure', name: '青蓝', accent: '#4cc9f0', accent2: '#818cf8', onAccent: '#031e29' },
  { id: 'violet', name: '紫罗兰', accent: '#a78bfa', accent2: '#c084fc', onAccent: '#120a2e' },
  { id: 'amber', name: '琥珀', accent: '#fbbf24', accent2: '#4cc9f0', onAccent: '#241600' },
  { id: 'rose', name: '玫红', accent: '#fb7185', accent2: '#4cc9f0', onAccent: '#2a0710' },
  { id: 'ice', name: '冰青', accent: '#7dd3fc', accent2: '#a78bfa', onAccent: '#04202e' },
];

const DEFAULT_PRESET = 'emerald';
const DEFAULT_ACCENT = '#5ee6a8';
const DEFAULT_ACCENT2 = '#4cc9f0';
/** Panel background (--panel in style.css) used for the contrast read-out. */
const PANEL_BG = '#0d131b';
const MIN_CONTRAST = 4.5;

/* Primary-button ramp for the default emerald theme = the exact pre-v0.9 look. */
const EMERALD_BTN = {
  '--btn-hi': '#1f8f68',
  '--btn-lo': '#146b4e',
  '--btn-border': '#2bb587',
  '--btn-hi-hover': '#27a67a',
  '--btn-lo-hover': '#187a5a',
  '--btn-border-hover': '#3fd3a1',
  '--btn-ink': '#f2fff9',
};

/* ==========================================================================
 * Colour helpers (hex only — everything the picker produces is #rrggbb)
 * ========================================================================== */

/** Lenient hex normaliser: '#ff7a45', 'ff7a45', '#FF7A45' → '#ff7a45'; else null. */
export function normalizeHex(value) {
  let s = String(value == null ? '' : value).trim().toLowerCase();
  if (/^[0-9a-f]{6}$/.test(s)) s = '#' + s;
  return /^#[0-9a-f]{6}$/.test(s) ? s : null;
}

function hexToRgb(hex) {
  const h = normalizeHex(hex) || DEFAULT_ACCENT;
  return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
}

function rgbTuple(hex) {
  return hexToRgb(hex).join(', ');
}

/** Mix `a` towards `b` by t (0 → a, 1 → b); returns '#rrggbb'. */
function mixHex(a, b, t) {
  const ca = hexToRgb(a);
  const cb = hexToRgb(b);
  const out = ca.map((v, i) => Math.round(v + (cb[i] - v) * t));
  return '#' + out.map((v) => Math.max(0, Math.min(255, v)).toString(16).padStart(2, '0')).join('');
}

/** WCAG relative luminance of a hex colour. */
function luminance(hex) {
  const [r, g, b] = hexToRgb(hex).map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG contrast ratio between two hex colours. */
export function contrastRatio(a, b) {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** Pick the more readable ink (near-black or near-white) for a background. */
function bestInk(bg) {
  const dark = '#04150e';
  const light = '#f4f9ff';
  return contrastRatio(dark, bg) >= contrastRatio(light, bg) ? dark : light;
}

/** Primary-button ramp for non-emerald accents (derived from the accent). */
function deriveButtonRamp(accent) {
  const hi = mixHex(accent, '#000000', 0.42);
  const lo = mixHex(accent, '#000000', 0.56);
  return {
    '--btn-hi': hi,
    '--btn-lo': lo,
    '--btn-border': mixHex(accent, '#000000', 0.20),
    '--btn-hi-hover': mixHex(accent, '#000000', 0.32),
    '--btn-lo-hover': mixHex(accent, '#000000', 0.46),
    '--btn-border-hover': accent,
    '--btn-ink': bestInk(hi),
  };
}

function presetById(id) {
  return THEME_PRESETS.find((p) => p.id === id) || null;
}

/* ==========================================================================
 * State + persistence
 * ========================================================================== */

let state = { preset: DEFAULT_PRESET, accent: DEFAULT_ACCENT, accent2: DEFAULT_ACCENT2 };

function loadState() {
  const saved = safeStorageGet(THEME_STORAGE_KEY);
  if (saved && typeof saved === 'object') {
    const p = presetById(saved.preset);
    if (p) return { preset: p.id, accent: p.accent, accent2: p.accent2 };
    const accent = normalizeHex(saved.accent);
    if (accent) {
      return { preset: 'custom', accent, accent2: normalizeHex(saved.accent2) || DEFAULT_ACCENT2 };
    }
  }
  return { preset: DEFAULT_PRESET, accent: DEFAULT_ACCENT, accent2: DEFAULT_ACCENT2 };
}

function saveState() {
  safeStorageSet(THEME_STORAGE_KEY, {
    preset: state.preset,
    accent: state.accent,
    accent2: state.accent2,
  });
}

/** All CSS custom properties for the current state. */
function computeVars() {
  const accent = state.accent;
  const accent2 = state.accent2;
  const preset = presetById(state.preset);
  const ink = state.preset === 'custom'
    ? bestInk(accent)
    : (preset ? preset.onAccent : '#04150e');
  const btn = state.preset === 'emerald' ? EMERALD_BTN : deriveButtonRamp(accent);
  return {
    '--accent': accent,
    '--accent-rgb': rgbTuple(accent),
    '--accent-2': accent2,
    '--accent-2-rgb': rgbTuple(accent2),
    '--accent-ink': ink,
    '--accent-soft': `rgba(${rgbTuple(accent)}, 0.14)`,
    '--accent-strong': `rgba(${rgbTuple(accent)}, 0.35)`,
    ...btn,
  };
}

/** Write the theme onto :root, optionally persist and notify listeners. */
function commit({ persist = true, notify = true } = {}) {
  const root = document.documentElement;
  const vars = computeVars();
  for (const [name, value] of Object.entries(vars)) root.style.setProperty(name, value);
  root.dataset.theme = state.preset;
  if (persist) saveState();
  syncUI({ inputs: true });
  if (notify) {
    try {
      document.dispatchEvent(new CustomEvent(THEME_EVENT, {
        detail: { preset: state.preset, accent: state.accent, accent2: state.accent2 },
      }));
    } catch { /* CustomEvent unavailable (very old runtime) — colours still applied */ }
  }
}

/* ==========================================================================
 * Public state transitions (also used by window.__wavebridgeTheme)
 * ========================================================================== */

function apiCurrent() {
  const p = presetById(state.preset);
  return {
    preset: state.preset,
    name: p ? p.name : '自定义',
    accent: state.accent,
    accent2: state.accent2,
  };
}

function setPreset(id) {
  const p = presetById(String(id || '').toLowerCase());
  if (!p) return false;
  state = { preset: p.id, accent: p.accent, accent2: p.accent2 };
  clearError();
  commit();
  return true;
}

function setCustomColor(hex) {
  const accent = normalizeHex(hex);
  if (!accent) return false;
  // Custom mode only changes the primary accent; the secondary accent stays
  // the familiar selection blue so "selected = blue-ish" remains meaningful.
  state = { preset: 'custom', accent, accent2: DEFAULT_ACCENT2 };
  clearError();
  commit();
  return true;
}

function resetTheme() {
  state = { preset: DEFAULT_PRESET, accent: DEFAULT_ACCENT, accent2: DEFAULT_ACCENT2 };
  clearError();
  commit();
  return true;
}

/* ==========================================================================
 * DOM: stylesheet link, top-bar button, modal, help row
 * ========================================================================== */

const SVG_PALETTE = '<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M8 1.7a6.3 6.3 0 1 0 0 12.6c.88 0 1.5-.55 1.5-1.25 0-.33-.13-.61-.35-.83-.2-.21-.34-.47-.34-.8 0-.7.56-1.25 1.25-1.25h1.5a2.83 2.83 0 0 0 2.84-2.87C14.4 4.25 11.54 1.7 8 1.7z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><circle cx="5.05" cy="6.2" r=".95" fill="currentColor"/><circle cx="7.9" cy="4.55" r=".95" fill="currentColor"/><circle cx="10.75" cy="6.2" r=".95" fill="currentColor"/><circle cx="4.9" cy="9.25" r=".95" fill="currentColor"/></svg>';
const SVG_CLOSE = '<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M3.6 3.6l8.8 8.8M12.4 3.6l-8.8 8.8" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';
const SVG_CHECK = '<svg viewBox="0 0 10 10" width="9" height="9" aria-hidden="true"><path d="M1.7 5.2l2.1 2.1 4.4-4.6" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const SVG_SPARK = '<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M1.6 8.4h2.6l1.6-4.4 3 9 1.5-4.6h4.1" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';

const SHOT_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M8 2.1l5.7 3L8 8.1l-5.7-3z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M2.3 8L8 11l5.7-3M2.3 10.7L8 13.7l5.7-3" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/></svg>';

let modal = null;
let btnTheme = null;
let hexEl = null;
let colorEl = null;
let errorEl = null;
let contrastEl = null;
let closeTimer = 0;
let colorTimer = 0;

function swatchHtml(p) {
  return (
    '<button type="button" class="theme-swatch" data-preset="' + p.id + '" role="radio" aria-checked="false" tabindex="-1"'
    + ' title="' + p.name + ' · ' + p.accent + '" aria-label="' + p.name + ' ' + p.accent + '">'
    + '<span class="theme-dot" style="--sw:' + p.accent + ';--sw2:' + p.accent2 + '" aria-hidden="true"></span>'
    + '<span class="theme-swatch-text"><span class="theme-swatch-name">' + p.name + '</span>'
    + '<span class="theme-swatch-hex">' + p.accent + '</span></span>'
    + '<span class="theme-swatch-check" aria-hidden="true">' + SVG_CHECK + '</span>'
    + '</button>'
  );
}

function modalHtml() {
  return (
    '<div id="theme-modal" class="modal theme-modal" hidden role="dialog" aria-modal="true" aria-labelledby="theme-title">'
    + '<div class="modal-card theme-card" role="document">'
    + '  <div class="modal-head">'
    + '    <div class="modal-title" id="theme-title">界面配置</div>'
    + '    <button class="tool-btn" id="theme-close" type="button" aria-label="关闭界面配置" title="关闭 (Esc)">' + SVG_CLOSE + '</button>'
    + '  </div>'
    + '  <div class="modal-body theme-body">'
    + '    <section class="theme-sec" aria-labelledby="theme-sec-preset">'
    + '      <div class="theme-sec-head"><div class="theme-sec-title" id="theme-sec-preset">主色调</div>'
    + '        <div class="theme-sec-desc">选择一套预设主色调，立即应用到整个界面（波形画布同步重绘）。</div></div>'
    + '      <div class="theme-swatches" id="theme-presets" role="radiogroup" aria-label="主色调预设">' + THEME_PRESETS.map(swatchHtml).join('') + '</div>'
    + '    </section>'
    + '    <section class="theme-sec" aria-labelledby="theme-sec-custom">'
    + '      <div class="theme-sec-head"><div class="theme-sec-title" id="theme-sec-custom">自定义</div>'
    + '        <div class="theme-sec-desc">任意 #rrggbb 强调色；次强调色（选中 / 链接）保持青蓝 ' + DEFAULT_ACCENT2 + '。</div></div>'
    + '      <div class="theme-custom-row">'
    + '        <label class="theme-color-wrap" title="打开取色器"><input type="color" id="theme-custom" value="' + DEFAULT_ACCENT + '" aria-label="自定义主色调（取色器）"></label>'
    + '        <input type="text" id="theme-custom-hex" class="theme-hex" value="' + DEFAULT_ACCENT + '" maxlength="7" spellcheck="false" autocomplete="off" placeholder="#rrggbb" aria-label="自定义主色调（十六进制）" aria-describedby="theme-error theme-contrast">'
    + '        <button type="button" class="btn btn-primary theme-apply" id="theme-custom-apply">应用</button>'
    + '        <span class="theme-contrast" id="theme-contrast" title="强调色文字与面板底色 #0d131b 的 WCAG 对比度（≥ 4.5:1 视为可读）">对比度 —</span>'
    + '      </div>'
    + '      <div class="theme-error" id="theme-error" role="alert" hidden></div>'
    + '    </section>'
    + '    <section class="theme-sec" aria-labelledby="theme-sec-preview">'
    + '      <div class="theme-sec-head"><div class="theme-sec-title" id="theme-sec-preview">预览</div>'
    + '        <div class="theme-sec-desc">按钮、标签、进度条、链接与波形行；链接高亮 = 主强调色，选中 = 次强调色。</div></div>'
    + '      <div class="theme-preview" id="theme-preview" aria-label="主题预览">'
    + '        <div class="theme-preview-top">'
    + '          <span class="theme-preview-kicker">PREVIEW</span>'
    + '          <button type="button" class="btn btn-primary theme-preview-btn" tabindex="-1" aria-hidden="true">添加波形</button>'
    + '          <span class="theme-preview-chip">PASS</span>'
    + '          <span class="theme-preview-link">链接 / 高亮</span>'
    + '          <span class="theme-preview-ico" aria-hidden="true">' + SVG_SPARK + '</span>'
    + '        </div>'
    + '        <div class="theme-preview-bar"><span class="theme-preview-bar-fill"></span></div>'
    + '        <div class="theme-preview-rows" aria-hidden="true">'
    + '          <div class="theme-preview-row is-linked"><span class="theme-preview-row-name">tb.dut.q</span><span class="theme-preview-row-val">8\'h5a</span></div>'
    + '          <div class="theme-preview-row is-selected"><span class="theme-preview-row-name">tb.en</span><span class="theme-preview-row-val">1</span></div>'
    + '          <div class="theme-preview-row"><span class="theme-preview-row-name">clk</span><span class="theme-preview-row-val">0</span></div>'
    + '        </div>'
    + '      </div>'
    + '    </section>'
    + '    <div class="theme-foot">'
    + '      <button class="btn" id="theme-reset" type="button" title="恢复默认翠绿主题">恢复默认（翠绿）</button>'
    + '      <span class="theme-note">主题只保存在本机浏览器（localStorage），刷新后保持；桌面版同样生效。按 <kbd>T</kbd> 随时打开本面板，<kbd>Esc</kbd> 关闭。</span>'
    + '    </div>'
    + '  </div>'
    + '</div>'
    + '</div>'
  );
}

function injectStylesheet() {
  if (document.getElementById('wb-theme-css')) return;
  const link = document.createElement('link');
  link.id = 'wb-theme-css';
  link.rel = 'stylesheet';
  link.href = '/src/theme.css';
  (document.head || document.documentElement).appendChild(link);
}

function injectButton() {
  // v0.10: the top-right palette button (#btn-theme) was removed — the theme
  // settings are opened from the menu bar (视图 → 主色调 / 界面配置…, shortcut T)
  // via window.__wavebridgeTheme.open().  Only bind a button if a host page
  // still provides one.
  const existing = document.getElementById('btn-theme');
  if (existing) {
    btnTheme = existing;
    btnTheme.addEventListener('click', () => {
      if (isModalOpen()) closeModal();
      else openModal();
    });
  }
}

function injectModal() {
  if (document.getElementById('theme-modal')) {
    modal = document.getElementById('theme-modal');
  } else {
    const host = document.createElement('div');
    host.innerHTML = modalHtml();
    modal = host.firstElementChild;
    document.body.appendChild(modal);
  }
  hexEl = document.getElementById('theme-custom-hex');
  colorEl = document.getElementById('theme-custom');
  errorEl = document.getElementById('theme-error');
  contrastEl = document.getElementById('theme-contrast');
  wireModal();
}

function injectHelpRow() {
  const help = document.getElementById('help-modal');
  if (!help) return;
  // Respect a row the lead may already have added to index.html.
  if (help.textContent.includes('界面配置')) return;
  const cols = help.querySelectorAll('.help-col');
  const col = cols[cols.length - 1];
  const list = col && col.querySelector('.help-list');
  if (!list) return;
  const li = document.createElement('li');
  li.innerHTML = '<span>界面配置（主色调）</span><kbd>T</kbd>';
  list.appendChild(li);
}

/* ==========================================================================
 * UI state sync
 * ========================================================================== */

function showError(msg) {
  if (!errorEl || !hexEl) return;
  if (msg) {
    errorEl.textContent = msg;
    errorEl.hidden = false;
    hexEl.classList.add('is-invalid');
    hexEl.setAttribute('aria-invalid', 'true');
  } else {
    errorEl.hidden = true;
    errorEl.textContent = '';
    hexEl.classList.remove('is-invalid');
    hexEl.removeAttribute('aria-invalid');
  }
}

function clearError() { showError(''); }

function syncUI({ inputs = false } = {}) {
  if (!modal) return;
  const current = state.preset;
  modal.querySelectorAll('.theme-swatch').forEach((sw) => {
    const on = sw.dataset.preset === current;
    sw.classList.toggle('is-active', on);
    sw.setAttribute('aria-checked', on ? 'true' : 'false');
    sw.tabIndex = on ? 0 : -1;
  });
  if (inputs) {
    if (colorEl && colorEl.value.toLowerCase() !== state.accent) colorEl.value = state.accent;
    if (hexEl && hexEl.value.trim().toLowerCase() !== state.accent) hexEl.value = state.accent;
  }
  if (contrastEl) {
    const ratio = contrastRatio(state.accent, PANEL_BG);
    contrastEl.textContent = '对比度 ' + ratio.toFixed(1) + ':1';
    contrastEl.classList.toggle('is-low', ratio < MIN_CONTRAST);
    contrastEl.title = '主强调色文字在面板底色 ' + PANEL_BG + ' 上的 WCAG 对比度：'
      + ratio.toFixed(2) + ':1' + (ratio < MIN_CONTRAST ? '（低于 4.5:1，文字可能不够清晰）' : '（≥ 4.5:1）');
  }
}

/* ==========================================================================
 * Open / close + events
 * ========================================================================== */

function isModalOpen() {
  return !!(modal && !modal.hidden);
}

function otherModalOpen() {
  if (document.querySelector('.modal.is-open:not(#theme-modal), .modal:not([hidden]):not(#theme-modal)')) return true;
  if (document.querySelector('.context-menu')) return true;
  const wb = window.__wavebridge;
  if (wb && wb.menubar && wb.menubar.openIndex >= 0) return true;
  return false;
}

function openModal() {
  if (!modal) return;
  clearTimeout(closeTimer);
  clearError();
  syncUI({ inputs: true });
  modal.hidden = false;
  requestAnimationFrame(() => modal.classList.add('is-open'));
  if (btnTheme) {
    btnTheme.classList.add('is-open');
    btnTheme.setAttribute('aria-expanded', 'true');
  }
  setTimeout(() => {
    if (!isModalOpen()) return;
    const cur = modal.querySelector('.theme-swatch.is-active') || modal.querySelector('.theme-swatch');
    if (cur) cur.focus({ preventScroll: true });
  }, 40);
}

function closeModal() {
  if (!modal || modal.hidden) return;
  const active = document.activeElement;
  modal.classList.remove('is-open');
  if (btnTheme) {
    btnTheme.classList.remove('is-open');
    btnTheme.setAttribute('aria-expanded', 'false');
    if (active && modal.contains(active)) btnTheme.focus({ preventScroll: true });
  }
  clearTimeout(closeTimer);
  closeTimer = setTimeout(() => {
    if (!modal.classList.contains('is-open')) modal.hidden = true;
  }, 160);
}

function toggleModal() {
  if (isModalOpen()) closeModal();
  else openModal();
}

function applyHexInput() {
  if (!hexEl) return false;
  const raw = hexEl.value;
  const hex = normalizeHex(raw);
  if (!hex) {
    showError('无效的颜色值：「' + String(raw).trim().slice(0, 24) + '」。请输入 #rrggbb，例如 #ff7a45 或 ff7a45。');
    hexEl.focus();
    return false;
  }
  const ok = setCustomColor(hex);
  hexEl.value = state.accent;
  return ok;
}

function stepPreset(fromId, delta) {
  const idx = Math.max(0, THEME_PRESETS.findIndex((p) => p.id === fromId));
  const n = THEME_PRESETS.length;
  return THEME_PRESETS[(idx + delta + n) % n].id;
}

function wireModal() {
  if (!modal || modal.dataset.wired === '1') return;
  modal.dataset.wired = '1';

  modal.addEventListener('click', (ev) => {
    const t = ev.target instanceof Element ? ev.target : null;
    if (!t) return;
    const sw = t.closest('.theme-swatch');
    if (sw && modal.contains(sw)) {
      setPreset(sw.dataset.preset);
      sw.focus({ preventScroll: true });
      return;
    }
    if (t.closest('#theme-close')) { closeModal(); return; }
    if (t.closest('#theme-custom-apply')) { applyHexInput(); return; }
    if (t.closest('#theme-reset')) { resetTheme(); return; }
  });

  // Swatch radio-group keyboard navigation (← → ↑ ↓ Home End).
  const group = document.getElementById('theme-presets');
  if (group) {
    group.addEventListener('keydown', (ev) => {
      const sw = ev.target instanceof Element ? ev.target.closest('.theme-swatch') : null;
      if (!sw) return;
      let next = null;
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') next = stepPreset(sw.dataset.preset, 1);
      else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') next = stepPreset(sw.dataset.preset, -1);
      else if (ev.key === 'Home') next = THEME_PRESETS[0].id;
      else if (ev.key === 'End') next = THEME_PRESETS[THEME_PRESETS.length - 1].id;
      if (!next) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (setPreset(next)) {
        const el = modal.querySelector('.theme-swatch[data-preset="' + next + '"]');
        if (el) el.focus({ preventScroll: true });
      }
    });
  }

  // Live colour picker (debounced a little so dragging stays smooth).
  if (colorEl) {
    colorEl.addEventListener('input', () => {
      const hex = normalizeHex(colorEl.value);
      if (!hex) return;
      clearTimeout(colorTimer);
      colorTimer = setTimeout(() => {
        if (setCustomColor(hex)) hexEl.value = state.accent;
      }, 30);
    });
  }

  if (hexEl) {
    hexEl.addEventListener('input', () => { if (errorEl && !errorEl.hidden) clearError(); });
    hexEl.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        ev.stopPropagation();
        applyHexInput();
      }
    });
  }

  // Backdrop click closes (pointerdown on the backdrop itself, not the card).
  modal.addEventListener('pointerdown', (ev) => { if (ev.target === modal) closeModal(); });

  // Keys that are handled INSIDE the modal: stop them before app.js's global
  // shortcut handler (document bubble) sees them — otherwise L / ? / / / F
  // would fire behind the dialog.  Escape and T-on-a-button are handled in
  // the capture listener below (they must close the dialog).
  modal.addEventListener('keydown', (ev) => {
    if (ev.key === 'Tab') {
      const items = Array.from(modal.querySelectorAll(
        'button:not([disabled]):not([tabindex="-1"]), input:not([disabled]), [tabindex]:not([tabindex="-1"])'
      )).filter((n) => n.offsetParent !== null);
      if (items.length) {
        const first = items[0];
        const last = items[items.length - 1];
        const now = document.activeElement;
        if (ev.shiftKey && (now === first || !modal.contains(now))) { ev.preventDefault(); last.focus(); }
        else if (!ev.shiftKey && (now === last || !modal.contains(now))) { ev.preventDefault(); first.focus(); }
      }
      ev.stopPropagation();
      return;
    }
    if (isEditable(ev.target)) { ev.stopPropagation(); return; }
    if (ev.key === 'Escape') return; // handled in capture
    if ((ev.key === 't' || ev.key === 'T') && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
      ev.preventDefault();
      ev.stopPropagation();
      closeModal();
      return;
    }
    ev.stopPropagation();
  });
}

/* ==========================================================================
 * Global keyboard: T toggles, Esc closes, other shortcuts are blocked while open
 * (capture phase so app.js's document-level bubble handler never runs first).
 * ========================================================================== */

function onKeydownCapture(ev) {
  if (ev.key === 'Escape') {
    if (!isModalOpen()) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (ev.stopImmediatePropagation) ev.stopImmediatePropagation();
    closeModal();
    return;
  }
  if (!isModalOpen()) {
    if (ev.defaultPrevented || ev.ctrlKey || ev.metaKey || ev.altKey || ev.repeat) return;
    if (ev.key !== 't' && ev.key !== 'T') return;
    if (isEditable(ev.target)) return;
    if (otherModalOpen()) return;
    ev.preventDefault();
    ev.stopPropagation();
    openModal();
    return;
  }
  // Modal is open.  Events inside the dialog reach their target and are then
  // stopped by the modal's own bubble listener; anything outside (body, top
  // bar, …) is swallowed here so no global shortcut fires behind the dialog.
  const inside = ev.target instanceof Node && modal.contains(ev.target);
  if (inside) return;
  if (ev.key === 'Tab') return;
  if (ev.key === 't' || ev.key === 'T') {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) { ev.stopImmediatePropagation(); return; }
    ev.preventDefault();
    ev.stopImmediatePropagation();
    closeModal();
    return;
  }
  if (ev.stopImmediatePropagation) ev.stopImmediatePropagation();
}

/* ==========================================================================
 * Debug / e2e hook + bootstrap
 * ========================================================================== */

window.__wavebridgeTheme = {
  get current() { return apiCurrent(); },
  set(id) { return setPreset(id); },
  setCustom(hex) { return setCustomColor(hex); },
  reset() { return resetTheme(); },
  presets() { return THEME_PRESETS.map((p) => ({ ...p })); },
  open() { openModal(); },
  close() { closeModal(); },
  toggle() { toggleModal(); },
  storageKey: THEME_STORAGE_KEY,
  eventName: THEME_EVENT,
};

let booted = false;
function initThemeUI() {
  if (booted) return;
  booted = true;
  injectStylesheet();
  injectButton();
  injectModal();
  injectHelpRow();
  // If a help row is injected later by the shell, try again once the app is up.
  window.addEventListener('load', () => { try { injectHelpRow(); } catch { /* ignore */ } }, { once: true });
  syncUI({ inputs: true });
  document.addEventListener('keydown', onKeydownCapture, true);
}

/* Apply the saved theme immediately (before the first paint / before app.js
 * wires anything) so a reload never flashes the default emerald colours. */
(function bootTheme() {
  state = loadState();
  const root = document.documentElement;
  if (root) {
    const vars = computeVars();
    for (const [name, value] of Object.entries(vars)) root.style.setProperty(name, value);
    root.dataset.theme = state.preset;
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initThemeUI, { once: true });
  } else {
    initThemeUI();
  }
})();
