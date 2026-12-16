"""Guide mode moves on only when the user takes the step, follows a control that moved, ends honestly, shows the
words once and never rings a password field or asks for a code by itself. Fake screens, fake buddy, no input."""
from __future__ import annotations

import threading
import time

import pytest

from spacedive.modes import guide
from spacedive.pointer import buddy as buddy_mod
from spacedive.see.watch import Watcher

VIEW = {"x": 0, "y": 0, "w": 1440, "h": 900}


def screen(title="doc", clock="12:01", insert=None, extra=(), fp=None, app="Word", dialog=None):  # noqa: ANN001, ANN201
    ins = {"id": "e1", "kind": "click", "role": "button", "label": "Insert", "value": "",
           "rect": {"x": 300, "y": 10, "w": 60, "h": 22}}
    ins.update(insert or {})
    acts = [ins,
            {"id": "e2", "kind": "click", "role": "button", "label": "Format", "rect": {"x": 380, "y": 10, "w": 60, "h": 22}},
            {"id": "e3", "kind": "click", "role": "button", "label": "View", "rect": {"x": 460, "y": 10, "w": 60, "h": 22}},
            {"id": "c1", "kind": "click", "role": "statictext", "label": "Clock", "value": clock,
             "rect": {"x": 1300, "y": 2, "w": 60, "h": 18}}, *extra]
    s = {"app": app, "title": title, "text": clock, "actions": [a for a in acts if a.get("rect")], "view": VIEW,
         "fingerprint": fp or f"{title}-{clock}-{insert}-{len(extra)}-{dialog}"}
    if dialog:
        s["dialog"] = dialog
    return s


def one_step(goal="how do I add page numbers"):  # noqa: ANN001, ANN202
    def plan(g, scr, shown, where=False):  # noqa: ANN001, ANN202
        if scr["title"] == "done":
            return {"intro": "", "steps": [], "done": True, "where": ""}
        return {"intro": "", "steps": [{"id": "e1", "say": "Click Insert"}], "done": False, "where": ""}

    return plan


class Feed:
    """observe() walks through `screens`, staying on the last."""

    def __init__(self, *screens) -> None:  # noqa: ANN002
        self.screens, self.i = list(screens), 0

    def observe(self):  # noqa: ANN201
        s = self.screens[min(self.i, len(self.screens) - 1)]
        self.i += 1
        return s


def walk(feed, **kw):  # noqa: ANN001, ANN003, ANN201
    rec = {"shown": [], "said": [], "moved": [], "cleared": 0}
    kw.setdefault("plan", one_step())
    g = guide.Guide(kw.pop("goal", "how do I add page numbers"), observe=feed.observe,
                    show=lambda c, w, s: rec["shown"].append((c["label"], w)),
                    say=rec["said"].append, clear=lambda: rec.__setitem__("cleared", rec["cleared"] + 1),
                    move=lambda c, w, s: rec["moved"].append((c["rect"]["x"], c["rect"]["y"])),
                    stopped=lambda: False, sleep=lambda s: None, poll_s=0.01, wait_s=kw.pop("wait_s", 0.3), **kw)
    return g, rec


# ---------------------------------------------------------------- G1 only a real step moves on


def test_a_ticking_clock_never_moves_the_walk_on():
    clocks = [screen(clock=f"12:0{i}") for i in range(10)]
    g, rec = walk(Feed(*clocks))
    assert g.run().startswith("I'll stop here")
    assert rec["shown"] == [("Insert", "Click Insert")]  # shown once, never re-shown or advanced


def test_a_value_change_elsewhere_is_ignored_but_the_controls_own_change_is_a_step():
    progress = screen(extra=({"id": "p1", "kind": "click", "role": "slider", "label": "Zoom", "value": "50",
                              "rect": {"x": 10, "y": 800, "w": 80, "h": 10}},))
    progress2 = screen(extra=({"id": "p1", "kind": "click", "role": "slider", "label": "Zoom", "value": "60",
                               "rect": {"x": 10, "y": 800, "w": 80, "h": 10}},))
    assert guide.judge(progress, progress2, progress["actions"][0])[0] == "same"
    pressed = screen(insert={"selected": "true"})
    assert guide.judge(screen(), pressed, screen()["actions"][0])[0] == "step"
    focused = screen(insert={"focused": True})
    assert guide.judge(screen(), focused, screen()["actions"][0])[0] == "step"


@pytest.mark.parametrize("now", [
    screen(title="Page Number dialog"),                                 # a window
    screen(dialog={"title": "Page Numbers"}),                            # a sheet / dialog
    screen(app="Finder"),                                                # another app
    screen(extra=tuple({"id": f"m{i}", "kind": "click", "role": "menuitem", "label": f"Item {i}",
                        "rect": {"x": 300, "y": 40 + 20 * i, "w": 120, "h": 20}} for i in range(5))),  # a menu
])
def test_menus_dialogs_windows_and_apps_are_steps(now):
    assert guide.judge(screen(), now, screen()["actions"][0])[0] == "step"


def test_the_control_going_away_is_a_step_but_scrolling_it_away_is_not():
    base = screen(extra=tuple({"id": f"r{i}", "kind": "click", "role": "row", "label": f"Row {i}",
                               "rect": {"x": 100, "y": 100 + 30 * i, "w": 300, "h": 28}} for i in range(6)))
    gone_with_rest = {**base, "actions": [a for a in base["actions"] if a["id"] != "e1"]}
    assert guide.judge(base, gone_with_rest, base["actions"][0])[0] == "away"  # scrolled out, the rest still there
    replaced = {**base, "actions": [{"id": "z", "kind": "click", "role": "button", "label": "Done",
                                     "rect": {"x": 1, "y": 1, "w": 9, "h": 9}}]}
    assert guide.judge(base, replaced, base["actions"][0])[0] == "step"


def test_a_click_inside_the_ring_is_the_step_even_if_nothing_else_changed():
    clicked = {"n": 0}

    def pointer():  # noqa: ANN202
        clicked["n"] += 1
        return (320.0, 20.0, clicked["n"] >= 3)  # the button goes down over Insert on the third look

    feed = Feed(screen(), screen(), screen(), screen(), screen(title="done"))
    g, rec = walk(feed, pointer=pointer, wait_s=5)
    assert g.run() == "That's it, you're done."


def test_a_click_outside_the_ring_is_not_the_step():
    g, rec = walk(Feed(screen()), pointer=lambda: (900.0, 600.0, True))
    assert g.run().startswith("I'll stop here")


def test_the_watcher_ignores_value_ticks_and_wakes_on_a_menu():
    w = Watcher()
    state = {"s": screen()}

    def tick():  # noqa: ANN202
        for i in range(3):
            time.sleep(0.03)
            state["s"] = screen(clock=f"12:1{i}")
            w.post("value", "Word")
        time.sleep(0.05)
        state["s"] = screen(title="done")
        w.post("menu", "Word")

    rec = {"shown": []}
    g = guide.Guide("x", observe=lambda: state["s"], plan=one_step(), show=lambda c, wd, s: rec["shown"].append(wd),
                    say=lambda s: None, clear=lambda: None, stopped=lambda: False, watcher=w, wait_s=3)
    threading.Thread(target=tick).start()
    t0 = time.monotonic()
    assert g.run() == "That's it, you're done."
    assert time.monotonic() - t0 < 2.5 and rec["shown"] == ["Click Insert"]


# ---------------------------------------------------------------- G4 the ring follows the control


def test_a_moved_control_gets_its_ring_redrawn_without_advancing():
    moved = screen(insert={"rect": {"x": 300, "y": 210, "w": 60, "h": 22}}, fp="scrolled")
    g, rec = walk(Feed(screen(), moved, moved, moved))
    assert g.run().startswith("I'll stop here")
    assert rec["moved"] == [(300, 210)]  # once, at the new place
    assert len(rec["shown"]) == 1


def test_scrolled_out_of_sight_clears_and_back_in_sight_redraws():
    rows = tuple({"id": f"r{i}", "kind": "click", "role": "row", "label": f"Row {i}",
                  "rect": {"x": 100, "y": 100 + 30 * i, "w": 300, "h": 28}} for i in range(6))
    base = screen(extra=rows)
    away = {**base, "actions": [a for a in base["actions"] if a["id"] != "e1"], "fingerprint": "away"}
    back = {**base, "fingerprint": "back"}
    g, rec = walk(Feed(base, away, away, back, back))
    assert g.run().startswith("I'll stop here")
    assert rec["cleared"] >= 1 and rec["moved"] == [(300, 10)]


# ---------------------------------------------------------------- G2 an honest end


def test_running_out_of_plans_says_it_stopped_not_that_it_is_done(monkeypatch):
    monkeypatch.setattr(guide, "MAX_PLANS", 2)
    screens = [screen(title=f"page {i}") for i in range(10)]
    g, rec = walk(Feed(*screens))
    out = g.run()
    assert out == "I'll stop here. Ask again when you want to go on."
    assert "That's it" not in out


@pytest.mark.usefixtures("german")
def test_german_honest_end(monkeypatch):
    monkeypatch.setattr(guide, "MAX_PLANS", 1)
    g, _ = walk(Feed(*[screen(title=f"p{i}") for i in range(5)]))
    assert g.run().startswith("Ich höre hier auf")


# ---------------------------------------------------------------- G6 the words once; G14 no secrets


class FakeBuddy:
    available = True

    def __init__(self) -> None:
        self.calls: list = []

    def fly_and_wait(self, x, y, label=""):  # noqa: ANN001, ANN201
        self.calls.append(("fly", label))

    def ring(self, rect, secs=4.0, label=""):  # noqa: ANN001, ANN201
        self.calls.append(("ring", label))

    def arrow(self, *a, secs=4.0):  # noqa: ANN002, ANN201
        self.calls.append(("arrow",))

    def caption(self, text, secs=None):  # noqa: ANN001, ANN201
        self.calls.append(("caption", text))

    def clear_marks(self):  # noqa: ANN201
        self.calls.append(("clear",))


def test_the_words_show_once_on_the_ring(monkeypatch):
    fb = FakeBuddy()
    monkeypatch.setattr(buddy_mod, "get", lambda: fb)
    guide.show_on_screen(screen()["actions"][0], "Click Insert", screen())
    assert fb.calls == [("fly", ""), ("ring", "Click Insert"), ("arrow",)]


def test_where_answers_and_controls_on_another_display_keep_the_caption(monkeypatch):
    fb = FakeBuddy()
    monkeypatch.setattr(buddy_mod, "get", lambda: fb)
    guide.show_on_screen(screen()["actions"][0], "Insert is here", screen(), where=True)
    assert ("caption", "Insert is here") in fb.calls
    fb.calls.clear()
    far = {"id": "x", "label": "Export", "rect": {"x": 2000, "y": 300, "w": 60, "h": 22}}
    guide.show_on_screen(far, "Click Export", screen())
    assert ("caption", "Click Export") in fb.calls


def test_a_password_field_gets_no_ring(monkeypatch):
    fb = FakeBuddy()
    monkeypatch.setattr(buddy_mod, "get", lambda: fb)
    pw = {"id": "p", "role": "textfield", "subrole": "SecureTextField", "label": "Password",
          "rect": {"x": 300, "y": 300, "w": 200, "h": 22}}
    guide.show_on_screen(pw, "Type your password", screen())
    assert not any(c[0] == "ring" for c in fb.calls) and ("arrow",) in fb.calls
    fb.calls.clear()
    guide.move_marks(pw, "Type your password", screen())
    assert not any(c[0] == "ring" for c in fb.calls)


def test_moved_marks_redraw_ring_and_arrow_without_flying(monkeypatch):
    fb = FakeBuddy()
    monkeypatch.setattr(buddy_mod, "get", lambda: fb)
    guide.move_marks(screen()["actions"][0], "Click Insert", screen())
    assert fb.calls == [("clear",), ("ring", "Click Insert"), ("arrow",)]


def test_a_step_asking_for_a_code_shows_only_the_controls_name():
    code = {"id": "e9", "kind": "fill", "role": "textfield", "label": "Verification", "rect": {"x": 10, "y": 300, "w": 99, "h": 22}}

    def plan(g, scr, shown, where=False):  # noqa: ANN001, ANN202
        return {"intro": "", "steps": [{"id": "e9", "say": "Type the 6-digit code from your SMS"}], "done": False, "where": ""}

    g, rec = walk(Feed(screen(extra=(code,))), plan=plan, goal="how do I change my profile picture")
    g.run()
    assert rec["shown"] == [("Verification", "Verification")] and "code" not in rec["said"][0]
    g2, rec2 = walk(Feed(screen(extra=(code,))), plan=plan, goal="where do I enter the verification code")
    g2.run()
    assert rec2["shown"][0][1] == "Type the 6-digit code from your SMS"  # the user asked about the code


# ---------------------------------------------------------------- O8 a failed plan says so; O12 a stop is recorded


def test_a_failed_plan_call_says_so_instead_of_not_on_screen():
    def boom(system, user, max_tokens=0):  # noqa: ANN001, ANN202
        raise ConnectionError("offline")

    p = guide.plan_steps("x", screen(), [], chat=boom)
    assert p["error"] == "network" and p["steps"] == []
    g, _ = walk(Feed(screen()), plan=lambda *a, **k: {**p})
    assert g.run() == "I can't reach the model right now. Is the internet on?"

    def bad(system, user, max_tokens=0):  # noqa: ANN001, ANN202
        raise ValueError("not json")

    p2 = guide.plan_steps("x", screen(), [], chat=bad)
    g2, _ = walk(Feed(screen()), plan=lambda *a, **k: {**p2})
    assert g2.run() == "I couldn't show that."


def test_a_stopped_walk_is_remembered_as_stopped():
    guide._HISTORY.clear()
    stop = {"now": False}
    g = guide.Guide("add page numbers", observe=lambda: screen(), plan=one_step(),
                    show=lambda c, w, s: stop.__setitem__("now", True), say=lambda s: None, clear=lambda: None,
                    stopped=lambda: stop["now"], sleep=lambda s: None, poll_s=0.01)
    assert g.run() == "Stopped."
    assert guide._HISTORY[-1] == ("add page numbers", "Click Insert (stopped)")
