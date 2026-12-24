"""v0.15.0: POSIX pseudoterminal for the interactive sidebar terminal.

Same small interface as :class:`wavebridge.conpty.ConPty` (used on Windows):
``take()`` drains output bytes, ``write()`` sends keystrokes, ``resize()``
updates the window size (SIGWINCH), ``alive`` / ``exit_code`` report the
child state.  Only stdlib (pty, fcntl, termios) — Linux / macOS.
"""
from __future__ import annotations

import fcntl
import os
import pty
import signal
import struct
import subprocess
import termios
import threading
import time
from typing import List, Optional


class PosixPty:
    """A child process attached to a real POSIX pty (like ConPty on Windows)."""

    def __init__(self, argv: List[str], cwd: Optional[str] = None, cols: int = 100, rows: int = 28,
                 env: Optional[dict] = None):
        self.cols = max(20, int(cols or 100))
        self.rows = max(5, int(rows or 28))
        self._lock = threading.Lock()
        self._chunks: List[bytes] = []
        self._closed = False
        self.exit_code: Optional[int] = None
        self._master, self._slave = pty.openpty()
        try:
            self._set_size(self.cols, self.rows)
        except Exception:
            pass
        try:
            self.proc = subprocess.Popen(
                argv, stdin=self._slave, stdout=self._slave, stderr=self._slave,
                cwd=cwd or None, env=env, close_fds=True, start_new_session=True,
            )
        except Exception:
            os.close(self._master)
            os.close(self._slave)
            raise
        os.close(self._slave)
        self.pid = int(self.proc.pid)
        self._reader = threading.Thread(target=self._read_loop, name=f"wb-posixpty-{self.pid}", daemon=True)
        self._reader.start()

    # ---- internals -------------------------------------------------------
    def _set_size(self, cols: int, rows: int) -> None:
        w = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(self._master, termios.TIOCSWINSZ, w)

    def _read_loop(self) -> None:
        while True:
            try:
                data = os.read(self._master, 8192)
            except OSError:
                break
            if not data:
                break
            with self._lock:
                self._chunks.append(data)
        try:
            self.exit_code = self.proc.wait(timeout=2)
        except Exception:
            try:
                self.exit_code = self.proc.poll()
            except Exception:
                pass
        self._alive = False

    # ---- ConPty-compatible API ------------------------------------------
    @property
    def alive(self) -> bool:
        return (not self._closed) and self.proc.poll() is None

    def take(self) -> bytes:
        with self._lock:
            if not self._chunks:
                return b""
            out = b"".join(self._chunks)
            self._chunks.clear()
            return out

    def write(self, data) -> int:
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        try:
            return os.write(self._master, bytes(data))
        except OSError:
            return 0

    def resize(self, cols: int, rows: int) -> bool:
        try:
            self.cols = max(20, int(cols or 100))
            self.rows = max(5, int(rows or 28))
            self._set_size(self.cols, self.rows)
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGWINCH)
            except Exception:
                pass
            return True
        except Exception:
            return False

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        try:
            return self.proc.wait(timeout=timeout)
        except Exception:
            return None

    def terminate(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc.poll() is None:
                self.proc.kill()
        except Exception:
            pass
        try:
            os.close(self._master)
        except OSError:
            pass

    def __del__(self) -> None:  # pragma: no cover - best effort cleanup
        try:
            self.close()
        except Exception:
            pass
