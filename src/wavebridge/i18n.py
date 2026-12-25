"""v0.16.0: language / i18n support.

UI texts live in ``language/<code>.json`` — plain UTF-8 JSON::

    {"code": "en-US", "name": "English", "nativeName": "English",
     "strings": {"文件": "File", "运行仿真": "Run simulation", ...}}

The keys are the zh-CN source strings; a language file maps each of them to
its translation (missing keys fall back to the original Chinese text, so a
partially translated file still works).

Language files are discovered in:
  * ``$WAVEBRIDGE_LANGUAGE_DIR`` (explicit override)
  * the desktop exe directory (``<exe dir>/language`` when frozen)
  * the workspace / package ``language/`` directory
  * ``~/.wavebridge/languages`` (user-added languages)

Users may drop extra ``xx-YY.json`` files into any of these folders and the
language immediately appears in 设置 → 语言 (no restart).
"""
from __future__ import annotations

import json
import os
import sys
from typing import Dict, List, Optional

PREFS_FILE = "preferences.json"


def _user_dir() -> str:
    return os.path.join(os.path.expanduser("~"), ".wavebridge")


def preferences_file() -> str:
    # v0.24.0: test/demo isolation — point the whole preferences store elsewhere
    # (e.g. WAVEBRIDGE_PREFERENCES_FILE=<tmp>/preferences.json) without touching
    # the user's real ~/.wavebridge/preferences.json.
    override = os.environ.get("WAVEBRIDGE_PREFERENCES_FILE", "").strip()
    if override:
        return override
    return os.path.join(_user_dir(), PREFS_FILE)


def _load_prefs() -> dict:
    try:
        with open(preferences_file(), "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_prefs(data: dict) -> None:
    try:
        parent = os.path.dirname(preferences_file()) or _user_dir()
        os.makedirs(parent, exist_ok=True)
        tmp = preferences_file() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, preferences_file())
    except Exception:
        pass


def _save_prefs(patch: dict) -> dict:
    cur = _load_prefs()
    cur.update(patch or {})
    _write_prefs(cur)
    return cur


def language_dirs() -> List[str]:
    # ordered low → high priority; later directories override earlier ones.
    out: List[str] = []
    try:
        if getattr(sys, "frozen", False):
            out.append(os.path.join(os.path.dirname(sys.executable), "language"))
    except Exception:
        pass
    try:
        from .paths import workspace_root, web_dir

        out.append(os.path.join(workspace_root(), "language"))
        out.append(os.path.join(os.path.dirname(web_dir()), "language"))
    except Exception:
        pass
    try:
        out.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "language"))
    except Exception:
        pass
    out.append(os.path.join(_user_dir(), "languages"))
    env = os.environ.get("WAVEBRIDGE_LANGUAGE_DIR", "").strip()
    if env:
        out.append(env)              # explicit override wins over everything
    seen, uniq = set(), []
    for d in out:
        n = os.path.normcase(os.path.abspath(d))
        if n not in seen:
            seen.add(n)
            uniq.append(d)
    return uniq


def _read_lang_file(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None
        code = str(data.get("code") or os.path.splitext(os.path.basename(path))[0])
        strings = data.get("strings")
        if not isinstance(strings, dict):
            strings = {}
        out = {
            "code": code,
            "name": str(data.get("name") or data.get("nativeName") or code),
            "nativeName": str(data.get("nativeName") or data.get("name") or code),
            "dir": str(data.get("dir") or ""),
            "strings": {str(k): str(v) for k, v in strings.items() if isinstance(k, str)},
            "file": path,
        }
        return out
    except Exception:
        return None


def _scan() -> (List[dict], Dict[str, dict]):
    """All language files (later dirs win) + the best one per language code."""
    found: List[dict] = []
    by_code: Dict[str, dict] = {}
    for d in language_dirs():
        if not os.path.isdir(d):
            continue
        try:
            names = sorted(n for n in os.listdir(d) if n.lower().endswith(".json"))
        except Exception:
            continue
        for n in names:
            data = _read_lang_file(os.path.join(d, n))
            if not data:
                continue
            found.append(data)
            # later directories win: user languages (~/.wavebridge/languages)
            # can override a packaged translation of the same code.
            by_code[data["code"]] = data
    return found, by_code


def list_languages() -> dict:
    """Public list for the 设置 → 语言 menu."""
    try:
        _, by_code = _scan()
    except Exception:
        by_code = {}
    langs = [{
        "code": v["code"], "name": v["name"], "nativeName": v["nativeName"],
        "count": len(v.get("strings", {})), "dir": v.get("dir") or "",
    } for v in sorted(by_code.values(), key=lambda x: x["code"])]
    cur = str(_load_prefs().get("language") or "zh-CN")
    if cur not in by_code:
        cur = "zh-CN" if "zh-CN" in by_code else (langs[0]["code"] if langs else "zh-CN")
    return {"ok": True, "current": cur, "languages": langs,
            "dirs": language_dirs(), "default": "zh-CN"}


def get_language(code: str) -> Optional[dict]:
    try:
        _, by_code = _scan()
    except Exception:
        by_code = {}
    data = by_code.get(code)
    if data is None:
        return None
    return {"ok": True, "code": data["code"], "name": data["name"],
            "strings": data.get("strings", {})}


def current_language() -> dict:
    """The persisted choice (defaults to zh-CN): {code, strings}."""
    cur = str(_load_prefs().get("language") or "zh-CN")
    data = get_language(cur)
    if data is None:
        data = get_language("zh-CN") or {"code": "zh-CN", "name": "简体中文", "strings": {}}
    return data


def select_language(code: str) -> dict:
    code = str(code or "").strip()
    data = get_language(code)
    if data is None:
        return {"ok": False, "error": f"没有这个语言文件：{code}（language 目录下应为 {code}.json）"}
    _save_prefs({"language": data["code"]})
    out = list_languages()
    out["current"] = data["code"]
    return out
