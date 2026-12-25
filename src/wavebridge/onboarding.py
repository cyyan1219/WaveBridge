"""v0.24.0: first-run onboarding — language + simulator setup.

The first time the workbench UI starts for a user, a two-step wizard asks for

  1. the interface language (zh-CN / en-US / any custom ``language/*.json``);
  2. the default simulator (compiler) used by 「运行仿真」 — with a **skip**
     button, so the simulator step can be left for later.

Only when the wizard is finished *or* skipped is ``onboarding_done`` written to
``~/.wavebridge/preferences.json`` (shared by the desktop exe and every viewer
port).  The wizard then never appears again on that machine; both choices can
still be changed later in 设置 → 语言 / 设置 → 仿真器….

API (see server.py):
    GET  /api/onboarding            → onboarding_status()
    POST /api/onboarding/complete   → complete_onboarding({language?, simulator?, skipped?})
    POST /api/onboarding/reset      → reset_onboarding()  (show the wizard again)

Environment:
    WAVEBRIDGE_ONBOARDING=0|off|skip|false|never     never show (automation / e2e)
    WAVEBRIDGE_ONBOARDING=1|force|on|always|true     always show (demo)
    WAVEBRIDGE_PREFERENCES_FILE=<path>               isolate the preferences store (tests)
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

PREFS_KEY = "onboarding_done"
_ONBOARDING_KEYS = ("onboarding_done", "onboarding_version", "onboarding_at",
                    "onboarding_language", "onboarding_sim")
_FORCE = {"1", "force", "on", "always", "true", "yes"}
_SUPPRESS = {"0", "off", "skip", "false", "never", "no"}


def _env_mode() -> str:
    return (os.environ.get("WAVEBRIDGE_ONBOARDING") or "").strip().lower()


def is_forced() -> bool:
    return _env_mode() in _FORCE


def is_suppressed() -> bool:
    return _env_mode() in _SUPPRESS


def onboarding_needed() -> bool:
    """True when the first-run wizard should be shown on this page load."""
    from . import i18n

    if is_suppressed():
        return False
    if is_forced():
        return True
    return not bool(i18n._load_prefs().get(PREFS_KEY))


def onboarding_status(include_details: bool = True) -> Dict[str, Any]:
    """Status payload for GET /api/onboarding.

    Simulator probing / the language scan are only included when the wizard is
    actually needed, so a normal (already onboarded) boot pays nothing extra.
    """
    from . import i18n

    prefs = i18n._load_prefs()
    forced, suppressed = is_forced(), is_suppressed()
    done = bool(prefs.get(PREFS_KEY))
    if suppressed:
        needed = False
    elif forced:
        needed = True
    else:
        needed = not done
    out: Dict[str, Any] = {
        "ok": True,
        "needed": needed,
        "done": done,
        "forced": forced,
        "suppressed": suppressed,
        # always cheap: the current language choice (validated list only when needed)
        "language": str(prefs.get("language") or "zh-CN"),
        "completed_at": str(prefs.get("onboarding_at") or ""),
        "onboarding_sim": str(prefs.get("onboarding_sim") or ""),
    }
    if needed and include_details:
        from . import simulators

        langs = i18n.list_languages()
        out["language"] = langs.get("current", out["language"])
        out["languages"] = langs.get("languages", [])
        out["simulators"] = simulators.describe_all()
        out["preferences_file"] = i18n.preferences_file()
    return out


def complete_onboarding(payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Finish or skip the wizard.

    payload:
      language : language code to persist (optional; already saved by the
                 language step through /api/language/select)
      simulator: {selected, paths, args} saved to simulators.json (optional)
      skipped  : True → do **not** touch the simulator settings (the 「跳过」 button)
    """
    from . import i18n, simulators

    payload = payload if isinstance(payload, dict) else {}
    lang = str(payload.get("language") or "").strip()
    if lang:
        r = i18n.select_language(lang)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or f"未知语言: {lang}"}

    skipped = bool(payload.get("skipped"))
    sim = payload.get("simulator") if isinstance(payload.get("simulator"), dict) else None
    saved_sim: Optional[str] = None
    if skipped:
        sim_value = "skipped"
    elif sim is not None:
        patch: Dict[str, Any] = {}
        if "selected" in sim:
            patch["selected"] = sim.get("selected")
        if isinstance(sim.get("paths"), dict):
            patch["paths"] = sim["paths"]
        if isinstance(sim.get("args"), dict):
            patch["args"] = sim["args"]
        saved = simulators.save_settings(patch)
        saved_sim = str(saved.get("selected") or "auto")
        sim_value = saved_sim
    else:
        sim_value = "auto"

    prefs = i18n._load_prefs()
    prefs.update({
        "onboarding_done": True,
        "onboarding_version": 1,
        "onboarding_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "onboarding_sim": sim_value,
    })
    if lang:
        prefs["onboarding_language"] = lang
    i18n._write_prefs(prefs)

    out = onboarding_status(include_details=True)
    out["ok"] = True
    out["saved"] = {"language": lang or None, "simulator": saved_sim, "skipped": skipped}
    return out


def reset_onboarding() -> Dict[str, Any]:
    """Forget the completion flag so the wizard shows again on next load."""
    from . import i18n

    prefs = i18n._load_prefs()
    for k in _ONBOARDING_KEYS:
        prefs.pop(k, None)
    i18n._write_prefs(prefs)
    out = onboarding_status(include_details=True)
    out["ok"] = True
    out["reset"] = True
    return out
