"""WaveBridge command line interface (``python -m wavebridge`` / ``wavebridge``)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional

from . import __version__


# --------------------------------------------------------------------------
# output helpers
# --------------------------------------------------------------------------

def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _fmt_val(bits: str, width: int, radix: str = "hex") -> str:
    if bits is None:
        return "-"
    if radix == "bin" or width == 1:
        return bits
    if any(c not in "01" for c in bits):
        return bits if width <= 16 else "x" * (width // 4)
    v = int(bits, 2)
    if radix == "hex":
        return f"0x{v:0{(width + 3) // 4}x}"
    if radix == "dec":
        return str(v)
    return bits


def _find_run_dir(arg: Optional[str]) -> str:
    """Resolve a run directory: explicit path, cwd, or the newest run under cwd."""
    if arg:
        p = os.path.abspath(arg)
        if os.path.exists(os.path.join(p, "run.json")):
            return p
        sub = os.path.join(p, "runs")
        if os.path.isdir(sub):
            runs = _list_run_dirs(sub)
            if runs:
                return runs[0]
        raise SystemExit(f"[WaveBridge] 找不到 run.json: {p}")
    cwd = os.getcwd()
    if os.path.exists(os.path.join(cwd, "run.json")):
        return cwd
    sub = os.path.join(cwd, "runs")
    if os.path.isdir(sub):
        runs = _list_run_dirs(sub)
        if runs:
            return runs[0]
    raise SystemExit("[WaveBridge] 未找到运行目录；请传入 <run_dir> 或先执行 `wavebridge run`。")


def _list_run_dirs(runs_base: str) -> List[str]:
    out = []
    if not os.path.isdir(runs_base):
        return out
    for name in os.listdir(runs_base):
        d = os.path.join(runs_base, name)
        rj = os.path.join(d, "run.json")
        if os.path.isfile(rj):
            try:
                mtime = os.path.getmtime(rj)
            except OSError:
                mtime = 0
            out.append((mtime, name, d))
    out.sort(reverse=True)
    return [d for _, _, d in out]


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_run(args) -> int:
    from .config import ConfigError
    from .run import RunError, run_project

    try:
        run = run_project(
            args.project,
            top=args.top,
            backend=args.backend,
            wave=args.wave,
            timeout=args.timeout,
            run_id=args.run_id,
            runs_dir=args.runs_dir,
            quiet=args.json,
            extra_uvm_home=args.uvm_home,
        )
    except (RunError, ConfigError) as e:
        print(f"[WaveBridge] error: {e}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(run)
    return 0 if run.get("status") == "passed" else 1


def cmd_view(args) -> int:
    from .server import serve_view

    run_dir = _find_run_dir(args.run_dir)
    try:
        serve_view(run_dir, host=args.host, port=args.port, open_browser=not args.no_browser)
    except OSError as e:
        print(f"[WaveBridge] 无法启动 viewer: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_list(args) -> int:
    bases: List[str] = []
    if args.project:
        bases.append(os.path.join(os.path.abspath(args.project), "runs"))
    else:
        cwd = os.getcwd()
        if os.path.isdir(os.path.join(cwd, "runs")):
            bases.append(os.path.join(cwd, "runs"))
        # also list sibling project runs under the workspace examples dir
        from .paths import workspace_root

        ex = os.path.join(workspace_root(), "examples")
        if os.path.isdir(ex):
            for name in sorted(os.listdir(ex)):
                r = os.path.join(ex, name, "runs")
                if os.path.isdir(r):
                    bases.append(r)
    rows = []
    for b in bases:
        for d in _list_run_dirs(b):
            try:
                with open(os.path.join(d, "run.json"), "r", encoding="utf-8-sig") as fh:
                    r = json.load(fh)
            except Exception:
                continue
            rows.append({
                "run_id": r.get("run_id"), "project": r.get("project"), "status": r.get("status"),
                "summary": r.get("summary"), "backend": r.get("backend"),
                "wave_file": r.get("wave_file"), "started_at": r.get("started_at"),
                "duration_s": r.get("duration_s"), "run_dir": d,
            })
    rows.sort(key=lambda r: r.get("started_at") or "", reverse=True)
    if args.json:
        _print_json(rows)
        return 0
    if not rows:
        print("没有找到运行记录。先运行 `wavebridge run <project>`。")
        return 0
    print(f"{'STARTED':<21} {'PROJECT':<14} {'STATUS':<8} {'WAVE':<16} RUN")
    for r in rows:
        print(f"{str(r['started_at'])[:19]:<21} {str(r['project']):<14} {str(r['status']).upper():<8} "
              f"{str(r['wave_file'] or '-'):<16} {r['run_dir']}")
    return 0


def cmd_info(args) -> int:
    from .session import RunSession, SessionError

    run_dir = _find_run_dir(args.run_dir)
    try:
        s = RunSession(run_dir)
    except SessionError as e:
        print(f"[WaveBridge] {e}", file=sys.stderr)
        return 2
    w = s.wave
    info = {
        "run": s.run,
        "wave": w.summary() if w else None,
        "wave_error": s.wave_error,
        "index_engine": s.index.engine if w else None,
    }
    if args.json:
        _print_json(info)
        return 0
    r = s.run
    print(f"run_id      : {r.get('run_id')}")
    print(f"project     : {r.get('project')}  ({r.get('project_dir')})")
    print(f"status      : {r.get('status')}  — {r.get('summary')}")
    print(f"backend     : {r.get('backend')}  via={r.get('via')}")
    print(f"top         : {r.get('top')}")
    print(f"duration    : {r.get('duration_s')} s")
    print(f"waveform    : {r.get('wave_file') or 'none'}  {('error: ' + s.wave_error) if s.wave_error else ''}")
    if w:
        ts = w.timescale
        print(f"wave range  : {w.start_time}..{w.end_time} ticks  (timescale {ts.text})")
        print(f"signals     : {len(w.signals)}   index engine: {s.index.engine}")
    print(f"log         : {os.path.join(run_dir, 'sim.log')}")
    print(f"sources     : {', '.join(x['path'] for x in r.get('sources', []))}")
    return 0


def cmd_onboarding(args) -> int:
    """v0.24.0: first-run setup wizard state — show / reset (show it again)."""
    from .onboarding import onboarding_status, reset_onboarding

    if args.reset:
        data = reset_onboarding()
        if args.json:
            _print_json(data)
            return 0
        print(f"[WaveBridge] 首次启动向导已重置：下次打开界面会重新弹出（当前语言 {data.get('language')}）。")
        return 0
    data = onboarding_status(include_details=True)
    if args.json:
        _print_json(data)
        return 0
    print(f"[WaveBridge] 首次启动向导: {'将显示' if data.get('needed') else '已完成（不再显示）'}"
          f"  done={data.get('done')}  forced={data.get('forced')}  suppressed={data.get('suppressed')}")
    print(f"[WaveBridge] 当前语言: {data.get('language')}  | 设置文件: {data.get('preferences_file') or ''}")
    if data.get("needed"):
        print(f"[WaveBridge] 可选语言: {', '.join(l.get('code', '') for l in (data.get('languages') or []))}")
        sims = (data.get("simulators") or {}).get("simulators") or []
        print(f"[WaveBridge] 检测到的仿真器: {', '.join((s.get('name') or s.get('id') or '') + ('✓' if s.get('available') else '✗') for s in sims)}")
    print("[WaveBridge] 重新显示: wavebridge onboarding --reset")
    return 0


def cmd_doctor(args) -> int:
    from .adapters import probe_tools, read_support, to_vcd
    from .run import backend_status

    tools = probe_tools()
    backends = backend_status()
    support = read_support(tools)
    data = {
        "wavebridge": __version__,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "tools": {k: {"path": v.path, "version": v.version} for k, v in tools.items()},
        "backends": backends,
        "formats": support,
        "fsdb": {
            "native": False,
            "fsdb2vcd": tools.get("fsdb2vcd").path if "fsdb2vcd" in tools else None,
            "note": "FSDB is Synopsys proprietary; WaveBridge bridges via external fsdb2vcd when present.",
        },
    }
    if args.json:
        _print_json(data)
        return 0
    print(f"WaveBridge {__version__}  (Python {data['python']}, {sys.platform})")
    print("\nTools:")
    for k, v in tools.items():
        print(f"  {k:<10} {'OK  ' if v.path else 'MISS'} {v.path or ''}  {v.version or ''}")
    print("\nSimulation backends:")
    for k in ("iverilog", "verilator", "verilator-uvm"):
        b = backends.get(k, {})
        print(f"  {k:<14} {'available' if b.get('available') else 'unavailable'}  {b.get('version') or ''}  via={b.get('via')}")
        if k == "verilator-uvm":
            print(f"                 UVM_HOME={b.get('uvm_home') or 'not found'}")
    print("\nWaveform formats (read):")
    for f in support:
        state = "OK  " if f["available"] else "MISS"
        if f["tool"]:
            print(f"  {f['format']:<6} {state} via {f['tool']:<14} {f['path'] or ''}")
        else:
            print(f"  {f['format']:<6} {state} built-in parser  (.vcd, .vcd.gz, .vcd.bz2, .vcd.xz)")
    missing = [f["tool"] for f in support if f["tool"] and not f["available"]]
    if missing:
        print("\n  Missing converters: " + ", ".join(missing)
              + "\n  Install the corresponding vendor tool / GTKWave and put it on PATH, or set"
              + "\n  WAVEBRIDGE_<TOOL> / VPD2VCD_BIN / WLF2VCD_BIN / SIMVISDBUTIL_BIN / VWDB2VCD_BIN.")
    print("  Note: .wdb (Vivado XSim) has no vendor VCD export and is not readable directly;"
          "\n        dump VCD with $dumpfile/$dumpvars instead.")
    return 0


def cmd_desktop(args) -> int:
    from .desktop import main as desktop_main

    argv = [a for a in (args.run_dir,) if a] + ["--width", str(args.width), "--height", str(args.height)]
    if args.debug:
        argv.append("--debug")
    if getattr(args, "screen", None) is not None:
        argv += ["--screen", str(args.screen)]
    return desktop_main(argv)


def _resolve_open_target(args):
    """Shared by `open`: apply --top/--wave/--filelist/--rtl overrides."""
    from . import projects

    rtl = None
    if getattr(args, "rtl", None):
        rtl = []
        for item in args.rtl:
            for piece in str(item).split(";"):
                piece = piece.strip().strip('"')
                if piece:
                    rtl.append(piece)
    res = projects.open_target(
        getattr(args, "target", None) or None,
        name=getattr(args, "name", None) or None,
        top=(args.top if getattr(args, "top", None) is not None else projects._UNSET),
        wave=(args.wave if getattr(args, "wave", None) else projects._UNSET),
        filelist=(args.filelist if getattr(args, "filelist", None) else projects._UNSET),
        rtl=rtl,
        force_project=bool(getattr(args, "project", False)),
    )
    return res


def _find_desktop_exe() -> Optional[str]:
    """Locate a built WaveBridge.exe (env override → repo dist → PATH)."""
    import shutil

    env = os.environ.get("WAVEBRIDGE_EXE")
    if env and os.path.isfile(env):
        return os.path.abspath(env)
    try:
        from .paths import workspace_root

        cand = os.path.join(workspace_root(), "dist", "WaveBridge", "WaveBridge.exe")
        if os.path.isfile(cand):
            return cand
    except Exception:
        pass
    if os.name == "nt":
        w = shutil.which("WaveBridge.exe") or shutil.which("WaveBridge")
        if w:
            return w
    return None


def cmd_open(args) -> int:
    """v0.14: one command — open a whole project (RTL + top + waveform)."""
    res = _resolve_open_target(args)
    if not res.get("ok"):
        print(f"[WaveBridge] {res.get('error') or '无法打开'}", file=sys.stderr)
        return 2
    run_dir = res.get("run_dir")
    if not run_dir:
        print("[WaveBridge] 没有可打开的项目。用法: wavebridge open <项目目录 | .f | 波形文件 | run 目录>")
        return 2
    run = res.get("run") or {}
    if args.json:
        _print_json({"ok": True, "run_dir": run_dir, "project": bool(res.get("project")), "run": run})
        return 0
    print(f"[WaveBridge] 项目: {run.get('project') or '-'}  ({run.get('project_dir') or '-'})")
    print(f"[WaveBridge] 会话: {run_dir}")
    print(f"[WaveBridge] 源码: {len(run.get('sources') or [])} 个" + (f"，由 filelist 提供: {run.get('filelist')}" if run.get("filelist") else ""))
    if run.get("incdirs"):
        print(f"[WaveBridge] 包含目录: {', '.join(run['incdirs'])}")
    print(f"[WaveBridge] top: {run.get('top') or '（未设置）'}")
    print(f"[WaveBridge] 波形: {run.get('wave_file') or '（未设置）'}")
    if run.get("filelist_errors"):
        print("[WaveBridge] filelist 警告: " + "; ".join(run["filelist_errors"][:3]))
    try:
        from .modcheck import analyze_sources

        from .session import RunSession

        sess = RunSession(run_dir)
        mm = sess.missing_modules()
        topm = mm.get("top") or {}
        if mm.get("missing_top") and topm.get("name"):
            print(f"[WaveBridge] ⚠ top 模块 {topm['name']} 没有找到源码：请在「项目设置…」里改 top，或添加定义它的 RTL / filelist。")
        if mm.get("missing"):
            names = ", ".join(m.get("module") for m in mm["missing"][:8])
            extra = f"（另外 top {topm['name']} 也没有源码）" if mm.get("missing_top") else ""
            print(f"[WaveBridge] ⚠ 缺少 {len(mm['missing'])} 个模块的源码: {names}{extra}")
            print("[WaveBridge]   可在「文件 → 添加 RTL 文件…」或 filelist 中补上，打开后界面也会提示。")
    except Exception:
        pass
    if args.no_browser and not args.exe:
        print("[WaveBridge] --no-browser 只做解析/建会话；加 --exe 或去掉 --no-browser 才会打开界面。")
        return 0
    if args.exe:
        # v0.19.0: one desktop window only.  If it is already running, ask it to
        # switch to this run (guictl command file) — same window, same port.
        try:
            from . import guictl

            _st = guictl.read_state()
        except Exception:
            _st = None
        if _st and int(_st.get("pid") or 0) != os.getpid():
            try:
                guictl.send_open(run_dir)
                print(f"[WaveBridge] 已切换到正在运行的桌面窗口 (pid {_st.get('pid')})，端口不变")
                return 0
            except Exception:
                pass
        # prefer the built desktop exe (one command → app window); fall back to
        # the pywebview desktop main when no exe is present (source checkout
        # without a build / non-Windows).
        exe = _find_desktop_exe()
        if exe:
            import subprocess

            argv = [exe, run_dir, "--width", str(args.width or 1600), "--height", str(args.height or 960)]
            try:
                subprocess.Popen(argv, cwd=os.path.dirname(exe))
                print(f"[WaveBridge] 已启动桌面软件: {exe}")
                return 0
            except OSError as e:
                print(f"[WaveBridge] 无法启动桌面 exe（{e}），改用内嵌窗口…", file=sys.stderr)
        from .desktop import main as desktop_main

        argv = [run_dir, "--width", str(args.width or 1600), "--height", str(args.height or 960)]
        return desktop_main(argv)
    from .server import serve_view

    try:
        serve_view(run_dir, host=args.host, port=args.port, open_browser=not args.no_browser)
    except OSError as e:
        print(f"[WaveBridge] 无法启动 viewer: {e}", file=sys.stderr)
        return 2
    return 0


def cmd_convert(args) -> int:
    """v0.14: convert a waveform file (VCD <-> FSDB / FST / GHW)."""
    from . import waveconv

    if args.engines:
        _print_json(waveconv.probe_engines())
        return 0
    if not args.src:
        print("[WaveBridge] 用法: wavebridge convert <src> [dst] [--to fsdb|vcd|fst|ghw] [--force]；或 --engines 查看可用转换器")
        return 2
    res = waveconv.convert(args.src, args.dst, to=args.to, force=args.force, timeout=args.timeout)
    if args.json:
        _print_json(res)
        return 0 if res.get("ok") else 1
    if res.get("ok"):
        print(f"[WaveBridge] 已转换: {res['src']}  →  {res['dst']}  ({res.get('bytes') or 0} B, {res.get('elapsed_s')} s, {' → '.join(res.get('engine') or [])})")
        for m in res.get("warnings") or []:
            print(f"[WaveBridge] 提示: {m}")
        return 0
    print(f"[WaveBridge] 转换失败: {res.get('error')}", file=sys.stderr)
    for m in res.get("messages") or []:
        print(f"  {m}", file=sys.stderr)
    return 1


def cmd_modcheck(args) -> int:
    """v0.14: report modules that are instantiated but whose source is missing."""
    from . import projects as _projects
    from .session import RunSession

    run_dir = None
    if args.target:
        res = _projects.open_target(args.target, top=(args.top if args.top else _projects._UNSET),
                                    wave=(args.wave if args.wave else _projects._UNSET),
                                    filelist=(args.filelist if args.filelist else _projects._UNSET))
        if not res.get("ok"):
            print(f"[WaveBridge] {res.get('error')}", file=sys.stderr)
            return 2
        run_dir = res.get("run_dir")
    if not run_dir:
        run_dir = _find_run_dir(None)
    sess = RunSession(run_dir)
    mm = sess.missing_modules()
    if args.json:
        _print_json(mm)
        return 0 if not mm.get("missing") else 1
    top = mm.get("top") or {}
    print(f"[WaveBridge] 项目: {sess.run.get('project')}   top: {top.get('name') or '（未设置）'}" +
          ("" if top.get("defined") else "  ⚠ top 源码未找到"))
    for m in mm.get("missing") or []:
        sites = ", ".join(f"{s.get('file')}:{s.get('line')}" for s in (m.get("sites") or [])[:4])
        print(f"  ⚠ 缺少模块源码: {m.get('module')}" + (f"  （实例化于 {sites}）" if sites else ""))
    if not mm.get("missing") and not mm.get("missing_top"):
        print(f"[WaveBridge] 未发现缺失模块（{mm.get('instance_count', 0)} 处模块实例化均有源码定义）。")
    return 0 if not mm.get("missing") and not mm.get("missing_top") else 1


def cmd_project(args) -> int:
    """v0.14: list/manage manual projects under ~/.wavebridge/projects."""
    from . import projects

    act = getattr(args, "project_cmd", None) or "list"
    if act == "list":
        items = projects.list_projects(50)
        if args.json:
            _print_json({"ok": True, "projects": items})
            return 0
        if not items:
            print("[WaveBridge] 还没有手动项目。用 `wavebridge open <项目目录|.f|波形>` 创建。")
            return 0
        for p in items:
            print(f"{p['id']:<40} top={p.get('top') or '-':<14} rtl={p['rtl_count']:<3} wave={p.get('wave') or '-'}  ({p.get('updated')})")
        return 0
    if act == "show":
        pj = projects.load_project(args.id)
        if not pj:
            print(f"[WaveBridge] 项目不存在: {args.id}", file=sys.stderr)
            return 2
        _print_json({k: v for k, v in pj.items() if not k.startswith("_")})
        return 0
    if act == "remove":
        pj = projects.load_project(args.id)
        if not pj:
            print(f"[WaveBridge] 项目不存在: {args.id}", file=sys.stderr)
            return 2
        import shutil

        shutil.rmtree(pj["_dir"], ignore_errors=True)
        print(f"[WaveBridge] 已删除项目记录: {args.id}（不会删除任何 RTL / 波形文件）")
        return 0
    print("[WaveBridge] 未知 project 子命令", file=sys.stderr)
    return 2


def cmd_mcp(args) -> int:
    from .mcp_server import main as mcp_main

    argv: List[str] = []
    if args.run_dir:
        argv += ["--run-dir", args.run_dir]
    if args.transport:
        argv += ["--transport", args.transport]
    if args.port:
        argv += ["--port", str(args.port)]
    if args.project_root:
        argv += ["--project-root", args.project_root]
    return mcp_main(argv)


# ---------------------------------------------------------------- wave cmds

def _open_wave(run_dir_arg: str):
    from .session import RunSession, SessionError

    run_dir = _find_run_dir(run_dir_arg)
    try:
        s = RunSession(run_dir)
        w = s.wave
    except SessionError as e:
        raise SystemExit(f"[WaveBridge] {e}")
    if w is None:
        raise SystemExit(f"[WaveBridge] 没有可用的波形: {s.wave_error}")
    return s, w


def cmd_wave(args) -> int:
    sub = args.wave_cmd
    if sub == "summary":
        s, w = _open_wave(args.run_dir)
        try:
            changed = w.changed_signals(0, w.end_time, limit=100)
        except Exception as exc:  # lazy store: no full-signal activity scan
            changed = []
            if not args.json:
                print(f"note: {exc}")
        data = {"wave": w.summary(), "scopes": w.scopes(), "changed": changed}
        if args.json:
            _print_json(data)
        else:
            print(f"wave: {w.summary()['file']}  timescale={w.timescale.text}  range={w.start_time}..{w.end_time}  signals={len(w.signals)}")
            print("scopes:", ", ".join(w.scopes()[:30]))
            for c in data["changed"][:25]:
                print(f"  {c['transitions']:>5} transitions  {c['path']}  [{c['width']}]")
        return 0

    if sub == "signals":
        s, w = _open_wave(args.run_dir)
        res = w.search(args.q or "", limit=args.limit)
        if args.json:
            _print_json({"count": len(res), "total": len(w.signals), "signals": [x.to_dict() for x in res]})
        else:
            for x in res:
                print(f"{x.id}\t{x.width:>3}\t{x.var_type:<8}\t{x.path}")
            print(f"-- {len(res)} of {len(w.signals)} signals")
        return 0

    if sub == "value":
        s, w = _open_wave(args.run_dir)
        ids = w.resolve_many(args.signal)
        if not ids:
            raise SystemExit(f"[WaveBridge] 未找到信号: {args.signal}")
        w.ensure_store_refs(ids)          # v0.36.0: one merged lazy extraction pass
        out = {}
        for sid in ids:
            sig = w.get(sid)
            for t in args.t or [w.end_time]:
                bits = w.value_at(sid, t)
                out.setdefault(sig.path, []).append({"t": t, "bits": bits, "hex": _fmt_val(bits, sig.width, "hex"), "dec": _fmt_val(bits, sig.width, "dec") if sig.width <= 64 else None})
        if args.json:
            _print_json({"values": out})
        else:
            for path, rows in out.items():
                for r in rows:
                    print(f"{path} @ {r['t']} = {r['bits']}  ({r['hex']})")
        return 0

    if sub == "edges":
        s, w = _open_wave(args.run_dir)
        ids = w.resolve_many([args.signal])
        if not ids:
            raise SystemExit(f"[WaveBridge] 未找到信号: {args.signal}")
        sid = ids[0]
        start = args.start if args.start is not None else w.start_time
        end = args.end if args.end is not None else w.end_time
        ev = w.edges(sid, start, end, kind=args.kind or "any", max_events=args.max or 500)
        if args.json:
            _print_json({"signal": w.get(sid).path, "start": start, "end": end, "kind": args.kind or "any", "edges": ev})
        else:
            for e in ev:
                print(f"{e['t']:>10}  {e['from']} -> {e['to']}")
            print(f"-- {len(ev)} edges")
        return 0

    if sub == "stats":
        s, w = _open_wave(args.run_dir)
        ids = w.resolve_many(args.signal)
        start = args.start if args.start is not None else w.start_time
        end = args.end if args.end is not None else w.end_time
        w.ensure_store_refs(ids)          # v0.36.0: one merged lazy extraction pass
        stats = {sid: w.stats(sid, start, end) for sid in ids}
        if args.json:
            _print_json({"start": start, "end": end, "stats": stats})
        else:
            for sid, st in stats.items():
                sig = w.get(sid)
                print(f"{sig.path}: width={st['width']} transitions={st['transitions']} min={st['min']} max={st['max']} has_x={st['has_x']} first={st['first']} last={st['last']}")
        return 0

    if sub == "sample":
        s, w = _open_wave(args.run_dir)
        ids = w.resolve_many(args.signal)
        try:
            times = [int(x.strip()) for x in args.times.split(",") if x.strip() != ""]
        except ValueError:
            raise SystemExit(f"[WaveBridge] --times 必须是逗号分隔的整数 tick 列表: {args.times!r}")
        if not times:
            raise SystemExit("[WaveBridge] --times 不能为空")
        w.ensure_store_refs(ids)          # v0.36.0: one merged lazy extraction pass
        vals = w.sample(ids, times)
        if args.json:
            _print_json({"times": times, "values": {w.get(k).path: v for k, v in vals.items()}})
        else:
            print("time\t" + "\t".join(w.get(k).path for k in vals))
            for i, t in enumerate(times):
                print(f"{t}\t" + "\t".join(v[i] for v in vals.values()))
        return 0

    if sub == "changes":
        s, w = _open_wave(args.run_dir)
        ids = w.resolve_many([args.signal]) if args.signal else [x.id for x in w.signals]
        if not ids:
            raise SystemExit(f"[WaveBridge] 未找到信号: {args.signal}")
        start = args.start if args.start is not None else w.start_time
        end = args.end if args.end is not None else w.end_time
        w.ensure_store_refs(ids)          # v0.36.0: one merged lazy extraction pass
        series = {w.get(sid).path: w.changes_in(sid, start, end) for sid in ids}
        if args.json:
            _print_json({"start": start, "end": end, "series": series})
        else:
            for path, ev in series.items():
                print(f"== {path}")
                for t, v in ev[: args.max or 200]:
                    print(f"  {t:>10}  {v}")
        return 0

    if sub == "dump":
        # Machine-readable dump for AI agents: sampled table over a window.
        s, w = _open_wave(args.run_dir)
        ids = w.resolve_many(args.signal) if args.signal else [x.id for x in w.signals[: args.limit]]
        start = args.start if args.start is not None else w.start_time
        end = args.end if args.end is not None else w.end_time
        step = args.step or max(1, (end - start) // 20 or 1)
        times = list(range(start, end + 1, step))
        w.ensure_store_refs(ids)          # v0.36.0: one merged lazy extraction pass
        vals = w.sample(ids, times)
        if args.json:
            _print_json({"times": times, "columns": [w.get(k).path for k in vals], "rows": [[vals[k][i] for k in vals] for i in range(len(times))]})
        else:
            cols = [w.get(k).path for k in vals]
            print("time\t" + "\t".join(cols))
            for i, t in enumerate(times):
                print(f"{t}\t" + "\t".join(vals[k][i] for k in vals))
        return 0

    raise SystemExit(f"unknown wave subcommand: {sub}")


def cmd_log(args) -> int:
    from .session import RunSession

    run_dir = _find_run_dir(args.run_dir)
    if args.tail is not None and args.tail < 0:
        print("[WaveBridge] error: --tail 必须 >= 0（0 表示只显示 UVM/错误摘要，不显示日志行）", file=sys.stderr)
        return 2
    try:
        payload = RunSession(run_dir).log_payload(tail=None if getattr(args, "all", False) else args.tail, grep=args.grep or "", errors_only=args.errors)
    except ValueError as e:
        print(f"[WaveBridge] error: {e}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(payload)
        return 0
    for r in payload["lines"]:
        print(f"{r['n']:>6} | {r['text']}")
    print(f"-- {len(payload['lines'])} shown / {payload['total_lines']} total lines")
    return 0


def cmd_src(args) -> int:
    from .session import RunSession, SessionError

    run_dir = _find_run_dir(args.run_dir)
    s = RunSession(run_dir)
    f = args.file
    if not f:
        files = [x["path"] for x in s.run.get("sources", [])]
        for x in files:
            print(x)
        return 0
    try:
        idx = s.source_index(f)
    except SessionError as e:
        print(f"[WaveBridge] {e}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(idx)
        return 0
    for t in idx["tokens"]:
        tgt = ",".join(t.get("targets") or []) or "-"
        print(f"{t['line']:>4}:{t['col']:<3} {t['kind']:<8} {t['text']:<16} -> {tgt}")
    print(f"-- {len(idx['tokens'])} tokens (engine={idx.get('engine')})")
    return 0


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    from . import __version__ as ver

    p = argparse.ArgumentParser(
        prog="wavebridge",
        description="WaveBridge — 开源 Verilog/SystemVerilog 仿真 · 波形 · 源码联动 · AI MCP 工作台",
    )
    p.add_argument("--version", action="version", version=f"WaveBridge {ver}")
    sub = p.add_subparsers(dest="command", required=True)

    # run
    pr = sub.add_parser("run", help="运行一次仿真（Icarus Verilog / Verilator / Verilator+UVM）")
    pr.add_argument("project", nargs="?", default=".", help="项目目录（默认当前目录）")
    pr.add_argument("--top", help="顶层模块名")
    pr.add_argument("--backend", choices=["auto", "iverilog", "verilator", "verilator-uvm", "xsim", "irun", "vcs", "modelsim"], help="仿真后端（默认用 设置 → 仿真器 选中的仿真器）")
    pr.add_argument("--wave", choices=["vcd", "fst"], help="波形格式（默认 vcd）")
    pr.add_argument("--timeout", type=float, help="仿真超时秒数")
    pr.add_argument("--run-id", help="指定 run id")
    pr.add_argument("--runs-dir", help="runs 输出目录")
    pr.add_argument("--uvm-home", help="UVM 库路径（覆盖 UVM_HOME）")
    pr.add_argument("--json", action="store_true", help="输出 run.json")
    pr.set_defaults(func=cmd_run)

    # view
    pv = sub.add_parser("view", help="启动 Web 波形查看器（源码联动 + 拖拽信号）")
    pv.add_argument("run_dir", nargs="?", help="run 目录或项目目录（默认当前目录/最新 run）")
    pv.add_argument("--port", type=int, default=8765)
    pv.add_argument("--host", default="127.0.0.1")
    pv.add_argument("--no-browser", action="store_true")
    pv.set_defaults(func=cmd_view)

    # open (v0.14): one command → project (RTL + top + waveform) in the desktop app / browser
    pop = sub.add_parser("open", help="一键打开项目：RTL 源码（含 filelist）+ top + 波形（VCD/FST/GHW/FSDB/VPD/WLF/SHM/VWDB）")
    pop.add_argument("target", nargs="?", help="项目目录 / run 目录 / .f filelist / 波形文件（.vcd/.vcd.gz/.fst/.ghw/.fsdb/.vpd/.wlf/.shm/.vwdb）/ 项目 id；省略=当前目录")
    pop.add_argument("--top", help="顶层模块名（写入项目）")
    pop.add_argument("--wave", help="波形文件路径（.vcd[.gz|.bz2|.xz]/.fst/.ghw/.fsdb/.vpd/.wlf/.shm/.vwdb）")
    pop.add_argument("--filelist", help="filelist 路径（.f）；解析出 RTL 与 +incdir+/+define+")
    pop.add_argument("--rtl", action="append", help="额外 RTL 文件（可重复；也可用 ; 分隔多个）")
    pop.add_argument("--name", help="项目名")
    pop.add_argument("--project", action="store_true", help="即使目标是 run 目录也转成手动项目（可再编辑）")
    pop.add_argument("--exe", action="store_true", help="用桌面 exe / 原生窗口打开（默认：浏览器 viewer）")
    pop.add_argument("--no-browser", action="store_true", help="只解析项目并建会话，不启动界面")
    pop.add_argument("--port", type=int, default=8765)
    pop.add_argument("--host", default="127.0.0.1")
    pop.add_argument("--width", type=int, default=1600, help="--exe 时窗口宽度")
    pop.add_argument("--height", type=int, default=960, help="--exe 时窗口高度")
    pop.add_argument("--json", action="store_true", help="输出解析结果 JSON")
    pop.set_defaults(func=cmd_open)

    # convert (v0.14): VCD <-> FSDB / FST / GHW
    pcv = sub.add_parser("convert", help="波形格式转换：VCD ⇄ FSDB（以及 FST/GHW）")
    pcv.add_argument("src", nargs="?", help="源波形文件")
    pcv.add_argument("dst", nargs="?", help="目标路径（省略=同目录同名换扩展名）")
    pcv.add_argument("--to", choices=["vcd", "fsdb", "fst", "ghw"], help="目标格式（默认按 dst 扩展名推断）")
    pcv.add_argument("--force", action="store_true", help="覆盖已存在的目标文件")
    pcv.add_argument("--timeout", type=float, default=600.0)
    pcv.add_argument("--engines", action="store_true", help="只检测可用的转换器（fsdb2vcd / vcd2fsdb / fst2vcd / vcd2fst …）")
    pcv.add_argument("--json", action="store_true")
    pcv.set_defaults(func=cmd_convert)

    # modcheck (v0.14): missing module sources
    pmm = sub.add_parser("modcheck", help="检查缺失的 module 源码（被实例化但没有定义）")
    pmm.add_argument("target", nargs="?", help="项目目录 / run 目录 / .f / 波形（省略=当前目录）")
    pmm.add_argument("--top", help="顶层模块名")
    pmm.add_argument("--wave", help="波形文件")
    pmm.add_argument("--filelist", help="filelist")
    pmm.add_argument("--json", action="store_true")
    pmm.set_defaults(func=cmd_modcheck)

    # project (v0.14): manual project records
    ppj = sub.add_parser("project", help="手动项目记录（~/.wavebridge/projects）: list / show / remove")
    pps = ppj.add_subparsers(dest="project_cmd", required=True)
    p1 = pps.add_parser("list", help="列出项目")
    p1.add_argument("--json", action="store_true")
    p2 = pps.add_parser("show", help="查看项目 project.json")
    p2.add_argument("id")
    p3 = pps.add_parser("remove", help="删除项目记录（不删源文件）")
    p3.add_argument("id")
    ppj.set_defaults(func=cmd_project)

    # desktop
    pdt = sub.add_parser("desktop", help="启动 WaveBridge 桌面软件（原生窗口，非浏览器）")
    pdt.add_argument("run_dir", nargs="?", help="run 目录 / 项目目录 / .f / 波形文件（省略则显示欢迎页，不自动打开项目）")
    pdt.add_argument("--width", type=int, default=1600)
    pdt.add_argument("--height", type=int, default=960)
    pdt.add_argument("--debug", action="store_true", help="开启 WebView 调试工具")
    pdt.add_argument("--screen", type=int, default=None, metavar="N", help="在多屏上把窗口居中放到第 N 块屏幕（0 起；默认恢复上次所在屏幕）")
    pdt.set_defaults(func=cmd_desktop)

    # list
    pl = sub.add_parser("list", help="列出运行记录")
    pl.add_argument("--project", help="只列某个项目的 runs")
    pl.add_argument("--json", action="store_true")
    pl.set_defaults(func=cmd_list)

    # info
    pi = sub.add_parser("info", help="查看 run 目录摘要")
    pi.add_argument("run_dir", nargs="?")
    pi.add_argument("--json", action="store_true")
    pi.set_defaults(func=cmd_info)

    # doctor
    pd = sub.add_parser("doctor", help="检查工具链与后端可用性")
    pd.add_argument("--json", action="store_true")
    pd.set_defaults(func=cmd_doctor)

    # v0.24.0 first-run onboarding wizard state
    po = sub.add_parser("onboarding", help="首次启动向导（语言 + 仿真器）：查看状态 / --reset 重新显示")
    po.add_argument("--reset", action="store_true", help="清除完成标记：下次打开界面重新弹出向导")
    po.add_argument("--json", action="store_true")
    po.set_defaults(func=cmd_onboarding)

    # mcp
    pm = sub.add_parser("mcp", help="启动 MCP 服务器（AI agent 集成）")
    pm.add_argument("--run-dir", help="默认打开的 run 目录")
    pm.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    pm.add_argument("--port", type=int, default=8766)
    pm.add_argument("--project-root", help="允许运行仿真的项目根目录（默认：本仓库及其 examples）")
    pm.set_defaults(func=cmd_mcp)

    # wave
    pw = sub.add_parser("wave", help="命令行查询波形（适合脚本与 AI agent）")
    pw.add_argument("run_dir", nargs="?", help="run 目录")
    wsub = pw.add_subparsers(dest="wave_cmd", required=True)

    ws = wsub.add_parser("summary", help="波形概览 + 活跃信号")
    ws.add_argument("--json", action="store_true")
    ws.set_defaults(func=cmd_wave)

    ws = wsub.add_parser("signals", help="搜索信号")
    ws.add_argument("--q", default="")
    ws.add_argument("--limit", type=int, default=500)
    ws.add_argument("--json", action="store_true")
    ws.set_defaults(func=cmd_wave)

    wv = wsub.add_parser("value", help="查询某时刻信号值")
    wv.add_argument("signal", nargs="+")
    wv.add_argument("--t", type=int, action="append", help="时间 tick（可多次指定；默认 end）")
    wv.add_argument("--json", action="store_true")
    wv.set_defaults(func=cmd_wave)

    we = wsub.add_parser("edges", help="列出跳变沿")
    we.add_argument("signal")
    we.add_argument("--start", type=int)
    we.add_argument("--end", type=int)
    we.add_argument("--kind", choices=["any", "rise", "fall"], default="any")
    we.add_argument("--max", type=int, default=500)
    we.add_argument("--json", action="store_true")
    we.set_defaults(func=cmd_wave)

    wt = wsub.add_parser("stats", help="窗口统计（跳变数/最值/是否有 X）")
    wt.add_argument("signal", nargs="+")
    wt.add_argument("--start", type=int)
    wt.add_argument("--end", type=int)
    wt.add_argument("--json", action="store_true")
    wt.set_defaults(func=cmd_wave)

    wm = wsub.add_parser("sample", help="在指定时间点采样")
    wm.add_argument("signal", nargs="+")
    wm.add_argument("--times", required=True, help="逗号分隔的 tick 列表，如 0,5,10")
    wm.add_argument("--json", action="store_true")
    wm.set_defaults(func=cmd_wave)

    wc = wsub.add_parser("changes", help="列出变化序列")
    wc.add_argument("signal", nargs="?")
    wc.add_argument("--start", type=int)
    wc.add_argument("--end", type=int)
    wc.add_argument("--max", type=int, default=200)
    wc.add_argument("--json", action="store_true")
    wc.set_defaults(func=cmd_wave)

    wd = wsub.add_parser("dump", help="采样表格（AI 友好）")
    wd.add_argument("signal", nargs="*")
    wd.add_argument("--start", type=int)
    wd.add_argument("--end", type=int)
    wd.add_argument("--step", type=int)
    wd.add_argument("--limit", type=int, default=12)
    wd.add_argument("--json", action="store_true")
    wd.set_defaults(func=cmd_wave)

    # log
    pg = sub.add_parser("log", help="查看仿真日志 / UVM 摘要")
    pg.add_argument("run_dir", nargs="?")
    pg.add_argument("--tail", type=int, default=200, help="显示末尾 N 行（默认 200；0 = 只显示 UVM/错误摘要）")
    pg.add_argument("--all", action="store_true", help="显示全部日志行（忽略 --tail）")
    pg.add_argument("--grep", default="")
    pg.add_argument("--errors", action="store_true")
    pg.add_argument("--json", action="store_true")
    pg.set_defaults(func=cmd_log)

    # src
    psrc = sub.add_parser("src", help="查看源码信号索引 token")
    psrc.add_argument("run_dir", nargs="?")
    psrc.add_argument("--file", help="源文件相对路径；省略则列出文件")
    psrc.add_argument("--json", action="store_true")
    psrc.set_defaults(func=cmd_src)

    return p


def _configure_stdio() -> None:
    """Make Chinese output safe on Windows consoles with legacy code pages."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                enc = (getattr(stream, "encoding", "") or "").lower()
                if enc not in ("utf-8", "utf8"):
                    stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv: Optional[List[str]] = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except SystemExit as e:
        # Helpers raise SystemExit("message") for user errors: turn that into
        # a clean one-line stderr message and exit code 2 (not a traceback and
        # not exit code 1).
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 2
        raise
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
