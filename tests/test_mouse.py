"""The real mouse: eased glide, real left/right/double clicks, own moves marked, ax mode stays invisible."""
from __future__ import annotations

from unittest.mock import Mock

from spacedive.act import mouse
from spacedive.see import desktop as d
from spacedive.see import menus


def run_click(**kw):
    sink, marks, sleeps = mouse.RecordingSink((0.0, 0.0)), [], []
    mouse.click(400, 300, sink=sink, sleep=sleeps.append, mark=lambda x, y: marks.append((x, y)), pace="balanced", **kw)
    return sink, marks, sleeps


def test_click_glides_along_an_eased_path_then_clicks_and_stays():
    sink, marks, _ = run_click()
    moves = [e for e in sink.events if e[0] == "move"]
    assert len(moves) >= 6 and moves[-1][1:3] == (400.0, 300.0)
    steps = [abs(b[1] - a[1]) for a, b in zip(moves, moves[1:])]
    assert steps[0] < max(steps) and steps[-1] < max(steps)  # slow, fast, slow (ease in/out)
    assert [e[0] for e in sink.events[-2:]] == ["down", "up"] and sink.events[-1][3] == "left"
    assert sink.location() == (400, 300)  # the cursor stays where it clicked
    assert len(marks) >= len(moves)  # every point is marked as our own move (takeover watch ignores it)


def test_right_and_double_click_send_real_events():
    sink, _, _ = run_click(button="right")
    assert [(e[0], e[3]) for e in sink.events if e[0] != "move"] == [("down", "right"), ("up", "right")]
    sink, _, _ = run_click(count=2)
    clicks = [(e[0], e[4]) for e in sink.events if e[0] != "move"]
    assert clicks == [("down", 1), ("up", 1), ("down", 2), ("up", 2)]


def test_speed_setting_changes_the_glide_time(monkeypatch):
    far = ((0.0, 0.0), (800.0, 0.0))
    assert mouse.duration_s(*far, "fast") < mouse.duration_s(*far, "balanced") < mouse.duration_s(*far, "deliberate")
    assert mouse.glide_path((5.0, 5.0), (5.0, 5.0)) == []
    monkeypatch.setenv("SPACEDIVE_MOUSE_SPEED", "warp")
    assert mouse.speed() == "fast"  # an unknown value falls back to the Settings default


def test_click_mode_setting(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_CLICK", raising=False)
    assert mouse.mode() == "mouse"
    for v in ("ax", "invisible"):
        monkeypatch.setenv("SPACEDIVE_CLICK", v)
        assert mouse.mode() == "ax"
    from spacedive import settings

    f = settings.FIELDS["click_with"]
    assert f.env == "SPACEDIVE_CLICK" and f.default == "mouse" and set(f.choices) == {"mouse", "ax"}


def test_desktop_pointer_click_uses_the_real_mouse_or_events(monkeypatch):
    desk = d.Desktop.__new__(d.Desktop)
    desk._click = Mock()
    real = Mock()
    monkeypatch.setattr(mouse, "click", real)
    monkeypatch.setenv("SPACEDIVE_CLICK", "mouse")
    desk._pointer_click(10, 20, button="right", count=1)
    real.assert_called_once_with(10, 20, button="right", count=1)
    desk._click.assert_not_called()
    monkeypatch.setenv("SPACEDIVE_CLICK", "ax")
    desk._pointer_click(10, 20, count=2)
    desk._click.assert_called_once_with(10, 20, button="left", count=2)
    assert real.call_count == 1


def test_menu_items_carry_their_menu_title_rect(monkeypatch):
    item = {"AXTitle": "New Folder", "AXChildren": [], "AXMenuItemCmdChar": "N", "AXMenuItemCmdModifiers": 1}
    file_menu = {"AXRole": "AXMenu", "AXChildren": [item]}
    top = {"AXTitle": "File", "AXChildren": [file_menu], "AXPosition": (120.0, 0.0), "AXSize": (40.0, 24.0)}
    app = {"AXMenuBar": {"AXChildren": [{"AXTitle": "Apple"}, top]}}
    monkeypatch.setattr(d, "_attr", lambda el, name: el.get(name) if isinstance(el, dict) else None)
    monkeypatch.setattr(d, "_list", lambda v: list(v or []))
    monkeypatch.setattr(d, "_str", lambda v: v if isinstance(v, str) else "")
    monkeypatch.setattr(d, "_bool", lambda v: v)
    monkeypatch.setattr(d, "_point", lambda v: v)
    monkeypatch.setattr(d, "_size", lambda v: v)
    items, _ = menus.read(app)
    assert items[0]["path"] == "File › New Folder" and items[0]["shortcut"] == "⇧⌘N"
    assert items[0]["rect"] == {"x": 120.0, "y": 0.0, "w": 40.0, "h": 24.0}


def test_routes_fly_the_buddy_to_the_front_window(monkeypatch):
    from spacedive import router
    from spacedive.pointer import buddy
    from spacedive.see import screen

    flown = []
    fake = Mock(available=True, fly_before_act=lambda a, v: flown.append(a))
    monkeypatch.setattr(buddy, "get", lambda: fake)
    monkeypatch.setattr(screen, "front_window", lambda pid=None: {"app": "Finder", "bounds": {"x": 0, "y": 30, "w": 800, "h": 600}})
    router.fly_to_front("script")
    assert flown and flown[0]["rect"]["h"] == 120.0 and flown[0]["label"] == "Finder"
    monkeypatch.setattr(screen, "front_window", lambda pid=None: (_ for _ in ()).throw(RuntimeError("no window")))
    router.fly_to_front("script")  # never raises
