// WaveBridge viewer — resizable workbench layout.
//
// The workbench is a CSS grid:
//        ┌───────────────┬──────────┬──────────────────────────────┐
//        │ 层级 (tree)   │ splitter │ 源码 (source)                │  row 1  ← top
//        ├───────────────┴──────────┴──────────────────────────────┤
//        │                    splitter (full width)                  │  row 2
//        ├───────────────────────────────────────────────────────────┤
//        │ 波形 (wave) — full width                                  │  row 3
//        └───────────────────────────────────────────────────────────┘
//
// Three splitters:
//   #split-tree (vertical, col-resize)   hierarchy ↔ source width
//   #split-main (horizontal, row-resize) top row ↔ waveform height
//   #split-labels (vertical, col-resize) wave signal-name/value column ↔ plot
//
// State is persisted under `wavebridge.layout.v1` (separate from the view
// state key `wavebridge.view.v1:<run>:<wave>`):
//   {"treeW": 264, "topRatio": 0.42, "labelW": 322}
// `treeW` is the preferred hierarchy width in px; `topRatio` is the preferred
// top-row fraction of the available workbench height; `labelW` is the
// preferred wave label-column width in px (v0.4, min 160, max min(640, 60% of
// the window width, workbench width - 260px for the plot)).  All are clamped
// to legal values on every apply(), so window resizes / narrow windows keep
// the layout usable and never permanently overwrite the user's preference.
//
// Double-click a splitter (or press Enter on it) restores the defaults.
// Keyboard: ←/→ adjusts the hierarchy width, ↑/↓ adjusts the top-row height
// (Shift = larger step), Home/End = min/max.  On the label splitter ←/→
// adjusts the label column by 16px (Shift = 32px), Home/End = min/max,
// Enter = reset that splitter.  `?labels=<px>` overrides the persisted width.
import { clamp, safeStorageGet, safeStorageSet } from './util.js';

export const LAYOUT_KEY = 'wavebridge.layout.v1';
export const LAYOUT_DEFAULTS = Object.freeze({ treeW: 264, topRatio: 0.42, labelW: 322 });
export const LABEL_MIN = 160;
export const LABEL_MAX = 640;
export const LABEL_MAX_WINDOW_FRACTION = 0.6;
export const LABEL_PLOT_MIN = 260;

/** Must match `--split` in style.css. */
const SPLIT = 7;

function limits() {
  // Mirrors the @media (max-width: 1000px) / (max-height: 640px) rules in CSS.
  const narrowW = window.innerWidth <= 1000;
  const narrowH = window.innerHeight <= 640;
  return {
    treeMin: narrowW ? 170 : 200,
    codeMin: narrowW ? 300 : 360,
    topMin: narrowH ? 120 : 150,
    waveMin: narrowH ? 150 : 180,
    stepX: 16,
    stepY: 24,
    labelMin: LABEL_MIN,
    labelStep: 16,
  };
}

/** Max label-column width: 640px, 60% of the window, or leave 260px for the plot. */
function labelMaxFor(availW) {
  const byWindow = Math.round(window.innerWidth * LABEL_MAX_WINDOW_FRACTION);
  return Math.max(LABEL_MIN, Math.min(LABEL_MAX, byWindow, Math.round((availW || 0) - LABEL_PLOT_MIN)));
}

function num(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

export function loadLayoutState() {
  const out = { treeW: LAYOUT_DEFAULTS.treeW, topRatio: LAYOUT_DEFAULTS.topRatio, labelW: LAYOUT_DEFAULTS.labelW };
  const saved = safeStorageGet(LAYOUT_KEY);
  if (saved && typeof saved === 'object') {
    const tw = num(saved.treeW);
    const tr = num(saved.topRatio);
    const lw = num(saved.labelW);
    if (tw != null) out.treeW = tw;
    if (tr != null) out.topRatio = tr;
    if (lw != null) out.labelW = lw;
  }
  // Optional `?labels=<px>` URL override (the persisted preference is kept).
  try {
    const q = new URLSearchParams(window.location.search).get('labels');
    const qn = q == null || q === '' ? null : Number(q);
    if (qn != null && Number.isFinite(qn)) out.labelW = qn;
  } catch { /* ignore */ }
  out.topRatio = clamp(out.topRatio, 0.1, 0.9);
  out.treeW = clamp(out.treeW, 120, 2000);
  out.labelW = clamp(out.labelW, 100, 2000);
  return out;
}

export function saveLayoutState(state) {
  return safeStorageSet(LAYOUT_KEY, { treeW: state.treeW, topRatio: state.topRatio, labelW: state.labelW });
}

/**
 * Wire up the splitters.  Returns a small API for tests / debugging.
 * @param {{workbench?:HTMLElement, wave?:object, onChange?:Function}} opts
 */
export function setupLayout({ workbench, wave, onChange } = {}) {
  const wb = workbench || document.getElementById('workbench');
  const treeSplit = document.getElementById('split-tree');
  const mainSplit = document.getElementById('split-main');
  const labelSplit = document.getElementById('split-labels');
  if (!wb || !treeSplit || !mainSplit) return null;

  const pref = loadLayoutState();          // preferred (persisted) values
  const eff = { treeW: pref.treeW, topPx: 0, labelW: pref.labelW }; // effective (clamped) values
  let metrics = { availW: 0, availH: 0, treeMin: 200, treeMax: 400, topMin: 150, topMax: 300, codeMin: 360, waveMin: 180, labelMin: LABEL_MIN, labelMax: LABEL_MAX };
  let raf = 0;

  function measure() {
    const cs = getComputedStyle(wb);
    const padL = parseFloat(cs.paddingLeft) || 0;
    const padR = parseFloat(cs.paddingRight) || 0;
    const padT = parseFloat(cs.paddingTop) || 0;
    const padB = parseFloat(cs.paddingBottom) || 0;
    const availW = Math.max(0, wb.clientWidth - padL - padR);
    const availH = Math.max(0, wb.clientHeight - padT - padB);
    return { availW, availH };
  }

  function notify() {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      // wave.js also has a ResizeObserver, but nudge it explicitly so canvas,
      // ruler and label rows are redrawn immediately after a splitter drag.
      if (wave) {
        try {
          if (typeof wave._updatePlotHeight === 'function') wave._updatePlotHeight();
          if (typeof wave.scheduleDraw === 'function') wave.scheduleDraw();
        } catch { /* ignore */ }
      }
      if (typeof onChange === 'function') onChange();
    });
  }

  function apply() {
    const { availW, availH } = measure();
    const lim = limits();
    const treeMax = Math.max(lim.treeMin, availW - lim.codeMin - SPLIT);
    const topMax = Math.max(lim.topMin, availH - lim.waveMin - SPLIT);
    const labelMax = labelMaxFor(availW);
    eff.treeW = clamp(pref.treeW, lim.treeMin, treeMax);
    eff.topPx = clamp(pref.topRatio * availH, lim.topMin, topMax);
    eff.labelW = clamp(pref.labelW, lim.labelMin, labelMax);
    metrics = { availW, availH, treeMin: lim.treeMin, treeMax, topMin: lim.topMin, topMax, codeMin: lim.codeMin, waveMin: lim.waveMin, labelMin: lim.labelMin, labelMax };
    wb.style.setProperty('--tree-w', `${Math.round(eff.treeW)}px`);
    wb.style.setProperty('--top-h', `${Math.round(eff.topPx)}px`);
    wb.style.setProperty('--label-w', `${Math.round(eff.labelW)}px`);
    // ARIA values + tooltips for screen readers / tests
    treeSplit.setAttribute('aria-valuemin', String(lim.treeMin));
    treeSplit.setAttribute('aria-valuemax', String(Math.round(treeMax)));
    treeSplit.setAttribute('aria-valuenow', String(Math.round(eff.treeW)));
    treeSplit.setAttribute('aria-valuetext', `层级宽度 ${Math.round(eff.treeW)} 像素`);
    mainSplit.setAttribute('aria-valuemin', String(lim.topMin));
    mainSplit.setAttribute('aria-valuemax', String(Math.round(topMax)));
    mainSplit.setAttribute('aria-valuenow', String(Math.round(eff.topPx)));
    mainSplit.setAttribute('aria-valuetext', `上排高度 ${Math.round(eff.topPx)} 像素`);
    wb.dataset.treeW = String(Math.round(eff.treeW));
    wb.dataset.topH = String(Math.round(eff.topPx));
    wb.dataset.labelW = String(Math.round(eff.labelW));
    if (labelSplit) {
      labelSplit.setAttribute('aria-valuemin', String(lim.labelMin));
      labelSplit.setAttribute('aria-valuemax', String(Math.round(labelMax)));
      labelSplit.setAttribute('aria-valuenow', String(Math.round(eff.labelW)));
      labelSplit.setAttribute('aria-valuetext', `信号列宽度 ${Math.round(eff.labelW)} 像素`);
    }
    notify();
  }

  function persist() {
    saveLayoutState(pref);
  }

  function reset() {
    pref.treeW = LAYOUT_DEFAULTS.treeW;
    pref.topRatio = LAYOUT_DEFAULTS.topRatio;
    pref.labelW = LAYOUT_DEFAULTS.labelW;
    apply();
    persist();
  }

  /** Reset only the wave label column (double-click / Enter on #split-labels). */
  function resetLabels() {
    pref.labelW = LAYOUT_DEFAULTS.labelW;
    apply();
    persist();
  }

  /* ------------------------------- drag -------------------------------- */

  function startDrag(kind, ev) {
    if (ev.button != null && ev.button !== 0) return;
    const handle = kind === 'tree' ? treeSplit : kind === 'label' ? labelSplit : mainSplit;
    const startX = ev.clientX;
    const startY = ev.clientY;
    const startTree = eff.treeW;
    const startTop = eff.topPx;
    const startLabel = eff.labelW;
    let moved = false;
    let last = null;

    function move(e) {
      const lim = limits();
      if (kind === 'tree') {
        const dx = e.clientX - startX;
        if (Math.abs(dx) > 0) moved = true;
        const raw = startTree + dx;
        pref.treeW = clamp(raw, lim.treeMin, Math.max(lim.treeMin, metrics.availW - lim.codeMin - SPLIT));
        last = pref.treeW;
      } else if (kind === 'label') {
        const dx = e.clientX - startX;
        if (Math.abs(dx) > 0) moved = true;
        pref.labelW = clamp(startLabel + dx, lim.labelMin, labelMaxFor(metrics.availW));
        last = pref.labelW;
      } else {
        const dy = e.clientY - startY;
        if (Math.abs(dy) > 0) moved = true;
        const raw = startTop + dy;
        const topMax = Math.max(lim.topMin, metrics.availH - lim.waveMin - SPLIT);
        const topPx = clamp(raw, lim.topMin, topMax);
        pref.topRatio = metrics.availH > 0 ? topPx / metrics.availH : LAYOUT_DEFAULTS.topRatio;
        last = topPx;
      }
      apply();
      e.preventDefault();
    }

    function end(e) {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
      handle.classList.remove('is-dragging');
      document.body.classList.remove('is-resizing', 'resize-col', 'resize-row');
      if (moved) {
        persist();
        // swallow the click that follows a real drag (not relevant for
        // dblclick: a dblclick with movement is uncommon; reset still works)
        handle.dataset.lastDrag = '1';
        setTimeout(() => { delete handle.dataset.lastDrag; }, 0);
      }
      apply();
      if (e && e.type === 'pointerup') {
        try { handle.releasePointerCapture(e.pointerId); } catch { /* not captured */ }
      }
    }

    handle.classList.add('is-dragging');
    document.body.classList.add('is-resizing', kind === 'main' ? 'resize-row' : 'resize-col');
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
    try { handle.setPointerCapture(ev.pointerId); } catch { /* optional */ }
    ev.preventDefault();
  }

  treeSplit.addEventListener('pointerdown', (ev) => startDrag('tree', ev));
  mainSplit.addEventListener('pointerdown', (ev) => startDrag('main', ev));
  if (labelSplit) labelSplit.addEventListener('pointerdown', (ev) => startDrag('label', ev));

  /* --------------------------- double-click reset ---------------------- */

  function bindReset(handle) {
    handle.addEventListener('dblclick', (ev) => {
      ev.preventDefault();
      reset();
    });
  }
  bindReset(treeSplit);
  bindReset(mainSplit);
  if (labelSplit) {
    labelSplit.addEventListener('dblclick', (ev) => {
      ev.preventDefault();
      resetLabels();
    });
  }

  /* ----------------------------- keyboard ------------------------------ */

  treeSplit.addEventListener('keydown', (ev) => {
    const lim = limits();
    let handled = true;
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
      const step = ev.shiftKey ? lim.stepX * 2 : lim.stepX;
      pref.treeW = eff.treeW + (ev.key === 'ArrowRight' ? step : -step);
      apply();
      persist();
    } else if (ev.key === 'Home') {
      pref.treeW = lim.treeMin; apply(); persist();
    } else if (ev.key === 'End') {
      pref.treeW = metrics.treeMax; apply(); persist();
    } else if (ev.key === 'Enter') {
      reset();
    } else {
      handled = false;
    }
    if (handled) ev.preventDefault();
  });

  mainSplit.addEventListener('keydown', (ev) => {
    const lim = limits();
    let handled = true;
    if (ev.key === 'ArrowUp' || ev.key === 'ArrowDown') {
      const step = ev.shiftKey ? lim.stepY * 2 : lim.stepY;
      const topPx = clamp(eff.topPx + (ev.key === 'ArrowDown' ? step : -step), lim.topMin,
        Math.max(lim.topMin, metrics.availH - lim.waveMin - SPLIT));
      pref.topRatio = metrics.availH > 0 ? topPx / metrics.availH : LAYOUT_DEFAULTS.topRatio;
      apply();
      persist();
    } else if (ev.key === 'Home') {
      pref.topRatio = metrics.availH > 0 ? lim.topMin / metrics.availH : LAYOUT_DEFAULTS.topRatio;
      apply(); persist();
    } else if (ev.key === 'End') {
      pref.topRatio = metrics.availH > 0 ? Math.max(lim.topMin, metrics.availH - lim.waveMin - SPLIT) / metrics.availH : LAYOUT_DEFAULTS.topRatio;
      apply(); persist();
    } else if (ev.key === 'Enter') {
      reset();
    } else {
      handled = false;
    }
    if (handled) ev.preventDefault();
  });

  if (labelSplit) {
    labelSplit.addEventListener('keydown', (ev) => {
      const lim = limits();
      let handled = true;
      if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
        const step = ev.shiftKey ? lim.labelStep * 2 : lim.labelStep;
        pref.labelW = eff.labelW + (ev.key === 'ArrowRight' ? step : -step);
        apply();
        persist();
      } else if (ev.key === 'Home') {
        pref.labelW = lim.labelMin; apply(); persist();
      } else if (ev.key === 'End') {
        pref.labelW = metrics.labelMax; apply(); persist();
      } else if (ev.key === 'Enter') {
        resetLabels();
      } else {
        handled = false;
      }
      if (handled) ev.preventDefault();
    });
  }

  /* --------------------------- resize handling ------------------------- */

  let resizeTimer = 0;
  function onResize() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => apply(), 40);
  }
  window.addEventListener('resize', onResize);
  let ro = null;
  if (typeof ResizeObserver === 'function') {
    ro = new ResizeObserver(onResize);
    ro.observe(wb);
  }

  // Initial apply (callers may still be mid-boot; CSS vars take effect now).
  apply();

  return {
    key: LAYOUT_KEY,
    defaults: LAYOUT_DEFAULTS,
    get state() { return { treeW: pref.treeW, topRatio: pref.topRatio, labelW: pref.labelW }; },
    get effective() { return { treeW: eff.treeW, topPx: eff.topPx, labelW: eff.labelW }; },
    get metrics() { return { ...metrics }; },
    apply,
    reset,
    resetLabels,
    storageKey: LAYOUT_KEY,
  };
}

export const LAYOUT_SPLIT = SPLIT;
