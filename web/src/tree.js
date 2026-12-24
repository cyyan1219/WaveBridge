// WaveBridge viewer — hierarchy (scope) tree built from /api/signals.
// Collapsible scopes, live search with match highlighting, drag to waveform,
// double-click to add, click to highlight / jump to source.
import { el, clear, icon, escapeHtml } from './util.js';

/** Build scope nodes from signals. Each node: {kind:'scope', name, path, children[], count, hasSignal} */
function buildTree(signals) {
  const root = { kind: 'scope', name: '', path: '', depth: -1, children: [], count: 0 };
  const scopeMap = new Map([['', root]]);
  const ensureScope = (scopePath) => {
    if (scopeMap.has(scopePath)) return scopeMap.get(scopePath);
    const parts = scopePath.split('.');
    const name = parts[parts.length - 1];
    const parentPath = parts.slice(0, -1).join('.');
    const parent = ensureScope(parentPath);
    const node = { kind: 'scope', name, path: scopePath, depth: parent.depth + 1, children: [], count: 0 };
    parent.children.push(node);
    scopeMap.set(scopePath, node);
    return node;
  };
  for (const sig of signals) {
    const scopePath = sig.scope != null ? sig.scope : String(sig.path || '').split('.').slice(0, -1).join('.');
    const scope = ensureScope(scopePath || '');
    const leaf = {
      kind: 'signal', name: sig.name || String(sig.path || '').split('.').pop(), path: sig.path,
      scope: scopePath, depth: scope.depth + 1, sig,
    };
    scope.children.push(leaf);
  }
  // scopes first, then signals; both alphabetical for predictability
  for (const sc of scopeMap.values()) {
    sc.children.sort((a, b) => {
      if (a.kind !== b.kind) return a.kind === 'scope' ? -1 : 1;
      return a.name.localeCompare(b.name, 'en', { numeric: true });
    });
    for (const ch of sc.children) {
      if (ch.kind === 'scope') sc.count += ch.count;
      else sc.count += 1;
    }
  }
  return root;
}

/** Split `text` at case-insensitive occurrences of `q` into safe DOM nodes. */
function highlightedText(text, q) {
  if (!q) return [document.createTextNode(text)];
  const out = [];
  const lower = text.toLowerCase();
  const needle = q.toLowerCase();
  let i = 0;
  while (i < text.length) {
    const at = lower.indexOf(needle, i);
    if (at < 0) {
      out.push(document.createTextNode(text.slice(i)));
      break;
    }
    if (at > i) out.push(document.createTextNode(text.slice(i, at)));
    out.push(el('mark', { class: 'tree-hit', text: text.slice(at, at + needle.length) }));
    i = at + needle.length;
  }
  return out;
}

export class SignalTree {
  /**
   * @param {{root:HTMLElement, search:HTMLInputElement, countEl?:HTMLElement,
   *          onAdd:(sig:any, src:string)=>void, onSelect?:(sig:any|null)=>void,
   *          onJump?:(sig:any)=>void}} opts
   */
  constructor({ root, search, countEl, onAdd, onAddMany, onSelect, onJump }) {
    this.root = root;
    this.search = search;
    this.countEl = countEl;
    this.onAdd = onAdd || (() => {});
    // Called by the per-scope "+" button: (signalsOfScope, scopePath).
    // (Was previously read from `this.onAddMany` without being stored, so the
    // "+" button silently did nothing.)
    this.onAddMany = onAddMany || (() => {});
    this.onSelect = onSelect || (() => {});
    this.onJump = onJump || (() => {});
    this.signals = [];
    this.byPath = new Map();
    this.tree = null;
    this.expanded = new Set();
    this.addedIds = new Set();
    this.selectedId = null;
    this.flashId = null;
    this.query = '';
    this._searchTimer = 0;
    this._bind();
  }

  _bind() {
    this.root.addEventListener('click', (ev) => {
      const scopeRow = ev.target.closest('.tree-scope-head');
      if (scopeRow) {
        this.toggleScope(scopeRow.dataset.path);
        return;
      }
      const sigRow = ev.target.closest('.tree-sig');
      if (sigRow) {
        const sig = this.byPath.get(sigRow.dataset.path);
        if (!sig) return;
        this.select(sig.id, true);
      }
    });
    this.root.addEventListener('dblclick', (ev) => {
      const sigRow = ev.target.closest('.tree-sig');
      if (!sigRow) return;
      ev.preventDefault();
      // avoid the dblclick text selection
      const sel = window.getSelection && window.getSelection();
      if (sel && sel.removeAllRanges) sel.removeAllRanges();
      const sig = this.byPath.get(sigRow.dataset.path);
      if (sig) this.onAdd(sig, 'tree');
    });
    this.root.addEventListener('keydown', (ev) => {
      const sigRow = ev.target.closest('.tree-sig');
      const scopeRow = ev.target.closest('.tree-scope-head');
      if (scopeRow && (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'ArrowRight' || ev.key === 'ArrowLeft')) {
        ev.preventDefault();
        this.toggleScope(scopeRow.dataset.path);
        return;
      }
      if (!sigRow) return;
      const sig = this.byPath.get(sigRow.dataset.path);
      if (!sig) return;
      if (ev.key === 'Enter') {
        ev.preventDefault();
        if (ev.ctrlKey || ev.metaKey) this.onAdd(sig, 'tree');
        else this.select(sig.id, true);
      } else if (ev.key === ' ') {
        ev.preventDefault();
        this.onAdd(sig, 'tree');
      }
    });
    this.root.addEventListener('dragstart', (ev) => {
      const sigRow = ev.target.closest && ev.target.closest('.tree-sig');
      if (!sigRow) return;
      const sig = this.byPath.get(sigRow.dataset.path);
      if (!sig) return;
      const payload = {
        type: 'wavebridge-signal', ids: [sig.id], path: sig.path, name: sig.name, width: sig.width, src: 'tree',
      };
      try {
        ev.dataTransfer.setData('application/x-wavebridge-signal', JSON.stringify(payload));
        ev.dataTransfer.setData('text/plain', sig.path);
        ev.dataTransfer.effectAllowed = 'copy';
      } catch {
        /* IE-style dataTransfer is not a concern */
      }
      sigRow.classList.add('is-dragging');
      this.onDragStart && this.onDragStart(sig, ev);
    });
    this.root.addEventListener('dragend', () => {
      for (const n of this.root.querySelectorAll('.is-dragging')) n.classList.remove('is-dragging');
    });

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
          // add the first visible match on Enter when it is unambiguous
          const first = this.root.querySelector('.tree-sig');
          if (first) {
            const sig = this.byPath.get(first.dataset.path);
            if (sig) {
              if (ev.ctrlKey || ev.metaKey) this.onAdd(sig, 'tree');
              else this.select(sig.id, true);
            }
          }
        }
      });
    }
  }

  /** @param {Array} signals full signal list from /api/signals */
  setSignals(signals) {
    this.signals = (signals || []).slice();
    this.byPath = new Map(this.signals.map((s) => [s.path, s]));
    this.tree = buildTree(this.signals);
    // default: top-level scopes and those directly containing signals are open
    this.expanded = new Set();
    if (this.tree) {
      for (const sc of this.tree.children) {
        if (sc.kind === 'scope') this.expanded.add(sc.path);
      }
    }
    this.render();
  }

  toggleScope(path) {
    if (!path) return;
    if (this.expanded.has(path)) this.expanded.delete(path);
    else this.expanded.add(path);
    this.render({ preserveScroll: true });
  }

  expandTo(scopePath) {
    if (!scopePath) return false;
    const parts = scopePath.split('.');
    let changed = false;
    for (let i = 1; i <= parts.length; i++) {
      const p = parts.slice(0, i).join('.');
      if (!this.expanded.has(p)) {
        this.expanded.add(p);
        changed = true;
      }
    }
    return changed;
  }

  expandAll() {
    const walk = (node) => {
      for (const ch of node.children) {
        if (ch.kind === 'scope') {
          this.expanded.add(ch.path);
          walk(ch);
        }
      }
    };
    if (this.tree) walk(this.tree);
    this.render({ preserveScroll: true });
  }

  collapseAll() {
    this.expanded = new Set();
    this.render({ preserveScroll: true });
  }

  setQuery(q) {
    this.query = String(q || '').trim();
    this.render();
  }

  setAddedIds(ids) {
    this.addedIds = ids instanceof Set ? ids : new Set(ids || []);
    for (const row of this.root.querySelectorAll('.tree-sig')) {
      const sig = this.byPath.get(row.dataset.path);
      if (sig) row.classList.toggle('is-added', this.addedIds.has(sig.id));
    }
    this._updateCount();
  }

  /** Highlight a signal row (does not scroll); returns the row element. */
  select(id, scroll = false) {
    this.selectedId = id || null;
    let hit = null;
    for (const row of this.root.querySelectorAll('.tree-sig')) {
      const on = row.dataset.id === id;
      row.classList.toggle('is-selected', on);
      row.setAttribute('aria-selected', on ? 'true' : 'false');
      if (on) hit = row;
    }
    if (hit && scroll) hit.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    const sig = this.signals.find((s) => s.id === id) || null;
    this.onSelect(sig);
    return hit;
  }

  /** Scroll to the first tree row whose path is in `paths` and flash it. */
  flashPaths(paths) {
    const ids = [];
    const want = new Set(paths || []);
    for (const s of this.signals) if (want.has(s.id)) ids.push(s.id);
    if (!ids.length) return false;
    const firstSig = this.signals.find((s) => s.id === ids[0]);
    const changed = this.expandTo(firstSig.scope || '');
    this.selectedId = ids[0];
    if (changed || this.query) {
      if (this.query) {
        // search mode may hide it; clear search so the node is visible
        this.query = '';
        if (this.search) this.search.value = '';
      }
      this.render();
    }
    let hit = null;
    for (const row of this.root.querySelectorAll('.tree-sig')) {
      const on = ids.includes(row.dataset.id);
      row.classList.toggle('is-selected', on);
      if (on && !hit) hit = row;
    }
    if (hit) {
      hit.scrollIntoView({ block: 'center', behavior: 'smooth' });
      hit.classList.remove('is-flash');
      void hit.offsetWidth;
      hit.classList.add('is-flash');
      clearTimeout(this._flashTimer);
      this._flashTimer = setTimeout(() => hit.classList.remove('is-flash'), 1500);
    }
    return true;
  }

  _matches(sig) {
    if (!this.query) return true;
    const q = this.query.toLowerCase();
    return sig.path.toLowerCase().includes(q) || String(sig.name).toLowerCase().includes(q);
  }

  _updateCount(matchCount = null) {
    if (!this.countEl) return;
    const total = this.signals.length;
    if (this.query) {
      const m = matchCount == null ? this.signals.filter((s) => this._matches(s)).length : matchCount;
      this.countEl.textContent = m === total ? `${total} 个信号` : `${m} / ${total} 个信号`;
    } else {
      this.countEl.textContent = `${total} 个信号`;
    }
  }

  render({ preserveScroll = false } = {}) {
    const scrollTop = preserveScroll ? this.root.scrollTop : 0;
    clear(this.root);
    if (!this.tree) return;
    const q = this.query;
    const matching = q ? this.signals.filter((s) => this._matches(s)) : null;
    this._updateCount(matching ? matching.length : null);

    if (q && matching.length === 0) {
      this.root.appendChild(el('div', { class: 'tree-empty' },
        el('div', { class: 'tree-empty-ico', html: icon('search', 22) }),
        el('div', { class: 'tree-empty-title', text: '没有匹配的信号' }),
        el('div', { class: 'tree-empty-sub', text: `未找到包含 “${q}” 的信号路径或名称` }),
        el('button', {
          class: 'btn btn-soft btn-sm', type: 'button', text: '清除搜索',
          on: { click: () => { if (this.search) this.search.value = ''; this.setQuery(''); } },
        }),
      ));
      return;
    }

    let visibleCount = 0;
    const frag = document.createDocumentFragment();

    const signalRow = (sig, depth) => {
      const row = el('div', {
        class: `tree-sig${this.addedIds.has(sig.id) ? ' is-added' : ''}${this.selectedId === sig.id ? ' is-selected' : ''}`,
        attrs: {
          role: 'treeitem', tabindex: '0', draggable: 'true',
          'aria-selected': this.selectedId === sig.id ? 'true' : 'false',
          'aria-label': `${sig.path}, ${sig.width} bit`,
        },
        dataset: { id: sig.id, path: sig.path, width: String(sig.width), depth: String(depth) },
        style: { paddingLeft: `${10 + depth * 14}px` },
        title: `${sig.path}  ·  ${sig.width} bit${sig.direction ? `  ·  ${sig.direction}` : ''}\n拖拽到波形区，或双击添加`,
      },
        el('span', { class: 'tree-indent' }),
        el('span', { class: `tree-sig-ico${sig.width > 1 ? ' is-bus' : ''}`, html: icon(sig.width > 1 ? 'bus' : 'pulse', 12) }),
        el('span', { class: 'tree-sig-name' }, ...highlightedText(sig.name, q)),
        sig.width > 1 ? el('span', { class: 'tree-sig-range', text: `[${sig.msb ?? sig.width - 1}:${sig.lsb ?? 0}]` }) : null,
        el('span', { class: 'tree-sig-w', text: `${sig.width}` }),
        this.addedIds.has(sig.id) ? el('span', { class: 'tree-added-dot', attrs: { title: '已添加到波形' } }) : null,
      );
      visibleCount++;
      return row;
    };

    const walk = (node) => {
      for (const ch of node.children) {
        if (ch.kind === 'signal') {
          if (!q || this._matches(ch.sig)) frag.appendChild(signalRow(ch.sig, ch.depth));
          continue;
        }
        // scope: count matching signals in its subtree
        let matchCount = ch.count;
        if (q) {
          const prefix = ch.path + '.';
          matchCount = matching.filter((s) => s.path === ch.path || s.path.startsWith(prefix) || s.scope === ch.path).length;
          if (matchCount === 0) continue;
        }
        const open = q ? true : this.expanded.has(ch.path);
        const depth = ch.depth;
        const head = el('div', {
          class: `tree-scope-head${open ? ' is-open' : ''}`, role: 'button', tabindex: '0',
          attrs: { 'aria-expanded': open ? 'true' : 'false', 'aria-label': `scope ${ch.path}, ${matchCount} 个信号` },
          dataset: { path: ch.path },
          style: { paddingLeft: `${8 + depth * 14}px` },
          title: `${ch.path}  ·  ${matchCount} 个信号`,
        },
          el('span', { class: 'tree-chevron', html: icon('chevron', 11) }),
          el('span', { class: 'tree-scope-ico', html: icon('folder', 13) }),
          el('span', { class: 'tree-scope-name' }, ...highlightedText(ch.name || ch.path, q)),
          el('span', { class: 'tree-scope-count', text: String(matchCount) }),
          el('span', { class: 'tree-scope-actions' },
            el('button', {
              class: 'tree-mini', type: 'button', title: `添加 ${ch.path} 下全部信号`, 'aria-label': `添加 ${ch.path} 下全部信号`,
              html: icon('plus', 11),
              on: {
                click: (ev) => {
                  ev.stopPropagation();
                  const prefix = ch.path + '.';
                  const all = this.signals.filter((s) => s.path.startsWith(prefix) || s.scope === ch.path);
                  if (all.length) this.onAddMany && this.onAddMany(all, ch.path);
                },
              },
            }),
          ),
        );
        head.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            this.toggleScope(ch.path);
          }
        });
        frag.appendChild(head);
        if (open) walk(ch);
      }
    };
    walk(this.tree);
    this.root.appendChild(frag);
    this.root.scrollTop = scrollTop;
    this.root.dataset.visible = String(visibleCount);
  }
}
