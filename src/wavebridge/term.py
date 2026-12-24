"""v0.9 sidebar terminal: a host PowerShell session (line-mode) per viewer.

The right sidebar of the viewer can start a PowerShell process on the machine
that runs the WaveBridge backend (``wavebridge view`` or the desktop exe) and
send commands to it.  This is intentionally an explicit, localhost-only
feature: nothing is started until the user clicks "启动 PowerShell", the
server only binds 127.0.0.1, and the child inherits the backend user's
environment so that e.g. an AI-agent CLI can be launched from the sidebar.

Two modes are offered:
  * embedded line-mode session (``start`` / ``input`` / ``output`` / ``stop``)
    — command lines are written to PowerShell's stdin; stdout+stderr are
    captured and streamed back to the sidebar;
  * a real interactive console window (``open_window``) — spawns
    ``powershell.exe -NoExit`` with CREATE_NEW_CONSOLE, which is the best
    option for full-screen terminal programs / AI-agent CLIs.

No third-party dependencies (stdlib subprocess + threads only).
"""
from __future__ import annotations

import atexit
import base64
import codecs
import locale
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from typing import Deque, Dict, List, Optional

_MAX_CHUNKS = 4000          # ring buffer size (chunks)
_MAX_CHARS = 600_000        # soft cap on retained characters
_READ_SIZE = 8192


def _powershell() -> Optional[str]:
    for name in ("powershell.exe", "powershell", "pwsh.exe", "pwsh"):
        p = shutil.which(name)
        if p:
            return p
    for cand in (r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                 r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"):
        if os.path.isfile(cand):
            return cand
    return None


def _shell() -> Optional[str]:
    """The terminal shell: PowerShell on Windows, $SHELL / bash elsewhere (v0.15.0)."""
    if os.name == "nt":
        return _powershell()
    for env_key in ("SHELL",):
        cand = os.environ.get(env_key)
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    for name in ("bash", "zsh", "sh"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _no_window_flag() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def _new_console_flag() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    return 0


class TermSession:
    def __init__(self, cwd: str, shell: str):
        self.id = "t" + uuid.uuid4().hex[:10]
        self.cwd = cwd
        self.shell = shell
        self.created = time.time()
        self.proc: Optional[subprocess.Popen] = None
        self.alive = False
        self.exit_code: Optional[int] = None
        self.chunks: Deque[dict] = deque()
        self.total_chars = 0
        self.lock = threading.RLock()
        self.seq = 0
        self._reader: Optional[threading.Thread] = None
        self._closed = False

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        exe = _shell()
        if not exe:
            raise RuntimeError("未找到 PowerShell / shell（powershell.exe、pwsh 或 bash）")
        self.shell = os.path.basename(exe)
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        env["TERM"] = "dumb"
        env["NO_COLOR"] = "1"
        if os.name == "nt":
            argv = [exe, "-NoLogo", "-NoProfile", "-Command", "-"]
        else:
            argv = [exe, "-s"]            # bash reads commands from stdin (pipes, no TTY)
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                cwd=self.cwd or None, env=env, bufsize=0,
                creationflags=_no_window_flag(),
            )
        except Exception as exc:  # pragma: no cover - platform dependent
            raise RuntimeError(f"启动终端 shell 失败: {exc}")
        self.alive = True
        self._reader = threading.Thread(target=self._read_loop, name=f"wb-term-{self.id}", daemon=True)
        self._reader.start()
        # make redirected stdout UTF-8 so Chinese output survives the pipe
        # stdin is decoded by PowerShell with the system ANSI code page (e.g.
        # cp936 on Chinese Windows); stdout is switched to UTF-8 below.  So we
        # encode commands in the ANSI code page and decode output as UTF-8.
        self.input_encoding = "utf-8"
        if os.name == "nt":
            try:
                import ctypes
                acp = int(ctypes.windll.kernel32.GetACP())
                if acp > 0:
                    self.input_encoding = f"cp{acp}"
            except Exception:
                try:
                    self.input_encoding = locale.getpreferredencoding(False) or "utf-8"
                except Exception:
                    self.input_encoding = "utf-8"
        if os.name == "nt":
            self.write("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8; $ProgressPreference = 'SilentlyContinue'\n")

    def _read_loop(self) -> None:
        dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        fd = None
        try:
            fd = self.proc.stdout.fileno()  # type: ignore[union-attr]
        except Exception:
            pass
        buf = b""
        try:
            while True:
                try:
                    if fd is not None and os.name == "nt":
                        data = os.read(fd, _READ_SIZE)
                    else:
                        data = self.proc.stdout.read(_READ_SIZE)  # type: ignore[union-attr]
                except Exception:
                    break
                if not data:
                    break
                buf += data
                # decode complete utf-8 sequences only (incremental decoder)
                txt = dec.decode(data)
                if txt:
                    self._append(txt)
            rest = dec.decode(b"", final=True)
            if rest:
                self._append(rest)
        finally:
            try:
                rc = self.proc.wait(timeout=2)
            except Exception:
                rc = None
            with self.lock:
                self.exit_code = rc
                self.alive = False
                self._append_locked("\n[进程已退出%s]\n" % (f"（exit {rc}）" if rc is not None else ""))

    def _append(self, text: str) -> None:
        with self.lock:
            self._append_locked(text)

    def _append_locked(self, text: str) -> None:
        if not text:
            return
        if not self.chunks or self.chunks[-1]["open"] is False:
            self.seq += 1
            self.chunks.append({"seq": self.seq, "text": text, "open": True})
        else:
            self.chunks[-1]["text"] += text
        self.total_chars += len(text)
        while self.total_chars > _MAX_CHARS and len(self.chunks) > 1:
            old = self.chunks.popleft()
            self.total_chars -= len(old["text"])
        if len(self.chunks) > _MAX_CHUNKS:
            old = self.chunks.popleft()
            self.total_chars -= len(old["text"])

    def write(self, data: str) -> dict:
        if not self.alive or self.proc is None or self.proc.stdin is None:
            return {"ok": False, "error": "终端未运行", "alive": False}
        try:
            self.proc.stdin.write(data.encode(getattr(self, "input_encoding", "utf-8"), errors="replace"))
            self.proc.stdin.flush()
        except Exception as exc:
            return {"ok": False, "error": f"写入失败: {exc}", "alive": self.alive}
        # NOTE: input is NOT echoed into the output stream — the sidebar
        # echoes the typed line itself (keeps the stream purely process output).
        return {"ok": True, "alive": self.alive}

    def output(self, since: int = 0) -> dict:
        with self.lock:
            chunks = [c for c in self.chunks if c["seq"] >= int(since or 0)]
            text = "".join(c["text"] for c in chunks)
            nxt = self.seq + 1
            self.chunks = deque(c for c in self.chunks if c["seq"] >= int(since or 0))
            # close the current chunk: the next output starts a fresh one
            if self.chunks:
                self.chunks[-1]["open"] = False
            return {"ok": True, "text": text, "next": nxt, "alive": self.alive,
                    "exit_code": self.exit_code, "id": self.id, "cwd": self.cwd, "shell": self.shell}

    def stop(self, wait: float = 1.5) -> dict:
        self._closed = True
        if self.proc is not None and self.alive:
            try:
                self.proc.terminate()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=wait)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.alive = False
        return {"ok": True, "alive": False}

    def info(self) -> dict:
        return {"id": self.id, "cwd": self.cwd, "shell": self.shell, "alive": self.alive,
                "exit_code": self.exit_code, "created": self.created, "pid": getattr(self.proc, "pid", None)}


class PtyTermSession:
    """v0.13: a PowerShell session inside a Windows pseudoconsole (ConPTY).

    The child is a real TTY, so full-screen agent CLIs (opencode / claude /
    vim / top …) work.  Bytes go to the browser untouched (base64) and are
    rendered by xterm.js; ``text`` is an incremental UTF-8 decode kept for
    debugging / fallback.
    """

    def __init__(self, cwd: str, cols: Optional[int] = None, rows: Optional[int] = None):
        self.id = "t" + uuid.uuid4().hex[:10]
        self.cwd = cwd
        self.shell = "powershell"
        self.created = time.time()
        self.mode = "pty"
        # v0.14.8: the browser's xterm grid size (was hard-coded 100x28, which
        # mismatched the real xterm cols/rows → wrapped / misaligned TUI output)
        try:
            self.cols = max(20, int(cols)) if cols else 100
        except (TypeError, ValueError):
            self.cols = 100
        try:
            self.rows = max(5, int(rows)) if rows else 28
        except (TypeError, ValueError):
            self.rows = 28
        self.pty = None
        self.alive = False
        self.exit_code: Optional[int] = None
        self.chunks: Deque[dict] = deque()
        self.total_chars = 0
        self.lock = threading.RLock()
        self.seq = 0
        self._reader: Optional[threading.Thread] = None
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def start(self) -> None:
        exe = _shell()
        if not exe:
            raise RuntimeError("未找到 PowerShell / shell（powershell.exe、pwsh 或 bash）")
        self.shell = os.path.basename(exe)
        env = dict(os.environ)
        env.setdefault("TERM", "xterm-256color")
        env.setdefault("COLORTERM", "truecolor")
        env["TERM_PROGRAM"] = "WaveBridge"
        if os.name == "nt":
            from .conpty import ConPty

            argv = f'"{exe}" -NoLogo'
            self.pty = ConPty(argv, cwd=self.cwd or None, cols=self.cols, rows=self.rows, env=env)
        else:
            from .posixpty import PosixPty

            self.pty = PosixPty([exe, "-i"], cwd=self.cwd or None, cols=self.cols, rows=self.rows, env=env)
        self.alive = True
        self._reader = threading.Thread(target=self._read_loop, name=f"wb-pty-{self.id}", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        while self.alive and self.pty is not None:
            data = self.pty.take()
            if data:
                self._append(data)
            if not self.pty.alive and not data:
                # one last drain, then mark exited
                time.sleep(0.05)
                tail = self.pty.take() if self.pty is not None else b""
                if tail:
                    self._append(tail)
                break
            if not data:
                time.sleep(0.012)
        with self.lock:
            self.alive = False
            self.exit_code = getattr(self.pty, "exit_code", None)

    def _append(self, data: bytes) -> None:
        if not data:
            return
        with self.lock:
            text = self._decoder.decode(data)
            if self.chunks and self.chunks[-1]["open"]:
                self.chunks[-1]["b64"] += base64.b64encode(data).decode("ascii")
                self.chunks[-1]["text"] += text
            else:
                self.seq += 1
                self.chunks.append({"seq": self.seq, "open": True, "text": text,
                                    "b64": base64.b64encode(data).decode("ascii")})
            self.total_chars += len(text)
            while self.total_chars > _MAX_CHARS and len(self.chunks) > 1:
                old = self.chunks.popleft()
                self.total_chars -= len(old["text"])
            if len(self.chunks) > _MAX_CHUNKS:
                old = self.chunks.popleft()
                self.total_chars -= len(old["text"])

    def write(self, data: str, raw: bool = False) -> dict:
        if not self.alive or self.pty is None:
            return {"ok": False, "error": "终端未运行", "alive": False}
        if not raw:
            # line-oriented caller: a bare "\n" line ending means Enter for the pty
            data = data.replace("\r\n", "\n").replace("\n", "\r")
            if data and not data.endswith("\r"):
                data += "\r"
        try:
            n = self.pty.write(data.encode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"写入失败: {exc}", "alive": self.alive}
        return {"ok": True, "alive": self.alive, "written": n}

    def output(self, since: int = 0) -> dict:
        with self.lock:
            chunks = [c for c in self.chunks if c["seq"] >= int(since or 0)]
            text = "".join(c["text"] for c in chunks)
            b64 = "".join(c["b64"] for c in chunks)
            nxt = self.seq + 1
            self.chunks = deque(c for c in self.chunks if c["seq"] >= int(since or 0))
            if self.chunks:
                self.chunks[-1]["open"] = False
            return {"ok": True, "text": text, "b64": b64, "next": nxt, "alive": self.alive,
                    "exit_code": self.exit_code, "id": self.id, "cwd": self.cwd, "shell": self.shell,
                    "mode": "pty", "cols": self.cols, "rows": self.rows}

    def resize(self, cols: int, rows: int) -> dict:
        try:
            self.cols = max(20, int(cols or 100))
            self.rows = max(5, int(rows or 28))
            ok = bool(self.pty.resize(self.cols, self.rows)) if self.pty is not None else False
        except Exception:
            ok = False
        return {"ok": ok, "cols": self.cols, "rows": self.rows}

    def stop(self, wait: float = 1.5) -> dict:
        self.alive = False
        try:
            if self.pty is not None:
                self.pty.close()
        except Exception:
            pass
        return {"ok": True, "alive": False}

    def info(self) -> dict:
        return {"id": self.id, "cwd": self.cwd, "shell": self.shell, "alive": self.alive,
                "exit_code": self.exit_code, "created": self.created,
                "pid": getattr(self.pty, "pid", None), "mode": "pty",
                "cols": self.cols, "rows": self.rows}


class TermManager:
    """Owns the sidebar terminal sessions of one viewer server."""

    def __init__(self) -> None:
        self._terms: Dict[str, TermSession] = {}
        self.lock = threading.RLock()
        self._windows: List[int] = []

    def _default_cwd(self, session=None) -> str:
        try:
            run = getattr(session, "run", None) or {}
            pd = run.get("project_dir")
            if pd and os.path.isdir(pd):
                return os.path.abspath(pd)
        except Exception:
            pass
        return os.getcwd()

    def start(self, cwd: Optional[str] = None, session=None, mode: str = "line",
              cols: Optional[int] = None, rows: Optional[int] = None) -> dict:
        cwd = cwd or self._default_cwd(session)
        try:
            cwd = os.path.abspath(cwd)
        except Exception:
            cwd = self._default_cwd(session)
        if not os.path.isdir(cwd):
            cwd = self._default_cwd(session)
        want_pty = str(mode or "line").lower() in ("pty", "console", "conpty", "tty", "interactive")
        t = None
        err = None
        if want_pty:
            try:
                t = PtyTermSession(cwd, cols=cols, rows=rows)
                t.start()
            except Exception as exc:  # noqa: BLE001 — fall back to the line-mode session
                err = str(exc)
                t = None
        if t is None and want_pty and err:
            # explicit pty request that failed: report it (the UI can fall back)
            return {"ok": False, "error": f"无法启动交互终端（ConPTY）: {err}", "fallback": "line"}
        if t is None:
            t = TermSession(cwd, "powershell")
            try:
                t.start()
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        with self.lock:
            self._terms[t.id] = t
        out = {"ok": True, "id": t.id, "cwd": cwd, "shell": t.shell,
               "pid": getattr(t, "proc", None).pid if getattr(t, "proc", None) is not None else getattr(getattr(t, "pty", None), "pid", None),
               "mode": getattr(t, "mode", "line")}
        if getattr(t, "mode", "") == "pty":
            out["cols"] = t.cols
            out["rows"] = t.rows
        return out

    def _get(self, tid: str) -> Optional[TermSession]:
        with self.lock:
            return self._terms.get(tid or "")

    def write(self, tid: str, data: str, raw: bool = False) -> dict:
        t = self._get(tid)
        if t is None:
            return {"ok": False, "error": "未知终端会话"}
        if data is None:
            data = ""
        data = str(data)
        if len(data) > 64_000:
            data = data[:64_000]
        if getattr(t, "mode", "line") == "pty":
            return t.write(data, raw=raw)
        if not data.endswith("\n"):
            data += "\n"
        return t.write(data)

    def resize(self, tid: str, cols: int, rows: int) -> dict:
        t = self._get(tid)
        if t is None:
            return {"ok": False, "error": "未知终端会话"}
        if hasattr(t, "resize"):
            return t.resize(cols, rows)
        return {"ok": False, "error": "该终端不是交互终端（无 ConPTY）"}

    def output(self, tid: str, since: int = 0) -> dict:
        t = self._get(tid)
        if t is None:
            return {"ok": False, "error": "未知终端会话"}
        return t.output(since)

    def stop(self, tid: str) -> dict:
        t = self._get(tid)
        if t is None:
            return {"ok": False, "error": "未知终端会话"}
        r = t.stop()
        with self.lock:
            self._terms.pop(tid, None)
        return r

    def list(self) -> dict:
        with self.lock:
            return {"ok": True, "terms": [t.info() for t in self._terms.values()]}

    def open_window(self, cwd: Optional[str] = None, session=None) -> dict:
        """Open a real interactive PowerShell window (new console)."""
        exe = _powershell()
        if not exe:
            return {"ok": False, "error": "未找到 PowerShell（powershell.exe / pwsh）"}
        cwd = cwd or self._default_cwd(session)
        try:
            cwd = os.path.abspath(cwd)
        except Exception:
            cwd = self._default_cwd(session)
        if not os.path.isdir(cwd):
            cwd = self._default_cwd(session)
        cmd = [exe, "-NoLogo", "-NoExit"]
        if os.name == "nt":
            cmd += ["-Command", f"Set-Location -LiteralPath '{cwd.replace(chr(39), chr(39) * 2)}'"]
        try:
            p = subprocess.Popen(cmd, cwd=cwd, creationflags=_new_console_flag() if os.name == "nt" else 0)
        except Exception as exc:
            return {"ok": False, "error": f"打开 PowerShell 窗口失败: {exc}"}
        with self.lock:
            self._windows.append(p.pid)
        return {"ok": True, "pid": p.pid, "cwd": cwd, "shell": os.path.basename(exe), "window": True}

    def close_all(self) -> None:
        with self.lock:
            terms = list(self._terms.values())
            self._terms.clear()
        for t in terms:
            try:
                t.stop()
            except Exception:
                pass


_MANAGER: Optional[TermManager] = None


def get_manager() -> TermManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = TermManager()
        atexit.register(_MANAGER.close_all)
    return _MANAGER
