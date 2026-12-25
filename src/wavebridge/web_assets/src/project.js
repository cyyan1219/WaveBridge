// WaveBridge viewer — v0.14 manual projects, waveform conversion, missing-module notice.
//
// A "manual project" is a small project.json + generated run.json under
// ~/.wavebridge/projects (backend: src/wavebridge/projects.py).  This module
// adds the UI on top of the existing viewer without touching the boot flow:
//
//   · #btn-project in the menubar right cluster → project modal:
//       add / remove RTL files, set a filelist (.f), set the top module,
//       set / change the waveform file (VCD / FSDB / FST / GHW).
//     Every change POSTs /api/project/update and reloads the page with
//     ?project=1 so the modal opens again with fresh data.
//   · #missing-banner under the menubar + #missing-modal: modules that are
//     instantiated but whose source is missing (backend: modcheck.py).
//   · #convert-modal: VCD ⇄ FSDB / FST / GHW conversion using the locally
//     installed Verdi (fsdb2vcd / vcd2fsdb) or GTKWave (fst2vcd / vcd2fst).
//     No converter is bundled — the dialog shows exactly what is available.

import { $, el, icon } from './util.js';

const CLOSE_X = '<svg viewBox="0 0 16 16" width="15" height="15"><path d="M3.6 3.6l8.8 8.8M12.4 3.6l-8.8 8.8" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';

function openModalEl(m) {
  if (!m) return;
  m.hidden = false;
  requestAnimationFrame(() => m.classList.add('is-open'));
  const first = m.querySelector('input:not([readonly]), select, button.btn-primary');
  if (first) setTimeout(() => { try { first.focus(); } catch { /* ignore */ } }, 60);
}

function closeModalEl(m) {
  if (!m) return;
  m.classList.remove('is-open');
  setTimeout(() => { try { m.remove(); } catch { /* ignore */ } }, 180);
  try {
    const u = new URL(location.href);
    if (u.searchParams.has('project') || u.searchParams.has('convert') || u.searchParams.has('missing')) {
      u.searchParams.delete('project'); u.searchParams.delete('convert'); u.searchParams.delete('missing');
      history.replaceState(null, '', u.pathname + (u.search || '') + (u.hash || ''));
    }
  } catch { /* ignore */ }
}

function baseName(p) {
  return String(p || '').replace(/\\/g, '/').split('/').pop() || '';
}

function joinPath(dir, name) {
  const d = String(dir || '').replace(/[\\/]+$/, '');
  if (!name) return d;
  if (/^([A-Za-z]:[\\/]|[\\/])/.test(name)) return name;
  return d ? `${d}/${String(name).replace(/^[\\/]+/, '')}` : name;
}

export function initProjectUI({ api, toast, getSession, onSession }) {
  let current = null;
  let missing = { missing: [], missing_top: false, top: { name: null, defined: false } };
  let bannerEl = null;

  /* --------------------------- project button --------------------------- */
  function ensureProjectButton() {
    if ($('#btn-project')) return;
    const right = document.querySelector('.menubar-right');
    if (!right) return;
    const b = el('button', {
      class: 'mini-btn pm-btn', id: 'btn-project', type: 'button',
      title: '项目设置：添加 / 移除 RTL 文件、配置 top 模块、打开或更换波形（VCD / FSDB / FST）、filelist (.f)、波形转换',
      text: '项目',
    });
    b.addEventListener('click', () => openProjectModal());
    right.insertBefore(b, right.firstChild);
  }

  /* ---------------------------- missing banner -------------------------- */
  function ensureBanner() {
    if (bannerEl && bannerEl.isConnected) return bannerEl;
    bannerEl = document.createElement('div');
    bannerEl.id = 'missing-banner';
    bannerEl.className = 'missing-banner';
    bannerEl.hidden = true;
    bannerEl.setAttribute('role', 'status');
    const bar = $('#menubar');
    if (bar && bar.parentNode) bar.parentNode.insertBefore(bannerEl, bar.nextSibling);
    return bannerEl;
  }

  function updateSession(sess) {
    current = sess || current;
    ensureProjectButton();
    const mm = (current && current.missing_modules) || null;
    missing = mm || { missing: [], missing_top: false, top: { name: null, defined: false } };
    renderMissingBanner();
    return { missing: missing.missing || [], missing_top: !!missing.missing_top };
  }

  function renderMissingBanner() {
    const b = ensureBanner();
    if (!b) return;
    const list = missing.missing || [];
    const topMissing = !!missing.missing_top && missing.top && missing.top.name;
    if (!list.length && !topMissing) {
      b.hidden = true;
      b.textContent = '';
      return;
    }
    b.hidden = false;
    b.textContent = '';
    const ico = el('span', { class: 'mb-ico', html: '⚠', attrs: { 'aria-hidden': 'true' } });
    const parts = [];
    if (topMissing) parts.push(`top 模块 ${missing.top.name} 没有找到源码`);
    if (list.length) {
      const names = list.slice(0, 4).map((m) => m.module).join('、');
      parts.push(`检测到 ${list.length} 个 module 缺少源码：${names}${list.length > 4 ? ' 等' : ''}`);
    }
    const txt = el('span', { class: 'missing-text', text: parts.join('；') });
    const btnShow = el('button', { class: 'mini-btn', type: 'button', id: 'missing-show', text: '查看' });
    btnShow.addEventListener('click', () => openMissingModal());
    const btnAdd = el('button', { class: 'mini-btn', type: 'button', id: 'missing-add', text: '添加 RTL 文件…' });
    btnAdd.addEventListener('click', () => openProjectModal({ focusRtl: true }));
    b.appendChild(ico);
    b.appendChild(txt);
    b.appendChild(btnShow);
    b.appendChild(btnAdd);
  }

  /* --------------------------- missing modal ---------------------------- */
  function openMissingModal() {
    const old = $('#missing-modal');
    if (old) old.remove();
    const m = el('div', { class: 'modal', id: 'missing-modal', hidden: true, role: 'dialog', attrs: { 'aria-modal': 'true', 'aria-labelledby': 'missing-title' } });
    const card = el('div', { class: 'modal-card modal-card-project' });
    const head = el('div', { class: 'modal-head' },
      el('div', { class: 'modal-title', id: 'missing-title', text: '缺少源码的 module' }),
      el('button', { class: 'tool-btn mm-x', type: 'button', 'aria-label': '关闭', html: CLOSE_X }),
    );
    head.querySelector('.mm-x').addEventListener('click', () => closeModalEl(m));
    const body = el('div', { class: 'modal-body' });
    const intro = el('div', { class: 'pm-info', text: '下面这些 module 在当前项目的 RTL 源码里找不到定义（被实例化，或者作为层级实例出现）。请在「项目设置」里添加对应的 .v/.sv 文件，或在 filelist 里补上。' });
    body.appendChild(intro);
    const list = missing.missing || [];
    if (missing.missing_top && missing.top && missing.top.name) {
      body.appendChild(el('div', { class: 'missing-item is-top' },
        el('div', { class: 'missing-mod', text: `top 模块：${missing.top.name}` }),
        el('div', { class: 'missing-sites', text: '当前项目设置的 top 模块没有在任何已加载的 RTL 中找到 module 定义。' }),
      ));
    }
    for (const it of list) {
      const sites = (it.sites || []).map((s) => `${s.file}:${s.line}  （${s.parent_module || '?'} 中的实例 ${s.instance || '?'}）`).join('\n');
      const inst = (it.instances || []).map((x) => x.path).filter(Boolean).join(', ');
      const box = el('div', { class: 'missing-item', dataset: { module: it.module } },
        el('div', { class: 'missing-mod', text: `module ${it.module}` }),
        el('div', { class: 'missing-sites', text: sites || (inst ? `层级实例：${inst}` : '（无实例化位置信息）') }),
      );
      body.appendChild(box);
    }
    if (!list.length && !(missing.missing_top && missing.top && missing.top.name)) {
      body.appendChild(el('div', { class: 'pm-info', text: '没有发现缺失的 module。' }));
    }
    const foot = el('div', { class: 'pm-foot' },
      el('span', { class: 'pm-status' }),
      el('button', { class: 'mini-btn', type: 'button', id: 'missing-close', text: '关闭' }),
      el('button', { class: 'btn btn-primary btn-sm', type: 'button', id: 'missing-add-rtl', text: '添加 RTL 文件…' }),
    );
    foot.querySelector('#missing-close').addEventListener('click', () => closeModalEl(m));
    foot.querySelector('#missing-add-rtl').addEventListener('click', () => { closeModalEl(m); openProjectModal({ focusRtl: true }); });
    card.appendChild(head);
    card.appendChild(body);
    card.appendChild(foot);
    m.appendChild(card);
    m.addEventListener('pointerdown', (ev) => { if (ev.target === m) closeModalEl(m); });
    document.body.appendChild(m);
    openModalEl(m);
  }

  /* --------------------------- project modal ---------------------------- */
  function openProjectModal({ focusRtl = false } = {}) {
    const old = $('#project-modal');
    if (old) old.remove();
    const sess = current || {};
    const run = sess.run || {};
    const proj = sess.project || null;
    const manual = !!sess.manual;
    const srcs = (sess.sources || []).map((s) => s.path);
    const pd = (proj && proj.project_dir) || sess.project_dir_effective || run.project_dir || '';
    const defined = (missing && missing.defined_modules) || {};
    const topName = (missing && missing.top && missing.top.name) || sess.top || run.top || '';

    const m = el('div', { class: 'modal', id: 'project-modal', hidden: true, role: 'dialog', attrs: { 'aria-modal': 'true', 'aria-labelledby': 'project-title' } });
    const card = el('div', { class: 'modal-card modal-card-project' });
    const head = el('div', { class: 'modal-head' },
      el('div', { class: 'modal-title', id: 'project-title' }, '项目设置', el('span', { class: 'pm-sub', id: 'project-kind', text: manual ? '手动项目（可编辑）' : '仿真 run（修改时会转成手动项目，不改动原 run）' })),
      el('button', { class: 'tool-btn pm-x', type: 'button', 'aria-label': '关闭', html: CLOSE_X }),
    );
    head.querySelector('.pm-x').addEventListener('click', () => closeModalEl(m));
    const body = el('div', { class: 'modal-body' });

    // name + dir
    const nameIn = el('input', { id: 'pm-name', class: 'pm-input', type: 'text', value: (proj && proj.name) || run.project || '', placeholder: '项目名' });
    const dirIn = el('input', { id: 'pm-dir', class: 'pm-input', type: 'text', readonly: true, value: pd });
    body.appendChild(el('div', { class: 'pm-row' }, el('label', { class: 'pm-label', text: '项目名' }), nameIn));
    body.appendChild(el('div', { class: 'pm-row' }, el('label', { class: 'pm-label', text: '项目目录' }), dirIn));

    // RTL list
    body.appendChild(el('div', { class: 'pm-sec' }, 'RTL 源码', el('span', { class: 'pm-hint', id: 'pm-rtl-count', text: ` ${srcs.length} 个` })));
    const rtlList = el('div', { class: 'pm-list', id: 'pm-rtl-list' });
    function renderRtl() {
      rtlList.textContent = '';
      const cur = (current && current.sources) || [];
      if (!cur.length) {
        const empty = el('div', { class: 'pm-empty', text: '还没有 RTL 源码。添加 .v/.sv 文件，或指定一个 filelist (.f)。' });
        empty.id = 'pm-rtl-empty';
        rtlList.appendChild(empty);
        return;
      }
      cur.forEach((s) => {
        const row = el('div', { class: 'pm-rtl-row', dataset: { path: s.path } },
          el('span', { class: 'pm-rtl-ico', html: icon('file', 13) }),
          el('code', { class: 'pm-rtl-path', text: s.path, attrs: { title: s.path } }),
          el('span', { class: 'pm-rtl-lang', text: s.language || '' }),
          el('button', { class: 'mini-btn pm-rtl-rm', type: 'button', text: '移除', attrs: { title: '从项目中移除这个文件（不删除磁盘文件）' } }),
        );
        row.querySelector('.pm-rtl-rm').addEventListener('click', () => apply({ remove_rtl: [s.path] }, { keepModal: true }));
        rtlList.appendChild(row);
      });
    }
    renderRtl();
    body.appendChild(rtlList);
    const rtlAdd = el('input', { id: 'pm-rtl-add', class: 'pm-input', type: 'text', placeholder: '添加 RTL 文件：绝对路径，或相对项目目录的路径（多个可用 ; 分隔）' });
    const rtlAddBtn = el('button', { class: 'mini-btn', id: 'pm-rtl-add-btn', type: 'button', text: '添加 RTL' });
    rtlAddBtn.addEventListener('click', () => {
      const raw = (rtlAdd.value || '').trim();
      if (!raw) { toast('请输入 RTL 文件路径', 'warn', { timeout: 1800 }); rtlAdd.focus(); return; }
      let parts = raw.split(';').map((x) => x.trim()).filter(Boolean);
      if (parts.length === 1 && /\.f(l|_list)?$/i.test(parts[0])) {
        apply({ filelist: joinPath(pd, parts[0]) }, { keepModal: true });
        return;
      }
      parts = parts.map((x) => joinPath(pd, x));
      apply({ add_rtl: parts }, { keepModal: true });
    });
    rtlAdd.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); rtlAddBtn.click(); } });
    body.appendChild(el('div', { class: 'pm-add' }, rtlAdd, rtlAddBtn));

    // filelist
    const flVal = (proj && proj.filelist) || sess.filelist || '';
    body.appendChild(el('div', { class: 'pm-sec' }, 'Filelist (.f)', el('span', { class: 'pm-hint', text: ' 解析 RTL、+incdir+、+define+、-v/-y、嵌套 -f；相对路径按 .f 所在目录解析' })));
    const flIn = el('input', { id: 'pm-filelist', class: 'pm-input', type: 'text', value: flVal, placeholder: '例如 rtl/files.f（相对项目目录），或绝对路径' });
    const flApply = el('button', { class: 'mini-btn', id: 'pm-filelist-apply', type: 'button', text: '应用 filelist' });
    flApply.addEventListener('click', () => {
      const v = (flIn.value || '').trim();
      apply({ filelist: v ? joinPath(pd, v) : null }, { keepModal: true });
    });
    const flClear = el('button', { class: 'mini-btn', id: 'pm-filelist-clear', type: 'button', text: '清除' });
    flClear.addEventListener('click', () => apply({ filelist: null }, { keepModal: true }));
    flIn.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); flApply.click(); } });
    body.appendChild(el('div', { class: 'pm-add' }, flIn, flApply, flClear));
    const flErr = (sess.filelist_errors || []);
    const flInfo = el('div', { class: 'pm-info', id: 'pm-filelist-info' });
    if (flVal) {
      flInfo.textContent = flErr.length
        ? `⚠ filelist 解析有 ${flErr.length} 个问题：${flErr.slice(0, 3).join('；')}`
        : `✓ filelist 已生效：${flVal}` + ((sess.incdirs || []).length ? `；incdir ${sess.incdirs.length} 个` : '') + ((sess.defines || []).length ? `；define ${sess.defines.length} 个` : '');
      if (flErr.length) flInfo.classList.add('is-warn');
    } else {
      flInfo.textContent = '未使用 filelist（也可以直接把 .f 拖进「添加 RTL」输入框）。';
    }
    body.appendChild(flInfo);

    // v0.25.0: manual compile context — include dirs + macro defines.  Used by
    // the pyslang source indexer (and merged with filelist-derived entries).
    const curIncdirs = ((proj && proj.incdirs) || sess.incdirs || []).join('; ');
    const curDefines = ((proj && proj.defines) || sess.defines || []).join('; ');
    body.appendChild(el('div', { class: 'pm-sec' }, '编译上下文（include 目录 / 宏定义）',
      el('span', { class: 'pm-hint', text: ' 供 pyslang 索引与 modcheck 使用；多个用 ; 或换行分隔' })));
    const incIn = el('input', {
      id: 'pm-incdirs', class: 'pm-input', type: 'text', value: curIncdirs,
      placeholder: 'include 目录，例如 rtl/inc; rtl/common（相对项目目录或绝对路径）',
    });
    const defIn = el('input', {
      id: 'pm-defines', class: 'pm-input', type: 'text', value: curDefines,
      placeholder: '宏定义，例如 DISABLE_SV_ASSERTION; WIDTH=8（等价 -DNAME / +define+NAME）',
    });
    const ctxApply = el('button', { class: 'mini-btn', id: 'pm-ctx-apply', type: 'button', text: '保存编译上下文' });
    const splitList = (v) => (v || '').split(/[;\n]/).map((x) => x.trim()).filter(Boolean);
    ctxApply.addEventListener('click', () => {
      apply({ incdirs: splitList(incIn.value), defines: splitList(defIn.value) }, { keepModal: true });
    });
    for (const [inp, btn] of [[incIn, ctxApply], [defIn, ctxApply]]) {
      inp.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); btn.click(); } });
    }
    const ctxInfo = el('div', { class: 'pm-info', id: 'pm-ctx-info' });
    const curIdx = (sess.index_diag && typeof sess.index_diag === 'object') ? sess.index_diag : null;
    if (curIdx && curIdx.errors) {
      ctxInfo.textContent = `⚠ pyslang 解析错误 ${curIdx.errors} 条 / include 缺失 ${curIdx.include_missing || 0} 个 —— 可能需要补充 include 目录或宏定义`;
      ctxInfo.classList.add('is-warn');
    } else if (sess.index_notes && sess.index_notes.length) {
      ctxInfo.textContent = `⚠ ${sess.index_notes.slice(0, 2).join('；')}`;
      ctxInfo.classList.add('is-warn');
    } else {
      ctxInfo.textContent = '未配置额外 include 目录 / 宏定义。';
    }
    body.appendChild(el('div', { class: 'pm-add' }, incIn));
    body.appendChild(el('div', { class: 'pm-add' }, defIn, ctxApply));
    body.appendChild(ctxInfo);

    // top + wave
    const grid = el('div', { class: 'pm-grid2' });
    const topWrap = el('div', {});
    topWrap.appendChild(el('div', { class: 'pm-sec' }, 'Top 模块'));
    const topIn = el('input', { id: 'pm-top', class: 'pm-input', type: 'text', value: topName, placeholder: '例如 tb（留空 = 自动猜测）', attrs: { list: 'pm-top-list' } });
    const dl = el('datalist', { id: 'pm-top-list' });
    Object.keys(defined).sort().forEach((n) => dl.appendChild(el('option', { value: n })));
    topWrap.appendChild(topIn);
    topWrap.appendChild(dl);
    const topInfo = el('div', { class: 'pm-info', id: 'pm-top-info' });
    if (missing && missing.top && missing.top.name && !missing.top.defined) { topInfo.textContent = `⚠ 设置中的 top「${missing.top.name}」没有找到源码定义`; topInfo.classList.add('is-warn'); }
    else if (topName) { topInfo.textContent = `✓ top「${topName}」已定义` + (defined[topName] ? `（${defined[topName].file}:${defined[topName].line}）` : ''); }
    else { topInfo.textContent = `未设置 top。源码中共定义 ${Object.keys(defined).length} 个 module。`; }
    topWrap.appendChild(topInfo);
    const topBtn = el('button', { class: 'mini-btn', id: 'pm-top-apply', type: 'button', text: '保存 top' });
    topBtn.addEventListener('click', () => apply({ top: (topIn.value || '').trim() || null }, { keepModal: true }));
    topIn.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); topBtn.click(); } });
    topWrap.appendChild(el('div', { class: 'pm-add' }, topBtn));
    grid.appendChild(topWrap);

    const waveWrap = el('div', {});
    waveWrap.appendChild(el('div', { class: 'pm-sec' }, '波形文件', el('span', { class: 'pm-hint', text: ' VCD (gz/bz2/xz) / FST / GHW / FSDB / VPD / WLF / SHM / VWDB' })));
    const waveIn = el('input', { id: 'pm-wave', class: 'pm-input', type: 'text', value: (proj && proj.wave) || run.wave_file || '', placeholder: '例如 /path/to/wave.vcd 或 /path/to/wave.fsdb' });
    waveWrap.appendChild(waveIn);
    const waveInfo = el('div', { class: 'pm-info', id: 'pm-wave-info' });
    waveInfo.textContent = sess.wave_error ? `⚠ ${sess.wave_error}` : (sess.wave ? `✓ 已加载：${sess.wave.signals || ''}`.replace(/：$/, '') : '当前没有加载波形。可以填路径后点「应用波形」。');
    if (sess.wave_error) waveInfo.classList.add('is-warn');
    waveWrap.appendChild(waveInfo);
    const waveApply = el('button', { class: 'mini-btn', id: 'pm-wave-apply', type: 'button', text: '应用波形' });
    waveApply.addEventListener('click', () => {
      const v = (waveIn.value || '').trim();
      apply({ wave_file: v ? joinPath(pd, v) : null }, { keepModal: true });
    });
    waveIn.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); waveApply.click(); } });
    const waveConv = el('button', { class: 'mini-btn', id: 'pm-wave-convert', type: 'button', text: '波形转换…' });
    waveConv.addEventListener('click', () => openConvertModal({ prefill: (waveIn.value || '').trim() }));
    waveWrap.appendChild(el('div', { class: 'pm-add' }, waveApply, waveConv));
    grid.appendChild(waveWrap);
    body.appendChild(grid);

    // footer
    const status = el('span', { class: 'pm-status', id: 'pm-status' });
    const done = el('button', { class: 'mini-btn', id: 'pm-done', type: 'button', text: '完成' });
    done.addEventListener('click', () => closeModalEl(m));
    const nameBtn = el('button', { class: 'mini-btn', id: 'pm-name-apply', type: 'button', text: '保存名称' });
    nameBtn.addEventListener('click', () => apply({ name: (nameIn.value || '').trim() }, { keepModal: true }));
    const foot = el('div', { class: 'pm-foot' }, status, nameBtn, done);
    body.appendChild(foot);

    card.appendChild(head);
    card.appendChild(body);
    m.appendChild(card);
    m.addEventListener('pointerdown', (ev) => { if (ev.target === m) closeModalEl(m); });
    document.body.appendChild(m);
    openModalEl(m);
    if (focusRtl) setTimeout(() => { try { rtlAdd.focus(); rtlAdd.scrollIntoView({ block: 'center' }); } catch { /* ignore */ } }, 80);
    return m;
  }

  /** POST /api/project/update; on success reload the page (modal reopens via ?project=1). */
  async function apply(patch, { keepModal = false } = {}) {
    const status = $('#pm-status');
    if (status) status.textContent = '保存中…';
    // v0.31.0: show the progress overlay IMMEDIATELY (before the POST) and ask
    // the server to skip building the session payload (`payload:false`): the
    // heavy load (huge VCD header / .wbw index / source index) then happens in
    // the reloaded page's boot tracker with a visible progress overlay, instead
    // of making the overlay appear only after the POST returns.
    const overlay = (t, x) => { try { if (window.__wbShowSwitchOverlay) window.__wbShowSwitchOverlay(t, x); } catch { /* ignore */ } };
    const hideOverlay = () => { try { if (window.__wbHideSwitchOverlay) window.__wbHideSwitchOverlay(); } catch { /* ignore */ } };
    overlay('正在应用项目设置…', '正在切换项目 / 波形…');
    try {
      const res = await api.projectUpdate(Object.assign({}, patch, { payload: false }));
      if (!res || !res.ok) throw new Error((res && res.error) || '保存失败');
      // v0.14.5: a top-only change never needs a page reload.  Apply the new
      // session in place (no flash: scroll / expanded tree / open tabs stay)
      // and re-render the project modal from it (it stays open, like before).
      if (keepModal && Object.keys(patch).length === 1 && 'top' in patch) {
        hideOverlay();
        // the fast path has no payload → fetch the (top-only) session on demand
        let sess = res.session || null;
        if (!sess) { try { sess = await api.getSession(); } catch { sess = null; } }
        if (sess) {
          updateSession(sess);
          if (typeof onSession === 'function') onSession(sess);
          toast(`已将 top 设为 ${sess.top || (sess.run && sess.run.top) || '(空)'}`, 'success', { timeout: 1600, key: 'project' });
        }
        openProjectModal();
        return;
      }
      // keep the overlay up across the reload (the new page paints #boot-overlay
      // from its first byte and /api/boot reports the real stages)
      toast('已更新项目，正在重新加载…', 'success', { timeout: 1400, key: 'project' });
      const u = new URL(location.href);
      u.searchParams.set('project', '1');
      if (keepModal) u.searchParams.set('project', '1');
      location.href = u.toString();
    } catch (err) {
      hideOverlay();
      const msg = String((err && err.message) || err);
      if (status) { status.textContent = '✗ ' + msg; status.classList.add('is-err'); }
      toast(`更新项目失败：${msg}`, 'error', { timeout: 4200, key: 'project' });
    }
  }

  /* --------------------------- convert modal ---------------------------- */
  async function openConvertModal({ prefill = '', to = 'fsdb' } = {}) {
    const old = $('#convert-modal');
    if (old) old.remove();
    const m = el('div', { class: 'modal', id: 'convert-modal', hidden: true, role: 'dialog', attrs: { 'aria-modal': 'true', 'aria-labelledby': 'convert-title' } });
    const card = el('div', { class: 'modal-card modal-card-convert' });
    const head = el('div', { class: 'modal-head' },
      el('div', { class: 'modal-title', id: 'convert-title', text: '波形格式转换' }),
      el('button', { class: 'tool-btn cv-x', type: 'button', 'aria-label': '关闭', html: CLOSE_X }),
    );
    head.querySelector('.cv-x').addEventListener('click', () => closeModalEl(m));
    const body = el('div', { class: 'modal-body' });

    const wave = (current && current.run && current.run.wave_file) || '';
    const srcIn = el('input', { id: 'cv-src', class: 'pm-input', type: 'text', value: prefill || wave || '', placeholder: '源波形文件：.vcd / .fsdb / .fst / .ghw' });
    const toSel = el('select', { id: 'cv-to', class: 'pm-input' },
      el('option', { value: 'fsdb', text: 'FSDB（Synopsys Verdi）' }),
      el('option', { value: 'vcd', text: 'VCD（通用文本波形）' }),
      el('option', { value: 'fst', text: 'FST（GTKWave / Verilator）' }),
    );
    toSel.value = to;
    const dstIn = el('input', { id: 'cv-dst', class: 'pm-input', type: 'text', placeholder: '输出路径（留空 = 与源文件同目录、同文件名换扩展名）' });
    const force = el('input', { id: 'cv-force', type: 'checkbox' });
    const engBox = el('div', { id: 'cv-engines', class: 'pm-engines', text: '正在检测转换器…' });
    const resBox = el('div', { id: 'cv-result', class: 'pm-result' });
    const runBtn = el('button', { class: 'btn btn-primary btn-sm', id: 'cv-run', type: 'button', text: '开始转换' });
    const openBtn = el('button', { class: 'mini-btn', id: 'cv-open', type: 'button', text: '在项目中打开结果波形', hidden: true });
    const closeBtn = el('button', { class: 'mini-btn', id: 'cv-close', type: 'button', text: '关闭' });
    closeBtn.addEventListener('click', () => closeModalEl(m));

    body.appendChild(el('div', { class: 'pm-sec', text: '源文件' }));
    body.appendChild(srcIn);
    body.appendChild(el('div', { class: 'pm-sec', text: '目标格式' }));
    body.appendChild(toSel);
    body.appendChild(el('div', { class: 'pm-sec', text: '输出路径' }));
    body.appendChild(dstIn);
    body.appendChild(el('label', { class: 'cv-force' }, force, el('span', { text: ' 覆盖已存在的目标文件' })));
    body.appendChild(el('div', { class: 'pm-sec', text: '本机转换器' }));
    body.appendChild(engBox);
    body.appendChild(el('div', { class: 'pm-info', text: 'FSDB 是 Synopsys 的专有格式：转换需要本机已安装 Verdi 的 fsdb2vcd / vcd2fsdb（或设置 WAVEBRIDGE_FSDB2VCD / WAVEBRIDGE_VCD2FSDB 指向可执行文件）；FST 需要 GTKWave 的 fst2vcd / vcd2fst。WaveBridge 不内嵌这些工具，也不会联网下载。' }));
    body.appendChild(resBox);
    body.appendChild(el('div', { class: 'pm-foot' }, runBtn, openBtn, closeBtn));

    card.appendChild(head);
    card.appendChild(body);
    m.appendChild(card);
    m.addEventListener('pointerdown', (ev) => { if (ev.target === m) closeModalEl(m); });
    document.body.appendChild(m);
    openModalEl(m);

    let lastOut = null;
    async function loadEngines() {
      try {
        const e = await api.convertEngines();
        const tools = e.tools || {};
        const can = e.can || {};
        engBox.textContent = '';
        const names = ['fsdb2vcd', 'vcd2fsdb', 'fst2vcd', 'vcd2fst', 'ghw2vcd'];
        for (const n of names) {
          const t = tools[n] || {};
          const row = el('div', { class: 'cv-eng' + (t.available ? ' is-ok' : ' is-missing'), dataset: { tool: n } },
            el('span', { class: 'cv-eng-dot', text: t.available ? '●' : '○' }),
            el('code', { text: n }),
            el('span', { class: 'cv-eng-state', text: t.available ? `可用 · ${t.path || ''}` : '未找到' }),
          );
          engBox.appendChild(row);
        }
        const hints = [];
        if (!can.fsdb_to_vcd) hints.push('FSDB → VCD 不可用（缺 fsdb2vcd）');
        if (!can.vcd_to_fsdb) hints.push('VCD → FSDB 不可用（缺 vcd2fsdb）');
        if (!can.vcd_to_fst) hints.push('VCD → FST 不可用（缺 vcd2fst）');
        if (!can.fst_to_vcd) hints.push('FST → VCD 不可用（缺 fst2vcd）');
        if (hints.length) engBox.appendChild(el('div', { class: 'pm-info is-warn', text: '⚠ ' + hints.join('；') + '。可设置环境变量（如 WAVEBRIDGE_VCD2FSDB=D:\\Synopsys\\Verdi\\bin\\vcd2fsdb.exe）或安装对应工具后刷新本窗口。' }));
        if (e.verdi_home) engBox.appendChild(el('div', { class: 'pm-info', text: `检测到 VERDI_HOME：${e.verdi_home}` }));
      } catch (err) {
        engBox.textContent = '检测转换器失败：' + ((err && err.message) || err);
      }
    }
    loadEngines();

    runBtn.addEventListener('click', async () => {
      const src = (srcIn.value || '').trim();
      if (!src) { resBox.textContent = '请先填写源波形文件路径'; resBox.className = 'pm-result is-err'; srcIn.focus(); return; }
      runBtn.disabled = true;
      resBox.textContent = '正在转换…';
      resBox.className = 'pm-result';
      openBtn.hidden = true;
      try {
        const bodyReq = { src, to: toSel.value, force: !!force.checked };
        const d = (dstIn.value || '').trim();
        if (d) bodyReq.dst = d;
        const r = await api.convert(bodyReq);
        if (r && r.ok) {
          lastOut = r.dst;
          resBox.className = 'pm-result is-ok';
          resBox.textContent = `✓ 已转换为 ${r.dst_format.toUpperCase()}：${r.dst}（${r.bytes || 0} 字节，${r.elapsed_s} s，${(r.engine || []).join(' → ')}）`;
          openBtn.hidden = false;
          toast('波形转换完成', 'success', { timeout: 2000, key: 'convert' });
        } else {
          resBox.className = 'pm-result is-err';
          resBox.textContent = '✗ ' + ((r && r.error) || '转换失败') + ((r && r.messages && r.messages.length) ? '\n' + r.messages.join('\n') : '');
        }
      } catch (err) {
        resBox.className = 'pm-result is-err';
        resBox.textContent = '✗ ' + ((err && err.message) || err);
      } finally {
        runBtn.disabled = false;
      }
    });
    openBtn.addEventListener('click', async () => {
      if (!lastOut) return;
      try {
        const r = await api.projectOpen(lastOut);
        if (r && r.ok) location.reload();
        else throw new Error((r && r.error) || '打开失败');
      } catch (err) {
        toast('打开结果波形失败：' + ((err && err.message) || err), 'error', { timeout: 3000 });
      }
    });
    return m;
  }

  /* ------------------------------- init --------------------------------- */
  ensureProjectButton();
  ensureBanner();
  updateSession(current);

  return {
    updateSession,
    openProjectModal,
    openConvert: openConvertModal,
    openMissing: openMissingModal,
    get missing() { return missing; },
  };
}
