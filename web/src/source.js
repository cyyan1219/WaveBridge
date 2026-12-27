// WaveBridge viewer — source panel: file tabs, syntax highlighting, linked
// signal tokens (drag / click / double-click / Ctrl+click), jump-to-line.
import { el, clear, icon, basename, sleep, fmtTime } from './util.js';
import { showContextMenu } from './ui.js';
import { createEditHighlighter } from './editlive.js';

/** v0.9: source-panel-owned stylesheet (editor live highlight + trace data view). */
const SOURCE_CSS_HREF = '/src/editlive.css';
function ensureSourceCss() {
  try {
    if (document.querySelector(`link[data-wb-css="${SOURCE_CSS_HREF}"]`)) return;
    const l = document.createElement('link');
    l.rel = 'stylesheet';
    l.href = SOURCE_CSS_HREF;
    l.dataset.wbCss = SOURCE_CSS_HREF;
    document.head.appendChild(l);
  } catch { /* stylesheet is progressive enhancement */ }
}

const KEYWORDS = new Set([
  'module', 'endmodule', 'interface', 'endinterface', 'package', 'endpackage',
  'program', 'endprogram', 'class', 'endclass', 'function', 'endfunction',
  'task', 'endtask', 'begin', 'end', 'if', 'else', 'case', 'casex', 'casez',
  'endcase', 'default', 'for', 'foreach', 'while', 'repeat', 'forever', 'do',
  'always', 'always_ff', 'always_comb', 'always_latch', 'initial', 'final',
  'assign', 'deassign', 'force', 'release', 'posedge', 'negedge', 'edge',
  'or', 'and', 'not', 'generate', 'endgenerate', 'genvar', 'return', 'break',
  'continue', 'fork', 'join', 'join_any', 'join_none', 'wait', 'disable',
  'unique', 'unique0', 'priority', 'import', 'export', 'typedef', 'struct',
  'enum', 'union', 'packed', 'signed', 'unsigned', 'automatic', 'static',
  'const', 'virtual', 'extern', 'pure', 'extends', 'implements', 'inside',
  'with', 'matches', 'tagged', 'rand', 'randc', 'constraint', 'covergroup',
  'endgroup', 'coverpoint', 'cross', 'assert', 'assume', 'cover', 'property',
  'endproperty', 'sequence', 'endsequence', 'clocking', 'endclocking',
  'modport', 'parameter', 'localparam', 'specparam', 'defparam', 'input',
  'output', 'inout', 'ref', 'bind', 'alias', 'timeunit', 'timeprecision',
  'let', 'type', 'null', 'this', 'super', 'new', 'event', 'triggered',
]);

const TYPE_WORDS = new Set([
  'logic', 'reg', 'wire', 'tri', 'tri0', 'tri1', 'wand', 'wor', 'uwire',
  'bit', 'byte', 'shortint', 'int', 'longint', 'integer', 'real', 'shortreal',
  'realtime', 'time', 'string', 'chandle', 'void', 'supply0', 'supply1',
  'var', 'signed', 'unsigned',
]);

const KEYWORDS_NO_TYPE = new Set([...KEYWORDS].filter((k) => !TYPE_WORDS.has(k)));

/**
 * Compute syntax highlight ranges for one source line. Tracks multi-line
 * block comments through `state.blockComment`.
 */
function highlightRanges(line, state) {
  const ranges = [];
  const n = line.length;
  let i = 0;
  const push = (start, end, cls) => {
    if (end > start) ranges.push({ start, end, cls });
  };
  while (i < n) {
    if (state.blockComment) {
      const end = line.indexOf('*/', i);
      if (end < 0) {
        push(i, n, 'syn-comment');
        break;
      }
      push(i, end + 2, 'syn-comment');
      state.blockComment = false;
      i = end + 2;
      continue;
    }
    const ch = line[i];
    const next = line[i + 1];
    if (ch === '/' && next === '/') {
      push(i, n, 'syn-comment');
      break;
    }
    if (ch === '/' && next === '*') {
      const end = line.indexOf('*/', i + 2);
      if (end < 0) {
        push(i, n, 'syn-comment');
        state.blockComment = true;
        break;
      }
      push(i, end + 2, 'syn-comment');
      i = end + 2;
      continue;
    }
    if (ch === '"') {
      let j = i + 1;
      while (j < n) {
        if (line[j] === '\\') {
          j += 2;
          continue;
        }
        if (line[j] === '"') {
          j += 1;
          break;
        }
        j += 1;
      }
      push(i, Math.min(j, n), 'syn-str');
      i = Math.min(j, n);
      continue;
    }
    if (ch === '`') {
      const m = /^`[A-Za-z_][A-Za-z0-9_$]*/.exec(line.slice(i));
      if (m) {
        push(i, i + m[0].length, 'syn-macro');
        i += m[0].length;
        continue;
      }
    }
    if (ch === '$') {
      const m = /^\$[A-Za-z_][A-Za-z0-9_$]*/.exec(line.slice(i));
      if (m) {
        push(i, i + m[0].length, 'syn-sys');
        i += m[0].length;
        continue;
      }
    }
    // numeric literals: 8'hfc, 2'd0, '0, 1'b1, 100, 16'hxxxx
    if (/[0-9]/.test(ch) || (ch === "'" && /[01xXzZbBoOdDhHsS]/.test(next || ''))) {
      const rest = line.slice(i);
      const m = /^(?:\d[\d_]*)?'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_?]+|^\d[\d_]*(?:\.\d+)?|^'[01xXzZ]/.exec(rest);
      if (m) {
        push(i, i + m[0].length, 'syn-num');
        i += m[0].length;
        continue;
      }
    }
    if (/[A-Za-z_]/.test(ch)) {
      const m = /^[A-Za-z_][A-Za-z0-9_$]*/.exec(line.slice(i));
      const word = m[0];
      if (KEYWORDS_NO_TYPE.has(word)) push(i, i + word.length, 'syn-kw');
      else if (TYPE_WORDS.has(word)) push(i, i + word.length, 'syn-type');
      i += word.length;
      continue;
    }
    i += 1;
  }
  return ranges;
}

function languageLabel(lang) {
  const l = String(lang || '').toLowerCase();
  if (l.includes('systemverilog') || l === 'sv') return 'SystemVerilog';
  if (l.includes('verilog') || l === 'v') return 'Verilog';
  return lang || 'Verilog';
}

/** v0.33: escape a literal string for use inside `new RegExp(...)`. */
function escapeRegExp(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function restartClass(node, cls, ms = 1300) {
  if (!node) return;
  node.classList.remove(cls);
  // force a reflow so the animation restarts even on consecutive jumps
  void node.offsetWidth;
  node.classList.add(cls);
  clearTimeout(node._flashTimer);
  node._flashTimer = setTimeout(() => node.classList.remove(cls), ms);
}

export class SourcePanel {
  /**
   * @param {{api:any, root:HTMLElement, onTokenClick:Function, onTokenAdd:Function,
   *          onTokenDragStart:Function, onFileChange?:Function,
   *          onToast?:Function, onTraceAdd?:Function}} opts
   *
   * v0.7:
   *   - `onTokenAdd` is only called for explicit add gestures (Ctrl+click,
   *     Alt+double-click, drag); plain double-click now opens the code-trace
   *     modal (see `traceToken`).
   *   - `onToast(msg, kind, opts)` surfaces save / cancel / trace feedback.
   *   - `onTraceAdd(sig)` adds one trace signal to the waveform and returns
   *     true when it was newly added (wired to app.js `addSignal`).
   */
  constructor({
    api, root, onTokenClick, onTokenAdd, onTokenDragStart, onFileChange, onToast, onTraceAdd,
    getTraceContext, onTraceData, getTokenSignals, onTokenHover, resolveTokenSignal,
  }) {
    this.api = api;
    this.root = root;
    this.onTokenClick = onTokenClick || (() => {});
    this.onTokenAdd = onTokenAdd || (() => {});
    this.onTokenDragStart = onTokenDragStart || (() => {});
    this.onFileChange = onFileChange || (() => {});
    this.onToast = onToast || (() => {});
    this.onTraceAdd = onTraceAdd || null;
    // v0.18.0: source token right-click → copy the waveform hierarchy path(s) of this signal.
    this.getTokenSignals = typeof getTokenSignals === 'function' ? getTokenSignals : () => [];
    // v0.29.0: hover a signal token → value at cursor A (app.js computes it);
    // returns a string | null | Promise<string|null>.
    this.onTokenHover = typeof onTokenHover === 'function' ? onTokenHover : null;
    // v0.29.0: instance-aware signal path for a token (app.js resolveTokenSignals)
    this.resolveTokenSignal = typeof resolveTokenSignal === 'function' ? resolveTokenSignal : null;
    this._hoverSeq = 0;
    this._modSitesModal = null;

    this.files = [];
    // v0.6: files are only opened on demand.  `files` is the list of available
    // sources; `openFiles` holds the paths that currently have a tab (open
    // order).  Nothing is loaded or tabbed at boot.
    this.openFiles = [];
    // v0.6: origin instance context — the instance the currently visible
    // source was opened from (hierarchy double-click / module badge / wave row)
    // and the last origin per file (restored when switching tabs).
    this.instancePath = null;
    this.instanceByFile = new Map();
    this.langByFile = new Map();
    this.cache = new Map(); // file -> {text, lines, tokens, language, error, loading}
    this.addedIds = new Set();
    this.activeFile = null;
    this.active = null; // {file, line, col, endCol}
    this._loadSeq = 0;

    // v0.7: edit-mode state.  `editing` is true while the textarea replaces the
    // highlighted view; `dirty` is true when its value differs from the text
    // loaded when editing started.
    this.editing = false;
    this.dirty = false;
    this.lastSave = null;
    this._editFile = null;
    this._editBase = '';
    this._editScrollTop = 0;
    this._saving = false;
    this._lnCount = 0;

    // v0.7: trace-modal state.
    this._trace = null;         // {key, tok, file, line, col, occurrences, signals, currentIndex, activeIndex}
    this._traceSeq = 0;
    this._traceKeyHandler = null;
    this._traceLastFocus = null;
    // v0.34.0 (GPT review): abort controller of the in-flight trace fetch; the
    // static always-block writes of the current static result (↑/↓ navigation).
    this._traceAbort = null;
    this._staticWrites = null;
    this._staticWriteIndex = 0;
    // v0.9: data-aware tracing.  `getTraceContext(text)` is injected by app.js
    // and returns {tick, signalPath, signalName} for the current waveform
    // cursor / selected row; `onTraceData(data, meta)` lets the shell refresh
    // its "信号追踪" sheet.  Both are optional (v0.7 behaviour when absent).
    this.getTraceContext = typeof getTraceContext === 'function' ? getTraceContext : () => null;
    this.onTraceData = typeof onTraceData === 'function' ? onTraceData : null;
    this._lastTraceData = null;
    this._traceTabsEl = null;
    // v0.9: live-highlight overlay for edit mode (created lazily in startEdit).
    this._hl = null;
    ensureSourceCss();

    this.tabsEl = root.querySelector('#source-tabs');
    this.codeView = root.querySelector('#code-view');
    this.scrollEl = root.querySelector('#code-scroll');
    this.metaEl = root.querySelector('#source-meta');
    this.pathEl = root.querySelector('#source-path');   // v0.35.0: path in the title row
    this.countEl = root.querySelector('#source-count');
    // v0.33: the 「来源实例」 chip was removed from the DOM (#src-context is
    // null); `_updateContext()` tolerates it.  `instancePath` itself is still
    // tracked for drag-inference / history.
    this.ctxEl = root.querySelector('#src-context');
    this.filesBtn = root.querySelector('#btn-source-files');
    this.closeAllBtn = root.querySelector('#btn-source-close-all');

    // v0.33: in-file string search (current file only).
    this.findBtn = root.querySelector('#btn-source-find');
    this.findBar = root.querySelector('#source-find');
    this.findInput = root.querySelector('#source-find-input');
    this.findCount = root.querySelector('#source-find-count');
    this.findPrev = root.querySelector('#source-find-prev');
    this.findNext = root.querySelector('#source-find-next');
    this.findCase = root.querySelector('#source-find-case');
    this.findClose = root.querySelector('#source-find-close');
    this.findOpen = false;
    this.findQuery = '';
    this.findCaseSensitive = false;
    this.findMatches = [];
    this.findIndex = -1;
    this._findTimer = 0;
    this._findDirty = false;

    this.editBtn = root.querySelector('#btn-source-edit');
    this.saveBtn = root.querySelector('#btn-source-save');
    this.cancelBtn = root.querySelector('#btn-source-cancel');
    this.dirtyEl = root.querySelector('#source-dirty');
    this.editorWrap = root.querySelector('#code-editor-wrap');
    this.editorEl = root.querySelector('#code-editor');
    this.editorLnInner = root.querySelector('#code-editor-ln-inner');
    this.traceModal = document.querySelector('#trace-modal');
    this.traceCard = document.querySelector('#trace-card');
    this.traceBody = document.querySelector('#trace-body');
    this.traceTitle = document.querySelector('#trace-title');
    this.traceClose = document.querySelector('#trace-close');

    // v0.31.0: navigation history (← 返回 / → 前进)
    this.hist = { entries: [], cursor: -1, max: 200 };
    this.backBtn = root.querySelector('#btn-source-back');
    this.forwardBtn = root.querySelector('#btn-source-forward');
    if (this.backBtn) this.backBtn.addEventListener('click', () => this.histGo(-1));
    if (this.forwardBtn) this.forwardBtn.addEventListener('click', () => this.histGo(1));

    this._bind();
    this._bindFind();
    this._bindEditor();
    this._bindTraceModal();
    this._installTraceDebugHook();
    this._updateEditButtons();
    this._updateHistButtons();
  }

  /** v0.14.2: compare file paths ignoring slash direction. */
  samePath(a, b) {
    return String(a || '').replace(/\\/g, '/') === String(b || '').replace(/\\/g, '/');
  }

  /** Return the canonical stored path for a file name in either slash form. */
  resolveFile(file) {
    if (!file) return null;
    if (this.files.some((f) => f.path === file)) return file;
    const norm = String(file).replace(/\\/g, '/');
    const hit = this.files.find((f) => String(f.path).replace(/\\/g, '/') === norm);
    return hit ? hit.path : null;
  }

  setFiles(files) {
    this.files = (files || []).slice();
    for (const f of this.files) this.langByFile.set(f.path, f.language || '');
    // Drop tabs whose file disappeared (e.g. a reloaded session payload).
    const known = new Set(this.files.map((f) => f.path));
    if (this.editing && !known.has(this._editFile || this.activeFile)) this.cancelEdit({ silent: true });
    this.openFiles = this.openFiles.filter((p) => known.has(p));
    if (this.activeFile && !known.has(this.activeFile)) {
      this.activeFile = null;
      this.active = null;
    }
    if (!this.activeFile) {
      this.instancePath = null;
      if (this.codeView) this.codeView.hidden = false;
      this._renderEmpty();
      this._clearMeta();
    }
    this._updateContext();
    this.renderTabs();
    this._updateEditButtons();
  }

  _bind() {
    this.tabsEl.addEventListener('click', (ev) => {
      const close = ev.target.closest('.source-tab-close');
      if (close) {
        ev.stopPropagation();
        ev.preventDefault();
        const tab = close.closest('.source-tab');
        if (tab && tab.dataset.file) this.closeFile(tab.dataset.file);
        return;
      }
      const btn = ev.target.closest('.source-tab');
      if (btn && btn.dataset.file) this.showFile(btn.dataset.file, { user: true });
    });
    this.tabsEl.addEventListener('keydown', (ev) => {
      const btn = ev.target.closest('.source-tab');
      if (!btn) return;
      if (ev.key === 'Delete' || ev.key === 'Backspace') {
        ev.preventDefault();
        if (btn.dataset.file) this.closeFile(btn.dataset.file);
        return;
      }
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        if (btn.dataset.file) this.showFile(btn.dataset.file, { user: true });
        return;
      }
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
        ev.preventDefault();
        const idx = this.openFiles.indexOf(btn.dataset.file);
        if (idx < 0) return;
        const next = this.openFiles[(idx + (ev.key === 'ArrowRight' ? 1 : -1) + this.openFiles.length) % this.openFiles.length];
        if (next) this.showFile(next, { user: true }).then(() => {
          const el = this.tabsEl.querySelector('.source-tab.is-active');
          if (el) el.focus();
        });
      }
    });

    if (this.filesBtn) {
      this.filesBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        this.openFileMenu(this.filesBtn);
      });
    }
    if (this.closeAllBtn) {
      this.closeAllBtn.addEventListener('click', () => this.closeAllFiles());
    }

    this.codeView.addEventListener('click', (ev) => {
      if (ev.target.closest('#btn-source-empty-open')) {
        ev.preventDefault();
        this.openFileMenu(this.filesBtn || ev.target.closest('#btn-source-empty-open'));
        return;
      }
      const span = ev.target.closest('.tok');
      if (!span || !span._token) return;
      if (ev.detail > 1) return; // double click is handled by dblclick
      ev.preventDefault();
      const rect = span.getBoundingClientRect();
      if (ev.ctrlKey || ev.metaKey) this.onTokenAdd(span._token, rect, { modifier: true });
      else this.onTokenClick(span._token, rect, { span });
    });

    this.codeView.addEventListener('dblclick', (ev) => {
      // v0.29.0: double-click a module name → jump to where the module is
      // instantiated.  One instantiation → jump directly; several → show the
      // list and let the user pick.  Works on the module-type name at an
      // instantiation site (.modref) and on the module declaration name
      // (.moddef, e.g. `module counter`).
      const ref = ev.target.closest && ev.target.closest('.modref');
      if (ref && ref._modref) {
        ev.preventDefault();
        const sel0 = window.getSelection && window.getSelection();
        if (sel0 && sel0.removeAllRanges) sel0.removeAllRanges();
        this.openModuleSites(ref._modref.module || ref._modref.text, { from: ref._modref });
        return;
      }
      const def = ev.target.closest && ev.target.closest('.moddef');
      if (def && def._moddef) {
        ev.preventDefault();
        const sel1 = window.getSelection && window.getSelection();
        if (sel1 && sel1.removeAllRanges) sel1.removeAllRanges();
        this.openModuleSites(def._moddef.module || def._moddef.text, { from: def._moddef });
        return;
      }
      const span = ev.target.closest('.tok');
      if (!span || !span._token) return;
      ev.preventDefault();
      const sel = window.getSelection && window.getSelection();
      if (sel && sel.removeAllRanges) sel.removeAllRanges();
      const tok = span._token;
      const rect = span.getBoundingClientRect();
      // v0.7: plain double-click = code trace (never adds a signal).
      //   - Ctrl/⌘+click already added every instance on the first click;
      //     ignore the trailing dblclick so it does not also open the trace UI.
      //   - Alt+double-click keeps the v0.6 candidate-menu add as escape hatch.
      if (ev.ctrlKey || ev.metaKey) return;
      if (ev.altKey) {
        this.onTokenAdd(tok, rect, { dblclick: true, alt: true, span });
        return;
      }
      // v0.9: Shift+double-click forces the old "全部出处" view (no auto-jump).
      this.traceToken(tok, span, { force: !!ev.shiftKey });
    });

    // v0.29.0: hovering a signal token shows the signal's value at cursor A in
    // the native tooltip (no waveform → no tooltip at all).  The title is
    // recomputed on every hover so it follows cursor moves; when the value
    // comes from an async lookup the title is filled in as soon as it lands.
    this.codeView.addEventListener('mouseover', (ev) => {
      const span = ev.target.closest && ev.target.closest('.tok');
      if (!span || !span._token || !this.onTokenHover) return;
      const tok = span._token;
      if (tok.kind !== 'signal' && tok.kind !== 'port') return;
      const seq = ++this._hoverSeq;
      try { span.removeAttribute('title'); } catch { /* ignore */ }
      let r = null;
      try { r = this.onTokenHover(tok, span); } catch { r = null; }
      if (r && typeof r.then === 'function') {
        r.then((title) => {
          if (seq !== this._hoverSeq) return;
          if (title == null || title === '') span.removeAttribute('title');
          else span.title = title;
        }).catch(() => {});
      } else if (r == null || r === '') {
        span.removeAttribute('title');
      } else {
        span.title = r;
      }
    });
    this.codeView.addEventListener('mouseleave', () => { this._hoverSeq++; });

    // v0.18.0: right-click a signal token → 复制信号层级 (waveform path, e.g. tb.dut.q).
    this.codeView.addEventListener('contextmenu', (ev) => {
      // v0.24.0: right-click a module-type name → jump to its definition / copy name
      const mref = ev.target.closest && ev.target.closest('.modref');
      if (mref && mref._modref) {
        ev.preventDefault();
        this._showModuleRefMenu(mref._modref, ev.clientX, ev.clientY);
        return;
      }
      const mdef = ev.target.closest && ev.target.closest('.moddef');
      if (mdef && mdef._moddef) {
        ev.preventDefault();
        this._showModuleDefMenu(mdef._moddef, ev.clientX, ev.clientY);
        return;
      }
      const span = ev.target.closest && ev.target.closest('.tok');
      if (!span || !span._token) return;
      ev.preventDefault();
      this._showTokenMenu(span._token, ev.clientX, ev.clientY);
    });

    this.codeView.addEventListener('dragstart', (ev) => {
      const span = ev.target.closest && ev.target.closest('.tok');
      if (!span || !span._token) {
        ev.preventDefault();
        return;
      }
      const tok = span._token;
      if (tok.kind !== 'signal' && tok.kind !== 'port') {
        ev.preventDefault();
        return;
      }
      span.classList.add('is-dragging');
      this.onTokenDragStart(tok, ev, span);
    });
    this.codeView.addEventListener('dragend', (ev) => {
      const span = ev.target.closest && ev.target.closest('.tok');
      if (span) span.classList.remove('is-dragging');
      document.querySelectorAll('.tok.is-dragging').forEach((n) => n.classList.remove('is-dragging'));
    });

    this.codeView.addEventListener('keydown', (ev) => {
      const mref = ev.target.closest && ev.target.closest('.modref');
      if (mref && mref._modref && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();
        this.openModuleSites(mref._modref.module || mref._modref.text, { from: mref._modref });
        return;
      }
      const mdef = ev.target.closest && ev.target.closest('.moddef');
      if (mdef && mdef._moddef && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();
        this.openModuleSites(mdef._moddef.module || mdef._moddef.text, { from: mdef._moddef });
        return;
      }
      const span = ev.target.closest && ev.target.closest('.tok');
      if (!span || !span._token) return;
      if (ev.key === 'Enter') {
        ev.preventDefault();
        const rect = span.getBoundingClientRect();
        if (ev.ctrlKey || ev.metaKey) this.onTokenAdd(span._token, rect, { modifier: true });
        else this.onTokenClick(span._token, rect, { span });
      }
    });

  }

  /* ========================================================================
   * v0.7 — source editing (edit → textarea → save / cancel)
   * ====================================================================== */

  /** Enable/disable the 编辑 button and reflect edit/dirty/saving state. */
  _updateEditButtons() {
    const hasFile = !!this.activeFile;
    const editing = !!this.editing;
    if (this.editBtn) {
      this.editBtn.hidden = editing;
      this.editBtn.disabled = !hasFile || this._saving;
      this.editBtn.title = hasFile
        ? `编辑 ${this.activeFile}（进入编辑模式后可修改并保存）`
        : '打开一个源文件后才能编辑';
    }
    if (this.saveBtn) {
      this.saveBtn.hidden = !editing;
      this.saveBtn.disabled = !!this._saving;
      this.saveBtn.textContent = this._saving ? '保存中…' : '保存';
      this.saveBtn.classList.toggle('is-dirty', editing && !!this.dirty);
      this.saveBtn.title = '保存当前源文件（Ctrl+S）';
    }
    if (this.cancelBtn) {
      this.cancelBtn.hidden = !editing;
      this.cancelBtn.disabled = !!this._saving;
      this.cancelBtn.title = '取消编辑并恢复原文（Esc）';
    }
    if (this.dirtyEl) this.dirtyEl.hidden = !(editing && this.dirty);
    if (this.root) this.root.classList.toggle('has-dirty', !!(editing && this.dirty));
  }

  _bindEditor() {
    if (this.editBtn) this.editBtn.addEventListener('click', () => { this.startEdit(); });
    if (this.saveBtn) this.saveBtn.addEventListener('click', () => { this.saveEdit(); });
    if (this.cancelBtn) this.cancelBtn.addEventListener('click', () => { this.cancelEdit(); });
    const ta = this.editorEl;
    if (!ta) return;
    ta.addEventListener('input', () => this._onEditorInput());
    ta.addEventListener('keydown', (ev) => this._onEditorKey(ev));
    ta.addEventListener('scroll', () => this._syncEditorScroll());
    // Esc / Ctrl+S also work while focus sits on the editor wrapper.
    if (this.editorWrap) {
      this.editorWrap.addEventListener('keydown', (ev) => {
        if (!this.editing || ev.target === ta) return;
        if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); this.cancelEdit(); }
        else if ((ev.ctrlKey || ev.metaKey) && (ev.key === 's' || ev.key === 'S')) { ev.preventDefault(); ev.stopPropagation(); this.saveEdit(); }
      });
    }
  }

  _onEditorInput() {
    if (!this.editing || !this.editorEl) return;
    this._updateEditorGutter();
    this._setDirty(this.editorEl.value !== this._editBase);
    if (this._hl) this._hl.update(this.editorEl.value);
  }

  _onEditorKey(ev) {
    if (!this.editing) return;
    const mod = ev.ctrlKey || ev.metaKey;
    if (mod && (ev.key === 's' || ev.key === 'S')) {
      ev.preventDefault();
      ev.stopPropagation();
      this.saveEdit();
      return;
    }
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      this.cancelEdit();
      return;
    }
    // Tab inserts two spaces instead of moving focus out of the editor.
    if (ev.key === 'Tab' && !mod && !ev.altKey && !ev.shiftKey) {
      ev.preventDefault();
      ev.stopPropagation();
      const ta = this.editorEl;
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      ta.setRangeText('  ', start, end, 'end');
      this._onEditorInput();
    }
  }

  _setDirty(v) {
    this.dirty = !!v;
    if (this.dirtyEl) this.dirtyEl.hidden = !(this.editing && this.dirty);
    if (this.saveBtn) this.saveBtn.classList.toggle('is-dirty', this.editing && this.dirty);
    if (this.editorWrap) this.editorWrap.classList.toggle('is-dirty', this.editing && this.dirty);
    if (this.root) this.root.classList.toggle('has-dirty', !!(this.editing && this.dirty));
  }

  _updateEditorGutter() {
    const ta = this.editorEl;
    if (!ta || !this.editorLnInner) return;
    const n = Math.max(1, ta.value.split('\n').length);
    if (n !== this._lnCount) {
      const parts = [];
      for (let i = 1; i <= n; i++) parts.push(String(i));
      this.editorLnInner.textContent = parts.join('\n');
      this._lnCount = n;
    }
    this._syncEditorScroll();
  }

  _syncEditorScroll() {
    if (!this.editorEl || !this.editorLnInner) return;
    this.editorLnInner.style.transform = `translateY(${-this.editorEl.scrollTop}px)`;
    if (this._hl) this._hl.syncScroll();
  }

  /** v0.9: (re)create the live syntax-highlight overlay for edit mode. */
  _ensureHighlighter() {
    if (this._hl) return this._hl;
    if (!this.editorEl || !this.editorWrap) return null;
    try {
      this._hl = createEditHighlighter({
        wrap: this.editorWrap,
        textarea: this.editorEl,
        highlight: highlightRanges,
      });
    } catch {
      this._hl = null;
    }
    return this._hl;
  }

  /** Enter edit mode for the active file.  The textarea starts from the
   *  currently loaded source text (CRLF normalised to \n). */
  async startEdit() {
    if (this.editing || this._saving) return false;
    const file = this.activeFile;
    if (!file || !this.resolveFile(file)) return false;
    if (!this.editorEl || !this.editorWrap || !this.codeView) return false;
    let entry = this.cache.get(file);
    if (!entry || entry.loading || !entry.loaded) {
      try { entry = await this.loadFile(file); } catch { entry = this.cache.get(file); }
    }
    if (!entry || entry.error || !entry.loaded) {
      this.onToast('源码尚未加载完成，暂时无法编辑', 'warn', { timeout: 2600, key: 'source-edit' });
      return false;
    }
    if (this.activeFile !== file) return false;
    this.editing = true;
    this.dirty = false;
    this._saving = false;
    this._editFile = file;
    this._editBase = String(entry.text || '').split('\r\n').join('\n');
    this._editScrollTop = this.scrollEl ? this.scrollEl.scrollTop : 0;
    this._lnCount = 0;
    // hide the highlighted view, show the textarea + gutter
    this.codeView.hidden = true;
    this.editorWrap.hidden = false;
    if (this.scrollEl) {
      this.scrollEl.classList.add('is-editing');
      this.scrollEl.scrollTop = 0;
    }
    const ta = this.editorEl;
    ta.value = this._editBase;
    ta.dataset.file = file;
    ta.setAttribute('aria-label', `编辑源代码 ${file}（Ctrl+S 保存，Esc 取消）`);
    ta.scrollTop = 0;
    ta.scrollLeft = 0;
    this._setDirty(false);
    this._updateEditorGutter();
    // v0.9: paint the initial live highlight and keep it in sync with scroll.
    const hl = this._ensureHighlighter();
    if (hl) hl.update(ta.value);
    this.root.classList.add('is-editing-source');
    this._updateEditButtons();
    try {
      ta.focus({ preventScroll: true });
      ta.setSelectionRange(0, 0);
    } catch { /* focus is best-effort */ }
    return true;
  }

  /** Hide the textarea and bring the highlighted view back (DOM only). */
  _hideEditorDom() {
    if (this._hl) {
      try { this._hl.destroy(); } catch { /* ignore */ }
      this._hl = null;
    }
    if (this.editorWrap) this.editorWrap.hidden = true;
    if (this.codeView) this.codeView.hidden = false;
    if (this.editorEl) {
      this.editorEl.value = '';
      delete this.editorEl.dataset.file;
    }
    if (this.scrollEl) this.scrollEl.classList.remove('is-editing');
    if (this.editorLnInner) this.editorLnInner.textContent = '';
    this._lnCount = 0;
    if (this.root) this.root.classList.remove('is-editing-source');
  }

  /** Leave edit mode, discard the textarea value and restore the rendered
   *  source view + scroll position (used by cancel and by tab switches). */
  cancelEdit({ silent = false } = {}) {
    if (!this.editing) return false;
    if (this._saving) return false;
    this.editing = false;
    this._saving = false;
    this._editFile = null;
    this._editBase = '';
    this._hideEditorDom();
    this._setDirty(false);
    this._updateEditButtons();
    if (this.scrollEl) this.scrollEl.scrollTop = this._editScrollTop || 0;
    if (!silent) this.onToast('已取消编辑', 'info', { timeout: 1800, key: 'source-edit' });
    return true;
  }

  /** Save the textarea via POST /api/code/save, then reload code + index. */
  async saveEdit() {
    if (!this.editing || this._saving) return false;
    const file = this._editFile || this.activeFile;
    const ta = this.editorEl;
    if (!file || !ta) return false;
    const text = ta.value;
    const base = this._editBase;
    const scrollTop = this._editScrollTop || 0;
    this._saving = true;
    this._updateEditButtons();
    let res;
    try {
      res = await this.api.saveCode(file, text);
    } catch (err) {
      // keep edit mode + unsaved text + dirty marker; surface the error
      this._saving = false;
      this._updateEditButtons();
      this._setDirty(ta.value !== base);
      this.onToast(`保存失败：${(err && err.message) || err}`, 'error', { timeout: 4600, key: 'source-save' });
      return false;
    }
    this._saving = false;
    this.lastSave = res || null;
    const lines = Number(res && res.lines) || String(text).split('\n').length;
    const bytes = Number(res && res.bytes) || 0;
    const saveFile = (res && res.file) || file;
    // leave edit mode and restore the highlighted view
    this.editing = false;
    this._editFile = null;
    this._editBase = '';
    this._hideEditorDom();
    this._setDirty(false);
    // Reload code + rebuilt source index from the server (cache invalidated;
    // _loadSeq guards against any in-flight request for the old text).
    this._loadSeq++;
    const seq = this._loadSeq;
    this.cache.delete(file);
    try {
      const entry = await this.loadFile(file, { force: true });
      if (seq === this._loadSeq && this.activeFile === file) {
        this.renderEntry(file, entry);
        if (this.scrollEl) this.scrollEl.scrollTop = scrollTop;
        if (this.active && this.active.file === file) this._applyActiveLine(false);
      }
    } catch { /* loadFile never throws; keep the saved text on disk */ }
    this._updateEditButtons();
    if (this.scrollEl && this.activeFile === file) this.scrollEl.scrollTop = scrollTop;
    const size = bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1)} KB`;
    if (res && res.index_engine === 'error') {
      this.onToast(`已保存 ${saveFile}（${lines} 行，${size}），但索引重建失败；请刷新后重试`, 'warn', { timeout: 4600, key: 'source-save' });
    } else {
      this.onToast(`已保存 ${saveFile}（${lines} 行，${size}）`, 'success', { timeout: 2800, key: 'source-save' });
    }
    return true;
  }

  /* ========================================================================
   * v0.7 — code tracing (double-click token → all occurrences + signals)
   * ====================================================================== */

  _bindTraceModal() {
    if (!this.traceModal) return;
    this.traceModal.addEventListener('pointerdown', (ev) => {
      if (ev.target === this.traceModal) this.closeTraceModal();
    });
    // v0.9: "信号追踪（数据）" / "全部出处" tab buttons (injected into #trace-card).
    this.traceModal.addEventListener('click', (ev) => {
      const tabBtn = ev.target.closest('[data-trace-tab]');
      if (!tabBtn) return;
      ev.preventDefault();
      ev.stopPropagation();
      this._switchTraceTab(tabBtn.dataset.traceTab || 'data');
    });
    if (this.traceClose) this.traceClose.addEventListener('click', () => this.closeTraceModal());
    if (!this.traceBody) return;
    this.traceBody.addEventListener('click', (ev) => {
      const addBtn = ev.target.closest('[data-add-path]');
      if (addBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        this._traceAddSignal(addBtn.dataset.addPath || '', addBtn.dataset.signalId || '');
        return;
      }
      const copyBtn = ev.target.closest('[data-copy-path]');
      if (copyBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        this._copyTracePath(copyBtn.dataset.copyPath || '');
        return;
      }
      const jumpBtn = ev.target.closest('[data-jump-file]');
      if (jumpBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        this._jumpToLoc(
          jumpBtn.dataset.jumpFile || '', Number(jumpBtn.dataset.jumpLine) || 1,
          jumpBtn.dataset.jumpCol === '' || jumpBtn.dataset.jumpCol == null ? null : Number(jumpBtn.dataset.jumpCol),
          jumpBtn.dataset.jumpEnd === '' || jumpBtn.dataset.jumpEnd == null ? null : Number(jumpBtn.dataset.jumpEnd),
        );
        return;
      }
      // v0.9 data view: "在全部出处中查看" → switch tab + locate the file:line
      const srcOccBtn = ev.target.closest('[data-src-occ]');
      if (srcOccBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        this._switchTraceTab('occ', {
          file: srcOccBtn.dataset.srcFile || '',
          line: Number(srcOccBtn.dataset.srcLine) || 0,
          col: srcOccBtn.dataset.srcCol === '' || srcOccBtn.dataset.srcCol == null ? null : Number(srcOccBtn.dataset.srcCol),
        });
        return;
      }
      // v0.9 data view: click a source card (not its buttons) → keyboard active row
      const srcEl = ev.target.closest('.trace-src');
      if (srcEl && !ev.target.closest('button')) {
        ev.preventDefault();
        this._setTraceActive(Number(srcEl.dataset.index));
        return;
      }
      const occEl = ev.target.closest('.trace-occ');
      if (occEl) {
        ev.preventDefault();
        this._activateOccurrence(Number(occEl.dataset.index));
        return;
      }
      const sigEl = ev.target.closest('.trace-sig');
      if (sigEl && !ev.target.closest('button')) {
        ev.preventDefault();
        this._traceAddSignal(sigEl.dataset.path || '', sigEl.dataset.id || '');
      }
    });
    this.traceBody.addEventListener('dblclick', (ev) => {
      if (ev.target.closest('button')) return;
      const srcEl = ev.target.closest('.trace-src');
      if (srcEl) {
        ev.preventDefault();
        this._jumpToSrcEl(srcEl);
        return;
      }
      const occEl = ev.target.closest('.trace-occ');
      if (occEl) { ev.preventDefault(); this._activateOccurrence(Number(occEl.dataset.index)); }
    });
    this.traceBody.addEventListener('focusin', (ev) => this._onTraceFocusIn(ev));
  }

  /** Find the occurrence matching the double-clicked token (file+line+col). */
  _currentOccurrenceIndex(occ, file, line, col) {
    const list = Array.isArray(occ) ? occ : [];
    const sameLine = [];
    for (let i = 0; i < list.length; i++) {
      const o = list[i];
      if (String(o.file || '') !== String(file || '') || Number(o.line) !== Number(line)) continue;
      sameLine.push(i);
      if (Number(o.col) === Number(col)) return i;
    }
    // tolerate tokens whose col shifted (e.g. leading whitespace changes):
    // pick the occurrence on the same line closest to the clicked column.
    let best = -1;
    let bestD = Infinity;
    for (const i of sameLine) {
      const o = list[i];
      const d = Math.abs(Number(o.col) - Number(col));
      if (d < bestD) { bestD = d; best = i; }
    }
    return best;
  }

  /**
   * Code tracing, v0.7 + v0.9.
   *
   * v0.7: fetch every occurrence of `tok.text` + mapped signals from
   * GET /api/trace and show the "全部出处" modal.  Never adds a signal.
   *
   * v0.9 (data-aware): when `getTraceContext(text)` reports a waveform cursor
   * AND a selected waveform row whose signal name equals the clicked token,
   * ask GET /api/trace-data where the cursor value came from, auto-jump to the
   * best origin and feed every candidate source (best + alternatives) to the
   * bottom "信号追踪" sheet via `onTraceData`.  v0.10: the data-aware flow never
   * pops #trace-modal.  Shift+double-click (`opts.force`) always keeps the old
   * all-occurrences view.  No cursor / no matching row / no best / API error →
   * v0.7 flow, unchanged.
   */
  async traceToken(tok, span, opts = {}) {
    if (!tok || !this.activeFile) return false;
    const file = this.activeFile;
    const text = String(tok.text || (span && span.dataset && span.dataset.text) || '');
    if (!text) return false;
    const line = Number(tok.line) || Number(span && span.dataset && span.dataset.line) || 0;
    const col = Number(tok.col) || Number(span && span.dataset && span.dataset.col) || 0;
    // `forceOcc` is set on the _tok carried by a data-trace payload: the bottom
    // 「信号追踪」 sheet's 「全部出处…」 button calls traceToken(payload._tok) and
    // must open the old all-occurrences view rather than re-run the data flow.
    const force = !!(opts && (opts.force || opts.legacy)) || !!(tok && tok.forceOcc);
    if (force) return this._traceOccurrenceFlow(tok, span);
    // v0.29.0: double-click ANY signal token → real driver trace.  With a
    // waveform the backend locates the signal's latest value change at cursor A
    // and the assignment that produced it; without a waveform it returns the
    // first assignment.  The clicked token is resolved to its instance-aware
    // waveform signal (or left empty → static module analysis).
    let signalPath = '';
    try { if (this.resolveTokenSignal) signalPath = this.resolveTokenSignal(tok) || ''; } catch { /* ignore */ }
    let tick = null;
    try {
      const app = window.__wavebridge && window.__wavebridge.app;
      const w = app && app.wave;
      if (w && w.wave && w.cursor != null) tick = w.cursor;
    } catch { /* ignore */ }
    return this._traceDataFlow({
      text, file, line, col, tick, signalPath, trigger: 'token', wide: false,
      instance: this.instancePath || '',
    });
  }

  /** v0.7 flow: fetch every occurrence and show the old "全部出处" modal. */
  async _traceOccurrenceFlow(tok, span) {
    if (!tok || !this.activeFile) return false;
    const file = this.activeFile;
    const text = String(tok.text || (span && span.dataset && span.dataset.text) || '');
    if (!text) return false;
    const line = Number(tok.line) || Number(span && span.dataset && span.dataset.line) || 0;
    const col = Number(tok.col) || Number(span && span.dataset && span.dataset.col) || 0;
    this._abortTraceFetch();
    const seq = ++this._traceSeq;
    const key = `${file}:${line}:${col}:${text}`;
    this._trace = {
      mode: 'occ', key, tok: { ...tok, text }, file, line, col,
      occurrences: [], signals: [], currentIndex: -1, activeIndex: -1, tab: 'occ',
    };
    this._hideTraceTabs();
    this._openTraceModal();
    this._renderTraceLoading(text, file, line);
    let data;
    try {
      data = await this.api.traceToken(text, file, line, col);
    } catch (err) {
      if (seq !== this._traceSeq) return false;
      this._renderTraceError(text, err);
      return false;
    }
    if (seq !== this._traceSeq || !this._trace || this._trace.key !== key) return false;
    const occurrences = Array.isArray(data && data.occurrences) ? data.occurrences : [];
    const signals = Array.isArray(data && data.signals) ? data.signals : [];
    this._trace.occurrences = occurrences;
    this._trace.signals = signals;
    this._trace.currentIndex = this._currentOccurrenceIndex(occurrences, file, line, col);
    this._renderTraceBody();
    return true;
  }

  /* ========================================================================
   * v0.9 — data-aware tracing: waveform cursor value → assignment source(s)
   * ====================================================================== */

  _traceTimescale() {
    try {
      const app = window.__wavebridge && window.__wavebridge.app;
      const w = app && app.wave;
      if (w && w.wave && w.wave.timescale) return w.wave.timescale;
      if (w && w.timescale) return w.timescale;
    } catch { /* ignore */ }
    return null;
  }

  /** Format a tick the same way the waveform cursor does (falls back to ticks). */
  _fmtTraceTime(t) {
    if (t == null || !Number.isFinite(Number(t))) return '—';
    const ts = this._traceTimescale();
    if (ts) {
      try { return fmtTime(Number(t), ts); } catch { /* fall through */ }
    }
    return `${t} ticks`;
  }

  /** e.g. raw "00000101", width 8 → "8'h05"; x/z values stay as-is with width. */
  _fmtTraceValue(raw, width) {
    const s = String(raw == null ? '' : raw);
    const w = Number(width) || s.length || 0;
    if (!s) return '—';
    if (/[xXzZ]/.test(s)) return w ? `${w}'h${s}` : s;
    const n = parseInt(s, 2);
    if (!Number.isFinite(n)) return s;
    return `${w}'h${Math.floor(n).toString(16).padStart(Math.max(1, Math.ceil(w / 4)), '0')}`;
  }

  /** Resolve the full origin object behind `data.best`. */
  _bestOriginFor(data) {
    if (!data || !data.best) return null;
    const b = data.best;
    const all = Array.isArray(data.origins) ? data.origins : [];
    if (b.origin_id) {
      const hit = all.find((o) => o && o.id === b.origin_id);
      if (hit) return hit;
    }
    return all.find((o) => o && o.file === b.file && Number(o.line) === Number(b.line)
      && (b.col == null || Number(o.col) === Number(b.col))) || null;
  }

  /** True when a data-trace result has more than one candidate source. */
  _traceDataIsMulti(data) {
    if (!data) return false;
    const origins = Array.isArray(data.origins) ? data.origins : [];
    if (origins.length > 1) return true;
    if (origins.length !== 1) return false;
    const signals = Array.isArray(data.signals) ? data.signals : [];
    // One origin object but several instances carrying origins → still multi.
    return signals.filter((s) => s && ((s.origins && s.origins.length) || s.origin_count > 0)).length > 1;
  }

  /**
   * v0.32.0 — TWO-PHASE trace ("Verdi-like instant jump, waveform only refines").
   *
   * Phase 1 (static): GET /api/trace-data?mode=static — the backend answers
   *   from the source model + index only; it NEVER reads waveform values (no
   *   value_at / last_change / lazy extraction).  We jump to that primary
   *   assignment immediately: on a 13.64 GB on-demand VCD this is a few ms,
   *   no extraction wait at all.
   * Phase 2 (dynamic, only when a waveform + cursor exist): the full trace
   *   (latest value change → the statement that actually executed).
   *   - same target       → just refresh the sheet with the dynamic verdict;
   *   - different & quick (<1.2 s) & the user has not moved → replace the
   *                         jump + the history entry with the executed line;
   *   - different & slow / user already moved → refresh the sheet only and
   *                         offer a 「跳到实际执行的赋值」 button (never steal
   *                         the viewport seconds later);
   *   - `pending` (lazy signal not extracted yet) → keep the static jump, show
   *     the extraction toast, poll in the background.
   *
   * Returns {data, best, multi?, jumped?, fallback?, phase?}.
   */
  async _traceDataFlow({
    text, file, line = 0, col = 0, tick = null, signalPath = '', trigger = 'token', wide = false, instance = '',
  } = {}) {
    if (!text) return { data: null, best: null, fallback: true };
    const seq = ++this._traceSeq;
    const inst = instance || this.instancePath || '';
    const hasTick = tick != null && Number.isFinite(Number(tick));
    const now = () => ((typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now());
    const t0 = now();
    const histFrom = file ? {
      file, line: Number(line) || 1, col: col == null ? null : Number(col),
      endCol: col == null ? null : Number(col) + String(text || '').length,
      path: this.instancePath || null,
    } : null;
    // v0.34.0: a new trace aborts the previous fetch (AbortController) AND the
    // request seq guards every await below (a late response never commits).
    this._abortTraceFetch();
    const ac = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    this._traceAbort = ac;
    const sig = ac ? ac.signal : undefined;
    const callStatic = () => this.api.traceData(text, file, line, col, null, signalPath || '', undefined,
      { instance: inst, legacy: false, mode: 'static', signal: sig });
    const callFull = () => this.api.traceData(text, file, line, col, tick, signalPath || '', undefined,
      { instance: inst, legacy: false, signal: sig });

    // ---------------- phase 1: static (no waveform reads) ----------------
    let stat = null;
    try { stat = await callStatic(); } catch { stat = null; }
    if (seq !== this._traceSeq) return { data: stat, best: null, stale: true };
    const statOk = !!(stat && stat.ok !== false && stat.best && stat.best.file);

    // no static answer → old single-phase path (dynamic, or 全部出处 fallback)
    if (!statOk) {
      let data = null;
      if (hasTick) {
        const got = await this._traceFetchRetry(callFull, seq, text, '');
        data = got.data;
      }
      if (seq !== this._traceSeq) return { data, best: null, stale: true };
      if (!data || data.ok === false || !data.best) {
        // Truly no assignment found (parameter / input with no known parent /
        // unsupported syntax): keep the old "全部出处" list as fallback.
        const ok = await this._traceOccurrenceFlow({ text, kind: 'signal', line, col, targets: [] }, null);
        return { data: data || stat || null, best: null, fallback: true, ok };
      }
      try { data._tok = { text, kind: 'signal', file, line, col, forceOcc: true }; } catch { /* ignore */ }
      const applied = await this._applyTraceData(data, {
        text, file, line, col, tick: data.tick != null ? data.tick : tick, trigger, histFrom,
        replaceHist: false, autoJump: true,
      });
      if (applied.stale) return { data, best: data.best, stale: true };
      return { data, best: data.best, multi: applied.multi, jumped: applied.jumped, fallback: false, phase: 'dynamic' };
    }

    // ---- jump on the static primary NOW (before any waveform work) ----
    try { stat._tok = { text, kind: 'signal', file, line, col, forceOcc: true }; } catch { /* ignore */ }
    const a1 = await this._applyTraceData(stat, {
      text, file, line, col, tick: hasTick ? tick : null, trigger, histFrom,
      replaceHist: false, autoJump: true, phase: 'static', refining: hasTick,
    });
    if (a1.stale) return { data: stat, best: stat.best, stale: true };
    // _jumpToLoc → closeTraceModal() bumped _traceSeq exactly once.
    const activeSeq = this._traceSeq;
    const staticBest = stat.best;
    if (!hasTick) return { data: stat, best: staticBest, multi: a1.multi, jumped: a1.jumped, fallback: false, phase: 'static' };

    // ---------------- phase 2: dynamic refinement ------------------------
    const got = await this._traceFetchRetry(callFull, activeSeq, text, '已先跳到静态赋值位置');
    const dyn = got.data;
    if (this._traceSeq !== activeSeq) return { data: stat, best: staticBest, stale: true };
    if (!dyn || dyn.ok === false || !dyn.best) {
      if (got.timedOut) this.onToast(`波形仍在按需提取 ${text}…（已先跳到静态赋值位置，完成后自动刷新）`, 'info', { timeout: 3600, key: 'trace-data' });
      return { data: stat, best: staticBest, multi: a1.multi, jumped: a1.jumped, fallback: false, phase: 'static', refined: false };
    }
    try { dyn._tok = { text, kind: 'signal', file, line, col, forceOcc: true }; } catch { /* ignore */ }
    const same = dyn.best.file === staticBest.file && Number(dyn.best.line) === Number(staticBest.line);
    const elapsed = now() - t0;
    const cur = this._histCur();
    const stillHere = !!cur && cur.file === staticBest.file && Number(cur.line) === Number(staticBest.line)
      && !!this.active && this.active.file === staticBest.file && Number(this.active.line) === Number(staticBest.line);
    if (same) {
      // same target: no jump — just refresh the sheet with the dynamic verdict
      dyn.refine = { different: false, applied: true };
      await this._applyTraceData(dyn, {
        text, file, line, col, tick: dyn.tick != null ? dyn.tick : tick, trigger, histFrom: null,
        replaceHist: false, autoJump: false,
      });
      return { data: dyn, best: dyn.best, multi: a1.multi, jumped: a1.jumped, fallback: false, phase: 'dynamic', refined: true };
    }
    if (elapsed < 1200 && stillHere) {
      // fast + user still on the static anchor → move to the executed statement,
      // replacing the history entry (← still returns to the clicked token)
      dyn.refine = { different: true, applied: true };
      const a2 = await this._applyTraceData(dyn, {
        text, file, line, col, tick: dyn.tick != null ? dyn.tick : tick, trigger, histFrom: null,
        replaceHist: true, autoJump: true,
      });
      if (a2.stale) return { data: dyn, best: staticBest, stale: true };
      return { data: dyn, best: dyn.best, multi: a2.multi, jumped: a2.jumped, fallback: false, phase: 'dynamic', refined: true, replaced: true };
    }
    // different + slow / user already moved → do NOT steal the viewport
    dyn.refine = { different: true, applied: false, static_best: { file: staticBest.file, line: staticBest.line } };
    await this._applyTraceData(dyn, {
      text, file, line, col, tick: dyn.tick != null ? dyn.tick : tick, trigger, histFrom: null,
      replaceHist: false, autoJump: false,
    });
    return { data: dyn, best: dyn.best, multi: a1.multi, jumped: a1.jumped, fallback: false, phase: 'dynamic', refined: true, replaced: false };
  }

  /**
   * Fetch loop for the full (dynamic) trace: handles lazy `pending` (huge VCD,
   * the signal is being extracted in the background → poll every 420 ms) and
   * shows a persistent toast when the answer takes longer than 260 ms.
   * Returns {data, timedOut}.
   */
  async _traceFetchRetry(fetchFn, activeSeq, text, pendingPrefix) {
    let data = null;
    let done = false;
    let pendingShown = false;
    const prefix = pendingPrefix ? `；${pendingPrefix}` : '';
    const slowTimer = setTimeout(() => {
      if (activeSeq !== this._traceSeq || done || pendingShown) return;
      this.onToast(pendingPrefix ? '正在按波形细化…' : '正在追踪信号来源…', 'info', { timeout: 0, key: 'trace-data' });
    }, 260);
    let tries = 0;
    let aborted = false;
    try {
      data = await fetchFn();
      while (data && data.pending && activeSeq === this._traceSeq && tries < 480) {
        if (tries === 0) {
          pendingShown = true;
          this.onToast(`正在提取信号 ${data.pending_signal || text} …${prefix}`, 'info', { timeout: 0, key: 'trace-data' });
        }
        await new Promise((r) => setTimeout(r, 420));
        if (activeSeq !== this._traceSeq) break;
        tries += 1;
        try { data = await fetchFn(); } catch (err) { if (err && err.name === 'AbortError') aborted = true; break; }
      }
    } catch (err) {
      if (err && err.name === 'AbortError') aborted = true;
      data = null;
    }
    finally { done = true; clearTimeout(slowTimer); }
    return { data, timedOut: !!(data && data.pending), aborted };
  }

  /**
   * Apply one sigtrace payload to the UI: jump to `best` (optional) and feed
   * the 信号追踪 sheet.  Returns {jumped, multi, best, stale}.
   */
  async _applyTraceData(data, { text, file, line = 0, col = 0, tick = null, trigger = 'token', histFrom = null, replaceHist = false, autoJump = true, refining = false } = {}) {
    const best = data.best || null;
    const origins = Array.isArray(data.origins) ? data.origins : [];
    const bestOrigin = this._bestOriginFor(data);
    const multi = this._traceDataIsMulti(data);
    const staticMode = !!data.static;
    // v0.33.0: static answer for a signal written several times inside ONE
    // always/initial block → best is the block header + `writes` lists every
    // assignment to highlight.  (Single write → plain assignment line.)
    const blockJump = !!(best && best.kind === 'block');
    const writes = blockJump && Array.isArray(best.writes) ? best.writes : null;
    const key = `${file}:${line}:${col}:${text}@${tick}`;
    // v0.34.0 (GPT review): `_jumpToLoc` → `closeTraceModal()` bumps `_traceSeq`
    // exactly ONCE.  Capture the expected sequence before the await and verify
    // it after — a response for a superseded trace must not touch the sheet /
    // `_lastTraceData` / toasts at all.
    const expectSeq = this._traceSeq + ((autoJump && best && best.file) ? 1 : 0);
    let jumped = false;
    if (autoJump && best && best.file) {
      jumped = await this._jumpToLoc(best.file, best.line, best.col, best.end_col, { histFrom, replaceHist });
    }
    const stale = this._traceSeq !== expectSeq;
    if (stale) return { jumped: false, multi, best, stale: true };
    if (writes) this._setStaticWrites(writes);
    else if (!staticMode || !blockJump) this._setStaticWrites(null);
    this._lastTraceData = data;
    this._trace = {
      mode: 'data', key, tok: { text, kind: 'signal', line, col },
      text, file, line, col, tick: data.tick != null ? data.tick : tick,
      data, occurrences: [], signals: [], occurrencesLoaded: false,
      currentIndex: -1, activeIndex: -1, tab: 'data',
      best, multi, jumped, autoJumped: !!jumped,
    };
    const o = bestOrigin || {};
    const stmt = blockJump
      ? String(best.block || (best.reason || '') || 'always 块').trim()
      : String(o.stmt_text || o.line_text || text).trim();
    const rs = Array.isArray(o.reasons) ? o.reasons : [];
    const why = staticMode
      ? (blockJump ? `同一 always 块内 ${writes.length} 处写入 → 跳到块头并高亮全部写入` : '没有可用波形跳变 → 第一个赋值位置')
      : (rs.find((r) => r && r !== '已执行') || best.reason || '已执行');
    if (staticMode) {
      if (blockJump) {
        const linesTxt = writes.map((w) => `L${w.line}`).join('、');
        if (refining) this.onToast(`已跳到 always 块头：${best.file}:${best.line}（${stmt}；高亮 ${writes.length} 处写入 ${linesTxt}）· 正在按波形细化…`, 'success', { timeout: 2800, key: 'trace-data' });
        else this.onToast(`已跳到 always 块头：${best.file}:${best.line}（${stmt}；高亮 ${writes.length} 处写入 ${linesTxt}）`, 'success', { timeout: 4000, key: 'trace-data' });
      } else if (refining) this.onToast(`已跳到赋值候选：${best.file}:${best.line}（${stmt}）· 正在按波形细化…`, 'success', { timeout: 2400, key: 'trace-data' });
      else this.onToast(`已定位到第一个赋值位置：${best.file}:${best.line}（${stmt}）`, 'success', { timeout: 3600, key: 'trace-data' });
    } else if (multi) {
      const alts = Math.max(0, origins.length - 1);
      this.onToast(`已按波形定位到最近一次数值变化的赋值语句：${best.file}:${best.line}（${stmt}，${why}；另 ${alts} 个候选已列在「信号追踪」）`, 'success', { timeout: 3800, key: 'trace-data' });
    } else {
      this.onToast(`已按波形定位到最近一次数值变化的赋值语句：${best.file}:${best.line}（${stmt}，${why}）`, 'success', { timeout: 3600, key: 'trace-data' });
    }
    if (typeof this.onTraceData === 'function') {
      try {
        this.onTraceData(data, {
          auto: true, mode: 'data', trigger, multi, best, jumped,
          origins: origins.length, matches: origins.filter((o) => o && o.match).length,
          executed: origins.filter((o) => o && o.executed).length, static: staticMode,
          tick: data.tick != null ? data.tick : tick,
        });
      } catch { /* shell callback must never break tracing */ }
    }
    return { jumped, multi, best, stale };
  }

  /**
   * v0.32.0: user clicked 「跳到实际执行的赋值」 in the sheet after a slow
   * dynamic refinement that did not auto-jump.  Moves to data.best and (when
   * we are still on the static anchor) replaces that history entry, so ←
   * still returns to the clicked token.
   */
  async _applyRefine(data) {
    if (!data || !data.best || !data.best.file) return false;
    data.refine = Object.assign({}, data.refine || {}, { applied: true, different: true });
    const sb = (data.refine.static_best || {});
    const cur = this._histCur();
    const stillHere = !!cur && cur.file === sb.file && Number(cur.line) === Number(sb.line);
    const a = await this._applyTraceData(data, {
      text: data.text || '', file: data.file || '', line: data.line || 0, col: data.col || 0, tick: data.tick,
      trigger: 'refine', histFrom: null, replaceHist: stillHere, autoJump: true,
    });
    return !!a.jumped;
  }

  /**
   * v0.9 public API for app.js (row double-click / 行右键「跳转数据来源…」).
   * There is no `signalName === text` restriction here: the caller passes the
   * row's signal explicitly.  Never throws.
   *
   * v0.10: the flow always auto-jumps to the best source and feeds the bottom
   * "信号追踪" sheet; it never opens #trace-modal (`openModal` is accepted for
   * backwards compatibility and ignored).
   *
   * @param {{text:string,file?:string,line?:number,col?:number,tick?:number|null,
   *          signalPath?:string,openModal?:boolean,wide?:boolean}} opts
   * @returns {Promise<{data:object|null,best:object|null,multi?:boolean,fallback?:boolean}>}
   */
  async traceDataAt(opts = {}) {
    const text = String((opts && opts.text) || '');
    if (!text) return { data: null, best: null, fallback: true };
    let file = (opts && opts.file) || this.activeFile || '';
    const line = Number(opts && opts.line) || 0;
    const col = Number(opts && opts.col) || 0;
    const tick = opts ? opts.tick : null;
    const signalPath = (opts && opts.signalPath) || '';
    // The row may belong to a file that is not the active tab: open it first so
    // both the v0.7 fallback modal and the v0.9 reveal operate on that file.
    if (file && file !== this.activeFile && this.resolveFile(file)) {
      // noHist: the single history step for a row double-click is recorded by
      // _traceDataFlow below (from = the row's source location → to = origin).
      try { await this.showFile(file, { noHist: true }); } catch { /* ignore */ }
    }
    const inst = (opts && opts.instance)
      || (signalPath && signalPath.includes('.') ? signalPath.slice(0, signalPath.lastIndexOf('.')) : '')
      || this.instancePath || '';
    return this._traceDataFlow({
      text, file: file || this.activeFile || '', line, col, tick, signalPath,
      trigger: (opts && opts.trigger) || 'row', wide: !opts || opts.wide !== false,
      instance: inst,
    });
  }

  /**
   * Open #trace-modal on the "信号追踪（数据）" view and render an already
   * fetched /api/trace-data payload (no request).  Returns true when shown.
   */
  showTraceData(data) {
    if (!data || typeof data !== 'object' || !this.traceModal) return false;
    const text = String(data.text || (data.best && data.best.name) || '');
    const file = data.file || (this.activeFile || '');
    const tick = data.tick != null ? data.tick : 0;
    const tok = data._tok && typeof data._tok === 'object' ? data._tok : null;
    const clickLine = Number(data.line) || (tok ? Number(tok.line) || 0 : 0);
    const clickCol = tok ? Number(tok.col) || 0 : 0;
    const origins = Array.isArray(data.origins) ? data.origins : [];
    const best = data.best || null;
    const multi = this._traceDataIsMulti(data);
    this._abortTraceFetch();
    this._lastTraceData = data;
    this._traceSeq++;
    this._trace = {
      mode: 'data', key: `show:${text}:${tick}`, tok: { text, kind: 'signal' },
      text, file, line: clickLine, col: clickCol, tick,
      data, occurrences: [], signals: [], occurrencesLoaded: false,
      currentIndex: -1, activeIndex: -1, tab: 'data',
      best, multi, jumped: false, autoJumped: false,
    };
    this._openTraceModal();
    this._renderTraceDataView();
    return !!(this.traceModal && !this.traceModal.hidden);
  }

  /** Install the debug / e2e hook (source.js-owned; app.js does not use it). */
  _installTraceDebugHook() {
    try {
      const self = this;
      window.__wavebridgeTrace = {
        traceDataAt: (opts) => self.traceDataAt(opts || {}),
        showTraceData: (data) => self.showTraceData(data),
        traceToken: (tok, span, opts) => self.traceToken(tok, span, opts || {}),
        close: () => self.closeTraceModal(),
        get lastData() { return self._lastTraceData; },
        get trace() { return self._trace; },
      };
    } catch { /* debug hook is optional */ }
  }

  _openTraceModal() {
    const m = this.traceModal;
    if (!m) return;
    if (m.hidden) {
      const ae = document.activeElement;
      this._traceLastFocus = ae && ae !== document.body ? ae : null;
    }
    m.hidden = false;
    m.classList.add('is-open');
    if (!this._traceKeyHandler) {
      this._traceKeyHandler = (ev) => this._onTraceKey(ev);
      document.addEventListener('keydown', this._traceKeyHandler, true);
    }
  }

  closeTraceModal({ restoreFocus = true } = {}) {
    this._traceSeq++;
    this._trace = null;
    if (this._traceKeyHandler) {
      document.removeEventListener('keydown', this._traceKeyHandler, true);
      this._traceKeyHandler = null;
    }
    const m = this.traceModal;
    if (m) {
      m.classList.remove('is-open');
      m.hidden = true;
    }
    this._hideTraceTabs();
    if (this.traceBody) clear(this.traceBody);
    if (this.traceTitle) this.traceTitle.textContent = '代码追踪';
    const lf = this._traceLastFocus;
    this._traceLastFocus = null;
    if (restoreFocus && lf && document.contains(lf) && typeof lf.focus === 'function') {
      try { lf.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  _onTraceKey(ev) {
    if (!this.traceModal || this.traceModal.hidden) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      this.closeTraceModal();
      return;
    }
    const tr = this._trace;
    if (!tr || !this.traceBody) return;
    // v0.9: data view navigates .trace-src rows; old view keeps .trace-occ.
    const dataMode = tr.mode === 'data' && tr.tab === 'data';
    const rowSel = dataMode ? '.trace-src' : '.trace-occ';
    const items = Array.from(this.traceBody.querySelectorAll(rowSel));
    if (!items.length) return;
    const target = ev.target;
    const onButton = target && target.closest && target.closest('button');
    if (onButton && (ev.key === 'Enter' || ev.key === ' ')) return; // native button activation
    // Keyboard operations are relative to the focused occurrence row when the
    // focus is on one (Tab / arrows / click), otherwise to the active row.
    const focused = target && target.closest ? target.closest(rowSel) : null;
    const focusIdx = focused ? Number(focused.dataset.index) : -1;
    const idx = focusIdx >= 0 ? focusIdx : tr.activeIndex;
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      ev.stopPropagation();
      this._setTraceActive(Math.min(items.length - 1, (idx < 0 ? -1 : idx) + 1), true);
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      ev.stopPropagation();
      this._setTraceActive(Math.max(0, (idx < 0 ? items.length : idx) - 1), true);
    } else if (ev.key === 'Home') {
      ev.preventDefault();
      ev.stopPropagation();
      this._setTraceActive(0, true);
    } else if (ev.key === 'End') {
      ev.preventDefault();
      ev.stopPropagation();
      this._setTraceActive(items.length - 1, true);
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      ev.stopPropagation();
      if (dataMode) this._activateTraceSrc(idx >= 0 ? idx : 0);
      else this._activateOccurrence(idx >= 0 ? idx : 0);
    } else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
      // modal is open: do not let the waveform cursor nudge / page shortcuts fire
      ev.preventDefault();
      ev.stopPropagation();
    } else if (['f', 'F', 'l', 'L', '?', '/', 'Delete', 'Backspace'].includes(ev.key)) {
      // swallow page-level single-key shortcuts while the trace dialog is open
      ev.stopPropagation();
      if (ev.key === 'Backspace' || ev.key === 'Delete') ev.preventDefault();
    }
  }

  /** Keep the active row in sync when an occurrence receives focus (Tab). */
  _onTraceFocusIn(ev) {
    const tr = this._trace;
    if (!tr) return;
    const sel = tr.mode === 'data' && tr.tab === 'data' ? '.trace-src' : '.trace-occ';
    const row = ev.target && ev.target.closest ? ev.target.closest(sel) : null;
    if (!row) return;
    const idx = Number(row.dataset.index);
    if (!Number.isFinite(idx) || idx === tr.activeIndex) return;
    tr.activeIndex = idx;
    for (const n of this.traceBody.querySelectorAll(sel)) {
      n.classList.toggle('is-active', Number(n.dataset.index) === idx);
    }
  }

  _setTraceActive(idx, focus = false) {
    const tr = this._trace;
    if (!tr || !this.traceBody) return;
    const sel = tr.mode === 'data' && tr.tab === 'data' ? '.trace-src' : '.trace-occ';
    const items = Array.from(this.traceBody.querySelectorAll(sel));
    if (!items.length) return;
    idx = Math.max(0, Math.min(items.length - 1, idx));
    tr.activeIndex = idx;
    items.forEach((n, i) => n.classList.toggle('is-active', i === idx));
    const node = items[idx];
    if (node) {
      if (focus && typeof node.focus === 'function') {
        try { node.focus({ preventScroll: true }); } catch { /* ignore */ }
      }
      if (typeof node.scrollIntoView === 'function') {
        try { node.scrollIntoView({ block: 'nearest' }); } catch { /* ignore */ }
      }
    }
  }

  _renderTraceLoading(text, file, line) {
    if (this.traceTitle) this.traceTitle.textContent = `代码追踪 · ${text}`;
    if (!this.traceBody) return;
    clear(this.traceBody);
    this.traceBody.appendChild(el('div', { class: 'trace-loading', id: 'trace-loading', role: 'status', attrs: { 'aria-live': 'polite' } },
      el('span', { class: 'spinner' }),
      el('span', { text: `正在追踪 ${file}:${line} 中的 “${text}” …` }),
    ));
  }

  _renderTraceError(text, err) {
    if (this.traceTitle) this.traceTitle.textContent = `代码追踪 · ${text}`;
    if (!this.traceBody) return;
    clear(this.traceBody);
    this.traceBody.appendChild(el('div', { class: 'trace-error', id: 'trace-error', role: 'alert' },
      el('div', { class: 'code-error-ico', html: icon('warn', 22) }),
      el('div', { class: 'trace-error-msg', text: `代码追踪失败：${(err && err.message) || err}` }),
      el('div', { class: 'trace-hint', text: '请确认后端服务仍在运行。' }),
      el('button', { class: 'btn btn-soft btn-sm', type: 'button', text: '关闭', on: { click: () => this.closeTraceModal() } }),
    ));
  }

  _renderTraceBody() {
    const tr = this._trace;
    if (!tr || !this.traceBody) return;
    clear(this.traceBody);
    const occ = tr.occurrences;
    const sigs = tr.signals;
    const tok = tr.tok;
    if (this.traceTitle) this.traceTitle.textContent = `代码追踪 · ${tok.text}`;

    const wrap = el('div', { class: 'trace-wrap', id: 'trace-wrap' });
    wrap.appendChild(el('div', { class: 'trace-sub', id: 'trace-sub' },
      el('span', { class: 'trace-sub-ico', html: icon('search', 13), attrs: { 'aria-hidden': 'true' } }),
      el('span', { text: `${tr.file}:${tr.line} 中的 ` }),
      el('b', { class: 'trace-ident', text: `“${tok.text}”` }),
      el('span', { text: ` 共 ${occ.length} 处出处；另有 ${sigs.length} 个波形信号` }),
    ));
    wrap.appendChild(el('div', { class: 'trace-hint', id: 'trace-hint', text: '点击任一出处跳转到源码行（可跨文件）；点击右侧信号添加到波形（不关闭弹窗）；双击 token 只追踪、不会自动添加信号；Alt+双击 token 仍弹出候选菜单添加。' }));

    const cols = el('div', { class: 'trace-cols' });

    // ---- occurrences column ------------------------------------------------
    const occSec = el('section', { class: 'trace-sec trace-sec-occ', attrs: { 'aria-label': '所有出处' } });
    occSec.appendChild(el('h4', { class: 'trace-h', id: 'trace-occ-head' },
      el('span', { text: '所有出处' }),
      el('span', { class: 'trace-count', id: 'trace-occ-count', text: `${occ.length} 处` }),
    ));
    if (!occ.length) {
      occSec.appendChild(el('div', { class: 'trace-empty', id: 'trace-occ-empty' },
        el('div', { class: 'trace-empty-ico', html: icon('search', 22) }),
        el('div', { text: '没有找到该标识符的出处（文件可能未被索引）' }),
      ));
    } else {
      const list = el('ol', { class: 'trace-occ-list', id: 'trace-occ-list', attrs: { 'aria-label': '出处列表（↑↓ 选择，Enter 跳转）' } });
      for (let i = 0; i < occ.length; i++) {
        const o = occ[i];
        const isDecl = o.role === 'decl';
        const isCur = i === tr.currentIndex;
        const loc = `${o.file}:${o.line}`;
        const li = el('li', {
          class: `trace-occ ${isDecl ? 'is-decl' : 'is-use'} trace-role-${isDecl ? 'decl' : 'use'}${isCur ? ' is-current' : ''}`,
          dataset: {
            index: String(i), file: o.file || '', line: String(o.line ?? ''),
            col: String(o.col ?? ''), endCol: String(o.end_col ?? ''),
            role: isDecl ? 'decl' : 'use', kind: o.kind || '',
          },
          attrs: {
            tabindex: '0', role: 'button',
            title: `${loc} · ${o.kind || 'token'} · ${isDecl ? '声明' : '引用'}（点击跳到该行）`,
            'aria-label': `第 ${i + 1} 处：${loc} ${isDecl ? '声明' : '引用'} ${o.line_text || ''}`,
          },
        },
          el('span', { class: 'trace-occ-idx', text: String(i + 1) }),
          el('span', { class: 'trace-occ-loc', text: loc }),
          el('span', { class: `trace-role trace-role-${isDecl ? 'decl' : 'use'}`, text: isDecl ? '声明' : '引用' }),
          o.kind ? el('span', { class: 'trace-kind', text: o.kind }) : null,
          el('span', { class: 'trace-occ-text', text: o.line_text || '', title: o.line_text || '' }),
          isCur ? el('span', { class: 'trace-cur', text: '当前' }) : null,
        );
        list.appendChild(li);
      }
      occSec.appendChild(list);
    }
    cols.appendChild(occSec);

    // ---- waveform signals column ------------------------------------------
    const sigSec = el('section', { class: 'trace-sec trace-sec-sig', attrs: { 'aria-label': '对应波形信号' } });
    sigSec.appendChild(el('h4', { class: 'trace-h', id: 'trace-sig-head' },
      el('span', { text: '对应波形信号' }),
      el('span', { class: 'trace-count', id: 'trace-sig-count', text: `${sigs.length} 个` }),
    ));
    if (!sigs.length) {
      sigSec.appendChild(el('div', { class: 'trace-empty', id: 'trace-signals-empty' },
        el('div', { class: 'trace-empty-ico', html: icon('warn', 22) }),
        el('div', { text: '没有对应的波形信号' }),
        el('div', { class: 'trace-hint', text: '可能该标识符未 dump、被优化，或只是参数 / 实例名；出处列表仍然可用。' }),
      ));
    } else {
      const list = el('ul', { class: 'trace-sig-list', id: 'trace-sig-list', attrs: { 'aria-label': '对应波形信号列表' } });
      for (const sig of sigs) {
        const src = sig.src || null;
        const inWave = this.addedIds.has(sig.id);
        const li = el('li', {
          class: `trace-sig${inWave ? ' is-added' : ''}`,
          dataset: { path: sig.path || '', id: sig.id || '' },
        });
        li.appendChild(el('button', {
          class: `trace-sig-add${inWave ? ' is-added' : ''}`, type: 'button',
          dataset: { addPath: sig.path || '', signalId: sig.id || '' },
          attrs: {
            title: inWave ? `${sig.path} 已在波形中（点击高亮该行）` : `添加 ${sig.path} 到波形`,
            'aria-label': inWave ? `${sig.path} 已在波形中` : `添加 ${sig.path} 到波形`,
            'aria-pressed': inWave ? 'true' : 'false',
          },
        },
          el('span', { class: 'trace-sig-plus', text: inWave ? '✓' : '＋' }),
          el('span', { class: 'trace-sig-name', text: sig.path || '(未知信号)' }),
          el('span', { class: 'trace-sig-width', text: sig.width != null ? `${sig.width} bit` : '' }),
          el('span', { class: 'trace-sig-act', text: inWave ? '已在波形中' : '添加波形' }),
        ));
        const meta = el('div', { class: 'trace-sig-meta' });
        if (src && src.file) {
          meta.appendChild(el('button', {
            class: 'trace-sig-src', type: 'button',
            dataset: {
              jumpFile: src.file, jumpLine: String(src.line ?? 1),
              jumpCol: String(src.col ?? ''), jumpEnd: String(src.end_col ?? src.endCol ?? ''),
            },
            attrs: { title: `跳到 ${sig.path} 的声明：${src.file}:${src.line}` },
          },
            el('span', { class: 'trace-sig-src-label', text: '声明' }),
            el('span', { class: 'trace-sig-src-loc', text: `${src.file}:${src.line}` }),
          ));
        } else {
          meta.appendChild(el('span', { class: 'trace-sig-src-none', text: '无声明位置' }));
        }
        meta.appendChild(el('button', {
          class: 'trace-sig-copy', type: 'button', dataset: { copyPath: sig.path || '' },
          attrs: { title: `复制路径 ${sig.path || ''}` }, text: '复制',
        }));
        li.appendChild(meta);
        list.appendChild(li);
      }
      sigSec.appendChild(list);
    }
    cols.appendChild(sigSec);
    wrap.appendChild(cols);
    this.traceBody.appendChild(wrap);

    this._setTraceActive(tr.currentIndex >= 0 ? tr.currentIndex : 0, false);
    if (this.traceCard) {
      try { this.traceCard.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  /* ---------------- v0.9: "信号追踪（数据）" view + tabs ------------------- */

  /** Inject the two view tabs into #trace-card (once), just above #trace-body. */
  _ensureTraceTabs(show = true) {
    if (this._traceTabsEl && this._traceTabsEl.isConnected) {
      if (show) this._traceTabsEl.hidden = false;
      return this._traceTabsEl;
    }
    if (!this.traceCard || !this.traceBody) return null;
    const tabs = el('div', {
      class: 'trace-tabs', id: 'trace-tabs', role: 'tablist',
      attrs: { 'aria-label': '追踪视图切换' }, hidden: !show,
    },
      el('button', {
        class: 'trace-tab', id: 'trace-tab-data', type: 'button', role: 'tab',
        dataset: { traceTab: 'data' }, attrs: { 'aria-selected': 'false', 'aria-controls': 'trace-body' },
      },
        el('span', { class: 'trace-tab-ico', text: '◆', attrs: { 'aria-hidden': 'true' } }),
        el('span', { text: '信号追踪（数据）' }),
      ),
      el('button', {
        class: 'trace-tab', id: 'trace-tab-occ', type: 'button', role: 'tab',
        dataset: { traceTab: 'occ' }, attrs: { 'aria-selected': 'false', 'aria-controls': 'trace-body' },
      },
        el('span', { class: 'trace-tab-ico', text: '≡', attrs: { 'aria-hidden': 'true' } }),
        el('span', { text: '全部出处' }),
      ),
      el('span', { class: 'trace-tab-meta', id: 'trace-tab-meta' }),
    );
    this.traceCard.insertBefore(tabs, this.traceBody);
    this._traceTabsEl = tabs;
    return tabs;
  }

  _hideTraceTabs() {
    if (this._traceTabsEl) this._traceTabsEl.hidden = true;
  }

  _setTraceTabActive(tab) {
    const dataBtn = this._traceTabsEl && this._traceTabsEl.querySelector('#trace-tab-data');
    const occBtn = this._traceTabsEl && this._traceTabsEl.querySelector('#trace-tab-occ');
    if (dataBtn) {
      dataBtn.classList.toggle('is-active', tab === 'data');
      dataBtn.setAttribute('aria-selected', tab === 'data' ? 'true' : 'false');
    }
    if (occBtn) {
      occBtn.classList.toggle('is-active', tab === 'occ');
      occBtn.setAttribute('aria-selected', tab === 'occ' ? 'true' : 'false');
    }
  }

  /** Switch between the data view and the (lazily fetched) all-occurrences view. */
  async _switchTraceTab(tab, target = null) {
    const tr = this._trace;
    if (!tr || tr.mode !== 'data' || !this.traceBody) return false;
    if (tab === 'data') {
      tr.tab = 'data';
      this._renderTraceDataView();
      return true;
    }
    if (tr.occurrencesLoaded) {
      tr.tab = 'occ';
      this._renderTraceBody();
      if (target) this._focusOccurrenceFor(target);
      return true;
    }
    tr.tab = 'occ';
    const seq = ++this._traceSeq;
    this._ensureTraceTabs(true);
    this._setTraceTabActive('occ');
    this._renderTraceLoading(tr.text, tr.file, tr.line);
    let data;
    try {
      data = await this.api.traceToken(tr.text, tr.file, tr.line, tr.col);
    } catch (err) {
      if (seq !== this._traceSeq || this._trace !== tr) return false;
      this._renderTraceError(tr.text, err);
      return false;
    }
    if (seq !== this._traceSeq || this._trace !== tr || tr.mode !== 'data') return false;
    tr.occurrences = Array.isArray(data && data.occurrences) ? data.occurrences : [];
    tr.signals = Array.isArray(data && data.signals) ? data.signals : [];
    tr.occurrencesLoaded = true;
    tr.currentIndex = this._currentOccurrenceIndex(tr.occurrences, tr.file, tr.line, tr.col);
    this._renderTraceBody();
    if (target) this._focusOccurrenceFor(target);
    return true;
  }

  _focusOccurrenceFor(target) {
    const tr = this._trace;
    if (!tr || !this.traceBody || !target) return;
    const idx = this._currentOccurrenceIndex(
      tr.occurrences, target.file, Number(target.line),
      target.col == null || target.col === '' ? -1 : Number(target.col),
    );
    if (idx >= 0) this._setTraceActive(idx, true);
  }

  /** Jump from a `.trace-src` card to its file:line (closes the modal). */
  _jumpToSrcEl(row) {
    if (!row || !row.dataset) return false;
    const d = row.dataset;
    const num = (v) => (v === '' || v == null ? null : Number(v));
    return this._jumpToLoc(d.file || '', Number(d.line) || 1, num(d.col), num(d.endCol));
  }

  _activateTraceSrc(index) {
    const tr = this._trace;
    if (!tr || tr.mode !== 'data' || !this.traceBody) return false;
    const items = Array.from(this.traceBody.querySelectorAll('.trace-src'));
    const row = items[index];
    if (!row) return false;
    return this._jumpToSrcEl(row);
  }

  /** Build one candidate-source card `.trace-src` (never injects raw HTML). */
  _buildTraceSrcCard(o, best, index, sig) {
    // Prefer the backend's origin id (unique per signal instance); sibling
    // instances share file:line:col but are NOT the best source.
    const isBest = !!(best && (best.origin_id ? o.id === best.origin_id : (o.file === best.file
      && Number(o.line) === Number(best.line) && (best.col == null || Number(o.col) === Number(best.col))
      && (!best.signal_path || o.signal_path === best.signal_path))));
    const isMatch = !!o.match;
    const cls = `trace-src${isMatch ? ' is-match' : ' is-cand'}${isBest ? ' is-best' : ''}`;
    const loc = `${o.file || ''}:${o.line || 0}${o.col != null ? ':' + o.col : ''}`;
    const stmt = String(o.stmt_text || o.line_text || '').trim();
    const op = String(o.op || '');
    const opText = op === '<=' ? '<= 非阻塞' : (op === '=' ? '= 阻塞' : (op || '赋值'));
    const card = el('div', {
      class: cls,
      dataset: {
        originId: o.id || '', file: o.file || '', line: String(o.line ?? ''),
        col: o.col == null ? '' : String(o.col), endCol: o.end_col == null ? '' : String(o.end_col),
        match: isMatch ? '1' : '0',
        active: o.active === true ? '1' : (o.active === false ? '0' : ''),
        index: String(index), signalPath: o.signal_path || (sig && sig.path) || '',
        score: String(o.score == null ? '' : o.score),
      },
      attrs: {
        tabindex: '0', role: 'button',
        'aria-label': `${isBest ? '最佳来源' : (isMatch ? '匹配' : '候选')}：${loc} ${stmt}（↑↓ 选择，Enter 跳转）`,
        title: `${loc}${isMatch ? ' · 匹配游标处新值' : ' · 不匹配'}（点击选中，Enter 或双击跳转）`,
      },
    });
    const badgeText = isBest ? '★ 最佳来源' : (isMatch ? '✓ 匹配' : '候选');
    const badgeCls = isBest ? 'trace-src-badge is-best' : (isMatch ? 'trace-src-badge is-match' : 'trace-src-badge is-cand');
    card.appendChild(el('div', { class: 'trace-src-head' },
      el('span', { class: badgeCls, text: badgeText }),
      el('span', { class: 'trace-src-loc', text: loc }),
      el('span', { class: 'trace-src-op', text: opText, title: `赋值操作符 ${op || '—'} · ${o.kind || ''}` }),
      el('span', {
        class: 'trace-src-score', text: `score ${o.score != null ? o.score : '—'}`,
        title: '后端匹配评分：匹配 RHS +100、条件成立 +30、常量 RHS +20、同文件 +5、条件不成立 -40、RHS 不一致 -10',
      }),
    ));
    // statement text with the RHS highlighted (text nodes only)
    const stmtEl = el('div', { class: 'trace-src-stmt', title: stmt });
    const rhs = String(o.rhs || '');
    const rhsAt = rhs ? stmt.lastIndexOf(rhs) : -1;
    if (rhs && rhsAt >= 0) {
      stmtEl.appendChild(document.createTextNode(stmt.slice(0, rhsAt)));
      stmtEl.appendChild(el('span', { class: 'trace-src-rhs', text: stmt.slice(rhsAt, rhsAt + rhs.length) }));
      stmtEl.appendChild(document.createTextNode(stmt.slice(rhsAt + rhs.length)));
    } else {
      stmtEl.textContent = stmt;
    }
    card.appendChild(stmtEl);
    // enclosing always / initial block
    if (o.block) {
      card.appendChild(el('div', { class: 'trace-src-block' },
        el('span', { class: 'trace-src-block-label', text: '所在块' }),
        el('code', { class: 'trace-src-block-code', text: String(o.block).trim() }),
        o.block_line != null ? el('span', { class: 'trace-src-block-line', text: `L${o.block_line}` }) : null,
      ));
    } else {
      card.appendChild(el('div', { class: 'trace-src-block' },
        el('span', { class: 'trace-src-block-label', text: '所在块' }),
        el('span', { class: 'trace-src-block-code', text: op === 'assign' ? 'assign 连续赋值' : '（无 always / initial 块信息）' }),
      ));
    }
    // branch conditions
    const conds = Array.isArray(o.conds) ? o.conds : [];
    const cbox = el('div', { class: `trace-src-conds${conds.length ? '' : ' is-empty'}`, attrs: { 'aria-label': '分支条件' } });
    if (conds.length) {
      for (const c of conds) {
        const st = c.ok === true ? 'ok' : (c.ok === false ? 'bad' : 'unk');
        const mark = c.ok === true ? '✓ 成立' : (c.ok === false ? '✗ 不成立' : '? 未知');
        // Backend `text` is the raw predicate as written (e.g. "!rst_n" for an
        // else-branch of `if (rst_n)`); only wrap when it isn't already negated.
        const rawPred = String(c.text || '');
        const pred = c.negate
          ? (/^!\s*/.test(rawPred) ? `${rawPred}（else 分支）` : `!(${rawPred})（else 分支）`)
          : rawPred;
        cbox.appendChild(el('span', { class: `trace-cond is-${st}`, dataset: { ok: c.ok === true ? '1' : (c.ok === false ? '0' : '') } },
          el('span', { class: 'trace-cond-mark', text: mark }),
          el('code', { class: 'trace-cond-text', text: pred }),
          c.value != null ? el('span', { class: 'trace-cond-val', text: `= ${c.value}` }) : null,
        ));
      }
    } else {
      cbox.appendChild(el('span', { class: 'trace-cond-none', text: '无分支条件（无条件执行）' }));
    }
    card.appendChild(cbox);
    // RHS evaluation at the pre-edge tick
    const rhsVal = o.rhs_known
      ? `RHS 求值 = ${o.rhs_value != null ? o.rhs_value : '—'}${o.rhs_width != null ? `（${o.rhs_width} bit）` : ''}`
      : 'RHS 无法求值';
    card.appendChild(el('div', { class: `trace-src-rhsval${o.rhs_known ? '' : ' is-unknown'}` },
      el('span', { class: 'trace-src-rhsval-main', text: rhsVal }),
      o.eval_tick != null ? el('span', {
        class: 'trace-src-evaltick', text: `@ ${this._fmtTraceTime(o.eval_tick)} 求值`,
        title: '非阻塞赋值在时钟沿前 tick-1 求值',
      }) : null,
    ));
    // backend reasons
    const reasons = Array.isArray(o.reasons) ? o.reasons : [];
    if (reasons.length) {
      const ul = el('ul', { class: 'trace-src-reasons' });
      for (const r of reasons) ul.appendChild(el('li', { class: 'trace-src-reason', text: String(r) }));
      card.appendChild(ul);
    }
    // actions
    card.appendChild(el('div', { class: 'trace-src-actions' },
      el('button', {
        class: 'btn btn-soft btn-sm trace-src-jump', type: 'button',
        dataset: {
          jumpFile: o.file || '', jumpLine: String(o.line ?? 1),
          jumpCol: o.col == null ? '' : String(o.col), jumpEnd: o.end_col == null ? '' : String(o.end_col),
        },
        attrs: { title: `跳到 ${o.file}:${o.line}` },
        text: '跳转到此处',
      }),
      el('button', {
        class: 'btn btn-soft btn-sm trace-src-occ', type: 'button',
        dataset: {
          srcOcc: '1', srcFile: o.file || '', srcLine: String(o.line ?? ''),
          srcCol: o.col == null ? '' : String(o.col),
        },
        attrs: { title: `在「全部出处」中定位 ${o.file}:${o.line}` },
        text: '在全部出处中查看',
      }),
    ));
    return card;
  }

  /** Render the v0.9 "信号追踪（数据）" view into #trace-body. */
  _renderTraceDataView() {
    const tr = this._trace;
    if (!tr || tr.mode !== 'data' || !this.traceBody) return;
    const data = tr.data || {};
    const best = tr.best || data.best || null;
    const origins = Array.isArray(data.origins) ? data.origins : [];
    const signals = Array.isArray(data.signals) ? data.signals : [];
    const text = tr.text || data.text || '';
    const tick = data.tick != null ? data.tick : tr.tick;
    const matchCount = origins.filter((o) => o && o.match).length;
    clear(this.traceBody);
    this._ensureTraceTabs(true);
    this._setTraceTabActive('data');
    if (this.traceTitle) this.traceTitle.textContent = `信号追踪 · ${text}`;
    const tabMeta = this._traceTabsEl && this._traceTabsEl.querySelector('#trace-tab-meta');
    if (tabMeta) tabMeta.textContent = `${matchCount} 个匹配 / ${origins.length} 个候选`;

    const wrap = el('div', { class: 'trace-wrap trace-data-wrap', id: 'trace-data-wrap' });

    // ---- summary line ------------------------------------------------------
    const focusSig = (best && signals.find((s) => s && s.path === best.signal_path))
      || signals.find((s) => s && s.origin_count > 0) || signals[0] || null;
    const summary = el('div', { class: 'trace-sub trace-data-summary', id: 'trace-data-summary' });
    summary.appendChild(el('span', { class: 'trace-sub-ico', html: icon('search', 13), attrs: { 'aria-hidden': 'true' } }));
    summary.appendChild(el('span', { class: 'trace-data-cursor', text: `游标 A = ${this._fmtTraceTime(tick)}` }));
    if (focusSig) {
      const trn = focusSig.transition || {};
      const nm = focusSig.name || focusSig.path || text;
      const changed = trn.prev != null && trn.next != null && String(trn.prev) !== String(trn.next);
      if (trn.at === false || !changed) {
        summary.appendChild(el('span', {
          class: 'trace-data-trans is-nojump',
          text: `游标处 ${nm} 未发生跳变（当前值 ${this._fmtTraceValue(focusSig.value, focusSig.width)}，最近变化 ${this._fmtTraceTime(trn.t)}）`,
        }));
      } else {
        summary.appendChild(el('span', {
          class: 'trace-data-trans',
          text: `（${nm} 由 ${trn.prev} → ${trn.next}，变化于 ${this._fmtTraceTime(trn.t)}）`,
        }));
      }
    }
    summary.appendChild(el('span', { class: 'trace-data-sep', text: '·' }));
    summary.appendChild(el('span', { class: 'trace-data-signal', text: `信号 ${focusSig ? focusSig.path : text}` }));
    summary.appendChild(el('span', { class: 'trace-data-sep', text: '·' }));
    summary.appendChild(el('span', {
      class: 'trace-data-counts', id: 'trace-data-counts',
      text: `找到 ${origins.length} 个候选源头，${matchCount} 个匹配`,
    }));
    wrap.appendChild(summary);

    // ---- multi-source note ------------------------------------------------
    if (tr.multi && best) {
      const lead = tr.autoJumped ? `已自动跳转到最佳来源 ${best.file}:${best.line}` : `最佳来源为 ${best.file}:${best.line}`;
      wrap.appendChild(el('div', { class: 'trace-multi-note', id: 'trace-multi-note', role: 'status' },
        el('span', { class: 'trace-multi-ico', text: '◆', attrs: { 'aria-hidden': 'true' } }),
        el('span', { text: `发现 ${origins.length} 个候选源头（${matchCount} 个匹配）——${lead}；其余来源如下` }),
      ));
    }

    const cols = el('div', { class: 'trace-cols trace-data-cols' });

    // ---- left: candidate sources (grouped per signal) ---------------------
    const srcSec = el('section', { class: 'trace-sec trace-sec-src', attrs: { 'aria-label': '信号追踪（按数据匹配排序）' } });
    srcSec.appendChild(el('h4', { class: 'trace-h', id: 'trace-src-head' },
      el('span', { text: '信号追踪（按数据匹配排序）' }),
      el('span', { class: 'trace-count', id: 'trace-src-count', text: `${origins.length} 候选 · ${matchCount} 匹配` }),
    ));
    const srcScroll = el('div', { class: 'trace-src-scroll', id: 'trace-src-list' });
    if (!signals.length) {
      srcScroll.appendChild(el('div', { class: 'trace-empty', id: 'trace-src-empty' },
        el('div', { class: 'trace-empty-ico', html: icon('search', 22) }),
        el('div', { text: '没有找到可用于数据追踪的波形信号' }),
        el('div', { class: 'trace-hint', text: '双击源码中的信号 token 可追踪数据来源。' }),
      ));
    } else {
      let it = 0;
      for (const sig of signals) {
        const trn = sig.transition || {};
        const changed = trn.prev != null && trn.next != null && String(trn.prev) !== String(trn.next);
        const grp = el('div', {
          class: 'trace-src-group',
          dataset: {
            signalPath: sig.path || '', originCount: String(sig.origin_count || 0),
            matchCount: String(sig.match_count || 0),
          },
        });
        const transChip = changed && trn.at !== false
          ? `过渡 ${trn.prev} → ${trn.next} @ ${this._fmtTraceTime(trn.t)}`
          : (changed ? `最近跳变 ${trn.prev} → ${trn.next} @ ${this._fmtTraceTime(trn.t)}` : `游标处无跳变 · 值 ${this._fmtTraceValue(sig.value, sig.width)}`);
        grp.appendChild(el('div', { class: 'trace-src-group-head' },
          el('span', { class: 'trace-src-group-path', text: sig.path || '(未知信号)' }),
          el('span', { class: 'trace-src-group-width', text: sig.width != null ? `${sig.width} bit` : '' }),
          el('span', { class: 'trace-src-group-trans', text: transChip }),
          el('span', { class: 'trace-src-group-count', text: `匹配 ${sig.match_count || 0} / 候选 ${sig.origin_count || 0}` }),
        ));
        const olist = Array.isArray(sig.origins) ? sig.origins : [];
        if (!olist.length) {
          grp.appendChild(el('div', { class: 'trace-src-none', text: '未找到针对该信号的赋值语句（可能是 testbench 直接驱动 / 端口 / 数组 / 不支持语法）' }));
        } else {
          for (const o of olist) {
            grp.appendChild(this._buildTraceSrcCard(o, best, it, sig));
            it++;
          }
        }
        srcScroll.appendChild(grp);
      }
    }
    srcSec.appendChild(srcScroll);
    cols.appendChild(srcSec);

    // ---- right: waveform signals at the cursor -----------------------------
    const sigSec = el('section', { class: 'trace-sec trace-sec-sig', attrs: { 'aria-label': '波形信号与游标值' } });
    sigSec.appendChild(el('h4', { class: 'trace-h', id: 'trace-sig-head' },
      el('span', { text: '对应波形信号' }),
      el('span', { class: 'trace-count', id: 'trace-sig-count', text: `${signals.length} 个` }),
    ));
    const sigList = el('ul', { class: 'trace-sig-list trace-data-siglist', id: 'trace-data-sig-list', attrs: { 'aria-label': '波形信号列表（游标处）' } });
    if (!signals.length) {
      sigList.appendChild(el('li', { class: 'trace-empty', text: '没有对应波形信号' }));
    } else {
      for (const sig of signals) {
        const trn = sig.transition || {};
        const changed = trn.prev != null && trn.next != null && String(trn.prev) !== String(trn.next);
        const isFocus = !!(focusSig && sig.path === focusSig.path);
        sigList.appendChild(el('li', {
          class: `trace-sig trace-data-sig${isFocus ? ' is-focus' : ''}${sig.match_count > 0 ? ' has-match' : ''}`,
          dataset: {
            path: sig.path || '', originCount: String(sig.origin_count || 0),
            matchCount: String(sig.match_count || 0), value: String(sig.value == null ? '' : sig.value),
          },
        },
          el('div', { class: 'trace-data-sig-top' },
            el('span', { class: 'trace-sig-name', text: sig.path || '(未知信号)' }),
            el('span', { class: 'trace-sig-width', text: sig.width != null ? `${sig.width} bit` : '' }),
            el('span', { class: 'trace-data-sig-val', text: this._fmtTraceValue(sig.value, sig.width), title: `游标处原始值 ${sig.value == null ? '—' : sig.value}` }),
          ),
          el('div', { class: 'trace-data-sig-meta' },
            el('span', {
              class: 'trace-data-sig-trans',
              text: changed
                ? `${trn.prev} → ${trn.next} @ ${this._fmtTraceTime(trn.t)}${trn.at === false ? '（非游标处跳变）' : ''}`
                : `无跳变 · 当前 ${this._fmtTraceValue(sig.value, sig.width)}`,
            }),
          ),
          el('div', { class: 'trace-data-sig-meta' },
            el('span', { class: 'trace-data-sig-counts', text: `候选源头 ${sig.origin_count || 0} · 匹配 ${sig.match_count || 0}` }),
          ),
        ));
      }
    }
    sigSec.appendChild(sigList);
    cols.appendChild(sigSec);
    wrap.appendChild(cols);
    this.traceBody.appendChild(wrap);

    // initial keyboard-active row = the best origin (★)
    let bestIdx = origins.findIndex((o) => best && (o.id === best.origin_id
      || (o.file === best.file && Number(o.line) === Number(best.line)
        && (best.col == null || Number(o.col) === Number(best.col)))));
    if (bestIdx < 0) bestIdx = 0;
    const rows = this.traceBody.querySelectorAll('.trace-src');
    tr.activeIndex = rows.length ? Math.min(bestIdx, rows.length - 1) : -1;
    rows.forEach((n, i) => n.classList.toggle('is-active', i === tr.activeIndex));
    if (this.traceCard) {
      try { this.traceCard.focus({ preventScroll: true }); } catch { /* ignore */ }
    }
  }

  /** Refresh the 添加波形 buttons after addedIds changed (or after an add). */
  _refreshTraceAdded() {
    const tr = this._trace;
    if (!tr || !this.traceBody) return;
    for (const btn of this.traceBody.querySelectorAll('[data-add-path]')) {
      const id = btn.dataset.signalId || '';
      const inWave = this.addedIds.has(id);
      btn.classList.toggle('is-added', inWave);
      btn.setAttribute('aria-pressed', inWave ? 'true' : 'false');
      const act = btn.querySelector('.trace-sig-act');
      if (act) act.textContent = inWave ? '已在波形中' : '添加波形';
      const plus = btn.querySelector('.trace-sig-plus');
      if (plus) plus.textContent = inWave ? '✓' : '＋';
      const row = btn.closest('.trace-sig');
      if (row) row.classList.toggle('is-added', inWave);
      btn.title = inWave
        ? `${btn.dataset.addPath || '该信号'} 已在波形中（点击高亮该行）`
        : `添加 ${btn.dataset.addPath || ''} 到波形`;
    }
  }

  _traceAddSignal(path, id) {
    const tr = this._trace;
    if (!tr) return false;
    const dataSigs = tr.mode === 'data' && tr.data && Array.isArray(tr.data.signals) ? tr.data.signals : [];
    const sig = tr.signals.find((s) => (id && String(s.id) === String(id)) || (path && s.path === path))
      || dataSigs.find((s) => (id && String(s.id) === String(id)) || (path && s.path === path));
    if (!sig) return false;
    if (typeof this.onTraceAdd !== 'function') {
      this.onToast(`未连接波形面板，无法添加 ${sig.path}`, 'warn', { timeout: 2400, key: 'trace-add' });
      return false;
    }
    let added = false;
    try { added = this.onTraceAdd(sig) === true; } catch { added = false; }
    this._refreshTraceAdded();
    return added;
  }

  /** v0.18.0: context menu for a source signal token — copy its hierarchy path(s). */
  /* ========================================================================
   * v0.24.0 — module instantiation names → jump to the module definition
   * ====================================================================== */

  /**
   * Jump to the definition of the module type at an instantiation site.
   * `ref` is a module_refs entry: {text, module, instance, def:{file,line,col}}.
   */
  async jumpToModuleRef(ref) {
    if (!ref) return false;
    const mod = ref.module || ref.text || '';
    const def = ref.def || {};
    if (!def.file || !def.line) {
      if (this.onToast) this.onToast(`未找到模块 ${mod} 的定义（可能源码不在本次编译列表中）`, 'warn', { timeout: 3200, key: 'mod-jump' });
      return false;
    }
    const loc = {
      file: def.file, line: Number(def.line) || 1, col: def.col ?? 0,
      endCol: (def.col ?? 0) + String(mod).length,
    };
    const ok = await this.reveal(loc);
    if (!ok && this.onToast) {
      this.onToast(`无法打开模块 ${mod} 的定义：${def.file} 不在本次运行的源文件列表中`, 'warn', { timeout: 3200, key: 'mod-jump' });
    }
    return ok;
  }

  _showModuleRefMenu(ref, x, y) {
    if (!ref) return;
    const mod = ref.module || ref.text || '';
    const def = ref.def || {};
    const locTxt = def.file ? `${def.file}:${def.line}` : '';
    const items = [{ header: `模块 ${mod}${ref.instance ? '  ·  实例 ' + ref.instance : ''}` }];
    items.push({
      label: '跳转到实例化位置…', icon: 'target', cmd: 'goto-module-sites',
      action: () => this.openModuleSites(mod, { from: ref }),
    });
    items.push({
      label: '跳转到模块定义', icon: 'code', cmd: 'goto-module-def',
      action: () => this.jumpToModuleRef(ref),
    });
    items.push({
      label: '复制模块名', icon: 'copy', cmd: 'copy-module-name',
      action: async () => {
        try { await navigator.clipboard.writeText(mod); } catch { /* ignore */ }
        if (this.onToast) this.onToast(`已复制模块名：${mod}`, 'success', { timeout: 1500, key: 'copy-mod' });
      },
    });
    if (locTxt) items.push({ header: `定义位置：${locTxt}` });
    showContextMenu({ x, y, items, label: '模块跳转' });
  }

  _showModuleDefMenu(def, x, y) {
    if (!def) return;
    const mod = def.module || def.text || '';
    const d = def.def || {};
    const locTxt = d.file ? `${d.file}:${d.line}` : '';
    const items = [{ header: `模块 ${mod} 的定义` }];
    items.push({
      label: '跳转到实例化位置…', icon: 'target', cmd: 'goto-module-sites',
      action: () => this.openModuleSites(mod, { from: def }),
    });
    items.push({
      label: '复制模块名', icon: 'copy', cmd: 'copy-module-name',
      action: async () => {
        try { await navigator.clipboard.writeText(mod); } catch { /* ignore */ }
        if (this.onToast) this.onToast(`已复制模块名：${mod}`, 'success', { timeout: 1500, key: 'copy-mod' });
      },
    });
    if (locTxt) items.push({ header: `定义位置：${locTxt}` });
    showContextMenu({ x, y, items, label: '模块跳转' });
  }

  /* ========================================================================
   * v0.29.0 — module name double-click → instantiation location(s)
   *
   * A module may be instantiated 0 (top), 1, or many times (e.g. 86
   * sirv_gnrl_dfflr flops in E203).  One site → jump straight there; several
   * → show a searchable list (file:line · instance path · source line) and
   * let the user pick.  The instantiation location is exact: module type
   * name column on the `module_type #(...) inst (` line.
   * ====================================================================== */
  async openModuleSites(moduleName, opts = {}) {
    const mod = String(moduleName || '').trim();
    if (!mod) return false;
    let res = null;
    try {
      res = await this.api.moduleSites(mod);
    } catch (err) {
      if (this.onToast) this.onToast(`查找模块 ${mod} 的实例化位置失败：${(err && err.message) || err}`, 'error', { timeout: 3000, key: 'mod-sites' });
      return false;
    }
    if (!res || res.ok === false) {
      if (this.onToast) this.onToast(`查找模块 ${mod} 的实例化位置失败：${(res && res.error) || '未知错误'}`, 'error', { timeout: 3000, key: 'mod-sites' });
      return false;
    }
    const sites = Array.isArray(res.sites) ? res.sites : [];
    if (!sites.length) {
      if (this.onToast) this.onToast(`模块 ${mod} 没有被实例化（可能是顶层模块），没有实例化位置`, 'info', { timeout: 3200, key: 'mod-sites' });
      return false;
    }
    if (sites.length === 1) return this._jumpToModuleSite(sites[0], mod);
    this._showModuleSitesModal(res, mod);
    return true;
  }

  async _jumpToModuleSite(site, mod, { quiet = false } = {}) {
    if (!site) return false;
    const loc = {
      file: site.file, line: Number(site.line) || 1, col: site.col ?? 0,
      endCol: site.end_col ?? ((site.col ?? 0) + String(mod || '').length),
      path: site.instance_path || undefined,
    };
    const ok = await this.reveal(loc);
    if (!ok) {
      if (this.onToast) this.onToast(`无法打开 ${site.file}：文件不在本次运行的源文件列表中`, 'warn', { timeout: 3200, key: 'mod-sites' });
      return false;
    }
    if (!quiet && this.onToast) {
      this.onToast(`已跳转到模块 ${mod} 的实例化位置：${site.file}:${site.line}（实例 ${site.instance}）`, 'success', { timeout: 2800, key: 'mod-sites' });
    }
    return true;
  }

  _closeModuleSitesModal() {
    const m = this._modSitesModal;
    if (!m) return;
    this._modSitesModal = null;
    try { document.removeEventListener('keydown', m._onKey, true); } catch { /* ignore */ }
    try { m.remove(); } catch { /* ignore */ }
  }

  _showModuleSitesModal(res, mod) {
    this._closeModuleSitesModal();
    // close any open context menu first
    document.querySelectorAll('.context-menu, .candidate-menu').forEach((n) => n.remove());
    const sites = Array.isArray(res.sites) ? res.sites.slice() : [];
    const defn = res.def || null;
    const overlay = el('div', { class: 'wb-sites-overlay', role: 'presentation' });
    const panel = el('div', { class: 'wb-sites-panel', role: 'dialog', attrs: { 'aria-modal': 'true', 'aria-label': `模块 ${mod} 的实例化位置` } });
    const head = el('div', { class: 'wb-sites-head' },
      el('div', { class: 'wb-sites-title' },
        el('span', { class: 'wb-sites-ico', html: icon('layers', 16), attrs: { 'aria-hidden': 'true' } }),
        el('span', { text: `模块 ${mod} 的实例化位置` }),
        el('span', { class: 'wb-sites-count', text: `${sites.length} 处` }),
      ),
      el('button', { class: 'wb-sites-close', type: 'button', text: '×', attrs: { 'aria-label': '关闭', title: '关闭 (Esc)' } }),
    );
    panel.appendChild(head);
    if (defn && defn.file) {
      panel.appendChild(el('div', { class: 'wb-sites-sub', text: `定义：${defn.file}:${defn.line}  ·  选择一处实例化位置跳转` }));
    } else {
      panel.appendChild(el('div', { class: 'wb-sites-sub', text: '选择一处实例化位置跳转' }));
    }
    const search = el('input', {
      class: 'wb-sites-search', type: 'search', placeholder: '过滤：实例路径 / 文件 / 模块…',
      attrs: { 'aria-label': '过滤实例化位置', autocomplete: 'off', spellcheck: 'false' },
    });
    panel.appendChild(search);
    const list = el('div', { class: 'wb-sites-list', attrs: { role: 'listbox', 'aria-label': '实例化位置列表' } });
    let active = 0;
    const rows = [];
    const paint = () => {
      rows.forEach((row, i) => {
        const hidden = row.dataset.match === '0';
        row.hidden = hidden;
        row.classList.toggle('is-active', i === active);
        row.setAttribute('aria-selected', i === active ? 'true' : 'false');
      });
    };
    const visibleRows = () => rows.filter((r) => r.dataset.match !== '0');
    let current = 0;
    const applyFilter = (q) => {
      const s = String(q || '').trim().toLowerCase();
      let first = -1;
      for (const row of rows) {
        const hay = (row.dataset.hay || '').toLowerCase();
        const ok = !s || hay.includes(s);
        row.dataset.match = ok ? '1' : '0';
        if (ok && first < 0) first = rows.indexOf(row);
      }
      current = first >= 0 ? first : 0;
      active = current;
      paint();
    };
    const pick = async (site) => {
      this._closeModuleSitesModal();
      await this._jumpToModuleSite(site, mod);
    };
    sites.forEach((site, i) => {
      const locTxt = `${site.file}:${site.line}`;
      const inst = site.instance || '';
      const parent = site.parent_module || '';
      const ip = site.instance_path || (parent ? `${parent}.${inst}` : inst);
      const row = el('button', {
        class: 'wb-sites-row', type: 'button', attrs: { role: 'option', 'aria-selected': 'false', title: `${locTxt}  ·  ${ip}` },
        dataset: { match: '1', hay: `${ip} ${parent} ${site.file} ${site.line_text || ''} ${inst}` },
      },
        el('span', { class: 'wb-sites-row-ico', html: icon('layers', 13), attrs: { 'aria-hidden': 'true' } }),
        el('span', { class: 'wb-sites-row-main' },
          el('span', { class: 'wb-sites-inst', text: ip || inst || `#${i + 1}` }),
          el('span', { class: 'wb-sites-loc' },
            el('code', { text: locTxt }),
            el('span', { class: 'wb-sites-parent', text: parent ? `  ·  ${parent} 内` : '' }),
          ),
          el('span', { class: 'wb-sites-line', text: (site.line_text || '').trim().slice(0, 160) }),
        ),
        el('span', { class: 'wb-sites-go', text: '跳转 →' }),
      );
      row.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); pick(site); });
      row.addEventListener('mouseenter', () => { active = i; paint(); });
      rows.push(row);
      list.appendChild(row);
    });
    if (!sites.length) list.appendChild(el('div', { class: 'wb-sites-empty', text: '没有实例化位置' }));
    panel.appendChild(list);
    const foot = el('div', { class: 'wb-sites-foot', text: '↑↓ 选择 · Enter 跳转 · Esc 关闭' });
    panel.appendChild(foot);
    overlay.appendChild(panel);
    const m = overlay;
    m._onKey = (ev) => {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); this._closeModuleSitesModal(); return; }
      const vis = visibleRows();
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        if (document.activeElement === search) {
          ev.preventDefault();
          if (!vis.length) return;
          const cur = vis.indexOf(rows[active]);
          let next = (cur + (ev.key === 'ArrowDown' ? 1 : -1) + vis.length) % vis.length;
          active = rows.indexOf(vis[next]);
          paint(); vis[next].focus(); vis[next].scrollIntoView({ block: 'nearest' });
        }
      } else if (ev.key === 'Enter' && document.activeElement === search) {
        ev.preventDefault();
        const vis2 = visibleRows();
        const row = vis2.find((r) => r.classList.contains('is-active')) || vis2[0];
        if (row) { const idx = rows.indexOf(row); pick(sites[idx]); }
      }
    };
    overlay.addEventListener('pointerdown', (ev) => { if (ev.target === overlay) this._closeModuleSitesModal(); });
    head.querySelector('.wb-sites-close').addEventListener('click', () => this._closeModuleSitesModal());
    search.addEventListener('input', () => applyFilter(search.value));
    panel.addEventListener('pointerdown', (ev) => ev.stopPropagation());
    document.body.appendChild(overlay);
    this._modSitesModal = overlay;
    document.addEventListener('keydown', m._onKey, true);
    setTimeout(() => {
      try {
        if (sites.length > 8) search.focus();
        else {
          const row = rows.find((r) => r.classList.contains('is-active')) || rows[0];
          if (row) row.focus();
        }
      } catch { /* ignore */ }
    }, 30);
  }

  /** v0.18.0: context menu for a source signal token — copy its hierarchy path(s). */
  _showTokenMenu(tok, x, y) {
    if (!tok) return;
    let signals = [];
    try { signals = this.getTokenSignals(tok) || []; } catch { signals = []; }
    if (!signals.length) return;
    const paths = signals.map((s) => s.path).filter(Boolean);
    if (!paths.length) return;
    const items = [{ header: `${tok.text}  ·  ${paths.length} 个信号层级` }];
    if (paths.length === 1) {
      items.push({
        label: `复制信号层级：${paths[0]}`, icon: 'copy', cmd: 'copy-signal-path',
        action: () => this._copySignalPaths([paths[0]]),
      });
    } else {
      items.push({
        label: `复制信号层级（全部 ${paths.length} 个）`, icon: 'copy', cmd: 'copy-signal-path',
        action: () => this._copySignalPaths(paths),
      });
      items.push({
        label: '选择信号层级…', icon: 'copy', cmd: 'copy-signal-path-one',
        children: paths.slice(0, 16).map((p) => ({ label: p, action: () => this._copySignalPaths([p]) })),
      });
    }
    showContextMenu({ x, y, items, label: '源码信号菜单' });
  }

  async _copySignalPaths(paths) {
    const text = (paths || []).join('\n');
    if (!text) return;
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch { /* fall back below */ }
    if (!ok) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand('copy');
        ta.remove();
      } catch { ok = false; }
    }
    const msg = ok ? `已复制信号层级：${text}` : `复制失败，请手动复制：${text}`;
    this.onToast(msg, ok ? 'success' : 'warn', { timeout: 1800, key: 'copy' });
  }

  async _copyTracePath(path) {
    if (!path) return;
    try {
      await navigator.clipboard.writeText(path);
      this.onToast(`已复制路径：${path}`, 'success', { timeout: 1600, key: 'copy' });
    } catch {
      this.onToast(`复制失败，请手动复制：${path}`, 'warn', { timeout: 2600, key: 'copy' });
    }
  }

  _activateOccurrence(index) {
    const tr = this._trace;
    if (!tr) return;
    const o = tr.occurrences[index];
    if (!o) return;
    this._jumpToLoc(o.file, o.line, o.col, o.end_col);
  }

  /** Close the trace modal and reveal a source location (may switch tabs). */
  async _jumpToLoc(file, line, col, endCol, opts = {}) {
    const path = this.instancePath || undefined;
    this.closeTraceModal({ restoreFocus: false });
    if (!file) return false;
    const ok = await this.reveal({
      file, line: Number(line) || 1,
      col: col == null || Number.isNaN(Number(col)) ? null : Number(col),
      endCol: endCol == null || Number.isNaN(Number(endCol)) ? null : Number(endCol),
      path,
      // v0.31.0: the position we came FROM is the clicked token line (not the
      // last highlighted line) → 「← 返回」 goes right back to it.
      histFrom: opts.histFrom || null,
      // v0.32.0: dynamic refinement of the static first hop → replace, don't push.
      replaceHist: !!opts.replaceHist,
    });
    if (!ok) {
      this.onToast(`源码文件 ${file} 不在本次运行的源文件列表中`, 'warn', { timeout: 2800, key: 'src-jump' });
    }
    return ok;
  }

  /** v0.6: render tabs only for files the user has opened (no auto-tabs). */
  renderTabs() {
    clear(this.tabsEl);
    for (const path of this.openFiles) {
      const f = this.files.find((x) => x.path === path);
      if (!f) continue;
      const active = f.path === this.activeFile;
      const btn = el('div', {
        class: `source-tab${active ? ' is-active' : ''}`, role: 'tab',
        'aria-selected': active ? 'true' : 'false', title: f.path,
        dataset: { file: f.path }, tabindex: active ? '0' : '-1',
      },
        el('span', { class: 'tab-ico', html: icon('file', 13) }),
        el('span', { class: 'tab-name', text: f.title || basename(f.path) }),
        el('span', { class: 'tab-lang', text: (f.language || '').toLowerCase().includes('system') ? 'SV' : 'V' }),
        el('button', {
          class: 'source-tab-close', type: 'button', title: `关闭 ${f.path}`,
          'aria-label': `关闭 ${f.path}`, html: icon('close', 10),
        }),
      );
      this.tabsEl.appendChild(btn);
    }
    this._updateCount();
  }

  _updateCount() {
    if (!this.countEl) return;
    if (!this.files.length) {
      this.countEl.textContent = '';
      this.countEl.title = '源文件数';
      return;
    }
    this.countEl.textContent = `${this.openFiles.length} / ${this.files.length}`;
    this.countEl.title = `已打开 / 可用源文件数（共 ${this.files.length} 个；默认不自动打开，双击层级实例 / 点击波形行 / 源文件 ▾ 按需打开）`;
  }

  /** v0.6: source-context chip in the panel header ("来源实例 <path>").
   *  v0.33: the chip was removed from the DOM (#src-context is null) — this is
   *  a harmless no-op now; `instancePath` is still maintained for drag
   *  inference and history. */
  _updateContext() {
    if (!this.ctxEl) return;
    const ctx = this.instancePath;
    if (ctx) {
      this.ctxEl.hidden = false;
      this.ctxEl.textContent = `来源实例 ${ctx}`;
      this.ctxEl.dataset.path = ctx;
      this.ctxEl.title = '从层级或波形行打开源码时记住的实例；拖拽同名信号时优先取该实例的信号；可在左侧层级点选其它实例切换';
    } else {
      this.ctxEl.hidden = true;
      this.ctxEl.textContent = '';
      delete this.ctxEl.dataset.path;
      this.ctxEl.title = '';
    }
  }

  _clearMeta() {
    if (this.metaEl) clear(this.metaEl);
    if (this.pathEl) {
      this.pathEl.textContent = '';
      this.pathEl.title = '';
      this.pathEl.hidden = true;
      this.pathEl.classList.remove('is-error', 'is-warn');
    }
  }

  /** v0.6: empty state shown until the user opens a source file. */
  _renderEmpty() {
    if (this.codeView) this.codeView.hidden = false;
    clear(this.codeView);
    this.codeView.appendChild(el('div', { class: 'code-empty', id: 'code-empty' },
      el('div', { class: 'code-empty-ico', html: icon('file', 30), attrs: { 'aria-hidden': 'true' } }),
      el('div', { class: 'code-empty-title', text: '尚未打开源码文件' }),
      el('div', {
        class: 'code-empty-sub',
        text: '在左侧『层级』中双击实例或点击模块徽标，即可打开对应模块的源码；点击波形行可跳转到信号声明。',
      }),
      el('div', { class: 'code-empty-tip', text: '也可以点击上方「源文件 ▾」手动打开任意文件（package / interface 等没有实例层级的文件）。' }),
      el('button', { class: 'btn btn-soft btn-sm code-empty-btn', id: 'btn-source-empty-open', type: 'button', text: '打开源文件 ▾' }),
    ));
    this._reapplyFind({ scroll: false });
  }

  /* ========================================================================
   * v0.33 — in-file string search (current source file only)
   *
   * `#btn-source-find` / Ctrl+F opens `#source-find`; the query is matched
   * against the text of the rendered `.code-line .lc` rows of the ACTIVE file
   * only.  Every hit is wrapped in `<mark class="src-hit">` by splitting the
   * existing text nodes (never innerHTML), so token spans keep their identity,
   * expando (`_token`) and event/drag bindings.  The current hit additionally
   * gets `.is-current`; stepping only toggles that class (no re-render).
   * ====================================================================== */

  _bindFind() {
    const bar = this.findBar;
    if (!bar) return;
    if (this.findBtn) {
      this.findBtn.addEventListener('click', () => this.openFind({ select: true }));
    }
    if (this.findClose) this.findClose.addEventListener('click', () => this.closeFind());
    if (this.findPrev) this.findPrev.addEventListener('click', () => this.findStep(-1));
    if (this.findNext) this.findNext.addEventListener('click', () => this.findStep(1));
    if (this.findCase) {
      this.findCase.addEventListener('click', () => {
        this.findCaseSensitive = !this.findCaseSensitive;
        this.findCase.setAttribute('aria-pressed', this.findCaseSensitive ? 'true' : 'false');
        this.findCase.classList.toggle('is-on', this.findCaseSensitive);
        this.findIndex = 0;
        this._runFind({ reset: true, scroll: true });
      });
    }
    if (this.findInput) {
      this.findInput.addEventListener('input', () => this._scheduleFind());
      this.findInput.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') {
          ev.preventDefault();
          ev.stopPropagation();
          this._flushFind();
          this.findStep(ev.shiftKey ? -1 : 1);
        } else if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          this.closeFind();
        }
      });
    }
    // v0.34.0: Alt+↓ / Alt+↑ jump between the writes of the static always block.
    document.addEventListener('keydown', (ev) => {
      if (!ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
      if (!this._staticWrites || !this._staticWrites.length) return;
      if (this.editing) return;
      const t = ev.target;
      const editable = !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable === true);
      if (editable) return;
      ev.preventDefault();
      ev.stopPropagation();
      this.gotoStaticWrite(ev.key === 'ArrowDown' ? 1 : -1);
    }, true);
    // Ctrl+F / ⌘F: open + focus the find box.  Never steal it from the edit
    // textarea (browser find stays available there) nor from another field.
    document.addEventListener('keydown', (ev) => {
      if (ev.defaultPrevented) return;
      if (!(ev.ctrlKey || ev.metaKey) || ev.altKey) return;
      if (ev.key !== 'f' && ev.key !== 'F') return;
      if (this.editing) return;
      const t = ev.target;
      const editable = !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA'
        || t.tagName === 'SELECT' || t.isContentEditable === true);
      if (editable && t !== this.findInput) return;
      ev.preventDefault();
      ev.stopPropagation();
      this.openFind({ select: true });
    }, true);
    // Esc anywhere inside the source panel (tabs / code view / find buttons)
    // closes the bar; the find input handles its own Esc above.
    this.root.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Escape' || !this.findOpen || ev.defaultPrevented) return;
      if (this.editing) return;
      ev.preventDefault();
      ev.stopPropagation();
      this.closeFind();
    });
  }

  /** Open (and focus) the in-file search bar.  Idempotent. */
  openFind({ focus = true, select = false } = {}) {
    if (!this.findBar) return false;
    const wasOpen = this.findOpen;
    this.findOpen = true;
    this.findBar.hidden = false;
    if (this.root) this.root.classList.add('is-finding');
    if (this.findBtn) {
      this.findBtn.classList.add('is-on');
      this.findBtn.setAttribute('aria-expanded', 'true');
    }
    if (focus && this.findInput) {
      try { this.findInput.focus({ preventScroll: true }); } catch { /* ignore */ }
      if (select && this.findInput.value) {
        try { this.findInput.select(); } catch { /* ignore */ }
      }
    }
    if (!wasOpen) this._runFind({ reset: true, scroll: true });
    return true;
  }

  /** Close the bar and drop every highlight / the query (source is untouched). */
  closeFind({ restoreFocus = true } = {}) {
    this._cancelFindTimer();
    this._findDirty = false;
    const wasOpen = this.findOpen;
    this.findOpen = false;
    this.findQuery = '';
    if (this.findInput) this.findInput.value = '';
    this._clearFindMarks();
    this.findMatches = [];
    this.findIndex = -1;
    this._setFindCount(0, 0);
    if (this.findBar) this.findBar.hidden = true;
    if (this.root) this.root.classList.remove('is-finding');
    if (this.findBtn) {
      this.findBtn.classList.remove('is-on');
      this.findBtn.setAttribute('aria-expanded', 'false');
    }
    if (restoreFocus && wasOpen) {
      const ae = document.activeElement;
      if (ae === document.body || (this.findBar && this.findBar.contains(ae))) {
        try { (this.findBtn || this.codeView).focus({ preventScroll: true }); } catch { /* ignore */ }
      }
    }
    return true;
  }

  _cancelFindTimer() {
    if (this._findTimer) {
      clearTimeout(this._findTimer);
      this._findTimer = 0;
    }
  }

  /** Input handler: search after a short debounce; an emptied box clears at once. */
  _scheduleFind() {
    this._cancelFindTimer();
    this._findDirty = true;
    const q = this.findInput ? String(this.findInput.value || '') : '';
    if (!q) { this._runFind({ reset: true, scroll: false }); return; }
    this._findTimer = setTimeout(() => {
      this._findTimer = 0;
      this._runFind({ reset: true, scroll: true });
    }, 100);
  }

  /** Run a pending debounced search before acting on Enter / next / prev. */
  _flushFind() {
    if (this._findTimer) {
      clearTimeout(this._findTimer);
      this._findTimer = 0;
    }
    if (this._findDirty) this._runFind({ reset: true, scroll: true });
  }

  _setFindCount(cur, total) {
    const elc = this.findCount;
    if (!elc) return;
    // No active file (empty state): keep the counter hidden rather than
    // claiming 无结果 for a file that is not even open.
    const q = this.activeFile ? (this.findQuery || (this.findInput && this.findInput.value) || '') : '';
    if (!total) {
      if (q) {
        elc.textContent = '无结果';
        elc.hidden = false;
        elc.classList.add('is-empty');
        elc.title = `当前文件内没有匹配「${q}」`;
      } else {
        elc.textContent = '';
        elc.hidden = true;
        elc.classList.remove('is-empty');
        elc.removeAttribute('title');
      }
    } else {
      elc.textContent = `${cur} / ${total}`;
      elc.hidden = false;
      elc.classList.remove('is-empty');
      elc.title = `当前第 ${cur} 个，共 ${total} 个匹配`;
    }
    if (this.findPrev) this.findPrev.disabled = !total;
    if (this.findNext) this.findNext.disabled = !total;
  }

  /**
   * Search the ACTIVE file's rendered lines and (re)wrap every hit.
   * @param {{reset?:boolean, scroll?:boolean}} opts
   */
  _runFind({ reset = true, scroll = true } = {}) {
    this._cancelFindTimer();
    this._findDirty = false;
    if (!this.findOpen) return;
    const query = this.findInput ? String(this.findInput.value || '') : '';
    this.findQuery = query;
    this._clearFindMarks();
    this.findMatches = [];
    this.findIndex = -1;
    if (!query) {
      this._setFindCount(0, 0);
      return;
    }
    let re = null;
    try {
      re = new RegExp(escapeRegExp(query), this.findCaseSensitive ? 'g' : 'gi');
    } catch { re = null; }
    const lines = this.codeView ? this.codeView.querySelectorAll('.code-line') : [];
    if (re) {
      for (const lineEl of lines) {
        const lc = lineEl.querySelector('.lc');
        if (!lc) continue;
        const text = lc.textContent || '';
        re.lastIndex = 0;
        let m;
        while ((m = re.exec(text)) !== null) {
          if (!m[0].length) { re.lastIndex++; continue; }
          this.findMatches.push({
            lineEl, lc, line: Number(lineEl.dataset.line) || 0,
            start: m.index, end: m.index + m[0].length,
          });
          if (m.index === re.lastIndex) re.lastIndex++;
        }
      }
    }
    if (!this.findMatches.length) {
      this._setFindCount(0, 0);
      return;
    }
    let idx = reset ? 0 : this.findIndex;
    if (!(idx >= 0 && idx < this.findMatches.length)) idx = 0;
    this.findIndex = idx;
    this._wrapFindMarks();
    this._applyFindCurrent({ scroll });
  }

  /** Re-run the current query after the active file was (re)rendered. */
  _reapplyFind({ scroll = false } = {}) {
    if (!this.findOpen || !this.findBar || this.findBar.hidden) return;
    if (this.findInput) this.findQuery = String(this.findInput.value || '');
    this._runFind({ reset: true, scroll });
  }

  /** Remove every `<mark class="src-hit">`, restoring the original text nodes. */
  _clearFindMarks() {
    if (!this.codeView) return;
    const marks = Array.from(this.codeView.querySelectorAll('mark.src-hit'));
    const parents = new Set();
    for (const m of marks) {
      const parent = m.parentNode;
      if (!parent) continue;
      parents.add(parent);
      parent.replaceChild(document.createTextNode(m.textContent || ''), m);
    }
    for (const p of parents) {
      try { p.normalize(); } catch { /* ignore */ }
    }
  }

  /** Wrap all matches: for each line, split its text nodes at the hit offsets. */
  _wrapFindMarks() {
    if (!this.codeView) return;
    const byLine = new Map();
    for (let i = 0; i < this.findMatches.length; i++) {
      const m = this.findMatches[i];
      m.index = i;
      if (!byLine.has(m.lineEl)) byLine.set(m.lineEl, []);
      byLine.get(m.lineEl).push(m);
    }
    for (const [lineEl, ranges] of byLine) {
      const lc = lineEl.querySelector('.lc');
      if (lc) this._wrapLineMatches(lc, ranges);
    }
  }

  /**
   * Wrap [start,end) ranges (sorted, non-overlapping, line-relative offsets)
   * inside one `.lc`.  Walks its text nodes — including those inside token
   * spans — and replaces each affected text node with a fragment that keeps
   * the original characters and injects `<mark class="src-hit">` for the hit
   * parts.  A hit may span several text nodes / token spans; the mark is then
   * emitted as several adjacent marks (same data-hit-index).
   */
  _wrapLineMatches(lc, ranges) {
    const walker = document.createTreeWalker(lc, NodeFilter.SHOW_TEXT);
    const nodes = [];
    for (let n = walker.nextNode(); n; n = walker.nextNode()) nodes.push(n);
    let off = 0;
    let ri = 0;
    for (const node of nodes) {
      const text = node.nodeValue || '';
      const nodeStart = off;
      const nodeEnd = off + text.length;
      off = nodeEnd;
      if (!text.length) continue;
      while (ri < ranges.length && ranges[ri].end <= nodeStart) ri++;
      let k = ri;
      let cursor = 0;
      let frag = null;
      while (k < ranges.length && ranges[k].start < nodeEnd) {
        const r = ranges[k];
        const s = Math.max(r.start, nodeStart) - nodeStart;
        const e = Math.min(r.end, nodeEnd) - nodeStart;
        if (e <= cursor) {
          if (r.end <= nodeEnd) k++;
          else break;
          continue;
        }
        if (!frag) frag = document.createDocumentFragment();
        if (s > cursor) frag.appendChild(document.createTextNode(text.slice(cursor, s)));
        const mark = document.createElement('mark');
        mark.className = 'src-hit' + (r.index === this.findIndex ? ' is-current' : '');
        mark.dataset.hitIndex = String(r.index);
        mark.textContent = text.slice(Math.max(s, cursor), e);
        frag.appendChild(mark);
        cursor = e;
        if (r.end <= nodeEnd) k++;
        else break;
      }
      if (!frag) continue;
      if (cursor < text.length) frag.appendChild(document.createTextNode(text.slice(cursor)));
      if (node.parentNode) node.parentNode.replaceChild(frag, node);
    }
  }

  /** Toggle `.is-current` on the marks (no re-render) and optionally scroll. */
  _applyFindCurrent({ scroll = false } = {}) {
    const total = this.findMatches.length;
    if (!total) {
      this.findIndex = -1;
      this._setFindCount(0, 0);
      return;
    }
    let i = this.findIndex;
    if (!(i >= 0 && i < total)) i = 0;
    this.findIndex = i;
    const marks = this.codeView ? this.codeView.querySelectorAll('mark.src-hit') : [];
    let current = null;
    for (const m of marks) {
      const on = Number(m.dataset.hitIndex) === i;
      m.classList.toggle('is-current', on);
      if (on) current = m;
    }
    this._setFindCount(i + 1, total);
    if (scroll && current) {
      try { current.scrollIntoView({ block: 'center' }); } catch { /* ignore */ }
    }
  }

  /** Move to the next (+1) / previous (-1) hit, wrapping at both ends. */
  findStep(dir) {
    if (!this.findOpen) return false;
    this._flushFind();
    const total = this.findMatches.length;
    if (!total) return false;
    const cur = this.findIndex >= 0 && this.findIndex < total ? this.findIndex : 0;
    const next = (cur + (dir < 0 ? -1 : 1) + total) % total;
    this.findIndex = next;
    this._applyFindCurrent({ scroll: true });
    return true;
  }

  /** v0.6: manual file picker (源文件 ▾) — lists every available source file. */
  openFileMenu(anchor) {
    if (!this.files.length) return;
    const r = anchor && anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : null;
    const x = r ? r.left : window.innerWidth / 2;
    const y = r ? r.bottom + 4 : 100;
    const items = this.files.map((f) => ({
      label: `${basename(f.path)}${f.path ? '  ' + f.path : ''}`,
      checked: f.path === this.activeFile,
      icon: 'file',
      cmd: `src-file-${f.path}`,
      action: () => { this.showFile(f.path, { user: true }); },
    }));
    showContextMenu({ x, y, items, label: '打开任意源文件' });
  }

  setActiveTab() {
    for (const btn of this.tabsEl.querySelectorAll('.source-tab')) {
      const on = btn.dataset.file === this.activeFile;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-selected', on ? 'true' : 'false');
      btn.tabIndex = on ? 0 : -1;
    }
  }

  /** Load (and cache) code + source index for a file. Never throws. */
  async loadFile(file, { force = false } = {}) {
    const cached = this.cache.get(file);
    if (cached && !force && (cached.loading || cached.loaded)) {
      return cached.promise ? cached.promise : cached;
    }
    const entry = { loading: true, loaded: false, text: '', lines: [], tokens: [], moduleRefs: [], moduleDecls: [], language: '', error: null };
    this.cache.set(file, entry);
    entry.promise = (async () => {
      const [codeRes, idxRes] = await Promise.allSettled([
        this.api.getCode(file),
        this.api.getSourceIndex(file),
      ]);
      entry.loading = false;
      entry.loaded = true;
      if (codeRes.status === 'fulfilled') {
        const data = codeRes.value || {};
        entry.text = typeof data.text === 'string' ? data.text : '';
        entry.lines = entry.text.split('\n');
        entry.language = data.language || this.langByFile.get(file) || 'verilog';
      } else {
        entry.error = codeRes.reason || new Error('无法加载源码');
      }
      if (idxRes.status === 'fulfilled') {
        const data = idxRes.value || {};
        entry.tokens = Array.isArray(data.tokens) ? data.tokens.filter((t) => t && Number.isFinite(t.line)) : [];
        // v0.24.0: module-type names at instantiation sites (jump-to-definition)
        entry.moduleRefs = Array.isArray(data.module_refs) ? data.module_refs.filter((r) => r && Number.isFinite(r.line)) : [];
        // v0.29.0: module declaration names (`module counter`) → .moddef spans
        entry.moduleDecls = Array.isArray(data.module_decls) ? data.module_decls.filter((r) => r && Number.isFinite(r.line)) : [];
        if (!entry.language && data.language) entry.language = data.language;
      } else {
        entry.tokens = [];
        entry.moduleRefs = [];
        entry.moduleDecls = [];
        entry.indexError = idxRes.reason || new Error('source index unavailable');
      }
      return entry;
    })();
    return entry.promise;
  }

  /** Switch to a file and render it. */
  async showFile(file, { user = false, noHist = false } = {}) {
    file = this.resolveFile(file);
    if (!file) return false;
    // v0.7: switching to another file discards an in-progress edit (silently).
    if (this.editing) this.cancelEdit({ silent: true });
    // v0.31.0: switching tabs is a navigation too → remember where we came from.
    if (!noHist && this.active && this.active.file && !this.samePath(this.active.file, file)) {
      this._histNavigate({
        file, line: 1, col: null, endCol: null,
        path: this.instanceByFile.get(file) || null,
      }, {
        file: this.active.file, line: this.active.line,
        col: this.active.col == null ? null : this.active.col,
        endCol: this.active.endCol == null ? null : this.active.endCol,
        path: this.instancePath || null,
      });
    }
    // v0.6: opening on demand appends a tab (only opened files are tabbed).
    if (!this.openFiles.includes(file)) {
      this.openFiles.push(file);
      this.renderTabs();
    }
    const changed = this.activeFile !== file;
    this.activeFile = file;
    this.instancePath = this.instanceByFile.get(file) || null;
    this._updateContext();
    this.setActiveTab();
    this._updateEditButtons();
    const seq = ++this._loadSeq;
    // show a lightweight loading state only when nothing is cached yet
    if (!this.cache.has(file)) {
      this.codeView.hidden = false;
      clear(this.codeView);
      this.codeView.appendChild(el('div', { class: 'code-loading' },
        el('span', { class: 'spinner' }),
        el('span', { text: `正在加载 ${basename(file)} …` }),
      ));
    }
    const entry = await this.loadFile(file);
    if (seq !== this._loadSeq || this.activeFile !== file) return true;
    this.renderEntry(file, entry);
    // v0.33: with the find bar open, re-run the same query on the newly shown
    // file and bring its first hit into view.
    if (this.findOpen) this._applyFindCurrent({ scroll: true });
    this._updateEditButtons();
    if (user) this.onFileChange(file);
    return true;
  }

  /** v0.6: close one tab; if it was active, switch to a neighbour or the empty state. */
  closeFile(file) {
    const idx = this.openFiles.indexOf(file);
    if (idx < 0) return false;
    // v0.7: closing the file being edited discards the unsaved edit.
    if (this.editing && (this._editFile === file || this.activeFile === file)) this.cancelEdit({ silent: true });
    this.openFiles.splice(idx, 1);
    if (this.activeFile !== file) {
      this.renderTabs();
      this._updateEditButtons();
      return true;
    }
    this.activeFile = null;
    this.active = null;
    this._loadSeq++;
    const next = this.openFiles[idx] || this.openFiles[idx - 1] || null;
    if (next) {
      this.renderTabs();
      this.showFile(next, { user: true });
      return true;
    }
    this.instancePath = null;
    this._updateContext();
    this.renderTabs();
    this._clearMeta();
    if (this.codeView) this.codeView.hidden = false;
    this._renderEmpty();
    this._updateEditButtons();
    return true;
  }

  /** v0.6: close every tab and return to the empty state (cache is kept). */
  closeAllFiles() {
    if (this.editing) this.cancelEdit({ silent: true });
    this.openFiles = [];
    this.activeFile = null;
    this.active = null;
    this.instancePath = null;
    this._loadSeq++;
    this._updateContext();
    this.renderTabs();
    this._clearMeta();
    if (this.codeView) this.codeView.hidden = false;
    this._renderEmpty();
    this._updateEditButtons();
    return true;
  }

  renderEntry(file, entry) {
    if (!this.editing) this.codeView.hidden = false;
    clear(this.codeView);
    if (entry.error) {
      this.codeView.appendChild(el('div', { class: 'code-error' },
        el('div', { class: 'code-error-ico', html: icon('warn', 22) }),
        el('div', { class: 'code-error-title', text: '无法加载源码' }),
        el('div', { class: 'code-error-msg', text: String(entry.error.message || entry.error) }),
        el('button', { class: 'btn btn-soft', type: 'button', text: '重试', on: { click: () => this.reload() } }),
      ));
      this.updateMeta(file, entry);
      this._updateEditButtons();
      // v0.33: keep the find bar consistent (no .code-line → 无结果).
      this._reapplyFind({ scroll: false });
      return;
    }
    const frag = document.createDocumentFragment();
    const state = { blockComment: false };
    const tokensByLine = new Map();
    for (const t of entry.tokens) {
      if (!tokensByLine.has(t.line)) tokensByLine.set(t.line, []);
      tokensByLine.get(t.line).push(t);
    }
    for (const arr of tokensByLine.values()) arr.sort((a, b) => a.col - b.col);
    // v0.24.0: module-type names at instantiation sites → .modref spans (jump to definition)
    const refsByLine = new Map();
    for (const r of (entry.moduleRefs || [])) {
      if (!r || !Number.isFinite(r.line)) continue;
      if (!refsByLine.has(r.line)) refsByLine.set(r.line, []);
      refsByLine.get(r.line).push(r);
    }
    for (const arr of refsByLine.values()) arr.sort((a, b) => a.col - b.col);
    // v0.29.0: module declaration names (`module counter`) → .moddef spans
    const declsByLine = new Map();
    for (const d of (entry.moduleDecls || [])) {
      if (!d || !Number.isFinite(d.line)) continue;
      if (!declsByLine.has(d.line)) declsByLine.set(d.line, []);
      declsByLine.get(d.line).push(d);
    }
    for (const arr of declsByLine.values()) arr.sort((a, b) => a.col - b.col);
    const lines = entry.lines.length ? entry.lines : [''];
    for (let ln = 1; ln <= lines.length; ln++) {
      const text = lines[ln - 1];
      const ranges = highlightRanges(text, state);
      const lineEl = el('div', { class: 'code-line', dataset: { line: String(ln) }, attrs: { role: 'presentation' } });
      lineEl.appendChild(el('span', { class: 'ln', text: String(ln), attrs: { 'aria-hidden': 'true' } }));
      const lc = el('span', { class: 'lc' });
      const tokens = (tokensByLine.get(ln) || []).filter((t) => t.col >= 0 && t.end_col <= text.length && t.end_col > t.col);
      // module-type refs that do not collide with a signal/port token on this line
      const lineRefs = (refsByLine.get(ln) || [])
        .filter((r) => r.col >= 0 && r.end_col <= text.length && r.end_col > r.col)
        .filter((r) => !tokens.some((t) => r.col < t.end_col && t.col < r.end_col));
      const lineDecls = (declsByLine.get(ln) || [])
        .filter((r) => r.col >= 0 && r.end_col <= text.length && r.end_col > r.col)
        .filter((r) => !tokens.some((t) => r.col < t.end_col && t.col < r.end_col))
        .filter((r) => !lineRefs.some((x) => r.col < x.end_col && x.col < r.end_col));
      const items = tokens.map((t) => ({ tok: t, ref: null, decl: null }))
        .concat(lineRefs.map((r) => ({ tok: null, ref: r, decl: null })))
        .concat(lineDecls.map((r) => ({ tok: null, ref: null, decl: r })))
        .sort((a, b) => ((a.tok || a.ref || a.decl).col) - ((b.tok || b.ref || b.decl).col));

      const emitPlain = (a, b) => {
        let p = a;
        for (const r of ranges) {
          if (r.end <= p) continue;
          if (r.start >= b) break;
          const rs = Math.max(r.start, p);
          const re = Math.min(r.end, b);
          if (rs > p) lc.appendChild(document.createTextNode(text.slice(p, rs)));
          if (re > rs) lc.appendChild(el('span', { class: r.cls, text: text.slice(rs, re) }));
          p = re;
        }
        if (p < b) lc.appendChild(document.createTextNode(text.slice(p, b)));
      };

      let pos = 0;
      for (const item of items) {
        const tok = item.tok;
        const ref = item.ref;
        const mdecl = item.decl;
        if (mdecl) {
          // v0.29.0: the module declaration name (`module counter`) — double-click
          // (or Enter) jumps to its instantiation location(s), not to itself.
          if (mdecl.col < pos) continue;
          if (mdecl.col > pos) emitPlain(pos, mdecl.col);
          const ddef = mdecl.def || {};
          const dloc = ddef.file ? `${ddef.file}:${ddef.line}` : (mdecl.file ? `${mdecl.file}:${mdecl.line}` : '');
          const dspan = el('span', {
            class: 'moddef',
            dataset: { text: mdecl.text, module: mdecl.module || mdecl.text || '', line: String(ln), col: String(mdecl.col) },
            attrs: {
              tabindex: '0', role: 'link',
              'aria-label': `模块 ${mdecl.text} 的定义；双击跳转到实例化位置`,
              title: dloc
                ? `双击跳转到模块 ${mdecl.text} 的实例化位置（定义 ${dloc}）`
                : `双击跳转到模块 ${mdecl.text} 的实例化位置`,
            },
          });
          dspan._moddef = { text: mdecl.text, module: mdecl.module || mdecl.text, def: ddef, line: ln, col: mdecl.col };
          dspan.textContent = text.slice(mdecl.col, mdecl.end_col);
          lc.appendChild(dspan);
          pos = mdecl.end_col;
          continue;
        }
        if (ref) {
          // v0.29.0: module-type name at an instantiation site — double-click
          // (or Enter) jumps to the module's instantiation location(s) (single →
          // straight there, several → pick from a list).  Single click stays inert.
          if (ref.col < pos) continue;
          if (ref.col > pos) emitPlain(pos, ref.col);
          const def = ref.def || {};
          const locTxt = def.file ? `${def.file}:${def.line}` : '';
          const mspan = el('span', {
            class: 'modref',
            dataset: { text: ref.text, module: ref.module || ref.text, instance: ref.instance || '', line: String(ln), col: String(ref.col) },
            attrs: {
              tabindex: '0', role: 'link',
              'aria-label': `模块 ${ref.text} 的实例化${ref.instance ? '（实例 ' + ref.instance + '）' : ''}；双击跳转到实例化位置（定义${locTxt ? ' ' + locTxt : '未知'}）`,
              title: locTxt
                ? `双击跳转到模块 ${ref.text} 的实例化位置 · 模块 ${ref.text}（定义 ${locTxt}）`
                : `双击跳转到模块 ${ref.text} 的实例化位置（未找到定义位置）`,
            },
          });
          mspan._modref = ref;
          mspan.textContent = text.slice(ref.col, ref.end_col);
          lc.appendChild(mspan);
          pos = ref.end_col;
          continue;
        }
        if (tok.col < pos) continue; // defensive: ignore overlapping tokens
        if (tok.col > pos) emitPlain(pos, tok.col);
        const addable = tok.kind === 'signal' || tok.kind === 'port';
        const span = el('span', {
          class: `tok tok-${tok.kind || 'signal'}`,
          dataset: {
            text: tok.text || text.slice(tok.col, tok.end_col),
            kind: tok.kind || 'signal',
            line: String(ln), col: String(tok.col),
            ntargets: String((tok.targets || []).length),
          },
          attrs: {
            draggable: addable ? 'true' : 'false',
            tabindex: '0', role: 'button',
            'aria-label': `${tok.text}（${tok.kind || 'signal'}，${(tok.targets || []).length} 个波形目标；双击追踪赋值来源）`,
            // v0.29.0: signal/port tokens have NO static tooltip — app.js sets
            // the title on hover to "signal = value @ cursor A" only when a
            // waveform is loaded; without a waveform nothing is shown.
            title: addable
              ? undefined
              : `双击追踪赋值来源 · ${tok.kind === 'param' ? '参数' : '实例'}：${tok.text}（不参与波形联动）`,
          },
        });
        if (addable) span.removeAttribute('title');
        span._token = tok;
        emitInto(span, ranges, text, tok.col, tok.end_col);
        lc.appendChild(span);
        pos = tok.end_col;
      }
      if (pos < text.length) emitPlain(pos, text.length);
      lineEl.appendChild(lc);
      frag.appendChild(lineEl);
    }
    this.codeView.appendChild(frag);
    this.updateMeta(file, entry);
    this.updateTokenAdded();
    this._applyActiveLine(false);
    // v0.33: re-apply the in-file search highlights after a (re)render — a
    // file switch, reload, or save all end up here.
    this._reapplyFind({ scroll: false });
    this._updateEditButtons();
  }

  /**
   * v0.35.0: the current file path now lives in the source panel title row
   * (`#source-path`); the old #source-meta row and its 「N 个可联动 token」
   * counter were removed (user request).  Only the path + a compact error /
   * index-degraded hint stay — no token counts.
   */
  updateMeta(file, entry = {}) {
    const pe = this.pathEl;
    if (!pe) return;
    pe.hidden = false;
    pe.textContent = file || '';
    pe.title = file || '';
    pe.classList.remove('is-error', 'is-warn');
    if (entry.error) {
      pe.classList.add('is-error');
      pe.title = `${file} — 加载失败`;
    } else if (entry.indexError) {
      pe.classList.add('is-warn');
      pe.title = `${file} — 索引降级：仅语法高亮`;
    }
  }

  async reload() {
    if (!this.activeFile) return;
    await this.loadFile(this.activeFile, { force: true });
    const entry = this.cache.get(this.activeFile);
    if (entry) this.renderEntry(this.activeFile, entry);
  }

  /** ids: Set of signal ids currently present in the waveform. */
  setAddedIds(ids) {
    this.addedIds = ids instanceof Set ? ids : new Set(ids || []);
    this.updateTokenAdded();
    this._refreshTraceAdded();
  }

  updateTokenAdded() {
    for (const span of this.codeView.querySelectorAll('.tok')) {
      const tok = span._token;
      if (!tok) continue;
      const hit = Array.isArray(tok.targets) && tok.targets.some((id) => this.addedIds.has(id));
      span.classList.toggle('is-added', !!hit);
    }
  }

  /* ------------------------------------------------------------------------
   * v0.31.0 — source navigation history (← 返回 / → 前进)
   *
   * VS Code-style "entries + cursor" array, completely independent of the
   * browser history and of tab order.  Every jump that changes the visible
   * position (signal trace, candidate card, module site, hierarchy instance,
   * waveform row, tab switch) records the position we came FROM and the
   * position we went TO; 「←」/「→」 walk that list via reveal() without
   * recording again.  Entries carry the instance context (path) so the
   * "来源实例" chip is restored too.
   * ---------------------------------------------------------------------- */
  _histKey(e) {
    return [(e.file || '').replace(/\\/g, '/'), Number(e.line) || 0, e.col == null ? '' : Number(e.col), e.path || ''].join('|');
  }

  _histCur() {
    return (this.hist && this.hist.entries[this.hist.cursor]) || null;
  }

  _histPush(e) {
    if (!this.hist || !e || !e.file) return;
    const key = this._histKey(e);
    const cur = this._histCur();
    if (cur && this._histKey(cur) === key) return;
    this.hist.entries = this.hist.entries.slice(0, this.hist.cursor + 1);
    this.hist.entries.push(e);
    if (this.hist.entries.length > this.hist.max) {
      this.hist.entries.shift();
    }
    this.hist.cursor = this.hist.entries.length - 1;
    this._updateHistButtons();
  }

  /** Record a navigation: optional explicit `from` (e.g. the clicked token), then `to`. */
  _histNavigate(to, from) {
    if (!this.hist || !to || !to.file) return;
    let cur = this._histCur();
    let src = from || null;
    if (!src && this.active && this.active.file) {
      src = {
        file: this.active.file, line: this.active.line,
        col: this.active.col == null ? null : this.active.col,
        endCol: this.active.endCol == null ? null : this.active.endCol,
        path: this.instancePath || null,
      };
    }
    if (src && src.file) {
      // make the "from" a history entry when it is not the current one (first
      // jump right after boot, or the clicked token line differs from where we
      // currently are).  v0.32.0: always PUSH it — replacing the current entry
      // lost the previous location when the user double-clicked a token on
      // another line (… → 45 → token 16 → 42 used to become [16, 16, 42]).
      const sk = this._histKey(src);
      if (!cur || this._histKey(cur) !== sk) {
        this.hist.entries = this.hist.entries.slice(0, this.hist.cursor + 1);
        this.hist.entries.push(src);
        if (this.hist.entries.length > this.hist.max) this.hist.entries.shift();
        this.hist.cursor = this.hist.entries.length - 1;
      }
    }
    this._histPush(to);
    this._updateHistButtons();
  }

  async histGo(delta) {
    if (!this.hist) return false;
    const next = this.hist.cursor + delta;
    if (next < 0 || next >= this.hist.entries.length) return false;
    const e = this.hist.entries[next];
    this.hist.cursor = next;
    this._updateHistButtons();
    if (this.editing) this.cancelEdit({ silent: true });
    const ok = await this.reveal({
      file: e.file, line: e.line, col: e.col == null ? null : e.col,
      endCol: e.endCol == null ? null : e.endCol, path: e.path || undefined, noHist: true,
    });
    if (!ok) this.onToast?.(`无法返回到 ${e.file}:${e.line}（文件不在本次运行中）`, 'warn', { timeout: 2400, key: 'src-hist' });
    return ok;
  }

  histBack() { return this.histGo(-1); }
  histForward() { return this.histGo(1); }

  /** v0.32.0: replace the current history entry (the static first-hop anchor)
   *  with the refined dynamic target — so the back arrow still returns to the
   *  clicked token instead of stacking [token, static, dynamic]. */
  _histReplace(e) {
    if (!this.hist || !e || !e.file) return;
    if (this.hist.cursor < 0) { this._histPush(e); return; }
    this.hist.entries[this.hist.cursor] = e;
    this._updateHistButtons();
  }

  /** v0.34.0: abort the in-flight trace request (a newer trace superseded it). */
  _abortTraceFetch() {
    const ac = this._traceAbort;
    this._traceAbort = null;
    if (ac) { try { ac.abort(); } catch { /* ignore */ } }
  }

  /** v0.34.0: set (or clear, when `writes` is null) the static always-block writes. */
  _setStaticWrites(writes) {
    this._clearStaticWrites();
    if (!Array.isArray(writes) || !writes.length) return;
    this._staticWrites = writes.map((w) => ({ line: Number(w.line) || 0, col: Number(w.col) || 0, end_col: Number(w.end_col) || 0 }));
    this._staticWriteIndex = 0;
    this._markStaticWrites(writes);
    this._notifyStaticWriteNav();
  }

  /** v0.34.0: tell the sheet which write is the current one (写入 i/n). */
  _notifyStaticWriteNav() {
    try {
      const sh = (typeof window !== 'undefined') ? window.__wavebridgeShell : null;
      const total = this._staticWrites ? this._staticWrites.length : 0;
      if (sh && typeof sh.setStaticWriteNav === 'function') sh.setStaticWriteNav(total ? this._staticWriteIndex + 1 : 0, total);
    } catch { /* shell is optional */ }
  }

  /**
   * v0.34.0 (GPT-6.3-Astra): move between the writes of the static always block.
   * `step` = +1 / -1 (wraps).  Only the active line / flash changes — history is
   * NOT touched and all write highlights stay visible.
   */
  gotoStaticWrite(step) {
    const ws = this._staticWrites;
    if (!ws || !ws.length || !this.codeView) return false;
    if (this.activeFile && this.active && this.active.file !== this.activeFile) {
      // still on the block's file? if the user moved to another file, ignore
    }
    const cur = ws.findIndex((w) => this.active && Number(w.line) === Number(this.active.line));
    const n = ws.length;
    let i;
    if (cur < 0) i = step < 0 ? n - 1 : 0;
    else i = (cur + (step < 0 ? -1 : 1) + n) % n;
    this._staticWriteIndex = i;
    const w = ws[i];
    this.active = { file: this.activeFile, line: w.line, col: w.col == null ? null : w.col, endCol: w.end_col == null ? null : w.end_col };
    this._applyActiveLine(true);
    this._notifyStaticWriteNav();
    return true;
  }

  /** v0.33.0: mark every write of the static always-block answer. */
  _markStaticWrites(writes) {
    // NOTE: only clear the CSS classes here — `_clearStaticWrites` also drops
    // `_staticWrites` (v0.34.0), which _setStaticWrites has just populated.
    try {
      for (const n of this.codeView.querySelectorAll('.code-line.is-static-write')) n.classList.remove('is-static-write');
    } catch { /* ignore */ }
    if (!Array.isArray(writes) || !this.codeView) return;
    for (const w of writes) {
      const ln = Number(w && w.line);
      if (!ln) continue;
      const lineEl = this.codeView.querySelector(`.code-line[data-line="${ln}"]`);
      if (lineEl) lineEl.classList.add('is-static-write');
    }
  }

  _clearStaticWrites() {
    try {
      for (const n of this.codeView.querySelectorAll('.code-line.is-static-write')) n.classList.remove('is-static-write');
    } catch { /* ignore */ }
    this._staticWrites = null;
    this._staticWriteIndex = 0;
    this._notifyStaticWriteNav();
  }

  _updateHistButtons() {
    const h = this.hist || { entries: [], cursor: -1 };
    const total = h.entries.length;
    const cur = h.cursor + 1;
    const set = (btn, enabled, dir) => {
      if (!btn) return;
      btn.disabled = !enabled;
      btn.classList.toggle('is-disabled', !enabled);
      const e = enabled ? h.entries[h.cursor + (dir === 'back' ? -1 : 1)] : null;
      btn.title = enabled
        ? `${dir === 'back' ? '返回上一位置' : '前进到下一位置'}（第 ${cur} / ${total} 步）${e ? ` → ${e.file}:${e.line}` : ''} · Alt+${dir === 'back' ? '←' : '→'}`
        : `${dir === 'back' ? '返回上一位置' : '前进到下一位置'}（${total ? `第 ${cur} / ${total} 步` : '还没有跳转历史'}）`;
      if (btn.setAttribute) btn.setAttribute('aria-disabled', enabled ? 'false' : 'true');
    };
    set(this.backBtn, h.cursor > 0, 'back');
    set(this.forwardBtn, h.cursor >= 0 && h.cursor < total - 1, 'forward');
  }

  /**
   * Reveal a source location: switch tab, scroll the line into view, highlight
   * the whole line and flash the linked token.
   * @param {{file:string,line:number,col?:number,end_col?:number,endCol?:number,noHist?:boolean}} loc
   */
  async reveal(loc) {
    if (!loc || !loc.file) return false;
    const file = this.resolveFile(loc.file);
    if (!file) return false;
    this._clearStaticWrites();
    loc = { ...loc, file };
    if (!loc.noHist) {
      const entry = {
        file: loc.file, line: Number(loc.line) || 1,
        col: loc.col ?? null, endCol: loc.endCol ?? loc.end_col ?? null,
        path: loc.path || this.instanceByFile.get(loc.file) || null,
      };
      if (loc.replaceHist) this._histReplace(entry);
      else this._histNavigate(entry, loc.histFrom || null);
    }
    this.active = { file: loc.file, line: Number(loc.line) || 1, col: loc.col ?? null, endCol: loc.endCol ?? loc.end_col ?? null };
    // v0.6: remember the origin instance for this file (drag inference + chip).
    if (loc.path) this.instanceByFile.set(loc.file, loc.path);
    await this.showFile(loc.file, { noHist: true });
    this.instancePath = loc.path || this.instanceByFile.get(loc.file) || null;
    this._updateContext();
    await sleep(0);
    this._applyActiveLine(true);
    return true;
  }

  async _applyActiveLine(scroll) {
    for (const n of this.codeView.querySelectorAll('.code-line.is-active')) n.classList.remove('is-active');
    // Restore any plain-text range flash (e.g. a module name) from a previous
    // reveal before applying the new one.
    for (const n of this.codeView.querySelectorAll('.tok-range')) {
      const parent = n.parentNode;
      if (!parent) continue;
      n.replaceWith(document.createTextNode(n.textContent || ''));
      if (parent.normalize) parent.normalize();
    }
    if (!this.active || this.active.file !== this.activeFile) return;
    const lineEl = this.codeView.querySelector(`.code-line[data-line="${this.active.line}"]`);
    if (!lineEl) return;
    lineEl.classList.add('is-active');
    if (scroll) {
      const top = Math.max(0, lineEl.offsetTop - this.scrollEl.clientHeight * 0.36);
      this.scrollEl.scrollTo({ top, behavior: 'smooth' });
    }
    // flash the token at the recorded column (or the first token on the line)
    let target = null;
    const col = this.active.col;
    const endCol = this.active.endCol;
    for (const span of lineEl.querySelectorAll('.tok')) {
      if (!span._token) continue;
      const tok = span._token;
      if (col != null && tok.col <= col && col < tok.end_col) {
        target = span;
        break;
      }
    }
    if (!target && col != null) {
      for (const span of lineEl.querySelectorAll('.tok')) {
        if (span._token && span._token.col === col) {
          target = span;
          break;
        }
      }
    }
    // No indexed token covers the range (e.g. `module counter` — module names
    // are not signal/port tokens): flash the plain-text span col..endCol so
    // double-clicking a hierarchy instance still flashes the module name.
    if (!target && col != null && endCol != null && endCol > col) {
      target = this._wrapRangeFlash(lineEl, col, endCol);
    }
    if (!target) target = lineEl.querySelector('.tok');
    restartClass(lineEl, 'is-flash', 1500);
    if (target) restartClass(target, 'is-flash', 1500);
    // v0.33: a plain-text range flash may wrap / replace nodes that held
    // search marks; re-apply the search so the DOM still matches the count.
    if (this.findOpen) this._reapplyFind({ scroll: false });
  }

  /**
   * Wrap the plain-text range [col, endCol) of a code line in a
   * `<span class="tok-range">` so it can be flashed like a token.  Returns the
   * span (or null when the range is invalid / not findable).
   */
  _wrapRangeFlash(lineEl, col, endCol) {
    const lc = lineEl && lineEl.querySelector('.lc');
    if (!lc) return null;
    const total = (lc.textContent || '').length;
    const start = Math.max(0, Number(col));
    const end = Math.min(total, Number(endCol));
    if (!(end > start) || start >= total) return null;
    const walker = document.createTreeWalker(lc, NodeFilter.SHOW_TEXT);
    const hits = [];
    let off = 0;
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const len = (node.nodeValue || '').length;
      if (off + len > start && off < end) hits.push({ node, off, len });
      off += len;
    }
    if (!hits.length) return null;
    const first = hits[0];
    const last = hits[hits.length - 1];
    const firstLocal = start - first.off;
    const lastLocal = end - last.off;
    let firstNode = first.node;
    let lastNode = last.node;
    if (firstNode === lastNode) {
      const mid = firstNode.splitText(firstLocal);
      if (lastLocal - firstLocal < mid.nodeValue.length) mid.splitText(lastLocal - firstLocal);
      firstNode = mid;
      lastNode = mid;
    } else {
      if (lastLocal < last.len) last.splitText(lastLocal);
      if (firstLocal > 0) firstNode = first.node.splitText(firstLocal);
    }
    const span = document.createElement('span');
    span.className = 'tok-range';
    span.setAttribute('aria-hidden', 'true');
    const range = document.createRange();
    range.setStart(firstNode, 0);
    range.setEnd(lastNode, (lastNode.nodeValue || '').length);
    try {
      range.surroundContents(span);
    } catch {
      return null;
    }
    return span;
  }

  /** Called by URL ?file=&line= before/without a signal. */
  async revealLine(file, line) {
    return this.reveal({ file, line, col: null });
  }

  getActiveFile() {
    return this.activeFile;
  }
}

/** Emit [a,b) of `text` into `container`, split at highlight range boundaries. */
function emitInto(container, ranges, text, a, b) {
  let p = a;
  for (const r of ranges) {
    if (r.end <= p) continue;
    if (r.start >= b) break;
    const rs = Math.max(r.start, p);
    const re = Math.min(r.end, b);
    if (rs > p) container.appendChild(document.createTextNode(text.slice(p, rs)));
    if (re > rs) container.appendChild(el('span', { class: r.cls, text: text.slice(rs, re) }));
    p = re;
  }
  if (p < b) container.appendChild(document.createTextNode(text.slice(p, b)));
}
