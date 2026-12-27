// WaveBridge viewer — design hierarchy tree (top-left panel), v0.3.
//
// The hierarchy panel shows DESIGN INSTANCES ONLY.  Signal leaves are no
// longer rendered here — signals are added from source tokens
// (drag / double-click / Ctrl+click).  VCD-only scopes such as tb.check,
// uvm_pkg or unnamedblk1 are not part of the elaborated instance tree and are
// therefore not shown either.
//
//   instance — expandable node from GET /api/hierarchy:
//              name + module badge + subtree signal count.
//              - single click: select
//              - double click (or click the module badge): open the module
//                definition line in the source panel
//              - Enter/Space toggles, ←/→ collapse/expand
//              - the ＋ button adds every signal under this instance to the
//                waveform ("添加该层级全部信号")
//
// Fallback (backend without /api/hierarchy, e.g. the mock server or a 404):
// nodes are derived by de-duplicating the VCD scopes of /api/signals and are
// shown as instance-like rows tagged "仅实例"; they never contain signal rows.
//
// DOM contract (used by tests and by app.js):
//   .tree-scope-head[data-path][data-kind="instance"|"scope"]  head row
//     .tree-chevron  arrow (click toggles; hidden for leaves)
//     .tree-scope-name / .hier-module / .tree-scope-count / .tree-mini (+)
//   .tree-empty  empty state
//   (no .tree-sig rows — removed in v0.3)
import { el, clear, icon } from './util.js';
import { t } from './i18n.js';
import { showContextMenu } from './ui.js';

function cmp(a, b) {
  return String(a).localeCompare(String(b), 'en', { numeric: true });
}

function parentOf(path) {
  const i = String(path || '').lastIndexOf('.');
  return i > 0 ? path.slice(0, i) : '';
}

function signalScope(sig) {
  if (sig && sig.scope != null && sig.scope !== '') return sig.scope;
  return parentOf(sig && sig.path);
}

/** Split `text` at case-insensitive occurrences of `q` into safe DOM nodes. */
function highlightedText(text, q) {
  const s = String(text == null ? '' : text);
  if (!q) return [document.createTextNode(s)];
  const out = [];
  const lower = s.toLowerCase();
  const needle = q.toLowerCase();
  let i = 0;
  while (i < s.length) {
    const at = lower.indexOf(needle, i);
    if (at < 0) {
      out.push(document.createTextNode(s.slice(i)));
      break;
    }
    if (at > i) out.push(document.createTextNode(s.slice(i, at)));
    out.push(el('mark', { class: 'tree-hit', text: s.slice(at, at + needle.length) }));
    i = at + needle.length;
  }
  return out;
}

/* ==========================================================================
 * Model building — instances only (fallback: de-duplicated VCD scopes)
 * ========================================================================== */

/**
 * @param {object|null} hierarchy  /api/hierarchy payload (or null → fallback)
 * @param {Array} signals          /api/signals payload
 * @returns {{top:Array, nodes:Map<string,object>, instances:Array, scopeCount:number, fallback:boolean}}
 */
export function buildHierarchyModel(hierarchy, signals) {
  const list = Array.isArray(signals) ? signals.slice() : [];
  const h = hierarchy && typeof hierarchy === 'object' ? hierarchy : null;
  const moduleDefs = (h && h.module_defs) || {};
  const insts = h && Array.isArray(h.instances) ? h.instances.filter((it) => it && it.path) : [];
  const fallback = insts.length === 0;

  const nodes = new Map();
  const top = [];

  const makeNode = (kind, path, name) => {
    const node = {
      kind, path, key: path, name, parent: null,
      module: '', def: null, children: [], signals: [], total: 0, depth: 0,
      fallback: kind === 'scope',
    };
    nodes.set(path, node);
    return node;
  };

  if (!fallback) {
    // ---- 1. elaborated instances ------------------------------------------
    for (const it of insts) {
      const path = String(it.path || '').trim();
      if (!path || nodes.has(path)) continue;
      const node = makeNode('instance', path, it.name || path.split('.').pop() || path);
      node.module = it.module || '';
      node.def = it.def || moduleDefs[it.module] || null;
      node.sourceOnly = !!it.source_only;   // v0.14.7: 源码列表里的模块但不在此 top 的实例层级内
      node.api = it;
    }
    // ---- 2. link to nearest instance ancestor ------------------------------
    const instList = Array.from(nodes.values()).sort(
      (a, b) => a.path.split('.').length - b.path.split('.').length || cmp(a.path, b.path),
    );
    for (const node of instList) {
      let p = null;
      // v0.14.7: source-only module rows are ROOTS (never linked under an
      // instance) — and they must never become the parent of a real instance
      // (their path is a module name, which may equal an instance path prefix).
      if (node.sourceOnly) {
        node.parent = null;
        top.push(node);
        continue;
      }
      const explicit = node.api && node.api.parent;
      if (explicit && nodes.has(explicit) && !nodes.get(explicit).sourceOnly) p = nodes.get(explicit);
      if (!p) {
        let cur = parentOf(node.path);
        while (cur) {
          const cand = nodes.get(cur);
          if (cand && !cand.sourceOnly) { p = cand; break; }
          cur = parentOf(cur);
        }
      }
      node.parent = p || null;
      // Display name is relative to the parent instance, so generate blocks keep
      // their scope prefix (e.g. "genblk1.pcpi_mul" under u_core, whose API
      // `name` is just "pcpi_mul" while the path is ...u_core.genblk1.pcpi_mul).
      if (p && node.path.startsWith(p.path + '.')) {
        const rel = node.path.slice(p.path.length + 1);
        if (rel) node.name = rel;
      }
      if (p) p.children.push(node); else top.push(node);
    }
  } else {
    // ---- fallback: instance-like nodes from de-duplicated VCD scopes ------
    const scopePaths = new Set();
    for (const s of list) {
      let sc = signalScope(s);
      while (sc) { scopePaths.add(sc); sc = parentOf(sc); }
    }
    const sorted = Array.from(scopePaths).sort(
      (a, b) => a.split('.').length - b.split('.').length || cmp(a, b),
    );
    for (const sc of sorted) {
      if (nodes.has(sc)) continue;
      const node = makeNode('scope', sc, sc.split('.').pop() || sc);
      const p = parentOf(sc);
      const parent = p ? nodes.get(p) : null;
      node.parent = parent || null;
      if (parent) parent.children.push(node); else top.push(node);
    }
  }

  // ---- 3. attach direct signals (kept for ＋ add-all and counts only) ------
  for (const s of list) {
    const node = nodes.get(signalScope(s));
    if (node) node.signals.push(s);
  }

  // signals under a node's path prefix (including scopes not in the tree, e.g.
  // tb.check under tb, so the tb signal count still reflects the whole design)
  const subtreeSignals = (node) => {
    const prefix = node.path + '.';
    return list.filter((s) => {
      const sc = signalScope(s);
      return sc === node.path || sc.startsWith(prefix);
    });
  };

  // ---- 4. order + counts ---------------------------------------------------
  const finalize = (node) => {
    node.signals.sort((a, b) => cmp(a.name || a.path, b.name || b.path) || cmp(a.path, b.path));
    node.children.sort((a, b) => cmp(a.path, b.path));
    // v0.14.7: a source-only module row is not an instance — no signal count
    // (its name may coincide with an instance path of the same module)
    node.total = node.sourceOnly ? 0 : subtreeSignals(node).length;
    for (const ch of node.children) finalize(ch);
  };
  // v0.14.7: instance roots (the top) first, source-only module rows after them
  top.sort((a, b) => (a.sourceOnly ? 1 : 0) - (b.sourceOnly ? 1 : 0) || cmp(a.path, b.path));
  for (const node of top) finalize(node);

  const assignDepth = (node, depth) => {
    node.depth = depth;
    for (const ch of node.children) assignDepth(ch, depth + 1);
  };
  for (const node of top) assignDepth(node, 0);

  const instances = Array.from(nodes.values()).sort(
    (a, b) => a.path.split('.').length - b.path.split('.').length || cmp(a.path, b.path),
  );
  return { top, nodes, instances, signals: list, scopeCount: fallback ? instances.length : 0, fallback };
}

/* ==========================================================================
 * HierarchyTree
 * ========================================================================== */

export class HierarchyTree {
  /**
   * @param {{root:HTMLElement, search?:HTMLInputElement, countEl?:HTMLElement,
   *          onAdd?:Function, onAddMany?:(signals:any[], path:string)=>void,
   *          onSelect?:(sig:any|null)=>void, onJump?:(sig:any)=>void,
   *          onOpenSource?:(loc:object, node:any)=>void,
   *          onDragStart?:Function, onNotice?:(msg:string, kind?:string)=>void}} opts
   */
  constructor({ root, search, countEl, onAdd, onAddMany, onSelect, onJump, onOpenSource, onDragStart, onNotice, onSetTop }) {
    this.root = root;
    this.search = search || null;
    this.countEl = countEl || null;
    this.onAdd = onAdd || (() => {});
    this.onAddMany = onAddMany || (() => {});
    this.onSelect = onSelect || (() => {});
    this.onJump = onJump || (() => {});
    this.onOpenSource = onOpenSource || (() => {});
    this.onDragStart = onDragStart || (() => {});
    this.onNotice = onNotice || (() => {});
    this.onSetTop = onSetTop || null;   // v0.14.4: right-click → 设为 top 模块

    this.signals = [];
    this.byPath = new Map();
    this.byId = new Map();
    this.top = [];
    this.nodes = new Map();
    this.instances = [];
    this.scopeCount = 0;
    this.fallback = false;
    this.expanded = new Set();
    this.addedIds = new Set();
    this.missingModules = new Set();   // v0.14: modules instantiated but with no source
    this.currentTop = '';               // v0.14.4: current top module name (context menu check)
    this.selectedPath = null;
    this.query = '';
    this._searchTimer = 0;
    this._flashTimer = 0;
    // v0.36.0 virtual list (GPT-6.3-Astra review): the 22,891-signal coremark
    // hierarchy has 739 instance rows = 10,692 DOM nodes / 1.87 MB of HTML and
    // each expandAll()/search render took 1.3–1.7 s.  Larger trees now render
    // only the visible window (+15 rows overscan above and below) inside a
    // spacer-sized list; small trees (<= 60 rows) keep the exact old DOM.
    this._vrows = [];          // flattened visible rows: {node, depth, open, q}
    this._vlist = null;        // .tree-vlist container (virtual mode only)
    this._vMode = false;
    this._vFirst = 0;
    this._vLast = 0;
    this._vRowH = 24;          // measured .tree-scope-head height
    this._vOverscan = 15;
    this._vRaf = 0;
    this._vThreshold = 60;
    this._bind();
  }

  /* ------------------------------ data ---------------------------------- */

  setData({ hierarchy = null, signals = [], preserveView = false } = {}) {
    const prevExpanded = new Set(this.expanded || []);
    const prevSelected = this.selectedPath || null;
    this.hierarchy = hierarchy || null;
    this.topScope = (hierarchy && hierarchy.top_scope) || null;   // v0.14.6
    // v0.25.0: flat/partial waveform (only the top VCD scope has signals) —
    // the backend keeps the RTL instance tree and sends a note to show.
    this.flatWaveform = !!(hierarchy && hierarchy.flat_waveform);
    this.flatNote = (hierarchy && hierarchy.flat_note) || '';
    this.signals = (signals || []).slice();
    this.byPath = new Map(this.signals.map((s) => [s.path, s]));
    this.byId = new Map(this.signals.map((s) => [s.id, s]));
    const model = buildHierarchyModel(hierarchy, this.signals);
    this.top = model.top;
    this.nodes = model.nodes;
    this.instances = model.instances;
    this.scopeCount = model.scopeCount;
    this.fallback = model.fallback;

    // Default: root instances and their direct children expanded (depth <= 1).
    // v0.14.6: when only the top scope changed, keep the user's expansion /
    // selection where the paths still exist (the hierarchy panel refreshes
    // without touching the rest of the page).
    const keep = new Set();
    if (preserveView) {
      for (const k of prevExpanded) if (this.nodes.has(k)) keep.add(k);
    }
    for (const node of this.nodes.values()) {
      if (node.depth <= 1) keep.add(node.key);
    }
    this.expanded = keep;
    this.selectedPath = preserveView && prevSelected && this.nodes.has(prevSelected) ? prevSelected : null;
    this.render({ preserveScroll: preserveView });
    this._updateTopChip();
  }

  /** v0.14: module names that are instantiated but have no source definition. */
  setMissing(names) {
    const next = new Set((names || []).filter(Boolean));
    const same = next.size === this.missingModules.size && Array.from(next).every((n) => this.missingModules.has(n));
    this.missingModules = next;
    if (!same) this.render({ preserveScroll: true });
  }

  /** Kept for API parity with the old SignalTree. */
  setSignals(signals) {
    this.setData({ hierarchy: this.hierarchy, signals });
  }

  /* ------------------------------ events -------------------------------- */

  _bind() {
    this.root.addEventListener('click', (ev) => {
      const mini = ev.target.closest('.tree-mini');
      if (mini) {
        ev.stopPropagation();
        const head = mini.closest('.tree-scope-head');
        const node = head && this.nodes.get(head.dataset.path);
        if (node) this.addWholeScope(node);
        return;
      }
      const head = ev.target.closest('.tree-scope-head');
      if (!head) return;
      const node = this.nodes.get(head.dataset.path);
      if (!node) return;
      if (ev.target.closest('.hier-module')) { this.openNode(node); return; }
      if (ev.target.closest('.tree-chevron')) { this.toggle(node.key); return; }
      // Single click only selects; double-click opens the source.  Expand /
      // collapse is driven by the chevron or Enter/Space/←/→ so a double-click
      // is not swallowed by a re-render between its two clicks.
      this.selectInstance(node.path, true);
    });

    this.root.addEventListener('dblclick', (ev) => {
      if (ev.target.closest('.tree-mini')) return;
      const head = ev.target.closest('.tree-scope-head');
      if (!head) return;
      const node = this.nodes.get(head.dataset.path);
      if (!node) return;
      // The module badge already opened on the first click; don't open twice.
      if (ev.target.closest('.hier-module')) return;
      ev.preventDefault();
      const sel = window.getSelection && window.getSelection();
      if (sel && sel.removeAllRanges) sel.removeAllRanges();
      this.openNode(node);
    });

    // v0.14.4: right-click an instance row → menu with "设为 top 模块"
    this.root.addEventListener('contextmenu', (ev) => {
      const head = ev.target.closest('.tree-scope-head');
      if (!head) return;
      const node = this.nodes.get(head.dataset.path);
      if (!node) return;
      ev.preventDefault();
      this.selectInstance(node.path, false);
      this._showNodeMenu(node, ev.clientX, ev.clientY);
    });

    this.root.addEventListener('keydown', (ev) => {
      const head = ev.target.closest('.tree-scope-head');
      if (!head) return;
      const node = this.nodes.get(head.dataset.path);
      if (!node) return;
      if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
        ev.preventDefault();
        this.openNode(node);
        return;
      }
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        this.toggle(node.key);
        return;
      }
      if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        if (this._hasContent(node) && !this.expanded.has(node.key)) this.toggle(node.key);
        return;
      }
      if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        if (this._hasContent(node) && this.expanded.has(node.key)) this.toggle(node.key);
        else if (node.parent) this.selectInstance(node.parent.path, true);
        return;
      }
    });

    // v0.36.0: if the panel is resized taller, the rendered window may not
    // cover the new viewport → grow it (only when the window is too short, so
    // this cannot loop: rows do not change the root's clientHeight).
    if (typeof ResizeObserver !== 'undefined') {
      this._vRO = new ResizeObserver(() => {
        if (!this._vMode || !this._vlist) return;
        const win = this._vWindowFor(this.root.scrollTop);
        if (win.last > this._vLast || win.first < this._vFirst) this._renderVWindow(win, true);
      });
      this._vRO.observe(this.root);
    }

    // v0.36.0: virtual list scroll → re-render only the visible window (rAF).
    this.root.addEventListener('scroll', () => {
      if (!this._vMode || this._vRaf) return;
      this._vRaf = requestAnimationFrame(() => {
        this._vRaf = 0;
        if (!this._vMode) return;
        const win = this._vWindowFor(this.root.scrollTop);
        if (win.first !== this._vFirst || win.last !== this._vLast) this._renderVWindow(win);
      });
    }, { passive: true });

    if (this.search) {
      this.search.addEventListener('input', () => {
        clearTimeout(this._searchTimer);
        this._searchTimer = setTimeout(() => this.setQuery(this.search.value), 70);
      });
      this.search.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          if (this.search.value) {
            this.search.value = '';
            this.setQuery('');
          } else {
            this.search.blur();
          }
        } else if (ev.key === 'Enter') {
          ev.preventDefault();
          // first instance that itself matches the query (not just an ancestor
          // shown for context), falling back to the first visible row.
          // v0.36.0: read the flat visible-row model (not the DOM — a virtual
          // list only renders a window of rows).
          const q = this.query.toLowerCase();
          const rows = this._vrows || [];
          const first = rows.find((r) => r.node && (!q || this._matchesHead(r.node, q))) || rows[0];
          if (first) {
            const node = first.node;
            if (node) {
              this.selectInstance(node.path, true);
              this.openNode(node);
            }
          }
        }
      });
    }
  }

  /* ------------------------------ helpers -------------------------------- */

  _expandable(node) {
    return !!node && node.children.length > 0;
  }

  /** Old name kept: a node is "expandable" when it has child instances. */
  _hasContent(node) {
    return this._expandable(node);
  }

  _isOpen(node) {
    if (!node) return false;
    if (!this._expandable(node)) return true; // leaves have nothing to collapse
    return this.expanded.has(node.key);
  }

  _signalsUnder(node) {
    if (!node || node.sourceOnly) return [];   // v0.14.7: source-only module row ≠ instance
    const prefix = node.path + '.';
    return this.signals.filter((s) => {
      const sc = signalScope(s);
      return sc === node.path || sc.startsWith(prefix);
    });
  }

  _subtreeSignals(node) {
    return this._signalsUnder(node);
  }

  _subtreeHasAdded(node) {
    for (const s of this._signalsUnder(node)) if (this.addedIds.has(s.id)) return true;
    return false;
  }

  _ownerNode(sig) {
    let sc = signalScope(sig);
    while (sc) {
      const node = this.nodes.get(sc);
      if (node && node.kind === 'instance' && !node.sourceOnly) return node;
      sc = parentOf(sc);
    }
    return null;
  }

  /** kept for compatibility */
  _ownerHeadKey(sig) {
    const node = this._ownerNode(sig);
    return node ? node.path : '';
  }

  _signalOwner(sig) {
    return this._ownerNode(sig);
  }

  /**
   * v0.6: public helper — the instance path that owns a signal (object or id /
   * path string).  Used by app.js to record the origin instance when a wave
   * row jumps to its source declaration.  Returns null when no instance owns
   * the signal (e.g. fallback scopes or a signal outside the elaborated tree).
   */
  ownerPathOf(sigOrId) {
    if (sigOrId == null) return null;
    let sig = null;
    if (typeof sigOrId === 'string') {
      sig = this.byId.get(sigOrId) || this.byPath.get(sigOrId)
        || this.signals.find((s) => s.id === sigOrId || s.path === sigOrId) || null;
    } else if (typeof sigOrId === 'object') {
      sig = sigOrId;
    }
    if (!sig) return null;
    const node = this._ownerNode(sig);
    return node ? node.path : null;
  }

  /* ------------------------------ actions ------------------------------- */

  addWholeScope(node) {
    if (!node) return;
    const all = this._subtreeSignals(node);
    if (all.length) this.onAddMany(all, node.path);
    else this.onNotice(`“${node.path}” 下没有可添加的信号`, 'info');
  }

  toggle(path) {
    const node = this.nodes.get(path);
    if (!node || !this._expandable(node)) return;
    const hadFocus = !!(document.activeElement && this.root.contains(document.activeElement));
    if (this.expanded.has(path)) this.expanded.delete(path);
    else this.expanded.add(path);
    this.render({ preserveScroll: true });
    // re-render replaces the rows: keep keyboard focus on the toggled instance
    if (hadFocus) {
      const head = this.root.querySelector('.tree-scope-head[data-path="' + String(path).replace(/"/g, '\\"') + '"]');
      if (head) head.focus({ preventScroll: true });
    }
  }

  /** Old name kept for compatibility with any external caller. */
  toggleScope(path) { this.toggle(path); }

  _expandAncestors(node) {
    let changed = false;
    let cur = node && node.parent;
    while (cur) {
      if (!this.expanded.has(cur.key)) { this.expanded.add(cur.key); changed = true; }
      cur = cur.parent;
    }
    return changed;
  }

  expandTo(scopePath) {
    const node = this.nodes.get(scopePath);
    if (!node) return false;
    let changed = this._expandAncestors(node);
    if (this._expandable(node) && !this.expanded.has(node.key)) { this.expanded.add(node.key); changed = true; }
    return changed;
  }

  _allExpandable() {
    return Array.from(this.nodes.values()).filter((n) => this._expandable(n));
  }

  expandAll() {
    for (const node of this._allExpandable()) this.expanded.add(node.key);
    this.render({ preserveScroll: true });
  }

  collapseAll() {
    this.expanded = new Set();
    this.render({ preserveScroll: true });
  }

  setQuery(q) {
    this.query = String(q == null ? '' : q).trim();
    this.render({ preserveScroll: false });
  }

  /** ids: Set of signal ids currently present in the waveform. */
  setAddedIds(ids) {
    this.addedIds = ids instanceof Set ? ids : new Set(ids || []);
    // head markers: any added signal anywhere under the instance
    if (this._vMode && this._vlist) {
      // v0.36.0: only a window of rows exists in the DOM → re-draw the window
      this._renderVWindow(this._vWindowFor(this.root.scrollTop), true);
      return;
    }
    for (const head of this.root.querySelectorAll('.tree-scope-head')) {
      const node = this.nodes.get(head.dataset.path);
      const on = !!(node && this._subtreeHasAdded(node));
      head.classList.toggle('has-added', on);
      const dot = head.querySelector('.hier-added-dot');
      if (dot) dot.title = on ? '该实例下已有信号添加到波形' : '';
    }
  }

  /** Highlight the owning instance of a signal (does not scroll); returns head. */
  select(id, scroll = false) {
    const sig = this.byId.get(id) || this.signals.find((s) => s.id === id) || null;
    const node = sig ? this._ownerNode(sig) : null;
    const hit = node ? this.selectInstance(node.path, scroll) : null;
    this.onSelect(sig);
    return hit;
  }

  /** Select an instance head row (highlight only — no expand/collapse). */
  selectInstance(path, scroll = false) {
    this.selectedPath = path || null;
    let hit = null;
    if (this._vMode) {
      const idx = path ? this._vrows.findIndex((r) => r.node && r.node.path === path) : -1;
      const key = '.tree-scope-head[data-path="' + String(path || '').replace(/"/g, '\\"') + '"]';
      if (idx >= 0 && scroll) {
        this._vScrollToIndex(idx);        // also re-renders the window
        hit = this.root.querySelector(key);
        if (hit) hit.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        return hit;
      }
      // if the row is not inside the rendered window, re-draw around the current scroll
      const win = this._vWindowFor(this.root.scrollTop);
      if (idx >= 0 && !(idx >= win.first && idx < win.last)) {
        this._renderVWindow(this._vWindowFor(this.root.scrollTop), true);
      }
      this._applySelectedClasses();
      hit = this.root.querySelector(key);
      return hit;
    }
    for (const head of this.root.querySelectorAll('.tree-scope-head')) {
      const on = head.dataset.path === path;
      head.classList.toggle('is-selected', on);
      head.setAttribute('aria-selected', on ? 'true' : 'false');
      if (on) hit = head;
    }
    if (hit && scroll) hit.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    return hit;
  }

  /**
   * Scroll to / flash the instance rows that own the given signal ids/paths.
   * Used by source-token clicks: highlights the owning instance (tb.dut, …).
   */
  flashPaths(paths, { select = true } = {}) {
    const want = new Set(paths || []);
    const sigs = this.signals.filter((s) => want.has(s.id) || want.has(s.path));
    if (!sigs.length) return false;
    const owners = new Set();
    for (const s of sigs) {
      const node = this._ownerNode(s);
      if (!node) continue;
      this._expandAncestors(node);
      if (this._expandable(node)) this.expanded.add(node.key);
      owners.add(node.path);
    }
    if (!owners.size) return false;
    if (this.query) {
      this.query = '';
      if (this.search) this.search.value = '';
    }
    // v0.6: a source-token click flashes the owning instances but, with
    // `select:false`, must not move the hierarchy selection — the selected
    // instance is the origin context used to disambiguate same-named signals.
    if (select) this.selectedPath = Array.from(owners)[0];
    this.render({ preserveScroll: true });
    if (this._vMode) {
      // v0.36.0: owner rows may be outside the rendered window → scroll to the
      // first owner, then (re)draw the window around it before flashing.
      const firstOwner = Array.from(owners)[0];
      const idx = this._vrows.findIndex((r) => r.node && r.node.path === firstOwner);
      if (idx >= 0) this._vScrollToIndex(idx);
    }
    let ownerHit = null;
    for (const head of this.root.querySelectorAll('.tree-scope-head')) {
      const on = owners.has(head.dataset.path);
      head.classList.toggle('is-linked', on);
      if (on) {
        head.classList.remove('is-flash');
        void head.offsetWidth;
        head.classList.add('is-flash');
        if (!ownerHit) ownerHit = head;
      }
    }
    clearTimeout(this._flashTimer);
    this._flashTimer = setTimeout(() => {
      for (const n of this.root.querySelectorAll('.tree-scope-head.is-flash, .tree-scope-head.is-linked')) {
        n.classList.remove('is-flash', 'is-linked');
      }
    }, 1600);
    if (ownerHit) ownerHit.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    return true;
  }

  /* --------------------------- open source ------------------------------ */

  /** v0.14.4: current top module name — used to tick / disable the menu item. */
  /** v0.14.4: current top module name (context menu + header chip). */
  setTop(name) {
    this.currentTop = name || '';
    this._updateTopChip();
  }

  /**
   * v0.14.6: show the configured top module in the hierarchy panel header so
   * the user always sees which module is the current top (and whether the
   * scoped tree is actually showing its instances).
   */
  _updateTopChip() {
    try {
      const panel = this.root && this.root.closest ? this.root.closest('.tree-panel') : null;
      if (!panel) return;
      const title = panel.querySelector('.panel-title');
      if (!title) return;
      let chip = title.querySelector('#tree-top-chip');
      if (!chip) {
        chip = el('span', { id: 'tree-top-chip', class: 'tree-top-chip', attrs: { role: 'status' } });
        const count = title.querySelector('#tree-count');
        if (count) title.insertBefore(chip, count); else title.appendChild(chip);
      }
      const name = this.currentTop || '';
      const sc = this.topScope;
      chip.classList.remove('is-none', 'is-warn');
      if (!name) {
        chip.textContent = 'top: 未设置';
        chip.classList.add('is-none');
        chip.title = '尚未设置 top 模块：可在 文件 → 项目设置… 里填写，或在层级里右键实例 →「设为 top 模块」';
      } else if (sc && sc.applied) {
        chip.textContent = `top: ${name}`;
        chip.title = `当前 top 模块：${name}（层级显示它的 ${sc.instances} 个实例；在 项目设置… 或右键实例可改）`;
      } else if (sc && !sc.applied) {
        chip.textContent = `top: ${name}（层级里无实例）`;
        chip.classList.add('is-warn');
        chip.title = `当前 top 模块：${name}，但本次仿真的层级里没有该模块的实例（源码无定义，或未被实例化）；层级仍显示全部实例`;
      } else {
        chip.textContent = `top: ${name}`;
        chip.title = `当前 top 模块：${name}`;
      }
    } catch { /* header chip is progressive enhancement */ }
  }

  /** v0.14.4: right-click menu for an instance row. */
  _showNodeMenu(node, x, y) {
    const mod = node.module || '';
    const top = this.currentTop || '';
    const isTop = !!mod && mod === top;
    const hasSrc = !!node.def && !!node.def.file;
    const why = !mod ? '这个实例没有模块名'
      : (!hasSrc ? '缺少这个 module 的源码（先补 RTL / filelist）' : (isTop ? '当前 top 已经是这个模块' : ''));
    const items = [
      { header: `${node.path}${mod ? '  ·  ' + mod : ''}` },
      {
        label: isTop ? `已是 top 模块：${mod}` : `将 ${mod || node.name} 设为 top 模块`,
        icon: 'target', cmd: 'set-top',
        checked: isTop ? true : undefined,
        disabled: !mod || !hasSrc || isTop || !this.onSetTop,
        hint: why,
        title: why,
        action: () => { if (this.onSetTop) this.onSetTop(node, mod); },
      },
      { separator: true },
      { label: '打开模块源码', icon: 'code', cmd: 'open-source', disabled: !hasSrc, action: () => this.openNode(node) },
      { label: '添加该层级全部信号', icon: 'plus', cmd: 'add-scope', action: () => this.addWholeScope(node) },
      { separator: true },
      // v0.18.0: copy-path moved here from the source panel footer button.
      { label: '复制路径', icon: 'copy', cmd: 'copy-path', disabled: !node.path, action: () => this._copyPath(node.path, '层级路径') },
      {
        label: '复制源码路径', icon: 'copy', cmd: 'copy-src-path', disabled: !hasSrc,
        action: () => this._copyPath(node.def.file, '源码路径'),
      },
    ];
    showContextMenu({ x, y, items, label: '层级实例菜单' });
  }

  /** v0.18.0: copy a text to the clipboard (with a legacy fallback) and toast a notice. */
  async _copyPath(text, what = '路径') {
    const val = String(text == null ? '' : text);
    if (!val) return;
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(val);
        ok = true;
      }
    } catch { /* fall back below */ }
    if (!ok) {
      try {
        const ta = el('textarea');
        ta.value = val;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand('copy');
        ta.remove();
      } catch { ok = false; }
    }
    if (typeof this.onNotice === 'function') {
      this.onNotice(ok ? `已复制${what}：${val}` : `复制失败：${val}`, ok ? 'success' : 'warn');
    }
  }

  openNode(node) {
    if (!node) return;
    // v0.6: opening a node always makes it the selected instance — whether it
    // came from a double-click or a click on the module badge (which does not
    // trigger the single-click selection path).  The source-panel origin
    // context and drag inference both read `selectedPath`.
    this.selectInstance(node.path, false);
    if (node.kind === 'instance' && node.def && node.def.file) {
      const col = Number.isFinite(Number(node.def.col)) ? Number(node.def.col) : null;
      const mod = String(node.module || '');
      this.onOpenSource({
        file: node.def.file,
        line: Number(node.def.line) || 1,
        col,
        endCol: col != null && mod ? col + mod.length : null,
        module: mod,
        path: node.path,
      }, node);
      return;
    }
    // fallback pseudo instance, or an instance without a module definition:
    // fall back to the first signal in the subtree that has a source location.
    const sig = this._firstSignalWithSrc(node);
    if (sig) this.onJump(sig);
    else this.onNotice(`“${node.path}” 下没有带源码位置的信号，无法打开源码`, 'warn');
  }

  _firstSignalWithSrc(node) {
    const walk = (n) => {
      for (const s of n.signals) if (s.src && s.src.file) return s;
      for (const ch of n.children) { const hit = walk(ch); if (hit) return hit; }
      return null;
    };
    return walk(node);
  }

  /* ------------------------------ rendering ------------------------------ */

  _matchesHead(node, q) {
    if (!q) return true;
    if (String(node.path || '').toLowerCase().includes(q)) return true;
    if (String(node.name || '').toLowerCase().includes(q)) return true;
    if (String(node.module || '').toLowerCase().includes(q)) return true;
    return false;
  }

  /** Visible slice of the instance tree for the current query. */
  _computeVisible() {
    const q = this.query.toLowerCase();
    const visit = (node, ancestorMatched) => {
      const selfMatch = q ? this._matchesHead(node, q) : true;
      const active = ancestorMatched || selfMatch;
      const children = [];
      let matched = selfMatch ? 1 : 0;
      for (const ch of node.children) {
        const sub = visit(ch, active);
        if (sub.visible) { children.push(sub); matched += sub.matched; }
      }
      const visible = !q || selfMatch || children.length > 0;
      const open = q ? true : this._isOpen(node);
      return { node, children, visible, open, matched };
    };
    const roots = [];
    let count = 0;
    for (const node of this.top) {
      const sub = visit(node, false);
      if (sub.visible) { roots.push(sub); count += sub.matched; }
    }
    return { roots, count, visible: roots.length > 0 };
  }

  _updateCount(visibleCount) {
    if (!this.countEl) return;
    const total = this.signals.length;
    const srcOnly = this.instances.filter((n) => n && n.sourceOnly).length;
    const ninst = this.instances.filter((n) => n && !n.sourceOnly).length;
    const extra = srcOnly ? ` · ${t('仅源码')} ${srcOnly}` : '';
    if (this.query) {
      this.countEl.textContent = srcOnly ? `${visibleCount} / ${ninst + srcOnly} ${t('实例')}（${t('含仅源码')}）` : `${visibleCount} / ${ninst} ${t('实例')}`;
    } else if (this.fallback) {
      this.countEl.textContent = `${ninst} ${t('实例')}（${t('scope 去重')}） · ${total} ${t('信号')}${extra}`;
      this.countEl.title = '后端无实例层级，已按 VCD scope 去重生成仅实例视图';
    } else if (ninst) {
      this.countEl.textContent = `${ninst} ${t('实例')} · ${total} ${t('信号')}${extra}`;
      this.countEl.title = '实例数 · 信号数（点击 ＋ 可添加该实例下全部信号）' + (srcOnly ? `；另有 ${srcOnly} 个源码模块不在当前 top 的实例层级内（仅源码行，可双击看源码 / 右键设为 top）` : '');
    } else {
      this.countEl.textContent = `${total} ${t('信号')}${extra}`;
    }
  }

  _headRow(node, depth, open, q) {
    const isInst = node.kind === 'instance';
    const isSrcOnly = !!(isInst && node.sourceOnly);   // v0.14.7: 仅源码模块行
    // v0.25.0: instance exists in RTL but not in this (flat/partial) waveform
    const waveAbsent = !!(isInst && !isSrcOnly && node.api && node.api.waveform_absent);
    const selected = this.selectedPath === node.path;
    const hasAdded = this._subtreeHasAdded(node);
    const def = isInst ? node.def : null;
    const defLoc = def && def.file ? `${def.file}:${def.line}` : '';
    const count = node.total || 0;
    const expandable = this._expandable(node);
    let title;
    if (isSrcOnly) {
      title = `${node.module || node.name}  ·  仅源码模块（不在当前 top 的实例层级内）  ·  ${count} 个信号`;
      title += defLoc ? `\n双击打开 ${defLoc}` : '';
      title += '\n右键可设为 top 模块';
    } else if (isInst) {
      title = `${node.path}  ·  ${node.module || 'module'}  ·  ${count} 个信号`;
      title += defLoc ? `\n双击打开 ${defLoc}` : '\n双击定位到该实例中第一个可定位的信号';
    } else {
      title = `${node.path}  ·  仅实例（VCD scope 去重）  ·  ${count} 个信号\n双击打开该实例中第一个可定位信号的源码`;
    }
    if (expandable) title += `\n${open ? '点击箭头折叠' : '点击箭头展开'} · ＋ 添加该实例下全部信号`;
    const modText = isInst && node.module ? node.module : '';
    const modTitle = defLoc ? `打开模块 ${modText} 的定义 ${defLoc}` : `打开模块 ${modText} 的源码`;
    const missingSrc = isInst && !defLoc && modText && this.missingModules.has(modText);
    if (missingSrc) title += '\n⚠ 缺少这个 module 的源码（被实例化，但源码列表里没有它的 module 定义）';
    if (waveAbsent) title += '\nℹ 该实例不在当前波形中（波形是平铺的 / 未 dump 这一层）：没有可添加的信号';
    // v0.14.6: the top module's instance(s) are the roots of the scoped tree → mark them TOP
    const topName = (this.topScope && this.topScope.name) || this.currentTop || '';
    let isTopRoot = isInst && !!topName && !!this.topScope && !!this.topScope.applied
      && !isSrcOnly && node.module === topName && !node.parent;
    // source-only top: the configured top has source but no instance in this hierarchy
    if (isSrcOnly && topName && node.module === topName && this.topScope && !this.topScope.applied) isTopRoot = true;
    if (isTopRoot) title += isSrcOnly ? '\n★ 当前 top 模块（仅源码：未在仿真层级中实例化）' : '\n★ 当前 top 模块（层级根）';
    const head = el('div', {
      class: `tree-scope-head ${isInst ? 'tree-inst' : 'tree-vcd-scope'}${isSrcOnly ? ' is-src-only' : ''}${open ? ' is-open' : ''}${selected ? ' is-selected' : ''}${hasAdded ? ' has-added' : ''}${expandable ? '' : ' is-leaf'}${missingSrc ? ' is-missing' : ''}`,
      attrs: {
        role: 'treeitem', tabindex: '0',
        'aria-expanded': open ? 'true' : 'false',
        'aria-selected': selected ? 'true' : 'false',
        'aria-label': isSrcOnly
          ? `${node.module || node.name}, 仅源码模块（不在当前 top 的实例层级内）, ${count} 个信号, 双击打开模块定义`
          : (isInst
            ? `${node.path}, 实例 ${node.module || ''}, ${count} 个信号, 双击打开模块定义${isTopRoot ? ', 当前 top 模块' : ''}`
            : `${node.path}, 仅实例（scope 去重）, ${count} 个信号`),
      },
      dataset: {
        path: node.path, kind: node.kind,
        module: node.module || '',
        fallback: isInst ? '' : '1',
        ...(isSrcOnly ? { sourceOnly: '1' } : {}),
        ...(waveAbsent ? { waveAbsent: '1' } : {}),
        ...(defLoc ? { defFile: def.file, defLine: String(def.line), defCol: String(def.col ?? '') } : {}),
      },
      style: { paddingLeft: `${8 + depth * 15}px` },
      title,
    },
      el('span', { class: `tree-chevron${expandable ? '' : ' is-leaf'}`, html: expandable ? icon('chevron', 11) : '', attrs: { 'aria-hidden': 'true' } }),
      el('span', { class: 'tree-scope-ico', html: icon(isSrcOnly ? 'code' : 'layers', 13), attrs: { 'aria-hidden': 'true' } }),
      el('span', { class: 'tree-scope-name' }, ...highlightedText(node.name, q)),
      isSrcOnly ? el('span', { class: 'hier-scope-tag hier-src-only', text: '仅源码', attrs: { title: '在源文件列表中，但不在当前 top 的实例层级内（未实例化，或属于其它模块）— 双击看源码，右键可设为 top' } })
        : (isInst && modText && modText !== node.name ? el('span', {
        class: 'hier-module' + (missingSrc ? ' is-missing' : ''), attrs: { title: modTitle, 'aria-label': modTitle },
        text: modText,
      }) : (isInst ? null : el('span', { class: 'hier-scope-tag', text: '仅实例', attrs: { title: '后端没有 /api/hierarchy：由 VCD scope 去重得到的仅实例视图' } }))),
      isTopRoot ? el('span', { class: 'hier-top-tag', text: 'TOP', attrs: { title: '当前 top 模块（层级根）' } }) : null,
      missingSrc ? el('span', { class: 'hier-missing-tag', text: '缺源码', attrs: { title: '缺少这个 module 的源码定义' } }) : null,
      el('span', { class: 'hier-added-dot', attrs: { title: '该实例下有信号已添加到波形', 'aria-hidden': 'true' } }),
      el('span', { class: 'tree-scope-count', text: String(count), attrs: { title: `${count} 个信号（含子实例）` } }),
      isSrcOnly ? null : el('span', { class: 'tree-scope-actions' },
        el('button', {
          class: 'tree-mini' + (waveAbsent ? ' is-absent' : ''), type: 'button',
          disabled: waveAbsent ? true : null,
          title: waveAbsent ? '该实例不在当前波形中（波形是平铺的 / 未 dump 这一层），没有信号可添加' : `添加 ${node.path} 下全部信号（${count}）到波形`,
          'aria-label': waveAbsent ? `该实例 ${node.path} 不在当前波形中` : `添加 ${node.path} 下全部信号`,
          html: icon('plus', 11),
        }),
      ),
    );
    return head;
  }

  render({ preserveScroll = false } = {}) {
    const scrollTop = preserveScroll ? this.root.scrollTop : 0;
    clear(this.root);
    const q = this.query;
    const vis = this._computeVisible();
    this._updateCount(vis.count);

    if (q && !vis.visible) {
      this.root.dataset.visible = '0';
      this._vrows = [];
      this._vMode = false;
      this._vlist = null;
      delete this.root.dataset.virtual;
      this.root.appendChild(el('div', { class: 'tree-empty' },
        el('div', { class: 'tree-empty-ico', html: icon('search', 22) }),
        el('div', { class: 'tree-empty-title', text: '没有匹配的实例' }),
        el('div', { class: 'tree-empty-sub', text: `未找到实例名、模块名或路径包含 “${q}” 的实例（层级只搜索实例，不搜索信号）` }),
        el('button', {
          class: 'btn btn-soft btn-sm', type: 'button', text: '清除搜索',
          on: { click: () => { if (this.search) this.search.value = ''; this.setQuery(''); } },
        }),
      ));
      this.root.scrollTop = 0;
      return;
    }

    const frag = document.createDocumentFragment();
    if (this.flatWaveform && !this.fallback) {
      // v0.25.0: explain why the tree shows design instances without signals
      frag.appendChild(el('div', { class: 'tree-flat-note', id: 'tree-flat-note', attrs: { role: 'status' } },
        el('span', { class: 'tree-fallback-ico', html: icon('info', 12), attrs: { 'aria-hidden': 'true' } }),
        el('span', { text: this.flatNote || '当前波形是平铺的（只有顶层 scope）：层级按 RTL 展开显示；未出现在波形里的实例没有信号。' }),
      ));
    }
    if (this.fallback) {
      frag.appendChild(el('div', { class: 'tree-fallback-note', title: '后端未提供 /api/hierarchy，已由 /api/signals 的 scope 去重生成仅实例视图' },
        el('span', { class: 'tree-fallback-ico', html: icon('info', 12) }),
        el('span', { text: '仅实例（来自 scope 去重）' }),
      ));
    }
    // v0.36.0: flatten the visible tree into an array first (also used by the
    // keyboard handler / selection / virtual window).
    const flat = [];
    const walk = (sub, depth) => {
      flat.push({ node: sub.node, depth, open: sub.open, q });
      if (!sub.open) return;
      for (const ch of sub.children) walk(ch, depth + 1);
    };
    for (const sub of vis.roots) walk(sub, 0);
    this._vrows = flat;

    if (!this.top.length) {
      frag.appendChild(el('div', { class: 'tree-empty' },
        el('div', { class: 'tree-empty-ico', html: icon('layers', 22) }),
        el('div', { class: 'tree-empty-title', text: '没有可显示的层级' }),
        el('div', { class: 'tree-empty-sub', text: '本次运行没有索引到设计实例（/api/hierarchy 为空）。信号请从源码 token 拖拽、双击或 Ctrl+点击添加。' }),
      ));
    }

    const virtual = flat.length > this._vThreshold;
    this._vMode = virtual;
    this._vlist = null;
    this._vFirst = 0;
    this._vLast = 0;
    if (!virtual) {
      for (const r of flat) frag.appendChild(this._headRow(r.node, r.depth, r.open, q));
      this.root.appendChild(frag);
      this.root.scrollTop = scrollTop;
    } else {
      // notes stay in normal flow; rows live in an absolutely-positioned list
      // sized by spacers (top/bottom padding of the vlist = height of the rest)
      this.root.appendChild(frag);
      const rowH = this._vRowH;
      const cs = window.getComputedStyle(this.root);
      const padT = parseFloat(cs.paddingTop) || 0;
      let noteH = 0;
      for (const ch of Array.from(this.root.children)) noteH += ch.offsetHeight || 0;
      this._vBase = padT + noteH;
      const list = el('div', { class: 'tree-vlist' });
      list.style.position = 'relative';
      list.style.height = (flat.length * rowH) + 'px';
      this._vlist = list;
      this.root.appendChild(list);
      // clamp the preserved scroll to the new content height, then draw the window
      const maxScroll = Math.max(0, this._vBase + flat.length * rowH + (parseFloat(cs.paddingBottom) || 0) - this.root.clientHeight);
      this.root.scrollTop = Math.min(scrollTop, maxScroll);
      this._renderVWindow(this._vWindowFor(this.root.scrollTop), true);
    }
    this.root.dataset.visible = String(vis.count);
    if (virtual) this.root.dataset.virtual = '1';
    else delete this.root.dataset.virtual;
    if (this.addedIds.size) this.setAddedIds(this.addedIds);
  }

  /** Visible row window for a scroll offset: [first, last) with ±overscan. */
  _vWindowFor(scrollTop) {
    const n = this._vrows.length;
    const rowH = this._vRowH;
    const viewH = this.root.clientHeight || 320;
    const firstVisible = Math.floor((Math.max(0, scrollTop) - (this._vBase || 0)) / rowH);
    const first = Math.max(0, Math.min(Math.max(0, n - 1), firstVisible - this._vOverscan));
    const count = Math.ceil(viewH / rowH) + 2 * this._vOverscan + 2;
    const last = Math.min(n, first + count);
    return { first, last };
  }

  /** Rebuild only the rows of the virtual window inside .tree-vlist. */
  _renderVWindow(win, force = false) {
    if (!this._vMode || !this._vlist) return;
    const { first, last } = win || this._vWindowFor(this.root.scrollTop);
    if (!force && first === this._vFirst && last === this._vLast) return;
    this._vFirst = first;
    this._vLast = last;
    const list = this._vlist;
    clear(list);
    const rowH = this._vRowH;
    const q = this.query;
    const frag = document.createDocumentFragment();
    for (let i = first; i < last; i++) {
      const r = this._vrows[i];
      if (!r) continue;
      const head = this._headRow(r.node, r.depth, r.open, q);
      head.style.position = 'absolute';
      head.style.left = '0';
      head.style.right = '0';
      head.style.top = (i * rowH) + 'px';
      head.style.height = rowH + 'px';
      frag.appendChild(head);
    }
    list.appendChild(frag);
  }

  /** Scroll a row (flat index) into view in virtual mode. */
  _vScrollToIndex(idx) {
    if (!this._vMode || idx < 0) return;
    const rowH = this._vRowH;
    const top = (this._vBase || 0) + idx * rowH;
    const viewH = this.root.clientHeight || 320;
    const st = this.root.scrollTop;
    if (top < st || top + rowH > st + viewH) {
      this.root.scrollTop = Math.max(0, top - Math.floor(viewH / 2) + Math.floor(rowH / 2));
    }
    this._renderVWindow(this._vWindowFor(this.root.scrollTop), true);
  }

  /** Toggle is-selected on the currently rendered rows (virtual window update). */
  _applySelectedClasses() {
    const sel = this.selectedPath;
    for (const head of this.root.querySelectorAll('.tree-scope-head')) {
      const on = head.dataset.path === sel;
      head.classList.toggle('is-selected', on);
      head.setAttribute('aria-selected', on ? 'true' : 'false');
    }
  }
}

export default HierarchyTree;
