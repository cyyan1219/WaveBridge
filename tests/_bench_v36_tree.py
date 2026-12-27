# -*- coding: utf-8 -*-
"""v0.36 tree benchmark: measure the hierarchy panel on a live coremark_full viewer.

    python tests/_bench_v36_tree.py --port 8891 [--json out.json]

Measures (inside the page, performance.now):
  * expandAll()                    — flatten + render all 739 instance rows
  * setQuery(q) for a/d/core/uart/zzz/''   — full-text search over instances
  * DOM node count / row count / innerHTML size after expand + after each query
  * a single toggle (collapse + expand)
Prints one JSON line (median over 3 rounds for the timing fields).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys


def measure(page):
    return page.evaluate("""() => {
      const t = window.__wavebridge.app.tree;
      const root = document.getElementById('tree-root');
      t.collapseAll();
      const t0 = performance.now();
      t.expandAll();
      const tExpand = performance.now() - t0;
      const afterExpand = { rows: root.querySelectorAll('.tree-scope-head').length,
                            nodes: root.querySelectorAll('*').length,
                            html: root.innerHTML.length,
                            scrollHeight: root.scrollHeight,
                            virtual: root.dataset.virtual || '' };
      const qs = {};
      for (const q of ['a', 'd', 'core', 'uart', 'zzz', '']) {
        const q0 = performance.now();
        t.search.value = q;
        t.setQuery(q);
        qs[q] = { ms: Math.round((performance.now() - q0) * 10) / 10,
                  rows: root.querySelectorAll('.tree-scope-head').length,
                  nodes: root.querySelectorAll('*').length };
      }
      return { tExpand: Math.round(tExpand * 10) / 10, afterExpand, qs };
    }""")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--json", default="")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--browser", default=r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    out = {"port": args.port, "rounds": args.rounds}
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True, executable_path=args.browser)
        page = b.new_context(viewport={"width": 1600, "height": 960}).new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)[:200]))
        page.goto("http://127.0.0.1:%d/" % args.port, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=240000)
        page.wait_for_timeout(800)
        out["signals"] = page.evaluate("() => window.__wavebridge.app.signalList.length")
        out["instances"] = page.evaluate("() => window.__wavebridge.app.tree.instances.length")
        out["version"] = page.evaluate("() => (document.getElementById('app-version')||{}).textContent")
        rounds = []
        for _ in range(args.rounds):
            rounds.append(measure(page))
            page.wait_for_timeout(250)
        out["rounds_raw"] = rounds
        out["expand_ms"] = {
            "median": round(statistics.median([r["tExpand"] for r in rounds]), 1),
            "all": [r["tExpand"] for r in rounds],
        }
        out["after_expand"] = rounds[-1]["afterExpand"]
        out["query_ms"] = {}
        out["query_nodes"] = {}
        out["query_rows"] = {}
        for q in ("a", "d", "core", "uart", "zzz", ""):
            out["query_ms"][q] = {
                "median": round(statistics.median([r["qs"][q]["ms"] for r in rounds]), 1),
                "all": [r["qs"][q]["ms"] for r in rounds],
            }
            out["query_nodes"][q] = rounds[-1]["qs"][q]["nodes"]
            out["query_rows"][q] = rounds[-1]["qs"][q]["rows"]
        out["page_errors"] = errs[:5]
        b.close()
    text = json.dumps(out, ensure_ascii=False)
    print(text, flush=True)
    if args.json:
        open(args.json, "w", encoding="utf-8").write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
