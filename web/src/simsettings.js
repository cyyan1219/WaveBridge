// WaveBridge — v0.15.0: 设置 → 仿真器（编译器）选择窗口.
//
// A second-level modal (not the main simulation UI): pick the simulator that
// the single 「运行仿真」 button uses — open-source (Icarus Verilog, Verilator)
// or professional tools (Vivado XSim, Cadence irun/xrun, Synopsys VCS,
// ModelSim/Questa) — give its install path, extra arguments, or auto-scan.
//
// Backend: GET /api/simulators · POST /api/simulators/save · POST /api/simulators/scan
// Settings persist in ~/.wavebridge/simulators.json (shared with the CLI).

import { el, icon } from './util.js';
import { t } from './i18n.js';

const GROUPS = [
  { id: 'open', title: '开源仿真器', sub: '免费、安装快、启动快', ids: ['iverilog', 'verilator'] },
  { id: 'pro', title: '专业仿真工具', sub: '商用 EDA 仿真器（需要本机已安装并授权）', ids: ['xsim', 'irun', 'vcs', 'modelsim'] },
];

function closeModal(m) {
  m.classList.remove('is-open');
  setTimeout(() => m.remove(), 180);
}

export async function openSimSettings({ api, toast, onSaved } = {}) {
  let data;
  try {
    data = await api.simulators();
  } catch (err) {
    if (toast) toast('读取仿真器设置失败：' + ((err && err.message) || err), 'error', { timeout: 3400 });
    return null;
  }
  const old = document.getElementById('sim-settings-modal');
  if (old) old.remove();
  const rows = Array.isArray(data.simulators) ? data.simulators : [];
  const byId = {};
  rows.forEach((r) => { byId[r.id] = r; });
  const draft = {
    selected: data.selected || 'auto',
    paths: {},
    args: Object.assign({}, data.args || {}),
  };
  rows.forEach((r) => { draft.paths[r.id] = r.path || ''; });

  const m = el('div', { class: 'modal', id: 'sim-settings-modal', hidden: true, role: 'dialog', attrs: { 'aria-modal': 'true', 'aria-labelledby': 'sim-settings-title' } });
  const card = el('div', { class: 'modal-card modal-card-sim' });
  const head = el('div', { class: 'modal-head' },
    el('div', { class: 'modal-title', id: 'sim-settings-title' }, t('仿真器设置'),
      el('span', { class: 'pm-sub', id: 'sim-settings-sub', text: '选择「运行仿真」使用的仿真器（编译器）并配置安装路径' })),
    el('button', { class: 'tool-btn', type: 'button', 'aria-label': '关闭', id: 'sim-settings-close', html: icon('close', 15) }),
  );
  head.querySelector('#sim-settings-close').addEventListener('click', () => closeModal(m));
  const body = el('div', { class: 'modal-body', id: 'sim-settings-body' });
  const foot = el('div', { class: 'sim-foot' });
  const msg = el('div', { class: 'sim-msg', id: 'sim-settings-msg', role: 'status', attrs: { 'aria-live': 'polite' } });
  const scanBtn = el('button', { class: 'mini-btn', type: 'button', id: 'sim-scan-btn', text: t('扫描已安装仿真器') });
  const saveBtn = el('button', { class: 'mini-btn btn-save', type: 'button', id: 'sim-save-btn', text: t('保存') });
  const cancelBtn = el('button', { class: 'mini-btn', type: 'button', id: 'sim-cancel-btn', text: t('关闭') });
  foot.append(scanBtn, el('span', { class: 'sim-foot-gap' }), saveBtn, cancelBtn);
  card.append(head, body, msg, foot);
  m.appendChild(card);
  m.addEventListener('pointerdown', (ev) => { if (ev.target === m) closeModal(m); });
  document.body.appendChild(m);
  m.hidden = false;
  requestAnimationFrame(() => m.classList.add('is-open'));

  function statusText(sim) {
    if (sim.available) return '可用' + (sim.version ? ' · ' + sim.version : '');
    return '未找到' + (sim.missing && sim.missing.length ? '（缺 ' + sim.missing.join(' / ') + '）' : '');
  }

  function render() {
    body.textContent = '';
    // ---- auto option
    const autoRow = el('label', { class: 'sim-auto' + (draft.selected === 'auto' ? ' is-selected' : ''), dataset: { sim: 'auto' } },
      el('input', { type: 'radio', name: 'simsel', id: 'sim-radio-auto', value: 'auto', checked: draft.selected === 'auto' }),
      el('span', { class: 'sim-auto-text' }, el('b', { text: '自动（按项目配置）' }),
        el('span', { class: 'sim-auto-sub', text: '使用 wavebridge.json 的 backend；没写时依次用 Icarus → Verilator，UVM 项目走 Verilator+UVM' })),
    );
    autoRow.querySelector('input').addEventListener('change', () => { draft.selected = 'auto'; markSelected(); });
    body.appendChild(autoRow);

    GROUPS.forEach((g) => {
      body.appendChild(el('div', { class: 'sim-group-title' }, g.title, el('span', { class: 'sim-group-sub', text: ' · ' + g.sub })));
      g.ids.forEach((id) => {
        const sim = byId[id];
        if (!sim) return;
        const pathIn = el('input', {
          class: 'pm-input sim-path-input', id: 'sim-path-' + id, type: 'text',
          value: draft.paths[id] || '', placeholder: sim.hint || '安装路径 / 可执行文件',
          attrs: { spellcheck: 'false', autocomplete: 'off', 'aria-label': sim.name + ' 安装路径' },
        });
        pathIn.addEventListener('input', () => { draft.paths[id] = pathIn.value; });
        const argsIn = el('input', {
          class: 'pm-input sim-args-input', id: 'sim-args-' + id, type: 'text',
          value: draft.args[id] || '', placeholder: '可选：追加参数（如 +define+FOO=1）',
          attrs: { spellcheck: 'false', autocomplete: 'off', 'aria-label': sim.name + ' 附加参数' },
        });
        argsIn.addEventListener('input', () => { draft.args[id] = argsIn.value; });
        const cardEl = el('div', {
          class: 'sim-card' + (draft.selected === id ? ' is-selected' : '') + (sim.available ? '' : ' is-missing'),
          dataset: { sim: id },
        },
          el('div', { class: 'sim-card-head' },
            el('label', { class: 'sim-pick' },
              el('input', { type: 'radio', name: 'simsel', id: 'sim-radio-' + id, value: id, checked: draft.selected === id }),
              el('span', { class: 'sim-name', text: sim.name }),
            ),
            el('span', { class: 'sim-vendor', text: sim.vendor || '' }),
            el('span', { class: 'sim-state ' + (sim.available ? 'is-ok' : 'is-missing'), id: 'sim-state-' + id, text: statusText(sim), attrs: { title: sim.exe || sim.detail || '' } }),
          ),
          el('div', { class: 'sim-desc', text: sim.desc || '' }),
          el('div', { class: 'sim-field' }, el('label', { class: 'pm-label sim-label', text: '安装路径', attrs: { for: 'sim-path-' + id } }), pathIn),
          el('div', { class: 'sim-field' }, el('label', { class: 'pm-label sim-label', text: '附加参数', attrs: { for: 'sim-args-' + id } }), argsIn),
          sim.exe ? el('div', { class: 'sim-exe', id: 'sim-exe-' + id, text: sim.exe, attrs: { title: sim.exe } }) : null,
        );
        cardEl.querySelector('input[type=radio]').addEventListener('change', () => { draft.selected = id; markSelected(); });
        body.appendChild(cardEl);
      });
    });
    body.appendChild(el('div', { class: 'sim-settings-file', text: '设置文件：' + (data.settings_file || '~/.wavebridge/simulators.json') }));
  }

  function markSelected() {
    body.querySelectorAll('.sim-card').forEach((c) => c.classList.toggle('is-selected', c.dataset.sim === draft.selected));
    const auto = body.querySelector('.sim-auto'); if (auto) auto.classList.toggle('is-selected', draft.selected === 'auto');
  }

  function setMsg(text, kind = '') {
    msg.textContent = text || '';
    msg.className = 'sim-msg' + (kind ? ' is-' + kind : '');
  }

  render();

  scanBtn.addEventListener('click', async () => {
    scanBtn.disabled = true;
    setMsg('正在扫描本机已安装的仿真器…');
    try {
      const res = await api.simulatorsScan();
      const found = res.found || [];
      (res.simulators || []).forEach((s) => {
        if (byId[s.id]) Object.assign(byId[s.id], s);
      });
      render();
      const names = found.map((f) => f.name).join('、');
      setMsg(res.message ? res.message + (names ? '：' + names : '') : '扫描完成', found.length ? 'ok' : 'warn');
    } catch (err) {
      setMsg('扫描失败：' + ((err && err.message) || err), 'err');
    } finally {
      scanBtn.disabled = false;
    }
  });

  saveBtn.addEventListener('click', async () => {
    saveBtn.disabled = true;
    try {
      const res = await api.simulatorsSave({ selected: draft.selected, paths: draft.paths, args: draft.args });
      if (res && res.simulators) {
        data = res;
        res.simulators.forEach((s) => { if (byId[s.id]) Object.assign(byId[s.id], s); });
      }
      render();
      const chosen = draft.selected === 'auto' ? '自动（按项目配置）' : ((byId[draft.selected] || {}).name || draft.selected);
      setMsg('已保存：默认仿真器 = ' + chosen, 'ok');
      if (toast) toast('已保存仿真器设置：' + chosen, 'success', { timeout: 2600 });
      if (typeof onSaved === 'function') { try { onSaved(res); } catch { /* ignore */ } }
    } catch (err) {
      setMsg('保存失败：' + ((err && err.message) || err), 'err');
    } finally {
      saveBtn.disabled = false;
    }
  });

  cancelBtn.addEventListener('click', () => closeModal(m));
  m.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') { ev.stopPropagation(); closeModal(m); } });
  setTimeout(() => { try { saveBtn.focus(); } catch { /* ignore */ } }, 60);
  return { close: () => closeModal(m), draft, data };
}
