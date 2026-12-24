// WaveBridge viewer — v0.11 draggable dialogs.
//
// Every floating dialog (logic / search / value search / jump-source / help /
// theme / offset / info modals, plus the multi-dimensional array panel) can be
// dragged by its header so it never has to cover the signals you are
// debugging.  Double-click a header to re-centre/reset it.  Positions are
// clamped to the viewport and remembered for the lifetime of the page.
//
// Self-contained: no edits to the dialogs themselves; it discovers `.modal`
// elements lazily (some are injected by theme.js / app.js later).
(function () {
  'use strict';

  const MARGIN = 8;
  const MIN_VISIBLE = 40;       // keep at least this much of the header on screen
  const saved = new WeakMap();  // card -> {left, top}
  const seen = new WeakSet();

  function injectCss() {
    if (document.getElementById('wb-modal-drag-css')) return;
    const st = document.createElement('style');
    st.id = 'wb-modal-drag-css';
    st.textContent = [
      '.modal-card .modal-head { cursor: move; user-select: none; touch-action: none; }',
      '.modal-card .modal-head button, .modal-card .modal-head a, .modal-card .modal-head input, .modal-card .modal-head select { cursor: pointer; }',
      '.modal-card.is-wb-dragging { transition: none !important; }',
      '.modal-card.is-wb-dragging .modal-head { cursor: grabbing; }',
      '.array-panel .arr-head { cursor: move; user-select: none; touch-action: none; }',
      '.array-panel .arr-head button, .array-panel .arr-head select { cursor: pointer; }',
      '.array-panel.is-wb-dragging { transition: none !important; }',
    ].join('\n');
    document.head.appendChild(st);
  }

  function viewport() {
    return { w: window.innerWidth || document.documentElement.clientWidth || 1280, h: window.innerHeight || document.documentElement.clientHeight || 800 };
  }

  /** Clamp a fixed-position card so its header stays reachable. */
  function clampCard(card, left, top) {
    const vp = viewport();
    const r = card.getBoundingClientRect();
    const w = r.width || card.offsetWidth || 320;
    const h = r.height || card.offsetHeight || 120;
    const maxL = Math.max(MARGIN, vp.w - Math.min(w, vp.w - 2 * MARGIN) - MARGIN);
    // keep the whole dialog inside the viewport when it fits; otherwise keep the
    // header reachable at the top (the body can extend past the bottom edge).
    const maxT = Math.max(MARGIN, vp.h - Math.min(h, vp.h - 2 * MARGIN) - MARGIN);
    // allow the card to hang off the left/right only if it is wider than the screen
    const l = Math.min(maxL, Math.max(Math.min(MARGIN, vp.w - w - MARGIN), left));
    const t = Math.min(maxT, Math.max(MARGIN, top));
    return { left: Math.round(l), top: Math.round(t) };
  }

  function place(card, left, top) {
    const p = clampCard(card, left, top);
    card.style.position = 'fixed';
    card.style.left = p.left + 'px';
    card.style.top = p.top + 'px';
    card.style.right = 'auto';
    card.style.bottom = 'auto';
    card.style.margin = '0';
    saved.set(card, p);
    return p;
  }

  function resetCard(card) {
    card.style.position = '';
    card.style.left = '';
    card.style.top = '';
    card.style.right = '';
    card.style.bottom = '';
    card.style.margin = '';
    saved.delete(card);
  }

  /** Re-apply / clamp a stored position when a dialog becomes visible. */
  function restore(card) {
    const s = saved.get(card);
    if (!s) return;
    if (card.offsetParent === null) return;
    place(card, s.left, s.top);
  }

  function attach(card, handle, host, opts) {
    if (!card || !handle || seen.has(card)) return;
    seen.add(card);
    let drag = null;

    const onDown = (ev) => {
      if (ev.button !== undefined && ev.button !== 0) return;
      if (ev.target && ev.target.closest && ev.target.closest('button, a, input, select, textarea, [role="button"], option')) return;
      if (opts && opts.ignore && ev.target && ev.target.closest(opts.ignore)) return;
      const r = card.getBoundingClientRect();
      drag = { sx: ev.clientX, sy: ev.clientY, left: r.left, top: r.top, w: r.width, h: r.height, moved: false, pid: ev.pointerId };
      card.classList.add('is-wb-dragging');
      if (host) host.classList.add('is-wb-dragging');
      try { handle.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
      ev.preventDefault();
      ev.stopPropagation();
    };
    const onMove = (ev) => {
      if (!drag) return;
      const dx = ev.clientX - drag.sx;
      const dy = ev.clientY - drag.sy;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 3) return;
      drag.moved = true;
      place(card, drag.left + dx, drag.top + dy);
      ev.preventDefault();
    };
    const onUp = (ev) => {
      if (!drag) return;
      try { handle.releasePointerCapture(drag.pid); } catch { /* ignore */ }
      drag = null;
      card.classList.remove('is-wb-dragging');
      if (host) host.classList.remove('is-wb-dragging');
      if (ev && ev.preventDefault) { try { ev.preventDefault(); } catch { /* ignore */ } }
    };
    handle.addEventListener('pointerdown', onDown);
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onUp);
    handle.addEventListener('pointercancel', onUp);
    handle.addEventListener('lostpointercapture', onUp);
    // double-click the header (not a button) → reset to the default centred spot
    handle.addEventListener('dblclick', (ev) => {
      if (ev.target && ev.target.closest && ev.target.closest('button, a, input, select, textarea, [role="button"]')) return;
      ev.preventDefault();
      resetCard(card);
    });

    if (host && host.classList && host.classList.contains('modal')) {
      // keep the stored position in view on reopen / window resize
      const mo = new MutationObserver(() => { if (!host.hidden) restore(card); });
      mo.observe(host, { attributes: true, attributeFilter: ['hidden', 'class'] });
      host.addEventListener('transitionend', () => { if (!host.hidden) restore(card); });
    }
  }

  function scan() {
    document.querySelectorAll('.modal').forEach((modal) => {
      const card = modal.querySelector('.modal-card');
      const head = card && card.querySelector('.modal-head');
      if (card && head) attach(card, head, modal);
    });
    // array panel (created by arraypanel.js) — drag by its header
    const arr = document.getElementById('array-panel');
    const arrHead = arr && arr.querySelector('.arr-head');
    if (arr && arrHead && !seen.has(arr)) {
      seen.add(arr);
      let drag = null;
      arrHead.addEventListener('pointerdown', (ev) => {
        if (ev.button !== 0) return;
        if (ev.target.closest('button, select, input')) return;
        const r = arr.getBoundingClientRect();
        drag = { sx: ev.clientX, sy: ev.clientY, left: r.left, top: r.top };
        arr.classList.add('is-wb-dragging');
        try { arrHead.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
        ev.preventDefault();
      });
      arrHead.addEventListener('pointermove', (ev) => {
        if (!drag) return;
        const dx = ev.clientX - drag.sx, dy = ev.clientY - drag.sy;
        if (Math.abs(dx) + Math.abs(dy) < 3 && arr.style.position !== 'fixed') return;
        // array panel was absolute right:12px → convert to fixed at the drag start
        place(arr, drag.left + dx, drag.top + dy);
        arr.style.zIndex = '60';
      });
      const end = (ev) => { drag = null; arr.classList.remove('is-wb-dragging'); };
      arrHead.addEventListener('pointerup', end);
      arrHead.addEventListener('pointercancel', end);
      arrHead.addEventListener('lostpointercapture', end);
    }
  }

  let started = false;
  function init() {
    if (started) return;
    started = true;
    injectCss();
    scan();
    // dialogs are injected lazily (theme.js, info modals) → rescan on mutations
    const bodyObs = new MutationObserver(() => { scan(); });
    bodyObs.observe(document.body, { childList: true, subtree: true });
    window.addEventListener('resize', () => { document.querySelectorAll('.modal').forEach((m) => { if (!m.hidden) { const c = m.querySelector('.modal-card'); if (c) restore(c); } }); });
    window.__wavebridgeModalDrag = {
      reset(selector) { const c = document.querySelector(selector); if (c) resetCard(c); },
      saved(selector) { const c = document.querySelector(selector); const p = c ? saved.get(c) : null; return p ? { ...p } : null; },
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
