// WaveBridge — v0.16.0: UI language support.
//
// Language files live in the `language/` folder next to the app (exe) / repo
// root / ~/.wavebridge/languages — plain JSON, see language/zh-CN.json.
// Keys are the zh-CN source strings; values are the translation. Missing keys
// fall back to the original text, so partial translations still work.
//
// The chosen language is stored server-side (~/.wavebridge/preferences.json
// via POST /api/language/select) so every viewer port / the desktop exe share it.

let current = 'zh-CN';
let strings = {};
let languages = [];

export function t(text, fallback) {
  const v = strings[text];
  if (v === undefined || v === null) return fallback === undefined ? text : fallback;
  return v;
}

export function currentLanguage() { return current; }
export function languageList() { return languages.slice(); }

export async function initI18n(api) {
  try {
    const d = await api.languages();
    languages = Array.isArray(d.languages) ? d.languages : [];
    current = d.current || 'zh-CN';
    if (current !== 'zh-CN') {
      try {
        const L = await api.language(current);
        strings = (L && L.strings) || {};
      } catch { strings = {}; }
    }
  } catch { /* language API missing → stay Chinese */ }
  try {
    window.__wbLang = { code: current, languages: languages.slice() };
    if (current !== 'zh-CN') document.documentElement.lang = current;
  } catch { /* ignore */ }
  return current;
}

/** Persist a language choice and reload so every panel is rebuilt. */
export async function selectLanguage(api, code) {
  try {
    const r = await api.languageSelect(code);
    if (r && r.ok) { location.reload(); return true; }
    if (r && r.error) window.alert(r.error);
  } catch (e) { /* ignore */ }
  return false;
}

/** Translate a menu tree (label → t(label)); recurses children. */
export function translateMenus(menus) {
  if (current === 'zh-CN' || !Array.isArray(menus)) return menus;
  return menus.map((m) => {
    const out = Object.assign({}, m);
    if (typeof out.label === 'string') out.label = t(out.label);
    if (Array.isArray(out.children)) out.children = translateMenus(out.children);
    if (Array.isArray(out.items)) out.items = translateMenus(out.items);
    return out;
  });
}

const STATIC_IDS = [
  'btn-source-files', 'btn-source-close-all',
  'btn-source-edit', 'btn-source-save', 'btn-source-cancel', 'btn-source-empty-open',
  'btn-source-copy', 'btn-clear-waves',
];

/**
 * Translate the fixed chrome labels (panel titles, dock tabs, toolbar buttons).
 * Only exact matches from the language file are replaced, so unknown/new UI
 * text falls back to Chinese instead of disappearing.
 */
export function applyStaticI18n(root = document) {
  if (current === 'zh-CN' || !root) return;
  const swap = (el) => {
    if (!el) return;
    const raw = (el.textContent || '').trim();
    if (raw && Object.prototype.hasOwnProperty.call(strings, raw)) {
      const val = strings[raw];
      if (val && val !== raw) el.textContent = val;
    }
  };
  for (const id of STATIC_IDS) swap(root.getElementById ? root.getElementById(id) : root.querySelector('#' + id));
  root.querySelectorAll('.dock-tab-label').forEach(swap);
  root.querySelectorAll('[data-i18n]').forEach(swap);
  root.querySelectorAll('.panel-title').forEach((pt) => {
    for (const child of Array.from(pt.children)) {
      if (child.children && child.children.length) continue;   // icon / count pill
      swap(child);
    }
  });
}


/* ==========================================================================
 * v0.17.0: DOM-level auto translation.
 *
 * Most panels/context menus build their DOM with Chinese literals directly.
 * Instead of touching every call site, translate the rendered DOM: text nodes
 * and the user-visible attributes (title / placeholder / aria-label /
 * data-tip) are mapped through the same language file, and a MutationObserver
 * keeps translating nodes re-rendered later (context menus, toasts, sheets…).
 * Unknown/partial strings simply stay Chinese.
 * ========================================================================== */

const ATTRS = ['title', 'placeholder', 'aria-label', 'data-tip'];
const DAY = 86400000;
let _norm = null;
let _observer = null;
let _domActive = false;

function _nk(s) { return String(s == null ? '' : s).replace(/\s+/g, ' ').trim(); }

function _ensureNorm() {
  if (_norm) return;
  _norm = {};
  for (const k of Object.keys(strings)) {
    const v = strings[k];
    if (typeof v !== 'string' || !v) continue;
    const a = _nk(k), b = _nk(v);
    if (a && a !== b) _norm[a] = b;
  }
}

/** Dynamic templates (names / numbers) → English. */
const _PATTERNS = [
  [/^添加 (tb[\w.]+)$/, 'Add $1'],
  [/^手动$/, 'Manual'],
  [/^实例数 · 信号数（点击 ＋ 可添加该实例下全部信号）；另有 (\d+) 个源码模块不在当前 top 的实例层级内（仅源码行，可双击看源码 \/ 右键设为 top）$/, 'Instance count · signal count; plus $1 source modules outside the current top hierarchy (source-only rows: double-click to view, right-click to set as top)'],
  [/^(.+) · (\d+) 个 RTL 文件 · top (.+?)(?: · exit (\d+))?$/, (m, p1, p2, p3, p4) => `${p1 === '手动项目' ? 'Manual project' : p1} · ${p2} RTL files · top ${p3}${p4 ? ' · exit ' + p4 : ''}`],
  [/^已打开 \/ 可用源文件数（共 (\d+) 个；默认不自动打开，双击层级实例 \/ 点击波形行 \/ 源文件 ▾ 按需打开）$/, 'Opened / available source files ($1 total; nothing auto-opens — double-click a hierarchy instance, a waveform row, or Files ▾)'],
  [/^(.+) · 仅源码模块（不在当前 top 的实例层级内） · (\d+) 个信号(?: 双击打开 (.+?))?(?: 右键可设为 top 模块)?$/, (m, p1, p2, p3) => `${p1} · source-only module (outside the current top hierarchy) · ${p2} signals${p3 ? ' — double-click to open ' + p3 : ''}`],
  [/^在源文件列表中，但不在当前 top 的实例层级内（未实例化，或属于其它模块）— 双击看源码，右键可设为 top$/, 'In the source list but outside the current top hierarchy (not instantiated, or belongs to another module) — double-click to view source, right-click to set as top'],
  [/^主强调色文字在面板底色 (.+) 上的 WCAG 对比度：(.+)（≥ (.+)）$/, 'Primary accent text on panel background $1: WCAG contrast $2 (≥ $3)'],
  [/^自动（(.+)）$/, 'Auto ($1)'],
  [/^添加 (.+) 下全部信号（(\d+)）到波形$/, 'Add all signals under $1 to waveform ($2)'],
  [/^添加 (.+) 下全部信号$/, 'Add all signals under $1'],
  [/^打开模块 (.+) 的定义 (.+)$/, 'Open definition of module $1 ($2)'],
  [/^打开模块 (.+) 的源码$/, 'Open source of module $1'],
  [/^✓ top「(.+)」已定义（(.+)）$/, '✓ top "$1" is defined ($2)'],
  [/^当前 top 模块：(.+)（层级显示它的 (\d+) 个实例；在 项目设置… 或右键实例可改）$/, 'Current top module: $1 (shows its $2 instance(s); change it in Project settings… or right-click an instance)'],
  [/^可用 · (.+)$/, 'Available · $1'],
  [/^未找到（缺 (.+)）$/, 'Not found (missing $1)'],
  [/^设置文件：(.+)$/, 'Settings file: $1'],
  [/^对比度 (.+)$/, 'Contrast $1'],
  [/^(.+) · 仅源码模块（不在当前 top 的实例层级内） · (\d+) 个信号$/, '$1 · source-only module (outside the current top hierarchy) · $2 signals'],
  [/^(.+) · 仅实例（VCD scope 去重） · (\d+) 个信号 双击打开该实例中第一个可定位信号的源码$/, '$1 · instances only (VCD scope dedup) · $2 signals — double-click to open the first locatable signal'],
  [/^(.+), 仅源码模块（不在当前 top 的实例层级内）, (\d+) 个信号, 双击打开模块定义$/, '$1, source-only module (outside the current top hierarchy), $2 signals, double-click to open the definition'],
  [/^(.+), 仅实例（scope 去重）, (\d+) 个信号$/, '$1, instances only (scope dedup), $2 signals'],
  [/^(.+), 实例 (.*), (\d+) 个信号, 双击打开模块定义(, 当前 top 模块)?$/, (m, p1, p2, p3, p4) => `${p1}, instance ${p2}, ${p3} signals, double-click to open the definition${p4 ? ', current top module' : ''}`],
  // tree row title (multi-line collapsed): path · module · N 个信号 [双击打开 loc] [点击箭头… · ＋ …] [★ 当前 top 模块（层级根）]
  [/^(.+) · (.+) · (\d+) 个信号 双击打开 (.+?)(?: 点击箭头(折叠|展开) · ＋ 添加该实例下全部信号)?(?: ★ 当前 top 模块（层级根）)?$/, (m, p1, p2, p3, p4, p5) =>
      `${p1} · ${p2} · ${p3} signals — double-click to open ${p4}${p5 ? ' · click the arrow to ' + (p5 === '折叠' ? 'collapse' : 'expand') + ' · ＋ adds all signals of this instance' : ''}${/当前 top 模块/.test(m) ? ' · ★ current top module (hierarchy root)' : ''}`],
  [/^双击打开 (.+)$/, 'Double-click to open $1'],
  [/^双击打开该实例中第一个可定位信号的源码$/, 'Double-click to open the first locatable signal of this instance'],
  [/^双击定位到该实例中第一个可定位的信号$/, 'Double-click to locate the first locatable signal of this instance'],
  [/^点击箭头(折叠|展开) · ＋ 添加该实例下全部信号$/, (m, p1) => `Click the arrow to ${p1 === '折叠' ? 'collapse' : 'expand'} · ＋ adds all signals of this instance`],
  [/^★ 当前 top 模块（层级根）$/, '★ Current top module (hierarchy root)'],
  [/^★ 当前 top 模块（仅源码：未在仿真层级中实例化）$/, '★ Current top module (source only: not instantiated in this simulation hierarchy)'],
  [/^右键可设为 top 模块$/, 'Right-click to set as top module'],
  [/^⚠ 缺少这个 module 的源码（被实例化，但源码列表里没有它的 module 定义）$/, '⚠ Missing source for this module (instantiated, but no module definition in the source list)'],
  [/^1 tick = (\S+)；范围 0\.\.(\d+) ticks$/, '1 tick = $1; range 0..$2 ticks'],
  [/^(.+) 个源码模块不在当前 top 的实例层级内（仅源码行，可双击看源码 \/ 右键设为 top）$/, '$1 source modules are outside the current top hierarchy (source-only rows; double-click to view, right-click to set as top)'],
  [/^复制信号层级：(.+)$/, 'Copy signal hierarchy: $1'],
  [/^复制信号层级（全部 (\d+) 个）$/, 'Copy signal hierarchy (all $1)'],
  [/^已复制信号层级：(.+)$/, 'Signal hierarchy copied: $1'],
  [/^已复制源码路径：(.+)$/, 'Source path copied: $1'],
  [/^已复制层级路径：(.+)$/, 'Hierarchy path copied: $1'],
  [/^复制失败，请手动复制：(.+)$/, 'Copy failed, please copy manually: $1'],
  [/^复制失败：(.+)$/, 'Copy failed: $1'],
  [/^(.+)  ·  (\d+) 个信号层级$/, '$1 · $2 signal hierarchies'],
  // v0.24.0: module instantiation name (source view → jump to module definition)
  [/^双击跳转到模块 (.+) 的定义（(.+):(\d+)）$/, 'Double-click to jump to the definition of module $1 ($2:$3)'],
  [/^双击跳转到模块 (.+) 的定义（未找到定义位置）$/, 'Double-click to jump to the definition of module $1 (definition location unknown)'],
  [/^模块 (.+) 的实例化（实例 (.+)）；双击跳转到模块定义 (.+):(\d+)$/, 'Instantiation of module $1 (instance $2); double-click to jump to the module definition $3:$4'],
  [/^模块 (.+) 的实例化；双击跳转到模块定义 (.+):(\d+)$/, 'Instantiation of module $1; double-click to jump to the module definition $2:$3'],
  // v0.29.0: module name double-click now jumps to the INSTANTIATION site(s)
  [/^双击跳转到模块 (.+) 的实例化位置 · 模块 (.+)（定义 (.+):(\d+)）$/, 'Double-click to jump to an instantiation site of module $1 (definition $3:$4)'],
  [/^双击跳转到模块 (.+) 的实例化位置（未找到定义位置）$/, 'Double-click to jump to an instantiation site of module $1 (definition location unknown)'],
  [/^双击跳转到模块 (.+) 的实例化位置（定义 (.+):(\d+)）$/, 'Double-click to jump to an instantiation site of module $1 (definition $2:$3)'],
  [/^模块 (.+) 的实例化；双击跳转到实例化位置（定义 (.+):(\d+)）$/, 'Instantiation of module $1; double-click to jump to its instantiation site(s) (definition $2:$3)'],
  [/^模块 (.+) 的实例化；双击跳转到实例化位置$/, 'Instantiation of module $1; double-click to jump to its instantiation site(s)'],
  [/^模块 (.+) 的定义；双击跳转到实例化位置$/, 'Definition of module $1; double-click to jump to its instantiation site(s)'],
  [/^模块 (.+) 的实例化位置$/, 'Instantiation sites of module $1'],
  [/^未找到模块 (.+) 的定义（可能源码不在本次编译列表中）$/, 'Definition of module $1 not found (its source may not be part of this compilation)'],
  [/^无法打开模块 (.+) 的定义：(.+) 不在本次运行的源文件列表中$/, 'Cannot open the definition of module $1: $2 is not in the source list of this run'],
  [/^已复制模块名：(.+)$/, 'Module name copied: $1'],
];

/** Look up a rendered zh string → English (exact, pattern, or numbers as #). */
export function translateText(raw) {
  if (typeof raw !== 'string' || !/[\u4e00-\u9fff]/.test(raw)) return null;
  _ensureNorm();
  const key = _nk(raw);
  if (!key) return null;
  if (Object.prototype.hasOwnProperty.call(_norm, key)) return _norm[key];
  for (const [re, rep] of _PATTERNS) {
    if (re.test(key)) {
      const m = key.match(re);
      const v = typeof rep === 'function' ? rep(...m) : key.replace(re, rep);
      if (typeof v === 'string' && !/[\u4e00-\u9fff]/.test(v)) return v;
    }
  }
  // dynamic counts: "3 行" / "已选 2 行" → keys stored with # placeholders
  const dkey = key.replace(/\d+/g, '#');
  if (dkey !== key && Object.prototype.hasOwnProperty.call(_norm, dkey)) {
    const nums = key.match(/\d+/g) || [];
    let i = 0;
    return _norm[dkey].replace(/#/g, () => (i < nums.length ? nums[i++] : '#'));
  }
  return null;
}

const _SKIP = 'textarea, script, style, pre, code, .xterm, .code-line, #wave-canvas, [data-no-i18n]';
const _ATTR_SKIP = '.xterm, .code-line, [data-no-i18n]';

function _skipEl(el) {
  if (!el || el.nodeType !== 1) return true;
  try {
    if (el.closest(_SKIP)) return true;
    if (el.closest('#code-view') && !el.closest('.code-empty')) return true;
  } catch { return true; }
  return false;
}

function _textNode(n) {
  if (!n || n.nodeType !== 3) return;
  const p = n.parentElement;
  if (!p || _skipEl(p)) return;
  const raw = n.nodeValue || '';
  const v = translateText(raw);
  if (v === null) return;
  const lead = (raw.match(/^\s*/) || [''])[0];
  const trail = (raw.match(/\s*$/) || [''])[0];
  const next = lead + v + trail;
  if (next !== raw) n.nodeValue = next;
}

function _attr(el, name) {
  if (!el || el.nodeType !== 1) return;
  try { if (el.closest(_ATTR_SKIP)) return; } catch { return; }
  const raw = el.getAttribute(name);
  if (!raw || !/[\u4e00-\u9fff]/.test(raw)) return;
  const v = translateText(raw);
  if (v !== null && v !== raw) el.setAttribute(name, v);
}

function _tree(root) {
  if (!root) return;
  if (root.nodeType === 3) { _textNode(root); return; }
  if (root.nodeType !== 1) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
  let n;
  while ((n = walker.nextNode())) _textNode(n);
  if (root.nodeType === 1) {
    for (const a of ATTRS) _attr(root, a);
    root.querySelectorAll('*').forEach((el) => { for (const a of ATTRS) _attr(el, a); });
  }
}

/** Translate the current DOM and keep watching for re-rendered nodes. */
export function startDomI18n(root = document.body) {
  if (_domActive || current === 'zh-CN' || !root) return;
  _domActive = true;
  _ensureNorm();
  _tree(root);
  try {
    _observer = new MutationObserver((muts) => {
      for (const m of muts) {
        if (m.type === 'childList') {
          m.addedNodes.forEach((n) => {
            if (n.nodeType === 1) _tree(n);
            else if (n.nodeType === 3) _textNode(n);
          });
        } else if (m.type === 'characterData') {
          _textNode(m.target);
        } else if (m.type === 'attributes' && m.attributeName) {
          _attr(m.target, m.attributeName);
        }
      }
    });
    _observer.observe(root, { childList: true, subtree: true, characterData: true,
                             attributes: true, attributeFilter: ATTRS });
  } catch { /* ignore */ }
}
