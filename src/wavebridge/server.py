"""WaveBridge viewer HTTP server (stdlib only).

Serves the offline web viewer from ``web/`` and the JSON API described in
``docs/CONTRACT.md``.  Launch with::

    wavebridge view <run_dir> [--port 8765] [--no-browser]

The MCP server reuses :class:`RunSession` for the same run directory.
"""

from __future__ import annotations

import io
import json
import mimetypes
import os
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .adapters import find_tool, launch_gtkwave, probe_tools, write_gtkw
from .paths import safe_join, web_dir
from .session import RunSession, SessionError
from .vcd import VcdError

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".map": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}
STATIC_EXTS = set(MIME.keys())



def _term_mgr():
    """Lazy singleton terminal manager (see wavebridge.term)."""
    from .term import get_manager
    return get_manager()



def _decimate_events(ev, budget: int):
    """Bucket-wise overview of a change list: first + last value per bucket."""
    n = len(ev)
    if n <= budget or budget <= 0:
        return ev
    bucket = (n + budget - 1) // budget
    out = []
    a = 0
    while a < n:
        b = min(a + bucket, n)
        v_first = ev[a][1]
        out.append([ev[a][0], v_first])
        if b - 1 > a:
            v_last = ev[b - 1][1]
            if v_last != v_first:
                out.append([ev[b - 1][0], v_last])
        a = b
    return out


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class BootTracker:
    """v0.29.0 — observable load pipeline for the startup progress overlay.

    ``/api/boot`` returns a snapshot immediately; the first call starts a
    background thread that warms the session exactly like the old blocking
    ``/api/session`` did (waveform → source index → signal table), publishing a
    stage / percentage / detail as it goes.  ``/api/session`` waits for the
    same thread and then returns the payload, so every existing client keeps
    working unchanged.
    """

    def __init__(self, server):
        self.server = server
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._session_id = None
        self._state = self._fresh_state()

    @staticmethod
    def _fresh_state() -> dict:
        return {"stage": "idle", "text": "正在启动…", "progress": 0, "done": False,
                "error": None, "detail": "", "started": time.time(), "elapsed": 0.0,
                "signals": 0, "engine": "", "stages": ["idle"]}

    def reset(self) -> None:
        with self._lock:
            self._session_id = None
            self._thread = None
            self._state = self._fresh_state()

    def snapshot(self) -> dict:
        with self._lock:
            s = dict(self._state)
        s["elapsed"] = round(max(0.0, time.time() - float(s.get("started") or time.time())), 2)
        return s

    def _set(self, stage: str = "", text: str = "", progress: Optional[float] = None,
             detail: Optional[str] = None, done: Optional[bool] = None, error: Optional[str] = None) -> None:
        with self._lock:
            if stage:
                self._state["stage"] = stage
                # v0.33.0: keep a stage history — a fast (cached) open can pass
                # index/payload in <100 ms, too quick for a UI poll to observe.
                hist = self._state.setdefault("stages", ["idle"])
                if not hist or hist[-1] != stage:
                    hist.append(stage)
            if text:
                self._state["text"] = text
            if progress is not None:
                self._state["progress"] = max(0, min(100, int(round(progress))))
            if detail is not None:
                self._state["detail"] = detail
            if done is not None:
                self._state["done"] = bool(done)
            if error is not None:
                self._state["error"] = error

    def start(self) -> None:
        s = self.server.session
        with self._lock:
            if self._thread is not None and self._session_id == id(s):
                return
            self._session_id = id(s)
            self._state = self._fresh_state()
            self._state.update(stage="project", text="正在读取项目…", progress=4)
            th = threading.Thread(target=self._run, args=(s, id(s)), daemon=True, name="wb-boot")
            self._thread = th
            th.start()

    def wait(self, timeout: Optional[float] = None) -> Tuple[bool, dict]:
        self.start()
        with self._lock:
            th = self._thread
        if th is not None:
            th.join(timeout)
        with self._lock:
            st = dict(self._state)
            done = bool(st.get("done"))
        return done, st

    def _run(self, s: RunSession, sid: int) -> None:
        try:
            t0 = time.time()
            self._set("project", "正在读取项目…", 4)
            if not getattr(s, "_wave_loaded", False):
                self._set("wave", "正在载入波形…", 10)
                box: dict = {}

                def _load() -> None:
                    try:
                        box["w"] = s.wave
                    except Exception as e:  # noqa: BLE001
                        box["err"] = e

                th = threading.Thread(target=_load, daemon=True, name="wb-boot-wave")
                th.start()
                while th.is_alive():
                    th.join(0.15)
                    if self._session_id != sid:
                        return
                    try:
                        from .wavestore import build_progress
                        bp = build_progress()
                    except Exception:
                        bp = None
                    if not bp:
                        continue
                    try:
                        if bp.get("phase") == "scan":
                            total = float(bp.get("total") or 0) or 1.0
                            frac = max(0.0, min(1.0, float(bp.get("done") or 0) / total))
                            self._set("wave", "正在解析波形并建立磁盘索引…",
                                      10 + 58 * frac,
                                      detail="已扫描 %.0f MB / %.0f MB" % (float(bp.get("done") or 0) / 1048576.0, total / 1048576.0))
                        elif bp.get("phase") == "assemble":
                            total = float(bp.get("total") or 1) or 1.0
                            frac = max(0.0, min(1.0, float(bp.get("done") or 0) / total))
                            self._set("wave", "正在写入波形索引文件…", 68 + 18 * frac,
                                      detail="已写入 %d / %d 个信号" % (int(bp.get("done") or 0), int(bp.get("total") or 0)))
                    except Exception:
                        pass
                if box.get("err") is not None:
                    raise box["err"]
                if self._session_id != sid:
                    return
            self._set("index", "正在建立源码索引（%d 个文件）…" % len(s.run.get("sources") or []), 88)
            _ = s.index
            if self._session_id != sid:
                return
            n = 0
            try:
                n = len(s.wave.signals) if s.wave is not None else 0
            except Exception:
                n = 0
            self._set("payload", "正在整理信号表…", 96, detail=("共 %d 个信号" % n) if n else "")
            try:
                payload = s.session_payload()
                self._set("payload", "正在整理信号表…", 99, detail=("共 %d 个信号" % n) if n else "")
            except Exception:
                payload = None
            with self._lock:
                self._state["signals"] = n
                self._state["engine"] = getattr(getattr(s, "index", None), "engine", "") or ""
                self._state["load_seconds"] = round(time.time() - t0, 1)
            self._set("done", "就绪" + ((" · %d 个信号" % n) if n else ""), 100, done=True)
        except Exception as e:  # noqa: BLE001
            self._set("error", "载入失败", 100, error="%s: %s" % (type(e).__name__, e), done=True)


class WaveBridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, session: RunSession, web_root: Optional[str] = None):
        self.session = session
        self.web_root = web_root or web_dir()
        self.session_lock = threading.Lock()
        self.boot = BootTracker(self)
        super().__init__(addr, WaveBridgeHandler)

    def switch_session(self, run_dir: str) -> RunSession:
        """v0.19.0: serve another run on the SAME port (desktop window reloads the page)."""
        new = RunSession(run_dir)
        with self.session_lock:
            self.session = new
        try:
            self.boot.reset()
        except Exception:
            pass
        # v0.30.0: the shared sigtrace Design snapshot + trace LRU are keyed by
        # session revision; drop them eagerly when the served run changes.
        try:
            from .sigtrace import clear_caches as _clear_trace_caches
            _clear_trace_caches()
        except Exception:
            pass
        return new


class WaveBridgeHandler(BaseHTTPRequestHandler):
    server: WaveBridgeHTTPServer  # type: ignore[assignment]
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------- plumbing
    def log_message(self, fmt: str, *args) -> None:  # quieter default logging
        if os.environ.get("WAVEBRIDGE_HTTP_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, extra: Optional[dict] = None) -> None:
        extra = dict(extra or {})
        length = len(body)
        if "Content-Length" in extra:
            length = int(extra.pop("Content-Length"))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, message: str, status: int = 400, code: str = "bad_request") -> None:
        self._json({"ok": False, "error": message, "code": code}, status=status)

    def _body_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 16 * 1024 * 1024:
            raise ApiError("请求体过大", 413, "too_large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            raise ApiError("请求体不是合法 JSON", 400, "bad_json")
        if not isinstance(data, dict):
            raise ApiError("请求体必须是 JSON 对象", 400, "bad_json")
        return data

    def _query(self) -> Dict[str, List[str]]:
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)

    def _q1(self, q: Dict[str, List[str]], name: str, default: str = "") -> str:
        v = q.get(name)
        return v[0] if v else default

    # --------------------------------------------------------------- verbs
    def do_GET(self) -> None:
        try:
            self._route_get()
        except ApiError as e:
            self._error(e.message, e.status, e.code)
        except SessionError as e:
            self._error(str(e), 400, "session_error")
        except VcdError as e:
            self._error(str(e), 500, "wave_error")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._error(f"内部错误: {type(e).__name__}: {e}", 500, "internal_error")

    def do_POST(self) -> None:
        try:
            self._route_post()
        except ApiError as e:
            self._error(e.message, e.status, e.code)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._error(f"内部错误: {type(e).__name__}: {e}", 500, "internal_error")

    def do_HEAD(self) -> None:
        """HEAD mirrors GET's status/headers (no body)."""
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            if path.startswith("/api/"):
                known_get = {
                    "/api/session", "/api/health", "/api/signals", "/api/source-index", "/api/code",
                    "/api/wave/changes", "/api/wave/value", "/api/wave/stats", "/api/wave/edges",
                    "/api/log", "/api/doctor", "/api/hierarchy", "/api/trace", "/api/arrays",
                    "/api/compile", "/api/trace-data", "/api/term/output", "/api/term/list",
                    "/api/wave/store", "/api/wave/search", "/api/simulators",
                    "/api/languages", "/api/language", "/api/onboarding",
                    "/api/boot", "/api/module/sites",
                }
                known_post = {"/api/wave/sample", "/api/gtkwave", "/api/reload", "/api/code/save",
                              "/api/term/start", "/api/term/input", "/api/term/stop", "/api/term/window", "/api/term/resize",
                              "/api/simulators/save", "/api/simulators/scan", "/api/language/select",
                              "/api/onboarding/complete", "/api/onboarding/reset"}
                if path in known_get:
                    self._send(200, b"", "application/json; charset=utf-8")
                elif path in known_post:
                    self._send(405, b"", "application/json; charset=utf-8", extra={"Allow": "POST"})
                else:
                    self._send(404, b"", "application/json; charset=utf-8")
                return
            # static: resolve exactly like _serve_static
            web_root = self.server.web_root
            if path in ("", "/"):
                rel = "index.html"
            elif path.startswith("/web/"):
                rel = path[len("/web/"):]
            else:
                rel = path.lstrip("/")
            target = safe_join(web_root, rel)
            if (target is None or not os.path.isfile(target)) and "." not in os.path.basename(rel):
                target = os.path.join(web_root, "index.html")
            if target is None or not os.path.isfile(target):
                self._send(404, b"", "text/plain; charset=utf-8")
                return
            ext = os.path.splitext(target)[1].lower()
            if ext not in STATIC_EXTS:
                self._send(403, b"", "text/plain; charset=utf-8")
                return
            ctype = MIME.get(ext) or "application/octet-stream"
            self._send(200, b"", ctype, extra={"Content-Length": str(os.path.getsize(target))})
        except Exception:
            try:
                self._send(500, b"", "text/plain; charset=utf-8")
            except Exception:
                pass

    # ------------------------------------------------------------- routing
    def _route_get(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        q = self._query()
        if path.startswith("/api/"):
            self._api_get(path, q)
            return
        self._serve_static(path)

    def _route_post(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path == "/api/wave/sample":
            self._api_wave_sample()
        elif path == "/api/gtkwave":
            self._api_gtkwave()
        elif path == "/api/reload":
            s = self.server.session
            with self.server.session_lock:
                s.reload_wave()
            self._json({"ok": True, "wave": s.wave.summary() if s.wave else None, "wave_error": s.wave_error})
        elif path == "/api/wave/close":
            self._api_wave_close()
        elif path == "/api/project/update":
            self._api_project_update()
        elif path == "/api/project/open":
            self._api_project_open()
        elif path == "/api/convert":
            self._api_convert()
        elif path == "/api/code/save":
            self._api_code_save()
        elif path == "/api/term/start":
            self._api_term_start()
        elif path == "/api/term/input":
            self._api_term_input()
        elif path == "/api/term/resize":
            self._api_term_resize()
        elif path == "/api/term/stop":
            self._api_term_stop()
        elif path == "/api/term/window":
            self._api_term_window()
        elif path == "/api/simulators/save":
            self._api_simulators_save()
        elif path == "/api/simulators/scan":
            self._api_simulators_scan()
        elif path == "/api/language/select":
            self._api_language_select()
        elif path == "/api/onboarding/complete":
            self._api_onboarding_complete()
        elif path == "/api/onboarding/reset":
            self._api_onboarding_reset()
        else:
            raise ApiError(f"未知 API: {path}", 404, "not_found")

    # -------------------------------------------------------------- static
    def _serve_static(self, path: str) -> None:
        web_root = self.server.web_root
        if path in ("", "/"):
            rel = "index.html"
        elif path.startswith("/web/"):
            rel = path[len("/web/"):]
        else:
            rel = path.lstrip("/")
        target = safe_join(web_root, rel)
        if target is None or not os.path.isfile(target):
            # SPA-ish fallback: if the file has no extension, serve index.html
            if "." not in os.path.basename(rel) and os.path.isdir(web_root):
                target = os.path.join(web_root, "index.html")
            if target is None or not os.path.isfile(target):
                self._send(404, b"404 Not Found", "text/plain; charset=utf-8")
                return
        ext = os.path.splitext(target)[1].lower()
        if ext not in STATIC_EXTS:
            self._send(403, b"403 Forbidden", "text/plain; charset=utf-8")
            return
        ctype = MIME.get(ext) or mimetypes.guess_type(target)[0] or "application/octet-stream"
        try:
            with open(target, "rb") as fh:
                body = fh.read()
        except OSError:
            self._send(404, b"404 Not Found", "text/plain; charset=utf-8")
            return
        self._send(200, body, ctype)

    # -------------------------------------------------------------- API:GET
    def _api_get(self, path: str, q: Dict[str, List[str]]) -> None:
        s = self.server.session
        if path == "/api/boot":
            # v0.29.0: non-blocking load-progress snapshot for the startup overlay.
            boot = getattr(self.server, "boot", None)
            if boot is None:
                raise ApiError("当前服务不支持启动进度", 404, "not_found")
            boot.start()
            st = boot.snapshot()
            self._json({"ok": True, **st})
            return

        if path == "/api/session":
            boot = getattr(self.server, "boot", None)
            if boot is not None:
                done, st = boot.wait()
                if st.get("error"):
                    raise ApiError("载入失败: %s" % st["error"], 500, "boot_failed")
            with self.server.session_lock:
                self._json(s.session_payload())
            return

        if path == "/api/health":
            self._json({"ok": True, "app": "wavebridge", "version": __version__, "run_id": s.run.get("run_id")})
            return

        if path == "/api/simulators":
            # v0.15.0: simulator (compiler) selection + install paths + status
            from .simulators import describe_all
            self._json(describe_all())
            return

        if path == "/api/languages":
            # v0.16.0: available language files (language/*.json) + current choice
            from .i18n import list_languages
            self._json(list_languages())
            return

        if path == "/api/language":
            from .i18n import get_language
            code = self._q1(q, "code", "zh-CN")
            data = get_language(code)
            if data is None:
                self._json({"ok": False, "error": f"未知语言: {code}", "code": code, "strings": {}})
            else:
                self._json(data)
            return

        if path == "/api/onboarding":
            # v0.24.0: first-run setup wizard (language + default simulator)
            from .onboarding import onboarding_status
            self._json(onboarding_status())
            return

        if path == "/api/signals":
            with self.server.session_lock:
                w = s.wave
                if w is None:
                    self._json({"ok": True, "count": 0, "total": 0, "signals": [], "wave_error": s.wave_error})
                    return
                # Ensure the source index is built first so each signal carries
                # its RTL declaration location (src) for click-to-source.
                _ = s.index
                qs = self._q1(q, "q", "").strip()
                scope = self._q1(q, "scope", "").strip()
                try:
                    # v0.28.0: the default cap was 20000 — a full-design dump
                    # (22,891 signals on E203 CoreMark) silently lost its last
                    # 2,891 signals in the signal list.  Raise to 50000.
                    limit = max(1, min(50000, int(self._q1(q, "limit", "50000"))))
                except ValueError:
                    limit = 50000
                matches = w.search(qs, scope, limit=len(w.signals))
                total = len(w.signals)
                payload = [sig.to_dict() for sig in matches[:limit]]
            self._json({"ok": True, "count": len(payload), "total": total, "signals": payload})
            return

        if path == "/api/arrays":
            with self.server.session_lock:
                data = s.array_groups()
            self._json(data)
            return

        if path == "/api/hierarchy":
            # Design hierarchy (elaborated instances → module definition
            # file/line) used by the desktop layout's top-left tree: double
            # click an instance to open its source file.
            with self.server.session_lock:
                _ = s.index
                data = s.index.hierarchy_payload()
            data["run_id"] = s.run.get("run_id")
            self._json(data)
            return

        if path == "/api/module/sites":
            # v0.29.0: every instantiation site of a module (double-click module name)
            name = self._q1(q, "name", "").strip()
            if not name:
                raise ApiError("缺少模块名 name", 400, "bad_param")
            with self.server.session_lock:
                data = s.module_sites(name)
            self._json(data)
            return

        if path == "/api/trace":
            text = self._q1(q, "text", "")
            f = self._q1(q, "file", "")
            try:
                ln = int(self._q1(q, "line", "0") or 0)
                cl = int(self._q1(q, "col", "0") or 0)
            except ValueError:
                ln = cl = 0
            with self.server.session_lock:
                data = s.trace_token(text, f, ln, cl)
            self._json(data)
            return

        if path == "/api/compile":
            with self.server.session_lock:
                data = s.compile_payload()
            self._json(data)
            return

        if path == "/api/trace-data":
            text = self._q1(q, "text", "")
            f = self._q1(q, "file", "")
            sig = self._q1(q, "signal", "")
            try:
                ln = int(self._q1(q, "line", "0") or 0)
                cl = int(self._q1(q, "col", "0") or 0)
            except ValueError:
                ln = cl = 0
            tick_s = self._q1(q, "tick", "")
            tick = None
            if tick_s not in ("", None):
                try:
                    tick = int(tick_s)
                except ValueError:
                    raise ApiError("tick 必须是整数", 400, "bad_param")
            with self.server.session_lock:
                data = s.trace_data(text, f, ln, cl, tick=tick, signal=sig,
                                    instance=self._q1(q, "instance", ""),
                                    legacy=self._q1(q, "legacy", "0") in ("1", "true", "yes"),
                                    mode=self._q1(q, "mode", "auto"))
            self._json(data)
            return

        if path == "/api/term/output":
            tid = self._q1(q, "id", "")
            try:
                since = int(self._q1(q, "since", "0") or 0)
            except ValueError:
                since = 0
            self._json(_term_mgr().output(tid, since))
            return

        if path == "/api/term/list":
            self._json(_term_mgr().list())
            return

        if path == "/api/source-index":
            f = self._q1(q, "file", "")
            if not f:
                raise ApiError("缺少 file 参数", 400, "missing_param")
            with self.server.session_lock:
                data = s.source_index(f)
            data["ok"] = True
            self._json(data)
            return

        if path == "/api/code":
            f = self._q1(q, "file", "")
            if not f:
                raise ApiError("缺少 file 参数", 400, "missing_param")
            p = s.source_path(f)
            if p is None:
                raise ApiError(f"源文件不存在或不允许访问: {f}", 404, "not_found")
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError as e:
                raise ApiError(f"无法读取源文件: {e}", 500, "io_error")
            self._json({
                "ok": True, "file": f.replace("\\", "/"),
                "language": "systemverilog" if f.lower().endswith((".sv", ".svh")) else "verilog",
                "text": text, "lines": len(text.splitlines()),
            })
            return

        if path == "/api/wave/changes":
            self._api_wave_changes(q)
            return

        if path == "/api/wave/store":
            with self.server.session_lock:
                w = s.wave
                if w is None:
                    raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
                stats = w.store_stats()
            self._json({"ok": True, **stats})
            return

        if path == "/api/wave/search":
            self._api_wave_search(q)
            return

        if path == "/api/wave/value":
            with self.server.session_lock:
                w = s.wave
                if w is None:
                    raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
                ids = w.resolve_many([x for x in self._q1(q, "ids", "").split(",") if x.strip()])
                t = self._int_arg(q, "t", 0)
                cached_only = self._q1(q, "cached", "0") in ("1", "true", "yes")
                store = getattr(w, "store", None)
                lazy = bool(getattr(store, "lazy", False))
            # v0.29.0: source-token hover asks with cached=1 — for a lazy (13 GB)
            # trace, never start a multi-second scan just to fill a tooltip: only
            # already-extracted signals answer; other requests still scan.
            if cached_only and lazy:
                sids = getattr(w, "_store_ids", {}) or {}
                kept = []
                for sid in ids:
                    ref = sids.get(sid) or sids.get(str(sid))
                    try:
                        if ref and store.has_cached(ref):
                            kept.append(sid)
                    except Exception:
                        pass
                ids = kept
            elif cached_only and not lazy:
                pass
            # v0.36.0: one merged extraction pass for all missing lazy signals
            if lazy and ids and not cached_only:
                w.ensure_store_refs(ids)
            vals = {}
            for sid in ids:
                try:
                    vals[sid] = w.value_at(sid, t)
                except KeyError:
                    pass
            self._json({"ok": True, "t": t, "values": vals})
            return

        if path == "/api/wave/stats":
            with self.server.session_lock:
                w = s.wave
                if w is None:
                    raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
                ids = w.resolve_many([x for x in self._q1(q, "ids", "").split(",") if x.strip()])
                start = self._int_arg(q, "start", 0)
                end = self._int_arg(q, "end", w.end_time)
            # v0.28.0: lazy stores scan the VCD on first access per signal — compute
            # outside the session lock so other requests stay responsive.
            # v0.36.0: merged extraction — all missing ids in ONE VCD pass.
            try:
                w.ensure_store_refs(ids)
            except Exception:
                pass
            stats = {sid: w.stats(sid, start, end) for sid in ids}
            self._json({"ok": True, "start": start, "end": end, "stats": stats})
            return

        if path == "/api/wave/edges":
            with self.server.session_lock:
                w = s.wave
                if w is None:
                    raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
                ids = w.resolve_many([x for x in self._q1(q, "ids", "").split(",") if x.strip()])
                start = self._int_arg(q, "start", 0)
                end = self._int_arg(q, "end", w.end_time)
                kind = self._q1(q, "kind", "any")
                if kind not in ("any", "rise", "fall"):
                    raise ApiError("参数 kind 必须是 any | rise | fall", 400, "bad_param")
            out = {}
            # v0.36.0: merged extraction — all missing ids in ONE VCD pass
            try:
                w.ensure_store_refs(ids)
            except Exception:
                pass
            for sid in ids:
                out[sid] = w.edges(sid, start, end, kind=kind)
            self._json({"ok": True, "start": start, "end": end, "kind": kind, "edges": out})
            return

        if path == "/api/log":
            # v0.11: all=1 → keep the ENTIRE log (tail=None means no tail cap).
            all_rows = self._q1(q, "all", "0") in ("1", "true", "yes")
            if all_rows:
                tail = None
            else:
                tail = self._int_arg(q, "tail", 300)
                if tail < 0:
                    raise ApiError("参数 tail 必须 >= 0（0 表示只返回 UVM/错误摘要，不带日志行）", 400, "bad_param")
            grep = self._q1(q, "grep", "")
            errors_only = self._q1(q, "errors_only", "0") in ("1", "true", "yes")
            self._json(s.log_payload(tail=tail, grep=grep, errors_only=errors_only))
            return

        if path == "/api/projects":
            from . import projects as _projects

            self._json({"ok": True, "projects": _projects.list_projects(40)})
            return

        if path == "/api/convert/engines":
            from . import waveconv as _waveconv

            self._json({"ok": True, **_waveconv.probe_engines()})
            return

        if path == "/api/modcheck":
            with self.server.session_lock:
                data = s.missing_modules()
            self._json({"ok": True, **data})
            return

        if path == "/api/doctor":
            from .run import backend_status

            self._json({"ok": True, "tools": {k: {"path": v.path, "version": v.version} for k, v in probe_tools().items()}, "backends": backend_status()})
            return

        raise ApiError(f"未知 API: {path}", 404, "not_found")

    def _int_arg(self, q: Dict[str, List[str]], name: str, default: int) -> int:
        v = self._q1(q, name, "")
        if v == "":
            return default
        try:
            return int(v)
        except ValueError:
            raise ApiError(f"参数 {name} 必须是整数: {v!r}", 400, "bad_param")

    def _api_wave_changes(self, q: Dict[str, List[str]]) -> None:
        s = self.server.session
        with self.server.session_lock:
            w = s.wave
            if w is None:
                raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
            raw_ids = [x for x in self._q1(q, "ids", "").split(",") if x.strip()]
            ids = w.resolve_many(raw_ids)
            start = self._int_arg(q, "start", w.start_time)
            end = self._int_arg(q, "end", w.end_time)
            if end < start:
                start, end = end, start
            try:
                max_total = int(self._q1(q, "max", "500000"))
            except ValueError:
                raise ApiError("参数 max 必须是整数", 400, "bad_param")
            max_total = max(1, min(max_total, 10_000_000))
            # v0.12: large traces — `decimate=1&budget=N` returns a bucket-wise
            # overview (first + last value per bucket, <= 2N events) instead of
            # 413; the exact change count is reported in `counts`.
            decimate = self._q1(q, "decimate", "0") in ("1", "true", "yes")
            try:
                budget = int(self._q1(q, "budget", "3000"))
            except ValueError:
                budget = 3000
            budget = max(100, min(budget, 50_000))
            # v0.28.0: a lazy store scans the VCD on the first request for a
            # signal (seconds).  Don't hold the server-wide session lock while
            # that happens — other endpoints (and other signals' requests) stay
            # responsive; the store has its own per-signal locking.
            lazy = bool(getattr(getattr(w, "store", None), "lazy", False))

        def compute():
            series: Dict[str, list] = {}
            counts: Dict[str, int] = {}
            total = 0
            any_dec = False
            merged = None
            # v0.36.0 "visible signals merged request" (GPT-6.3-Astra review):
            # for a lazy store, ensure ALL missing ids are extracted in ONE VCD
            # pass up-front.  Before, the per-id slice() loop made N uncached
            # signals cost N full-file scans (N × ~20 s on a 14 GB VCD).
            if lazy:
                try:
                    refs = [w._store_ref(sid) for sid in ids]
                    merged = w.store.slice_many(refs, start, end,
                                                max_points=budget if decimate else 0)
                except Exception:
                    merged = None
            for sid in ids:
                if getattr(w, "store", None) is not None:
                    if merged is not None and w._store_ref(sid) in merged:
                        ev, raw, dec = merged[w._store_ref(sid)]
                    else:
                        ev, raw, dec = w.store.slice(w._store_ref(sid), start, end, max_points=budget if decimate else 0)
                    counts[sid] = raw
                    total += raw
                    any_dec = any_dec or bool(dec)
                    series[sid] = ev
                else:
                    ev = w.changes_in(sid, start, end)
                    raw = len(ev)
                    if decimate and raw > budget:
                        ev = _decimate_events(ev, budget)
                        any_dec = True
                    counts[sid] = raw
                    total += raw
                    series[sid] = ev
                if not decimate and total > max_total:
                    raise ApiError(
                        f"窗口内变化数超过上限 {max_total}（已处理 {total} 条）。请缩小时间窗口或减少信号数。",
                        413, "too_many_changes",
                    )
            return series, counts, any_dec

        if lazy:
            series, counts, any_dec = compute()
        else:
            with self.server.session_lock:
                series, counts, any_dec = compute()
        ts = w.timescale.to_dict()
        storage = w.storage
        self._json({
            "ok": True, "start": start, "end": end,
            "timescale": ts,
            "series": series,
            "counts": counts,
            "decimated": any_dec,
            "budget": budget if decimate else 0,
            "storage": storage,
            "truncated": False,
        })

    def _api_wave_search(self, q: Dict[str, List[str]]) -> None:
        """v0.12: server-side numeric search (used for windowed / large rows)."""
        from .wavesearch import parse_search_value, search_series

        s = self.server.session
        raw_id = self._q1(q, "id", "")
        text = self._q1(q, "value", "")
        radix = self._q1(q, "radix", "hex")
        try:
            offset = int(self._q1(q, "offset", "0"))
        except ValueError:
            offset = 0
        try:
            max_matches = int(self._q1(q, "max", "200000"))
        except ValueError:
            max_matches = 200000
        max_matches = max(1, min(max_matches, 2_000_000))
        with self.server.session_lock:
            w = s.wave
            if w is None:
                raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
            sid = w.resolve(raw_id)
            if sid is None:
                raise ApiError(f"未知信号: {raw_id}", 404, "unknown_signal")
            sig = w.get(sid)
            spec = parse_search_value(text, sig.width, radix)
            if not spec.get("ok"):
                self._json({"ok": True, "valid": False, "error": spec.get("error") or "无法解析数值", "sid": sid, "total": 0, "matches": [], "truncated": False})
                return
            if getattr(w, "store", None) is not None:
                ev = w.store.iter_series(w._store_ref(sid))
            else:
                ev = w.changes_in(sid, 0, w.end_time)
            res = search_series(ev, spec, sig.width, offset, max_matches)
            truncated = bool(res.get("truncated"))
            storage = w.storage
        self._json({
            "ok": True, "valid": True, "sid": sid, "storage": storage,
            "total": res["total"], "matches": res["matches"], "truncated": truncated,
            "width": sig.width,
        })

    def _api_wave_sample(self) -> None:
        body = self._body_json()
        s = self.server.session
        raw_ids = body.get("ids")
        if raw_ids is None:
            raw_ids = []
        if not isinstance(raw_ids, list):
            raise ApiError("ids 必须是字符串数组", 400, "bad_param")
        if len(raw_ids) > 20_000:
            raise ApiError("ids 过多（上限 20000）", 413, "too_many_signals")
        for x in raw_ids:
            if not isinstance(x, str):
                raise ApiError("ids 必须是字符串数组", 400, "bad_param")
        times_raw = body.get("times")
        if times_raw is None:
            times_raw = []
        if not isinstance(times_raw, list) or len(times_raw) > 500_000:
            raise ApiError("times 必须是不超过 500000 项的整数数组", 400, "bad_param")
        for t in times_raw:
            if isinstance(t, bool) or not isinstance(t, int):
                raise ApiError("times 必须是整数数组", 400, "bad_param")
        times = list(times_raw)
        with self.server.session_lock:
            w = s.wave
            if w is None:
                raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
            ids = w.resolve_many(raw_ids)
            if len(ids) * max(1, len(times)) > 5_000_000:
                raise ApiError("采样点过多（ids × times 超过 5,000,000）", 413, "too_many_samples")
            # v0.36.0: merged extraction — all missing ids in ONE VCD pass
            try:
                w.ensure_store_refs(ids)
            except Exception:
                pass
            values = w.sample(ids, times)
        self._json({"ok": True, "times": times, "values": values})

    # ------------------------------------------------------- v0.9 terminal
    def _api_language_select(self) -> None:
        """v0.16.0: persist the UI language choice (settings → 语言)."""
        from .i18n import select_language

        body = self._body_json()
        code = body.get("code") if isinstance(body, dict) else ""
        self._json(select_language(str(code or "")))

    def _api_onboarding_complete(self) -> None:
        """v0.24.0: finish (or skip) the first-run setup wizard."""
        from .onboarding import complete_onboarding

        body = self._body_json()
        out = complete_onboarding(body if isinstance(body, dict) else {})
        if not out.get("ok"):
            raise ApiError(out.get("error") or "完成首次设置失败", 400, "onboarding_failed")
        self._json(out)

    def _api_onboarding_reset(self) -> None:
        """v0.24.0: show the first-run setup wizard again on next load."""
        from .onboarding import reset_onboarding

        # Drain the request body (an unread body poisons the HTTP/1.1 keep-alive stream).
        try:
            self._body_json()
        except ApiError:
            pass
        self._json(reset_onboarding())

    def _api_simulators_save(self) -> None:
        """v0.15.0: save the simulator choice + paths + extra args (settings window)."""
        from .simulators import describe_all, save_settings

        body = self._body_json()
        patch = {}
        if isinstance(body, dict):
            if "selected" in body:
                patch["selected"] = body.get("selected")
            if isinstance(body.get("paths"), dict):
                patch["paths"] = body["paths"]
            if isinstance(body.get("args"), dict):
                patch["args"] = body["args"]
        saved = save_settings(patch)
        out = describe_all(saved)
        out["saved"] = saved
        self._json(out)

    def _api_simulators_scan(self) -> None:
        """v0.15.0: auto-scan the machine for installed simulators."""
        from .simulators import scan_simulators

        # Drain the request body: an unread body poisons the HTTP/1.1
        # keep-alive stream for the NEXT request (http.server then answered
        # 501 Unsupported method to the following POST).
        try:
            self._body_json()
        except ApiError:
            pass
        self._json(scan_simulators())

    def _api_term_start(self) -> None:
        body = self._body_json()
        s = self.server.session
        cwd = body.get("cwd") if isinstance(body.get("cwd"), str) else None
        mode = body.get("mode") if isinstance(body.get("mode"), str) else "line"
        cols = body.get("cols")
        rows = body.get("rows")
        self._json(_term_mgr().start(cwd=cwd, session=s, mode=mode,
                                     cols=cols if isinstance(cols, int) else None,
                                     rows=rows if isinstance(rows, int) else None))

    def _api_term_input(self) -> None:
        body = self._body_json()
        raw = bool(body.get("raw"))
        self._json(_term_mgr().write(str(body.get("id") or ""), body.get("data") if body.get("data") is not None else "", raw=raw))

    def _api_term_resize(self) -> None:
        body = self._body_json()
        try:
            cols = int(body.get("cols") or 100)
            rows = int(body.get("rows") or 28)
        except (TypeError, ValueError):
            raise ApiError("cols/rows 必须是整数", 400, "bad_param")
        self._json(_term_mgr().resize(str(body.get("id") or ""), cols, rows))

    def _api_term_stop(self) -> None:
        body = self._body_json()
        self._json(_term_mgr().stop(str(body.get("id") or "")))

    def _api_term_window(self) -> None:
        body = self._body_json()
        s = self.server.session
        cwd = body.get("cwd") if isinstance(body.get("cwd"), str) else None
        self._json(_term_mgr().open_window(cwd=cwd, session=s))

    def _api_code_save(self) -> None:
        """v0.7: overwrite a source file of the current run (code editing)."""
        body = self._body_json()
        f = body.get("file")
        text = body.get("text")
        if not isinstance(f, str) or not f.strip():
            raise ApiError("缺少 file 参数", 400, "missing_param")
        if not isinstance(text, str):
            raise ApiError("text 必须是字符串", 400, "bad_param")
        s = self.server.session
        with self.server.session_lock:
            data = s.save_source(f, text)
        self._json(data)

    def _swap_session(self, run_dir: str, payload: bool = True) -> Optional[dict]:
        """Replace the server's RunSession with one for ``run_dir`` (manual projects).

        v0.31.0: ``payload=False`` returns immediately after the swap — the new
        page's ``/api/boot`` boot tracker then does the heavy load (wave header /
        .wbw build / source index) with a visible progress overlay, instead of
        blocking this POST (which used to make the overlay appear only after
        several seconds).  The session payload is no longer built while holding
        ``session_lock``.
        """
        from .session import RunSession

        new = RunSession(run_dir)
        with self.server.session_lock:
            self.server.session = new
        try:
            self.server.boot.reset()
        except Exception:
            pass
        try:
            from .sigtrace import clear_caches as _clear_trace_caches
            _clear_trace_caches()
        except Exception:
            pass
        if not payload:
            return None
        return new.session_payload()

    def _api_project_update(self) -> None:
        """v0.14: edit the current project (add/remove RTL, top, waveform, filelist).

        Works on a plain run too: the run is first seeded into a manual project
        (its sources/top/wave copied into the project record) so the original
        run.json is never modified.  After the update the server session is
        swapped to the project's generated run.json; the page reloads itself.
        """
        from . import projects as _projects
        from .session import SessionError

        body = self._body_json()
        kw = {}
        for k in ("add_rtl", "remove_rtl", "set_rtl"):
            if isinstance(body.get(k), list):
                kw[k] = [str(x) for x in body[k] if str(x).strip()]
        for k in ("top", "wave_file", "filelist", "name"):
            if k in body:
                kw[k] = body[k]
        # v0.25.0: manual compile context — include dirs + macro defines
        if "incdirs" in body:
            if isinstance(body["incdirs"], list):
                kw["incdirs"] = [str(x) for x in body["incdirs"] if str(x).strip()]
            elif isinstance(body["incdirs"], str) or body["incdirs"] is None:
                kw["incdirs"] = body["incdirs"]
            else:
                raise ApiError("incdirs 必须是字符串数组", 400, "bad_project")
        if "defines" in body:
            if isinstance(body["defines"], list):
                kw["defines"] = [str(x) for x in body["defines"] if str(x).strip()]
            elif isinstance(body["defines"], str) or body["defines"] is None:
                kw["defines"] = body["defines"]
            else:
                raise ApiError("defines 必须是字符串数组", 400, "bad_project")
        s = self.server.session
        with self.server.session_lock:
            try:
                pj = _projects.ensure_project_for_run(s.run_dir)
                pj = _projects.update_project(pj, **kw)
            except ValueError as exc:
                raise ApiError(str(exc), 400, "bad_project")
            except OSError as exc:
                raise ApiError(f"写入项目失败: {exc}", 500, "io_error")
        # v0.31.0: the UI passes payload:false → return immediately after the
        # swap; the reloaded page's /api/boot builds the session with a visible
        # progress overlay.  API callers that want the payload keep working.
        fast = body.get("payload") is False
        payload = self._swap_session(pj["_dir"], payload=not fast)
        out = {
            "ok": True, "run_dir": pj["_dir"], "reload": True,
            "project": _projects.project_summary(pj),
        }
        if not fast:
            out["session"] = payload
        self._json(out)

    def _api_project_open(self) -> None:
        """v0.14: open a project/run directory (or a .f / waveform file) by path."""
        from . import projects as _projects

        body = self._body_json()
        path = body.get("path")
        if path is not None and not isinstance(path, str):
            raise ApiError("path 必须是字符串", 400, "bad_param")
        res = _projects.open_target(path or None, name=body.get("name") or None,
                                    top=(body["top"] if "top" in body else _projects._UNSET),
                                    wave=(body["wave"] if "wave" in body else _projects._UNSET),
                                    filelist=(body["filelist"] if "filelist" in body else _projects._UNSET),
                                    force_project=bool(body.get("force_project")))
        if not res.get("ok"):
            raise ApiError(res.get("error") or "无法打开", 400, "open_failed")
        if not res.get("run_dir"):
            self._json({"ok": True, "run_dir": None, "project": False})
            return
        fast = body.get("payload") is False
        payload = self._swap_session(res["run_dir"], payload=not fast)
        out = {"ok": True, "run_dir": res["run_dir"], "project": bool(res.get("project")), "reload": True}
        if not fast:
            out["session"] = payload
        self._json(out)

    def _api_wave_close(self) -> None:
        """v0.31.0: detach the loaded waveform (in-memory) so the user can open
        another waveform file.  Returns the new (lightweight) session payload."""
        # Drain the POST body: with HTTP/1.1 keep-alive an unread body ("{}")
        # would otherwise prefix the next request line ("{}GET …" → 501).
        try:
            self._body_json()
        except Exception:
            pass
        s = self.server.session
        with self.server.session_lock:
            res = s.close_wave()
        try:
            self.server.boot.reset()
        except Exception:
            pass
        try:
            from .sigtrace import clear_caches as _clear_trace_caches
            _clear_trace_caches()
        except Exception:
            pass
        out = {"ok": True, "closed": bool(res.get("closed"))}
        try:
            with self.server.session_lock:
                out["session"] = s.session_payload()
        except Exception:
            pass
        self._json(out)

    def _api_convert(self) -> None:
        """v0.14: convert a waveform file (VCD <-> FSDB / FST / GHW)."""
        from . import waveconv as _waveconv

        body = self._body_json()
        src = body.get("src")
        if not isinstance(src, str) or not src.strip():
            raise ApiError("缺少 src（源波形文件路径）", 400, "bad_param")
        dst = body.get("dst") if isinstance(body.get("dst"), str) and body.get("dst").strip() else None
        to = body.get("to") if isinstance(body.get("to"), str) and body.get("to").strip() else None
        try:
            timeout = float(body.get("timeout") or 600)
        except (TypeError, ValueError):
            timeout = 600.0
        res = _waveconv.convert(src, dst, to=to, force=bool(body.get("force")), timeout=timeout)
        self._json(res)

    def _api_gtkwave(self) -> None:
        body = self._body_json()
        s = self.server.session
        raw_ids = body.get("ids")
        if raw_ids is not None and not isinstance(raw_ids, list):
            raise ApiError("ids 必须是字符串数组", 400, "bad_param")
        raw_ids = [str(x) for x in (raw_ids or [])]
        with self.server.session_lock:
            w = s.wave
            if w is None:
                raise ApiError(s.wave_error or "没有波形数据", 404, "no_wave")
            ids = w.resolve_many(raw_ids)
            missing = [x for x in raw_ids if x not in ids and w.resolve(x) is None]
            if raw_ids and not ids:
                # Caller explicitly asked for signals but none exist: do NOT
                # silently expand to the whole waveform.
                raise ApiError(
                    "未找到任何指定信号，未生成 .gtkw：" + ", ".join(missing[:8]),
                    400, "no_signal",
                )
            if not ids:
                ids = [sig.id for sig in w.signals[:64]]
            out = os.path.join(s.run_dir, "wave.gtkw")
            write_gtkw(w, ids, out)
            wave_path = w.source_path
        gtkwave = find_tool("gtkwave")
        launched = False
        msg = "GTKWave 未找到；已生成 wave.gtkw，可在安装了 GTKWave 的机器上打开"
        if gtkwave:
            if body.get("launch"):
                launched, msg = launch_gtkwave(gtkwave, wave_path, out)
            else:
                msg = "已生成 wave.gtkw"
        self._json({"ok": True, "gtkw": "wave.gtkw", "gtkw_path": out, "launched": launched,
                    "gtkwave": gtkwave, "message": msg, "ids": ids, "missing": missing})


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def make_server(run_dir: str, host: str = "127.0.0.1", port: int = 8765, max_changes: Optional[int] = None) -> WaveBridgeHTTPServer:
    session = RunSession(run_dir, max_changes=max_changes)
    # Touch the waveform and index lazily; errors surface through /api/session.
    srv = WaveBridgeHTTPServer((host, port), session)
    return srv


def serve_view(
    run_dir: str,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    max_changes: Optional[int] = None,
) -> None:
    srv = make_server(run_dir, host, port, max_changes=max_changes)
    actual_port = srv.server_address[1]
    url = f"http://{host}:{actual_port}/"
    s = srv.session
    print(f"[WaveBridge] viewer: {url}")
    print(f"[WaveBridge] run: {s.run.get('run_id')}  status={s.run.get('status')}  wave={s.run.get('wave_file') or 'none'}")
    if open_browser:
        try:
            import webbrowser

            threading.Timer(0.4, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        srv.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n[WaveBridge] stopped.")
    finally:
        srv.server_close()


def serve_background(run_dir: str, host: str = "127.0.0.1", port: int = 0, max_changes: Optional[int] = None) -> Tuple[WaveBridgeHTTPServer, str]:
    """Start the viewer in a daemon thread; returns (server, base_url)."""
    srv = make_server(run_dir, host, port, max_changes=max_changes)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    t.start()
    return srv, f"http://{host}:{srv.server_address[1]}"


# --------------------------------------------------------------------------
# v0.19.1 — portless desktop transport: the same API routing, no socket at all
# --------------------------------------------------------------------------

class _LocalHandler(WaveBridgeHandler):
    """A WaveBridgeHandler that never touches a socket: one API request →
    (status, body, headers).  The HTTP plumbing (send_response/send_header/
    end_headers) is replaced by recording the values instead of writing them."""

    def send_response(self, code, message=None):  # noqa: D401
        self._status = int(code)

    def send_header(self, key, value):
        self._resp_headers[key] = value

    def end_headers(self):
        pass

    def log_message(self, fmt, *args):  # silence
        pass


class LocalApi:
    """In-process replacement for ``WaveBridgeHTTPServer`` used by the portless
    Windows desktop build.

    It exposes the same attributes the handler code reads (``session``,
    ``session_lock``, ``web_root``) and the same lifecycle methods
    (``switch_session``/``shutdown``/``server_close``), so the desktop app and
    the WaveBridgeHandler routing can be reused unchanged — but no TCP socket is
    ever opened and no port number exists.
    """

    def __init__(self, session: RunSession, web_root: Optional[str] = None):
        self.session = session
        self.web_root = web_root or web_dir()
        self.session_lock = threading.Lock()
        self.boot = BootTracker(self)

    def switch_session(self, run_dir: str) -> RunSession:
        new = RunSession(run_dir)
        with self.session_lock:
            self.session = new
        try:
            self.boot.reset()
        except Exception:
            pass
        try:
            from .sigtrace import clear_caches as _clear_trace_caches
            _clear_trace_caches()
        except Exception:
            pass
        return new

    def shutdown(self) -> None:  # parity with the HTTP server lifecycle
        pass

    def server_close(self) -> None:
        pass

    def dispatch(self, method: str, path: str, body: Any = None) -> Dict[str, Any]:
        """Run one API request through WaveBridgeHandler's routing.

        Returns ``{"ok": True, "status": int, "body": str, "content_type": str}``
        (the JS bridge turns this into a ``Response``).
        """
        m = (method or "GET").upper()
        data = b""
        if body is not None:
            data = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        h = _LocalHandler.__new__(_LocalHandler)
        h.server = self
        h.command = "POST" if m == "POST" else "GET"
        h.path = path
        h.request_version = "HTTP/1.1"
        h.headers = {"Content-Length": str(len(data)), "Content-Type": "application/json"}
        h.rfile = io.BytesIO(data)
        h.wfile = io.BytesIO()
        h._status = 200
        h._resp_headers = {}
        h.client_address = ("local", 0)
        h.close_connection = True
        try:
            if h.command == "POST":
                h.do_POST()
            else:
                h.do_GET()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            h._status = 500
            h.wfile = io.BytesIO(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}).encode("utf-8"))
            h._resp_headers = {"Content-Type": "application/json; charset=utf-8"}
        return {
            "ok": True,
            "status": int(getattr(h, "_status", 200)),
            "body": h.wfile.getvalue().decode("utf-8", "replace"),
            "content_type": h._resp_headers.get("Content-Type", "application/json; charset=utf-8"),
        }


def make_local_api(run_dir: str, max_changes: Optional[int] = None) -> LocalApi:
    """Portless equivalent of ``make_server``: in-process API for one run."""
    return LocalApi(RunSession(run_dir, max_changes=max_changes))

    """Start the viewer in a daemon thread; returns (server, base_url)."""
    srv = make_server(run_dir, host, port, max_changes=max_changes)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    t.start()
    return srv, f"http://{host}:{srv.server_address[1]}"
