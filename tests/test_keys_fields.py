"""Keyboard and input on real pages (real-screen gym, Safari): a named field keeps "type X in the search box" on the
screen, the browser's address bar is never the target for a page field, cells are double-clicked to edit, a date
field that refuses typing is clicked, named shortcuts ("with command K") are pressed in the front app, switches are
read and checked by state, and a clear state change counts as done. Fakes only: no screen, no model."""
from __future__ import annotations

import datetime as dt
import threading
import time
from unittest.mock import Mock

import pytest

from spacedive.act import actions, named_keys
from spacedive.act import agent as loop
from spacedive.act import typing as typ
from spacedive.brain import guard, policy, verify
from spacedive.brain.brain import Plan, text_candidates
from spacedive.evals import axjson
from spacedive.see import desktop as d
from spacedive.see.desktop import fingerprint


def plan(utterance, action, **args):
    return Plan(utterance=utterance, action=action, confidence=0.94, args={"addressed": 0.95, "compound": False, **args})


def choice(ids, selected, p=1.0):
    ids = list(ids)
    rest = (1 - p) / max(1, len(ids) - 1)
    return {"choice": selected, "confidence": p, "probabilities": {i: (p if i == selected else rest) for i in ids}}


# ---------------------------------------------------------------- 1. "type X in the search box" stays on the screen


def test_a_named_field_turns_blind_typing_and_web_search_into_a_screen_task():
    u = "type blue running shoes in the search box and press enter"
    typed = guard.reroute(plan(u, "type_text", text="blue running shoes in the search box", submit=True, compound=True))
    assert typed.action == "task" and typed.args["compound"] is False and "text" not in typed.args
    searched = guard.reroute(plan(u, "web_search", engine="google", query="blue running shoes in the search box"))
    assert searched.action == "task"
    # no field named: unchanged (typing at the caret, a Google search)
    assert guard.reroute(plan("type hello world", "type_text", text="hello world")).action == "type_text"
    assert guard.reroute(plan("search for pizza in my area", "web_search", query="pizza")).action == "web_search"
    assert guard.names_field("schreib Hallo ins Suchfeld") and guard.names_field("put 12 in B2")
    assert not guard.names_field("hotels in Bielefeld") and not guard.names_field("type hello in notes")


def test_the_router_keeps_named_fields_and_shortcuts_on_the_desktop():
    from spacedive import router

    asked = []
    chat = lambda *a, **k: asked.append(a) or {"route": "desktop"}  # noqa: E731
    av = {"desktop": "d", "browser": "b", "script": "s"}
    assert router.handle("type blue running shoes in the search box and press enter", available=av, chat=chat) is None
    assert router.handle("open the command palette with command K and go to Settings", available=av, chat=chat) is None
    assert len(asked) == 2  # the phrase rule is a hint: one routing call each confirms the app in front


def test_partials_never_open_google_early_for_a_named_field():
    from spacedive.voice import partials

    p = plan("type blue running shoes in the search box", "web_search", engine="google", query="blue running shoes")
    out = partials.evaluate_partial(p, is_final=False)
    assert out.decision != "early_search" and out.plan.action == "task"


def test_the_payload_without_the_field_is_a_text_candidate():
    assert "blue running shoes" in text_candidates("type blue running shoes in the search box and press enter").values()
    assert "Hallo Welt" in text_candidates("schreib Hallo Welt ins Suchfeld").values()


# ---------------------------------------------------------------- 2. the address bar is browser chrome


def safari(page_children):
    return {"app": "Safari", "pid": 5, "title": "Gym", "window": {"id": "w", "role": "AXWindow", "frame": [0, 0, 1200, 800], "children": [
        {"id": "tb", "role": "AXToolbar", "frame": [0, 0, 1200, 50], "children": [
            {"id": "url", "role": "AXTextField", "desc": "smart search field", "value": "localhost:8000/gym", "frame": [300, 10, 500, 28]},
            {"id": "pm", "role": "AXMenuButton", "desc": "Page Menu", "frame": [820, 10, 30, 28]}]},
        {"id": "web", "role": "AXWebArea", "frame": [0, 50, 1200, 750], "children": page_children}]}}


SEARCH_PAGE = [{"id": "q", "role": "AXTextField", "placeholder": "Search products", "frame": [20, 80, 300, 30]},
               {"id": "go", "role": "AXButton", "title": "Go", "frame": [330, 80, 40, 30]}]
TABLE_PAGE = [{"id": "t", "role": "AXTable", "frame": [20, 80, 300, 120], "children": [
    {"id": "r2", "role": "AXRow", "frame": [20, 110, 300, 30], "children": [
        {"id": "c21", "role": "AXCell", "frame": [20, 110, 150, 30], "children": [{"id": "s1", "role": "AXStaticText", "value": "Pears", "frame": [22, 112, 60, 20]}]},
        {"id": "c22", "role": "AXCell", "selected": False, "frame": [170, 110, 150, 30], "children": [
            {"id": "s2", "role": "AXStaticText", "value": "5", "frame": [172, 112, 20, 20]}]}]}]}]


def test_browser_toolbar_controls_are_marked_and_page_controls_are_not():
    st = axjson.screen_from_json(safari(SEARCH_PAGE), d.Identity(), [])
    by = {a["label"]: a for a in st["actions"] if a["kind"] == "fill"}
    assert by["smart search field"].get("chrome") is True and "chrome" not in by["Search products"]
    assert next(a for a in st["actions"] if a["label"] == "Page Menu")["chrome"] is True
    plain = axjson.screen_from_json({"app": "Notes", "pid": 1, "title": "n", "window": {"id": "w", "role": "AXWindow", "frame": [0, 0, 800, 600],
                                     "children": [{"id": "f", "role": "AXTextField", "desc": "Search", "frame": [10, 10, 200, 24]}]}}, d.Identity(), [])
    assert not any(a.get("chrome") for a in plain["actions"])  # no web page shown: nothing is chrome


def test_a_page_goal_never_types_into_the_address_bar():
    st = axjson.screen_from_json(safari(SEARCH_PAGE), d.Identity(), [])
    fills = lambda goal, s=st: {a["label"] for a in policy.page_first(s["actions"], goal, s) if a["kind"] == "fill"}  # noqa: E731
    assert fills("type blue running shoes in the search box and press enter") == {"Search products"}
    assert fills("search for socks") == {"Search products"}  # the page has its own field
    assert "smart search field" in fills("go to wikipedia.org")  # a site: the address bar is the way
    cells = axjson.screen_from_json(safari(TABLE_PAGE), d.Identity(), [])
    assert fills("change the pears quantity to 12", cells) == set()  # a value edit on the page, even before the cell opens
    assert "smart search field" in fills("go to youtube", cells)  # a place this page does not show


def test_the_decision_offers_page_fields_and_labels_toolbar_controls(monkeypatch):
    st = axjson.screen_from_json(safari(SEARCH_PAGE), d.Identity(), [])
    seen = []

    def post(_url, _key, body):
        seen.append(body)
        q = body["questions"]
        return {"answers": {"operation": choice(q["operation"]["criteria"], "TYPE_TEXT"),
                            "type_text_target": choice(q["type_text_target"]["criteria"], next(iter(q["type_text_target"]["criteria"])))}}

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(policy, "post_json", post)
    policy.choose(st, "type blue running shoes in the search box and press enter", [], text_model=True, vision=False)
    crit = seen[0]["questions"]["type_text_target"]["criteria"]
    assert [c["element"].split("] ")[1] for c in crit.values()] == ["Search products"]
    menu = next(e for e in seen[0]["state"]["elements"] if e["label"] == "Page Menu")
    assert menu["place"] == policy.CHROME_PLACE


# ---------------------------------------------------------------- agent fixture


@pytest.fixture
def runner():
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
    a.desktop = Mock(fresh=Mock(return_value=True))
    a.state = {"decision": None, "history": [], "decisions": [], "status": "ready", "started_at": time.perf_counter(),
               "record": False, "text_calls": []}
    return a


def page(actions, text="", app="Safari"):
    st = {"app": app, "pid": 5, "title": "Gym", "url": "", "text": text, "actions": [*actions,
          {"id": "wait", "kind": "wait", "label": "Wait"}, {"id": "key:enter", "kind": "key", "label": "press enter", "key": "enter"}],
          "marker": [5, "Gym", []], "page_key": [5, "Gym", []], "guards": {}}
    st["fingerprint"] = fingerprint(st)
    return st


def use(runner, st, goal):
    runner.goal_text = goal
    runner.state.update(screen=st, goal=goal)
    runner.desktop.observe = Mock(return_value=st)


def dec(operation, choice_id, **kw):
    return {"choice": choice_id, "operation": operation, "target": kw.pop("target", None), "confidence": 0.9,
            "probabilities": {choice_id: 0.9}, "latency_ms": 5, "usage": {}, "selected_text": kw.pop("selected_text", None),
            "batch": [], **kw}


def act(runner):
    runner.command("predict")
    return runner.command("act", {"fingerprint": runner.state["screen"]["fingerprint"]})


# ---------------------------------------------------------------- 3. edit a cell


CELL = {"id": "e1", "kind": "click", "label": "5", "role": "cell", "selected": "false", "node": 22}


def test_a_cell_clicked_once_for_an_edit_is_double_clicked_next(runner, monkeypatch):
    use(runner, page([CELL]), "change the pears quantity to 12")
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("CLICK", "e1", target="1"))
    act(runner)
    assert runner.desktop.act.call_args[0][0]["kind"] == "click"  # first: a plain click
    runner.last_decision = None
    act(runner)
    sent = runner.desktop.act.call_args[0][0]
    assert sent["kind"] == "double_click" and runner.state["history"][-1]["action"] == "Double-click 5"


def test_a_button_or_a_non_edit_goal_is_never_double_clicked_by_itself(runner, monkeypatch):
    use(runner, page([{**CELL, "role": "button", "label": "Save"}]), "change the title to Hello")
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("CLICK", "e1", target="1"))
    act(runner)
    runner.last_decision = None
    act(runner)
    assert runner.desktop.act.call_args[0][0]["kind"] == "click"
    use(runner, page([CELL]), "open the pears row")
    runner.state["history"].clear()
    for _ in range(2):
        runner.last_decision = None
        act(runner)
    assert runner.desktop.act.call_args[0][0]["kind"] == "click"


def test_an_edit_replaces_the_value_even_in_a_multiline_cell():
    assert typ.plan("change the pears quantity to 12", "AXTextArea", "5", "12").mode == "replace"
    assert typ.plan("set the delivery date to the 24th", "AXTextArea", "x", "2026-12-24").mode == "replace"
    assert typ.plan("set up the agenda and add item two", "AXTextArea", "item one", "item two").mode == "insert"


# ---------------------------------------------------------------- 4. date fields


def test_a_named_day_becomes_date_candidates_in_field_formats():
    today = dt.date(2026, 12, 15)
    assert policy.date_values("set delivery date to the 24th", today)[:2] == ["2026-12-24", "12/24/2026"]
    assert policy.date_values("pick December 24 as the delivery date", today)[0] == "2026-12-24"
    assert policy.date_values("book it for the 3rd", today)[0] == "2027-01-03"  # passed this month: next month
    assert policy.date_values("change the pears quantity to 12", today) == []
    monkeypatch_today = policy.date_values("set delivery date to the 24th")
    assert monkeypatch_today and monkeypatch_today[0].endswith("-24")


def test_a_field_that_refuses_typing_is_not_offered_again_and_the_run_goes_on(runner, monkeypatch):
    field = {"id": "e1", "kind": "fill", "label": "Delivery date", "role": "textfield", "value": "", "node": 7}
    focus = {**field, "id": "e2", "kind": "click", "label": "Focus Delivery date"}
    use(runner, page([field, focus]), "set delivery date to the 24th")
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("TYPE_TEXT", "e1", target="1", selected_text="2026-12-24"))
    runner.desktop.act.side_effect = RuntimeError("Typing failed for the observed field")
    act(runner)
    assert runner.state["status"] == "ready" and "did not work" in runner.state["history"][-1]["action"]
    view = runner._decision_view(runner.state["screen"])
    assert "fill:Delivery date" in view["avoid"]  # typing is not offered again; clicking the field (its picker) is
    labels = {(a["kind"], a["label"]) for a in view["actions"] if f"{a['kind']}:{a['label']}" not in view["avoid"]}
    assert ("click", "Focus Delivery date") in labels


def test_no_writable_value_does_not_crash_the_run(runner, monkeypatch):
    field = {"id": "e1", "kind": "fill", "label": "Type a command", "role": "textfield", "value": "", "node": 7}
    use(runner, page([field]), "open the command palette and go to Settings")
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("TYPE_TEXT", "e1", target="1"))

    def nothing(_ctx):
        raise ValueError("Text helper returned no valid field value; nothing typed.")

    monkeypatch.setattr(loop, "field_text", nothing)
    act(runner)
    assert runner.state["status"] == "ready" and not runner.desktop.act.called


# ---------------------------------------------------------------- 5. named shortcuts


def test_named_shortcuts_are_parsed_and_ordinary_words_are_not():
    c = named_keys.find("open the command palette with command K and go to Settings")
    assert (c.key, c.mods, c.label) == ("k", ("command",), "⌘K")
    assert named_keys.find("press cmd+shift+p").label == "⇧⌘P"
    assert named_keys.find("drück Strg+K").mods == ("control",)
    assert named_keys.find("hit control c").label == "⌃C"
    assert named_keys.find("⌘K").spec == "cmd+k"
    for text in ("pick option 2", "shift 3 to Friday", "open control center", "command line tools", "turn on email notifications"):
        assert named_keys.find(text) is None, text
    assert named_keys.only_keys("press command K") and named_keys.only_keys("⌘K bitte")
    assert not named_keys.only_keys("open the command palette with command K and go to Settings")


def test_a_named_shortcut_is_one_screen_task_never_spotlight_or_an_app():
    u = "open the command palette with command K and go to Settings"
    p = guard.reroute(plan(u, "task", compound=True))
    assert p.action == "task" and p.args["compound"] is False  # never split into "spotlight" + "open System Settings"
    only = guard.reroute(plan("press command K", "shortcut", shortcut="spotlight"))
    assert only.action == "shortcut" and only.args["combo"] == ("k", ["command"])


def test_press_command_k_alone_presses_exactly_those_keys(monkeypatch):
    from spacedive import main as jmain

    pressed, scripts = [], []
    monkeypatch.setattr(actions, "frontmost_app", lambda: "Finder")  # a locked Mac has loginwindow in front (read-only)
    monkeypatch.setattr(actions, "press_keys", lambda k, m, times=1: pressed.append((k, list(m))))
    reply = jmain.execute(plan("press command K", "shortcut", shortcut="spotlight"))
    assert pressed == [("k", ["command"])] and reply == "⌘K"
    monkeypatch.undo()
    monkeypatch.setattr(actions, "_osascript", lambda s: scripts.append(s))
    actions.press_keys("k", ["command"])
    assert 'keystroke "k" using {command down}' in scripts[0]


def test_the_agent_presses_the_named_shortcut_first_then_decides(runner, monkeypatch):
    goal = "open the command palette with command K and go to Settings"
    st = loop._with_named_keys(page([{"id": "e1", "kind": "click", "label": "Gym", "role": "link", "node": 3}]), goal)
    assert loop._with_named_keys(st, goal)["actions"] == st["actions"]  # offered once
    use(runner, st, goal)
    runner.keys_tried = False
    asked = []
    monkeypatch.setattr(loop, "choose", lambda *a, **k: asked.append(1) or dec("DONE", "DONE"))
    act(runner)
    sent = runner.desktop.act.call_args[0][0]
    assert sent["combo"] == ("k", ["command"]) and not asked  # no model call for the step the user spelled out
    assert runner.state["history"][-1]["operation"] == "PRESS_KEY"


def test_a_shortcut_for_a_later_step_is_only_offered(runner, monkeypatch):
    goal = "write hello and then press command S"
    use(runner, loop._with_named_keys(page([]), goal), goal)
    runner.keys_tried = False
    assert runner._direct_keys(runner.state["screen"]) is None
    assert any(a.get("id") == "key:cmd+s" for a in runner.state["screen"]["actions"])


def test_settings_is_a_candidate_for_the_palette_field():
    assert "Settings" in policy.text_candidates("open the command palette with command K and go to Settings").values()


# ---------------------------------------------------------------- 6. switches


def test_switches_and_bare_web_toggles_are_actionable_with_their_state():
    tree = {"app": "Safari", "pid": 5, "title": "Prefs", "window": {"id": "w", "role": "AXWindow", "frame": [0, 0, 1000, 700], "children": [
        {"id": "web", "role": "AXWebArea", "frame": [0, 50, 1000, 650], "children": [
            {"id": "s1", "role": "AXCheckBox", "subrole": "AXSwitch", "title": "Email notifications", "value": "0", "frame": [20, 80, 40, 22]},
            {"id": "p", "role": "AXGroup", "frame": [20, 120, 400, 30], "children": [
                {"id": "sp", "role": "AXGroup", "role_desc": "group", "frame": [20, 124, 40, 22]},
                {"id": "t", "role": "AXStaticText", "value": "Dark mode", "frame": [70, 124, 100, 22]}]},
            {"id": "dot", "role": "AXGroup", "role_desc": "group", "frame": [500, 300, 20, 20]}]}]}}
    st = axjson.screen_from_json(tree, d.Identity(), [])
    sw = next(a for a in st["actions"] if a["label"] == "Email notifications")
    assert sw["checked"] == "false" and sw["subrole"] == "Switch"
    labels = [a["label"] for a in st["actions"] if a["kind"] == "click"]
    assert "group in “Dark mode”" in labels  # an unnamed switch drawn by the page, next to its label
    assert labels.count("group") == 0  # an unnamed dot with no label nearby is not offered


def test_a_switch_in_the_asked_state_after_the_click_is_done_without_a_model():
    hist = [{"action": "Email notifications", "kind": "click", "screen_changed": True}]
    on = page([{"id": "e1", "kind": "click", "label": "Email notifications", "role": "checkbox", "checked": "true", "node": 1},
               {"id": "e2", "kind": "click", "label": "Dark mode", "role": "checkbox", "checked": "false", "node": 2}])
    assert verify.evident(on, "turn on email notifications", hist)
    assert verify.evident(on, "turn off email notifications", hist) is None
    assert verify.evident(on, "turn on dark mode", hist) is None  # not clicked, not on
    off = page([{"id": "e1", "kind": "click", "label": "Email notifications", "role": "checkbox", "checked": "false", "node": 1}])
    assert verify.evident(off, "turn on email notifications", hist) is None


# ---------------------------------------------------------------- 7. the done check


def test_a_typed_value_that_shows_and_was_submitted_counts_as_done():
    goal = "type blue running shoes in the search box and press enter"
    typed = {"action": "Search products", "kind": "fill", "text": "blue running shoes", "screen_changed": True}
    entered = {"action": "press enter", "kind": "key", "choice": "key:enter", "screen_changed": True}
    st = page([], text="Results for blue running shoes")
    assert verify.evident(st, goal, [typed, entered])
    assert verify.evident(st, goal, [typed]) is None  # asked to press enter: not yet
    cell = page([], text="Pears\n12")
    assert verify.evident(cell, "change the pears quantity to 12", [{**typed, "action": "text field in Pears", "text": "12"}])
    bar = page([{"id": "e1", "kind": "fill", "label": "smart search field", "value": "12", "chrome": True, "node": 1}])
    assert verify.evident(bar, "change the pears quantity to 12", [{**typed, "action": "smart search field", "text": "12"}]) is None


def test_done_check_trusts_a_clear_state_change_without_a_model(runner, monkeypatch):
    assert verify.THRESHOLD == 0.5 and "expected effect" in verify.RULES
    monkeypatch.setenv("SPACEDIVE_VERIFY_DONE", "on")
    st = page([{"id": "e1", "kind": "click", "label": "Email notifications", "role": "checkbox", "checked": "true", "node": 1}])
    use(runner, st, "turn on email notifications")
    runner.state["history"].append({"action": "Email notifications", "kind": "click", "screen_changed": True, "step": 1})
    runner.early_checked = 1  # the done check after DONE, not the early one
    asked = []
    monkeypatch.setattr(verify, "done_probability", lambda *a, **k: asked.append(1) or {"p": 0.1, "latency_ms": 1, "usage": {}})
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("DONE", "DONE"))
    act(runner)
    assert runner.state["status"] == "done" and not asked


# ---------------------------------------------------------------- typing order: focus, insert, value, keys to the front app


class FakeField:
    """One text element: which attributes it takes, what it holds, what happened to it."""

    def __init__(self, value="", *, focus=True, insert=True, set_value=True, insert_lands=True):
        self.value, self.focus_ok, self.insert_ok, self.value_ok, self.insert_lands = value, focus, insert, set_value, insert_lands
        self.sel = (len(value), 0)
        self.log = []

    def field(self):
        def get(a):
            return self.value if a == "AXValue" else None

        def settable(a):
            return {"AXSelectedText": self.insert_ok, "AXValue": self.value_ok}.get(a, True)

        def set_(a, v):
            self.log.append(a)
            if a == "AXFocused":
                return self.focus_ok
            if a == "AXSelectedText" and self.insert_ok:
                if self.insert_lands:
                    s, n = self.sel
                    self.value = self.value[:s] + v + self.value[s + n:]
                return True
            if a == "AXValue" and self.value_ok:
                self.value = v
                return True
            return False

        def select(s, n):
            self.sel = (s, n)
            return True

        return typ.Field(get=get, settable=settable, set=set_, selected=lambda: self.sel[1], select=select)


def type_(f, text="milk", goal="search for milk", role="AXTextField", front=7, **kw):
    sent = []
    how = typ.type_into(None, text, goal=goal, role=role, pid=7, field=f.field(), front=lambda: front,
                        keys=lambda t, replace, pid: sent.append((t, replace)), **kw)
    return how, sent


def test_typing_focuses_then_inserts_at_the_caret_and_checks():
    f = FakeField("old query")
    how, sent = type_(f)
    assert how == "placed" and f.value == "milk" and f.log[0] == "AXFocused" and not sent  # one-line field: replaced
    notes = FakeField("Todo\n- milk")
    how, _ = type_(notes, "- bread", goal="add bread to my todo", role="AXTextArea")
    assert how == "placed" and notes.value == "Todo\n- milk\n- bread"  # caret at the end of a multi-line editor


def test_typing_falls_back_to_the_whole_value_then_keys_only_to_the_app_in_front():
    f = FakeField("", insert=False)
    assert type_(f)[0] == "set-value" and f.value == "milk"
    f = FakeField("", insert=True, insert_lands=False, set_value=False)  # web field: AX writes are ignored
    how, sent = type_(f)
    assert how == "keys" and sent == [("milk", False)]
    clicks = []
    f = FakeField("", insert=False, set_value=False)
    with pytest.raises(typ.NotInFront, match="is not in front, so the keys would land somewhere else"):  # another app in front: clicked once, still not in front, nothing typed
        typ.type_into(None, "milk", goal="g", role="AXTextField", pid=7, field=f.field(), front=lambda: 99,
                      keys=lambda *a: pytest.fail("keys sent to another app"), click=lambda: clicks.append(1))
    assert clicks == [1]


def test_a_field_that_refuses_focus_is_clicked_first_and_not_twice():
    clicks, fronts = [], iter([99, 7, 7, 7])
    f = FakeField("", focus=False, insert=False, set_value=False)
    how = typ.type_into(None, "milk", goal="g", role="AXTextField", pid=7, field=f.field(), front=lambda: next(fronts),
                        keys=lambda *a: None, click=lambda: clicks.append(1))
    assert how == "keys" and clicks == [1]
    assert typ.front_within(7, front=lambda: 7) and not typ.front_within(7, grace=0.05, front=lambda: 1, sleep=lambda s: None)


# ---------------------------------------------------------------- done check: app check, early done


def test_done_after_opening_an_app_that_is_not_in_front_is_refused_with_feedback(runner, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_VERIFY_DONE", "on")
    use(runner, page([], app="Safari"), "open Notes")
    runner.state["history"].append({"action": "Notes", "kind": "open_app", "operation": "OPEN_APP", "screen_changed": True})
    monkeypatch.setattr(verify, "done_probability", lambda *a, **k: pytest.fail("no model call needed"))
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("DONE", "DONE"))
    runner.early_checked = 1  # no early check for this step
    act(runner)
    assert runner.state["status"] == "ready" and '"Notes" is not in front' in runner.state["history"][-1]["action"]
    assert verify.same_app("Chrome", "Google Chrome") and verify.same_app("Downloads", "Finder")


def test_early_done_ends_the_run_while_the_next_decision_is_dropped(runner, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_VERIFY_DONE", "on")
    use(runner, page([CELL]), "change the pears quantity to 12")
    runner.state["history"].append({"action": "press enter", "kind": "key", "screen_changed": True, "step": 1})
    effects = []
    monkeypatch.setattr(verify, "done_probability",
                        lambda s, g, h, post=None, effect=verify.WHOLE_TASK: effects.append(effect) or {"p": 0.9, "latency_ms": 1, "usage": {}})
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("CLICK", "e1", target="1"))
    act(runner)
    assert runner.state["status"] == "done" and not runner.desktop.act.called and effects == [verify.WHOLE_TASK]


def test_early_done_below_its_threshold_lets_the_decision_run(runner, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_VERIFY_DONE", "on")
    use(runner, page([CELL]), "change the pears quantity to 12")
    runner.state["history"].append({"action": "5", "kind": "click", "screen_changed": True, "step": 1})
    monkeypatch.setattr(verify, "done_probability", lambda *a, **k: {"p": 0.6, "latency_ms": 1, "usage": {}})
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("CLICK", "e1", target="1"))
    act(runner)
    assert runner.desktop.act.called and runner.state["status"] != "done"


# ---------------------------------------------------------------- shortcuts the decision knows


def test_mac_shortcut_rules_and_keys_are_offered():
    from spacedive.modes import questions

    assert "never Spotlight" in questions.KEY_TARGET and "never Spotlight" in questions.NEXT_ACTION
    for k in ("address_bar", "new_tab", "open_file", "settings", "help_search", "save"):
        assert k in d.KEYS and k in actions.SHORTCUTS
    assert actions.SHORTCUTS["settings"] == (",", ["command"])
