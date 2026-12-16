"""Apps open by the names they carry in other languages, and a translation never takes another app's own name
(spacedive/act/app_names.py). Fake bundles in a temp folder: metadata only, nothing is started."""
from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from spacedive.act import app_names
from spacedive.act.app_names import Index, pick, read_bundle, same_app


def make_app(root: Path, file: str, *, name: str | None = None, bid: str | None = None,
             loctable: dict | None = None, strings: dict[str, str] | None = None, text_strings: dict | None = None) -> Path:
    app = root / f"{file}.app"
    res = app / "Contents" / "Resources"
    res.mkdir(parents=True)
    info = {"CFBundleIdentifier": bid or f"test.{file.lower().replace(' ', '')}", "CFBundlePackageType": "APPL"}
    if name:
        info["CFBundleName"] = name
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
    if loctable:
        (res / "InfoPlist.loctable").write_bytes(plistlib.dumps(loctable, fmt=plistlib.FMT_BINARY))
    for lang, value in (strings or {}).items():
        (res / f"{lang}.lproj").mkdir()
        (res / f"{lang}.lproj" / "InfoPlist.strings").write_bytes(plistlib.dumps({"CFBundleDisplayName": value}))
    for lang, value in (text_strings or {}).items():
        (res / f"{lang}.lproj").mkdir()
        (res / f"{lang}.lproj" / "InfoPlist.strings").write_text(f'/* name */\n"CFBundleName" = "{value}";\n',
                                                                encoding="utf-16")
    return app


@pytest.fixture
def apps(tmp_path):
    make_app(tmp_path, "Calculator", name="Calculator", bid="com.apple.calculator",
             loctable={"de": {"CFBundleName": "Rechner", "CFBundleDisplayName": "Rechner"},
                       "fr": {"CFBundleDisplayName": "Calculatrice"}})
    make_app(tmp_path, "System Settings", loctable={"de": {"CFBundleName": "System­einstellungen"}})
    make_app(tmp_path, "Preview", strings={"fr": "Aperçu", "de": "Vorschau"})
    make_app(tmp_path, "Calendar", text_strings={"de": "Kalender"})
    return Index([tmp_path])


@pytest.mark.parametrize("said,app", [
    ("Rechner", "Calculator"), ("rechner", "Calculator"), ("Calculatrice", "Calculator"), ("Calculator", "Calculator"),
    ("com.apple.calculator", "Calculator"), ("Systemeinstellungen", "System Settings"), ("Aperçu", "Preview"),
    ("Apercu", "Preview"), ("Vorschau", "Preview"), ("Kalender", "Calendar"),
])
def test_localized_names(apps, said, app):
    assert apps.resolve(said) == app


def test_unknown_and_paths_are_no_answer(apps):
    assert apps.resolve("Taschenrechner") is None  # not a name the app carries
    assert apps.resolve("/Applications/Calculator") is None
    assert apps.resolve("") is None


def test_a_translation_never_takes_another_apps_own_name(tmp_path, apps):
    make_app(tmp_path, "Rechner Pro", name="Rechner")  # a real app that calls itself Rechner
    fresh = Index([tmp_path])
    assert fresh.resolve("Rechner") == "Rechner Pro"
    assert fresh.resolve("Calculatrice") == "Calculator"  # the other translations still work


def test_two_apps_with_the_same_translation_is_no_answer(tmp_path, apps):
    make_app(tmp_path, "Other Calc", loctable={"de": {"CFBundleName": "Rechner"}})
    assert Index([tmp_path]).resolve("Rechner") is None


def test_same_app_matches_the_name_in_front(apps):
    assert same_app("Rechner", "Calculator", apps)
    assert same_app("Calculator", "calculator", apps)
    assert not same_app("Vorschau", "Calculator", apps)


def test_read_bundle_keeps_own_and_translated_apart(tmp_path):
    a = read_bundle(make_app(tmp_path, "Notes", name="Notes", loctable={"de": {"CFBundleName": "Notizen"}}))
    assert {"Notes", "test.notes"} <= a.own and a.translated == {"Notizen"}


def test_open_app_and_instant_use_it(monkeypatch, apps):
    from spacedive.act import actions
    from spacedive.fast import instant

    monkeypatch.setattr(app_names, "_INDEX", apps)
    ran = []
    monkeypatch.setattr(actions.subprocess, "Popen", lambda argv, **k: ran.append(argv))
    actions.open_app("Rechner")
    assert ran == [["open", "-a", "Calculator"]]
    monkeypatch.setattr(actions, "installed_apps", lambda: ["Calculator", "Preview"])
    monkeypatch.setattr(instant, "_installed_apps", lambda: ["Calculator", "Preview"])
    assert instant._app_name("Rechner", instant._installed_apps) == "Calculator"
    assert instant._app_name("Rechner", lambda: ["Calculator"]) is None  # test lists stay exact


def test_pick_tiers_directly():
    from spacedive.act.app_names import App

    a = App(Path("/x/Calculator.app"), own={"Calculator"}, translated={"Rechner"})
    b = App(Path("/x/Rechner.app"), own={"Rechner"})
    assert pick("Rechner", [a, b]) is b
    assert pick("RECHNER", [a]) is a
