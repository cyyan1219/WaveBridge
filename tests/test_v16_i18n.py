"""v0.16 unit tests: language files, language selection, custom-language discovery.

Run:  python -m pytest tests/test_v16_i18n.py -q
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

from wavebridge import i18n  # noqa: E402


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """Isolated ~/.wavebridge (prefs) + language dirs."""
    home = tmp_path / "home"
    (home / ".wavebridge").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    langdir = tmp_path / "langs"
    langdir.mkdir()
    monkeypatch.setenv("WAVEBRIDGE_LANGUAGE_DIR", str(langdir))
    # i18n computes the user dir from os.path.expanduser("~") at call time
    monkeypatch.setattr(i18n, "_user_dir", lambda: str(home / ".wavebridge"))
    yield {"home": home, "langdir": langdir}
    # restore zh default for later tests


def test_builtin_languages_present():
    d = i18n.list_languages()
    codes = [l["code"] for l in d["languages"]]
    assert "zh-CN" in codes and "en-US" in codes
    for c in ("zh-CN", "en-US"):
        data = i18n.get_language(c)
        assert data["ok"] and data["strings"]
    en = i18n.get_language("en-US")["strings"]
    for key, val in (("文件", "File"), ("仿真", "Simulate"), ("设置", "Settings"),
                     ("运行仿真", "Run simulation"), ("仿真器…", "Simulators…")):
        assert en[key] == val
    # every zh key exists in en (complete translation), no accidental empty values
    zh = i18n.get_language("zh-CN")["strings"]
    assert all(isinstance(v, str) and v for v in zh.values())
    missing = [k for k in zh if k not in en]
    assert missing == [], missing


def test_language_dirs_include_repo_and_user(monkeypatch):
    dirs = i18n.language_dirs()
    assert any(d.endswith("language") for d in dirs)   # do not assume the checkout folder name
    assert any(d.endswith("languages") for d in dirs)


def test_current_language_default_is_zh(sandbox):
    cur = i18n.current_language()
    assert cur["code"] == "zh-CN"
    assert i18n.list_languages()["current"] == "zh-CN"


def test_select_language_persists_and_rejects_unknown(sandbox):
    r = i18n.select_language("en-US")
    assert r["ok"] and r["current"] == "en-US"
    prefs = json.loads(Path(i18n.preferences_file()).read_text(encoding="utf-8"))
    assert prefs["language"] == "en-US"
    assert i18n.current_language()["code"] == "en-US"
    assert i18n.get_language("en-US")["strings"]["文件"] == "File"
    bad = i18n.select_language("xx-YY")
    assert bad["ok"] is False and "xx-YY" in bad["error"]
    assert i18n.current_language()["code"] == "en-US"


def test_custom_language_file_is_discovered(sandbox):
    langdir = sandbox["langdir"]
    (langdir / "fr-FR.json").write_text(json.dumps({
        "code": "fr-FR", "name": "Français", "nativeName": "Français",
        "strings": {"文件": "Fichier", "仿真": "Simulation", "设置": "Paramètres"},
    }, ensure_ascii=False), encoding="utf-8")
    d = i18n.list_languages()
    langs = {l["code"]: l for l in d["languages"]}
    assert "fr-FR" in langs
    assert langs["fr-FR"]["nativeName"] == "Français"
    assert langs["fr-FR"]["count"] == 3
    # partial translation: missing keys simply aren't there → frontend falls back to zh
    got = i18n.get_language("fr-FR")
    assert got["strings"]["文件"] == "Fichier" and "波形" not in got["strings"]
    # selectable
    assert i18n.select_language("fr-FR")["current"] == "fr-FR"


def test_generated_language_file_with_minimal_fields(sandbox):
    """A user file only needs strings; code defaults to the filename."""
    p = sandbox["langdir"] / "de-DE.json"
    p.write_text(json.dumps({"strings": {"文件": "Datei"}}, ensure_ascii=False), encoding="utf-8")
    got = i18n.get_language("de-DE")
    assert got is not None and got["strings"]["文件"] == "Datei"
    assert got["name"] == "de-DE"


def test_broken_language_file_is_ignored(sandbox):
    (sandbox["langdir"] / "bad.json").write_text("{not json", encoding="utf-8")
    (sandbox["langdir"] / "weird.json").write_text(json.dumps({"strings": ["a"]}), encoding="utf-8")
    d = i18n.list_languages()
    codes = [l["code"] for l in d["languages"]]
    assert "bad" not in codes and "weird" in codes    # strings not a dict → empty strings


def test_user_language_overrides_packaged_one(sandbox):
    (sandbox["langdir"] / "en-US.json").write_text(json.dumps({
        "code": "en-US", "name": "English", "strings": {"文件": "FILE-OVERRIDE"},
    }, ensure_ascii=False), encoding="utf-8")
    got = i18n.get_language("en-US")
    assert got["strings"]["文件"] == "FILE-OVERRIDE"


def test_web_files_and_docs_exist():
    web = ROOT / "web"
    assert (web / "src" / "i18n.js").is_file()
    app = (web / "app.js").read_text(encoding="utf-8")
    assert "initI18n" in app and "translateMenus" in app and "languageList" in app
    assert "label: '语言'" in app
    assert (ROOT / "language" / "zh-CN.json").is_file()
    assert (ROOT / "language" / "en-US.json").is_file()
    assert (ROOT / "language" / "README.md").is_file()
    bundled = ROOT / "src" / "wavebridge" / "web_assets" / "src" / "i18n.js"
    assert bundled.is_file(), "run tools/sync_web_assets.py"
    # a package copy for wheels
    assert (ROOT / "src" / "wavebridge" / "language" / "en-US.json").is_file()
