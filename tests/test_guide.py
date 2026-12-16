"""Guide mode (spacedive/modes/guide.py) and the pointer fixes it stands on. No real screen: fake screens, a fake buddy,
a watcher fed by hand; the Swift geometry is compiled on its own and run."""
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from spacedive.modes import explain, guide
from spacedive.pointer import buddy as buddy_mod
from spacedive.see.watch import Watcher

ROOT = Path(__file__).resolve().parents[1]


def scr(name, *controls, fp=None):
    acts = [{"id": cid, "kind": "click", "label": label, "role": "button", "rect": {"x": x, "y": y, "w": 60, "h": 22}}
            for cid, label, x, y in controls]
    return {"app": "Pages", "title": name, "actions": acts, "fingerprint": fp or name, "view": {"x": 0, "y": 0, "w": 1440, "h": 900}}


DOC = scr("doc", ("e1", "Insert", 300, 10), ("e2", "Format", 380, 10))
MENU = scr("menu", ("e1", "Insert", 300, 10), ("e7", "Page Number", 310, 120))
DONE = scr("done", ("e1", "Insert", 300, 10))


class Recorder:
    def __init__(self):
        self.shown, self.said, self.cleared = [], [], 0

    def show(self, control, words, screen):
        self.shown.append((control["label"], words))

    def say(self, line):
        self.said.append(line)

    def clear(self):
        self.cleared += 1


def planner(script):
    """Plans by screen title: {title: plan}. Records what it was asked."""
    asked = []

    def plan(goal, screen, shown, where=False):
        asked.append(screen["title"])
        p = script[screen["title"]]
        return {"intro": "", "where": "", "done": False, "steps": [], **p}

    plan.asked = asked
    return plan


# ---------------------------------------------------------------- trigger wording and settings


@pytest.mark.parametrize("said", [
    "how do I add a page number in Word?", "show me how to add a page number", "teach me to use pivot tables",
    "walk me through exporting a PDF", "zeig mir, wie ich eine Seitenzahl einfüge", "wie mache ich eine Tabelle?",
    "where is the export button", "show me where the settings are", "wo ist der Drucken-Knopf", "zeig mir wo die Einstellungen sind",
    "hey Spacedive, how can I change the font?",
])
def test_wording_asks_to_be_shown(said, monkeypatch):
    monkeypatch.delenv("SPACEDIVE_GUIDE", raising=False)
    assert guide.wants(said)


@pytest.mark.parametrize("said", ["add a page number", "open Safari", "write an email to Anna", "what is on my screen",
                                  "show me the suggestions", "play 2048"])
def test_plain_tasks_are_done_not_taught(said, monkeypatch):
    monkeypatch.delenv("SPACEDIVE_GUIDE", raising=False)
    assert not guide.wants(said)


def test_settings_off_and_always(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_GUIDE", "off")
    assert not guide.wants("how do I add a page number")
    monkeypatch.setenv("SPACEDIVE_GUIDE", "always")
    assert guide.always() and guide.wants("show me how")
    monkeypatch.setenv("SPACEDIVE_GUIDE", "weird")
    assert guide.setting() == "ask"
    from spacedive import settings

    assert settings.FIELDS["guide"].env == "SPACEDIVE_GUIDE"
    assert '"guide"' in (ROOT / "apps/mac/buddy/Settings.swift").read_text()


def test_where_questions_are_told_apart():
    assert guide.is_where("where is the export button") and guide.is_where("wo ist Drucken")
    assert not guide.is_where("how do I export")


# ---------------------------------------------------------------- the walk: show, wait for the user's click, next step


class User:
    """The screen stays put until a step is shown; then the user clicks it and the next screen is up."""

    def __init__(self, *screens):
        self.screens, self.i = list(screens), 0
        self.rec = Recorder()

    def observe(self):
        return self.screens[self.i]

    def show(self, control, words, screen):
        self.rec.show(control, words, screen)
        self.i = min(self.i + 1, len(self.screens) - 1)


def test_walks_step_by_step_waiting_for_each_click():
    u = User(DOC, MENU, DONE)
    rec = u.rec
    plan = planner({"doc": {"intro": "Two steps.", "steps": [{"id": "e1", "say": "Click Insert"}, {"id": "e7", "say": "Choose Page Number"}]},
                    "done": {"done": True}})
    g = guide.Guide("add a page number", observe=u.observe, plan=plan, show=u.show, say=rec.say,
                    clear=rec.clear, stopped=lambda: False, sleep=lambda s: None, poll_s=0.01)
    reply = g.run()
    assert rec.shown == [("Insert", "Click Insert"), ("Page Number", "Choose Page Number")]
    assert rec.said == ["Two steps. Click Insert", "Choose Page Number"]  # the intro never cuts off step 1
    assert plan.asked == ["doc", "done"]  # the second step came from the first plan: no new call on the menu screen
    assert reply == "That's it, you're done."
    assert rec.cleared >= 2


def test_a_click_elsewhere_plans_the_new_screen_again():
    other = scr("prefs", ("p1", "General", 100, 100))
    u = User(DOC, other, DONE)
    rec = u.rec
    plan = planner({"doc": {"steps": [{"id": "e1", "say": "Click Insert"}, {"id": "e7", "say": "Choose Page Number"}]},
                    "prefs": {"steps": [{"id": "p1", "say": "Click General"}]}, "done": {"done": True}})
    g = guide.Guide("x", observe=u.observe, plan=plan, show=u.show, say=rec.say, clear=rec.clear,
                    stopped=lambda: False, sleep=lambda s: None, poll_s=0.01)
    g.run()
    assert plan.asked == ["doc", "prefs", "done"]
    assert [s[0] for s in rec.shown] == ["Insert", "General"]


def test_never_acts():
    """Guide gets nothing to act with; a desktop whose act would raise is never touched."""
    class Desk:
        def observe(self, screenshot=False):
            return DONE

        def act(self, *a, **k):
            raise AssertionError("Guide must never act")

    d = Desk()
    g = guide.Guide("x", observe=d.observe, plan=planner({"done": {"done": True}}), show=Recorder().show,
                    say=lambda s: None, clear=lambda: None, stopped=lambda: False)
    assert g.run() == "That's already the case."
    src = (ROOT / "spacedive/modes/guide.py").read_text()
    assert ".act(" not in src and "click_at" not in src and "type_unicode" not in src


def test_nothing_fitting_says_where_to_look():
    g = guide.Guide("x", observe=lambda: DOC, plan=planner({"doc": {"steps": [], "where": "It's in the View menu."}}),
                    show=Recorder().show, say=lambda s: None, clear=lambda: None, stopped=lambda: False)
    assert g.run() == "It's in the View menu."


def test_no_click_within_the_wait_ends_politely_and_clears():
    rec = Recorder()
    g = guide.Guide("x", observe=lambda: DOC, plan=planner({"doc": {"steps": [{"id": "e1", "say": "Click Insert"}]}}),
                    show=rec.show, say=rec.say, clear=rec.clear, stopped=lambda: False, sleep=lambda s: None,
                    wait_s=0.05, poll_s=0.01)
    assert g.run().startswith("I'll stop here")
    assert rec.cleared >= 1


def test_stop_ends_the_walk():
    stop = {"now": False}
    rec = Recorder()

    def show(control, words, screen):
        rec.show(control, words, screen)
        stop["now"] = True  # × on the bar while the first step is up

    g = guide.Guide("x", observe=lambda: DOC, plan=planner({"doc": {"steps": [{"id": "e1", "say": "Click Insert"}]}}),
                    show=show, say=rec.say, clear=rec.clear, stopped=lambda: stop["now"], sleep=lambda s: None, poll_s=0.01)
    assert g.run() == "Stopped."


def test_where_shows_one_ring_and_does_not_wait():
    rec = Recorder()
    slept = []
    g = guide.Guide("where is Format", observe=lambda: DOC, plan=planner({"doc": {"steps": [{"id": "e2", "say": "Format is here"}]}}),
                    show=rec.show, say=rec.say, clear=rec.clear, stopped=lambda: False, sleep=slept.append, where=True)
    assert g.run() == "Format is here"
    assert rec.shown == [("Format", "Format is here")] and rec.said == []  # the reply is spoken once, by the caller
    assert slept == [guide.WHERE_HOLD_S]


def test_the_watcher_wakes_the_walk_at_once_on_the_users_click():
    w = Watcher()
    state = {"screen": DOC}
    rec = Recorder()
    plan = planner({"doc": {"steps": [{"id": "e1", "say": "Click Insert"}, {"id": "e7", "say": "Choose Page Number"}]},
                    "done": {"done": True}})

    def show(control, words, screen):
        rec.show(control, words, screen)

        def user_clicks():  # the user clicks; the menu opens (AX: menu opened)
            time.sleep(0.05)
            state["screen"] = MENU if words == "Click Insert" else DONE
            w.post("menu", "Pages")

        threading.Thread(target=user_clicks).start()

    g = guide.Guide("x", observe=lambda: state["screen"], plan=plan, show=show, say=rec.say, clear=rec.clear,
                    stopped=lambda: False, watcher=w, wait_s=5)
    t0 = time.monotonic()
    assert g.run() == "That's it, you're done."
    assert time.monotonic() - t0 < 2.0  # woke on the events, not on the 5 s wait
    assert [s[0] for s in rec.shown] == ["Insert", "Page Number"]


def test_a_hover_that_changes_nothing_keeps_waiting():
    w = Watcher()
    rec = Recorder()
    g = guide.Guide("x", observe=lambda: DOC, plan=planner({"doc": {"steps": [{"id": "e1", "say": "Click Insert"}]}}),
                    show=rec.show, say=rec.say, clear=rec.clear, stopped=lambda: False, watcher=w, wait_s=0.4)
    threading.Timer(0.05, lambda: w.post("focus", "Pages")).start()
    assert g.run().startswith("I'll stop here")


def test_plan_steps_drops_ids_not_on_screen_and_sends_the_controls():
    seen = {}

    def chat(system, user, max_tokens=0):
        seen["user"] = user
        return {"intro": "Ok.", "steps": [{"id": "e1", "say": "Click Insert"}, {"id": "zz", "say": "ghost"}, {"id": "e2", "say": "x"}]}

    p = guide.plan_steps("add a page number", DOC, [], chat=chat)
    assert [s["id"] for s in p["steps"]] == ["e1"]
    assert "e1 | button | Insert" in seen["user"]["controls"] and seen["user"]["kind"] == "how"


def test_follow_up_questions_see_the_earlier_answer():
    guide._HISTORY.clear()
    g = guide.Guide("add a page number", observe=lambda: DONE, plan=planner({"done": {"done": True}}),
                    show=Recorder().show, say=lambda s: None, clear=lambda: None, stopped=lambda: False)
    g.run()
    seen = {}
    guide.plan_steps("and then?", DOC, [], chat=lambda s, u, max_tokens=0: seen.update(u=u) or {})
    assert seen["u"]["earlier"][0]["asked"] == "add a page number"


@pytest.mark.parametrize("rect,side", [
    ({"x": 10, "y": 400, "w": 60, "h": 22}, "right"),    # at the left edge: the arrow comes from the right
    ({"x": 1370, "y": 400, "w": 60, "h": 22}, "left"),   # at the right edge
    ({"x": 700, "y": 4, "w": 60, "h": 22}, "below"),     # in a toolbar at the top
])
def test_arrow_starts_on_screen_from_the_side_with_room(rect, side):
    view = {"x": 0, "y": 0, "w": 1440, "h": 900}
    sx, sy, ex, ey = guide.arrow_for(rect, view)
    assert 0 <= sx <= 1440 and 0 <= sy <= 900
    if side == "right":
        assert ex > rect["x"] + rect["w"] and sx > ex
    elif side == "left":
        assert ex < rect["x"] and sx < ex
    else:
        assert ey > rect["y"] + rect["h"] and sy > ey


# ---------------------------------------------------------------- what the real buddy gets


class FakeBuddy:
    available = True

    def __init__(self):
        self.calls = []

    def fly_and_wait(self, x, y, label=""):
        self.calls.append(("fly", round(x), round(y)))
        return {"status": "landed"}

    def ring(self, rect, secs=4.0, label=""):
        self.calls.append(("ring", label))
        return True

    def arrow(self, *a, secs=4.0):
        self.calls.append(("arrow",))
        return True

    def caption(self, text, secs=None):
        self.calls.append(("caption", text))
        return True

    def clear_marks(self):
        self.calls.append(("clear",))
        return True


def test_show_on_screen_lands_first_then_rings_with_words(monkeypatch):
    fb = FakeBuddy()
    monkeypatch.setattr(buddy_mod, "get", lambda: fb)
    guide.show_on_screen(DOC["actions"][0], "Click Insert", DOC)
    assert [c[0] for c in fb.calls] == ["fly", "ring", "arrow"]  # the words once, on the ring: no caption
    assert fb.calls[0] == ("fly", 330, 21) and fb.calls[1] == ("ring", "Click Insert")


def test_router_sends_how_do_i_to_guide(monkeypatch):
    from spacedive import router

    got = {}
    monkeypatch.delenv("SPACEDIVE_GUIDE", raising=False)
    monkeypatch.setattr(guide, "handle", lambda u: got.setdefault("u", u) and "shown")
    assert router.handle("how do I add a page number in Pages?") == "shown"
    assert got["u"].startswith("how do I")


# ---------------------------------------------------------------- pointer fixes (root causes of "pointing does not work")


def test_buddy_ring_sends_its_label():
    """Root cause: the walkthrough called ring(..., label=...) and Buddy.ring had no label → TypeError → "I couldn't
    show that." for every guided step."""
    b = buddy_mod.Buddy(exe=Path("/nonexistent"))
    sent = []
    b.send = lambda **m: sent.append(m) or True
    b.ring({"x": 1, "y": 2, "w": 3, "h": 4}, secs=9, label="Click Insert")
    assert sent == [{"cmd": "ring", "x": 1, "y": 2, "w": 3, "h": 4, "secs": 9, "label": "Click Insert"}]


def test_explain_walk_rings_after_the_buddy_has_landed():
    """Root cause: the ring and the next step started while the buddy was still flying (point did not wait)."""
    order = []
    els = [{"id": "b1", "label": "Reply", "rect": {"x": 0, "y": 0, "w": 10, "h": 10}}]
    explain.walk([{"id": "b1", "say": "Here"}], els, point=lambda x, y, label: order.append("landed"),
                 mark=lambda r, s, label="": order.append(("ring", label)), sleep=lambda s: None)
    assert order == ["landed", ("ring", "Here")]


def test_stale_buddy_binary_is_found(tmp_path):
    """Root cause: the buddy binary is built once and never rebuilt by `spacedive` (only by the old `autodo`
    script): on this Mac bin/spacedive-buddy dated from 4 Dec while its sources changed on 15 Dec, so it had no landing ack."""
    src = tmp_path / "buddy"
    src.mkdir()
    exe = tmp_path / "spacedive-buddy"
    exe.write_text("bin")
    old = time.time() - 100
    (src / "Marks.swift").write_text("x")
    import os

    os.utime(exe, (old, old))
    assert buddy_mod.stale_sources(exe, src) == ["Marks.swift"]
    os.utime(exe, None)
    assert buddy_mod.stale_sources(exe, src) == []
    assert buddy_mod.stale_sources(tmp_path / "missing", src) == []


def test_doctor_reports_an_out_of_date_buddy(tmp_path):
    import os

    from spacedive import doctor

    (tmp_path / "bin").mkdir()
    exe = tmp_path / "bin" / "spacedive-buddy"
    exe.write_text("bin")
    exe.chmod(0o755)
    (tmp_path / "apps/mac/buddy").mkdir(parents=True)
    (tmp_path / "apps/mac/buddy/main.swift").write_text("x")
    os.utime(exe, (time.time() - 100,) * 2)
    c = doctor.buddy_check(tmp_path, has_swiftc=True)
    assert c.status == "optional" and "out of date" in c.detail and "build-buddy.sh" in c.fix
    os.utime(exe, None)
    assert doctor.buddy_check(tmp_path, has_swiftc=True).status == "ok"


def test_spacedive_launcher_rebuilds_a_stale_buddy():
    s = (ROOT / "apps/mac/scripts/spacedive").read_text()
    assert "ensure_buddy" in s and "-newer" in s and "build-buddy.sh" in s
    start = s.split("start() {", 1)[1].split("}", 1)[0]
    assert "ensure_buddy" in start


def test_old_buddy_without_hello_is_reported_once(monkeypatch, capsys):
    b = buddy_mod.Buddy(exe=Path("/nonexistent"))
    b._warn_old()
    b._warn_old()
    assert capsys.readouterr().out.count("old build") == 1


def test_swift_hide_clears_marks_and_welcome_does_not_swallow_the_first_point():
    main = (ROOT / "apps/mac/buddy/main.swift").read_text()
    hide = main.split('case "hide":', 1)[1].split("case ", 1)[0]
    assert "clearMarks()" in hide  # nothing stays drawn once the task is over
    ov = (ROOT / "apps/mac/buddy/OverlayWindow.swift").read_text()
    # The companion (Companion.swift) has no typed-out welcome any more, so nothing can swallow the first point.
    assert "fullWelcomeMessage" not in ov and "welcome" not in ov.lower()
    marks = (ROOT / "apps/mac/buddy/Marks.swift").read_text()
    assert "didChangeScreenParametersNotification" in marks  # windows follow display changes
    assert "NSRect(origin: .zero, size: screen.frame.size)" in marks
    assert "RingLabel" in marks


DRIVER = r"""
import CoreGraphics
import Foundation
// Primary 1440x900 at the origin; a second display 1920x1080 to the right, its top 180 pt above the primary's.
let primary = CGRect(x: 0, y: 0, width: 1440, height: 900)
let right = CGRect(x: 1440, y: 0, width: 1920, height: 1080)
let above = CGRect(x: 0, y: 900, width: 1440, height: 900)
let frames = [primary, right]
func p(_ c: CGPoint) -> [Double] { [Double(c.x), Double(c.y)] }
let out: [String: Any] = [
  "appkit": p(appKitPoint(topLeft: CGPoint(x: 100, y: 50), primaryHeight: 900)),
  "local_primary": p(localPoint(CGPoint(x: 100, y: 50), screenFrame: primary, primaryHeight: 900)),
  "local_right": p(localPoint(CGPoint(x: 1500, y: -100), screenFrame: right, primaryHeight: 900)),
  "local_above": p(localPoint(CGPoint(x: 10, y: -850), screenFrame: above, primaryHeight: 900)),
  "index_right": displayIndex(topLeft: CGPoint(x: 1500, y: -100), frames: frames, primaryHeight: 900),
  "index_primary": displayIndex(topLeft: CGPoint(x: 700, y: 400), frames: frames, primaryHeight: 900),
  "index_gap": displayIndex(topLeft: CGPoint(x: 3370, y: 10), frames: frames, primaryHeight: 900),
  "touches_right": rectTouches(CGRect(x: 1500, y: -100, width: 40, height: 20), screenFrame: right, primaryHeight: 900),
  "touches_primary": rectTouches(CGRect(x: 1500, y: -100, width: 40, height: 20), screenFrame: primary, primaryHeight: 900),
]
print(String(data: try! JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
"""


@pytest.mark.skipif(shutil.which("swiftc") is None, reason="needs swiftc")
def test_swift_geometry_maps_points_on_every_display(tmp_path):
    """Top-left global points (AX) land at the right spot on each display, also one above or right of the primary,
    and a point off an edge picks the nearest display (it used to fall back to the primary)."""
    (tmp_path / "main.swift").write_text(DRIVER)
    exe = tmp_path / "geo"
    r = subprocess.run(["swiftc", "-o", str(exe), str(ROOT / "apps/mac/buddy/Geometry.swift"), str(tmp_path / "main.swift")],
                       capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stderr[-800:]
    got = json.loads(subprocess.run([str(exe)], capture_output=True, text=True, timeout=30).stdout)
    assert got["appkit"] == [100, 850]
    assert got["local_primary"] == [100, 50]
    assert got["local_right"] == [60, 80]      # right display's top is at y = -180 in top-left space
    assert got["local_above"] == [10, 50]      # display above: its top is at y = -900
    assert got["index_right"] == 1 and got["index_primary"] == 0 and got["index_gap"] == 1
    assert got["touches_right"] is True and got["touches_primary"] is False
