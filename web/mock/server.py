#!/usr/bin/env python3
"""WaveBridge mock backend — a pure-stdlib implementation of docs/CONTRACT.md §4.

Serves the real web/ front-end and the /api/* endpoints from fixtures.json.
It exists so the viewer can be developed and tested before the Python backend
is ready, and stays useful for demos / front-end regression tests.

    python web/mock/server.py                 # http://127.0.0.1:8766
    python web/mock/server.py --port 8765     # take over the default viewer port

It is NOT the production server: /api/gtkwave only writes a .gtkw file and
never launches a GUI.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import tempfile
import threading
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB_ROOT = HERE.parent
DEFAULT_FIXTURES = HERE / "fixtures.json"

ERR_RE = re.compile(r"error|fatal|fail|warning|warn", re.IGNORECASE)


class State:
    fixtures: dict
    fixtures_path: Path
    max_changes: int
    quiet: bool = False
    lock = threading.Lock()

    # derived at startup -------------------------------------------------
    series: dict
    signal_ids: list
    signal_by_id: dict
    raw_log: list


STATE = State()


def detect_gtkwave():
    candidates = [
        os.environ.get("WAVEBRIDGE_GTKWAVE", ""),
        r"D:\program\iverilog\gtkwave\bin\gtkwave.exe",
        r"C:\Program Files\GTKWave\bin\gtkwave.exe",
        "/usr/bin/gtkwave",
        "/usr/local/bin/gtkwave",
        "/opt/homebrew/bin/gtkwave",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


# ---------------------------------------------------------------------------
# Wave helpers (mirror the backend semantics in docs/CONTRACT.md §4)
# ---------------------------------------------------------------------------
def _int(val, default=None):
    try:
        return int(str(val))
    except (TypeError, ValueError):
        return default


def window_series(series, start, end):
    """Changes in (start, end], with the value effective at `start` as item 0.

    Contract: if the last change before/at start is t0 <= start, the first item
    is [t0, value]; otherwise [start, initial value].
    """
    prior = None
    out = []
    for t, v in series:
        if t <= start:
            prior = (t, v)
            continue
        if t <= end:
            out.append([t, v])
        else:
            break
    if prior is not None:
        out.insert(0, [prior[0], prior[1]])
    elif series:
        out.insert(0, [start, series[0][1]])
    return out


def value_at(series, t):
    if not series:
        return None
    val = series[0][1]
    for tt, vv in series:
        if tt <= t:
            val = vv
        else:
            break
    return val


def parse_ids(qs):
    raw = (qs.get("ids") or [""])[0]
    if not raw:
        return []
    return [x for x in raw.split(",") if x != ""]


def filter_signals(signals, q):
    if not q:
        return list(signals)
    needle = q.lower()
    return [s for s in signals if needle in s["path"].lower() or needle in s["name"].lower()]


# ---------------------------------------------------------------------------
# API handlers
# ---------------------------------------------------------------------------
def api_session(qs):
    f = STATE.fixtures
    return 200, {
        "ok": True,
        "run": f["run"],
        "wave": f["wave"],
        "sources": [{"path": s["path"], "language": s["language"], "title": s["title"]} for s in f["sources"]],
        "log": {"path": f["log"]["path"], "lines": f["log"]["total_lines"]},
    }


def api_signals(qs):
    f = STATE.fixtures
    q = (qs.get("q") or [""])[0]
    hits = filter_signals(f["signals"], q)
    return 200, {"ok": True, "count": len(hits), "total": len(f["signals"]), "signals": hits}


def api_source_index(qs):
    f = STATE.fixtures
    file = (qs.get("file") or [""])[0]
    if not file:
        return 400, {"ok": False, "error": "missing file parameter"}
    idx = f["index"].get(file)
    if idx is None:
        if any(s["path"] == file for s in f["sources"]):
            return 200, {"ok": True, "file": file, "language": "systemverilog", "tokens": []}
        return 404, {"ok": False, "error": f"unknown source file: {file}"}
    return 200, idx


def api_code(qs):
    f = STATE.fixtures
    file = (qs.get("file") or [""])[0]
    if not file:
        return 400, {"ok": False, "error": "missing file parameter"}
    for s in f["sources"]:
        if s["path"] == file:
            text = s["text"]
            return 200, {"ok": True, "file": file, "language": s["language"], "text": text,
                         "lines": len(text.split("\n"))}
    return 404, {"ok": False, "error": f"source not found: {file}"}


def api_changes(qs):
    f = STATE.fixtures
    wave = f["wave"]
    ids = parse_ids(qs)
    start = _int((qs.get("start") or [""])[0], wave["start"])
    end = _int((qs.get("end") or [""])[0], wave["end"])
    mx = _int((qs.get("max") or [""])[0], 500000)
    if start is None or end is None or mx is None:
        return 400, {"ok": False, "error": "start/end/max must be integers"}
    if end < start:
        return 400, {"ok": False, "error": "end must be >= start"}
    mx = min(mx, STATE.max_changes) if STATE.max_changes else mx
    if mx <= 0:
        mx = 500000
    series_out = {}
    total = 0
    for sid in ids:
        raw = STATE.series.get(sid)
        if raw is None:
            continue
        w = window_series(raw, start, end)
        series_out[sid] = w
        total += len(w)
    if total > mx:
        return 413, {"ok": False, "code": "too_many_changes",
                     "error": f"too many changes in window ({total} > max {mx}); zoom in"}
    return 200, {"ok": True, "start": start, "end": end, "timescale": wave["timescale"],
                 "series": series_out, "truncated": False}


def api_value(qs):
    f = STATE.fixtures
    ids = parse_ids(qs)
    t = _int((qs.get("t") or [""])[0], None)
    if t is None:
        return 400, {"ok": False, "error": "missing integer t"}
    values = {}
    for sid in ids:
        raw = STATE.series.get(sid)
        if raw is None:
            continue
        values[sid] = value_at(raw, t)
    return 200, {"ok": True, "t": t, "values": values}


def api_sample(body):
    f = STATE.fixtures
    ids = body.get("ids") or []
    times = body.get("times") or []
    if not isinstance(ids, list) or not isinstance(times, list):
        return 400, {"ok": False, "error": "ids and times must be arrays"}
    times = [_int(t, 0) for t in times]
    values = {}
    for sid in ids:
        raw = STATE.series.get(sid)
        if raw is None:
            continue
        values[sid] = [value_at(raw, t) for t in times]
    return 200, {"ok": True, "times": times, "values": values}


def api_stats(qs):
    f = STATE.fixtures
    wave = f["wave"]
    ids = parse_ids(qs)
    start = _int((qs.get("start") or [""])[0], wave["start"])
    end = _int((qs.get("end") or [""])[0], wave["end"])
    if start is None or end is None or end < start:
        return 400, {"ok": False, "error": "invalid start/end"}
    stats = {}
    for sid in ids:
        raw = STATE.series.get(sid)
        if raw is None:
            continue
        sig = STATE.signal_by_id[sid]
        w = window_series(raw, start, end)
        # transitions happen when a new value appears for start < t <= end
        trans = 0
        for i in range(1, len(w)):
            if w[i][1] != w[i - 1][1] and w[i][0] > start:
                trans += 1
        vals = [v for _, v in w]
        has_x = any(("x" in v) or ("z" in v) for v in vals)
        nums = []
        if not has_x:
            for v in vals:
                try:
                    nums.append(int(v, 2))
                except ValueError:
                    has_x = True
                    break
        stats[sid] = {
            "id": sid, "width": sig["width"],
            "transitions": trans,
            "min": min(nums) if nums else None,
            "max": max(nums) if nums else None,
            "has_x": has_x,
            "first": vals[0] if vals else None,
            "last": vals[-1] if vals else None,
            "touched": trans > 0,
        }
    return 200, {"ok": True, "stats": stats}


def api_log(qs):
    f = STATE.fixtures
    log = f["log"]
    tail = _int((qs.get("tail") or [""])[0], 300) or 300
    grep = (qs.get("grep") or [""])[0]
    errors_only = (qs.get("errors_only") or ["0"])[0] in ("1", "true", "True", "yes")
    all_lines = log["lines"]
    tail_lines = all_lines[-max(tail, 0):] if tail > 0 else []
    flagged = {e["n"] for e in log["errors"]}
    # flagged entries within the returned tail
    errors = [{"n": ln["n"], "text": ln["text"]} for ln in tail_lines if ln["n"] in flagged]
    lines = tail_lines
    if errors_only:
        lines = [ln for ln in lines if ln["n"] in flagged]
    if grep:
        needle = grep.lower()
        lines = [ln for ln in lines if needle in ln["text"].lower()]
    return 200, {"ok": True, "path": log["path"], "total_lines": log["total_lines"],
                 "lines": lines, "uvm": log["uvm"], "errors": errors}


def api_gtkwave(body):
    f = STATE.fixtures
    ids = body.get("ids") or []
    launch = bool(body.get("launch", False))
    if not isinstance(ids, list):
        return 400, {"ok": False, "error": "ids must be an array"}
    known = [i for i in ids if i in STATE.signal_by_id]
    lines = [
        f"[dumpfile] \"{f['wave']['file']}\"",
        f"[timestart] {f['wave']['start']}",
        f"[timestop] {f['wave']['end']}",
        "# WaveBridge mock export — signal selection:",
    ]
    for sid in known:
        lines.append(f"@{sid} {STATE.signal_by_id[sid]['path']}")
    run_dir = Path(tempfile.gettempdir()) / "wavebridge-mock-run"
    run_dir.mkdir(parents=True, exist_ok=True)
    out = run_dir / "wave.gtkw"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    gtkw = detect_gtkwave()
    return 200, {"ok": True, "gtkw": "wave.gtkw", "launched": False, "gtkwave": gtkw,
                 "path": str(out), "requested_launch": launch, "mock": True}


POST_ROUTES = {
    "/api/wave/sample": api_sample,
    "/api/gtkwave": api_gtkwave,
}

GET_ROUTES = {
    "/api/session": api_session,
    "/api/signals": api_signals,
    "/api/source-index": api_source_index,
    "/api/code": api_code,
    "/api/wave/changes": api_changes,
    "/api/wave/value": api_value,
    "/api/wave/stats": api_stats,
    "/api/log": api_log,
}


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "WaveBridgeMock/0.1"
    protocol_version = "HTTP/1.1"

    # -- helpers ---------------------------------------------------------
    def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature
        if not STATE.quiet:
            sys.stderr.write("[mock] %s %s\n" % (self.address_string(), fmt % args))

    def _send_bytes(self, status, body, content_type, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-WaveBridge-Mock", "1")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_file(self, path: Path):
        try:
            data = path.read_bytes()
        except OSError:
            self._send_bytes(404, b"not found", "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        if path.suffix == ".js":
            ctype = "text/javascript; charset=utf-8"
        self._send_bytes(200, data, ctype)

    def _static_path(self, urlpath):
        """Map a URL path onto web/ following docs/CONTRACT.md §4."""
        if urlpath in ("/", "/index.html"):
            return WEB_ROOT / "index.html"
        if urlpath == "/app.js":
            return WEB_ROOT / "app.js"
        if urlpath == "/style.css":
            return WEB_ROOT / "style.css"
        if urlpath == "/favicon.ico":
            return WEB_ROOT / "favicon.ico"
        if urlpath == "/favicon.svg":
            return WEB_ROOT / "favicon.svg"
        # /web/<rel> → web/<rel>; /src/<rel> is accepted as a convenience alias
        for prefix, base in (("/web/", WEB_ROOT), ("/src/", WEB_ROOT / "src")):
            if urlpath.startswith(prefix):
                rel = urllib.parse.unquote(urlpath[len(prefix):])
                if not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel:
                    return None
                target = (base / rel).resolve()
                try:
                    target.relative_to(base.resolve())
                except ValueError:
                    return None
                if target.is_file():
                    return target
                return None
        return None

    # -- methods ---------------------------------------------------------
    def do_GET(self):  # noqa: N802
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path.startswith("/api/"):
                handler = GET_ROUTES.get(path)
                if handler is None:
                    self._send_json(404, {"ok": False, "error": f"unknown API endpoint: {path}"})
                    return
                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                with STATE.lock:
                    status, payload = handler(qs)
                self._send_json(status, payload)
                return
            if path == "/api":
                self._send_json(200, {"ok": True, "service": "WaveBridge mock", "endpoints": sorted(GET_ROUTES)})
                return
            target = self._static_path(path)
            if target is None:
                self._send_bytes(404, b"not found", "text/plain; charset=utf-8")
                return
            self._send_file(target)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001 - mock server should explain itself
            self._send_json(500, {"ok": False, "error": f"mock server error: {exc}"})

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_POST(self):  # noqa: N802
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            handler = POST_ROUTES.get(path)
            if handler is None:
                self._send_json(404, {"ok": False, "error": f"unknown API endpoint: {path}"})
                return
            length = _int(self.headers.get("Content-Length", "0"), 0) or 0
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except (ValueError, UnicodeDecodeError):
                self._send_json(400, {"ok": False, "error": "invalid JSON body"})
                return
            if not isinstance(body, dict):
                self._send_json(400, {"ok": False, "error": "JSON body must be an object"})
                return
            with STATE.lock:
                status, payload = handler(body)
            self._send_json(status, payload)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            self._send_json(500, {"ok": False, "error": f"mock server error: {exc}"})


def load_state(fixtures_path: Path, max_changes: int = 500000):
    with open(fixtures_path, "r", encoding="utf-8") as fh:
        f = json.load(fh)
    STATE.fixtures = f
    STATE.fixtures_path = fixtures_path
    STATE.max_changes = max_changes
    STATE.signal_ids = [s["id"] for s in f["signals"]]
    STATE.signal_by_id = {s["id"]: s for s in f["signals"]}
    # fixtures store series by signal path; the API is keyed by short VCD id
    STATE.series = {s["id"]: f["series"][s["path"]] for s in f["signals"]}
    STATE.raw_log = f["log"]["lines"]


def main(argv=None):
    ap = argparse.ArgumentParser(description="WaveBridge mock backend (stdlib only)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8766, help="default 8766 (the real viewer uses 8765)")
    ap.add_argument("--fixtures", default=str(DEFAULT_FIXTURES))
    ap.add_argument("--max-changes", type=int, default=500000,
                    help="server-side cap overriding the client max (for 413 testing)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    STATE.quiet = args.quiet
    load_state(Path(args.fixtures), args.max_changes)
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("image/svg+xml", ".svg")
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    print("=" * 62)
    print(" WaveBridge mock viewer")
    print(f"   URL      : http://{args.host}:{args.port}/")
    print(f"   fixtures : {args.fixtures}")
    print(f"   signals  : {len(STATE.signal_ids)}"
          f"   waveform : {STATE.fixtures['wave']['start']}..{STATE.fixtures['wave']['end']} "
          f"{STATE.fixtures['wave']['timescale']['text']}")
    print("   stop     : Ctrl+C")
    print("=" * 62)
    sys.stdout.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[mock] shutting down")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
