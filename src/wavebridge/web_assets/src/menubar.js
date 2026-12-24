// WaveBridge viewer — desktop-style top application menu bar (v0.3).
//
// A horizontal menubar (#menubar, role=menubar) with dropdown menus and one
// level of flyout submenus (视图 → 时间单位).  Supports mouse and keyboard:
//   ←/→  switch top-level menus        ↑/↓  move through items
//   →    open a submenu / next menu    ←    close submenu / previous menu
//   Enter/Space execute                Esc  close (returns focus to the top button)
// Clicking outside closes the menu.  Desktop-only entries are evaluated every
// time the menu opens: in a plain browser they render disabled with
// title="桌面版可用"; once window.pywebview (or __wavebridgeDesktop) appears
// they become enabled without a reload.
import { el, clear, icon } from './util.js';

function isSelectable(it, disabled) {
  return !!it && !it.separator && !it.header && !disabled;
}

/**
 * @param {{host:HTMLElement, menus:Array, canUseDesktop:()=>boolean, onDesktopUnavailable?:()=>void}} opts
 */
export function createMenuBar({ host, menus, canUseDesktop, onDesktopUnavailable }) {
  if (!host) return { close() {}, open() {}, el: null };
  const topButtons = [];
  let openIndex = -1;
  let dropdown = null;
  let submenu = null;
  let subFor = -1;
  const active = { level: 0, index: -1 }; // level 0 = dropdown, 1 = submenu

  function itemDisabled(it) {
    let d = typeof it.disabled === 'function' ? !!it.disabled() : !!it.disabled;
    if (it.desktop && !canUseDesktop()) d = true;
    return d;
  }
  function itemTitle(it) {
    if (it.desktop && !canUseDesktop()) return '桌面版可用';
    return it.title || '';
  }

  /* ------------------------------ top buttons ---------------------------- */

  menus.forEach((m, i) => {
    const btn = el('button', {
      class: 'menubar-top', type: 'button', role: 'menuitem',
      'aria-haspopup': 'menu', 'aria-expanded': 'false',
      id: `mb-${m.id}`, dataset: { menu: m.id }, text: m.label,
      title: m.title || '',
    });
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (openIndex === i) { close(); return; }
      open(i);
    });
    btn.addEventListener('mouseenter', () => {
      if (openIndex >= 0 && openIndex !== i) open(i);
    });
    btn.addEventListener('keydown', (ev) => {
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
        ev.preventDefault();
        const next = (i + (ev.key === 'ArrowRight' ? 1 : -1) + menus.length) % menus.length;
        if (openIndex >= 0) open(next, { focusFirst: true });
        else topButtons[next].focus();
      } else if (ev.key === 'ArrowDown' || ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        open(i, { focusFirst: true });
      } else if (ev.key === 'Escape' && openIndex >= 0) {
        ev.preventDefault();
        close();
      }
    });
    topButtons.push(btn);
    // v0.13: keep the right-hand cluster (run meta + actions) at the far right
    const rightAnchor = host.querySelector('.menubar-right');
    if (rightAnchor) host.insertBefore(btn, rightAnchor); else host.appendChild(btn);
  });

  /* ------------------------------- rendering ----------------------------- */

  function renderDropdown() {
    const m = menus[openIndex];
    dropdown = el('div', { class: 'menubar-dropdown', role: 'menu', 'aria-label': m.label });
    for (const it of m.items) dropdown.appendChild(renderItem(it, 0));
    host.appendChild(dropdown);
    positionDropdown();
  }

  function renderItem(it, level, depth = 0) {
    if (it.separator) return el('div', { class: 'mb-sep', role: 'separator' });
    if (it.header) return el('div', { class: 'mb-header', role: 'presentation', text: it.header });
    const disabled = itemDisabled(it);
    const hasSub = level === 0 && Array.isArray(it.children);
    const checked = typeof it.checked === 'function' ? !!it.checked() : it.checked;
    const role = checked !== undefined ? 'menuitemradio' : 'menuitem';
    const row = el('button', {
      class: `mb-item${checked ? ' is-checked' : ''}${hasSub ? ' has-sub' : ''}`,
      type: 'button', role,
      'aria-checked': checked !== undefined ? (checked ? 'true' : 'false') : null,
      'aria-haspopup': hasSub ? 'menu' : null,
      'aria-expanded': hasSub ? 'false' : null,
      'aria-disabled': disabled ? 'true' : null,
      disabled: disabled || undefined,
      title: itemTitle(it),
      dataset: { level: String(level), label: it.label || '', desktop: it.desktop ? '1' : '' },
    },
      el('span', { class: 'mb-ico', html: checked !== undefined ? (checked ? icon('check', 12) : '') : (it.icon ? icon(it.icon, 13) : '') }),
      el('span', { class: 'mb-label', text: it.label }),
      it.shortcut ? el('kbd', { class: 'mb-kbd', text: it.shortcut }) : null,
      hasSub ? el('span', { class: 'mb-arrow', html: icon('chevron', 11) }) : null,
    );
    row.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (disabled) return;
      if (hasSub) { openSub(level, row, it); return; }
      const action = it.action;
      close({ restoreFocus: false });
      if (typeof action === 'function') {
        try { action(); } catch (err) { console.error('[WaveBridge] menu action failed', err); }
      }
    });
    row.addEventListener('mouseenter', () => {
      if (disabled) return;
      setActive(level, row);
      if (hasSub) openSub(level, row, it);
      else if (level === 0) closeSub();
    });
    row.addEventListener('mouseleave', () => { row.classList.remove('is-hover'); });
    return row;
  }

  function positionDropdown() {
    if (!dropdown) return;
    const btn = topButtons[openIndex];
    const r = btn.getBoundingClientRect();
    const h = host.getBoundingClientRect();
    dropdown.style.left = `${Math.round(r.left - h.left)}px`;
    dropdown.style.top = `${Math.round(r.bottom - h.top + 4)}px`;
  }

  function openSub(level, row, it) {
    if (level !== 0 || !dropdown) return;
    closeSub();
    const idx = Array.from(dropdown.children).indexOf(row);
    subFor = idx;
    submenu = el('div', { class: 'menubar-sub', role: 'menu', 'aria-label': it.label });
    for (const ch of it.children) {
      if (ch && ch.header) {
        submenu.appendChild(el('div', { class: 'mb-header', role: 'presentation', text: ch.header }));
        continue;
      }
      submenu.appendChild(renderItem(ch, 1));
    }
    dropdown.appendChild(submenu);
    // v0.11: position the flyout from viewport rects (position: fixed) instead
    // of offsetLeft/offsetTop arithmetic.  The submenu is a DOM child of the
    // dropdown, so the old `dropdown.offsetLeft + dropdown.offsetWidth + 2`
    // counted the dropdown's own X offset twice and pushed the flyout away
    // from its parent.  Fixed coordinates are independent of offsetParent /
    // border / padding and make the flip + viewport clamp exact.
    // A running `menuIn` animation sets a transform on the dropdown, which
    // would turn it into the containing block for fixed children — cancel it
    // before measuring so the submenu is anchored to the viewport.
    dropdown.style.animation = 'none';
    submenu.style.animation = 'none';
    submenu.style.position = 'fixed';
    submenu.style.right = 'auto';
    submenu.style.bottom = 'auto';
    submenu.style.margin = '0';
    const GAP = 2;       // px between the dropdown edge and the flyout
    const EDGE = 8;      // keep at least this much room to the viewport edge
    const dRect = dropdown.getBoundingClientRect();
    const rRect = row.getBoundingClientRect();
    const sw = submenu.offsetWidth;
    const sh = submenu.offsetHeight;
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;

    // Horizontal: hug the dropdown's right edge; flip left when there is no
    // room on the right, otherwise clamp inside the viewport.
    let leftAbs = dRect.right + GAP;
    if (leftAbs + sw > vw - EDGE) {
      const flipped = dRect.left - sw - GAP;
      leftAbs = flipped >= EDGE ? flipped : Math.max(EDGE, vw - EDGE - sw);
    }
    leftAbs = Math.max(EDGE, Math.min(leftAbs, Math.max(EDGE, vw - EDGE - sw)));

    // Vertical: align the flyout's first row with the hovered item, then
    // clamp so it never leaves the viewport.
    let topAbs = rRect.top - 2;
    topAbs = Math.min(topAbs, Math.max(EDGE, vh - EDGE - sh));
    topAbs = Math.max(EDGE, topAbs);

    submenu.style.left = `${Math.round(leftAbs)}px`;
    submenu.style.top = `${Math.round(topAbs)}px`;
    submenu.dataset.place = leftAbs >= dRect.right ? 'right' : 'left';
    row.setAttribute('aria-expanded', 'true');
    row.classList.add('is-sub-open');
  }

  function closeSub() {
    if (submenu) { submenu.remove(); submenu = null; }
    subFor = -1;
    if (dropdown) {
      for (const n of dropdown.querySelectorAll('.has-sub')) {
        n.setAttribute('aria-expanded', 'false');
        n.classList.remove('is-sub-open');
      }
    }
  }

  function itemsAt(level) {
    const box = level === 1 ? submenu : dropdown;
    if (!box) return [];
    return Array.from(box.children).filter((n) => n.classList.contains('mb-item'));
  }

  function setActive(level, row) {
    const box = level === 1 ? submenu : dropdown;
    if (box) for (const n of box.querySelectorAll(':scope > .mb-item')) n.classList.remove('is-active');
    if (row) row.classList.add('is-active');
    active.level = level;
    active.index = row ? Array.from(box.children).indexOf(row) : -1;
  }

  function firstSelectable(level) {
    return itemsAt(level).find((n) => !n.disabled) || null;
  }

  /* ------------------------------- open/close ---------------------------- */

  function open(index, { focusFirst = false } = {}) {
    close({ restoreFocus: false });
    openIndex = index;
    topButtons.forEach((b, i) => {
      b.classList.toggle('is-open', i === index);
      b.setAttribute('aria-expanded', i === index ? 'true' : 'false');
    });
    renderDropdown();
    active.level = 0;
    active.index = -1;
    document.addEventListener('pointerdown', onOutside, true);
    window.addEventListener('resize', onWindowChange);
    window.addEventListener('blur', onWindowChange);
    if (focusFirst) {
      const first = firstSelectable(0);
      if (first) { setActive(0, first); first.focus({ preventScroll: true }); }
      else topButtons[index].focus();
    }
  }

  function close({ restoreFocus = true } = {}) {
    closeSub();
    if (dropdown) { dropdown.remove(); dropdown = null; }
    const was = openIndex;
    openIndex = -1;
    active.level = 0;
    active.index = -1;
    topButtons.forEach((b) => {
      b.classList.remove('is-open');
      b.setAttribute('aria-expanded', 'false');
    });
    document.removeEventListener('pointerdown', onOutside, true);
    window.removeEventListener('resize', onWindowChange);
    window.removeEventListener('blur', onWindowChange);
    if (restoreFocus && was >= 0 && topButtons[was]) topButtons[was].focus({ preventScroll: true });
  }

  function onOutside(ev) {
    // v0.13: the right-hand cluster lives inside #menubar now; a click on it is
    // still "outside" the menu and closes any open dropdown.
    if (ev.target && ev.target.closest && ev.target.closest('.menubar-right')) { close({ restoreFocus: false }); return; }
    if (host.contains(ev.target)) return;
    close({ restoreFocus: false });
  }
  function onWindowChange() { close({ restoreFocus: false }); }

  /* ------------------------------- keyboard ------------------------------ */

  function moveIn(level, dir) {
    const items = itemsAt(level).filter((n) => !n.disabled);
    if (!items.length) return null;
    const box = level === 1 ? submenu : dropdown;
    const all = Array.from(box.children);
    let pos = -1;
    // Always continue from the focused row (hovering another row must not
    // hijack keyboard navigation).
    const focused = document.activeElement && document.activeElement.closest ? document.activeElement.closest('.mb-item') : null;
    if (focused && box.contains(focused)) pos = items.indexOf(focused);
    else if (active.level === level && active.index >= 0 && active.index < all.length) pos = items.indexOf(all[active.index]);
    let next = pos < 0 ? (dir > 0 ? 0 : items.length - 1) : (pos + dir + items.length) % items.length;
    const row = items[next];
    setActive(level, row);
    row.focus({ preventScroll: true });
    return row;
  }

  host.addEventListener('keydown', (ev) => {
    if (openIndex < 0) return;
    if (ev.defaultPrevented) return; // already handled by a top-level button
    const focused = document.activeElement && document.activeElement.closest ? document.activeElement.closest('.mb-item') : null;
    const level = focused ? Number(focused.dataset.level || 0) : active.level;
    const key = ev.key;
    if (key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      if (level === 1) {
        const parent = subFor >= 0 && dropdown ? dropdown.children[subFor] : null;
        closeSub();
        if (parent) { setActive(0, parent); parent.focus({ preventScroll: true }); }
        else topButtons[openIndex].focus({ preventScroll: true });
      } else close({ restoreFocus: true });
    } else if (key === 'ArrowDown') {
      ev.preventDefault();
      ev.stopPropagation();
      moveIn(level, 1);
    } else if (key === 'ArrowUp') {
      ev.preventDefault();
      ev.stopPropagation();
      moveIn(level, -1);
    } else if (key === 'Home' || key === 'End') {
      ev.preventDefault();
      const items = itemsAt(level).filter((n) => !n.disabled);
      if (items.length) {
        const row = key === 'Home' ? items[0] : items[items.length - 1];
        setActive(level, row);
        row.focus({ preventScroll: true });
      }
    } else if (key === 'ArrowRight') {
      ev.preventDefault();
      ev.stopPropagation();
      const row = focused || (level === 1 ? null : itemsAt(0)[active.index]);
      if (level === 0 && row && row.classList.contains('has-sub')) {
        const m = menus[openIndex];
        const idx = Array.from(dropdown.children).indexOf(row);
        openSub(0, row, m.items[idx]);
        const first = firstSelectable(1);
        if (first) { setActive(1, first); first.focus({ preventScroll: true }); }
      } else if (level === 0) {
        open((openIndex + 1) % menus.length, { focusFirst: true });
      }
    } else if (key === 'ArrowLeft') {
      ev.preventDefault();
      ev.stopPropagation();
      if (level === 1) {
        const parent = subFor >= 0 && dropdown ? dropdown.children[subFor] : null;
        closeSub();
        if (parent) { setActive(0, parent); parent.focus({ preventScroll: true }); }
      } else {
        open((openIndex - 1 + menus.length) % menus.length, { focusFirst: true });
      }
    } else if (key === 'Enter' || key === ' ') {
      ev.preventDefault();
      ev.stopPropagation();
      if (focused && !focused.disabled) focused.click();
    } else if (key === 'Tab') {
      close({ restoreFocus: false });
    }
  });

  // Clicking the host padding (not a button) should not close before a click
  // is handled; clicks on top buttons stop propagation.  Keep a click listener
  // on document for anything else.
  document.addEventListener('click', (ev) => {
    if (openIndex >= 0 && !host.contains(ev.target)) close({ restoreFocus: false });
  });

  return {
    el: host,
    open,
    close,
    get openIndex() { return openIndex; },
    get dropdown() { return dropdown; },
  };
}

export default createMenuBar;
