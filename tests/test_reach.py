"""Menus, popups, dialogs, things out of view and loops, as a real-screen browser run showed them (Safari, 2026-12-15):
custom dropdowns and context menus drawn from plain text, hover submenus, web dialogs, unlabeled look-alike controls,
a carousel, long lists. Fixture AX trees and fakes only: no real screen, mouse, keyboard or paid API."""
from __future__ import annotations

import threading
import time
from unittest.mock import Mock

import pytest

from spacedive import broker
from spacedive.act import agent as loop
from spacedive.act import reach
from spacedive.brain import policy
from spacedive.evals import axjson
from spacedive.see import desktop as d

VIEW = {"x": 0, "y": 0, "w": 1200, "h": 800}


def ax(children, title="Gym", extra=None, pid=7):
    tree = {"app": "Safari", "pid": pid, "title": title, "view": VIEW,
            "window": {"id": "w", "role": "AXWindow", "title": title, "frame": [0, 0, 1200, 800], "children": [
                {"id": "web", "role": "AXWebArea", "frame": [0, 80, 1200, 720], "children": children}]}}
    if extra:
        tree["extra"] = extra
    return tree


def text(i, value, x, y, w=120, h=22):
    return {"id": i, "role": "AXStaticText", "value": value, "frame": [x, y, w, h]}


def screen_of(tree, ids=None):
    return axjson.screen_from_json(tree, ids or d.Identity(), [])


def labels(st, **kw):
    return [a["label"] for a in st["actions"] if all(a.get(k) == v for k, v in kw.items())]


# ---------------------------------------------------------------- the decision cycle, faked


def runner(first):
    a = loop.Agent.__new__(loop.Agent)
    a.screenshots = False
    a.pending_text = None
    a.on_step = None
    a.text_model = True
    a.stale_streak = 0
    a.blocked_grace = 0
    a.last_decision = None
    a.failures = ("", 0)
    a.record_dir = None
    a.cancel = threading.Event()
    a.drag_tried = True
    a.vision_tries = 0
    a.vision_seen = set()
    a.locate = None
    a.goal_text = "x"
    a.desktop = Mock(fresh=Mock(return_value=True), observe=Mock(return_value=first))
    a.state = {"screen": first, "decision": None, "goal": "x", "history": [], "decisions": [], "status": "ready",
               "started_at": time.perf_counter(), "record": False, "text_calls": []}
    return a


def dec(operation, choice_id, **kw):
    return {"choice": choice_id, "operation": operation, "target": kw.pop("target", None), "confidence": 0.9,
            "probabilities": {choice_id: 0.9}, "latency_ms": 5, "usage": {}, "selected_text": None, "batch": [], **kw}


def step(a, monkeypatch, decision, after):
    """One predict + act with this decision; the desktop then shows `after`."""
    monkeypatch.setattr(loop, "choose", lambda *x, **k: decision)
    a.desktop.observe.return_value = after
    a.command("predict")
    a.command("act", {"fingerprint": a.state["screen"]["fingerprint"]})
    return a.desktop.act.call_args[0][0]


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    from spacedive.brain import multimodal
    from spacedive.pointer import buddy

    monkeypatch.setattr(multimodal, "enrich", lambda s, g="": s)
    monkeypatch.setattr(buddy, "get", lambda: Mock())
    broker.use(broker.Broker(broker.AutoApprover(True), None))


# ---------------------------------------------------------------- 1. custom dropdown (plain-text options)

DD_CLOSED = [text("h", "Priority", 40, 120), {"id": "dd", "role": "AXGroup", "frame": [40, 150, 220, 32], "children": [
    text("ddv", "Select…", 48, 156)]}]
DD_OPEN = [text("h", "Priority", 40, 120), {"id": "dd", "role": "AXGroup", "frame": [40, 150, 220, 160], "children": [
    text("ddv", "Select…", 48, 156),
    {"id": "opts", "role": "AXGroup", "frame": [40, 184, 220, 120], "children": [
        text("o1", "Low", 48, 186), text("o2", "Medium", 48, 214), text("o3", "High", 48, 242), text("o4", "Urgent", 48, 270)]}]}]


def test_options_that_appear_after_a_click_are_offered_as_clicks():
    ids = d.Identity()
    before = screen_of(ax(DD_CLOSED), ids)
    after = reach.extend(screen_of(ax(DD_OPEN), ids), before, "set the priority to Medium")
    opts = [a for a in after["actions"] if a.get("role") == "option"]
    assert [a["label"] for a in opts] == ["Low", "Medium", "High", "Urgent"]  # the items, not their container
    assert all(a["appeared"] and type(a["node"]) is int for a in opts)
    assert "Medium" in after["popup"]
    assert reach.extend(screen_of(ax(DD_OPEN), ids), None, "x")["actions"] == screen_of(ax(DD_OPEN), ids)["actions"]


def test_agent_clicks_the_option_of_a_dropdown_it_just_opened(monkeypatch):
    ids = d.Identity()
    closed, opened = screen_of(ax(DD_CLOSED), ids), screen_of(ax(DD_OPEN), ids)
    closed["actions"].insert(0, {"id": "e0", "kind": "click", "label": "Select…", "role": "group", "node": 99,
                                 "rect": {"x": 40, "y": 150, "w": 220, "h": 32}})
    a = runner(closed)
    step(a, monkeypatch, dec("CLICK", "e0", target="1"), opened)
    medium = next(x for x in a.state["screen"]["actions"] if x["label"] == "Medium")
    seen = {}
    monkeypatch.setattr(loop, "choose", lambda st, *x, **k: seen.setdefault("st", st) and dec("CLICK", medium["id"]))
    a.command("predict")
    a.command("act", {"fingerprint": a.state["screen"]["fingerprint"]})
    sent = a.desktop.act.call_args[0][0]
    assert sent["node"] == medium["node"] and sent["label"] == "Medium"
    assert any(x["label"] == "Medium" for x in seen["st"]["actions"])  # the decision saw it


def test_a_new_page_is_not_a_popup():
    ids = d.Identity()
    before = screen_of(ax(DD_CLOSED), ids)
    other = screen_of(ax([text("n", "Welcome back", 40, 120), text("m", "Inbox", 40, 160)], title="Home"), ids)
    assert not any(a.get("appeared") for a in reach.extend(other, before, "x")["actions"])


# ---------------------------------------------------------------- 2. right-click → context menu


def test_a_custom_context_menu_drawn_from_text_is_clickable_after_a_right_click(monkeypatch):
    ids = d.Identity()
    file_ = {"id": "f", "role": "AXGroup", "desc": "quarterly-report.pdf", "frame": [80, 200, 240, 44]}
    menu = {"id": "cm", "role": "AXGroup", "frame": [200, 230, 140, 120], "children": [
        text("m1", "Open", 208, 234), text("m2", "Rename", 208, 262), text("m3", "Archive", 208, 290), text("m4", "Share", 208, 318)]}
    toolbar = {"id": "share", "role": "AXButton", "title": "Share", "frame": [1100, 20, 40, 30]}
    before = screen_of(ax([toolbar, file_]), ids)
    after = screen_of(ax([toolbar, file_, menu]), ids)
    a = runner(before)
    row = next(x for x in before["actions"] if x["label"] == "quarterly-report.pdf")
    sent = step(a, monkeypatch, dec("CLICK", row["id"], target="1", click_kind="right"), after)
    assert sent["kind"] == "right_click"
    offered = [x["label"] for x in a.state["screen"]["actions"] if x.get("appeared")]
    assert "Archive" in offered and "Rename" in offered


def test_native_context_menu_items_are_marked_as_the_open_menu():
    menu = {"id": "menu", "role": "AXMenu", "frame": [300, 300, 180, 90], "children": [
        {"id": "i1", "role": "AXMenuItem", "title": "Open", "frame": [300, 302, 180, 22]},
        {"id": "i2", "role": "AXMenuItem", "title": "Move to Trash", "frame": [300, 326, 180, 22]}]}
    st = screen_of(ax([text("t", "Desktop", 10, 100)], extra=[menu]))
    items = [a for a in st["actions"] if a.get("role") == "menuitem"]
    assert {a["label"] for a in items} == {"Open", "Move to Trash"} and all(a["area"] == "menu" for a in items)
    elements = policy.action_space(st["actions"])[0]
    assert any(e["label"] == "Open" and e.get("area") == "menu" for e in elements)  # the decision sees where it is


def test_text_items_of_a_web_menu_or_listbox_are_options():
    lb = {"id": "lb", "role": "AXList", "role_desc": "list box", "frame": [40, 200, 200, 80], "children": [
        text("a", "Austria", 44, 204), text("b", "Germany", 44, 230)]}
    plain = {"id": "ul", "role": "AXList", "role_desc": "list", "frame": [400, 200, 200, 80], "children": [
        text("c", "Bullet one", 404, 204)]}
    st = screen_of(ax([lb, plain]))
    assert labels(st, role="option") == ["Austria", "Germany"]  # a plain bulleted list stays text


def test_a_context_menu_of_another_process_is_read(monkeypatch):
    desk = d.Desktop.__new__(d.Desktop)
    desk.system, desk.display = "system", None
    tree = {"system": {"AXFocusedApplication": "helper"}, "helper": {"AXChildren": ["m"]}, "m": {"AXRole": "AXMenu"}}
    monkeypatch.setattr(d, "_attr", lambda el, name: tree.get(el, {}).get(name))
    monkeypatch.setattr(d.AS, "AXUIElementGetPid", lambda el, _x: (0, 555))
    node = d.Node(el="m", role="AXMenu", subrole="", title="", desc="", value="", placeholder="", help="", role_desc="",
                  enabled=True, focused=False, selected=None, frame=(0, 0, 100, 100), visible=True, depth=0)
    walker = Mock(walk=Mock(return_value=node))
    assert desk._foreign_menus(7, walker) == [node]
    monkeypatch.setattr(d.AS, "AXUIElementGetPid", lambda el, _x: (0, 7))  # the front app itself: nothing extra
    assert desk._foreign_menus(7, walker) == []


def test_a_right_click_that_did_nothing_is_not_offered_again_as_a_click():
    assert reach.key("right_click", "Right-click Share") == "click:Share"
    assert reach.key("double_click", "Double-click Open me") == "click:Open me"
    assert reach.key("click", "Share") == "click:Share"


# ---------------------------------------------------------------- 3. nested menu: Edit › Transform › Rotate

MENUBAR = [text("e", "Edit", 20, 90, 40), text("i", "Image", 70, 90, 50)]
M1 = {"id": "m1", "role": "AXGroup", "frame": [20, 112, 160, 120], "children": [
    text("u", "Undo", 24, 114), text("r", "Redo", 24, 142), text("tr", "Transform ›", 24, 170), text("p", "Preferences", 24, 198)]}
M2 = {"id": "m2", "role": "AXGroup", "frame": [180, 166, 160, 90], "children": [
    text("f", "Flip horizontal", 184, 168), text("rot", "Rotate 90°", 184, 196), text("s", "Scale…", 184, 224)]}


def test_submenu_items_are_offered_and_reached_along_the_open_row(monkeypatch):
    ids = d.Identity()
    s0, s1, s2 = (screen_of(ax(c, title="Image editor"), ids) for c in (MENUBAR, MENUBAR + [M1], MENUBAR + [M1, M2]))
    a = runner(s0)
    edit = {"id": "e0", "kind": "click", "label": "Edit", "role": "group", "node": 501, "rect": {"x": 20, "y": 90, "w": 40, "h": 22}}
    s0["actions"].insert(0, edit)
    step(a, monkeypatch, dec("CLICK", "e0"), s1)
    tr = next(x for x in a.state["screen"]["actions"] if x["label"] == "Transform ›")
    step(a, monkeypatch, dec("CLICK", tr["id"]), s2)
    rot = next(x for x in a.state["screen"]["actions"] if x["label"] == "Rotate 90°")
    sent = step(a, monkeypatch, dec("CLICK", rot["id"]), s2)
    assert sent["node"] == rot["node"]
    assert sent["via"] == {"x": 184 + 60, "y": 170 + 11}  # along Transform's row first, then down into the submenu


def test_a_click_that_led_back_to_an_earlier_screen_is_not_repeated_from_there():
    h = [{"kind": "click", "action": "Edit", "from_fp": "S0"},
         {"kind": "click", "action": "Transform ›", "from_fp": "S1"},
         {"kind": "click", "action": "Edit", "from_fp": "S2"},   # closed the menu: back on S0
         {"kind": "click", "action": "Edit", "from_fp": "S0"},
         {"kind": "click", "action": "Transform ›", "from_fp": "S1"}]
    assert reach.backward(h, "S2") == {"click:Edit"}       # on the open submenu: not Edit again
    assert reach.backward(h, "S0", now_fp="S2") == set()   # opening the menu from the closed screen stays allowed
    keys = [{"kind": "key", "action": "press down", "from_fp": f} for f in ("A", "B", "A", "B")]
    assert reach.backward(keys, "A", now_fp="B") == set()  # keys repeat on purpose


def test_the_decision_view_rules_out_the_backward_click(monkeypatch):
    a = runner({"app": "Safari", "pid": 7, "title": "t", "text": "", "actions": [], "fingerprint": "S2"})
    a.state["history"] = [{"kind": "click", "action": "Edit", "from_fp": "S0"},
                          {"kind": "click", "action": "Transform ›", "from_fp": "S1"},
                          {"kind": "click", "action": "Edit", "from_fp": "S2"},
                          {"kind": "click", "action": "Edit", "from_fp": "S0"},
                          {"kind": "click", "action": "Transform ›", "from_fp": "S1"}]
    assert "click:Edit" in a._decision_view(a.state["screen"])["avoid"]


# ---------------------------------------------------------------- 4. dialogs


def test_a_web_dialog_is_the_open_dialog_and_its_buttons_are_marked():
    dialog = {"id": "dlg", "role": "AXGroup", "subrole": "AXApplicationDialog", "frame": [400, 250, 400, 200], "children": [
        {"id": "h", "role": "AXHeading", "title": "Delete this draft?", "frame": [420, 260, 300, 30]},
        {"id": "no", "role": "AXButton", "title": "Keep it", "frame": [600, 400, 80, 30]},
        {"id": "yes", "role": "AXButton", "title": "Confirm", "frame": [690, 400, 80, 30]}]}
    alert = {**dialog, "id": "al", "subrole": "AXApplicationAlertDialog"}
    for tree in (dialog, alert):
        st = screen_of(ax([{"id": "del", "role": "AXButton", "title": "Delete draft…", "frame": [40, 120, 120, 30]}, tree]))
        assert st["dialog"].startswith("Delete this draft?")
        assert {a["label"] for a in st["actions"] if a.get("area") == "dialog"} == {"Keep it", "Confirm"}


def test_confirming_a_delete_still_asks_the_user():
    asked = broker.AutoApprover(False)
    b = broker.Broker(asked, None, policy="risky")
    assert not b.check("click", "Confirm", app="Safari") and asked.asked  # unchanged: the app's confirm asks too
    assert b.check("click", "Keep it", app="Safari")


# ---------------------------------------------------------------- 5. look-alike controls (swatches, stars) + loop breaker


def test_controls_with_the_same_label_are_numbered():
    stars = [{"id": f"s{i}", "role": "AXButton", "title": "★", "frame": [40 + 30 * i, 200, 24, 24]} for i in range(1, 6)]
    st = screen_of(ax(stars))
    assert labels(st, kind="click") == [f"★ ({i} of 5)" for i in range(1, 6)]
    vision = [{"id": f"v{i}", "kind": "click", "label": "★", "role": "text (seen on screen)", "source": "vision",
               "rect": {"x": i, "y": 0, "w": 9, "h": 9}} for i in range(3)]
    out = reach.extend({**st, "actions": st["actions"] + vision}, None, "give it 4 stars")
    assert [a["label"] for a in out["actions"] if a.get("source") == "vision"] == ["★ (1 of 3)", "★ (2 of 3)", "★ (3 of 3)"]


def test_three_clicks_that_change_nothing_lead_to_one_look_not_a_stop(monkeypatch):
    from spacedive.brain import multimodal, vision

    st = {"app": "Safari", "pid": 7, "title": "Colour", "text": "Label colour", "fingerprint": "F", "view": VIEW,
          "actions": [{"id": "e1", "kind": "click", "label": "Colour", "role": "button", "node": 3,
                       "rect": {"x": 10, "y": 10, "w": 60, "h": 20}}, {"id": "wait", "kind": "wait", "label": "Wait"}]}
    a = runner(st)
    a.state["goal"] = "pick the red colour"
    a.state["history"] = [{"kind": "click", "action": "Colour", "screen_changed": False, "from_fp": "F"}] * 2
    a.locate = Mock(return_value={"found": True, "centre": {"x": 0.5, "y": 0.5}, "confidence": 0.9, "latency_ms": 1,
                                  "box": {"left": 0.49, "top": 0.49, "right": 0.51, "bottom": 0.51}})
    monkeypatch.setattr(multimodal, "fallback_mode", lambda: "cloud")
    monkeypatch.setattr(multimodal, "fallback_shot", lambda s: ("jpg", VIEW))
    monkeypatch.setattr(vision, "to_screen", lambda c, v: (600.0, 400.0))
    step(a, monkeypatch, dec("CLICK", "e1"), st)  # third click, nothing changes
    assert a.state["status"] == "ready" and a.force_look
    choose = Mock()
    monkeypatch.setattr(loop, "choose", choose)
    a.command("predict")
    assert a.state["decision"]["operation"] == policy.LOOK and not choose.called  # no model call for the breaker
    a.command("act", {"fingerprint": a.state["screen"]["fingerprint"]})
    a.desktop.click_at.assert_called_once()
    assert a.state["status"] == "blocked"  # still nothing changed after the look: now it stops


def test_without_vision_three_unchanged_clicks_still_stop(monkeypatch):
    st = {"app": "Safari", "pid": 7, "title": "t", "text": "", "fingerprint": "F",
          "actions": [{"id": "e1", "kind": "click", "label": "X", "role": "button", "node": 3}]}
    a = runner(st)
    a.state["history"] = [{"kind": "click", "action": "X", "screen_changed": False, "from_fp": "F"}] * 2
    step(a, monkeypatch, dec("CLICK", "e1"), st)
    assert a.state["status"] == "blocked"


# ---------------------------------------------------------------- 6. carousel / 7. long lists: items out of view


CARDS = [{"id": "car", "role": "AXGroup", "frame": [40, 200, 640, 120], "children": [
    text(f"c{i}", f"Card {i}", 50 + 160 * (i - 1), 238, 150, 24) for i in range(1, 17)]}]


def test_items_past_the_window_edge_are_read_and_the_named_one_is_offered():
    st = screen_of(ax(CARDS))
    far = {a["label"] for a in st["offscreen"]}
    assert "Card 12" in far and "Card 2" not in far  # Card 2 is on screen
    assert "Card 12" not in st["text"] and not any(a.get("label") == "Card 12" for a in st["actions"])
    picked = reach.far(st, "click card 12 in the gallery")
    assert [a["label"] for a in picked] == ["Card 12"] and picked[0]["offscreen"] and type(picked[0]["node"]) is int
    side = next(a for a in st["actions"] if a["id"] == "scroll_right")
    assert side["axis"] == "x" and 40 <= side["at"]["x"] <= 680 and 200 <= side["at"]["y"] <= 320  # over the row


def test_below_the_fold_named_items_are_found_numbers_must_match():
    rows = [{"id": f"r{i}", "role": "AXCheckBox", "title": f"Item {i}", "value": "0", "frame": [40, 100 + 28 * i, 200, 22]}
            for i in range(1, 121)]
    st = screen_of(ax(rows + [{"id": "more", "role": "AXButton", "title": "Load more results", "frame": [40, 3600, 160, 30]}]))
    assert [a["label"] for a in reach.far(st, "check Item 73")] == ["Item 73"]
    assert [a["label"] for a in reach.far(st, "scroll down and click Load more results")] == ["Load more results"]
    assert reach.far(st, "check Item 7") == []  # Item 7 is on screen: nothing to fetch
    assert reach.score("Item 7", "check Item 73") == 0


def test_the_desktop_scrolls_an_out_of_view_item_in_before_clicking(monkeypatch):
    from spacedive.act import mouse

    desk = d.Desktop.__new__(d.Desktop)
    desk.identity, desk.owned, desk.display = d.Identity(), set(), None
    desk.identity.nodes[5] = "card12"
    calls = []
    monkeypatch.setattr(desk, "fresh", lambda *x: True, raising=False)
    monkeypatch.setattr(desk, "_reveal", lambda el, act: calls.append(("reveal", el)) or True, raising=False)
    monkeypatch.setattr(desk, "_resolve", lambda act: (calls.append("resolve") or (300.0, 250.0)), raising=False)
    monkeypatch.setattr(desk, "_pointer_click", lambda x, y, **k: calls.append(("click", x, y)), raising=False)
    monkeypatch.setattr(d, "_attr", lambda el, name: "AXStaticText")
    monkeypatch.setattr(mouse, "mode", lambda: "mouse")
    desk.act({"id": "o1", "kind": "click", "node": 5, "label": "Card 12", "offscreen": True}, {"pid": 7})
    assert calls == [("reveal", "card12"), "resolve", ("click", 300.0, 250.0)]


def test_a_click_on_a_clipped_control_reveals_it_once_then_clicks(monkeypatch):
    from spacedive.act import mouse

    desk = d.Desktop.__new__(d.Desktop)
    desk.identity, desk.owned, desk.display = d.Identity(), set(), None
    desk.identity.nodes[5] = "card6"
    tries = []

    def resolve(act):
        tries.append(1)
        if len(tries) == 1:
            raise d.StaleScreen("covered")
        return (10.0, 20.0)

    clicked = []
    monkeypatch.setattr(desk, "fresh", lambda *x: True, raising=False)
    monkeypatch.setattr(desk, "_reveal", lambda el, act: True, raising=False)
    monkeypatch.setattr(desk, "_resolve", resolve, raising=False)
    monkeypatch.setattr(desk, "_pointer_click", lambda x, y, **k: clicked.append((x, y)), raising=False)
    monkeypatch.setattr(d, "_attr", lambda el, name: "AXStaticText")
    monkeypatch.setattr(mouse, "mode", lambda: "mouse")
    desk.act({"id": "e1", "kind": "click", "node": 5, "label": "Card 6"}, {"pid": 7})
    assert clicked == [(10.0, 20.0)] and len(tries) == 2


def test_agent_offers_and_clicks_a_named_item_out_of_view(monkeypatch):
    st = screen_of(ax(CARDS))
    a = runner(st)
    a.goal_text = a.state["goal"] = "click card 12 in the gallery"
    seen = a._observe()
    card = next(x for x in seen["actions"] if x["label"] == "Card 12")
    assert card["offscreen"] and card["id"].startswith("o")
    a.state["screen"] = seen
    sent = step(a, monkeypatch, dec("CLICK", card["id"]), st)
    assert sent["offscreen"] and sent["node"] == card["node"]


# ---------------------------------------------------------------- menu commands by keyboard, feedback to the decision


def test_menu_shortcut_text_becomes_keys():
    from spacedive.see import menus

    assert menus.shortcut_keys("⇧⌘N") == ("n", ["shift", "command"])
    assert menus.shortcut_keys("⌘⌫") == ("code:51", ["command"])
    assert menus.shortcut_keys("") is None and menus.shortcut_keys("N") is None


def _menu_desk(monkeypatch, press_ok):
    from spacedive.act import actions
    from spacedive.see import macos_control

    desk = d.Desktop.__new__(d.Desktop)
    desk.menus = Mock(element=Mock(return_value="item"), read_at=1.0)
    desk.after_input = None
    keys = []
    monkeypatch.setattr(desk, "fresh", lambda *x: True, raising=False)
    monkeypatch.setattr(macos_control, "ax_click", lambda *a, **k: press_ok)
    monkeypatch.setattr(actions, "frontmost_pid", lambda: 7)
    monkeypatch.setattr(actions, "press_keys", lambda k, m, times=1: keys.append((k, tuple(m))))
    monkeypatch.setattr(actions, "press", lambda name, times=1: keys.append(name))
    monkeypatch.setattr(desk, "type_unicode", lambda text, chunk=20: keys.append(("type", text)), raising=False)
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    return desk, keys


def test_a_menu_command_that_cannot_be_pressed_uses_its_shortcut_then_help_search(monkeypatch):
    desk, keys = _menu_desk(monkeypatch, press_ok=False)
    desk.act({"id": "menu", "kind": "menu", "menu_id": "m:1", "label": "File › New Folder", "shortcut": "⇧⌘N",
              "title": "New Folder"}, {"pid": 7})
    assert keys == [("n", ("shift", "command"))]
    keys.clear()
    desk.act({"id": "menu", "kind": "menu", "menu_id": "m:2", "label": "Image › Rotate", "shortcut": "", "title": "Rotate"},
             {"pid": 7})
    assert keys == ["help_search", ("type", "Rotate"), "arrow_down", "enter"]
    desk, keys = _menu_desk(monkeypatch, press_ok=True)
    desk.act({"id": "menu", "kind": "menu", "menu_id": "m:1", "label": "x", "shortcut": "⇧⌘N", "title": "New Folder"}, {"pid": 7})
    assert keys == []  # pressed through AX: no keys


def test_a_menu_fallback_never_types_into_another_app(monkeypatch):
    from spacedive.act import actions

    desk, keys = _menu_desk(monkeypatch, press_ok=False)
    monkeypatch.setattr(actions, "frontmost_pid", lambda: 99)
    with pytest.raises(d.StaleScreen):
        desk.act({"id": "menu", "kind": "menu", "menu_id": "m:1", "label": "x", "shortcut": "⌘S", "title": "Save"}, {"pid": 7})
    assert keys == []


def test_failures_and_unexpected_changes_reach_the_next_decision(monkeypatch):
    st = {"app": "Safari", "pid": 7, "title": "t", "text": "", "fingerprint": "A",
          "actions": [{"id": "e1", "kind": "click", "label": "Save", "role": "button", "node": 3}]}
    a = runner(st)
    a.last_decision = {"decision": {"choice": "e1"}}
    a.desktop.observe.return_value = {**st, "fingerprint": "B"}
    a.stale(d.StaleScreen("Target is covered by another element or window. Observe again."))
    assert a.feedback == ["Save failed: Target is covered by another element or window. Observe again.", loop.REPLAN]
    seen = []

    def post(_url, _key, body):
        seen.append(body)
        crit = body["questions"]["operation"]["criteria"]
        return {"answers": {"operation": {"choice": "DONE", "confidence": 1.0,
                                          "probabilities": {k: float(k == "DONE") for k in crit}}}}

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(policy, "post_json", post)
    policy.choose(a._decision_view(a.state["screen"]), "save", [], text_model=True, vision=False)
    assert seen[0]["state"]["feedback"][-1] == loop.REPLAN
