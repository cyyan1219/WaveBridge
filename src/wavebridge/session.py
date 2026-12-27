"""Run session: a loaded run directory (run.json + waveform + source index)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Dict, List, Optional

from .adapters import read_waveform, to_vcd
from .indexer import SourceIndex

# v0.34.0: lazy background-extraction budget (GPT-6.3-Astra review P0)
_EXTRACT_MAX_ATTEMPTS = 2
_EXTRACT_DEADLINE_S = 180.0
from .logparse import analyze_log
from .paths import safe_join, to_posix
from .vcd import VcdError
from .wave import WaveData


class SessionError(RuntimeError):
    pass


class RunSession:
    def __init__(self, run_dir: str, max_changes: Optional[int] = None):
        self.run_dir = os.path.abspath(run_dir)
        self.run_json_path = os.path.join(self.run_dir, "run.json")
        if not os.path.exists(self.run_json_path):
            raise SessionError(
                f"{self.run_dir} 中没有 run.json。请先用 `wavebridge run <project>` 运行一次仿真，"
                "或传入一个 run 目录。"
            )
        with open(self.run_json_path, "r", encoding="utf-8-sig") as fh:
            self.run: dict = json.load(fh)
        self.project_dir = self.run.get("project_dir") or os.path.dirname(self.run_dir)
        # Runs are relocatable: if the recorded absolute project_dir no longer
        # exists (folder moved to another machine / bundled demo), fall back to
        # the conventional layout <project>/runs/<run_id>.
        if self.project_dir and not os.path.isdir(self.project_dir):
            for cand in (
                os.path.dirname(os.path.dirname(self.run_dir)),  # <project>/runs/<id> → <project>
                os.path.join(os.path.dirname(self.run_dir), ".."),  # <project>/runs/<id> → <project>/runs/..
                self.run_dir,
            ):
                c = os.path.abspath(cand)
                if os.path.isdir(c) and os.path.isdir(os.path.join(c, "runs")):
                    self.project_dir = c
                    break
        self.max_changes = max_changes
        self._wave: Optional[WaveData] = None
        self._wave_error: Optional[str] = None
        self._wave_loaded = False
        self._wave_lock = threading.RLock()
        self._index: Optional[SourceIndex] = None
        self._index_lock = threading.RLock()
        self._index_error = None
        self._log_text: Optional[str] = None
        self._log_mtime = 0.0
        self._missing: Optional[dict] = None
        # v0.31.0: background extraction of lazy-store signals (huge VCDs).
        self._extract_lock = threading.Lock()
        self._extract_threads: Dict[str, threading.Thread] = {}
        # v0.34.0: per-ref extraction state machine (see request_signals_async)
        self._extract_state: Dict[str, dict] = {}
        self._extract_gen = 0
        self._wave_closed = False

    # ---------------------------------------------------------------- wave
    @property
    def wave(self) -> Optional[WaveData]:
        # Readers block while a (re)load is in progress and then observe a
        # complete waveform — never a half-loaded ``None`` snapshot.
        if not self._wave_loaded:
            with self._wave_lock:
                if not self._wave_loaded:
                    self._load_wave_locked()
        return self._wave

    def _load_wave_locked(self) -> None:
        wave: Optional[WaveData] = None
        error: Optional[str] = None
        wf = self.run.get("wave_file")
        if not wf:
            error = self.run.get("wave_error") or "本次运行没有产生波形（testbench 中是否调用了 $dumpfile/$dumpvars？）"
        else:
            path = os.path.join(self.run_dir, wf)
            if not os.path.exists(path):
                error = f"波形文件不存在: {wf}"
            else:
                try:
                    wave = read_waveform(path, max_changes=self.max_changes)
                except Exception as e:  # noqa: BLE001
                    error = str(e)
                    wave = None
        # Publish atomically (all fields at once, while holding _wave_lock).
        self._wave = wave
        self._wave_error = error
        self._wave_loaded = True

    @property
    def wave_error(self) -> Optional[str]:
        _ = self.wave
        return self._wave_error

    def _reset_extract_state(self) -> None:
        """v0.34.0: drop the extraction state machine (wave changed)."""
        with self._extract_lock:
            self._extract_gen += 1
            self._extract_state = {}
            self._extract_threads = {}

    def reload_wave(self) -> None:
        self._missing = None
        self._reset_extract_state()
        with self._wave_lock:
            self._wave_closed = False
            self._wave_loaded = False
            self._wave = None
            self._wave_error = None
            self._load_wave_locked()

    # ------------------------------------------- v0.31.0 lazy extraction
    def signal_is_cached(self, sid: str) -> bool:
        """Whether a lazy-store signal has already been extracted (fast path)."""
        try:
            w = self.wave
            store = getattr(w, "store", None)
            if store is None or not getattr(store, "lazy", False):
                return True
            return bool(store.has_cached(w._store_ref(sid)))
        except Exception:
            return True

    def request_signal_async(self, sid: str) -> bool:
        """v0.31.0 compat wrapper: extract one lazy-store signal in the background.

        Returns True when extraction is (or was already) in flight.
        """
        try:
            w = self.wave
            store = getattr(w, "store", None)
            if store is None or not getattr(store, "lazy", False):
                return False
            ref = w._store_ref(sid)
        except Exception:
            return False
        if store.has_cached(ref):
            return False
        return self.request_signals_async([ref])

    # ---- v0.34.0: extraction state machine --------------------------------
    def _extract_locked(self, refs) -> List[str]:
        """Refs that can still be scheduled right now (under _extract_lock)."""
        store = getattr(self.wave, "store", None)
        out: List[str] = []
        now = time.time()
        for r in dict.fromkeys(refs):
            if not r:
                continue
            if store is not None and store.has_cached(r):
                continue
            if r in getattr(store, "_failed", ()):
                continue
            st = self._extract_state.get(r)
            if st is None:
                out.append(r)
                continue
            if st.get("state") in ("queued", "running"):
                continue
            if int(st.get("attempts") or 0) >= _EXTRACT_MAX_ATTEMPTS:
                continue
            if now - float(st.get("first") or now) > _EXTRACT_DEADLINE_S:
                continue
            out.append(r)
        return out

    def extract_failed_refs(self) -> set:
        """Refs whose extraction is terminal-failed (never retried automatically)."""
        with self._extract_lock:
            failed = {r for r, st in self._extract_state.items() if st.get("state") == "failed"}
        try:
            failed |= set(getattr(self.wave.store, "_failed", ()) or ())
        except Exception:
            pass
        return failed

    def extract_active_refs(self, refs) -> List[str]:
        """Subset of ``refs`` that are queued / running right now."""
        with self._extract_lock:
            return [r for r in dict.fromkeys(refs)
                    if self._extract_state.get(r, {}).get("state") in ("queued", "running")]

    def extract_state_snapshot(self) -> dict:
        with self._extract_lock:
            return {r: dict(st) for r, st in self._extract_state.items()}

    def request_signals_async(self, refs) -> bool:
        """v0.33.0: extract a batch of lazy-store signals in ONE background pass.

        v0.34.0 (GPT-6.3-Astra review P0): bounded retries / total deadline /
        terminal-failed refs.  Each ref has a state:

          * ``running``  — a batch worker is scanning for it
          * ``done``     — ``store.has_cached(ref)`` is true
          * ``failed``   — terminal: exception, 2 attempts exhausted, or the
            180 s deadline (measured from the FIRST enqueue) — the trace treats
            the dependency as unknown instead of polling "pending" forever.

        Returns True when something is (or just was) scheduled for these refs.
        """
        try:
            w = self.wave
            store = getattr(w, "store", None)
            if store is None or not getattr(store, "lazy", False):
                return False
            width = getattr(store, "_width", {}) or {}
            wanted = [r for r in dict.fromkeys(refs) if r and r in width]
        except Exception:
            return False
        if not wanted:
            return False
        now = time.time()
        with self._extract_lock:
            # mark cached / already-failed refs so a later call does not retry them
            for r in wanted:
                if store.has_cached(r):
                    st = self._extract_state.setdefault(r, {"state": "new", "attempts": 0,
                                                             "first": now, "gen": 0, "reason": ""})
                    st["state"] = "done"
                    st["reason"] = ""
                elif r in getattr(store, "_failed", ()):
                    st = self._extract_state.setdefault(r, {"state": "new", "attempts": 0,
                                                             "first": now, "gen": 0, "reason": ""})
                    st["state"] = "failed"
                    st["reason"] = st.get("reason") or "store failed"
            start = self._extract_locked(wanted)
            # expire overdue / exhausted refs first so they never look "active"
            for r in wanted:
                st = self._extract_state.get(r)
                if st is None or st.get("state") == "failed":
                    continue
                if store.has_cached(r):
                    continue
                if int(st.get("attempts") or 0) >= _EXTRACT_MAX_ATTEMPTS and st.get("state") not in ("queued", "running"):
                    st["state"] = "failed"
                    st["reason"] = st.get("reason") or "attempts exhausted"
                elif now - float(st.get("first") or now) > _EXTRACT_DEADLINE_S:
                    st["state"] = "failed"
                    st["reason"] = st.get("reason") or "timeout (%ds)" % int(_EXTRACT_DEADLINE_S)
            start = [r for r in start
                     if self._extract_state.get(r, {}).get("state") != "failed"
                     or self._extract_state.get(r, {}).get("state") is None]
            if not start:
                active = [r for r in wanted
                          if self._extract_state.get(r, {}).get("state") in ("queued", "running")]
                return bool(active)
            self._extract_gen += 1
            gen = self._extract_gen
            for r in start:
                st = self._extract_state.get(r)
                if st is None:
                    st = {"state": "new", "attempts": 0, "first": now, "gen": 0, "reason": ""}
                    self._extract_state[r] = st
                st["state"] = "running"
                st["attempts"] = int(st.get("attempts") or 0) + 1
                st["gen"] = gen
                st["last"] = now
            th = threading.Thread(target=self._extract_worker, args=(list(start), gen),
                                  daemon=True, name="wb-extract-batch")
            for r in start:
                self._extract_threads[r] = th
            th.start()
            return True

    def _extract_worker(self, start, gen: int) -> None:
        store = None
        exc: Optional[BaseException] = None
        try:
            w = self.wave
            store = getattr(w, "store", None)
            if store is not None:
                store.extract_many(start)
        except Exception as e:  # noqa: BLE001
            exc = e
            try:
                if store is not None:
                    store._failed.update(start)
            except Exception:
                pass
        retry: List[str] = []
        now = time.time()
        with self._extract_lock:
            if gen != self._extract_gen:
                return                      # stale worker (wave reloaded) → ignore
            for r in start:
                st = self._extract_state.get(r)
                if st is None:
                    continue
                try:
                    cached = bool(store is not None and store.has_cached(r))
                except Exception:
                    cached = False
                if cached:
                    st["state"] = "done"
                    st["reason"] = ""
                    continue
                st["state"] = "new"         # so request_signals_async may schedule it again
                if (exc is not None
                        or int(st.get("attempts") or 0) >= _EXTRACT_MAX_ATTEMPTS
                        or now - float(st.get("first") or now) > _EXTRACT_DEADLINE_S):
                    st["state"] = "failed"
                    if exc is not None:
                        st["reason"] = "%s: %s" % (type(exc).__name__, exc)
                    elif int(st.get("attempts") or 0) >= _EXTRACT_MAX_ATTEMPTS:
                        st["reason"] = "extraction returned no series after %d attempts" % int(st.get("attempts") or 0)
                    else:
                        st["reason"] = "timeout (%ds)" % int(_EXTRACT_DEADLINE_S)
                else:
                    retry.append(r)
        if retry:
            self.request_signals_async(retry)

    def close_wave(self) -> dict:
        """v0.31.0: detach the loaded waveform from this session (in-memory).

        After this the session behaves like a run without a waveform: the UI
        shows the "未载入波形" state with an 打开波形文件… button, and the user
        can load another waveform file (项目设置 → 应用波形, or 打开波形文件).
        The on-disk run.json / project.json are not modified.
        """
        with self._wave_lock:
            self._wave = None
            self._wave_error = None
            self._wave_loaded = True
            self._wave_closed = True
        self._reset_extract_state()
        # the shared sigtrace Design snapshot references the old wave
        try:
            from . import sigtrace as _st
            _st.clear_caches()
        except Exception:
            pass
        return {"ok": True, "closed": True}

    # ---------------------------------------------------------------- index
    @property
    def index(self) -> SourceIndex:
        if self._index is None:
            sources = [s["path"] for s in self.run.get("sources", []) if s.get("path")]
            signals = self.wave.signals if self.wave else []
            # v0.25.0: the compile context (include dirs + macros) is part of the
            # index — pyslang preprocesses the sources with it (fromBuffers +
            # PreprocessorOptions), so `include / `ifdef / macros resolve.
            self._index = SourceIndex(self.project_dir, sources, signals,
                                      incdirs=self.run.get("incdirs") or [],
                                      defines=self.run.get("defines") or [])
            # Attach declaration locations discovered by the indexer to the
            # signal table (the waveform is parsed before the index exists).
            w = self.wave
            if w is not None:
                for sig in w.signals:
                    src = self._index.src_map.get(sig.path)
                    if src:
                        sig.src = dict(src)
        return self._index

    def source_path(self, rel_file: str) -> Optional[str]:
        """Resolve a source file name to an absolute path.

        v0.14: manual projects may reference RTL files outside project_dir, so
        an allowed source entry may itself be an absolute path (e.g.
        ``D:/other/lib/fifo.v``) — it is then used as-is.  Relative entries
        still must stay inside project_dir (safe_join).
        """
        rel_file = (rel_file or "").replace("\\", "/")
        # match either slash form (absolute entries are stored with the OS form)
        allowed = {s["path"].replace("\\", "/") for s in self.run.get("sources", [])}
        if rel_file in allowed:
            if os.path.isabs(rel_file) or re.match(r"^[A-Za-z]:/", rel_file):
                p = os.path.normpath(rel_file)
            else:
                p = safe_join(self.project_dir, rel_file)
            if p and os.path.isfile(p):
                return p
        # Allow any HDL file under project_dir as a convenience (e.g. headers).
        p = safe_join(self.project_dir, rel_file)
        if p and os.path.exists(p) and os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            if ext in (".v", ".sv", ".vh", ".svh", ".vams", ".vp", ".f", ".txt", ".md", ".json", ".toml"):
                return p
        return None

    # ---------------------------------------------------------- source edit
    def source_text(self, rel_file: str) -> Optional[str]:
        """Read a source file of this run as UTF-8 text (None when missing)."""
        p = self.source_path(rel_file)
        if p is None:
            return None
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return None

    def save_source(self, rel_file: str, text: str) -> dict:
        """Overwrite one of the run's source files (v0.7 code editing).

        Only files that resolve inside the project directory through
        ``source_path`` are writable (same allow-list as reading).  The write is
        atomic (tmp + os.replace) and the source index is rebuilt afterwards so
        tokens / declaration locations reflect the edited file immediately.
        """
        rel = (rel_file or "").replace("\\", "/").strip()
        if not rel:
            raise SessionError("缺少 file 参数")
        if not isinstance(text, str):
            raise SessionError("text 必须是字符串")
        if "\x00" in text:
            raise SessionError("源码内容不能包含 NUL 字符")
        data = text.encode("utf-8")
        if len(data) > 8 * 1024 * 1024:
            raise SessionError("源码过大（上限 8 MB）")
        p = self.source_path(rel)
        if p is None:
            raise SessionError(f"源文件不存在或不允许访问: {rel}")
        real = os.path.realpath(p)
        base = os.path.realpath(self.project_dir)
        if not (real == base or real.startswith(base + os.sep)):
            raise SessionError("不允许写入项目目录之外的文件")
        if not os.path.isfile(p):
            raise SessionError(f"不是普通文件: {rel}")
        tmp = p + ".wb-tmp"
        try:
            with open(tmp, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
        except OSError as e:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise SessionError(f"写入失败: {e}")
        # rebuild the source index so tokens/first-use positions are current
        with self._index_lock:
            self._index = None
            self._missing = None
            try:
                idx = self.index
                engine = idx.engine
                ntok = len(idx.tokens_by_file.get(rel, []))
            except Exception as e:  # noqa: BLE001 — a broken edit must not kill the session
                engine = "error"
                ntok = 0
                self._index_error = f"{type(e).__name__}: {e}"
        return {
            "ok": True,
            "file": rel,
            "bytes": len(data),
            "lines": len(text.splitlines()),
            "mtime": os.path.getmtime(p),
            "index_engine": engine,
            "tokens": ntok,
        }

    def trace_token(self, text: str, file: str = "", line: int = 0, col: int = 0) -> dict:
        """v0.7 code tracing: every origin / occurrence of an identifier.

        Returns all occurrences across the run's source files (declaration
        first, then uses) plus the waveform signals the token maps to (with
        their declaration location), so the UI can list every origin and let
        the user pick one.
        """
        text = (text or "").strip()
        if not text or len(text) > 200:
            raise SessionError("text 无效")
        idx = self.index
        files = [f for f in (idx.source_files or list(idx.tokens_by_file.keys()))]
        file = (file or "").replace("\\", "/")
        if file and file in files:
            files.remove(file)
            files.insert(0, file)
        decl_lines: Dict[str, set] = {}
        for _p, src in idx.src_map.items():
            if src:
                decl_lines.setdefault(src["file"], set()).add(int(src["line"]))
        occ = []
        for f in files:
            toks = idx.tokens_by_file.get(f) or []
            if not toks:
                continue
            lines = (self.source_text(f) or "").split("\n")
            for t in toks:
                if t.get("text") != text:
                    continue
                ln = int(t.get("line") or 0)
                is_decl = ln in decl_lines.get(f, ())
                occ.append({
                    "file": f, "line": ln, "col": t.get("col"), "end_col": t.get("end_col"),
                    "line_text": (lines[ln - 1].strip() if 0 < ln <= len(lines) else ""),
                    "kind": t.get("kind") or "", "role": "decl" if is_decl else "use",
                    "targets": list(t.get("targets") or []),
                    "instances": list(t.get("instances") or []),
                    "module": t.get("module") or "",
                })
        occ.sort(key=lambda o: (files.index(o["file"]) if o["file"] in files else 9999,
                                0 if o["role"] == "decl" else 1, o["line"], o["col"] or 0))
        sig_by_id = {}
        for s in (idx.signals or []):
            sid = getattr(s, "id", None)
            if sid is not None:
                sig_by_id[str(sid)] = s
        ids = []
        for o in occ:
            for tid in o["targets"]:
                if tid not in ids:
                    ids.append(tid)
        signals = []
        for tid in ids:
            s = sig_by_id.get(str(tid))
            if s is None:
                continue
            src = idx.src_map.get(s.path) or (dict(s.src) if getattr(s, "src", None) else None)
            signals.append({
                "id": tid, "path": s.path, "name": s.name, "width": getattr(s, "width", None),
                "src": dict(src) if src else None,
            })
        return {"ok": True, "text": text, "file": file or None, "occurrences": occ, "signals": signals}

    # ------------------------------------------------------- v0.9 data trace
    def trace_data(self, text: str, file: str = "", line: int = 0, col: int = 0,
                   tick: Optional[int] = None, signal: str = "", instance: str = "",
                   legacy: bool = False, mode: str = "auto") -> dict:
        """Signal trace (v0.29.0): where was this signal last assigned?

        See :mod:`wavebridge.sigtrace` for the backward driver trace (port
        propagation, module-scoped assignments, if/else-if/case guards replayed
        against the waveform at the signal's latest value change).  Without a
        waveform / without a change the first assignment is returned.
        ``legacy=True`` keeps the old v0.9 same-name search (``datatrace``).
        """
        if legacy:
            from .datatrace import trace_data as _trace_data
            return _trace_data(self, text, file=file, line=line, col=col, tick=tick, signal_path=signal or "")
        from .sigtrace import trace_data as _trace_data
        return _trace_data(self, text, file=file, line=line, col=col, tick=tick,
                           signal_path=signal or "", instance=instance or "",
                           mode=mode or "auto")

    def module_sites(self, module_name: str) -> dict:
        """v0.29.0: every instantiation site of a module (for double-click on a module name)."""
        from .sigtrace import module_sites
        return module_sites(self, module_name)

    # ------------------------------------------------------- v0.9 compile log
    def compile_payload(self) -> dict:
        """Compile / build log(s) of this run (compile.log, build.log, _runner.log)."""
        run = self.run or {}
        names: List[str] = []
        for key in ("compile_log_file", "build_log_file"):
            v = run.get(key)
            if isinstance(v, str) and v.strip():
                v = v.strip().replace("\\", "/")
                if v not in names:
                    names.append(v)
        for nm in ("compile.log", "build.log", "_runner.log", "compile.txt", "build.txt"):
            if nm not in names:
                names.append(nm)
        files = []
        texts = {}
        for nm in names:
            if os.path.isabs(nm):
                p = nm
            else:
                p = os.path.join(self.run_dir, nm)
            try:
                rp = os.path.realpath(p)
                rd = os.path.realpath(self.run_dir)
                if os.path.commonpath([rp, rd]) != rd:
                    continue
            except Exception:
                continue
            if not os.path.isfile(p):
                continue
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    txt = fh.read()
            except OSError:
                continue
            files.append({"name": nm.replace("\\", "/"), "bytes": os.path.getsize(p), "mtime": os.path.getmtime(p)})
            texts[nm] = txt
        primary = None
        for nm in names:
            if nm in texts and nm != "_runner.log":
                primary = nm
                break
        if primary is None and texts:
            primary = next(iter(texts))
        text = texts.get(primary, "") if primary else ""
        lines_out = []
        ne = nw = 0
        for i, ln in enumerate(text.splitlines(), 1):
            low = ln.lower()
            lvl = None
            if re.search(r"^\s*%?error|^\s*fatal|error:|\berror\b|undefined reference|collect2: error|make: \*\*\*|\bcannot find\b|\bunable to\b", ln, re.I) and not re.search(r"\b0 errors?\b|\berrors?\s*[:=]\s*0\b|no errors?", low):
                lvl = "error"
                ne += 1
            elif re.search(r"^\s*%?warning|warning:|\bwarn\b|\bwarning\b", ln, re.I) and not re.search(r"\b0 warnings?\b|warnings?\s*[:=]\s*0\b|no warnings?", low):
                lvl = "warn"
                nw += 1
            lines_out.append({"n": i, "text": ln, "level": lvl})
        return {
            "ok": True,
            "available": bool(files),
            "primary": primary,
            "files": files,
            "text": text,
            "texts": texts,
            "lines": lines_out,
            "total_lines": len(lines_out),
            "counts": {"errors": ne, "warnings": nw},
            "run_status": run.get("status") or "",
            "command": run.get("compile_command") or run.get("command") or "",
            "note": "" if files else "本次 run 没有保存编译日志（Icarus 后端通常不写 compile.log；Verilator / 脚本后端会写 compile.log）",
        }

    def source_index(self, rel_file: str) -> dict:
        rel_file = (rel_file or "").replace("\\", "/")
        if self.source_path(rel_file) is None:
            raise SessionError(f"源文件不在本次运行的 sources 中: {rel_file}")
        if rel_file not in self.index.source_files:
            # Header or file not part of the compile list: return empty tokens.
            return {
                "file": rel_file,
                "language": "systemverilog" if rel_file.lower().endswith((".sv", ".svh")) else "verilog",
                "engine": self.index.engine,
                "tokens": [],
                "notes": ["该文件不在本次编译的源文件列表中，未建立信号索引。"],
            }
        return self.index.file_index(rel_file)

    # ---------------------------------------------------------------- log
    def log_text(self, refresh: bool = False) -> str:
        path = os.path.join(self.run_dir, self.run.get("log_file") or "sim.log")
        try:
            mtime = os.path.getmtime(path)
            if refresh or self._log_text is None or mtime != self._log_mtime:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    self._log_text = fh.read()
                self._log_mtime = mtime
        except OSError:
            self._log_text = self._log_text or ""
        return self._log_text

    def log_payload(self, tail: Optional[int] = 300, grep: str = "", errors_only: bool = False) -> dict:
        """Return log rows.

        ``tail`` semantics: ``None`` → all rows; ``0`` → no rows (metadata
        only — handy for UVM/error summaries); ``N > 0`` → last N rows;
        negative → ``ValueError`` (callers map it to HTTP 400 / MCP error).
        """
        if tail is not None and tail < 0:
            raise ValueError("tail must be >= 0 (0 = metadata only, omit for all)")
        text = self.log_text(refresh=True)
        lines = text.splitlines()
        total = len(lines)
        rows = [{"n": i, "text": ln} for i, ln in enumerate(lines, 1)]
        if errors_only:
            from .logparse import is_error_line, is_warning_line

            rows = [r for r in rows if is_error_line(r["text"]) or is_warning_line(r["text"])]
        if grep:
            gl = grep.lower()
            rows = [r for r in rows if gl in r["text"].lower()]
        if tail is not None and len(rows) > tail:
            rows = rows[-tail:] if tail > 0 else []
        analysis = analyze_log(text)
        return {
            "ok": True,
            "path": self.run.get("log_file") or "sim.log",
            "total_lines": total,
            "lines": rows,
            "uvm": analysis["uvm"],
            "errors": analysis["error_lines"],
        }

    # ----------------------------------------------------------- session api
    def array_groups(self) -> dict:
        """v0.7: detect multi-dimensional unpacked arrays in the waveform.

        VCD flattens unpacked arrays into one scalar per element, named like
        ``mem[0][0]`` / ``cube[1][2][0]`` (Verilator emits exactly that; see
        examples/array_demo).  Group the signals by ``(<scope>, <base name>)``
        so the viewer can render a matrix/grid at the cursor.
        """
        import re as _re

        w = self.wave
        if w is None:
            return {"ok": True, "arrays": [], "wave_error": self.wave_error}
        pat = _re.compile(r"^(.*?)((?:\[\d+\])+)$")
        groups: Dict[str, dict] = {}
        for sig in w.signals:
            name = str(getattr(sig, "name", "") or "")
            m = pat.match(name)
            if not m:
                continue
            base = m.group(1)
            idx = [int(x) for x in _re.findall(r"\[(\d+)\]", m.group(2))]
            if not base or not idx:
                continue
            scope = str(getattr(sig, "scope", "") or "")
            key = scope + "|" + base
            g = groups.get(key)
            if g is None:
                g = {
                    "key": key, "scope": scope, "base": base,
                    "path": (scope + "." + base) if scope else base,
                    "dims": len(idx), "elements": [], "_idx": {},
                }
                groups[key] = g
            g["elements"].append({
                "id": sig.id, "path": sig.path, "name": name, "idx": idx,
                "width": getattr(sig, "width", None), "msb": getattr(sig, "msb", None),
                "lsb": getattr(sig, "lsb", None),
            })
            g["_idx"][tuple(idx)] = sig.id
        out = []
        for g in groups.values():
            els = g["elements"]
            if len(els) < 2:
                continue
            dims = g["dims"]
            if any(len(e["idx"]) != dims for e in els):
                continue
            widths = [e["width"] for e in els if e["width"] is not None]
            width = max(widths) if widths else None
            shape = [max(e["idx"][d] for e in els) + 1 for d in range(dims)]
            total = 1
            for n in shape:
                total *= n
            els.sort(key=lambda e: tuple(e["idx"]))
            out.append({
                "key": g["key"], "scope": g["scope"], "base": g["base"], "path": g["path"],
                "dims": dims, "shape": shape, "width": width, "count": len(els),
                "complete": len(els) == total, "elements": els,
            })
        # presentation order: 2-D matrices first (largest first), then 3-D, then 1-D vectors
        _dim_rank = {2: 0, 3: 1, 1: 2}
        out.sort(key=lambda a: (_dim_rank.get(a["dims"], 9), -a["count"], a["base"]))
        return {"ok": True, "arrays": out, "signal_count": len(w.signals)}

    # ------------------------------------------------------- missing modules
    def missing_modules(self) -> dict:
        """v0.14: modules that are instantiated but have no source in this run.

        Uses a text scan of the loaded sources (modcheck.analyze_sources) merged
        with hierarchy instances whose ``def`` is null.
        """
        if self._missing is None:
            try:
                from .modcheck import analyze_sources

                files = {}
                for src in self.run.get("sources", []):
                    rel = src.get("path", "")
                    p = self.source_path(rel)
                    if p and os.path.isfile(p):
                        try:
                            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                                files[rel] = fh.read()
                        except OSError:
                            pass
                hierarchy = None
                try:
                    if self.wave is not None:
                        hierarchy = self.index.hierarchy_payload()
                except Exception:
                    hierarchy = None
                # v0.24.0: pass the run's defines so `ifdef branches are evaluated
                # like the compiler would (macros `define'd in the sources are
                # picked up automatically, in file order, incl. `include).
                self._missing = analyze_sources(
                    files,
                    top=self.run.get("top"),
                    hierarchy=hierarchy,
                    defines=self.run.get("defines"),
                )
            except Exception as exc:  # noqa: BLE001 — never break /api/session
                self._missing = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "missing": [], "missing_top": False,
                                 "top": {"name": self.run.get("top"), "defined": False, "file": None, "line": None},
                                 "defined_modules": {}, "instance_count": 0, "notes": []}
        return dict(self._missing)

    def session_payload(self) -> dict:
        w = self.wave
        wave_info = None
        if w is not None:
            wave_info = w.summary()
            wave_info["file"] = self.run.get("wave_file")
        sources = []
        for s in self.run.get("sources", []):
            # v0.14.2: the source index reports files with forward slashes
            # (module_defs.file / sig.src.file), so normalise the session
            # source paths the same way.  source_path() accepts both forms.
            p = (s.get("path", "") or "").replace("\\", "/")
            sources.append({
                "path": p,
                "language": s.get("language", "verilog"),
                "title": p.rsplit("/", 1)[-1],
            })
        text = self.log_text()
        manual = self.run.get("via") == "manual-project" or bool(self.run.get("manual_project"))
        project = None
        if manual:
            try:
                from .projects import load_project

                pj = load_project(self.run_dir)
                if pj:
                    project = {k: pj.get(k) for k in ("id", "name", "project_dir", "rtl", "filelist", "top", "wave", "updated",
                                                      "incdirs", "defines")}
                    project["rtl_count"] = len(pj.get("rtl") or [])
            except Exception:
                project = None
        return {
            "ok": True,
            "run": self.run,
            "manual": manual,
            "project": project,
            "wave_closed": bool(getattr(self, "_wave_closed", False)),
            "project_dir_effective": self.project_dir,
            "project_dir_relocated": bool(self.run.get("project_dir")) and os.path.abspath(self.run.get("project_dir")) != os.path.abspath(self.project_dir),
            "wave": wave_info,
            "wave_error": self.wave_error,
            "sources": sources,
            "top": self.run.get("top"),
            "incdirs": list(self.run.get("incdirs") or []),
            "defines": list(self.run.get("defines") or []),
            "filelist": self.run.get("filelist") or None,
            "filelist_errors": list(self.run.get("filelist_errors") or []),
            "log": {"path": self.run.get("log_file") or "sim.log", "lines": len(text.splitlines())},
            "index_engine": self.index.engine if w is not None else None,
            "index_notes": list(self.index.notes) if w is not None else [],
            "index_diag": dict(getattr(self.index, "diag", {}) or {}) if w is not None else {},
            "missing_modules": self.missing_modules(),
        }
