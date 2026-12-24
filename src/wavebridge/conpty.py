"""Windows pseudoconsole (ConPTY) backend for the sidebar terminal (v0.13).

The v0.9–v0.12 sidebar terminal ran PowerShell in *line mode* (stdin/stdout
pipes).  That is fine for ``Write-Output`` / ``1 + 2`` but it is not a TTY:
full-screen agent CLIs such as ``opencode`` / ``claude`` / ``vim`` / ``top``
detect ``!isatty(stdout)`` and either exit silently or render nothing.  This
module starts a child inside a real Windows pseudoconsole (ConPTY, Windows 10
1809+) with plain ``ctypes`` (no third-party packages), so the child sees a
TTY: ANSI colours, cursor addressing, key-by-key input, window size, Ctrl+C.

The terminal emulation (ANSI → grid) is done in the browser by xterm.js
(vendored under ``web/src/vendor/xterm``); this module only moves bytes.

If ConPTY is unavailable (old Windows / non-Windows) the caller falls back to
the line-mode session in ``term.py``.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import List, Optional

PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
STARTF_USESTDHANDLES = 0x00000100
CREATE_UNICODE_ENVIRONMENT = 0x00000400

_IS_WINDOWS = os.name == "nt"


if _IS_WINDOWS:
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class _STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    _k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.DWORD]
    _k32.CreatePipe.restype = wintypes.BOOL
    _k32.CreatePseudoConsole.argtypes = [_COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    _k32.CreatePseudoConsole.restype = ctypes.c_long
    _k32.ResizePseudoConsole.argtypes = [ctypes.c_void_p, _COORD]
    _k32.ResizePseudoConsole.restype = ctypes.c_long
    _k32.ClosePseudoConsole.argtypes = [ctypes.c_void_p]
    _k32.ClosePseudoConsole.restype = None
    _k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    _k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    _k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    _k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    _k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    _k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_PROCESS_INFORMATION)]
    _k32.CreateProcessW.restype = wintypes.BOOL
    _k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _k32.PeekNamedPipe.restype = wintypes.BOOL
    _k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _k32.ReadFile.restype = wintypes.BOOL
    _k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _k32.WriteFile.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL


class ConPtyError(RuntimeError):
    pass


def conpty_available() -> bool:
    """True when this OS can create a pseudoconsole (Windows 10 1809+)."""
    if not _IS_WINDOWS:
        return False
    try:
        return hasattr(_k32, "CreatePseudoConsole")
    except Exception:
        return False


class ConPty:
    """One child process attached to a Windows pseudoconsole.

    Output bytes are collected by a background reader thread into a deque of
    byte chunks (``take()`` drains them).  Input is written raw to the pty's
    stdin pipe — the caller (xterm.js) sends real key sequences (\\r for
    Enter, \\x03 for Ctrl+C, arrow-key escapes, ...).
    """

    def __init__(self, argv: str, cwd: Optional[str] = None, cols: int = 100, rows: int = 28,
                 env: Optional[dict] = None):
        if not conpty_available():
            raise ConPtyError("此系统不支持 ConPTY（需要 Windows 10 1809+）")
        self.cols = max(20, int(cols or 100))
        self.rows = max(5, int(rows or 28))
        self._closed = False
        self._lock = threading.Lock()
        self._chunks: List[bytes] = []
        self._alive = True
        self.exit_code: Optional[int] = None
        self._hpc = ctypes.c_void_p()
        self._attr = None

        h_in_read = wintypes.HANDLE()
        h_in_write = wintypes.HANDLE()
        h_out_read = wintypes.HANDLE()
        h_out_write = wintypes.HANDLE()
        if not _k32.CreatePipe(ctypes.byref(h_in_read), ctypes.byref(h_in_write), None, 0):
            raise ConPtyError(f"CreatePipe(in) 失败: {ctypes.get_last_error()}")
        if not _k32.CreatePipe(ctypes.byref(h_out_read), ctypes.byref(h_out_write), None, 0):
            raise ConPtyError(f"CreatePipe(out) 失败: {ctypes.get_last_error()}")
        hr = _k32.CreatePseudoConsole(_COORD(self.cols, self.rows), h_in_read, h_out_write, 0, ctypes.byref(self._hpc))
        if hr != 0:
            raise ConPtyError(f"CreatePseudoConsole 失败 (0x{hr & 0xffffffff:08x})")
        # the pty owns its ends now
        _k32.CloseHandle(h_in_read)
        _k32.CloseHandle(h_out_write)
        self._h_in = h_in_write
        self._h_out = h_out_read

        size = ctypes.c_size_t(0)
        _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        self._attr = ctypes.create_string_buffer(size.value)
        if not _k32.InitializeProcThreadAttributeList(self._attr, 1, 0, ctypes.byref(size)):
            raise ConPtyError("InitializeProcThreadAttributeList 失败")
        # MS sample: pass the HPCON value itself (not a pointer to a copy).
        hpc_val = ctypes.c_void_p(self._hpc.value)
        if not _k32.UpdateProcThreadAttribute(self._attr, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                                               hpc_val, ctypes.sizeof(hpc_val), None, None):
            raise ConPtyError("UpdateProcThreadAttribute 失败")

        si = _STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
        si.lpAttributeList = ctypes.cast(self._attr, ctypes.c_void_p)
        # CRITICAL: with STARTF_USESTDHANDLES + NULL handles the child's std
        # handles are bound to the pseudoconsole.  Without it the child keeps
        # the parent's stdout (prompt escapes leak to the server log) and the
        # pty only delivers the initial 16 bytes.
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        pi = _PROCESS_INFORMATION()
        cmdline = ctypes.create_unicode_buffer(argv)
        env_block = None
        if env is not None:
            env_block = ctypes.create_unicode_buffer("\0".join(f"{k}={v}" for k, v in env.items()) + "\0\0")
        ok = _k32.CreateProcessW(None, cmdline, None, None, False,
                                 EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                                 ctypes.cast(env_block, ctypes.c_void_p) if env_block is not None else None,
                                 cwd, ctypes.byref(si), ctypes.byref(pi))
        if not ok:
            raise ConPtyError(f"CreateProcessW 失败: {ctypes.get_last_error()}")
        self._h_process = pi.hProcess
        self._h_thread = pi.hThread
        self.pid = int(pi.dwProcessId)
        self._reader = threading.Thread(target=self._read_loop, name=f"wb-conpty-{self.pid}", daemon=True)
        self._reader.start()

    # ------------------------------------------------------------------ io
    def _read_loop(self) -> None:
        buf = ctypes.create_string_buffer(8192)
        n = wintypes.DWORD(0)
        while not self._closed:
            avail = wintypes.DWORD(0)
            ok = _k32.PeekNamedPipe(self._h_out, None, 0, None, ctypes.byref(avail), None)
            if not ok:
                break
            if avail.value == 0:
                # check whether the process has exited AND the pipe is empty
                rc = wintypes.DWORD(0)
                _k32.GetExitCodeProcess(self._h_process, ctypes.byref(rc))
                if rc.value != 259:  # STILL_ACTIVE
                    # drain whatever is left then stop
                    for _ in range(20):
                        a2 = wintypes.DWORD(0)
                        if not _k32.PeekNamedPipe(self._h_out, None, 0, None, ctypes.byref(a2), None) or a2.value == 0:
                            break
                        _k32.ReadFile(self._h_out, buf, 8192, ctypes.byref(n), None)
                        if n.value:
                            with self._lock:
                                self._chunks.append(buf.raw[:n.value])
                    break
                time.sleep(0.012)
                continue
            ok = _k32.ReadFile(self._h_out, buf, min(8192, avail.value), ctypes.byref(n), None)
            if not ok or n.value == 0:
                break
            with self._lock:
                self._chunks.append(buf.raw[:n.value])
        rc = wintypes.DWORD(0)
        if _k32.GetExitCodeProcess(self._h_process, ctypes.byref(rc)):
            self.exit_code = int(rc.value)
        self._alive = False
        self._drain_dead()

    def _drain_dead(self) -> None:
        """One last non-blocking drain after the reader noticed the exit."""
        try:
            avail = wintypes.DWORD(0)
            if _k32.PeekNamedPipe(self._h_out, None, 0, None, ctypes.byref(avail), None) and avail.value:
                buf = ctypes.create_string_buffer(avail.value)
                n = wintypes.DWORD(0)
                if _k32.ReadFile(self._h_out, buf, avail.value, ctypes.byref(n), None) and n.value:
                    with self._lock:
                        self._chunks.append(buf.raw[:n.value])
        except Exception:
            pass

    @property
    def alive(self) -> bool:
        return self._alive

    def take(self) -> bytes:
        with self._lock:
            if not self._chunks:
                return b""
            data = b"".join(self._chunks)
            self._chunks = []
            return data

    def write(self, data) -> int:
        if not self._alive and self.exit_code is not None:
            return 0
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        if not data:
            return 0
        written = 0
        for off in range(0, len(data), 4096):
            part = data[off:off + 4096]
            n = wintypes.DWORD(0)
            ok = _k32.WriteFile(self._h_in, part, len(part), ctypes.byref(n), None)
            if not ok:
                break
            written += n.value
        return written

    def resize(self, cols: int, rows: int) -> bool:
        cols = max(20, int(cols or 100))
        rows = max(5, int(rows or 28))
        if cols == self.cols and rows == self.rows:
            return True
        self.cols, self.rows = cols, rows
        try:
            hr = _k32.ResizePseudoConsole(self._hpc, _COORD(cols, rows))
            return hr == 0
        except Exception:
            return False

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        if self._h_process is None:
            return self.exit_code
        ms = 0xFFFFFFFF if timeout is None else int(max(0.0, timeout) * 1000)
        r = _k32.WaitForSingleObject(self._h_process, ms)
        if r == 0:
            rc = wintypes.DWORD(0)
            if _k32.GetExitCodeProcess(self._h_process, ctypes.byref(rc)):
                self.exit_code = int(rc.value)
                self._alive = False
            return self.exit_code
        return None

    def terminate(self) -> None:
        try:
            if self._h_process:
                _k32.TerminateProcess(self._h_process, 1)
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._alive = False
        try:
            if self._h_process:
                _k32.TerminateProcess(self._h_process, 1)
        except Exception:
            pass
        try:
            _k32.ClosePseudoConsole(self._hpc)
        except Exception:
            pass
        for h in (getattr(self, "_h_in", None), getattr(self, "_h_out", None),
                  getattr(self, "_h_process", None), getattr(self, "_h_thread", None)):
            try:
                if h:
                    _k32.CloseHandle(h)
            except Exception:
                pass
        self._h_in = self._h_out = self._h_process = self._h_thread = None
