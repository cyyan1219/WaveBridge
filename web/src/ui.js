// WaveBridge viewer — transient UI: toasts, candidate chooser, context menu.
import { el, clear, icon, clamp } from './util.js';

/* --------------------------------- Toasts -------------------------------- */

const TOAST_ICON = { info: 'info', success: 'checkCircle', warn: 'warn', error: 'error' };

export function createToaster(host) {
  const active = new Set();

  function dismiss(node) {
    if (!node || !active.has(node)) return;
    active.delete(node);
    node.classList.add('is-out');
    setTimeout(() => node.remove(), 220);
  }

  function show(message, type = 'info', { timeout = 3600, key = '' } = {}) {
    if (!host) return { dismiss() {} };
    // collapse identical pending toasts (e.g. repeated clicks on the same token)
    if (key) {
      for (const node of active) {
        if (node.dataset.key === key && !node.classList.contains('is-out')) {
          const t = node.querySelector('.toast-msg');
          if (t) t.textContent = message;
          // v0.5: re-arm the auto-dismiss timer for the updated message (the
          // old timer would otherwise remove the refreshed toast too early).
          if (node._toastTimer) clearTimeout(node._toastTimer);
          node._toastTimer = 0;
          if (timeout > 0) node._toastTimer = setTimeout(() => dismiss(node), timeout);
          return { dismiss: () => dismiss(node) };
        }
      }
    }
    while (active.size >= 4) dismiss(active.values().next().value);
    const kind = TOAST_ICON[type] ? type : 'info';
    const node = el('div', { class: `toast toast-${kind}`, role: 'status', dataset: { type: kind, key } },
      el('span', { class: 'toast-ico', html: icon(TOAST_ICON[kind], 15) }),
      el('span', { class: 'toast-msg', text: String(message) }),
      el('button', { class: 'toast-x', type: 'button', 'aria-label': '关闭提示', html: icon('close', 11), on: { click: () => dismiss(node) } }),
    );
    host.appendChild(node);
    active.add(node);
    if (timeout > 0) {
      node._toastTimer = setTimeout(() => dismiss(node), timeout);
      node.addEventListener('mouseenter', () => { clearTimeout(node._toastTimer); node._toastTimer = 0; }, { once: true });
    }
    return { dismiss: () => dismiss(node) };
  }

  return { show, dismiss, host };
}

/* ----------------------------- Candidate menu ---------------------------- */

/**
 * Popover used when a source token maps to several waveform instances.
 * @param {{x:number,y:number,text:string,kind?:string,signals:Array,onPick:(sig:any)=>void,onCancel?:()=>void}} opts
 */
export function showCandidateMenu({ x, y, text, kind = '', signals, onPick, onCancel }) {
  const prev = document.querySelector('.candidate-menu');
  if (prev) prev.remove();
  clear(document.querySelectorAll('.candidate-menu'));

  const menu = el('div', { class: 'candidate-menu', role: 'dialog', 'aria-label': '选择实例或信号' });
  const head = el('div', { class: 'cand-head' },
    el('div', { class: 'cand-title' },
      el('span', { class: 'cand-ico', html: icon('layers', 14) }),
      el('span', { text: '选择要添加的实例' }),
      el('code', { class: 'cand-token', text }),
    ),
    el('div', { class: 'cand-sub', text: `源码中的 “${text}” 对应 ${signals.length} 个波形信号` }),
  );
  const list = el('div', { class: 'cand-list', role: 'listbox' });
  let index = 0;
  let closed = false;

  const items = signals.map((sig, i) => {
    const btn = el('button', {
      class: 'candidate-item', type: 'button', role: 'option', dataset: { id: sig.id, path: sig.path },
      title: `${sig.path}  ·  ${sig.width} bit${sig.direction ? `  ·  ${sig.direction}` : ''}`,
    },
      el('span', { class: 'cand-item-ico', html: icon(sig.width > 1 ? 'bus' : 'pulse', 14) }),
      el('span', { class: 'cand-item-main' },
        el('span', { class: 'cand-path' },
          el('span', { class: 'cand-scope', text: (sig.scope || '').replace(/^tb\.?/, '') || 'tb' }),
          el('span', { class: 'cand-dot', text: '·' }),
          el('span', { class: 'cand-name', text: sig.name }),
        ),
        el('span', { class: 'cand-meta', text: `${sig.path}  ·  ${sig.width} bit${sig.direction && sig.direction !== 'internal' ? `  ·  ${sig.direction}` : ''}` }),
      ),
      el('span', { class: 'cand-width', text: `[${sig.width}]` }),
    );
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      pick(i);
    });
    return btn;
  });

  function paint() {
    items.forEach((b, i) => {
      b.classList.toggle('is-active', i === index);
      b.setAttribute('aria-selected', i === index ? 'true' : 'false');
    });
    const cur = items[index];
    if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
  }

  function close(cancel = true) {
    if (closed) return;
    closed = true;
    document.removeEventListener('pointerdown', onOutside, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onResize);
    window.removeEventListener('blur', onResize);
    menu.remove();
    if (cancel && onCancel) onCancel();
  }

  function pick(i) {
    const sig = signals[i];
    if (!sig) return;
    closed = true;
    document.removeEventListener('pointerdown', onOutside, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onResize);
    window.removeEventListener('blur', onResize);
    menu.remove();
    onPick(sig);
  }

  function onOutside(ev) {
    if (!menu.contains(ev.target)) close(true);
  }
  function onResize() {
    close(true);
  }
  function onKey(ev) {
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      close(true);
    } else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      ev.preventDefault();
      const dir = ev.key === 'ArrowDown' ? 1 : -1;
      index = (index + dir + items.length) % items.length;
      paint();
    } else if (ev.key === 'Home' || ev.key === 'End') {
      ev.preventDefault();
      index = ev.key === 'Home' ? 0 : items.length - 1;
      paint();
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      pick(index);
    }
  }

  items.forEach((b, i) => b.addEventListener('mouseenter', () => { index = i; paint(); }));
  list.append(...items);
  menu.append(head, list,
    el('div', { class: 'cand-foot' },
      el('span', { html: '<kbd>↑</kbd><kbd>↓</kbd> 选择' }),
      el('span', { html: '<kbd>Enter</kbd> 添加' }),
      el('span', { html: '<kbd>Esc</kbd> 取消' }),
    ),
  );
  document.body.appendChild(menu);
  // measure & clamp into the viewport
  const rect = menu.getBoundingClientRect();
  const left = clamp(x - 8, 8, Math.max(8, window.innerWidth - rect.width - 8));
  let top = y + 10;
  if (top + rect.height > window.innerHeight - 8) top = Math.max(8, y - rect.height - 10);
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;

  setTimeout(() => {
    if (closed) return;
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', onResize);
    window.addEventListener('blur', onResize);
    paint();
    const first = items[0];
    if (first) first.focus({ preventScroll: true });
  }, 0);

  return { close, el: menu };
}

/* ------------------------------ Context menu ----------------------------- */

/**
 * Popup context menu with native submenu support (v0.4).
 *
 * Item shapes:
 *   {label, icon?, action?, danger?, disabled?, separator?, shortcut?, checked?, header?, hint?, cmd?, children?}
 *   {header: '进制'}                       → non-interactive group title
 *   {label:'HEX', checked:true, ...}       → radio/check item (role=menuitemradio)
 *   {label:'进制', children:[...]}         → submenu parent (aria-haspopup=menu, ▸ arrow)
 *   {label:'显示为模拟波形', checked:false, hint:'仅多 bit 信号', disabled:true}
 * `cmd` (optional) is copied to `data-cmd` on the row so tests / automation can
 * address items without depending on their exact label.
 *
 * Submenus open on hover (mouseenter) or click / → / Enter, are positioned to
 * the right of the parent panel, flip left / clamp when they would overflow
 * the viewport, and support arbitrary nesting.  A single keyboard handler
 * operates on the deepest open panel: ↑/↓ move, Home/End jump, →/Enter open a
 * submenu (or activate a leaf), ←/Esc return to the parent (Esc on the root
 * closes everything), Tab / outside pointerdown / resize / blur close all.
 *
 * @param {{x:number,y:number,items:Array<object>,onClose?:Function,label?:string}} opts
 */
export function showContextMenu({ x, y, items, onClose, label = '波形行菜单' }) {
  // Only one menu tree can be open at a time — close the previous one cleanly
  // (including its document-level listeners) before building the new one.
  const prevClose = window.__wbCtxClose;
  if (typeof prevClose === 'function') { try { prevClose(); } catch { /* ignore */ } }
  document.querySelectorAll('.context-menu, .ctx-submenu').forEach((n) => n.remove());

  const panels = [];
  let closed = false;
  let seq = 0;

  function topPanel() { return panels[panels.length - 1] || null; }
  function selectable(p) {
    return p.items.map((it, i) => (!it.separator && !it.disabled && !it.header ? i : -1)).filter((i) => i >= 0);
  }

  function close() {
    if (closed) return;
    closed = true;
    document.removeEventListener('pointerdown', onOutside, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', close);
    window.removeEventListener('blur', close);
    for (const p of panels) p.menu.remove();
    panels.length = 0;
    if (window.__wbCtxClose === close) window.__wbCtxClose = null;
    if (onClose) onClose();
  }

  function pick(p, i) {
    const it = p.items[i];
    if (!it || it.disabled || it.separator || it.header) return;
    if (it.children && it.children.length) { openSub(p, i); return; }
    if (typeof it.action !== 'function') return;
    close();
    it.action();
  }

  function paint(p) {
    for (const r of p.rows) r.classList.toggle('is-active', Number(r.dataset.index) === p.index);
  }

  function focusRow(p, idx) {
    const r = p.rows.find((x) => Number(x.dataset.index) === idx);
    if (r && typeof r.focus === 'function') {
      try { r.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  /** Remove every panel deeper than `keep` (exclusive). */
  function truncate(keep) {
    while (panels.length > keep) {
      const q = panels.pop();
      if (q.parent && q.parent.expandedIndex === q.parentIndex) q.parent.expandedIndex = -1;
      if (q.parentRow) {
        q.parentRow.setAttribute('aria-expanded', 'false');
        q.parentRow.classList.remove('is-open');
      }
      q.menu.remove();
    }
  }

  function move(p, dir) {
    const sel = selectable(p);
    if (!sel.length) return;
    const pos = sel.indexOf(p.index);
    p.index = sel[(pos + dir + sel.length) % sel.length];
    paint(p);
    focusRow(p, p.index);
  }

  function positionPanel(menu, anchorRow, parentMenu, parentIndex) {
    const mr = menu.getBoundingClientRect();
    if (!parentMenu) {
      const left = clamp(x, 8, Math.max(8, window.innerWidth - mr.width - 8));
      let top = y;
      if (top + mr.height > window.innerHeight - 8) top = Math.max(8, window.innerHeight - mr.height - 8);
      menu.style.left = `${Math.round(left)}px`;
      menu.style.top = `${Math.round(top)}px`;
      return;
    }
    const pr = parentMenu.getBoundingClientRect();
    const rr = anchorRow.getBoundingClientRect();
    let left = pr.right + 2;
    if (left + mr.width > window.innerWidth - 8) left = pr.left - mr.width - 2;
    left = clamp(left, 8, Math.max(8, window.innerWidth - mr.width - 8));
    let top = rr.top - 5;
    if (top + mr.height > window.innerHeight - 8) top = window.innerHeight - mr.height - 8;
    top = clamp(top, 8, Math.max(8, window.innerHeight - mr.height - 8));
    menu.style.left = `${Math.round(left)}px`;
    menu.style.top = `${Math.round(top)}px`;
  }

  function buildPanel(panelItems, opts = {}) {
    const { parent = null, parentIndex = -1, parentRow = null } = opts;
    const isSub = !!parent;
    const menu = el('div', {
      class: isSub ? 'ctx-submenu' : 'context-menu',
      role: 'menu', 'aria-label': isSub ? `${label} · 子菜单` : label, tabindex: '-1',
    });
    const p = { menu, items: panelItems, rows: [], index: -1, parent, parentIndex, parentRow, expandedIndex: -1, subFor: -1 };
    panelItems.forEach((it, i) => {
      if (it.separator) {
        menu.appendChild(el('div', { class: 'ctx-sep', role: 'separator' }));
        return;
      }
      if (it.header) {
        menu.appendChild(el('div', { class: 'ctx-header', role: 'presentation', text: it.header }));
        return;
      }
      const hasSub = !!(it.children && it.children.length);
      const row = el('button', {
        class: `ctx-item${it.danger ? ' is-danger' : ''}${it.checked ? ' is-checked' : ''}${it.radixItem ? ' is-radix' : ''}${hasSub ? ' has-submenu' : ''}`,
        type: 'button',
        role: hasSub || it.checked === undefined ? 'menuitem' : 'menuitemradio',
        'aria-checked': !hasSub && it.checked !== undefined ? (it.checked ? 'true' : 'false') : null,
        'aria-haspopup': hasSub ? 'menu' : null,
        'aria-expanded': hasSub ? 'false' : null,
        'aria-disabled': it.disabled ? 'true' : null,
        disabled: it.disabled || undefined,
        title: it.title || (it.disabled && it.hint ? it.hint : null),
        dataset: { index: String(i), ...(it.cmd ? { cmd: String(it.cmd) } : {}) },
      },
        el('span', { class: 'ctx-ico', html: it.checked !== undefined ? (it.checked ? icon('check', 12) : '') : (it.icon ? icon(it.icon, 13) : '') }),
        el('span', { class: 'ctx-label', text: it.label }),
        it.hint ? el('span', { class: 'ctx-hint', text: it.hint }) : null,
        it.shortcut ? el('kbd', { class: 'ctx-kbd', text: it.shortcut }) : null,
        hasSub ? el('span', { class: 'ctx-arrow', html: icon('chevron', 11), attrs: { 'aria-hidden': 'true' } }) : null,
      );
      if (hasSub) {
        const subId = `wb-ctx-sub-${++seq}`;
        p.subIds = p.subIds || {};
        p.subIds[i] = subId;
        row.setAttribute('aria-controls', subId);
      }
      row.addEventListener('click', (ev) => { ev.stopPropagation(); p.index = i; paint(p); pick(p, i); });
      row.addEventListener('mouseenter', () => {
        // Already active & its submenu (if any) is already the top panel → nothing to do.
        if (p.index === i && (p.expandedIndex === i || (topPanel() !== p && !hasSub))) return;
        p.index = i;
        paint(p);
        if (hasSub) openSub(p, i);
        else truncate(panels.indexOf(p) + 1);
      });
      p.rows.push(row);
      menu.appendChild(row);
    });
    return p;
  }

  /** Open the submenu of item `i` in panel `p` (creating / repositioning it). */
  function openSub(p, i) {
    const it = p.items[i];
    if (!it || it.disabled || !it.children || !it.children.length) return;
    const at = panels.indexOf(p);
    if (at < 0) return;
    if (at !== panels.length - 1) truncate(at + 1);
    if (p.expandedIndex === i && p.subPanel && panels[panels.length - 1] === p.subPanel) {
      focusRow(p.subPanel, p.subPanel.index >= 0 ? p.subPanel.index : (selectable(p.subPanel)[0] ?? -1));
      return;
    }
    truncate(at + 1);
    const row = p.rows.find((r) => Number(r.dataset.index) === i);
    if (!row) return;
    const sub = buildPanel(it.children, { parent: p, parentIndex: i, parentRow: row });
    sub.menu.id = (p.subIds && p.subIds[i]) || sub.menu.id;
    sub.menu.setAttribute('data-for', String(it.cmd || it.label || i));
    sub.menu.style.visibility = 'hidden';
    document.body.appendChild(sub.menu);
    positionPanel(sub.menu, row, p.menu, i);
    sub.menu.style.visibility = '';
    row.setAttribute('aria-expanded', 'true');
    row.classList.add('is-open');
    p.expandedIndex = i;
    p.subPanel = sub;
    panels.push(sub);
    const sel = selectable(sub);
    sub.index = sel.length ? sel[0] : -1;
    paint(sub);
    focusRow(sub, sub.index);
  }

  function closeOneLevel() {
    const p = topPanel();
    if (!p) return;
    if (panels.length <= 1) { close(); return; }
    const at = panels.indexOf(p);
    const parent = p.parent;
    const pi = p.parentIndex;
    truncate(at);
    if (parent) {
      parent.index = pi;
      paint(parent);
      focusRow(parent, pi);
    }
  }

  function onOutside(ev) {
    if (panels.some((p) => p.menu.contains(ev.target))) return;
    close();
  }
  function onKey(ev) {
    const p = topPanel();
    if (!p) return;
    const key = ev.key;
    if (key === 'Escape') {
      ev.preventDefault(); ev.stopPropagation();
      closeOneLevel();
      return;
    }
    if (key === 'ArrowDown' || key === 'ArrowUp') {
      ev.preventDefault(); ev.stopPropagation();
      if (p.index < 0) {
        const sel = selectable(p);
        if (sel.length) { p.index = sel[key === 'ArrowDown' ? 0 : sel.length - 1]; paint(p); focusRow(p, p.index); }
      } else move(p, key === 'ArrowDown' ? 1 : -1);
      return;
    }
    if (key === 'Home' || key === 'End') {
      ev.preventDefault(); ev.stopPropagation();
      const sel = selectable(p);
      if (sel.length) { p.index = sel[key === 'Home' ? 0 : sel.length - 1]; paint(p); focusRow(p, p.index); }
      return;
    }
    if (key === 'ArrowRight' || key === 'Enter' || key === ' ') {
      ev.preventDefault(); ev.stopPropagation();
      if (p.index < 0) return;
      const it = p.items[p.index];
      if (it && it.children && it.children.length) openSub(p, p.index);
      else if (key !== 'ArrowRight') pick(p, p.index);
      return;
    }
    if (key === 'ArrowLeft') {
      ev.preventDefault(); ev.stopPropagation();
      if (panels.length > 1) closeOneLevel();
      return;
    }
    if (key === 'Tab') { close(); }
  }

  const root = buildPanel(items, {});
  panels.push(root);
  document.body.appendChild(root.menu);
  positionPanel(root.menu, null, null, -1);
  window.__wbCtxClose = close;
  setTimeout(() => {
    if (closed) return;
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', close);
    window.addEventListener('blur', close);
    try { root.menu.focus({ preventScroll: true }); } catch { /* ignore */ }
  }, 0);
  return { close, el: root.menu };
}
