// WaveBridge viewer — v0.9/v0.10 live syntax highlight overlay for the source editor.
//
// The native <textarea id="code-editor"> stays the single source of truth for
// input, caret, selection, IME, undo/redo and copy/paste.  We only *paint* a
// token-coloured copy of its text in a <pre id="code-editor-hl"> that sits
// underneath the (now transparent-text) textarea, inside #code-editor-wrap.
//
// v0.10 — no line limit.  The overlay never keeps the whole file's DOM:
//   * only the lines visible in the textarea viewport (+ a small buffer) are
//     rendered, as absolutely positioned `.eh-line` rows inside <code>;
//   * the block-comment state at the start of every line is cached and only
//     re-scanned from the first changed line (editing the end of a 20k-line
//     file tokenises just the lines that changed);
//   * scrolling mirrors textarea.scrollTop/Left and re-renders the window.
// The overlay's scroll height equals the textarea's, so the native scrollbar
// (vertical & horizontal) stays the only scrollbar.
//
// All text reaches the DOM through textContent / createTextNode — never
// innerHTML — so source text such as `<img onerror=...>` is shown literally
// and cannot inject elements.
//
// No dependency on source.js: the caller passes the `highlight(line, state)`
// function so the overlay uses exactly the same tokenizer / classes as the
// read-only code view.

const CSS_HREF = '/src/editlive.css';
// Extra lines painted above/below the viewport so small scroll steps and one
// frame of lag never reveal a blank strip.
const WINDOW_BUFFER = 24;

function ensureCss() {
  if (typeof document === 'undefined') return;
  if (document.querySelector(`link[data-wb-css="${CSS_HREF}"]`)) return;
  const l = document.createElement('link');
  l.rel = 'stylesheet';
  l.href = CSS_HREF;
  l.dataset.wbCss = CSS_HREF;
  document.head.appendChild(l);
}

/**
 * Create (or recreate) the live-highlight overlay for the source editor.
 *
 * @param {object} opts
 * @param {HTMLElement} opts.wrap      #code-editor-wrap
 * @param {HTMLTextAreaElement} opts.textarea  #code-editor
 * @param {(line:string, state:{blockComment:boolean})=>Array<{start:number,end:number,cls:string}>} opts.highlight
 * @returns {{el:HTMLPreElement, update:(text?:string)=>void, syncScroll:()=>void,
 *            layout:()=>void, destroy:()=>void, readonly degraded:boolean,
 *            readonly lineCount:number}}
 */
export function createEditHighlighter({ wrap, textarea, highlight } = {}) {
  if (!wrap || !textarea || typeof highlight !== 'function') return null;
  ensureCss();

  // Defensive: drop a stale overlay from an interrupted edit session.
  const stale = wrap.querySelector('#code-editor-hl');
  if (stale) stale.remove();

  const pre = document.createElement('pre');
  pre.id = 'code-editor-hl';
  pre.className = 'code-edit-hl';
  pre.setAttribute('aria-hidden', 'true');
  const code = document.createElement('code');
  code.className = 'code-edit-hl-code';
  pre.appendChild(code);
  wrap.appendChild(pre);
  wrap.classList.add('is-live');
  wrap.classList.remove('is-degraded');

  let destroyed = false;
  let lastText = null;

  // Full logical text, split into lines.  Kept in JS only — never all in DOM.
  let lines = [];
  // stateIn[i] = 1 when line i starts inside a /* … */ block comment
  // (stateIn[lines.length] = state after the last line).  0/1 only.
  let stateIn = new Uint8Array(1);
  // rangeCache[i] = token ranges of line i (valid while stateIn[i] is known).
  let rangeCache = [];
  let renderedFirst = -1;
  let renderedLast = -1;
  let metrics = { lh: 20, padTop: 6, padBottom: 22, padLeft: 12, padRight: 24 };
  let metricSig = '';
  let lastPerf = null;

  function measure() {
    const cs = getComputedStyle(textarea);
    const fs = parseFloat(cs.fontSize) || 12;
    let lh = parseFloat(cs.lineHeight);
    if (!Number.isFinite(lh) || lh <= 0) lh = Math.round(fs * 1.6);
    const px = (v) => {
      const n = parseFloat(v);
      return Number.isFinite(n) ? n : 0;
    };
    const nextMetrics = {
      lh,
      padTop: px(cs.paddingTop),
      padBottom: px(cs.paddingBottom),
      padLeft: px(cs.paddingLeft),
      padRight: px(cs.paddingRight),
    };
    const sig = `${cs.fontFamily}|${cs.fontSize}|${cs.lineHeight}|${cs.letterSpacing}|${cs.fontWeight}|${cs.tabSize}|${cs.padding}`;
    if (sig === metricSig) {
      metrics = nextMetrics;
      return;
    }
    metricSig = sig;
    metrics = nextMetrics;
    // Mirror the textarea's text metrics so the overlay glyphs sit exactly on
    // top of the native (transparent) ones even if the theme changes fonts.
    pre.style.fontFamily = cs.fontFamily;
    pre.style.fontSize = cs.fontSize;
    pre.style.lineHeight = cs.lineHeight;
    pre.style.letterSpacing = cs.letterSpacing;
    pre.style.fontWeight = cs.fontWeight;
    pre.style.tabSize = cs.tabSize;
    pre.style.padding = cs.padding;
  }

  function layout() {
    if (destroyed) return;
    // Match the textarea's *client* box exactly (inside its scrollbar, if any).
    // offsetLeft / offsetTop are relative to #code-editor-wrap (position:absolute).
    pre.style.left = `${textarea.offsetLeft}px`;
    pre.style.top = `${textarea.offsetTop}px`;
    pre.style.width = `${textarea.clientWidth}px`;
    pre.style.height = `${textarea.clientHeight}px`;
    measure();
  }

  /** Tokenise line i (given the block-comment state before it) into cache. */
  function tokenizeLine(i, cur, cache, state) {
    const line = lines[i];
    if (!line) {
      cache[i] = [];
      return cur;
    }
    const st = { blockComment: cur === 1 };
    let ranges = [];
    try { ranges = highlight(line, st) || []; } catch { ranges = []; }
    cache[i] = ranges;
    if (state) state[i + 1] = st.blockComment ? 1 : 0;
    return st.blockComment ? 1 : 0;
  }

  /**
   * Install a new line array, recomputing cached block-comment states and
   * token ranges only for the changed region (plus any prefix whose state
   * was never computed).  Untouched suffix lines are reused verbatim.
   */
  function setLines(nextLines) {
    const prev = lines;
    const prevState = stateIn;
    const prevKnown = Math.min(prevState.length - 1, prev.length);
    const prevLen = prev.length;
    const nextLen = nextLines.length;

    // First / last differing line (common prefix & common suffix).
    const minLen = Math.min(prevLen, nextLen);
    let first = 0;
    while (first < minLen && prev[first] === nextLines[first]) first++;
    let last = Math.max(prevLen, nextLen) - 1;
    while (last >= first && last >= 0 && prev[last] === nextLines[last]) last--;

    lines = nextLines;
    const nState = new Uint8Array(nextLen + 1);
    const nCache = new Array(nextLen);

    // Everything before `first` is unchanged.  Recompute from there only when
    // the block-comment state entering `first` is not already known.
    const start = Math.min(first, prevKnown);
    for (let i = 0; i < start; i++) nCache[i] = rangeCache[i];
    for (let i = 0; i <= start; i++) nState[i] = prevState[i];
    let cur = nState[start];

    // Lines up to `last` always need re-tokenising; if the state entering
    // `first` was unknown, the unchanged lines before it do too.
    const upto = first > prevKnown ? Math.max(last, first - 1) : last;

    let j = start;
    for (; j < nextLen; j++) {
      if (
        j > upto && j < prevLen && j <= prevKnown
        && prevState[j] === cur
      ) {
        // Unchanged suffix and identical block-comment state → reuse it.
        for (let k = j; k < nextLen; k++) {
          nCache[k] = rangeCache[k];
          nState[k] = prevState[k];
        }
        nState[nextLen] = prevState[nextLen];
        break;
      }
      cur = tokenizeLine(j, cur, nCache, nState);
    }
    stateIn = nState;
    rangeCache = nCache;
  }

  function lineRanges(i) {
    if (rangeCache[i] == null) {
      // Lazily tokenise a line whose cache was not filled (e.g. a line that
      // became visible without being edited).  stateIn[i] is always valid.
      tokenizeLine(i, stateIn[i] === 1 ? 1 : 0, rangeCache, null);
    }
    return rangeCache[i] || [];
  }

  function windowRange() {
    const m = metrics;
    const ta = textarea;
    const st = ta.scrollTop || 0;
    const vh = ta.clientHeight || 1;
    const n = lines.length;
    let first = Math.floor((st - m.padTop) / m.lh) - WINDOW_BUFFER;
    let last = Math.ceil((st + vh - m.padTop) / m.lh) + WINDOW_BUFFER;
    if (first < 0) first = 0;
    if (last > n - 1) last = n - 1;
    if (last < first) last = first;
    return { first, last };
  }

  function render(force) {
    if (destroyed || !lines.length) return;
    const m = metrics;
    const range = windowRange();
    if (!force && range.first === renderedFirst && range.last === renderedLast) return;
    const frag = document.createDocumentFragment();
    for (let i = range.first; i <= range.last; i++) {
      const line = lines[i];
      const row = document.createElement('div');
      row.className = 'eh-line';
      row.dataset.line = String(i + 1);
      row.style.top = `${i * m.lh}px`;
      row.style.height = `${m.lh}px`;
      row.style.lineHeight = `${m.lh}px`;
      const ranges = lineRanges(i);
      let p = 0;
      const len = line.length;
      for (const r of ranges) {
        const a = Math.max(p, r.start | 0);
        const b = Math.min(len, Math.max(a, r.end | 0));
        if (a > p) row.appendChild(document.createTextNode(line.slice(p, a)));
        if (b > a) {
          const s = document.createElement('span');
          s.className = r.cls || '';
          s.textContent = line.slice(a, b);
          row.appendChild(s);
        }
        if (b > p) p = b;
      }
      if (p < len) row.appendChild(document.createTextNode(line.slice(p)));
      frag.appendChild(row);
    }
    code.replaceChildren(frag);
    code.style.height = `${lines.length * m.lh}px`;
    renderedFirst = range.first;
    renderedLast = range.last;
  }

  function update(text) {
    if (destroyed) return;
    const t0 = performance.now();
    const value = text == null ? textarea.value : String(text);
    lastText = value;
    const t1 = performance.now();
    layout();
    const nextLines = value.split('\n');
    const t2 = performance.now();
    setLines(nextLines);
    const t3 = performance.now();
    pre.hidden = false;
    pre.style.display = '';
    // Mirror native scroll offsets first so the visible window is computed
    // for the new viewport position, then paint that window.
    pre.scrollTop = textarea.scrollTop;
    pre.scrollLeft = textarea.scrollLeft;
    render(true);
    lastPerf = {
      total: performance.now() - t0, splitMs: t2 - t1, linesMs: t3 - t2,
      renderMs: performance.now() - t3, lines: lines.length, rows: code.childElementCount,
    };
  }

  function syncScroll() {
    if (destroyed || lastText == null) return;
    // Keep the overlay's geometry in step (the editor may have been resized or
    // its scrollbar toggled) then mirror the textarea's scroll offsets.
    layout();
    pre.scrollTop = textarea.scrollTop;
    pre.scrollLeft = textarea.scrollLeft;
    render(false);
  }

  function onResize() {
    layout();
    pre.scrollTop = textarea.scrollTop;
    pre.scrollLeft = textarea.scrollLeft;
    render(true);
  }

  let ro = null;
  try {
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => onResize());
      ro.observe(textarea);
      ro.observe(wrap);
    }
  } catch { ro = null; }
  window.addEventListener('resize', onResize);

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    window.removeEventListener('resize', onResize);
    if (ro) { try { ro.disconnect(); } catch { /* ignore */ } ro = null; }
    if (pre.parentNode) pre.parentNode.removeChild(pre);
    wrap.classList.remove('is-live', 'is-degraded');
  }

  return {
    el: pre,
    update,
    syncScroll,
    layout,
    destroy,
    // v0.10: there is no degraded / plain-text fallback any more.
    get degraded() { return false; },
    get lineCount() { return lines.length; },
    get renderedRange() { return { first: renderedFirst, last: renderedLast }; },
    get lastPerf() { return lastPerf; },
  };
}
