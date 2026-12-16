"""Our own clicks are not caught by our own floating panels: around each mouse button at the screen pointer, the buddy
is told {"cmd":"input","on":true} (pill and notch bar let clicks through) and then "off". Best-effort: never raises,
never starts a buddy, nothing for keys or for clicks sent to one app."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from spacedive.act import synth
from spacedive.pointer import buddy

ROOT = Path(__file__).resolve().parents[1]

# A stand-in for bin/spacedive-buddy that writes every command it gets to a log file.
FAKE = """#!{py}
import json, sys
print(json.dumps({{"event": "hello", "caps": ["input"]}}), flush=True)
with open({log!r}, "a") as f:
    for line in sys.stdin:
        f.write(line)
        f.flush()
"""


class FakeQ:
    """Just enough Quartz for synth.post: events are dicts, posts are recorded in order with the buddy log."""
    kCGHIDEventTap = 0

    def __init__(self, order: list):
        self.order = order

    def CGEventGetType(self, ev):
        return ev["type"]

    def CGEventSetIntegerValueField(self, ev, field, value):
        ev[field] = value

    def CGEventGetIntegerValueField(self, ev, field):
        return ev.get("code", 0)

    def CGEventGetLocation(self, ev):
        return SimpleNamespace(x=10.0, y=20.0)

    def CGEventPost(self, tap, ev):
        self.order.append(("post", ev["type"]))

    def CGEventPostToPid(self, pid, ev):
        self.order.append(("post_pid", ev["type"]))


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    synth.reset()
    monkeypatch.setattr(synth, "stop_requested", lambda: False)
    yield
    synth.reset()


def _recording(monkeypatch, order: list):
    def tell(on):
        order.append(("input", on))
        return True
    monkeypatch.setattr(synth, "_tell_buddy", tell)
    monkeypatch.setattr(synth, "INPUT_SETTLE_S", 0.0)


def test_click_is_wrapped_in_input_on_then_off(monkeypatch):
    order: list = []
    _recording(monkeypatch, order)
    Q = FakeQ(order)
    synth.post({"type": synth.LEFT_DOWN}, Q=Q)
    synth.post({"type": synth.LEFT_UP}, Q=Q)
    assert order == [("input", True), ("post", synth.LEFT_DOWN), ("post", synth.LEFT_UP), ("input", False)]


def test_right_click_too_but_not_keys_moves_or_one_app_clicks(monkeypatch):
    order: list = []
    _recording(monkeypatch, order)
    Q = FakeQ(order)
    synth.post({"type": synth.RIGHT_DOWN}, Q=Q)
    synth.post({"type": synth.RIGHT_UP}, Q=Q)
    assert order[0] == ("input", True) and order[-1] == ("input", False)
    order.clear()
    synth.post({"type": synth.KEY_DOWN, "code": 0}, Q=Q)
    synth.post({"type": synth.KEY_UP, "code": 0}, Q=Q)
    synth.post({"type": 5}, Q=Q)  # mouse moved
    synth.post({"type": synth.LEFT_DOWN}, pid=123, Q=Q)  # background click: never under our panels
    synth.post({"type": synth.LEFT_UP}, pid=123, Q=Q)
    assert ("input", True) not in order and ("input", False) not in order


def test_a_failing_buddy_never_stops_the_click(monkeypatch):
    order: list = []

    def boom(on):
        raise RuntimeError("buddy gone")
    monkeypatch.setattr(synth, "_tell_buddy", boom)
    Q = FakeQ(order)
    synth.post({"type": synth.LEFT_DOWN}, Q=Q)
    synth.post({"type": synth.LEFT_UP}, Q=Q)
    assert order == [("post", synth.LEFT_DOWN), ("post", synth.LEFT_UP)]


def test_off_is_sent_even_when_the_up_post_fails(monkeypatch):
    order: list = []
    _recording(monkeypatch, order)
    Q = FakeQ(order)
    synth.post({"type": synth.LEFT_DOWN}, Q=Q)

    def fail(tap, ev):
        raise OSError("post failed")
    Q.CGEventPost = fail
    with pytest.raises(OSError):
        synth.post({"type": synth.LEFT_UP}, Q=Q)
    assert order[-1] == ("input", False)


def test_no_buddy_running_means_nothing_sent_and_none_started(monkeypatch):
    monkeypatch.setattr(buddy, "_BUDDY", None)
    assert buddy.synthetic_input(True) is False
    b = buddy.Buddy(Path("/nonexistent/spacedive-buddy"))
    monkeypatch.setattr(buddy, "_BUDDY", b)
    assert buddy.synthetic_input(True) is False
    assert b.proc is None  # never started one just for this


def test_running_buddy_gets_input_on_then_off(tmp_path, monkeypatch):
    monkeypatch.delenv("SPACEDIVE_BUDDY_OFF", raising=False)
    log = tmp_path / "commands.jsonl"
    exe = tmp_path / "fake-buddy"
    exe.write_text(FAKE.format(py=sys.executable, log=str(log)))
    exe.chmod(0o755)
    b = buddy.Buddy(exe)
    try:
        b.send(cmd="noop")  # the buddy runs already
        assert b._hello.wait(5)
        monkeypatch.setattr(buddy, "_BUDDY", b)
        order: list = []
        Q = FakeQ(order)
        synth.post({"type": synth.LEFT_DOWN}, Q=Q)
        synth.post({"type": synth.LEFT_UP}, Q=Q)
        want = [{"cmd": "input", "on": True}, {"cmd": "input", "on": False}]
        deadline = time.monotonic() + 5
        got: list = []
        while time.monotonic() < deadline:
            got = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
            if [g for g in got if g.get("cmd") == "input"] == want:
                break
            time.sleep(0.02)
        assert [g for g in got if g.get("cmd") == "input"] == want
    finally:
        b.close()


def test_the_buddy_lets_clicks_through_while_our_input_goes_out():
    main = (ROOT / "apps/mac/buddy/main.swift").read_text()
    assert 'case "input":' in main and '"input"]' in main  # handled, and announced in hello's caps
    assert "SyntheticInput.active" in (ROOT / "apps/mac/buddy/Bubble.swift").read_text()
    overlay = (ROOT / "apps/mac/buddy/OverlayWindow.swift").read_text()
    assert "SyntheticInput.active" in overlay and "static let hold: CFTimeInterval = 0.5" in overlay
