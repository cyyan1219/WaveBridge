"""v0.24.0 unit tests: first-run onboarding state machine.

* fresh preferences → onboarding needed
* complete with simulator → preferences + simulators.json saved
* skip → preferences marked done, simulator settings untouched
* unknown language → rejected, not marked done
* reset → needed again
* env WAVEBRIDGE_ONBOARDING=0/1 → suppress / force
* WAVEBRIDGE_PREFERENCES_FILE isolates the store (nothing in the real ~/.wavebridge)

Run:  python -m pytest tests/test_v24_onboarding.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import i18n, onboarding, simulators  # noqa: E402


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    """Isolated preferences + simulators files (never touch the real user store)."""
    prefs = tmp_path / "preferences.json"
    sims = tmp_path / "simulators.json"
    monkeypatch.setenv("WAVEBRIDGE_PREFERENCES_FILE", str(prefs))
    monkeypatch.setenv("WAVEBRIDGE_SIMULATORS_FILE", str(sims))
    monkeypatch.delenv("WAVEBRIDGE_ONBOARDING", raising=False)
    simulators._reset_cache()
    yield {"prefs": prefs, "sims": sims}
    simulators._reset_cache()


def _prefs(p):
    return json.loads(p.read_text(encoding="utf-8"))


def test_fresh_preferences_need_onboarding(iso):
    st = onboarding.onboarding_status()
    assert st["ok"] is True and st["needed"] is True and st["done"] is False
    assert st["language"] in ("zh-CN", "en-US")
    assert [l["code"] for l in st["languages"]]
    sims = st["simulators"]["simulators"]
    assert any(s["id"] == "iverilog" for s in sims)
    assert st["preferences_file"] == str(iso["prefs"])
    assert iso["prefs"].exists() is False          # read-only status does not write


def test_complete_with_simulator_persists_both(iso):
    r = onboarding.complete_onboarding({
        "language": "zh-CN",
        "simulator": {"selected": "iverilog", "paths": {"iverilog": "D:\\tools\\iverilog"}, "args": {"iverilog": "+define+FOO=1"}},
    })
    assert r["ok"] is True and r["needed"] is False and r["done"] is True
    assert r["onboarding_sim"] == "iverilog"
    assert r["saved"] == {"language": "zh-CN", "simulator": "iverilog", "skipped": False}
    p = _prefs(iso["prefs"])
    assert p["onboarding_done"] is True and p["onboarding_version"] == 1
    assert p["onboarding_sim"] == "iverilog" and p["onboarding_language"] == "zh-CN"
    assert p["language"] == "zh-CN"
    s = json.loads(iso["sims"].read_text(encoding="utf-8"))
    assert s["selected"] == "iverilog"
    assert s["paths"]["iverilog"] == "D:\\tools\\iverilog"
    assert s["args"]["iverilog"] == "+define+FOO=1"
    # a second status read no longer needs the wizard (and does not re-probe simulators)
    st = onboarding.onboarding_status()
    assert st["needed"] is False and st["done"] is True
    assert "simulators" not in st


def test_skip_marks_done_without_touching_simulator_settings(iso):
    assert not iso["sims"].exists()
    r = onboarding.complete_onboarding({"language": "zh-CN", "skipped": True})
    assert r["ok"] is True and r["needed"] is False
    assert r["onboarding_sim"] == "skipped"
    assert r["saved"] == {"language": "zh-CN", "simulator": None, "skipped": True}
    assert _prefs(iso["prefs"])["onboarding_done"] is True
    assert iso["sims"].exists() is False          # simulator settings left alone

    # if the user already had simulator settings, skip must not modify them
    iso["sims"].write_text(json.dumps({"selected": "verilator", "paths": {"vcs": "C:\\vcs"}, "args": {}}), encoding="utf-8")
    simulators._reset_cache()
    onboarding.reset_onboarding()
    onboarding.complete_onboarding({"language": "zh-CN", "skipped": True})
    after = json.loads(iso["sims"].read_text(encoding="utf-8"))
    assert after == {"selected": "verilator", "paths": {"vcs": "C:\\vcs"}, "args": {}}


def test_unknown_language_is_rejected_and_not_marked_done(iso):
    r = onboarding.complete_onboarding({"language": "xx-YY", "skipped": True})
    assert r["ok"] is False and "xx-YY" in r["error"]
    assert onboarding.onboarding_needed() is True
    assert iso["prefs"].exists() is False


def test_language_step_persists_before_completion(iso):
    r = i18n.select_language("en-US")
    assert r["ok"] is True and r["current"] == "en-US"
    assert _prefs(iso["prefs"])["language"] == "en-US"
    assert onboarding.onboarding_needed() is True          # choosing a language alone does not finish
    r2 = onboarding.complete_onboarding({"language": "en-US", "skipped": True})
    assert r2["ok"] is True and r2["language"] == "en-US"
    assert onboarding.onboarding_needed() is False


def test_reset_shows_wizard_again_and_keeps_other_prefs(iso):
    onboarding.complete_onboarding({"language": "zh-CN", "simulator": {"selected": "iverilog", "paths": {}, "args": {}}})
    i18n._save_prefs({"theme": "violet"})
    r = onboarding.reset_onboarding()
    assert r["ok"] is True and r["needed"] is True and r["done"] is False
    p = _prefs(iso["prefs"])
    for k in ("onboarding_done", "onboarding_version", "onboarding_at", "onboarding_sim", "onboarding_language"):
        assert k not in p
    assert p.get("language") == "zh-CN" and p.get("theme") == "violet"
    # the simulator choice made during onboarding is kept
    assert json.loads(iso["sims"].read_text(encoding="utf-8"))["selected"] == "iverilog"


def test_env_switch_suppresses_or_forces_wizard(iso, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_ONBOARDING", "0")
    st = onboarding.onboarding_status()
    assert st["needed"] is False and st["suppressed"] is True
    assert "simulators" not in st                        # no work when suppressed
    assert onboarding.onboarding_needed() is False

    onboarding.complete_onboarding({"language": "zh-CN", "skipped": True})
    monkeypatch.setenv("WAVEBRIDGE_ONBOARDING", "1")
    st2 = onboarding.onboarding_status()
    assert st2["needed"] is True and st2["forced"] is True and st2["done"] is True
    assert "simulators" in st2

    monkeypatch.setenv("WAVEBRIDGE_ONBOARDING", "off")
    assert onboarding.onboarding_status()["needed"] is False
    monkeypatch.delenv("WAVEBRIDGE_ONBOARDING", raising=False)
    assert onboarding.onboarding_status()["needed"] is False   # done → not needed


def test_preferences_file_env_isolates_store(tmp_path, monkeypatch):
    real = i18n.preferences_file()
    target = tmp_path / "sub" / "prefs.json"
    monkeypatch.setenv("WAVEBRIDGE_PREFERENCES_FILE", str(target))
    assert i18n.preferences_file() == str(target)
    i18n.select_language("zh-CN")
    assert target.is_file()
    got = json.loads(target.read_text(encoding="utf-8"))
    assert got["language"] == "zh-CN"
    monkeypatch.delenv("WAVEBRIDGE_PREFERENCES_FILE")
    assert i18n.preferences_file() == real


def test_language_files_have_onboarding_strings_in_both_languages():
    zh = i18n.get_language("zh-CN")["strings"]
    en = i18n.get_language("en-US")["strings"]
    for key in ("选择界面语言", "选择默认仿真器", "跳过", "完成并进入", "上一步", "下一步", "首次设置", "重新扫描"):
        assert key in zh and key in en, key
    assert en["选择界面语言"] == "Choose your interface language"
    assert en["跳过"] == "Skip"
    assert en["完成并进入"] == "Finish and enter"
    assert en["下一步"] == "Next"
    assert en["上一步"] == "Back"
    # every zh key still has an English translation
    missing = [k for k in zh if k not in en]
    assert missing == [], missing
