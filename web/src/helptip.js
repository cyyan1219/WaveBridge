// WaveBridge viewer — hover tips (v0.21.0: native browser tooltips only).
//
// v0.11–v0.20 rendered a custom dark hover layer (#help-tip) from [data-tip].
// Most buttons ALSO carry a `title`, so hovering showed two tooltips: the
// browser's native white one and the custom dark one.  v0.21.0 removes the
// custom layer entirely and uses the native tooltip only:
//
//   * elements that already have a `title` keep it (never overwritten);
//   * elements with [data-tip] but no `title` get `title = data-tip`, so the
//     native white tooltip shows the same usage text;
//   * BUILTIN_TIPS fills [data-tip] (and the promoted `title`) on dynamic
//     controls the static HTML does not carry (dock tabs, splitter handles …).
//
// No CSS, no #help-tip layer, no hover timers, no keyboard/touch listeners.
// I18n (startDomI18n) already translates the `title` attribute, so the tooltip
// follows the chosen language like any other title.
//
// API:  export function initHelpTips()
//       export function applyDefaultTips(root)
//       export function promoteNativeTitles(root)
//       export function initNativeTips(root)   (alias)
//       window.__wavebridgeHelpTips = { native: true, applyDefaults, isOpen: () => false, hide() {} }

const BUILTIN_TIPS = [
  ['#tree-panel .panel-title', '层级（只显示设计实例）\n· 双击实例 / 模块徽标：打开源码并定位\n· 单击选中：显示该实例信号\n· ＋：添加该层级全部信号\n· /：搜索实例'],
  ['#source-panel .panel-title', '源码（按需打开）\n· 拖拽 token 到波形（Alt+拖拽改选来源实例）\n· Ctrl+点击 token：添加全部实例\n· 双击 token：跳到当前游标数据的赋值来源；Shift+双击看全部出处\n· 点击波形行：跳到声明\n· 「编辑」：实时语法高亮，Ctrl+S 保存，Esc 取消'],
  ['.wave-head .panel-title', '波形\n· 单击行：跳到源码声明\n· 双击行名：多 bit 展开 / 折叠位；1-bit 行跳到数据来源\n· Ctrl+点击行：多选 → 右键批量设置进制 / 符号 / 模拟 / 偏移 / 隐藏 / 移除，或「逻辑运算」\n· 右键行：搜索数值、逻辑运算、进制、模拟、偏移…\n· 滚轮滚动 · Ctrl+滚轮缩放 · 拖拽平移 · 左键 A 游标 · 中键 B 游标'],
  ['#btn-dock-collapse', '收起 / 展开底部面板\n收起后只保留 30px 的标签条；再点一次恢复波形 / 日志 / 编译 / 信号追踪。'],
  ['#btn-zoom-in', '放大波形\n以鼠标所在时间位置为锚放大（也可在波形上 Ctrl+滚轮上）。'],
  ['#btn-zoom-out', '缩小波形\n以鼠标所在时间位置为锚缩小（也可在波形上 Ctrl+滚轮下）。'],
  ['#btn-fit', '适应全部范围 (F)\n把整段仿真时间缩放到当前波形宽度内。'],
  ['#btn-source-edit', '编辑当前源文件\n编辑时实时语法高亮（任意行数）；Tab 缩进 2 空格；Ctrl+S 保存；Esc 取消。'],
  ['#btn-source-save', '保存当前源文件（Ctrl+S）\n原子写盘并重建代码索引。'],
  ['#btn-source-cancel', '取消编辑\n放弃未保存的修改并恢复原文（Esc）。'],
  ['#btn-source-files', '打开任意源文件\n只打开选中的文件（不会自动打开全部）；package / interface 等没有实例层级的文件也在这里。'],
  ['#btn-source-close-all', '关闭全部源码标签页\n不会删除任何文件。'],
  ['#dock-tab-wave', '波形视图\n单击行：跳到源码声明；双击行名：多 bit 展开 / 折叠位，1-bit 行跳到数据来源。Ctrl+点击行：多选后右键批量配置，或用「逻辑运算」。'],
  ['#dock-tab-log', '仿真日志 / UVM 报告\n显示完整日志（不限行数）；可按错误 / 警告过滤、子串搜索。'],
  ['#dock-tab-compile', '编译 / 构建日志与报错\n显示完整编译输出；点击带位置的告警可跳到源码行。'],
  ['#dock-tab-trace', '信号追踪\n当前信号在游标 A 之前最近一次数值变化对应的赋值语句（Verdi 式驱动追踪）；列出全部候选、是否已执行与驱动链。'],
  ['#split-tree', '拖动调整「层级」与「源码」宽度\n双击恢复默认；聚焦后 ← / → 微调。'],
  ['#split-main', '拖动调整上排与波形高度\n双击恢复默认；聚焦后 ↑ / ↓ 微调。'],
  ['#split-labels', '拖动调整波形信号列宽度\n双击恢复默认；聚焦后 ← / → 微调（Shift 加速）。'],
  ['#time-unit-select', '显示时间单位（自动 / ps / ns / us / ms / s）\n只换算显示，不改变内部 tick、缩放与游标计算。'],
  ['#tree-search', '搜索实例 / 模块 / 路径\n按 / 快速聚焦；匹配项会在树中高亮定位。'],
  ['#wave-empty .empty-title', '还没有添加信号\n· 从左侧「层级」点实例的 ＋ 添加该层级全部信号\n· 从上方「源码」拖拽 token 到波形\n· 点击下面的建议芯片'],
  ['#wave-empty .empty-suggest', '快捷添加\n点击任一建议芯片即可把常用信号（时钟 / 复位 / 数据）加入波形。'],
  ['#wave-empty .empty-art', '把信号拖到这里\n从「源码」或「层级」拖拽信号到波形区即可开始。'],
];

let inited = false;
let observer = null;
let poll = 0;

/** Fill data-tip on dynamic controls that do not ship one (never overwrites). */
export function applyDefaultTips(root = document) {
  if (!root || typeof root.querySelectorAll !== 'function') return 0;
  let added = 0;
  for (const [sel, text] of BUILTIN_TIPS) {
    let nodes;
    try { nodes = root.querySelectorAll(sel); } catch { continue; }
    for (const n of nodes) {
      if (!n || n.hasAttribute('data-tip')) continue;
      n.setAttribute('data-tip', text);
      added += 1;
    }
  }
  return added;
}

/**
 * v0.21.0: native tooltips are driven by the `title` attribute.  Copy [data-tip]
 * to `title` where the element has no title yet (never overwrite an existing
 * title — those are the short white tooltips the user asked to keep).
 */
export function promoteNativeTitles(root = document) {
  if (!root || typeof root.querySelectorAll !== 'function') return 0;
  let added = 0;
  let nodes;
  try { nodes = root.querySelectorAll('[data-tip]'); } catch { return 0; }
  for (const n of nodes) {
    if (!n) continue;
    const tip = n.getAttribute('data-tip');
    if (!tip) continue;
    if (n.hasAttribute('title')) continue;   // keep the existing (short) title
    n.setAttribute('title', tip);
    added += 1;
  }
  return added;
}

function refresh() {
  try { applyDefaultTips(document); } catch { /* ignore */ }
  try { promoteNativeTitles(document); } catch { /* ignore */ }
}

function startObserver() {
  if (observer || typeof MutationObserver === 'undefined' || !document.body) return;
  observer = new MutationObserver(() => { refresh(); });
  try {
    observer.observe(document.body, {
      childList: true, subtree: true,
      attributes: true, attributeFilter: ['data-tip'],
    });
  } catch { /* ignore */ }
}

/** Initialise the native-title helper (idempotent). */
export function initHelpTips() {
  if (typeof document === 'undefined') return null;
  if (!inited) {
    inited = true;
    refresh();
    startObserver();
    // shell.js / theme.js build the dock tabs during boot — refresh right after
    // #app reports ready and keep a light poll as a fallback for slow boots.
    const app = document.getElementById('app');
    if (app && app.getAttribute('aria-busy') !== 'false' && typeof MutationObserver !== 'undefined') {
      try {
        const mo = new MutationObserver(() => {
          if (app.getAttribute('aria-busy') === 'false') { try { mo.disconnect(); } catch { /* ignore */ } refresh(); }
        });
        mo.observe(app, { attributes: true, attributeFilter: ['aria-busy'] });
      } catch { /* ignore */ }
    }
    setTimeout(refresh, 900);
    setTimeout(refresh, 2200);
    poll = setInterval(refresh, 1500);
    setTimeout(() => { if (poll) { clearInterval(poll); poll = 0; } }, 12000);
  }
  if (typeof window !== 'undefined') {
    window.__wavebridgeHelpTips = {
      native: true,
      applyDefaults: () => applyDefaultTips(document),
      promote: () => promoteNativeTitles(document),
      // compatibility shims: there is no custom layer anymore
      showFor: () => false,
      hide: () => {},
      isOpen: () => false,
    };
  }
  return (typeof window !== 'undefined' && window.__wavebridgeHelpTips) || null;
}

export const initNativeTips = initHelpTips;
export default initHelpTips;

/* auto-init when the module loads (app.js imports it dynamically) */
if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => { try { initHelpTips(); } catch { /* never break the app */ } }, { once: true });
  } else {
    try { initHelpTips(); } catch { /* never break the app */ }
  }
  if (typeof window !== 'undefined') {
    window.addEventListener('load', () => { try { if (!inited) initHelpTips(); } catch { /* ignore */ } }, { once: true });
  }
}
