"""WaveBridge Desktop — native window shell around the offline viewer.

WaveBridge's viewer is a zero-dependency HTML/Canvas app served by the local
stdlib HTTP server.  This module wraps that exact UI in a native desktop
window (WebView2 on Windows, WKWebView on macOS, WebKitGTK on Linux) via
``pywebview``, so WaveBridge runs as a standalone application — no browser,
no address bar, no "web UI" feel, while keeping the same portable codebase.

Run::

    wavebridge desktop                          # open the newest known run
    wavebridge desktop examples/counter/runs/demo
    wavebridge desktop <run_dir> --width 1600 --height 960

Inside the window, the "打开 Run…" button lets the user pick another run
directory (native folder dialog); recent runs can be re-opened from the
same m

Design notes
------------
* The HTTP server still binds 127.0.0.1 only (random free port) — it is an
  internal channel between the page and the Python core, not a public web UI.
* ``private_mode=False`` + a per-user ``storage_path`` so the viewer's
  localStorage (wave rows, layout, view state) survives restarts.
* Window geometry is persisted in ``~/.wavebridge/desktop.json``.
* Everything degrades gracefully: if pywebview / a GUI backend is missing
  the command prints an actionable message and points to ``wavebridge view``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
from typing import Any, Dict, List, Optional

from . import __version__
from .paths import workspace_root

STATE_DIR = os.path.join(os.path.expanduser("~"), ".wavebridge")
DESKTOP_STATE = os.path.join(STATE_DIR, "desktop.json")
WEBVIEW_DATA = os.path.join(STATE_DIR, "webview_data")
SESSIONS_DIR = os.path.join(STATE_DIR, "sessions")

# v0.26.0: file-picker filter for the waveform formats WaveBridge can read
_WAVE_PICKER = "波形文件 (*.vcd;*.vcd.gz;*.vcd.bz2;*.vcd.xz;*.fst;*.ghw;*.fsdb;*.vpd;*.wlf;*.wlf.gz;*.shm;*.vwdb)"


# --------------------------------------------------------------------------
# run discovery
# --------------------------------------------------------------------------

def _list_known_runs() -> List[dict]:
    """Recent runs from the current directory, the repo examples and ~/wavebridge."""
    try:
        from .mcp_server import _list_runs

        return _list_runs()
    except Exception:
        return []


def _resolve_initial_run(run_dir: Optional[str]) -> Optional[str]:
    if run_dir:
        p = os.path.abspath(run_dir)
        if os.path.isfile(os.path.join(p, "run.json")):
            return p
        if os.path.isdir(os.path.join(p, "runs")):
            runs = []
            for name in os.listdir(os.path.join(p, "runs")):
                d = os.path.join(p, "runs", name)
                if os.path.isfile(os.path.join(d, "run.json")):
                    runs.append((os.path.getmtime(os.path.join(d, "run.json")), d))
            if runs:
                return max(runs)[1]
        return None
    # v0.14: no automatic project on startup — an explicit argument only.
    # Launching the desktop app without arguments shows the welcome hub
    # (open a project folder / filelist / waveform, or pick a recent project).
    return None


# --------------------------------------------------------------------------
# state (window geometry)
# --------------------------------------------------------------------------

def _load_desktop_state() -> dict:
    try:
        with open(DESKTOP_STATE, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_desktop_state(data: dict) -> None:
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(DESKTOP_STATE, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _rect_on_some_screen(screens, x: int, y: int, w: int, h: int) -> bool:
    """True when the saved window rectangle is comfortably visible on a screen."""
    for s in screens or []:
        sx, sy = int(getattr(s, "x", 0) or 0), int(getattr(s, "y", 0) or 0)
        sw, sh = int(s.width), int(s.height)
        # at least a 200x100 corner of the title bar must be inside this screen
        if x + min(w, 200) > sx and x < sx + sw and y + 40 > sy and y < sy + sh - 80:
            return True
    return False


# --------------------------------------------------------------------------
# Win32 helpers: reliable placement on HiDPI / multi-monitor desktops.
# pywebview's x/y handling mixes logical and physical pixels on Windows, so
# after the window exists we place it ourselves in physical pixels (centred
# on the primary monitor's work area) and normalise geometry when saving.
# --------------------------------------------------------------------------

def _win32_find_window() -> Optional[int]:
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if buf.value.startswith("WaveBridge"):
                        found.append(hwnd)
            return True

        user32.EnumWindows(cb, 0)
        return found[0] if found else None
    except Exception:
        return None


def _win32_metric() -> tuple:
    """Return (scale, work_rect_physical) for the primary monitor."""
    if os.name != "nt":
        return 1.0, None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        user32.SetProcessDPIAware()
        hdc = user32.GetDC(0)
        dpi = gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        user32.ReleaseDC(0, hdc)
        scale = (dpi or 96) / 96.0
        rc = wintypes.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rc), 0)  # SPI_GETWORKAREA
        return scale, (rc.left, rc.top, rc.right, rc.bottom)
    except Exception:
        return 1.0, None


def _win32_monitors() -> list:
    """All monitors as physical-pixel rects: [{mon, work, primary}].

    Used so the window can live on a **secondary** screen: saved geometry is
    restored onto the monitor it was on, and ``--screen N`` centres on the
    N-th monitor (EnumDisplayMonitors order, primary usually 0).
    """
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()
        out = []

        class _MI(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        _PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HMONITOR, wintypes.HDC,
                                   ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

        def _cb(hmon, hdc, lprect, lparam):
            mi = _MI()
            mi.cbSize = ctypes.sizeof(_MI)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r, w = mi.rcMonitor, mi.rcWork
                out.append({"mon": (r.left, r.top, r.right, r.bottom),
                            "work": (w.left, w.top, w.right, w.bottom),
                            "primary": bool(mi.dwFlags & 1)})
            return True

        user32.EnumDisplayMonitors(0, 0, _PROC(_cb), 0)
        return out
    except Exception:
        return []


def _win32_place_window(width: int, height: int, saved: Optional[tuple] = None,
                        screen: Optional[int] = None, maximized: bool = False) -> None:
    """Place the window using physical pixels.

    Priority:  ``screen`` (explicit monitor)  >  ``saved=(x, y, w, h)`` logical
    geometry restored on whichever monitor it maps to (so a window left on a
    secondary screen reopens there)  >  centre of the primary work area.
    """
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = _win32_find_window()
        if not hwnd:
            return
        scale, work = _win32_metric()
        if not work:
            return
        mons = _win32_monitors()
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010

        def _center(rect, pw, ph):
            wl, wt, wr, wb = rect
            aw, ah = wr - wl, wb - wt
            pw = min(pw, aw)
            ph = min(ph, ah)
            return wl + max(0, (aw - pw) // 2), wt + max(0, (ah - ph) // 2), pw, ph

        placed = None
        if screen is not None and mons and 0 <= int(screen) < len(mons):
            wl, wt, wr, wb = mons[int(screen)]["work"]
            pw = min(max(1024, int(round(width * scale))), wr - wl)
            ph = min(max(680, int(round(height * scale))), wb - wt)
            placed = _center(mons[int(screen)]["work"], pw, ph)
        elif saved and saved[0] is not None and saved[1] is not None:
            sx, sy, sw, sh = (float(v) for v in saved)
            pw = max(1024, int(round(sw * scale)))
            ph = max(680, int(round(sh * scale)))
            px = int(round(sx * scale))
            py = int(round(sy * scale))
            # choose the monitor with the largest intersection with the saved rect
            best, best_area = None, 0
            for m in mons:
                ml, mt, mr, mb = m["mon"]
                ix = max(0, min(px + pw, mr) - max(px, ml))
                iy = max(0, min(py + ph, mb) - max(py, mt))
                if ix * iy > best_area:
                    best, best_area = m, ix * iy
            if best is not None and best_area > 0:
                wl, wt, wr, wb = best["work"]
                pw = min(pw, wr - wl)
                ph = min(ph, wb - wt)
                px = min(max(px, wl), wr - pw)
                py = min(max(py, wt), wb - ph)
                placed = (px, py, pw, ph)
        if placed is None:
            wl, wt, wr, wb = work
            pw = min(max(1024, int(round(width * scale))), wr - wl)
            ph = min(max(680, int(round(height * scale))), wb - wt)
            placed = _center(work, pw, ph)
        px, py, pw, ph = placed
        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        ctypes.windll.user32.SetWindowPos(hwnd, 0, px, py, pw, ph, SWP_NOZORDER | SWP_NOACTIVATE)
        if maximized:
            # v0.17.0: a window that was closed maximized reopens maximized
            ctypes.windll.user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        try:
            _win32_style_titlebar()
        except Exception:
            pass
    except Exception:
        pass


def _win32_style_titlebar() -> None:
    """v0.11: make the native Windows title bar match the dark editor UI.

    Uses DWM attributes (Windows 10 2004+ for immersive dark mode; Windows 11
    for the exact caption/text/border colours): caption #1e1e1e, text #d4d4d4,
    border #3c3c3c — the same palette as the web UI.  Silently no-ops on older
    Windows or non-Windows; the app stays fully usable.
    """
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = _win32_find_window()
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long

        def set_attr(attr: int, value: int) -> None:
            try:
                v = wintypes.DWORD(value)
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
            except Exception:
                pass

        def colorref(hex_rgb: str) -> int:
            h = hex_rgb.lstrip("#")
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            return r | (g << 8) | (b << 16)

        # 1 = dark title bar; 20 is the current attribute, 19 the pre-20H1 one.
        set_attr(20, 1)
        set_attr(19, 1)
        # Windows 11: exact colours (no-op / ignored on Windows 10).
        set_attr(35, colorref("#1e1e1e"))   # DWMWA_CAPTION_COLOR
        set_attr(36, colorref("#d4d4d4"))   # DWMWA_TEXT_COLOR
        set_attr(34, colorref("#3c3c3c"))   # DWMWA_BORDER_COLOR
    except Exception:
        pass


def _win32_current_geometry() -> Optional[dict]:
    """Logical (96-dpi) window geometry for persistence."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = _win32_find_window()
        if not hwnd:
            return None
        rc = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rc))
        if rc.right - rc.left < 200:
            return None
        # v0.17.0: remember whether the window was maximized, and store the
        # NORMAL (restored) rectangle so a maximized window reopens maximized
        # and un-maximizing still lands at a sensible size.
        is_max = bool(ctypes.windll.user32.IsZoomed(hwnd))
        if is_max:
            try:
                class _WINDOWPLACEMENT(ctypes.Structure):
                    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT),
                                ("showCmd", wintypes.UINT), ("ptMinPosition", wintypes.POINT),
                                ("ptMaxPosition", wintypes.POINT), ("rcNormalPosition", wintypes.RECT),
                                ("rcDevice", wintypes.RECT)]
                wp = _WINDOWPLACEMENT()
                wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
                if ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
                    if wp.rcNormalPosition.right - wp.rcNormalPosition.left >= 200:
                        rc = wp.rcNormalPosition
            except Exception:
                pass
        scale, _work = _win32_metric()
        return {
            "width": int(round((rc.right - rc.left) / scale)),
            "height": int(round((rc.bottom - rc.top) / scale)),
            "x": int(round(rc.left / scale)),
            "y": int(round(rc.top / scale)),
            "maximized": is_max,
        }
    except Exception:
        return None


def _icon_path() -> Optional[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("wavebridge.ico", "wavebridge.png"):
        p = os.path.join(here, "assets", name)
        if os.path.exists(p):
            return p
    return None


# --------------------------------------------------------------------------
# JS API exposed to the page as window.pywebview.api
# --------------------------------------------------------------------------

# v0.19.1: portless desktop transport.  On Windows the WebView2 window loads the
# viewer from this virtual host (mapped to web/ or web_assets/) and every
# /api/* fetch is routed through window.pywebview.api.wb_api → LocalApi —
# no HTTP server, no TCP port.
LOCAL_HOST = "wavebridge.local"
LOCAL_BASE = f"https://{LOCAL_HOST}/index.html"
DESKTOP_BOOT_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'><title>WaveBridge</title>"
    "<style>html,body{margin:0;height:100%;background:#06090d;color:#7c8ea3;"
    "font:13px 'Segoe UI',sans-serif;display:flex;align-items:center;"
    "justify-content:center}</style></head><body><div>WaveBridge …</div></body></html>"
)


class DesktopApi:
    """Methods callable from the page via ``window.pywebview.api.*``."""

    def __init__(self, app: "DesktopApp"):
        self._app = app

    def open_run(self) -> dict:
        """Show a native folder picker and open the chosen run directory."""
        return self._app.open_run_dialog()

    def open_run_path(self, path: str) -> dict:
        return self._app.open_path(path)

    def recent_runs(self) -> list:
        return self._app.recent_runs()

    # ---- v0.14 welcome hub / manual projects --------------------------------
    def pick_project(self) -> dict:
        """Welcome hub → 选择项目文件夹… (folder with RTL / .f / runs)."""
        return self._app.pick_project()

    def pick_filelist(self) -> dict:
        """Welcome hub → 打开 filelist (.f)…"""
        return self._app.pick_filelist()

    def pick_wave(self) -> dict:
        """Welcome hub → 打开波形文件 (VCD / FSDB / FST / GHW)…"""
        return self._app.pick_wave()

    def pick_wave_file(self) -> dict:
        """v0.31.0: pick a waveform file only (path returned to the page).

        Used by 「关闭波形」→「打开波形文件…」 to swap the wave of the CURRENT
        project: the page then POSTs /api/project/update {wave_file} so the RTL
        and top stay untouched (unlike pick_wave, which opens a manual project
        built from the file's folder)."""
        picked = self._app._pick("open", start=self._app._start_dir(),
                                 file_types=(_WAVE_PICKER, "所有文件 (*.*)"))
        if not picked:
            return {"ok": False, "cancelled": True}
        return {"ok": True, "path": os.path.abspath(picked[0])}

    def pick_rtl(self) -> dict:
        """Welcome hub → 添加 RTL 文件… (create a manual project)."""
        return self._app.pick_rtl_files()

    def new_project(self) -> dict:
        """Welcome hub → 新建空白项目（选一个文件夹作为项目根）."""
        return self._app.new_project_dialog()

    def recent_projects(self) -> list:
        return self._app.recent_projects()

    def open_project_id(self, pid: str) -> dict:
        return self._app.open_project_id(pid)

    def open_convert(self) -> dict:
        """Welcome hub → 波形转换…: open the first project-less window with the convert dialog."""
        return self._app.open_convert_dialog()

    def select_recent(self, run_dir: str) -> dict:
        return self._app.open_run(run_dir)

    def close_run(self) -> dict:
        """Return to the start screen (no run loaded)."""
        return self._app.show_landing()

    # ---- menu-bar actions (v0.3) -------------------------------------------
    def open_wave_file(self) -> dict:
        """File → 打开波形文件…: open a standalone VCD/FST/GHW/FSDB waveform."""
        return self._app.open_wave_file()

    def open_rtl_files(self) -> dict:
        """File → 打开 RTL 文件…: add .v/.sv/.vh/.svh files to the source list."""
        return self._app.open_rtl_files()

    def run_current(self, backend: str = "auto") -> dict:
        """仿真 → 运行当前项目: run the current project's simulation, then reload."""
        return self._app.run_current(backend or "auto")

    def choose_and_run(self) -> dict:
        """仿真 → 打开项目并运行…: pick a project folder and run it."""
        return self._app.choose_and_run()

    def sim_status(self) -> dict:
        return self._app.sim_status()

    def check_sim_tools(self) -> dict:
        return self._app.check_sim_tools()

    def app_info(self) -> dict:
        info = {"name": "WaveBridge", "version": __version__, "desktop": True,
                "platform": sys.platform, "run": (self._app.run or {}).get("run_id"),
                "project_dir": self._app.project_dir}
        try:
            from .adapters import find_tool
            info["tools"] = {k: find_tool(k) for k in ("iverilog", "vvp", "verilator", "gtkwave", "fst2vcd")}
        except Exception:
            pass
        return info

    def wb_api(self, method: str, path: str, body: Optional[str] = None) -> dict:
        """v0.19.1: in-process API call from the desktop page (portless transport).

        The page's fetch("/api/...") is routed here by src/desktop-bridge.js.
        Returns {ok, status, body (JSON text), content_type} — the JS bridge
        turns it into a Response.
        """
        app = self._app
        try:
            from .server import LocalApi

            srv = app.server
            if not isinstance(srv, LocalApi):
                return {"ok": False, "status": 503,
                        "body": '{"ok":false,"error":"local API is not active"}',
                        "content_type": "application/json; charset=utf-8"}
            return srv.dispatch(method, path, body)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "status": 500,
                    "body": json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}),
                    "content_type": "application/json; charset=utf-8"}

    def quit(self) -> None:
        try:
            self._app.window.destroy()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Desktop app controller
# --------------------------------------------------------------------------

class DesktopApp:
    def __init__(self, run_dir: Optional[str], width: int, height: int, debug: bool = False,
                 screen: Optional[int] = None):
        self.initial_run = _resolve_initial_run(run_dir)
        self.width = width
        self.height = height
        self.debug = debug
        # --screen N: centre on the N-th monitor (0-based, Windows); else the
        # window reopens where it was last closed (may be a secondary screen).
        self.screen = screen
        self.window = None
        self.server = None          # WaveBridgeHTTPServer
        self.base_url = ""
        self.run: Optional[dict] = None
        self.project_dir: Optional[str] = None
        self._lock = threading.RLock()
        self._landing_html = ""
        self._sim: dict = {"running": False}
        self._sim_thread: Optional[threading.Thread] = None
        self._last_sim: Optional[dict] = None

    # ---- server lifecycle -------------------------------------------------
    def _use_local_transport(self) -> bool:
        """v0.19.1: True → no HTTP server / no port (WebView2 virtual host + wb_api)."""
        mode = os.environ.get("WAVEBRIDGE_DESKTOP_TRANSPORT", "").strip().lower()
        if mode in ("http", "server", "port"):
            return False
        if mode in ("local", "virtual", "portless", "auto", "1", "true"):
            return os.name == "nt"
        return os.name == "nt"

    def _ensure_virtual_host(self) -> bool:
        """Serve https://wavebridge.local/* from the viewer folder inside WebView2.

        v0.19.1: SetVirtualHostNameToFolderMapping raises NotImplementedException on
        the installed WebView2 runtime (SDK/runtime interface mismatch), so we
        install a WebResourceRequested handler that answers the request with a
        CreateWebResourceResponse MemoryStream.  Still no TCP socket/port.
        """
        if getattr(self, "_virtual_host_ready", False):
            return True
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext
            from System.IO import MemoryStream

            from .paths import safe_join, web_dir
        except Exception:
            return False
        win = self.window
        if win is None:
            return False
        try:
            bf = getattr(win, "native", None)
            chrome = getattr(bf, "browser", None)
            wv = getattr(chrome, "webview", None) or getattr(bf, "webview", None)
            core = getattr(wv, "CoreWebView2", None) if wv is not None else None
            if core is None:
                return False
            web_root = web_dir()
            mime = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                    ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                    ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml",
                    ".png": "image/png", ".jpg": "image/jpeg", ".ico": "image/x-icon",
                    ".woff2": "font/woff2", ".map": "application/json; charset=utf-8"}

            def handler(sender, args):
                try:
                    import urllib.parse as _up

                    pu = _up.urlsplit(str(args.Request.Uri))
                    if pu.hostname != LOCAL_HOST:
                        return
                    rel = _up.unquote(pu.path).lstrip("/") or "index.html"
                    fp = safe_join(web_root, rel)
                    if not fp or not os.path.isfile(fp):
                        fp = os.path.join(web_root, "index.html")
                    with open(fp, "rb") as fh:
                        data = fh.read()
                    ext = os.path.splitext(fp)[1].lower()
                    ct = mime.get(ext, "application/octet-stream")
                    stream = MemoryStream(data)
                    args.Response = core.Environment.CreateWebResourceResponse(
                        stream, 200, "OK", f"Content-Type: {ct}")
                except Exception:
                    pass

            core.AddWebResourceRequestedFilter(f"https://{LOCAL_HOST}/*",
                                               CoreWebView2WebResourceContext.All)
            core.WebResourceRequested += handler
            self._virtual_host_handler = handler  # keep the delegate alive
            self._virtual_host_ready = True
            return True
        except Exception:
            return False

    def _start_for_run(self, run_dir: str) -> dict:
        from .server import serve_background
        from .session import RunSession

        run_dir = os.path.abspath(run_dir)
        if not os.path.isfile(os.path.join(run_dir, "run.json")):
            return {"ok": False, "error": f"该目录不是 WaveBridge run（缺少 run.json）：{run_dir}"}
        local = self._use_local_transport()
        reused_server = self.server is not None
        try:
            if local:
                # v0.19.1: no socket at all — in-process API + WebView2 virtual host
                from .server import LocalApi

                if isinstance(self.server, LocalApi):
                    srv = self.server
                    s = srv.switch_session(run_dir)
                    reused_server = True
                else:
                    srv = LocalApi(RunSession(run_dir))
                    s = srv.session
                    reused_server = False
                base = LOCAL_BASE
            elif reused_server:
                # v0.19.0: same window + SAME port — swap the served session in place
                # (the old code spun up a new HTTP server on every run switch).
                srv = self.server
                s = srv.switch_session(run_dir)
                base = self.base_url.rstrip("/")
            else:
                srv, base = serve_background(run_dir, port=0)
                s = srv.session
            # v0.31.0: do NOT touch s.wave / s.index here.  This used to force the
            # whole load (13 GB header / .wbw index build / pyslang source index)
            # BEFORE the window was even told to navigate → the progress overlay
            # only appeared after several seconds ("卡几秒才弹进度条").  The
            # page now loads instantly, the inline #boot-overlay paints at once and
            # BootTracker (/api/boot) drives the real stages.
            run_meta = {}
            try:
                with open(os.path.join(run_dir, "run.json"), "r", encoding="utf-8") as fh:
                    run_meta = json.load(fh) or {}
            except Exception:
                run_meta = {}
            info = {
                "run_dir": run_dir,
                "run_id": run_meta.get("run_id"),
                "project": run_meta.get("project"),
                "status": run_meta.get("status"),
                "summary": run_meta.get("summary"),
                "signals": 0,   # filled in by the page once the load finishes
                "wave_error": None,
            }
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"无法打开 run：{type(e).__name__}: {e}"}
        old = self.server
        self.server = srv
        self.base_url = base if base.endswith("index.html") else base.rstrip("/") + "/"
        self.run = info
        try:
            self.project_dir = s.project_dir
        except Exception:
            pass
        try:
            # A small local log helps diagnostics (the windowed exe has no console).
            with open(os.path.join(STATE_DIR, "desktop.log"), "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} run={run_dir} url={self.base_url} "
                         f"(load deferred to /api/boot)\n")
        except Exception:
            pass
        if old is not None and not reused_server:
            try:
                old.shutdown()
                old.server_close()
            except Exception:
                pass
        # v0.19.0: publish this GUI instance (pid + url) for MCP / CLI "open in the
        # running window" (guictl.read_state / send_open).
        try:
            from . import guictl

            guictl.write_state(pid=os.getpid(), url=self.base_url, run_dir=run_dir,
                               run_id=info.get("run_id") or "", project=info.get("project") or "")
        except Exception:
            pass
        return {"ok": True, "run": info, "url": self.base_url}

    def _focus_window(self) -> None:
        """v0.19.0: bring the existing window to the front (after an MCP/CLI switch)."""
        try:
            if os.name == "nt":
                import ctypes

                h = _win32_find_window()
                if h:
                    u = ctypes.windll.user32
                    if u.IsIconic(h):
                        u.ShowWindow(h, 9)  # SW_RESTORE only when minimized (keeps maximized layout)
                    u.SetForegroundWindow(h)
                    return
            w = self.window
            if w is not None:
                w.restore()
        except Exception:
            pass

    def _title(self) -> str:
        if self.run:
            return f"WaveBridge — {self.run.get('project') or 'run'} / {self.run.get('run_id') or ''}".rstrip(" /")
        return "WaveBridge — 波形桥"

    def open_run(self, run_dir: str) -> dict:
        with self._lock:
            res = self._start_for_run(run_dir)
            if not res.get("ok"):
                return res
            if self.window is not None:
                try:
                    if self._use_local_transport() and not self._ensure_virtual_host():
                        return {"ok": False, "error": "无法启用 WebView2 虚拟主机（portless 模式）"}
                    self.window.load_url(self.base_url)
                    self.window.set_title(self._title())
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "error": f"加载页面失败: {e}"}
            return res

    # ---- v0.14 manual projects ---------------------------------------------
    def recent_projects(self) -> list:
        try:
            from . import projects

            return projects.list_projects(20)
        except Exception:
            return []

    def _open_target(self, path: Optional[str]) -> dict:
        """Resolve any path (run / project dir / .f / waveform) to a session and open it."""
        from . import projects

        res = projects.open_target(path)
        if not res.get("ok"):
            self._toast_error(res.get("error") or "无法打开该路径")
            return res
        if not res.get("run_dir"):
            self.show_landing()
            return {"ok": True, "landing": True}
        return self.open_run(res["run_dir"])

    def open_path(self, path: str) -> dict:
        return self._open_target(path)

    def open_project_id(self, pid: str) -> dict:
        from . import projects

        pj = projects.load_project(pid)
        if not pj:
            self._toast_error(f"项目不存在: {pid}")
            return {"ok": False, "error": "project not found"}
        return self.open_run(pj["_dir"])

    def _pick(self, kind: str, *, allow_multiple: bool = False, start: Optional[str] = None, file_types=None) -> Optional[list]:
        """Tiny wrapper around the pywebview native dialog. kind: folder|open."""
        import webview

        try:
            folder_type = getattr(webview, "FileDialog", None)
            if kind == "folder":
                dialog = folder_type.FOLDER if folder_type is not None and hasattr(folder_type, "FOLDER") else webview.FOLDER_DIALOG
            else:
                dialog = folder_type.OPEN if folder_type is not None and hasattr(folder_type, "OPEN") else webview.OPEN_DIALOG
            picked = self.window.create_file_dialog(dialog, directory=start or "", allow_multiple=allow_multiple, file_types=file_types or ())
        except Exception as exc:  # noqa: BLE001
            self._toast_error(f"无法打开文件选择框: {exc}")
            return None
        if not picked:
            return None
        return list(picked) if isinstance(picked, (list, tuple)) else [str(picked)]

    def _start_dir(self) -> str:
        if self.project_dir and os.path.isdir(self.project_dir):
            return self.project_dir
        ex = os.path.join(workspace_root(), "examples")
        return ex if os.path.isdir(ex) else ""

    def pick_project(self) -> dict:
        picked = self._pick("folder", start=self._start_dir())
        if not picked:
            return {"ok": False, "cancelled": True}
        return self._open_target(picked[0])

    def pick_filelist(self) -> dict:
        picked = self._pick("open", start=self._start_dir(), file_types=("Filelist (*.f;*.fl;*.f_list)", "所有文件 (*.*)"))
        if not picked:
            return {"ok": False, "cancelled": True}
        return self._open_target(picked[0])

    def pick_wave(self) -> dict:
        picked = self._pick("open", start=self._start_dir(),
                            file_types=(_WAVE_PICKER, "所有文件 (*.*)"))
        if not picked:
            return {"ok": False, "cancelled": True}
        return self._open_target(picked[0])

    def pick_rtl_files(self) -> dict:
        """Create a manual project from picked RTL files (no run needed)."""
        from . import projects

        picked = self._pick("open", allow_multiple=True, start=self._start_dir(),
                            file_types=("HDL 源码 (*.v;*.sv;*.vh;*.svh)", "所有文件 (*.*)"))
        if not picked:
            return {"ok": False, "cancelled": True}
        files = [os.path.abspath(f) for f in picked if os.path.isfile(f)]
        if not files:
            return {"ok": False, "error": "没有可用的 RTL 文件"}
        # v0.14.1: open_target now understands a .v/.sv target + rtl=[...] and
        # builds the manual project rooted at the common folder of the files.
        res = projects.open_target(files[0], rtl=files)
        if not res.get("ok"):
            self._toast_error(res.get("error") or "无法创建项目")
            return res
        return self.open_run(res["run_dir"])

    def new_project_dialog(self) -> dict:
        picked = self._pick("folder", start=self._start_dir())
        if not picked:
            return {"ok": False, "cancelled": True}
        from . import projects

        res = projects.open_target(picked[0], force_project=True)
        if not res.get("ok"):
            self._toast_error(res.get("error") or "无法创建项目")
            return res
        return self.open_run(res["run_dir"])

    def open_convert_dialog(self) -> dict:
        """Open a blank manual project session and show the convert dialog."""
        from . import projects

        res = projects.open_target(None, name="convert")
        if not res.get("ok") or not res.get("run_dir"):
            self._toast_error(res.get("error") or "无法打开转换会话")
            return res
        out = self.open_run(res["run_dir"])
        if out.get("ok") and self.window is not None:
            try:
                self.window.evaluate_js("window.__wbOpenConvert && window.__wbOpenConvert()")
            except Exception:
                pass
        return out

    def open_run_dialog(self) -> dict:
        """Native folder picker → open chosen run or project."""
        import webview

        start_dir = ""
        if self.run and self.run.get("run_dir"):
            start_dir = os.path.dirname(self.run["run_dir"]) or self.run["run_dir"]
        elif os.path.isdir(os.path.join(workspace_root(), "examples")):
            start_dir = os.path.join(workspace_root(), "examples")
        try:
            folder_type = getattr(webview, "FileDialog", None)
            dialog = folder_type.FOLDER if folder_type is not None and hasattr(folder_type, "FOLDER") else webview.FOLDER_DIALOG
            picked = self.window.create_file_dialog(dialog, directory=start_dir)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"无法打开目录选择框: {e}"}
        if not picked:
            return {"ok": False, "cancelled": True}
        path = picked[0] if isinstance(picked, (list, tuple)) else str(picked)
        # If the user picked a project directory (with runs/), choose its newest run.
        if not os.path.isfile(os.path.join(path, "run.json")):
            runs = os.path.join(path, "runs")
            is_project = bool(os.path.isfile(os.path.join(path, "wavebridge.json")) or os.path.isfile(os.path.join(path, "wavebridge.toml")))
            try:
                is_project = is_project or any(
                    os.path.splitext(f)[1].lower() in (".f", ".fl", ".f_list") or os.path.splitext(f)[1].lower() in (".v", ".sv")
                    for f in os.listdir(path)
                )
            except OSError:
                pass
            if os.path.isdir(runs) and not is_project:
                cands = []
                for name in os.listdir(runs):
                    rj = os.path.join(runs, name, "run.json")
                    if os.path.isfile(rj):
                        cands.append((os.path.getmtime(rj), os.path.join(runs, name)))
                if cands:
                    path = max(cands)[1]
        res = self._open_target(path)
        if not res.get("ok"):
            self._toast_error(res.get("error") or "无法打开所选目录")
        return res

    # ---- overlay sessions: open extra waveform files / RTL files -----------
    def _new_session_dir(self, tag: str) -> str:
        os.makedirs(SESSIONS_DIR, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", tag).strip("-") or "session"
        d = os.path.join(SESSIONS_DIR, f"{base}-{ts}")
        n = 2
        while os.path.exists(d):
            d = os.path.join(SESSIONS_DIR, f"{base}-{ts}-{n}")
            n += 1
        os.makedirs(d)
        return d

    @staticmethod
    def _lang_of(path: str) -> str:
        return "systemverilog" if path.lower().endswith((".sv", ".svh")) else "verilog"

    def _base_run_dir(self) -> Optional[str]:
        if self.run and self.run.get("run_dir") and os.path.isfile(os.path.join(self.run["run_dir"], "run.json")):
            return self.run["run_dir"]
        return None

    def _make_overlay_session(self, add_rtl: Optional[List[str]] = None, wave_file: Optional[str] = None) -> dict:
        """Create a session directory that overlays the current run with new
        waveform file(s) and/or extra RTL source files, without modifying the
        original run.  Returns the new run.json dict."""
        base_dir = self._base_run_dir()
        base: dict = {}
        base_sources: List[dict] = []
        base_project = self.project_dir
        if base_dir:
            try:
                with open(os.path.join(base_dir, "run.json"), "r", encoding="utf-8-sig") as fh:
                    base = json.load(fh)
            except Exception:
                base = {}
            for s in base.get("sources") or []:
                p = s.get("path") if isinstance(s, dict) else str(s)
                if p:
                    base_sources.append({"path": p, "language": s.get("language") if isinstance(s, dict) else self._lang_of(p)})
        base_wave = base.get("wave_file") if base_dir else None
        if base_dir and base_wave and not os.path.isabs(str(base_wave)):
            base_wave = os.path.join(base_dir, str(base_wave))

        # ---- choose the wave file ------------------------------------------
        new_wave = None
        if wave_file:
            wave_file = os.path.abspath(wave_file)
            if not os.path.exists(wave_file):
                return {"ok": False, "error": f"波形文件不存在：{wave_file}"}
            from .adapters import is_wave_path, wave_extension, wave_format

            ext = wave_extension(wave_file)
            if not is_wave_path(wave_file):
                return {"ok": False, "error": f"不支持的波形文件类型 {ext or '(无扩展名)'}（支持 VCD/FST/GHW/FSDB/VPD/WLF/SHM/VWDB）"}
            if os.path.isdir(wave_file) and wave_format(wave_file) not in ("shm", "vwdb"):
                return {"ok": False, "error": f"目录不是 SHM/VWDB 波形数据库：{wave_file}"}
            if (not os.path.isdir(wave_file)) and wave_format(wave_file) in ("shm", "vwdb"):
                return {"ok": False, "error": f"{wave_format(wave_file).upper()} 波形应当是一个目录：{wave_file}"}
            try:
                from .adapters import detect_wave_format
                sniffed = detect_wave_format(wave_file)
                if sniffed:
                    ext = "." + sniffed
            except Exception:
                pass
            new_wave = wave_file
            wave_ext = ext.lstrip(".")
        else:
            wave_ext = str(base.get("waveform") or ("vcd" if str(base_wave or "").lower().endswith(".vcd") else ""))

        is_wave_session = wave_file is not None or not base_dir
        _wp = new_wave or base_wave or "session"
        _stem = os.path.splitext(os.path.basename(_wp))[0]
        if _stem.lower() in ("wave", "tb", "sim", "dump", "trace") and os.path.basename(os.path.dirname(_wp)):
            _stem = os.path.basename(os.path.dirname(_wp))
        tag = ("wave-" + re.sub(r"[^A-Za-z0-9._-]+", "-", _stem)) if is_wave_session else str(base.get("run_id") or "session")
        sess = self._new_session_dir(tag)

        # ---- overlay RTL files (copy into the session so relative paths work) ----
        sources: List[dict] = []
        seen: set = set()

        def _add_src(rel: str, language: str) -> None:
            if rel in seen:
                return
            seen.add(rel)
            sources.append({"path": rel, "language": language})

        def _copy_source(src_abs: str, rel_name: str) -> None:
            # keep the original relative path when it is safe, else put in rtl/
            rel_name = rel_name.replace("\\", "/").lstrip("/")
            if ".." in rel_name.split("/"):
                rel_name = "rtl/" + os.path.basename(rel_name)
            dst = os.path.join(sess, rel_name)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                if not os.path.exists(dst) and os.path.getsize(src_abs) <= 8 * 1024 * 1024:
                    shutil.copy2(src_abs, dst)
            except Exception:
                pass

        if base_project and base_sources:
            for s in base_sources:
                rel = s["path"]
                src_abs = rel if os.path.isabs(rel) else os.path.join(base_project, rel.replace("/", os.sep))
                if os.path.isfile(src_abs):
                    _copy_source(src_abs, rel if not os.path.isabs(rel) else "rtl/" + os.path.basename(rel))
                    _add_src(rel if not os.path.isabs(rel) else "rtl/" + os.path.basename(rel), s.get("language") or self._lang_of(rel))
        added_names: List[str] = []
        for f in add_rtl or []:
            f = os.path.abspath(f)
            if not os.path.isfile(f):
                continue
            base_name = os.path.basename(f)
            rel = "rtl/" + base_name
            n = 2
            while rel in seen:
                rel = f"rtl/{os.path.splitext(base_name)[0]}_{n}{os.path.splitext(base_name)[1]}"
                n += 1
            _copy_source(f, rel)
            _add_src(rel, self._lang_of(f))
            added_names.append(rel)
            # also its include directory, so `include "x.svh"` next to the file resolves
            inc_dir = os.path.dirname(f)
            if os.path.isdir(inc_dir):
                try:
                    extras = os.path.join(sess, "rtl_inc", str(len(added_names)))
                    os.makedirs(extras, exist_ok=True)
                    for nm in os.listdir(inc_dir):
                        if nm.lower().endswith((".svh", ".vh")) and os.path.isfile(os.path.join(inc_dir, nm)):
                            target = os.path.join(extras, nm)
                            if not os.path.exists(target):
                                shutil.copy2(os.path.join(inc_dir, nm), target)
                except Exception:
                    pass

        wave_path = new_wave if new_wave is not None else (base_wave if base_dir else None)
        log_text = None
        if base_dir:
            try:
                with open(os.path.join(base_dir, base.get("log_file") or "sim.log"), "r", encoding="utf-8", errors="replace") as fh:
                    log_text = fh.read()
            except Exception:
                log_text = None
        if log_text is None and wave_path:
            cand = os.path.splitext(wave_path)[0] + ".log"
            if os.path.isfile(cand):
                try:
                    log_text = open(cand, "r", encoding="utf-8", errors="replace").read()
                except Exception:
                    log_text = None
            if log_text is None:
                log_text = f"==== WaveBridge ====\nOpened waveform file: {wave_path}\n"

        _wstem = os.path.splitext(os.path.basename(wave_path or "wave"))[0]
        if _wstem.lower() in ("wave", "tb", "sim", "dump", "trace") and wave_path and os.path.basename(os.path.dirname(wave_path)):
            _wstem = os.path.basename(os.path.dirname(wave_path))
        run_id = f"wave-{_wstem}" if new_wave is not None else (
            f"{base.get('run_id') or 'run'}+rtl" if add_rtl else str(base.get("run_id") or "session"))
        run = {
            "schema": 1,
            "run_id": run_id,
            "project": (base.get("project") if base_dir else None) or (os.path.splitext(os.path.basename(wave_path or "wave"))[0] if wave_path else "waveform"),
            "project_dir": sess,
            "run_dir": sess,
            "top": base.get("top") if base_dir else None,
            "backend": base.get("backend") if base_dir else "external",
            "via": "desktop-session",
            "waveform": wave_ext or None,
            "wave_file": wave_path,
            "wave_error": None,
            "log_file": "sim.log",
            "sources": sources,
            "uvm": base.get("uvm") if base_dir else {"is_uvm": False, "tests": [], "errors": 0, "fatals": 0, "warnings": 0, "infos": 0},
            "exit_code": 0,
            "status": base.get("status") if (base_dir and new_wave is None) else ("passed" if base_dir and base.get("status") == "passed" and wave_path == base_wave else "view"),
            "summary": base.get("summary") if (base_dir and new_wave is None) else ("独立波形文件（会话叠加）" if new_wave is not None or not base_dir else "已加入 RTL 文件（会话叠加）"),
            "error": None,
            "started_at": base.get("started_at") if base_dir else None,
            "finished_at": base.get("finished_at") if base_dir else None,
            "duration_s": base.get("duration_s") if base_dir else None,
            "wavebridge_version": __version__,
            "overlay_of": base_dir,
            "added_rtl": added_names,
        }
        with open(os.path.join(sess, "run.json"), "w", encoding="utf-8") as fh:
            json.dump(run, fh, ensure_ascii=False, indent=2)
        with open(os.path.join(sess, "sim.log"), "w", encoding="utf-8") as fh:
            fh.write(log_text or "")
        return {"ok": True, "run_dir": sess, "run": run, "added": added_names}

    def _overlay_and_open(self, **kw) -> dict:
        res = self._make_overlay_session(**kw)
        if not res.get("ok"):
            self._toast_error(res.get("error") or "无法创建会话")
            return res
        out = self.open_run(res["run_dir"])
        if not out.get("ok"):
            return out
        out["added"] = res.get("added", [])
        return out

    def open_wave_file(self) -> dict:
        """v0.14 File → 打开波形文件…: open a VCD/FSDB/FST/GHW in a manual project
        (adds/updates the wave on the current project, or starts a new one)."""
        from . import projects

        picked = self._pick("open", start=self._start_dir(),
                            file_types=(_WAVE_PICKER, "所有文件 (*.*)"))
        if not picked:
            return {"ok": False, "cancelled": True}
        w = os.path.abspath(picked[0])
        if not os.path.exists(w):
            return {"ok": False, "error": f"波形文件不存在: {w}"}
        try:
            if self.server is not None and projects.is_manual_run(self.server.session.run_dir):
                pj = projects.ensure_project_for_run(self.server.session.run_dir)
                pj = projects.update_project(pj, wave_file=w, project_dir=pj.get("project_dir") or os.path.dirname(w))
                return self.open_run(pj["_dir"])
            # plain run or landing: seed a project from the current run (if any) and set the wave
            base_run = self.server.session.run_dir if self.server is not None else None
            if base_run and os.path.isfile(os.path.join(base_run, "run.json")):
                pj = projects.ensure_project_for_run(base_run)
                pj = projects.update_project(pj, wave_file=w)
                return self.open_run(pj["_dir"])
            res = projects.open_target(w)
            if not res.get("ok"):
                self._toast_error(res.get("error") or "无法打开波形")
                return res
            return self.open_run(res["run_dir"])
        except ValueError as exc:
            self._toast_error(str(exc))
            return {"ok": False, "error": str(exc)}

    def open_rtl_files(self) -> dict:
        """v0.14 File → 添加 RTL 文件…: add .v/.sv files to the current project
        (creates a manual project when the current session is a plain run)."""
        from . import projects

        picked = self._pick("open", allow_multiple=True, start=self._start_dir(),
                            file_types=("HDL 源码 (*.v;*.sv;*.vh;*.svh)", "所有文件 (*.*)"))
        if not picked:
            return {"ok": False, "cancelled": True}
        files = [os.path.abspath(f) for f in picked if os.path.isfile(f)]
        if not files:
            return {"ok": False, "error": "没有可选的 RTL 文件"}
        try:
            base_run = self.server.session.run_dir if self.server is not None else None
            if base_run and os.path.isfile(os.path.join(base_run, "run.json")):
                pj = projects.ensure_project_for_run(base_run)
                pd = pj.get("project_dir") or os.path.dirname(files[0])
                pj = projects.update_project(pj, add_rtl=files, project_dir=pd)
            else:
                # v0.14.1: build a manual project from the picked RTL files
                # (open_target handles a .v/.sv path + rtl=[...]).
                res = projects.open_target(files[0], rtl=files)
                if not res.get("ok"):
                    self._toast_error(res.get("error") or "无法创建手动项目")
                    return res
                pj = projects.load_project(res["run_dir"])
                if not pj:
                    self._toast_error("无法创建手动项目")
                    return {"ok": False, "error": "cannot create project"}
            return self.open_run(pj["_dir"])
        except ValueError as exc:
            self._toast_error(str(exc))
            return {"ok": False, "error": str(exc)}

    # ---- simulation from the GUI (v0.3) ------------------------------------
    def sim_status(self) -> dict:
        st = dict(self._sim)
        if st.get("running") and st.get("started"):
            st["elapsed_s"] = round(time.time() - float(st["started"]), 1)
        st.pop("started", None)
        if st.get("running"):
            st.setdefault("ok", True)
        return st

    def check_sim_tools(self) -> dict:
        try:
            from .adapters import probe_tools
            from .run import backend_status
            from .simulators import describe_all

            tools = probe_tools()
            backends = backend_status()
            out = {
                "ok": True,
                "tools": {k: {"path": v.path, "version": v.version} for k, v in tools.items()},
                "backends": {k: {"available": bool(v.get("available")), "version": v.get("version") or "", "via": v.get("via")} for k, v in backends.items()},
            }
            try:
                out["simulators"] = describe_all()
            except Exception:
                pass
            return out
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def _run_in_thread(self, project_dir: str, backend: str = "auto") -> Optional[dict]:
        """Start a simulation in a worker thread.  Returns None when started."""
        if self._sim.get("running"):
            return {"ok": False, "error": "上一次仿真仍在运行，请稍候。", "running": True}
        project_dir = os.path.abspath(project_dir)
        if not os.path.isdir(project_dir):
            return {"ok": False, "error": f"项目目录不存在：{project_dir}"}
        # v0.15.0: the ONE run button uses the simulator chosen in 设置 → 仿真器.
        # When that choice is "auto" the project's wavebridge.json backend is
        # used; run_project() applies the same precedence for the CLI.
        self._sim = {"running": True, "ok": True, "phase": "compile", "message": f"正在编译 / 仿真 {os.path.basename(project_dir)} … (backend={backend or 'auto'})", "started": time.time(), "project_dir": project_dir, "backend": backend or "auto"}

        def worker():
            from .config import ConfigError
            from .run import RunError, run_project

            res: dict
            try:
                r = run_project(project_dir, backend=(None if backend in (None, "", "auto") else backend), quiet=True)
                run_dir = r.get("run_dir")
                status = r.get("status")
                res = {"ok": status == "passed", "status": status, "summary": r.get("summary"),
                       "run_dir": run_dir, "error": r.get("error"), "duration_s": r.get("duration_s"),
                       "wave_file": r.get("wave_file"), "backend": r.get("backend"), "finished_at": time.time()}
                try:
                    with open(os.path.join(STATE_DIR, "desktop.log"), "a", encoding="utf-8") as fh:
                        fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} sim project={project_dir} backend={r.get('backend')} status={status} run={run_dir} dur={r.get('duration_s')} summary={r.get('summary')}\n")
                except Exception:
                    pass
            except (RunError, ConfigError) as e:
                res = {"ok": False, "status": "error", "error": str(e), "finished_at": time.time()}
                self._toast_error(str(e))
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "status": "error", "error": f"{type(e).__name__}: {e}", "finished_at": time.time()}
                self._toast_error(res["error"])
            self._last_sim = res
            self._sim = {"running": False, **res}
            # got a run with a waveform -> open it in the window (page reloads)
            run_dir = res.get("run_dir")
            if run_dir and os.path.isfile(os.path.join(run_dir, "run.json")) and (res.get("wave_file") or res.get("status") in ("passed", "failed")):
                try:
                    self.open_run(run_dir)
                except Exception:
                    pass

        t = threading.Thread(target=worker, name="wavebridge-sim", daemon=True)
        self._sim_thread = t
        t.start()
        return None

    def run_current(self, backend: str = "auto") -> dict:
        """Run the project of the currently open run (or the last project)."""
        pdir = self.project_dir
        if not pdir or not os.path.isdir(pdir):
            return {"ok": False, "error": "当前没有可运行的项目目录；请用「仿真 → 打开项目并运行…」选择项目。"}
        if not os.path.isfile(os.path.join(pdir, "wavebridge.json")) and not os.path.isfile(os.path.join(pdir, "wavebridge.toml")) and not any(
            f.lower().endswith((".v", ".sv")) for f in os.listdir(pdir)
        ):
            return {"ok": False, "error": f"目录中没有 wavebridge 配置或 HDL 源文件：{pdir}"}
        started = self._run_in_thread(pdir, backend)
        if started is not None:
            return started
        # Block the calling JS-API worker thread until the simulation finishes
        # (the page stays interactive and can poll sim_status()).
        t = self._sim_thread
        if t is not None:
            t.join()
        res = dict(self._last_sim or {"ok": False, "error": "仿真未产生结果"})
        res.setdefault("ok", res.get("status") == "passed")
        return res

    def choose_and_run(self) -> dict:
        import webview

        try:
            start = self.project_dir or os.path.join(workspace_root(), "examples")
            folder_type = getattr(webview, "FileDialog", None)
            dialog = folder_type.FOLDER if folder_type is not None and hasattr(folder_type, "FOLDER") else webview.FOLDER_DIALOG
            picked = self.window.create_file_dialog(dialog, directory=start)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"无法打开目录选择框: {e}"}
        if not picked:
            return {"ok": False, "cancelled": True}
        path = picked[0] if isinstance(picked, (list, tuple)) else str(picked)
        # if a run dir was picked, run its project directory
        if os.path.isfile(os.path.join(path, "run.json")):
            try:
                base = json.load(open(os.path.join(path, "run.json"), "r", encoding="utf-8-sig"))
                pd = base.get("project_dir")
                if pd and os.path.isdir(pd):
                    path = pd
            except Exception:
                pass
            if not os.path.isfile(os.path.join(path, "wavebridge.json")) and os.path.basename(os.path.dirname(path)) == "runs":
                path = os.path.dirname(os.path.dirname(path))
        return self.run_current("auto") if os.path.abspath(path) == os.path.abspath(self.project_dir or "") else self._run_project_dir(path)

    def _run_project_dir(self, project_dir: str) -> dict:
        """Run an arbitrary project folder chosen in the UI, then open its run."""
        old_project = self.project_dir
        self.project_dir = os.path.abspath(project_dir)
        try:
            return self.run_current("auto")
        finally:
            if self._last_sim and not self._last_sim.get("run_dir"):
                self.project_dir = old_project

    def recent_runs(self) -> list:
        runs = _list_known_runs()
        out = []
        for r in runs[:30]:
            out.append({
                "run_dir": r.get("run_dir"), "run_id": r.get("run_id"), "project": r.get("project"),
                "status": r.get("status"), "summary": r.get("summary"),
                "backend": r.get("backend"), "wave_file": r.get("wave_file"),
                "waveform": r.get("waveform"), "started_at": r.get("started_at"),
                "uvm": r.get("uvm"),
            })
        return out

    def _toast_error(self, msg: str) -> None:
        try:
            if self.window is not None:
                self.window.evaluate_js(
                    "(function(m){ if (window.__wbDesktopToast) window.__wbDesktopToast(m); "
                    "else { var d=document.createElement('div'); d.textContent=m; "
                    "d.style.cssText='position:fixed;top:70px;left:50%;transform:translateX(-50%);z-index:99999;background:#2b171c;color:#ffb3ba;border:1px solid #ff5d6c;padding:8px 14px;border-radius:8px;font:12px sans-serif';"
                    "document.body.appendChild(d); setTimeout(function(){d.remove()},4000);} })(%s)"
                    % json.dumps(msg, ensure_ascii=False)
                )
        except Exception:
            pass

    # ---- landing / start screen (no run yet) ------------------------------
    def _landing_page(self) -> str:
        runs = _list_known_runs()[:40]
        import html as _html

        rows = []
        for r in runs:
            st = str(r.get("status") or "").lower()
            cls = "pass" if st == "passed" else ("fail" if st in ("failed", "compile_error", "timeout", "error") else "")
            rows.append(
                "<button class='item run {cls}' data-path=\"{path}\" title=\"{path}\">"
                "<span class='dot'></span><span class='name'>{proj}</span>"
                "<code>{rid}</code><span class='meta'>{status} · {wave}</span></button>".format(
                    cls=cls, path=_html.escape(r.get("run_dir") or "", quote=True),
                    proj=_html.escape(str(r.get("project") or "")), rid=_html.escape(str(r.get("run_id") or "")),
                    status=_html.escape(str(r.get("status") or "")), wave=_html.escape(str(r.get("wave_file") or "-")),
                )
            )
        run_html = "".join(rows) if rows else "<div class='empty'>还没有任何 run。<br>用 <code>wavebridge run &lt;项目目录&gt;</code> 生成 run 后可在这里打开，或直接点上方「打开项目文件夹…」/「打开波形文件…」。</div>"
        projects = []
        try:
            from . import projects as _projects

            for p in _projects.list_projects(20):
                wave = str(p.get("wave") or "")
                projects.append(
                    "<button class='item' data-project-id=\"{pid}\" title=\"{title}\">"
                    "<span class='name'>{name}</span><code>{rtl} RTL{top}{fl}</code>"
                    "<span class='meta'>{wave}</span></button>".format(
                        pid=_html.escape(str(p.get("id") or ""), quote=True),
                        title=_html.escape((p.get("project_dir") or "") + "\n" + wave, quote=True),
                        name=_html.escape(str(p.get("name") or p.get("id") or "")),
                        rtl=int(p.get("rtl_count") or 0),
                        top=(" · top " + _html.escape(str(p.get("top")))) if p.get("top") else "",
                        fl=" · .f" if p.get("filelist") else "",
                        wave=_html.escape(wave.replace("\\", "/").split("/")[-1] if wave else "无波形"),
                    )
                )
        except Exception:
            pass
        proj_html = "".join(projects) if projects else "<div class='empty'>还没有手动项目。<br>点上方「打开项目文件夹…」「打开 filelist…」「添加 RTL 文件…」或「新建空白项目…」创建。</div>"
        return LANDING_HTML.replace("{{RUNS}}", run_html).replace("{{PROJECTS}}", proj_html).replace("{{VERSION}}", __version__)

    def show_landing(self) -> dict:
        with self._lock:
            if self.window is not None:
                try:
                    self.window.load_html(self._landing_page())
                    self.window.set_title("WaveBridge — 波形桥")
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "error": str(e)}
            return {"ok": True}

    # ---- run ---------------------------------------------------------------
    def run_app(self) -> int:
        try:
            import webview
        except Exception as e:  # pragma: no cover
            print("[WaveBridge] 桌面模式需要 pywebview：pip install \"wavebridge[desktop]\"", file=sys.stderr)
            print(f"[WaveBridge] ({type(e).__name__}: {e})  仍可使用 `wavebridge view <run>` 在浏览器中查看。", file=sys.stderr)
            return 2

        # v0.19.0: one desktop window per machine.  If one is already running, hand
        # the requested run to it (guictl command file) and exit — no 2nd window,
        # no 2nd server/port.
        try:
            from . import guictl

            other = guictl.read_state()
        except Exception:
            other = None
        if other and int(other.get("pid") or 0) != os.getpid():
            try:
                guictl.send_open(self.initial_run)
            except Exception:
                pass
            try:
                if os.name == "nt":
                    import ctypes

                    h = _win32_find_window()
                    if h:
                        u = ctypes.windll.user32
                        if u.IsIconic(h):
                            u.ShowWindow(h, 9)
                        u.SetForegroundWindow(h)
            except Exception:
                pass
            print(f"[WaveBridge] 桌面窗口已在运行 (pid {other.get('pid')})，已让它打开该 run。")
            return 0

        state = _load_desktop_state()
        # geometry from saved state / args; clamp to the primary screen and
        # centre the first window there (multi-monitor / HiDPI setups).
        width = int(state.get("width") or self.width)
        height = int(state.get("height") or self.height)
        x = state.get("x")
        y = state.get("y")
        if not (isinstance(x, int) and isinstance(y, int)):
            x = y = None
        try:
            screens = list(webview.screens)
            primary = screens[0] if screens else None
        except Exception:
            primary = None
        if primary is not None:
            sw, sh = int(primary.width), int(primary.height)
            width = max(1024, min(width, max(1024, sw - 24)))
            height = max(680, min(height, max(680, sh - 48)))
            if x is None or y is None or not _rect_on_some_screen(screens, x, y, width, height):
                x = max(0, (sw - width) // 2 + int(getattr(primary, "x", 0) or 0))
                y = max(0, (sh - height) // 2 + int(getattr(primary, "y", 0) or 0))
        else:
            width = max(1024, min(width, 7680))
            height = max(680, min(height, 4320))

        os.makedirs(WEBVIEW_DATA, exist_ok=True)
        api = DesktopApi(self)

        # start the run (if any) before creating the window so the title is right
        url: Any = None
        if self.initial_run:
            res = self._start_for_run(self.initial_run)
            if res.get("ok"):
                url = self.base_url
            else:
                self._pending_error = res.get("error")
        if url is None:
            # no run available: show landing page (also works as the start menu)
            from .server import serve_background

            # a tiny server is still needed to talk to the API from load_html pages;
            # pywebview's load_html has no http origin, so we simply use the
            # landing html and its inline JS calls window.pywebview.api.
            url = None

        title = self._title()
        # v0.19.1: portless mode — the window starts on a tiny placeholder, then
        # (on first loaded) the virtual host is mapped and the real page loads
        # from https://wavebridge.local/index.html.
        virtual_pending = bool(url is not None and self._use_local_transport())
        win_url = "" if (url is None or virtual_pending) else url
        win_html = (DESKTOP_BOOT_HTML if virtual_pending
                    else (None if url is not None else self._landing_page()))
        window = webview.create_window(
            title, win_url, html=win_html,
            js_api=api, width=width, height=height, x=x, y=y,
            min_size=(1024, 680), resizable=True, background_color="#06090d",
            text_select=True, zoomable=False, confirm_close=False,
        )
        self.window = window
        self._gui_closing = False
        try:
            from . import guictl

            guictl.write_state(pid=os.getpid(), url=self.base_url or "",
                               run_dir=(self.run or {}).get("run_dir") or "")
        except Exception:
            pass

        def _watch_gui_commands():
            # v0.19.0: guictl.send_open(...) → switch this window to that run.
            try:
                from . import guictl
            except Exception:
                return
            try:
                c0 = guictl.read_cmd()
                last_seq = c0.get("seq") if c0 else None
            except Exception:
                last_seq = None
            while not getattr(self, "_gui_closing", False):
                try:
                    cmd = guictl.read_cmd()
                    if cmd and cmd.get("seq") != last_seq:
                        last_seq = cmd.get("seq")
                        rd = cmd.get("run_dir") or ""
                        if rd and os.path.isfile(os.path.join(rd, "run.json")):
                            self.open_run(rd)
                        if cmd.get("focus", True):
                            self._focus_window()
                except Exception:
                    pass
                time.sleep(0.4)

        threading.Thread(target=_watch_gui_commands, daemon=True, name="wb-gui-watch").start()

        def on_loaded():
            try:
                # Let the page know it is running inside the desktop shell.
                window.evaluate_js(
                    "window.__wavebridgeDesktop = true; document.documentElement.classList.add('is-desktop');"
                )
                if getattr(self, "_pending_error", None):
                    self._toast_error(self._pending_error)
                    self._pending_error = None
            except Exception:
                pass
            # v0.19.1: first load is the placeholder → enable the virtual host and
            # load the real viewer from https://wavebridge.local/index.html (no port).
            if virtual_pending and not getattr(self, "_virtual_host_ready", False):
                try:
                    if self._ensure_virtual_host() and self.base_url:
                        window.load_url(self.base_url)
                except Exception:
                    pass
            # NOTE (v0.3): the page now has its own application menu bar
            # (File → 打开 Run/波形文件/RTL 文件, 仿真 → 运行…), so the old
            # injected "打开 Run…" top-bar button is no longer added here.
            # `DESKTOP_TOPBAR_JS` is kept for reference/compatibility only.
            # Windows: place the window deterministically in physical pixels.
            # Restore onto the monitor the saved geometry belongs to (so a
            # window left on a secondary screen reopens there); otherwise
            # centre on the primary work area.  `--screen N` overrides both.
            # v0.17.0: place the window ONLY on the first load of this process.
            # In-app reloads (language switch, opening a run …) also fire
            # `loaded`; re-placing there snapped a maximized window back to the
            # old saved rectangle ("像重启了一样").
            if os.name == "nt" and not getattr(self, "_win_placed", False):
                self._win_placed = True
                saved = (x, y, width, height) if (x is not None and y is not None and self.screen is None) else None
                was_max = bool(state.get("maximized")) if saved is not None else False
                threading.Timer(0.35, lambda: _win32_place_window(width, height, saved=saved, screen=self.screen,
                                                                  maximized=was_max)).start()
        # v0.11: re-apply the dark title-bar styling once the window is fully shown
        threading.Timer(1.2, _win32_style_titlebar).start()

        try:
            window.events.loaded += on_loaded
        except Exception:
            pass

        def on_closing():
            try:
                st = _load_desktop_state()
                geo = _win32_current_geometry() if os.name == "nt" else None
                if geo is None:
                    geo = {
                        "width": int(window.width or width), "height": int(window.height or height),
                        "x": int(window.x) if window.x is not None else None,
                        "y": int(window.y) if window.y is not None else None,
                    }
                st.update(geo)
                _save_desktop_state(st)
            except Exception:
                pass
            return True

        try:
            window.events.closing += on_closing
        except Exception:
            pass

        self._landing_html = self._landing_page()

        def after_start():
            # inject a small bridge for landing-page buttons (works even on
            # load_html pages that have no HTTP origin)
            try:
                window.evaluate_js(LANDING_BRIDGE_JS)
            except Exception:
                pass

        icon = _icon_path()
        gui = os.environ.get("WAVEBRIDGE_DESKTOP_GUI") or None
        try:
            webview.start(
                after_start, gui=gui, debug=self.debug,
                private_mode=False, storage_path=WEBVIEW_DATA,
                icon=icon, http_server=False,
            )
        except Exception as e:  # noqa: BLE001
            print(f"[WaveBridge] 无法启动桌面窗口: {type(e).__name__}: {e}", file=sys.stderr)
            if self.debug:
                traceback.print_exc()
            print("[WaveBridge] 可改用 `wavebridge view <run>` 在浏览器中查看。", file=sys.stderr)
            return 2
        finally:
            self._gui_closing = True
            try:
                from . import guictl

                guictl.clear_state(os.getpid())
            except Exception:
                pass
            if self.server is not None:
                try:
                    self.server.shutdown()
                    self.server.server_close()
                except Exception:
                    pass
        return 0


# --------------------------------------------------------------------------
# Landing page (no run open yet) — inline, self-contained, dark EDA style
# --------------------------------------------------------------------------

LANDING_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>WaveBridge</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:#1e1e1e;color:#d4d4d4;font-family:"Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;font-size:13px}
body{display:flex;flex-direction:column}
header{display:flex;align-items:center;gap:10px;padding:14px 22px;border-bottom:1px solid #3c3c3c;background:#252526}
.logo{width:26px;height:26px}
.brand{font-size:16px;font-weight:650;letter-spacing:.2px;color:#e7e7e7}
.sub{font-size:10.5px;color:#9d9d9d;letter-spacing:.4px}
.ver{margin-left:auto;font:11px ui-monospace,Consolas,monospace;color:#9d9d9d}
main{flex:1;max-width:1040px;width:100%;margin:0 auto;padding:26px 24px 10px;display:flex;flex-direction:column;gap:14px;min-height:0;overflow:auto}
h1{font-size:21px;margin:0;font-weight:650;color:#f0f0f0}
.lead{color:#9d9d9d;font-size:12.5px;line-height:1.75;margin:0}
.actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:2px}
button{font-family:inherit;cursor:pointer}
.primary{height:36px;padding:0 16px;border-radius:3px;border:1px solid #5ee6a8;background:#5ee6a8;color:#04150e;font-weight:650;font-size:12.5px}
.primary:hover{filter:brightness(1.08)}
.ghost{height:36px;padding:0 14px;border-radius:3px;border:1px solid #3c3c3c;background:#2d2d30;color:#cccccc;font-size:12.5px}
.ghost:hover{background:#3a3a3c;color:#ffffff}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;min-height:0;flex:1}
@media (max-width:820px){.grid{grid-template-columns:1fr}}
.col{display:flex;flex-direction:column;min-height:0}
.section-title{font-size:10.5px;letter-spacing:.7px;text-transform:uppercase;color:#9d9d9d;margin:8px 0 6px;font-weight:650}
.list{overflow:auto;display:flex;flex-direction:column;gap:4px;border:1px solid #3c3c3c;border-radius:4px;background:#252526;padding:6px;min-height:110px;flex:1}
.item{display:flex;align-items:center;gap:9px;width:100%;min-height:38px;padding:0 9px;border-radius:3px;border:1px solid transparent;background:transparent;color:#cfdcea;text-align:left;font-size:12.5px}
.item:hover{background:#37373d;border-color:#4a4a4a}
.item .dot{width:7px;height:7px;border-radius:50%;background:#6b7f95;flex:none}
.item.pass .dot{background:#5ee6a8}
.item.fail .dot{background:#ff5d6c}
.item .name{font-weight:650;color:#eaf2fb;white-space:nowrap}
.item code{font:11.5px ui-monospace,Consolas,monospace;color:#8fb6d6;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.item .meta{margin-left:auto;font:10.5px ui-monospace,Consolas,monospace;color:#9d9d9d;white-space:nowrap}
.item .sub2{color:#9d9d9d;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.empty{color:#9d9d9d;padding:22px 14px;text-align:center;font-size:12.5px;line-height:1.9}
.empty code{color:#8fd9be;background:#1e1e1e;padding:2px 6px;border-radius:3px}
footer{padding:8px 22px 12px;color:#8a8a8a;font-size:11px;display:flex;gap:16px;justify-content:center;flex-wrap:wrap}
footer b{color:#b5b5b5;font-weight:600}
.tip{font-size:11.5px;color:#8a8a8a;margin-top:2px}
.tip code{color:#8fd9be}
</style></head>
<body>
<header>
  <svg class="logo" viewBox="0 0 32 32"><rect x="1" y="1" width="30" height="30" rx="7" fill="#16212e"/><path d="M5 17h5l3-9 6 17 3-8h6" fill="none" stroke="#5ee6a8" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
  <div><div class="brand">WaveBridge</div><div class="sub">波形桥 · 波形与源码联动工作台</div></div>
  <div class="ver">v{{VERSION}} · Desktop</div>
</header>
<main>
  <h1>打开项目，或者从空白开始</h1>
  <p class="lead">一个「项目」= 一组 RTL 源码（可来自 filelist）+ 一个 top 模块 + 一个波形文件（VCD / FSDB / FST / GHW，任意一种）。没有仿真 run 也可以手动添加 RTL、配置 top、打开波形。</p>
  <div class="actions">
    <button class="primary" id="landing-pick-project" onclick="landingCall('pick_project')">打开项目文件夹…</button>
    <button class="ghost" id="landing-pick-filelist" onclick="landingCall('pick_filelist')">打开 filelist (.f)…</button>
    <button class="ghost" id="landing-pick-wave" onclick="landingCall('pick_wave')">打开波形文件…</button>
    <button class="ghost" id="landing-pick-rtl" onclick="landingCall('pick_rtl')">添加 RTL 文件…</button>
    <button class="ghost" id="landing-new-project" onclick="landingCall('new_project')">新建空白项目…</button>
    <button class="ghost" id="landing-convert" onclick="landingCall('open_convert')">波形转换 (VCD ⇄ FSDB)…</button>
  </div>
  <div class="tip">也支持命令行一键打开：<code>wavebridge open &lt;项目目录 | .f | 波形文件 | run 目录&gt;</code>（可带 <code>--top</code> / <code>--wave</code> / <code>--filelist</code> / <code>--exe</code>）。</div>
  <div class="grid">
    <div class="col">
      <div class="section-title">最近项目</div>
      <div class="list" id="landing-projects">{{PROJECTS}}</div>
    </div>
    <div class="col">
      <div class="section-title">最近运行 (run)</div>
      <div class="list" id="landing-runs">{{RUNS}}</div>
    </div>
  </div>
</main>
<footer><span><b>层级</b> 双击打开源码</span><span><b>源码</b> 拖信号到波形</span><span><b>波形</b> 滚轮缩放 · 单击游标 · Shift+单击 Δ</span><span><b>打开后</b> 文件菜单可继续添加 RTL / 换波形 / 换 top</span></footer>
<script>
function wbLandingToast(msg, kind){
  try {
    var old = document.getElementById('landing-toast'); if (old) old.remove();
    var d = document.createElement('div'); d.id = 'landing-toast';
    d.style.cssText = 'position:fixed;left:50%;bottom:46px;transform:translateX(-50%);z-index:99999;max-width:80vw;padding:9px 16px;border-radius:3px;font-size:12.5px;line-height:1.5;box-shadow:0 4px 16px rgba(0,0,0,.5);' +
      (kind === 'ok' ? 'background:#16352a;color:#9ff0c8;border:1px solid #2bb587;' : 'background:#3a1c20;color:#ffb3ba;border:1px solid #8a3a44;');
    d.textContent = msg; document.body.appendChild(d);
    setTimeout(function(){ if (d.parentNode) d.remove(); }, 4500);
  } catch (e) {}
}
window.__wbDesktopToast = wbLandingToast;
function landingCall(name, arg){
  if (!(window.pywebview && window.pywebview.api)) { wbLandingToast('桌面接口尚未就绪，请稍等片刻再试（或重启 WaveBridge）。'); return; }
  var p = window.pywebview.api[name]; if (typeof p !== 'function') { wbLandingToast('当前版本不支持该操作: ' + name); return; }
  var r = arg === undefined ? p() : p(arg);
  if (r && r.then) {
    r.then(function(res){
      if (res && res.ok === false && !res.cancelled) wbLandingToast(res.error || '操作失败', 'err');
    }).catch(function(e){ console.error(e); wbLandingToast('操作失败: ' + (e && e.message ? e.message : e)); });
  }
}
function refreshLanding(){
  if (!(window.pywebview && window.pywebview.api)) return;
  try {
    window.pywebview.api.recent_projects().then(function(list){
      var host = document.getElementById('landing-projects'); if (!host) return;
      if (!list || !list.length){ host.innerHTML = "<div class='empty'>还没有手动项目。<br>点上方「打开项目文件夹…」「打开 filelist…」「添加 RTL 文件…」或「新建空白项目…」创建。</div>"; return; }
      host.innerHTML = '';
      list.forEach(function(p){
        var b = document.createElement('button'); b.className='item'; b.type='button'; b.dataset.projectId = p.id || '';
        b.title = (p.project_dir || '') + '\\n' + (p.wave || '');
        var n = document.createElement('span'); n.className='name'; n.textContent = p.name || p.id || '';
        var c = document.createElement('code'); c.textContent = (p.rtl_count || 0) + ' RTL' + (p.top ? ' · top ' + p.top : '') + (p.filelist ? ' · .f' : '');
        var m = document.createElement('span'); m.className='meta'; m.textContent = p.wave ? p.wave.split(/[\\\\/]/).pop() : '无波形';
        b.appendChild(n); b.appendChild(c); b.appendChild(m);
        b.onclick = function(){ landingCall('open_project_id', p.id); };
        host.appendChild(b);
      });
    }).catch(function(){});
    window.pywebview.api.recent_runs().then(function(runs){
      var host = document.getElementById('landing-runs'); if (!host) return;
      if (!runs || !runs.length){ host.innerHTML = "<div class='empty'>还没有任何 run。<br>用 <code>wavebridge run &lt;项目目录&gt;</code> 生成 run 后可在这里打开，或直接点上方「打开项目文件夹…」/「打开波形文件…」。</div>"; return; }
      host.innerHTML = '';
      runs.slice(0, 20).forEach(function(r){
        var st = String(r.status||'').toLowerCase();
        var b = document.createElement('button'); b.className = 'item run ' + (st === 'passed' ? 'pass' : (st ? 'fail' : '')); b.type='button';
        b.title = r.run_dir || '';
        var d = document.createElement('span'); d.className='dot';
        var p = document.createElement('span'); p.className='name'; p.textContent = r.project || '';
        var i = document.createElement('code'); i.textContent = r.run_id || '';
        var m = document.createElement('span'); m.className='meta'; m.textContent = (r.status||'') + ' · ' + (r.wave_file || '-');
        b.appendChild(d); b.appendChild(p); b.appendChild(i); b.appendChild(m);
        b.onclick = function(){ landingCall('select_recent', r.run_dir); };
        host.appendChild(b);
      });
    }).catch(function(){});
  } catch (e) {}
}
if (document.readyState === 'complete' || document.readyState === 'interactive') setTimeout(refreshLanding, 0); else document.addEventListener('DOMContentLoaded', refreshLanding);
</script>
</body></html>"""

LANDING_BRIDGE_JS = ""


DESKTOP_TOPBAR_JS = r"""
(function () {
  try {
    if (document.getElementById('btn-open-run')) return;
    var host = document.querySelector('.top-actions');
    if (!host) return;
    var css = document.createElement('style');
    css.textContent = `
      .wb-run-menu{position:fixed;z-index:9800;min-width:330px;max-width:520px;max-height:60vh;overflow:auto;padding:6px;background:#0f1822;border:1px solid #2b4259;border-radius:10px;box-shadow:0 22px 60px rgba(0,0,0,.65);font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
      .wb-run-menu .rm-title{font-size:10.5px;letter-spacing:.6px;text-transform:uppercase;color:#5f7b97;padding:6px 8px 4px;font-weight:650}
      .wb-run-menu .rm-item{display:flex;align-items:center;gap:8px;width:100%;padding:7px 9px;border:0;border-radius:6px;background:transparent;color:#cfdcea;text-align:left;cursor:pointer;font-family:inherit}
      .wb-run-menu .rm-item:hover{background:#16283a}
      .wb-run-menu .rm-dot{width:7px;height:7px;border-radius:50%;background:#6b7f95;flex:none}
      .wb-run-menu .rm-item.pass .rm-dot{background:#5ee6a8;box-shadow:0 0 6px #5ee6a8}
      .wb-run-menu .rm-item.fail .rm-dot{background:#ff5d6c;box-shadow:0 0 6px #ff5d6c}
      .wb-run-menu .rm-proj{font-weight:650;color:#eaf2fb;font-size:12px;white-space:nowrap}
      .wb-run-menu .rm-id{font:11px ui-monospace,Consolas,monospace;color:#8fb6d6;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      .wb-run-menu .rm-meta{margin-left:auto;font:10px ui-monospace,Consolas,monospace;color:#6b8098;white-space:nowrap}
      .wb-run-menu .rm-cur{font-size:9px;color:#5ee6a8;border:1px solid rgba(94,230,168,.35);border-radius:3px;padding:0 4px;margin-left:4px}
      .wb-run-menu .rm-sep{height:1px;background:#1c2a3a;margin:5px 4px}
    `;
    document.head.appendChild(css);
    var btn = document.createElement('button');
    btn.className = 'btn';
    btn.id = 'btn-open-run';
    btn.type = 'button';
    btn.title = '打开另一个 run 目录…';
    btn.innerHTML = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M1.8 4.2c0-.6.5-1.1 1.1-1.1h3.3l1.4 1.6h5.5c.6 0 1.1.5 1.1 1.1v6c0 .6-.5 1.1-1.1 1.1H2.9c-.6 0-1.1-.5-1.1-1.1z" fill="none" stroke="currentColor" stroke-width="1.3"/></svg><span>打开 Run…</span>';
    var logBtn = document.getElementById('btn-log');
    host.insertBefore(btn, logBtn || host.firstChild);
    var menu = null;
    function closeMenu(){ if (menu) { menu.remove(); menu = null; document.removeEventListener('pointerdown', onDoc, true); document.removeEventListener('keydown', onKey, true); } }
    function onDoc(ev){ if (menu && !menu.contains(ev.target) && ev.target !== btn && !btn.contains(ev.target)) closeMenu(); }
    function onKey(ev){ if (ev.key === 'Escape') closeMenu(); }
    function openRuns(runs){
      closeMenu();
      menu = document.createElement('div'); menu.className = 'wb-run-menu';
      var t = document.createElement('div'); t.className = 'rm-title'; t.textContent = '最近运行 · 双击打开'; menu.appendChild(t);
      if (!runs.length) { var e = document.createElement('div'); e.className='rm-item'; e.textContent='还没有其他 run'; menu.appendChild(e); }
      runs.forEach(function(r){
        var b = document.createElement('button'); b.className = 'rm-item ' + (r.status === 'passed' ? 'pass' : (r.status ? 'fail' : '')); b.type='button'; b.title = r.run_dir || '';
        var d = document.createElement('span'); d.className='rm-dot';
        var p = document.createElement('span'); p.className='rm-proj'; p.textContent = r.project || '';
        var i = document.createElement('code'); i.className='rm-id'; i.textContent = r.run_id || '';
        var m = document.createElement('span'); m.className='rm-meta'; m.textContent = (r.status || '') + (r.uvm && r.uvm.is_uvm ? ' · UVM' : '');
        b.appendChild(d); b.appendChild(p); b.appendChild(i); b.appendChild(m);
        b.addEventListener('click', function(){ closeMenu(); window.pywebview.api.select_recent(r.run_dir); });
        menu.appendChild(b);
      });
      var sep = document.createElement('div'); sep.className='rm-sep'; menu.appendChild(sep);
      var pick = document.createElement('button'); pick.className='rm-item'; pick.type='button'; pick.textContent='选择 Run 目录…';
      pick.addEventListener('click', function(){ closeMenu(); window.pywebview.api.open_run(); });
      menu.appendChild(pick);
      document.body.appendChild(menu);
      var rc = btn.getBoundingClientRect(); var mr = menu.getBoundingClientRect();
      menu.style.left = Math.max(8, Math.min(window.innerWidth - mr.width - 8, rc.left)) + 'px';
      menu.style.top = (rc.bottom + 6) + 'px';
      setTimeout(function(){ document.addEventListener('pointerdown', onDoc, true); document.addEventListener('keydown', onKey, true); }, 0);
    }
    btn.addEventListener('click', function(ev){
      ev.stopPropagation();
      if (menu) { closeMenu(); return; }
      if (window.pywebview && window.pywebview.api) window.pywebview.api.recent_runs().then(openRuns);
    });
  } catch (e) {}
})();
"""


def _desktop_topbar_js() -> str:
    """JS injected into the viewer page when running inside the desktop shell."""
    return DESKTOP_TOPBAR_JS


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wavebridge desktop", description="WaveBridge 桌面窗口（原生 WebView 承载离线波形查看器）")
    p.add_argument("run_dir", nargs="?", help="run 目录 / 项目目录 / .f filelist / 波形文件（省略则显示欢迎页，不自动打开项目）")
    p.add_argument("--width", type=int, default=1600, help="窗口宽度（默认 1600）")
    p.add_argument("--height", type=int, default=960, help="窗口高度（默认 960）")
    p.add_argument("--debug", action="store_true", help="打开 WebView 开发者工具")
    p.add_argument("--screen", type=int, default=None, metavar="N",
                   help="在多屏上把窗口居中放到第 N 块屏幕（0 起，Windows）；默认恢复上次关闭时所在屏幕。也可用环境变量 WAVEBRIDGE_DESKTOP_SCREEN")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    from .cli import _configure_stdio

    _configure_stdio()
    args = build_parser().parse_args(argv)
    screen = args.screen
    if screen is None:
        env_screen = os.environ.get("WAVEBRIDGE_DESKTOP_SCREEN", "").strip()
        if env_screen.isdigit():
            screen = int(env_screen)
    app = DesktopApp(args.run_dir, args.width, args.height, debug=args.debug, screen=screen)
    return app.run_app()


if __name__ == "__main__":
    sys.exit(main())
