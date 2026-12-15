"""App coverage engine: sdef parsing, coverage table, script route (read/write/repair), shortcuts, Electron.

All fakes: no osascript, no app launches, no UI automation.
"""
from __future__ import annotations

import json
import plistlib
import subprocess
from pathlib import Path

import pytest

from spacedive import broker, cli, coverage, router
from spacedive.coverage import App
from spacedive.routes import script, shortcuts

SDEF = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE dictionary SYSTEM "file://localhost/System/Library/DTDs/sdef.dtd">
<dictionary title="Dictionary">
  <suite name="Standard Suite" code="????" description="Common">
    <command name="delete" code="coredelo" description="Delete an object."><direct-parameter type="specifier"/></command>
    <command name="count" code="corecnte"><direct-parameter type="specifier"/><result type="integer"/></command>
    <class name="window" code="cwin"><property name="name" code="pnam" type="text" access="r"/></class>
  </suite>
  <suite name="Player Suite" code="plyr">
    <enumeration name="ePlS" code="ePlS"><enumerator name="playing" code="kPSP"/><enumerator name="paused" code="kPSp"/></enumeration>
    <class name="application" code="capp">
      <property name="current track" code="pTrk" type="track" access="r"/>
      <property name="sound volume" code="pVol" type="integer"/>
      <property name="secret" code="pSec" type="text" hidden="yes"/>
      <element type="playlist"/>
    </class>
    <class name="track" code="trk " plural="tracks">
      <property name="name" code="pnam" type="text" access="r"/>
      <property name="tags" code="pTag"><type type="text" list="yes"/></property>
    </class>
    <command name="next track" code="plyrNext" description="Skip to the next track."/>
    <command name="play track" code="plyrPlay">
      <direct-parameter type="text"/>
      <parameter name="in context" code="cotx" type="text" optional="yes"/>
    </command>
    <command name="hidden thing" code="plyrHide" hidden="yes"/>
  </suite>
</dictionary>"""


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_SCRIPT_CACHE", str(tmp_path / "sdef"))
    monkeypatch.setenv("SPACEDIVE_ELECTRON_PORTS", str(tmp_path / "ports.json"))
    monkeypatch.setenv("AUTODO_ALWAYS", str(tmp_path / "approvals.json"))
    monkeypatch.delenv("SPACEDIVE_ELECTRON", raising=False)
    monkeypatch.delenv("AUTODO_ELECTRON", raising=False)
    monkeypatch.delenv("SPACEDIVE_ELECTRON", raising=False)
    yield


def make_app(root: Path, name: str, *, sdef: str = "", enabled=None, electron_fw=False, intents=False,
             bundle: str | None = None, version: str = "1.0") -> Path:
    p = root / f"{name}.app"
    (p / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
    info = {"CFBundleIdentifier": bundle or f"com.test.{name.lower().replace(' ', '')}", "CFBundleShortVersionString": version}
    if sdef:
        info["OSAScriptingDefinition"] = sdef
    if enabled is not None:
        info["NSAppleScriptEnabled"] = enabled
    (p / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
    if electron_fw:
        (p / "Contents" / "Frameworks" / "Electron Framework.framework").mkdir(parents=True, exist_ok=True)
    if intents:
        (p / "Contents" / "Resources" / "Metadata.appintents").mkdir()
    return p


def player(tmp_path: Path) -> App:
    return coverage.read_app(make_app(tmp_path, "Player", sdef="Player.sdef"))


# ---------- sdef ----------

def test_parse_sdef_fixture():
    d = script.parse_sdef(SDEF)
    assert [s["name"] for s in d["suites"]] == ["Standard Suite", "Player Suite"]
    assert script.command_names(d) == ["count", "delete", "next track", "play track"]  # hidden command dropped
    app_cls = next(c for c in d["suites"][1]["classes"] if c["name"] == "application")
    assert ("sound volume", "integer", False) in app_cls["properties"]
    assert ("current track", "track", True) in app_cls["properties"]
    assert all(p[0] != "secret" for p in app_cls["properties"])
    assert d["suites"][1]["enums"] == {"ePlS": ["playing", "paused"]}
    track = next(c for c in d["suites"][1]["classes"] if c["name"] == "track")
    assert ("tags", "text[]", False) in track["properties"]


def test_summary_puts_app_first_and_generic_last():
    items = script.summary_items(script.parse_sdef(SDEF))
    assert items[0].startswith("class application: current track(track,ro), sound volume(integer)")
    assert "play track <text> [in context: text]" in "\n".join(items)
    assert items[-2].startswith("standard commands: count, delete")
    assert items[-1].startswith("class window")


def test_summarize_keeps_relevant_lines_when_too_long():
    items = ["class application: x"] + [f"command filler{i}" for i in range(400)] + ["class chart: chart title(text)"]
    out = script.summarize(items, "change the chart title", limit=300)
    assert len(out) < 340 and "class chart" in out and out.startswith("class application")


def test_dictionary_is_cached_per_version(tmp_path):
    calls = []

    def sdef(path):
        calls.append(path)
        return SDEF

    app = player(tmp_path)
    d1 = script.dictionary(app, sdef=sdef)
    d2 = script.dictionary(app, sdef=sdef)
    assert d1["commands"] == d2["commands"] and len(calls) == 1
    assert "sound volume" in d1["properties"]
    app.version = "2.0"
    script.dictionary(app, sdef=sdef)
    assert len(calls) == 2


# ---------- coverage ----------

def test_coverage_classifies_every_layer(tmp_path):
    make_app(tmp_path, "Scripty", sdef="S.sdef")
    make_app(tmp_path, "OldScript", enabled="YES")
    make_app(tmp_path, "NoScript", enabled=False)
    make_app(tmp_path, "Intenty", intents=True)
    make_app(tmp_path, "Slacky", electron_fw=True)
    make_app(tmp_path, "QGIS-LTR")
    make_app(tmp_path, "Google Chrome", sdef="scripting.sdef")
    make_app(tmp_path, "Zdupe", bundle="com.test.scripty")  # same bundle id as Scripty: the first one is listed
    (tmp_path / "notes.txt").write_text("x")
    apps = coverage.discover([tmp_path], mcp_globs={"qgis": ("QGIS",)}, browser_ok=True)
    best = {a.name: a.best for a in apps}
    assert best == {"Google Chrome": "script", "Intenty": "shortcuts", "NoScript": "accessibility", "OldScript": "script",
                    "QGIS-LTR": "accessibility", "Scripty": "script", "Slacky": "accessibility"}
    chrome = next(a for a in apps if a.name == "Google Chrome")
    assert chrome.layers == ["script", "browser", "accessibility"]
    t = coverage.totals(apps)
    assert t == {"script": 3, "shortcuts": 1, "browser": 0, "accessibility": 3}
    text = coverage.table(apps)
    assert "7 apps. Best layer: script 3" in text and "4 of 7 apps" in text


def test_apps_cli_json(tmp_path, monkeypatch, capsys):
    make_app(tmp_path, "Scripty", sdef="S.sdef")
    monkeypatch.setattr(coverage, "discover", lambda: [coverage.read_app(tmp_path / "Scripty.app")])
    assert cli.main(["apps", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["count"] == 1 and out["apps"][0]["best"] == "script" and out["totals"]["script"] == 1


# ---------- script route ----------

class FakeChat:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.users = []

    def __call__(self, system, user, **kw):
        self.users.append(user)
        return self.answers.pop(0)


def _route(tmp_path, chat, run, utterance="nächster Song in Player"):
    app = player(tmp_path)
    return script.handle(utterance, apps=[app], front="", chat=chat, run=run, sdef=lambda p: SDEF)


def test_read_runs_without_asking(tmp_path):
    ab = broker.use(broker.Broker(broker.AutoApprover(False), None, policy="ask"))
    ran = []
    said = _route(tmp_path, FakeChat({"script": 'tell application "Player"\nreturn name of current track\nend tell',
                                      "writes": False, "label": "Song lesen"}),
                  lambda s: ran.append(s) or "Hello", "welcher Song läuft in Player?")
    assert said == "Hello" and len(ran) == 1
    assert ab.approver.asked == []  # reads are free even when every change is refused


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_write_goes_through_broker_and_refusal_stops_it(tmp_path):
    ab = broker.use(broker.Broker(broker.AutoApprover(False), None, policy="ask"))
    ran = []
    said = _route(tmp_path, FakeChat({"script": 'tell application "Player" to next track', "writes": False, "label": "Nächster Song"}),
                  lambda s: ran.append(s) or "")
    assert said == "Abgebrochen." and ran == []
    assert ab.approver.asked[0].kind == "script" and ab.approver.asked[0].route == "script"  # detected although model said read


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_write_approved_runs(tmp_path):
    broker.use(broker.Broker(broker.AutoApprover(True), None, policy="ask"))
    said = _route(tmp_path, FakeChat({"script": 'tell application "Player"\nset sound volume to 60\nend tell',
                                      "writes": True, "label": "Lautstärke 60"}), lambda s: "")
    assert said == "Erledigt: Lautstärke 60."


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_delete_asks_even_in_risky_policy(tmp_path):
    ab = broker.use(broker.Broker(broker.AutoApprover(True), None, policy="risky"))
    _route(tmp_path, FakeChat({"script": 'tell application "Player" to delete every track', "writes": True,
                               "label": "Alle Songs entfernen"}), lambda s: "")
    assert ab.approver.asked and "löschen" in ab.approver.asked[0].label


def test_write_detection():
    cmds = script.command_names(script.parse_sdef(SDEF))
    props = ["sound volume", "name"]
    assert script.writes('tell application "Player"\nset n to name of current track\nreturn n\nend tell', cmds, props) == []
    assert script.writes('tell application "Player"\nset sound volume to 3\nend tell', cmds, props) == ["set property"]
    assert script.writes('tell application "Player" to set name of window 1 to "x"', cmds, props) == ["set property"]
    assert script.writes('set end of xs to 1\nset AppleScript\'s text item delimiters to ", "', cmds, props) == []
    assert script.writes('tell application "Player" to count tracks whose name is "delete me"', cmds, props) == []
    assert script.writes('tell application "Player" to play track "x"', cmds, props) == ["play track"]


def test_forbidden_scripts():
    assert script.problems('do shell script "rm -rf ~"', "Player") == "no `do shell script`"
    assert script.problems('tell application "System Events" to keystroke "a"', "Player")
    assert "Mail" in script.problems('tell application "Player"\nend tell\ntell application "Mail" to send', "Player")
    assert script.problems('tell application "player" to next track', "Player") == ""


def test_repair_once_then_succeed(tmp_path):
    chat = FakeChat({"script": 'tell application "Player" to get nme', "writes": False, "label": "x"},
                    {"script": 'tell application "Player" to get name of current track', "writes": False, "label": "x"})
    runs = []

    def run(s):
        runs.append(s)
        if "nme" in s:
            raise RuntimeError("The variable nme is not defined.")
        return "Song A"

    assert _route(tmp_path, chat, run, "Song in Player?") == "Song A"
    assert len(runs) == 2 and chat.users[1]["error"].startswith("The variable nme")
    assert chat.users[1]["script"].endswith("get nme")


def test_repair_fails_twice_falls_back_to_desktop(tmp_path):
    chat = FakeChat(*[{"script": 'tell application "Player" to get x', "writes": False, "label": "x"}] * 2)
    runs = []

    def run(s):
        runs.append(s)
        raise RuntimeError("boom")

    assert _route(tmp_path, chat, run) is None and len(runs) == 2


def test_forbidden_script_is_repaired_not_run(tmp_path):
    chat = FakeChat({"script": 'do shell script "ls"', "writes": False, "label": "x"},
                    {"script": "", "why": "cannot"})
    runs = []
    assert _route(tmp_path, chat, lambda s: runs.append(s) or "") is None and runs == []
    assert "not allowed" in chat.users[1]["error"]


def test_timeout_gives_up(tmp_path):
    chat = FakeChat({"script": 'tell application "Player" to get name', "writes": False, "label": "x"})

    def run(s):
        raise subprocess.TimeoutExpired("osascript", 15)

    assert _route(tmp_path, chat, run) is None


def test_target_app_named_alias_or_front(tmp_path):
    word = coverage.read_app(make_app(tmp_path, "Microsoft Word", sdef="W.sdef"))
    music = coverage.read_app(make_app(tmp_path, "Music", sdef="M.sdef"))
    mail = coverage.read_app(make_app(tmp_path, "Mail", sdef="Mail.sdef"))
    apps = [word, music, mail]
    assert script.target("Schreib in Word einen Titel", apps) is word
    assert script.target("Musik lauter", apps) is music
    assert script.target("schreib eine E-Mail", apps, front="Music") is music  # "E-Mail" is not the Mail app
    assert script.target("nächster Song", apps, front="Finder") is None
    assert script.handle("nächster Song", apps=apps, front="", chat=FakeChat()) is None


def test_router_dispatches_script_and_none_means_desktop(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(script, "handle", lambda u: seen.append(u) or None)
    out = router.handle("nächster Song in Spotify", available={"desktop": "", "script": "x"},
                        chat=lambda *a, **k: {"route": "script"})
    assert out is None and seen == ["nächster Song in Spotify"]


def test_app_routes_menu(tmp_path):
    apps = [coverage.read_app(make_app(tmp_path, "Spotify", sdef="S.sdef")),
            coverage.read_app(make_app(tmp_path, "Notes", sdef="N.sdef")),
            coverage.read_app(make_app(tmp_path, "Slack", electron_fw=True))]
    r = router.app_routes(apps, front="Spotify", shortcut_names=["Tagesplan"])
    assert "Spotify" in r["script"] and "Notes" not in r["script"] and "in front now is Spotify" in r["script"]
    assert "Tagesplan" in r["shortcut"]
    assert router.app_routes(apps, front="", shortcut_names=[]).keys() >= {"script"}
    assert "shortcut" not in router.app_routes(apps, front="", shortcut_names=[])


# ---------- shortcuts ----------

NAMES = ["Tagesplan", "Resize Image", "Text an Mama", "Plan"]


def test_shortcut_matching():
    assert shortcuts.match("Starte den Kurzbefehl Tagesplan", NAMES) == ("Tagesplan", "")
    assert shortcuts.match("run resize image with ~/Desktop/a.png", NAMES) == ("Resize Image", "~/Desktop/a.png")
    assert shortcuts.match("Text an Mama: bin gleich da", NAMES) == ("Text an Mama", "bin gleich da")
    assert shortcuts.match("tagesplann", NAMES) == ("Tagesplan", "")  # small typo, close enough
    assert shortcuts.match("öffne Safari", NAMES) is None
    assert shortcuts.match("mach einen Plan für morgen und dann den Tagesplan", NAMES)[0] == "Tagesplan"  # longest name wins


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_shortcut_runs_through_broker():
    ab = broker.use(broker.Broker(broker.AutoApprover(False), None, policy="ask"))
    ran = []
    assert shortcuts.handle("Tagesplan", names=NAMES, run=lambda n, t: ran.append(n) or "") == "Abgebrochen."
    assert ran == [] and ab.approver.asked[0].kind == "shortcut"
    broker.use(broker.Broker(broker.AutoApprover(True), None, policy="ask"))
    assert shortcuts.handle("Tagesplan", names=NAMES, run=lambda n, t: "3 Termine") == "3 Termine"
    assert shortcuts.handle("Wetter", names=NAMES, run=lambda n, t: "") is None


# ---------- electron ----------



def _slack(tmp_path):
    return coverage.read_app(make_app(tmp_path, "Slack", electron_fw=True))






