// WaveBridge viewer — v0.11 hover usage tips.
//
// Elements carrying [data-tip] get a delayed (~450ms) custom tooltip rendered
// in a single fixed-position layer (#help-tip, role=tooltip) appended to
// <body>.  The text is plain text (data-tip, "\n" = line break, textContent
// only — never innerHTML), so it is safe for arbitrary user-facing copy.
//
//   hover / mouseover on [data-tip]  → show after 450ms
//   pointer over the tip itself      → stays open (pointer-events:auto)
//   mouseout / focusout              → hide after 200ms unless back on target/tip
//   mousedown, scroll (capture), Esc, window blur, resize → hide immediately
//   focusin on a [data-tip] element  → show immediately (keyboard / touch)
//
// The module is optional: app.js imports it dynamically and a failure here
// must never affect the workbench.  It injects its own stylesheet
// (/src/helptip.css, same-origin) and is idempotent: calling initHelpTips()
// more than once is safe.
//
// Built-in defaults fill in data-tip for dynamic controls the static HTML does
// not carry (dock tabs, zoom / fit / clear, source tools …).  Existing
// data-tip attributes — including the ones index.html ships for the panel
// titles and top-bar buttons — are never overwritten.
//
// API:  export function initHelpTips()
//       window.__wavebridgeHelpTips = { showFor(el), hide(), isOpen() }

const CSS_HREF = '/src/helptip.css';
const TIP_ID = 'help-tip';
const SHOW_DELAY = 450;
const HIDE_DELAY = 200;
const GAP = 8;          // px between the anchor and the tip
const EDGE = 8;         // px kept clear from the viewport edge

const BUILTIN_TIPS = [
  ['#tree-panel .panel-title', '层级（只显示设计实例）\n· 双击实例 / 模块徽标：打开源码并定位\n· 单击选中：显示该实例信号\n· ＋：添加该层级全部信号\n· /：搜索实例'],
  ['#source-panel .panel-title', '源码（按需打开）\n· 拖拽 token 到波形（Alt+拖拽改选来源实例）\n· Ctrl+点击 token：添加全部实例\n· 双击 token：跳到当前游标数据的赋值来源；Shift+双击看全部出处\n· 点击波形行：跳到声明\n· 「编辑」：实时语法高亮，Ctrl+S 保存，Esc 取消'],
  ['.wave-head .panel-title', '波形\n· 单击行：跳到源码声明\n· 双击行名：多 bit 展开 / 折叠位；1-bit 行跳到数据来源\n· Ctrl+点击行：多选 → 右键批量设置进制 / 符号 / 模拟 / 偏移 / 隐藏 / 移除，或「逻辑运算」\n· 右键行：搜索数值、逻辑运算、进制、模拟、偏移…\n· 滚轮滚动 · Ctrl+滚轮缩放 · 拖拽平移 · 左键 A 游标 · 中键 B 游标'],
  ['#btn-side', '终端 / AI 助手侧边栏\n打开即在本机项目目录自动启动 PowerShell；可运行命令或 AI agent CLI；关闭侧栏进程不结束，重开仍是同一会话。'],
  ['#btn-help', '快捷键与完整操作指南\n点击或按 ? 打开；悬停界面元素约半秒也会显示用法提示。'],
  ['#btn-dock-collapse', '收起 / 展开底部面板\n收起后只保留 30px 的标签条；再点一次恢复波形 / 日志 / 编译 / 信号追踪。'],
  ['#btn-zoom-in', '放大波形\n以当前视图中心为锚放大（也可 Ctrl+滚轮上 / +）。'],
  ['#btn-zoom-out', '缩小波形\n以当前视图中心为锚缩小（也可 Ctrl+滚轮下 / -）。'],
  ['#btn-fit', '适应全部范围 (F)\n把整段仿真时间缩放到当前波形宽度内。'],
  ['#btn-clear-waves', '清空全部波形行\n只清空当前视图中的信号，不会修改源码或波形文件。'],
  ['#btn-source-edit', '编辑当前源文件\n编辑时实时语法高亮（任意行数）；Tab 缩进 2 空格；Ctrl+S 保存；Esc 取消。'],
  ['#btn-source-save', '保存当前源文件（Ctrl+S）\n原子写盘并重建代码索引。'],
  ['#btn-source-cancel', '取消编辑\n放弃未保存的修改并恢复原文（Esc）。'],
  ['#btn-source-copy', '复制当前文件相对路径\n便于在终端 / 脚本里引用该文件。'],
  ['#btn-source-files', '打开任意源文件\n只打开选中的文件（不会自动打开全部）；package / interface 等没有实例层级的文件也在这里。'],
  ['#btn-source-close-all', '关闭全部源码标签页\n不会删除任何文件。'],
  ['#btn-tree-expand', '展开全部层级\n展开当前树中的全部实例节点。'],
  ['#btn-tree-collapse', '折叠全部层级\n只保留顶层节点。'],
  ['#dock-tab-wave', '波形视图\n单击行：跳到源码声明；双击行名：多 bit 展开 / 折叠位，1-bit 行跳到数据来源。Ctrl+点击行：多选后右键批量配置，或用「逻辑运算」。'],
  ['#dock-tab-log', '仿真日志 / UVM 报告\n显示完整日志（不限行数）；可按错误 / 警告过滤、子串搜索。'],
  ['#dock-tab-compile', '编译 / 构建日志与报错\n显示完整编译输出；点击带位置的告警可跳到源码行。'],
  ['#dock-tab-trace', '信号追踪\n当前游标数据对应的源码来源（数据感知追踪）；可在此切换候选来源或查看全部出处。'],
  ['#split-tree', '拖动调整「层级」与「源码」宽度\n双击恢复默认；聚焦后 ← / → 微调。'],
  ['#split-main', '拖动调整上排与波形高度\n双击恢复默认；聚焦后 ↑ / ↓ 微调。'],
  ['#split-labels', '拖动调整波形信号列宽度\n双击恢复默认；聚焦后 ← / → 微调（Shift 加速）。'],
  ['#time-unit-select', '显示时间单位（自动 / ps / ns / us / ms / s）\n只换算显示，不改变内部 tick、缩放与游标计算。'],
  ['#tree-search', '搜索实例 / 模块 / 路径\n按 / 快速聚焦；匹配项会在树中高亮定位。'],
  ['#wave-empty .empty-title', '还没有添加信号\n· 从左侧「层级」点实例的 ＋ 添加该层级全部信号\n· 从上方「源码」拖拽 token 到波形\n· 点击下面的建议芯片'],
  ['#wave-empty .empty-suggest', '快捷添加\n点击任一建议芯片即可把常用信号（时钟 / 复位 / 数据）加入波形。'],
  ['#wave-empty .empty-art', '把信号拖到这里\n从「源码」或「层级」拖拽信号到波形区即可开始。'],
];

/** @type {null | {root:HTMLElement, tip:HTMLElement}} */
let state = null;
let inited = false;
let readyHooked = false;
let tip = null;
let currentTarget = null;
let showTimer = 0;
let hideTimer = 0;
let describedByAdded = false;
// v0.11 (shell11): anchor that was just pressed.  Its tip is dismissed on
// mousedown and must not pop back while the pointer still rests on it — e.g.
// clicking #btn-side opens the terminal right under the tip, which would
// otherwise cover the terminal header buttons.  Cleared when the pointer
// leaves the anchor (or on keyboard focus).
let suppressTarget = null;

function injectCss() {
  if (typeof document === 'undefined' || !document.head) return;
  if (document.querySelector(`link[data-wb-css="${CSS_HREF}"]`)) return;
  if (document.querySelector(`link[rel="stylesheet"][href="${CSS_HREF}"]`)) return;
  const link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = CSS_HREF;
  link.dataset.wbCss = CSS_HREF;
  document.head.appendChild(link);
}

function ensureTip() {
  if (tip && tip.isConnected) return tip;
  tip = document.getElementById(TIP_ID);
  if (!tip) {
    tip = document.createElement('div');
    tip.id = TIP_ID;
    tip.className = 'help-tip';
    tip.setAttribute('role', 'tooltip');
    tip.setAttribute('aria-hidden', 'true');
    // The tip is plain text: data-tip is written with textContent only.
    (document.body || document.documentElement).appendChild(tip);
    tip.addEventListener('mouseenter', () => { clearTimeout(hideTimer); hideTimer = 0; });
    tip.addEventListener('mouseleave', (ev) => {
      const to = ev.relatedTarget;
      if (to && currentTarget && currentTarget.contains(to)) return;
      scheduleHide(HIDE_DELAY);
    });
  }
  return tip;
}

function tipOpen() {
  return !!(tip && tip.classList.contains('is-open'));
}

function clearTimers() {
  if (showTimer) { clearTimeout(showTimer); showTimer = 0; }
  if (hideTimer) { clearTimeout(hideTimer); hideTimer = 0; }
}

function positionTip(target) {
  if (!tip || !target || !target.isConnected) return;
  const r = target.getBoundingClientRect();
  const tr = tip.getBoundingClientRect();
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;
  const tw = tr.width || tip.offsetWidth;
  const th = tr.height || tip.offsetHeight;
  // preferred: centred below the target
  let left = r.left + r.width / 2 - tw / 2;
  let top = r.bottom + GAP;
  let placement = 'bottom';
  if (top + th > vh - EDGE) {
    // flip above when there is more room there (or simply when it does not fit)
    const above = r.top - GAP - th;
    if (above >= EDGE) { top = above; placement = 'top'; }
    else { top = Math.max(EDGE, vh - EDGE - th); placement = 'bottom'; }
  }
  if (top < EDGE) top = EDGE;
  // horizontal clamp
  if (left + tw > vw - EDGE) left = vw - EDGE - tw;
  if (left < EDGE) left = EDGE;
  if (tw > vw - EDGE * 2) left = EDGE;
  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.round(top)}px`;
  tip.dataset.placement = placement;
  tip.dataset.for = target.id || '';
}

function readTip(target) {
  if (!target || !target.getAttribute) return '';
  const raw = target.getAttribute('data-tip');
  if (!raw) return '';
  return String(raw).replace(/\r\n?/g, '\n').trim();
}

function showFor(target, { immediate = false, keyboard = false } = {}) {
  if (!target || !target.getAttribute) return false;
  const text = readTip(target);
  if (!text) return false;
  const el = ensureTip();
  clearTimers();
  currentTarget = target;
  el.textContent = text;
  el.classList.add('is-open');
  el.setAttribute('aria-hidden', 'false');
  el.style.pointerEvents = 'none';
  // aria-describedby: remember whether we added it so we can clean up
  if (target.setAttribute) {
    const cur = target.getAttribute('aria-describedby') || '';
    const parts = cur.split(/\s+/).filter(Boolean);
    if (!parts.includes(TIP_ID)) {
      target.setAttribute('aria-describedby', (cur ? cur + ' ' : '') + TIP_ID);
      describedByAdded = true;
    } else {
      describedByAdded = false;
    }
  }
  positionTip(target);
  // keep `immediate`/`keyboard` semantics at the call sites; re-position after
  // the opacity transition starts (layout is already final, this is a safety
  // net for late web-font / zoom changes).
  requestAnimationFrame(() => { if (currentTarget === target && tipOpen()) positionTip(target); });
  return true;
}

function hide() {
  clearTimers();
  if (tip) {
    tip.classList.remove('is-open');
    tip.setAttribute('aria-hidden', 'true');
    tip.style.left = '-9999px';
    tip.style.top = '-9999px';
    tip.removeAttribute('data-placement');
  }
  if (currentTarget) {
    if (describedByAdded || (currentTarget.getAttribute && (currentTarget.getAttribute('aria-describedby') || '').split(/\s+/).includes(TIP_ID))) {
      const cur = currentTarget.getAttribute('aria-describedby') || '';
      const rest = cur.split(/\s+/).filter((p) => p && p !== TIP_ID).join(' ');
      if (rest) currentTarget.setAttribute('aria-describedby', rest);
      else currentTarget.removeAttribute('aria-describedby');
    }
  }
  describedByAdded = false;
  currentTarget = null;
}

function scheduleShow(target) {
  clearTimers();
  if (currentTarget === target && tipOpen()) return;
  showTimer = setTimeout(() => {
    showTimer = 0;
    if (currentTarget !== target) return;
    if (menuOpen()) return;   // never cover an open dropdown / context menu
    showFor(target);
  }, SHOW_DELAY);
}

function scheduleHide(delay = HIDE_DELAY) {
  if (!currentTarget && !tipOpen()) return;
  clearTimeout(hideTimer);
  hideTimer = setTimeout(() => {
    hideTimer = 0;
    // mouse may have moved onto the tip or back onto the target
    if (tip && tip.matches && tip.matches(':hover')) return;
    if (currentTarget && currentTarget.matches && currentTarget.matches(':hover')) return;
    hide();
  }, delay);
}

function closestTipTarget(node) {
  if (!node || node.nodeType !== 1) return null;
  try { return node.closest('[data-tip]'); } catch { return null; }
}

function isWithinTip(node) {
  if (!tip || !node || !node.nodeType) return false;
  return node === tip || (typeof tip.contains === 'function' && tip.contains(node));
}

/* --------------------------------- events -------------------------------- */

function onMouseOver(ev) {
  const t = ev.target;
  if (isWithinTip(t)) return;
  const target = closestTipTarget(t);
  if (!target) return;
  const text = readTip(target);
  if (!text) return;
  if (target === suppressTarget) return;
  if (target === currentTarget) {
    // re-entered the same target (e.g. from the tip): cancel a pending hide
    if (hideTimer) { clearTimeout(hideTimer); hideTimer = 0; }
    return;
  }
  clearTimers();
  hide();
  currentTarget = target;           // remember the pending target so mouseout can cancel
  scheduleShow(target);
}

function onMouseOut(ev) {
  const from = ev.target;
  const to = ev.relatedTarget;
  if (isWithinTip(from)) {
    if (to && currentTarget && currentTarget.contains(to)) {
      if (hideTimer) { clearTimeout(hideTimer); hideTimer = 0; }
      return;
    }
    scheduleHide(HIDE_DELAY);
    return;
  }
  const target = closestTipTarget(from);
  if (!target) return;
  if (target === suppressTarget) {
    // pointer moved off the just-pressed anchor → hover tips work again
    if (!to || !target.contains(to)) suppressTarget = null;
    return;
  }
  if (to && target.contains(to)) return;
  if (to && isWithinTip(to)) { if (hideTimer) { clearTimeout(hideTimer); hideTimer = 0; } return; }
  if (target !== currentTarget) return;
  if (showTimer) { clearTimeout(showTimer); showTimer = 0; currentTarget = null; return; }
  scheduleHide(HIDE_DELAY);
}

function menuOpen() {
  // v0.11 fix: a hover tip shown from a mouse-focused button used to sit right
  // on top of the dropdown / context menu that the click had just opened.
  try {
    return !!document.querySelector('.context-menu, .menubar-dropdown, .menubar-sub, .src-file-menu, #src-file-menu, .candidate-menu, .modal.is-open');
  } catch { return false; }
}

function onFocusIn(ev) {
  if (isWithinTip(ev.target)) return;
  const t = ev.target;
  // v0.11 fix: focusing a text field (search box, tree filter, inputs) must NOT
  // pop a tip — it would sit right on top of the list/tree you are typing to filter.
  try {
    if (t && t.closest && t.closest('input, textarea, select, [contenteditable="true"]')) return;
  } catch { /* ignore */ }
  const target = closestTipTarget(t);
  if (!target) return;
  // Only keyboard focus (:focus-visible) opens the tip immediately; a mouse
  // click focuses the button too, but must not pop a tip under the cursor.
  let keyboard = true;
  try { keyboard = !!ev.target.matches(':focus-visible'); } catch { keyboard = true; }
  if (!keyboard || menuOpen()) return;
  if (target === suppressTarget) suppressTarget = null;
  if (readTip(target)) showFor(target, { immediate: true, keyboard: true });
}

function onFocusOut(ev) {
  const target = closestTipTarget(ev.target);
  if (!target) return;
  const to = ev.relatedTarget;
  if (to && (target.contains(to) || isWithinTip(to))) return;
  scheduleHide(120);
}

function onKeyDown(ev) {
  if (ev.key === 'Escape' || ev.key === 'Esc') hide();
}

function onScroll(ev) {
  if (isWithinTip(ev.target)) return;
  hide();
}

function onBlur() { hide(); }
function onResize() { hide(); }
function onPointerDown(ev) {
  // Any press dismisses the tip.  If it landed on an anchor, remember it so
  // the delayed hover tip does not reopen while the pointer stays on it.
  if (isWithinTip(ev.target)) { hide(); return; }
  const anchor = closestTipTarget(ev.target);
  suppressTarget = anchor || null;
  hide();
}

function watchMenus() {
  try {
    const mo = new MutationObserver(() => { if (menuOpen()) hide(); });
    mo.observe(document.body, { childList: true, subtree: true });
  } catch { /* ignore */ }
}

/* ----------------------------- built-in tips ----------------------------- */

/** Fill data-tip on dynamic controls that do not ship one (never overwrites). */
export function applyDefaultTips(root = document) {
  if (!root || typeof root.querySelectorAll !== 'function') return 0;
  let added = 0;
  for (const [sel, text] of BUILTIN_TIPS) {
    let nodes;
    try { nodes = root.querySelectorAll(sel); } catch { continue; }
    for (const n of nodes) {
      if (!n || n.hasAttribute('data-tip')) continue;
      // A visible, already-labelled element is still a useful anchor; never
      // give a tip to something hidden (e.g. a disabled button) — the hover
      // event simply never fires, which is harmless.
      n.setAttribute('data-tip', text);
      added += 1;
    }
  }
  return added;
}

/* --------------------------------- init ---------------------------------- */

function attach() {
  if (inited || typeof document === 'undefined') return;
  inited = true;
  injectCss();
  document.addEventListener('mouseover', onMouseOver, true);
  document.addEventListener('mouseout', onMouseOut, true);
  document.addEventListener('focusin', onFocusIn, true);
  document.addEventListener('focusout', onFocusOut, true);
  document.addEventListener('keydown', onKeyDown, true);
  document.addEventListener('mousedown', onPointerDown, true);
  document.addEventListener('touchstart', onPointerDown, { capture: true, passive: true });
  window.addEventListener('scroll', onScroll, true);
  window.addEventListener('blur', onBlur);
  window.addEventListener('resize', onResize);
  watchMenus();
  applyDefaultTips(document);
}

function hookReady() {
  if (readyHooked || typeof document === 'undefined') return;
  readyHooked = true;
  const app = document.getElementById('app');
  let done = false;
  let timer = 0;
  let poll = 0;
  const finish = () => {
    if (done) return;
    done = true;
    if (timer) clearTimeout(timer);
    if (poll) clearInterval(poll);
    try { applyDefaultTips(document); } catch { /* ignore */ }
  };
  if (app && app.getAttribute('aria-busy') === 'false') { finish(); return; }
  let mo = null;
  if (app && typeof MutationObserver !== 'undefined') {
    mo = new MutationObserver(() => {
      if (app.getAttribute('aria-busy') === 'false') {
        try { mo.disconnect(); } catch { /* ignore */ }
        finish();
      }
    });
    try { mo.observe(app, { attributes: true, attributeFilter: ['aria-busy'] }); } catch { /* ignore */ }
  }
  // shell.js / theme.js build the dock tabs and top-bar buttons during boot:
  // pick them up shortly after the app reports ready, and keep a light poll as
  // a fallback for very slow boots.
  const late = () => { try { applyDefaultTips(document); } catch { /* ignore */ } };
  setTimeout(late, 900);
  setTimeout(late, 2200);
  poll = setInterval(late, 1500);
  setTimeout(() => { if (poll) { clearInterval(poll); poll = 0; } }, 12000);
  // 1500 ms budget even if #app never reports ready (mock / older backends)
  timer = setTimeout(finish, 1500);
}

/**
 * Initialise the tooltip layer (idempotent). Safe to call any number of times,
 * before or after DOMContentLoaded.
 */
export function initHelpTips() {
  if (typeof document === 'undefined') return null;
  attach();
  hookReady();
  if (typeof window !== 'undefined') {
    window.__wavebridgeHelpTips = {
      showFor: (el) => showFor(el, { immediate: true }),
      hide,
      isOpen: tipOpen,
      applyDefaults: () => applyDefaultTips(document),
    };
  }
  return window.__wavebridgeHelpTips || null;
}

export default initHelpTips;

/* auto-init when the module loads (app.js imports it dynamically) */
if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => { try { initHelpTips(); } catch { /* never break the app */ } }, { once: true });
  } else {
    try { initHelpTips(); } catch { /* never break the app */ }
  }
  // safety: also initialise on window load if the import raced DOMContentLoaded
  if (typeof window !== 'undefined') {
    window.addEventListener('load', () => { try { if (!inited) initHelpTips(); } catch { /* ignore */ } }, { once: true });
  }
}
