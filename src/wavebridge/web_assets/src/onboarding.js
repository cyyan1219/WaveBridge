// WaveBridge — v0.24.0: first-run onboarding wizard (language → simulator).
//
// Shown once per machine on the first UI launch: the backend reports
// `needed: true` until the wizard is completed or skipped (preferences.json
// `onboarding_done`).  Two steps:
//
//   1. 选择界面语言 — picking a language applies its strings to the wizard
//      immediately (server-side choice is persisted through /api/language/select);
//   2. 选择默认仿真器 — auto (project config) or one of the detected
//      simulators.  「跳过」 leaves the simulator settings untouched and enters
//      the main workbench anyway.
//
// Finishing (or skipping) posts /api/onboarding/complete.  If the language
// changed, the page reloads once so every panel is rebuilt in that language;
// otherwise the modal simply closes.  Closing with × / Esc = skip everything.
//
// The modal root carries `data-no-i18n`: text is rendered through the explicit
// local T() using the selected language's strings (so the preview switches
// instantly and the auto DOM translator cannot fight it).
//
// Debug API (window.__wbOnboarding): open / close / state.

import { el, clear, icon } from './util.js';

const MODAL_ID = 'onboarding-modal';
const CSS_HREF = '/src/onboarding.css';

const GLOBE_SVG = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.7 2.7 2.7 15.3 0 18M12 3c-2.7 2.7-2.7 15.3 0 18"/></svg>';
const CPU_SVG = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="0.8"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>';
const LOGO_SVG = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12h3.2l2.1-6.2 4.2 12.4 2.1-6.2H22"/></svg>';

let st = null;            // current wizard state (see openOnboarding)
let modal = null;         // overlay element
let api = null;           // Api instance
let toast = null;         // toast helper (optional)
let keyHandler = null;    // window keydown capture handler
let closeTimer = 0;

function injectCss() {
  if (typeof document === 'undefined' || !document.head) return;
  if (document.querySelector(`link[data-wb-css="${CSS_HREF}"]`)) return;
  const l = document.createElement('link');
  l.rel = 'stylesheet';
  l.href = CSS_HREF;
  l.dataset.wbCss = CSS_HREF;
  document.head.appendChild(l);
}

/** T: local translator (the wizard's own DOM is excluded from auto i18n). */
function T(zh) {
  const s = st && st.langStrings;
  return (s && typeof s[zh] === 'string' && s[zh]) || zh;
}

function fmt(tpl, vars) {
  let out = T(tpl);
  for (const [k, v] of Object.entries(vars || {})) out = out.split('{' + k + '}').join(String(v));
  return out;
}

function appVersion() {
  try {
    const v = document.getElementById('app-version');
    return v ? (v.textContent || '').trim() : '';
  } catch { return ''; }
}

function shorten(s, n = 34) {
  s = String(s || '').trim();
  return s.length > n ? s.slice(0, n - 1) + '…' : s;
}

async function fetchLangStrings(code) {
  if (!code || code === 'zh-CN') return {};
  try {
    const L = await api.language(code);
    return (L && L.strings) || {};
  } catch { return {}; }
}

/* ======================================================================== */
/* building blocks                                                           */
/* ======================================================================== */

function brandRow() {
  const ver = appVersion();
  return el('div', { class: 'onboarding-brand' },
    el('span', { class: 'onboarding-logo', html: LOGO_SVG, attrs: { 'aria-hidden': 'true' } }),
    el('div', { class: 'onboarding-brand-text' },
      el('div', { class: 'onboarding-name' },
        'WaveBridge',
        el('span', { class: 'onboarding-badge', id: 'onboarding-badge', text: T('首次设置') }),
        ver ? el('span', { class: 'onboarding-ver', text: ver }) : null,
      ),
      el('div', { class: 'onboarding-tag', text: T('Verilog / SystemVerilog 仿真 · 波形 · 源码联动') }),
    ),
    el('button', {
      class: 'tool-btn onboarding-close', id: 'onboarding-close', type: 'button',
      attrs: { title: T('跳过设置，直接进入主界面'), 'aria-label': T('跳过设置，直接进入主界面') },
      html: icon('close', 15),
    }),
  );
}

function stepNode(no, label) {
  const cls = st.step === no ? 'is-active' : (st.step > no ? 'is-done' : '');
  return el('span', {
    class: 'onboarding-step ' + cls, dataset: { step: String(no) },
    attrs: { 'aria-current': st.step === no ? 'step' : 'false' },
  },
    el('span', { class: 'onboarding-step-no', html: st.step > no ? icon('check', 11) : String(no) }),
    el('span', { class: 'onboarding-step-label', text: label }),
  );
}

function stepper() {
  return el('div', { class: 'onboarding-steps', attrs: { role: 'list', 'aria-label': T('设置步骤') } },
    stepNode(1, T('语言')),
    el('span', { class: 'onboarding-step-line' + (st.step > 1 ? ' is-done' : ''), attrs: { 'aria-hidden': 'true' } }),
    stepNode(2, T('仿真器')),
  );
}

function headBlock(iconHtml, title, sub) {
  return el('div', { class: 'onboarding-head' },
    el('span', { class: 'onboarding-head-ico', html: iconHtml, attrs: { 'aria-hidden': 'true' } }),
    el('div', { class: 'onboarding-head-text' },
      el('h2', { class: 'onboarding-h', id: 'onboarding-title', text: title }),
      el('p', { class: 'onboarding-sub', text: sub }),
    ),
  );
}

function messages() {
  const out = [];
  if (st.error) out.push(el('div', { class: 'onboarding-msg is-err', id: 'onboarding-msg', role: 'alert', text: st.error }));
  else if (st.notice) out.push(el('div', { class: 'onboarding-msg is-ok', id: 'onboarding-msg', role: 'status', text: st.notice }));
  return out;
}

/* ======================================================================== */
/* step 1 — language                                                          */
/* ======================================================================== */

function step1Body() {
  const wrap = el('div', { class: 'onboarding-step-body', id: 'onboarding-step-1', dataset: { step: '1' } });
  wrap.appendChild(headBlock(GLOBE_SVG, T('选择界面语言'), T('界面文字会立刻切换；之后可在「设置 → 语言」中随时更改。')));
  const list = el('div', { class: 'onboarding-lang-list', attrs: { role: 'radiogroup', 'aria-label': T('界面语言') } });
  st.langs.forEach((l) => {
    const code = l.code || l;
    const id = 'onboarding-lang-' + code;
    const native = l.nativeName || l.name || code;
    const alt = l.name && l.name !== native ? l.name : '';
    const checked = code === st.selectedLang;
    const row = el('label', { class: 'onboarding-lang' + (checked ? ' is-selected' : ''), dataset: { lang: code }, attrs: { for: id } },
      el('input', { type: 'radio', name: 'onboarding-lang', id, value: code, checked: checked || null }),
      el('span', { class: 'onboarding-lang-main' },
        el('span', { class: 'onboarding-lang-name', text: native }),
        alt ? el('span', { class: 'onboarding-lang-alt', text: alt }) : null,
      ),
      el('span', { class: 'onboarding-lang-code', text: code }),
    );
    row.querySelector('input').addEventListener('change', () => chooseLanguage(code));
    list.appendChild(row);
  });
  wrap.appendChild(list);
  wrap.appendChild(el('div', { class: 'onboarding-note', text: T('选择后立即生效；设置保存在本机，下次启动会沿用。') }));
  wrap.appendChild(el('div', { class: 'onboarding-msg-slot', id: 'onboarding-msg-slot' }, ...messages()));
  return wrap;
}

function step1Foot() {
  return el('div', { class: 'onboarding-foot', id: 'onboarding-foot' },
    el('button', {
      class: 'onboarding-link', id: 'onboarding-skip-all', type: 'button',
      attrs: { title: T('跳过设置，直接进入主界面') }, text: T('跳过设置'),
    }),
    el('span', { class: 'onboarding-foot-gap' }),
    el('button', { class: 'onboarding-primary', id: 'onboarding-next', type: 'button' },
      T('下一步'), el('span', { class: 'onboarding-next-ico', html: icon('chevron', 12), attrs: { 'aria-hidden': 'true' } }),
    ),
  );
}

async function chooseLanguage(code) {
  if (!st || st.saving) return;
  if (code === st.selectedLang) return;
  st.error = '';
  st.notice = '';
  try {
    const r = await api.languageSelect(code);
    if (!r || !r.ok) throw new Error((r && r.error) || T('切换语言失败'));
    st.selectedLang = code;
    st.langStrings = await fetchLangStrings(code);
    render('onboarding-lang-' + code);
  } catch (err) {
    st.error = T('切换语言失败：') + ((err && err.message) || err);
    render();
  }
}

/* ======================================================================== */
/* step 2 — default simulator                                                 */
/* ======================================================================== */

function simulatorRow(id, value, name, sub, state, stateCls) {
  const checked = st.simSelected === value;
  const row = el('label', { class: 'onboarding-sim' + (checked ? ' is-selected' : ''), dataset: { sim: value }, attrs: { for: id } },
    el('input', { type: 'radio', name: 'onboarding-sim', id, value, checked: checked || null }),
    el('span', { class: 'onboarding-sim-main' },
      el('span', { class: 'onboarding-sim-name', text: name }),
      sub ? el('span', { class: 'onboarding-sim-sub', text: sub }) : null,
    ),
    state ? el('span', { class: 'onboarding-sim-state ' + (stateCls || ''), text: state }) : null,
  );
  // every row (including Auto) updates the draft selection when checked
  row.querySelector('input').addEventListener('change', () => pickSimulator(value));
  return row;
}

function step2Body() {
  const wrap = el('div', { class: 'onboarding-step-body', id: 'onboarding-step-2', dataset: { step: '2' } });
  wrap.appendChild(headBlock(CPU_SVG, T('选择默认仿真器'), T('「运行仿真」默认使用的编译器；之后可在「设置 → 仿真器…」中更改。')));

  const available = st.sims.filter((s) => s && s.available).length;
  const bar = el('div', { class: 'onboarding-sim-bar' },
    el('span', { class: 'onboarding-sim-count', id: 'onboarding-sim-count', text: fmt('已检测到 {n} 个可用仿真器（共 {m} 个）', { n: available, m: st.sims.length }) }),
    el('button', {
      class: 'mini-btn onboarding-rescan', id: 'onboarding-scan', type: 'button', disabled: st.scanning || null,
      attrs: { title: T('重新扫描本机已安装的仿真器') },
    },
      el('span', { class: 'onboarding-btn-ico', html: icon('refresh', 11), attrs: { 'aria-hidden': 'true' } }),
      el('span', { text: st.scanning ? T('正在扫描…') : T('重新扫描') }),
    ),
  );
  wrap.appendChild(bar);

  const list = el('div', { class: 'onboarding-sim-list', attrs: { role: 'radiogroup', 'aria-label': T('默认仿真器') } });
  list.appendChild(simulatorRow('onboarding-sim-auto', 'auto', T('自动（按项目配置，推荐）'),
    T('优先使用项目 wavebridge.json 的 backend；否则依次尝试 Icarus Verilog → Verilator（UVM 走 Verilator+UVM）。'), '', ''));
  st.sims.forEach((s) => {
    const id = 'onboarding-sim-' + s.id;
    const stText = s.available
      ? T('可用') + (s.version ? ' · ' + shorten(s.version) : '')
      : T('未找到');
    const row = simulatorRow(id, s.id, s.name || s.id, '', stText, s.available ? 'is-ok' : 'is-missing');
    if (s.exe || s.version) row.title = s.exe ? (s.name + ' — ' + s.exe) : (s.name + ' — ' + s.version);
    list.appendChild(row);
  });
  wrap.appendChild(list);

  const hints = [];
  if (!st.sims.length && !st.scanning) {
    hints.push(el('div', { class: 'onboarding-hint is-warn', id: 'onboarding-sim-hint', text: T('未检测到可用仿真器 —— 可先跳过，之后在「设置 → 仿真器…」里填写安装路径。') }));
  } else if (st.simSelected !== 'auto') {
    const sel = st.sims.find((s) => s.id === st.simSelected);
    if (sel && !sel.available) {
      hints.push(el('div', { class: 'onboarding-hint is-warn', id: 'onboarding-sim-hint', text: fmt('未找到 {name}：可先跳过，之后在「设置 → 仿真器…」里填写安装路径。', { name: sel.name || sel.id }) }));
    }
  }
  if (st.simSelected !== 'auto') {
    const sel = st.sims.find((s) => s.id === st.simSelected);
    if (sel && sel.hint) hints.push(el('div', { class: 'onboarding-hint', text: sel.hint }));
  }
  if (hints.length) wrap.appendChild(el('div', { class: 'onboarding-hints' }, ...hints));
  wrap.appendChild(el('div', { class: 'onboarding-msg-slot', id: 'onboarding-msg-slot' }, ...messages()));
  return wrap;
}

function step2Foot() {
  return el('div', { class: 'onboarding-foot', id: 'onboarding-foot' },
    el('button', { class: 'onboarding-back', id: 'onboarding-back', type: 'button' },
      el('span', { class: 'onboarding-back-ico', html: icon('chevron', 12), attrs: { 'aria-hidden': 'true' } }),
      el('span', { text: T('上一步') }),
    ),
    el('span', { class: 'onboarding-foot-gap' }),
    el('button', {
      class: 'onboarding-skip', id: 'onboarding-skip', type: 'button', disabled: st.saving || null,
      attrs: { title: T('跳过仿真器配置，直接进入主界面') }, text: T('跳过'),
    }),
    el('button', {
      class: 'onboarding-primary', id: 'onboarding-finish', type: 'button', disabled: st.saving || null,
      text: st.saving ? T('正在保存…') : T('完成并进入'),
    }),
  );
}

function pickSimulator(value) {
  if (!st || st.saving) return;
  st.simSelected = value;
  st.error = '';
  st.notice = '';
  render('onboarding-sim-' + value);
}

async function rescan() {
  if (!st || st.scanning || st.saving) return;
  st.scanning = true;
  st.error = '';
  st.notice = '';
  render('onboarding-scan');
  try {
    await api.simulatorsScan();
    const d = await api.simulators();
    st.sims = Array.isArray(d.simulators) ? d.simulators : [];
    st.args = Object.assign({}, d.args || {});
    st.sims.forEach((s) => { if (!st.paths[s.id]) st.paths[s.id] = s.path || ''; });
    if (st.simSelected !== 'auto' && !st.sims.some((s) => s.id === st.simSelected)) st.simSelected = 'auto';
    st.notice = T('扫描完成，已刷新本机仿真器状态。');
  } catch (err) {
    st.error = T('扫描失败：') + ((err && err.message) || err);
  } finally {
    st.scanning = false;
    render('onboarding-scan');
  }
}

/* ======================================================================== */
/* rendering / flow                                                           */
/* ======================================================================== */

function focusEl(id) {
  try {
    const n = id ? document.getElementById(id) : null;
    if (n && typeof n.focus === 'function') n.focus({ preventScroll: true });
  } catch { /* ignore */ }
}

function render(focusId) {
  if (!modal || !st) return;
  const card = modal.querySelector('.onboarding-card');
  const bodyWrap = el('div', { class: 'onboarding-body', id: 'onboarding-body' },
    st.step === 1 ? step1Body() : step2Body());
  const foot = st.step === 1 ? step1Foot() : step2Foot();
  const oldBody = card.querySelector('#onboarding-body');
  const oldFoot = card.querySelector('#onboarding-foot');
  if (oldBody) oldBody.replaceWith(bodyWrap); else card.appendChild(bodyWrap);
  if (oldFoot) oldFoot.replaceWith(foot); else card.appendChild(foot);
  modal.dataset.step = String(st.step);

  const q = (id) => document.getElementById(id);
  const on = (id, fn) => { const n = q(id); if (n) n.addEventListener('click', fn); };

  if (st.step === 1) {
    on('onboarding-next', () => goStep(2));
    on('onboarding-skip-all', () => finish(true));
  } else {
    on('onboarding-back', () => goStep(1));
    on('onboarding-skip', () => finish(true));
    on('onboarding-finish', () => finish(false));
    on('onboarding-scan', () => rescan());
  }

  // stepper (rebuilt so the active/done states follow st.step)
  const oldSteps = card.querySelector('.onboarding-steps');
  const newSteps = stepper();
  if (oldSteps) oldSteps.replaceWith(newSteps); else card.insertBefore(newSteps, card.querySelector('.onboarding-body'));

  // keep close button label in the selected language
  const closeBtn = card.querySelector('#onboarding-close');
  if (closeBtn) {
    closeBtn.setAttribute('title', T('跳过设置，直接进入主界面'));
    closeBtn.setAttribute('aria-label', T('跳过设置，直接进入主界面'));
  }
  const badge = card.querySelector('#onboarding-badge');
  if (badge) badge.textContent = T('首次设置');
  const tag = card.querySelector('.onboarding-tag');
  if (tag) tag.textContent = T('Verilog / SystemVerilog 仿真 · 波形 · 源码联动');

  if (focusId) setTimeout(() => focusEl(focusId), 0);
}

function goStep(n) {
  if (!st || st.saving) return;
  st.step = n;
  st.error = '';
  st.notice = '';
  render(n === 1 ? 'onboarding-next' : 'onboarding-sim-auto');
  try {
    const b = modal.querySelector('.onboarding-card');
    if (b && b.scrollIntoView) b.scrollIntoView({ block: 'nearest' });
  } catch { /* ignore */ }
}

async function finish(skip) {
  if (!st || st.saving || st.finished) return;
  st.saving = true;
  st.error = '';
  st.notice = '';
  render();
  try {
    const payload = { language: st.selectedLang, skipped: !!skip };
    if (!skip) payload.simulator = { selected: st.simSelected, paths: st.paths, args: st.args };
    const r = await api.onboardingComplete(payload);
    if (!r || !r.ok) throw new Error((r && r.error) || T('保存失败'));
    st.finished = true;
    st.saving = false;
    if (st.selectedLang !== st.initialLang) {
      // rebuild the whole UI in the chosen language; onboarding_done is already
      // persisted, so the wizard will not come back after the reload.
      location.reload();
      return;
    }
    closeWizard(true);
    if (toast) {
      try { toast(skip ? T('已跳过仿真器配置，可稍后在「设置 → 仿真器…」中设置') : T('首次设置完成'), 'success', { timeout: 2400 }); } catch { /* ignore */ }
    }
  } catch (err) {
    st.saving = false;
    st.error = T('保存失败：') + ((err && err.message) || err);
    render(st.step === 1 ? 'onboarding-next' : 'onboarding-finish');
  }
}

function closeWizard(completed) {
  const m = modal;
  if (!m) return;
  modal = null;
  try { window.removeEventListener('keydown', keyHandler, true); } catch { /* ignore */ }
  keyHandler = null;
  m.classList.remove('is-open');
  clearTimeout(closeTimer);
  closeTimer = setTimeout(() => { try { m.remove(); } catch { /* ignore */ } }, 200);
  try {
    if (st) st.open = false;
    document.dispatchEvent(new CustomEvent('wb:onboarding-closed', { detail: { completed: !!completed } }));
  } catch { /* ignore */ }
}

function onKeyCapture(ev) {
  if (!modal || !st) return;
  if (ev.key === 'Escape' || ev.key === 'Esc') {
    ev.preventDefault();
    ev.stopPropagation();
    if (!st.saving && !st.finished) finish(true);
    return;
  }
  // Focus escaped the dialog (e.g. after a re-render): block app-wide shortcuts.
  const t = ev.target;
  let inside = false;
  try { inside = !!(t && t.closest && t.closest('#' + MODAL_ID)); } catch { inside = false; }
  if (!inside) ev.stopPropagation();
}

function onModalKey(ev) {
  if (ev.key === 'Tab') {
    const f = Array.from(modal.querySelectorAll('button, input, [href], [tabindex="0"]'))
      .filter((n) => !n.disabled && n.offsetParent !== null);
    if (f.length) {
      const first = f[0], last = f[f.length - 1];
      const active = document.activeElement;
      if (ev.shiftKey && (active === first || !modal.contains(active))) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && (active === last || !modal.contains(active))) { ev.preventDefault(); first.focus(); }
    }
    return;
  }
  if (ev.key !== 'Escape' && ev.key !== 'Esc') ev.stopPropagation();
}

/* ======================================================================== */
/* public API                                                                 */
/* ======================================================================== */

export async function openOnboarding(opts = {}) {
  const info = opts.info || {};
  if (!info.needed) return null;
  if (document.getElementById(MODAL_ID)) return null;
  injectCss();
  api = opts.api;
  toast = opts.toast || null;

  st = {
    open: true,
    step: 1,
    initialLang: info.language || 'zh-CN',
    selectedLang: info.language || 'zh-CN',
    langStrings: {},
    langs: Array.isArray(info.languages) && info.languages.length
      ? info.languages.slice()
      : [{ code: 'zh-CN', name: '简体中文', nativeName: '简体中文' }],
    sims: (info.simulators && Array.isArray(info.simulators.simulators)) ? info.simulators.simulators.slice() : [],
    simSelected: (info.simulators && info.simulators.selected) || 'auto',
    paths: {},
    args: Object.assign({}, (info.simulators && info.simulators.args) || {}),
    busy: false,
    saving: false,
    scanning: false,
    finished: false,
    error: '',
    notice: '',
  };
  st.sims.forEach((s) => { st.paths[s.id] = s.path || ''; });
  if (!st.langs.some((l) => l.code === st.selectedLang)) st.selectedLang = st.langs[0].code;
  st.langStrings = await fetchLangStrings(st.selectedLang);
  if (!st.sims.some((s) => s.id === st.simSelected)) st.simSelected = 'auto';

  modal = el('div', {
    class: 'modal onboarding-modal', id: MODAL_ID, hidden: true,
    role: 'dialog', attrs: { 'aria-modal': 'true', 'aria-labelledby': 'onboarding-title', 'data-no-i18n': '' },
    dataset: { step: '1' },
  });
  const card = el('div', { class: 'onboarding-card', tabindex: '-1' },
    brandRow(), stepper(),
  );
  modal.appendChild(card);
  modal.addEventListener('keydown', onModalKey);
  keyHandler = onKeyCapture;
  window.addEventListener('keydown', keyHandler, true);
  document.body.appendChild(modal);
  modal.hidden = false;
  // Build the step body/footer through render() so their buttons get handlers.
  render();
  requestAnimationFrame(() => { try { modal.classList.add('is-open'); } catch { /* ignore */ } });

  // close (×) = skip everything, enter the main UI
  card.querySelector('#onboarding-close').addEventListener('click', () => finish(true));

  setTimeout(() => {
    focusEl('onboarding-lang-' + st.selectedLang);
  }, 80);

  window.__wbOnboarding = {
    open: (o) => openOnboarding(o || {}),
    close: () => closeWizard(false),
    state: () => st ? {
      open: !!modal, step: st.step, initialLang: st.initialLang, selectedLang: st.selectedLang,
      selectedSim: st.simSelected, saving: st.saving, finished: st.finished,
      scanning: st.scanning, error: st.error, notice: st.notice,
      languages: st.langs.map((l) => l.code), sims: st.sims.map((s) => ({ id: s.id, available: !!s.available })),
    } : null,
  };
  return window.__wbOnboarding;
}

export default { openOnboarding };
