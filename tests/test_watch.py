"""Screen watch (spacedive/see/watch.py): AX notifications + a periodic check, so the agent reacts to changes as they happen.

No real screen and no AX calls: probes, sources and desktops are fakes; events are posted by hand or from a thread.
"""
import asyncio
import threading
import time
from unittest.mock import Mock

import pytest

from spacedive.act import agent as loop
from spacedive.see import watch
from spacedive.see.desktop import Desktop, fingerprint
from spacedive.see.watch import Event, Probe, Watcher
from tests.test_agent import decision, runner, screen  # noqa: F401  (fixture reuse)


class FakeSource:
    def __init__(self):
        self.followed = []

    def follow(self, pid, app=""):
        self.followed.append((pid, app))

    def close(self):
        pass


def probes(*seq):
    it = iter(seq)
    return lambda: next(it)


# ---------------------------------------------------------------- the periodic check


def test_periodic_check_reports_app_switch_dialog_and_close():
    src = FakeSource()
    w = Watcher(probe=probes(
        Probe(1, "Safari", "Start", 1),
        Probe(1, "Safari", "Start", 1),                      # nothing changed
        Probe(1, "Safari", "Start", 2, dialog="Save as"),   # a save dialog came up
        Probe(1, "Safari", "Start", 1),                      # it closed
        Probe(2, "Mail", "Inbox", 1),                        # another app in front
    ), source=src)
    assert w.check() == [] and src.followed == [(1, "Safari")]
    assert w.check() == []
    kinds = [e.kind for e in w.check()]
    assert kinds == ["dialog", "window"]
    assert [e.kind for e in w.check()] == ["closed", "window"]
    (ev,) = w.check()
    assert ev.kind == "app" and ev.app == "Mail" and src.followed[-1] == (2, "Mail")


def test_probe_error_or_nothing_in_front_posts_nothing():
    def boom():
        raise RuntimeError("app quit mid-read")

    assert Watcher(probe=boom).check() == []
    assert Watcher(probe=lambda: None).check() == []


def test_major_kinds_and_descriptions():
    w = Watcher()
    t0 = w.clock()
    w.post("value", "Notes", "42")
    w.post("layout", "Notes")
    assert w.major_since(t0) is None  # a counter ticking is not a new screen
    w.post("dialog", "Pages", "Save changes?")
    ev = w.major_since(t0)
    assert ev.kind == "dialog" and ev.describe() == "a dialog opened: Save changes?"
    assert Event("app", 0, "Mail").describe() == "switched to Mail"
    assert Event("loaded", 0).describe() == "the page finished loading"
    assert watch.NOTES["AXSheetCreated"] == "dialog" and watch.NOTES["AXLoadComplete"] == "loaded"
    assert watch.NOTES["AXFocusedWindowChanged"] == "window" and watch.NOTES["AXMenuOpened"] == "menu"


# ---------------------------------------------------------------- waiting


def test_wait_change_wakes_as_soon_as_a_change_arrives():
    w = Watcher()
    after = w.clock()
    threading.Timer(0.05, lambda: w.post("loaded", "Safari")).start()
    t0 = time.monotonic()
    ev = w.wait_change(after, timeout=3.0)
    assert ev is not None and ev.kind == "loaded"
    assert time.monotonic() - t0 < 0.5  # not the 3 s timeout


def test_wait_change_times_out_and_honours_stop_and_kinds():
    w = Watcher()
    t0 = time.monotonic()
    assert w.wait_change(w.clock(), timeout=0.15) is None
    assert 0.1 < time.monotonic() - t0 < 1.0
    w.post("value", "Clock", "12:01")
    assert w.wait_change(0, timeout=0.05, kinds=watch.MAJOR) is None  # only MAJOR asked
    assert w.wait_change(w.clock(), timeout=5, stopped=lambda: True) is None


def test_settle_without_changes_returns_after_the_short_first_wait():
    w = Watcher()
    waited = w.settle(w.clock(), first=0.05, quiet=0.1, cap=2)
    assert waited < 0.2


def test_settle_waits_for_a_burst_to_end_not_for_the_cap():
    w = Watcher()
    after = w.clock()

    def burst():
        for _ in range(4):  # a menu animating, a page painting
            w.post("layout", "Safari")
            time.sleep(0.04)
        w.post("loaded", "Safari")

    threading.Thread(target=burst).start()
    waited = w.settle(after, first=0.1, quiet=0.1, cap=2.0)
    assert 0.15 < waited < 0.8


def test_ticking_values_do_not_keep_settle_waiting():
    w = Watcher()
    after = w.clock()
    stop = threading.Event()

    def tick():
        while not stop.is_set():
            w.post("value", "Music", "0:01")
            time.sleep(0.02)

    threading.Thread(target=tick, daemon=True).start()
    try:
        assert w.settle(after, first=0.05, quiet=0.1, cap=2.0) < 0.3
    finally:
        stop.set()


def test_background_loop_runs_the_check():
    seen = []
    w = Watcher(probe=lambda: seen.append(1) or Probe(1, "Notes"), period=0.02).start()
    time.sleep(0.15)
    w.stop()
    assert len(seen) >= 3


def test_off_switch(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_WATCH", "off")
    assert watch.get() is None and watch.mode() == "off"
    monkeypatch.setenv("SPACEDIVE_WATCH", "on")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert watch.mode() == "ax"
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("SPACEDIVE_LIVE", "1")
    assert watch.mode() == "live"


# ---------------------------------------------------------------- the agent re-decides on a changed screen


def _watched(runner, w):  # noqa: F811
    p = {**screen(), "observed_t": w.clock()}
    p["fingerprint"] = fingerprint(p)
    runner.state.update(screen=p, decision=None, status="ready")
    runner.desktop.observe.return_value = p
    runner.desktop.changed_since = lambda page: w.major_since(page.get("observed_t") or 0)
    return p


def test_dialog_while_deciding_makes_a_fresh_decision_on_the_new_screen(runner, monkeypatch):  # noqa: F811
    w = Watcher()
    p = _watched(runner, w)
    calls = []
    dialog = {**screen(), "title": "Save changes?", "observed_t": None}
    dialog["fingerprint"] = fingerprint(dialog)

    def fake_choose(view, goal, history, text_model=None):
        calls.append(view.get("title"))
        if len(calls) == 1:
            w.post("dialog", "Notes", "Save changes?")  # pops up while the model is thinking
            return decision("e3", "CLICK")
        return decision("e1", "TYPE_TEXT")

    def observe(**_):
        dialog["observed_t"] = w.clock()
        return dialog

    monkeypatch.setattr(loop, "choose", fake_choose)
    runner.desktop.observe.side_effect = observe
    runner.command("predict")
    assert calls == ["Notes", "Save changes?"]
    assert runner.state["screen"]["title"] == "Save changes?"
    assert runner.state["decision"]["choice"] == "e1"
    assert any("a dialog opened: Save changes?" in f for f in runner.feedback)
    assert p is not runner.state["screen"]


def test_quiet_screen_decides_once(runner, monkeypatch):  # noqa: F811
    w = Watcher()
    _watched(runner, w)
    calls = []
    monkeypatch.setattr(loop, "choose", lambda *a, **k: calls.append(1) or decision("e3", "CLICK"))
    runner.command("predict")
    assert calls == [1]


def test_a_screen_that_keeps_changing_redecides_at_most_twice(runner, monkeypatch):  # noqa: F811
    w = Watcher()
    _watched(runner, w)
    calls = []

    def fake_choose(*a, **k):
        calls.append(1)
        w.post("window", "Notes", f"w{len(calls)}")
        return decision("e3", "CLICK")

    def observe(**_):
        p = {**screen(), "observed_t": w.clock()}
        p["fingerprint"] = fingerprint(p)
        return p

    monkeypatch.setattr(loop, "choose", fake_choose)
    runner.desktop.observe.side_effect = observe
    runner.command("predict")
    assert len(calls) == 1 + loop.WATCH_REDECIDE


def test_mock_desktops_without_a_watcher_change_nothing(runner):  # noqa: F811
    runner.desktop.changed_since = Mock(return_value=Mock())  # not an Event
    assert runner._screen_news(runner.state["screen"]) is None


# ---------------------------------------------------------------- the desktop uses it after input and for waits


def _desk(w):
    d = Desktop.__new__(Desktop)
    d.watcher = w
    d.after_input = None
    d.input_t = 0.0
    return d


def test_settle_after_input_returns_when_the_page_has_loaded():
    w = Watcher()
    d = _desk(w)
    d.after_input = {"kind": "click"}
    d._input_sent()
    assert w.own_until > w.clock()
    threading.Timer(0.05, lambda: w.post("loaded", "Safari")).start()
    t0 = time.monotonic()
    d._settle()
    took = time.monotonic() - t0
    assert 0.1 < took < 0.6  # waited for the load + quiet, far below the 2 s cap


def test_wait_action_wakes_on_a_change():
    w = Watcher()
    d = _desk(w)
    threading.Timer(0.05, lambda: w.post("dialog", "Safari", "Allow notifications?")).start()
    t0 = time.monotonic()
    d.act({"id": "wait", "kind": "wait", "label": "Wait"}, {}, force=True)
    assert time.monotonic() - t0 < 0.5


def test_changed_since_reads_the_observation_time():
    w = Watcher()
    d = _desk(w)
    page = {"observed_t": w.clock()}
    assert d.changed_since(page) is None
    w.post("menu", "Finder")
    assert d.changed_since(page).kind == "menu"
    assert d.changed_since({}) is None
    assert _desk(None).changed_since(page) is None


# ---------------------------------------------------------------- live mode grabs a frame at once


def test_live_session_grabs_a_frame_right_after_a_dialog():
    from spacedive.live.session import LiveSession

    w = Watcher()
    s = LiveSession.__new__(LiveSession)
    s.watcher, s.watch_frames, s.on_event = w, 0, Mock()

    async def go():
        s._stop, s._frame_now = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(s._watch())
        await asyncio.sleep(0.05)
        w.post("dialog", "Safari", "Leave page?")
        await asyncio.wait_for(s._frame_now.wait(), 1.0)
        s._stop.set()
        task.cancel()

    asyncio.run(go())
    assert s.watch_frames == 1
    s.on_event.assert_called_with({"type": "screen_change", "message": "a dialog opened: Leave page?"})


def test_ax_observer_attaches_with_a_pyobjc_callback():
    """Regression: a plain Python function made AXObserverCreate raise "not a PyObjC closure", so no AX event ever
    arrived and only the periodic check ran. Attaches to this test process: read-only, no prompt, no screen."""
    pytest.importorskip("ApplicationServices")
    import os

    src = watch.AXSource(lambda *a: None)
    try:
        src.follow(os.getpid(), "pytest")
        deadline = time.monotonic() + 2
        while not (src.created or src.error) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "closure" not in src.error
        assert src.created, src.error
    finally:
        src.close()
