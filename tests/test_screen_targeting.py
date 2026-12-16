"""Screen and targeting guards (spacedive/see/desktop.py, spacedive/act/*): typing stops when the app leaves the front, no keys
into another app's password prompt, a field the person changed is not written over, broken points never posted,
displays and windows re-checked before a point click, app names said loosely, apps that show no window, and
pictures of buttons inside a video or a screen share. Function level, nothing reaches the screen."""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from spacedive.act import actions, app_names, mouse, pointer, synth
from spacedive.act import typing as typ
from spacedive.brain import multimodal
from spacedive.see import desktop as d


# ------------------------------------------------------------------ B3 / A13: front app checked per chunk

def test_typing_stops_when_the_target_leaves_the_front(monkeypatch):
    sent = []
    monkeypatch.setattr(d, "synth_post", lambda ev, **kw: sent.append(ev))
    released = []
    monkeypatch.setattr(synth, "release_held", lambda Q=None: released.append(1) or [])
    fronts = iter([42, 42, 99, 99, 99])
    with pytest.raises(typ.NotInFront):
        d.Desktop.type_unicode("a" * 100, chunk=20, pid=42, front=lambda: next(fronts))
    assert len(sent) == 2 * 2  # two chunks went out (down + up each), the third never did
    assert released == [1]


def test_typing_without_a_pid_is_unchanged(monkeypatch):
    sent = []
    monkeypatch.setattr(d, "synth_post", lambda ev, **kw: sent.append(ev))
    d.Desktop.type_unicode("hello\nworld", chunk=20)
    assert len(sent) == 2 + 2 + 2  # line, Shift+Return, line


# ------------------------------------------------------------------ A21: Secure Input

def test_no_keys_while_another_apps_password_prompt_holds_secure_input():
    with pytest.raises(synth.Stopped, match="password prompt"):
        typ.guard_secure_input(7, front=lambda: 8, secure=lambda: True, own_field=lambda: False)


def test_keys_allowed_into_the_targets_own_password_field_or_when_secure_input_is_off():
    typ.guard_secure_input(7, front=lambda: 8, secure=lambda: True, own_field=lambda: True)
    typ.guard_secure_input(7, front=lambda: 7, secure=lambda: True, own_field=lambda: False)
    typ.guard_secure_input(7, front=lambda: 8, secure=lambda: False, own_field=lambda: False)


def test_send_keys_types_nothing_while_secure_input_blocks(monkeypatch):
    typed = []
    monkeypatch.setattr(d.Desktop, "type_unicode", staticmethod(lambda *a, **k: typed.append(a)))
    monkeypatch.setattr(typ, "focused_is_secure", lambda: False)
    with pytest.raises(synth.Stopped):
        typ._send_keys("secret", False, 7, front=lambda: 8, secure=lambda: True)
    assert typed == []


# ------------------------------------------------------------------ A29: the field changed before the write

def test_a_field_the_person_changed_gets_no_write():
    state = {"value": "", "reads": 0, "writes": []}

    def get(a):
        if a != "AXValue":
            return None
        state["reads"] += 1
        return "" if state["reads"] <= 2 else "typed by hand"  # the person types after the plan was made

    f = typ.Field(get=get, settable=lambda a: True, set=lambda a, v: state["writes"].append((a, v)) or True,
                  selected=lambda: 0, select=lambda s, n: True)
    with pytest.raises(d.StaleScreen, match="field changed"):
        typ.type_into(None, "hello", goal="type hello", role="AXTextField", pid=1, field=f, front=lambda: 1,
                      keys=lambda *a: state["writes"].append(("keys", a)), sleep=lambda s: None)
    assert [w for w in state["writes"] if w[0] != "AXFocused"] == []


# ------------------------------------------------------------------ A14: non-finite points

@pytest.mark.parametrize("x", [math.nan, math.inf, -math.inf])
def test_non_finite_points_are_on_no_screen(x):
    assert d._inside(None, x, 1) is False
    assert d._inside(None, 1, x) is False
    assert d._inside(None, 1, 1) is True


def test_mouse_and_pointer_post_nothing_for_a_nan_point():
    sink = mouse.RecordingSink()
    with pytest.raises(ValueError):
        mouse.click(math.nan, 0, sink=sink, sleep=lambda s: None, mark=lambda x, y: None)
    with pytest.raises(ValueError):
        pointer.gesture(pointer.HOVER, math.inf, 3, sink=sink, sleep=lambda s: None)
    assert sink.events == []


# ------------------------------------------------------------------ D3 / D7: displays

def _fake_quartz(displays):
    """displays: list of (id, rect, main, builtin, mirrors)"""
    by_id = {i: (r, m, b, mir) for i, r, m, b, mir in displays}

    def bounds(i):
        x, y, w, h = by_id[i][0]
        return SimpleNamespace(origin=SimpleNamespace(x=x, y=y), size=SimpleNamespace(width=w, height=h))

    return SimpleNamespace(
        CGGetActiveDisplayList=lambda n, a, b: (0, list(by_id), len(by_id)),
        CGDisplayBounds=bounds, CGDisplayIsMain=lambda i: by_id[i][1], CGDisplayIsBuiltin=lambda i: by_id[i][2],
        CGDisplayMirrorsDisplay=lambda i: by_id[i][3])


def test_display_keywords_skip_mirrors_and_know_above_below_external(monkeypatch):
    monkeypatch.setattr(d, "Quartz", _fake_quartz([
        (1, (0, 0, 1440, 900), True, True, 0),
        (2, (0, 0, 1440, 900), False, False, 1),        # a mirror of 1: counted once
        (3, (0, -1080, 1920, 1080), False, False, 0),   # above the main one
    ]))
    assert d.display_bounds("above") == (0, -1080, 1920, 1080)
    assert d.display_bounds("below") == (0, 0, 1440, 900)
    assert d.display_bounds("external") == (0, -1080, 1920, 1080)
    assert d.display_bounds("main") == (0, 0, 1440, 900)
    assert len(d.displays_now()) == 2


def test_a_confined_display_follows_a_monitor_change_and_drops_when_gone(monkeypatch):
    monkeypatch.setattr(d, "Quartz", _fake_quartz([(1, (0, 0, 1440, 900), True, True, 0),
                                                    (2, (1440, 0, 1920, 1080), False, False, 0)]))
    desk = d.Desktop.__new__(d.Desktop)
    desk.display_which = "right"
    desk.display = d.display_bounds("right")
    desk.display_key = d.displays_now()
    monkeypatch.setattr(d, "Quartz", _fake_quartz([(1, (0, 0, 1440, 900), True, True, 0),
                                                    (2, (-1920, 0, 1920, 1080), False, False, 0)]))
    desk._refresh_display()
    assert desk.display == (0, 0, 1440, 900)  # the external one moved to the left: "right" is now the built-in
    monkeypatch.setattr(d, "Quartz", _fake_quartz([(1, (0, 0, 1440, 900), True, True, 0)]))
    desk.display_which = "external"
    desk._refresh_display()
    assert desk.display is None  # that display is gone: no confinement


# ------------------------------------------------------------------ W1: minimized windows

class El:
    def __init__(self, **attrs):
        self.attrs = attrs


def _fake_ax(monkeypatch):
    def copy(el, name, _):
        v = el.attrs.get(name) if isinstance(el, El) else None
        return (0, v) if v is not None else (-25212, None)

    monkeypatch.setattr(d, "AS", SimpleNamespace(AXUIElementCopyAttributeValue=copy))


def test_front_window_skips_minimized_windows(monkeypatch):
    _fake_ax(monkeypatch)
    mini = El(AXRole="AXWindow", AXMinimized=True)
    normal = El(AXRole="AXWindow", AXMinimized=False)
    assert d.front_window(El(AXWindows=[mini]))[0] is None
    assert d.only_minimized(El(AXWindows=[mini])) is True
    assert d.front_window(El(AXWindows=[mini, normal]))[0] is normal
    assert d.front_window(El(AXMainWindow=mini, AXWindows=[mini, normal]))[0] is normal


# ------------------------------------------------------------------ W2: another window of the same app

def test_another_window_with_the_same_title_is_not_fresh():
    desk = d.Desktop.__new__(d.Desktop)
    desk.identity = d.Identity()
    read = object()
    desk.identity.begin()
    wid = desk.identity.get(read)
    desk.identity.commit()
    page = {"window_id": wid}
    assert desk._other_window(page, read) == ""
    assert desk._other_window(page, object()) == "another window of the app is in front"


# ------------------------------------------------------------------ D4 / W4: a point click re-checks window and cover

def _point_desk(monkeypatch, frame, hit_pid=5, displays=((0, 0, 100, 100),)):
    desk = d.Desktop.__new__(d.Desktop)
    desk.display, desk.owned, desk.system = None, set(), object()
    monkeypatch.setattr(d, "front_window", lambda app_el: (object(), 0))
    monkeypatch.setattr(d, "_multi", lambda el, attrs: [("p", frame[0], frame[1]), ("s", frame[2], frame[3])])
    monkeypatch.setattr(d, "_point", lambda v: v[1:])
    monkeypatch.setattr(d, "_size", lambda v: v[1:])
    monkeypatch.setattr(d, "displays_now", lambda: tuple(displays))
    monkeypatch.setattr(d, "AS", SimpleNamespace(
        AXUIElementCreateApplication=lambda pid: object(), AXUIElementSetMessagingTimeout=lambda el, s: 0,
        AXUIElementCopyElementAtPosition=lambda sys, x, y, _: (0, "hit"),
        AXUIElementGetPid=lambda el, _: (0, hit_pid)))
    monkeypatch.setattr(actions, "frontmost_pid", lambda: 5)
    clicks = []
    desk._pointer_click = lambda x, y, count=1: clicks.append((x, y))
    desk._input_sent = lambda: None
    return desk, clicks


PAGE = {"pid": 5, "window_frame": (10, 10, 400, 300), "displays": ((0, 0, 100, 100),)}


def test_click_at_refuses_after_the_window_moved(monkeypatch):
    desk, clicks = _point_desk(monkeypatch, (20, 10, 400, 300))
    with pytest.raises(d.StaleScreen, match="window moved"):
        desk.click_at(50, 50, PAGE)
    assert clicks == []


def test_click_at_goes_through_for_a_one_point_shift(monkeypatch):
    desk, clicks = _point_desk(monkeypatch, (11, 10, 400, 300))
    desk.click_at(50, 50, PAGE)
    assert clicks == [(50, 50)]


def test_click_at_refuses_after_the_displays_changed(monkeypatch):
    desk, clicks = _point_desk(monkeypatch, (10, 10, 400, 300), displays=((0, 0, 200, 100),))
    with pytest.raises(d.StaleScreen, match="display changed"):
        desk.click_at(50, 50, PAGE)


def test_click_at_refuses_when_another_app_covers_the_spot(monkeypatch):
    desk, clicks = _point_desk(monkeypatch, (10, 10, 400, 300), hit_pid=999)
    with pytest.raises(d.StaleScreen, match="covers that spot"):
        desk.click_at(50, 50, PAGE)
    assert clicks == []


# ------------------------------------------------------------------ A1: names said loosely

def _bundle(root, file, bid):
    import plistlib

    app = root / f"{file}.app" / "Contents"
    app.mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bid, "CFBundleName": file}))


@pytest.fixture
def index(tmp_path):
    for name, bid in (("Photo Booth", "com.apple.PhotoBooth"), ("Photos", "com.apple.Photos"),
                      ("TextEdit", "com.apple.TextEdit"), ("FaceTime", "com.apple.FaceTime")):
        _bundle(tmp_path, name, bid)
    return app_names.Index([tmp_path])


def test_names_split_or_joined_by_speech_find_the_app(index):
    apps = index.apps()
    assert app_names.pick("photobooth", apps).name == "Photo Booth"
    assert app_names.pick("text edit", apps).name == "TextEdit"
    assert app_names.pick("face time", apps).name == "FaceTime"
    assert app_names.pick("photo", apps) is None  # part of a name is never enough


def test_near_misses_are_suggested(index):
    assert set(app_names.suggest("photo", index.apps())) == {"Photo Booth", "Photos"}
    assert app_names.suggest("zz", index.apps()) == []
    line = d.no_app_line("photo", index=index)
    assert "Did you mean" in line and "Photo Booth" in line and "Photos" in line


# ------------------------------------------------------------------ A2: app list

def test_app_list_reads_one_subfolder_deep_and_running_apps(tmp_path):
    (tmp_path / "Suite" / "Foo.app").mkdir(parents=True)
    (tmp_path / "Bar.app").mkdir()
    names = actions.installed_apps(dirs=[tmp_path], running=lambda: ["Running Thing"])
    assert {"Foo", "Bar", "Running Thing"} <= set(names)


def test_app_list_is_read_again_after_the_ttl(monkeypatch):
    calls = []
    monkeypatch.setattr(actions, "app_bundles", lambda dirs=None: calls.append(1) or [])
    monkeypatch.setattr(actions, "running_apps", lambda: [])
    actions.installed_apps.cache_clear()
    actions.installed_apps(now=1000.0)
    actions.installed_apps(now=1010.0)
    assert len(calls) == 1
    actions.installed_apps(now=1000.0 + actions.APPS_TTL_S + 1)
    assert len(calls) == 2
    actions.installed_apps.cache_clear()


# ------------------------------------------------------------------ A3 / W5: an app in front with no window

def test_an_app_in_front_without_a_window_is_reopened_once():
    reopened, unmin = [], []
    seen = iter([False, True])
    ok = actions.bring_back_window("Notes", 9, has_window=lambda pid: next(seen), reopen=reopened.append,
                                   unminimize=unmin.append, sleep=lambda s: None)
    assert ok and reopened == ["Notes"] and unmin == []


def test_still_no_window_after_reopen_unminimizes():
    reopened, unmin = [], []
    seen = iter([False, False, True])
    assert actions.bring_back_window("Notes", 9, has_window=lambda pid: next(seen), reopen=reopened.append,
                                     unminimize=unmin.append, sleep=lambda s: None)
    assert unmin == [9]


def test_same_name_other_bundle_is_not_the_app_in_front():
    assert actions.is_front("Notes", "Notes", "com.other.notes", "com.apple.Notes") is False
    assert actions.is_front("Notes", "Notizen", "com.apple.Notes", "com.apple.Notes") is True
    assert actions.is_front("Notes", "Notes") is True  # ids unknown: by name as before


# ------------------------------------------------------------------ A4: open_app waits for a window

def _clock():
    t = [0.0]

    def sleep(s):
        t[0] += s

    return (lambda: t[0]), sleep


def test_open_app_waits_for_a_window():
    seq = iter([None, None, {"title": "Loading…"}, {"title": "Inbox"}])
    clock, sleep = _clock()
    win = d.wait_for_window("Mail", 3, front_window_of=lambda pid: next(seq), reopen=lambda a: None,
                            sleep=sleep, clock=clock)
    assert win["title"] == "Inbox"


def test_open_app_with_no_window_reopens_once_then_says_so():
    reopened = []
    clock, sleep = _clock()
    with pytest.raises(d.Refused, match="shows no window"):
        d.wait_for_window("Mail", 3, front_window_of=lambda pid: None, reopen=reopened.append, sleep=sleep,
                          clock=clock)
    assert reopened == ["Mail"]


# ------------------------------------------------------------------ S4: videos and screen shares

def _node(role, frame, desc="", ident=""):
    return d.Node(el=None, role=role, subrole="", title="", desc=desc, value="", placeholder="", help="",
                  role_desc="", enabled=True, focused=False, selected=None, frame=frame, visible=True, depth=1,
                  parent=None, ident=ident)


def test_video_and_screen_share_areas_count_as_media_web_areas_never():
    assert d.is_media(_node("AXVideo", (0, 0, 640, 360)))
    assert d.is_media(_node("AXGroup", (0, 0, 640, 360), desc="Screen share"))
    assert not d.is_media(_node("AXWebArea", (0, 0, 640, 360), desc="video"))
    assert not d.is_media(_node("AXGroup", (0, 0, 30, 30), desc="video"))  # a small control, not a picture
    assert not d.is_media(_node("AXGroup", (0, 0, 640, 360), desc="Inbox"))


class FakeFrame:
    bounds = {"x": 0, "y": 0, "w": 1000, "h": 1000}

    def __init__(self, els):
        self.cache = {"elements": els, "reading": {}}

    def to_screen(self, fx, fy):
        return fx * 1000, fy * 1000


def test_words_inside_a_video_are_not_offered_as_clicks():
    box_in = {"left": 0.1, "right": 0.2, "top": 0.1, "bottom": 0.12}
    box_out = {"left": 0.7, "right": 0.8, "top": 0.7, "bottom": 0.72}
    frame = FakeFrame([{"kind": "text", "label": "Send", "box": box_in},
                       {"kind": "text", "label": "Reply", "box": box_out}])
    region = [{"x": 0, "y": 0, "w": 500, "h": 500}]
    got = multimodal.vision_actions(frame, [], media=region)
    assert [a["label"] for a in got] == ["Reply"]


def test_a_call_app_sharing_a_screen_blocks_all_words_seen():
    regions, whole = multimodal.media_blocked({"app": "zoom.us", "title": "Anna's screen share"})
    assert whole and regions == []
    assert multimodal.media_blocked({"app": "Safari", "title": "share this"})[1] is False


# ------------------------------------------------------------------ password mask on screenshots

def test_screenshot_bytes_go_through_the_mask_when_present(monkeypatch):
    import sys

    fake = SimpleNamespace(mask_jpeg=lambda data, view: b"masked")
    monkeypatch.setitem(sys.modules, "spacedive.see.mask", fake)
    import spacedive.see as see_pkg

    monkeypatch.setattr(see_pkg, "mask", fake, raising=False)
    assert d.mask_secrets(b"raw", None) == b"masked"

    def broken(data, view):
        raise RuntimeError("boom")

    fake.mask_jpeg = broken
    assert d.mask_secrets(b"raw", None) == b""  # no picture rather than one with a password in it


def test_screenshot_without_a_mask_module_is_unchanged(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "spacedive.see.mask", None)  # import fails
    assert d.mask_secrets(b"raw", None) == b"raw"


# ------------------------------------------------------------------ planner: selected text

def test_planner_gets_the_selected_text_marked_as_data(monkeypatch):
    from spacedive import safety
    from spacedive.brain import planner

    monkeypatch.setattr(safety, "clipboard_for", lambda goal: "")
    monkeypatch.setattr(safety, "selection_for", lambda goal: "Dear Anna, see you Monday")
    part = planner._clipboard("translate the selected text")
    assert part["selected_text"]["text"] == "Dear Anna, see you Monday"
    assert "about" in part["selected_text"]
    monkeypatch.setattr(safety, "selection_for", lambda goal: "")
    assert planner._clipboard("open mail") == {}
