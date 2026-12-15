"""The general desktop loop beyond its demos: typing into any field, menu commands with shortcuts, right/double
click, the done check, dialogs, text read from the screen, and the eval harness itself. Fakes only, no paid API;
the browser tests need agent-browser (headless, nothing on the real screen)."""
from __future__ import annotations

import os
import threading
import time
from unittest.mock import Mock

import pytest

from spacedive.act import agent as loop
from spacedive.act import typing as typ
from spacedive.brain import policy, verify
from spacedive.evals import axjson
from spacedive.see import desktop as d
from spacedive.see import menus
from spacedive.see.desktop import fingerprint


# ---------------------------------------------------------------- typing


def test_typing_inserts_at_the_end_of_a_multiline_editor_and_keeps_its_text():
    p = typ.plan("Add the line Call the dentist to my Todo note", "AXTextArea", "Todo\n- milk\n- bread", "Call the dentist")
    assert p.mode == "insert" and p.at_end and p.text == "\nCall the dentist"
    assert p.expect == "Todo\n- milk\n- bread\nCall the dentist"


def test_typing_replaces_one_line_fields_empty_fields_and_when_asked():
    assert typ.plan("search for milk", "AXTextField", "old query", "milk").mode == "replace"
    assert typ.plan("write hello", "AXTextArea", "", "hello").mode == "replace"
    assert typ.plan("Replace the text with Hello world", "AXTextArea", "Lorem ipsum", "Hello world").mode == "replace"
    # a selection is typed over, like a person typing: Finder's rename field selects the name
    p = typ.plan("rename it", "AXTextArea", "draft", "final", selected=5)
    assert p.mode == "insert" and not p.at_end


def test_typing_checks_that_the_text_landed():
    p = typ.plan("add more", "AXTextArea", "a", "b")
    assert typ.landed("a", "a\nb", p) and not typ.landed("a", "a", p)
    r = typ.plan("x", "AXTextField", "", "milk")
    assert typ.landed("", "milk", r) and not typ.landed("", "milkshake and more", r)


# ---------------------------------------------------------------- menus and shortcuts

ITEMS = [
    {"id": "menu:1", "path": "File › New Folder", "title": "New Folder", "shortcut": "⇧⌘N", "enabled": True},
    {"id": "menu:2", "path": "File › Move to Trash", "title": "Move to Trash", "shortcut": "⌘⌫", "enabled": True},
    {"id": "menu:3", "path": "Edit › Undo", "title": "Undo", "shortcut": "⌘Z", "enabled": True},
    {"id": "menu:4", "path": "View › Sort By › Size", "title": "Size", "shortcut": "", "enabled": True},
    {"id": "menu:5", "path": "Window › Zoom", "title": "Zoom", "shortcut": "", "enabled": True},
    {"id": "menu:6", "path": "File › Rename", "title": "Rename", "shortcut": "", "enabled": False},
]


def test_menu_commands_are_ranked_by_what_the_goal_means():
    assert menus.rank("delete old.zip", ITEMS)[0]["title"] == "Move to Trash"
    assert menus.rank("make a new folder called Invoices", ITEMS)[0]["title"] == "New Folder"
    assert menus.rank("sort the files by size", ITEMS)[0]["title"] == "Size"
    assert all(it["enabled"] for it in menus.rank("rename the file", ITEMS))  # disabled items are never offered
    assert menus.label(ITEMS[0]) == "File › New Folder (⇧⌘N)"


def test_menu_shortcut_text_and_risky_commands():
    assert menus.shortcut_text("n", 1) == "⇧⌘N" and menus.shortcut_text("q", 0) == "⌘Q"
    assert menus.shortcut_text(None, 0, 8) == "⌘⌫" and menus.shortcut_text("x", 8) == "X"
    assert menus.risky_shortcut("⌘⌫", "File › Move to Trash") == " (delete)"
    assert menus.risky_shortcut("⌘Q", "Mail › Quit Mail") == " (quit: confirm)"
    from spacedive import broker

    assert broker.RISKY.search("Move to Trash (delete)") and broker.RISKY.search("Quit Mail (quit: confirm)")


def test_common_shortcuts_are_in_the_action_space():
    for k in ("copy", "paste", "undo", "select_all", "save", "find", "new", "help_search", "arrow_left", "space"):
        assert k in d.KEYS
        from spacedive.act import actions

        assert k in actions.SHORTCUTS


def screen(menu=None, dialog=None):
    state = {
        "app": "Finder", "pid": 1, "title": "Documents", "url": "", "text": "Documents",
        "actions": [
            {"id": "e1", "kind": "click", "label": "old.zip", "role": "row", "selected": "false", "node": 10},
            {"id": "e2", "kind": "click", "label": "Back", "role": "button", "node": 20},
            {"id": "wait", "kind": "wait", "label": "Wait"},
            {"id": "key:enter", "kind": "key", "label": "press enter", "key": "enter"},
        ],
        "marker": [1, "Documents", []], "page_key": [1, "Documents", []], "guards": {},
    }
    if menu is not None:
        state["menu"] = menu
    if dialog:
        state["dialog"] = dialog
    state["fingerprint"] = fingerprint(state)
    return state


def choice(ids, selected, p=1.0):
    ids = list(ids)
    rest = (1 - p) / max(1, len(ids) - 1)
    return {"choice": selected, "confidence": p, "probabilities": {i: (p if i == selected else rest) for i in ids}}


def test_policy_offers_menu_commands_and_returns_the_item(monkeypatch):
    seen = []

    def post(_url, _key, body):
        seen.append(body)
        q = body["questions"]
        return {"answers": {"operation": choice(q["operation"]["criteria"], "MENU"),
                            "menu_target": choice(q["menu_target"]["criteria"], "menu:2")}}

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(policy, "post_json", post)
    out = policy.choose(screen(ITEMS), "delete old.zip", [], text_model=True, vision=False)
    assert out["operation"] == "MENU" and out["menu"]["path"] == "File › Move to Trash"
    crit = seen[0]["questions"]["menu_target"]["criteria"]
    assert crit["menu:2"] == "File › Move to Trash (⌘⌫)" and "menu:6" not in crit


def test_click_kind_head_picks_right_and_double_click_only_when_sure(monkeypatch):
    def post_with(kind, p):
        def post(_url, _key, body):
            q = body["questions"]
            return {"answers": {"operation": choice(q["operation"]["criteria"], "CLICK"),
                                "click_target": choice(q["click_target"]["criteria"], "1"),
                                "click_kind": choice(q["click_kind"]["criteria"], kind, p)}}
        return post

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(policy, "post_json", post_with("right", 0.9))
    assert policy.choose(screen(), "move old.zip to Projects", [], text_model=True, vision=False)["click_kind"] == "right"
    monkeypatch.setattr(policy, "post_json", post_with("double", 0.4))
    assert policy.choose(screen(), "open old.zip", [], text_model=True, vision=False)["click_kind"] == "single"


def test_open_dialog_reaches_the_decision(monkeypatch):
    seen = []

    def post(_url, _key, body):
        seen.append(body)
        return {"answers": {"operation": choice(body["questions"]["operation"]["criteria"], "DONE")}}

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(policy, "post_json", post)
    policy.choose(screen(dialog="Save changes? · Don't Save · Save"), "x", [], text_model=True, vision=False)
    assert seen[0]["state"]["screen"]["open_dialog"].startswith("Save changes?")


def test_sheet_in_an_ax_tree_is_reported_as_open_dialog():
    tree = {"app": "TextEdit", "pid": 7, "title": "Untitled", "window": {"id": "w", "role": "AXWindow", "frame": [0, 0, 800, 600], "children": [
        {"id": "s", "role": "AXSheet", "frame": [200, 40, 400, 200], "children": [
            {"id": "t", "role": "AXStaticText", "value": "Do you want to save the changes?", "frame": [210, 50, 300, 20]},
            {"id": "b", "role": "AXButton", "title": "Save", "frame": [500, 200, 60, 24]}]}]}}
    st = axjson.screen_from_json(tree, d.Identity(), ["Finder"])
    assert "save the changes" in st["dialog"] and any(a["label"] == "Save" for a in st["actions"])


# ---------------------------------------------------------------- agent: menu, click kinds, done check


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
    p = screen(ITEMS)
    a.desktop = Mock(fresh=Mock(return_value=True), observe=Mock(return_value=p))
    a.state = {"screen": p, "decision": None, "goal": "delete old.zip", "history": [], "decisions": [], "status": "ready",
               "started_at": time.perf_counter(), "record": False, "text_calls": []}
    return a


def dec(operation, choice_id, **kw):
    return {"choice": choice_id, "operation": operation, "target": kw.pop("target", None), "confidence": 0.9,
            "probabilities": {choice_id: 0.9}, "latency_ms": 5, "usage": {}, "selected_text": None, "batch": [], **kw}


def act(runner):
    runner.command("predict")
    return runner.command("act", {"fingerprint": runner.state["screen"]["fingerprint"]})


def test_agent_runs_a_menu_command_through_the_desktop(runner, monkeypatch):
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("MENU", "MENU", target="menu:2", menu=ITEMS[1]))
    act(runner)
    sent = runner.desktop.act.call_args[0][0]
    assert sent["kind"] == "menu" and sent["menu_id"] == "menu:2" and runner.state["history"][-1]["operation"] == "MENU"


def test_buddy_flies_to_the_menu_before_a_menu_command(runner, monkeypatch):
    from spacedive.pointer import buddy

    flown = []
    monkeypatch.setattr(buddy, "get", lambda: Mock(fly_before_act=lambda a, v: flown.append(a)))
    item = {**ITEMS[1], "rect": {"x": 120.0, "y": 0.0, "w": 40.0, "h": 24.0}}
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("MENU", "MENU", target="menu:2", menu=item))
    act(runner)
    assert flown and flown[0]["rect"]["x"] == 120.0


def test_agent_turns_a_click_into_a_right_or_double_click(runner, monkeypatch):
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("CLICK", "e1", target="1", click_kind="right"))
    act(runner)
    assert runner.desktop.act.call_args[0][0]["kind"] == "right_click"
    runner.last_decision = None
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("CLICK", "e1", target="1", click_kind="double"))
    act(runner)
    assert runner.desktop.act.call_args[0][0]["kind"] == "double_click"


def test_done_needs_a_yes_from_the_done_check(runner, monkeypatch):
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("DONE", "DONE"))
    monkeypatch.setattr(verify, "done_probability", lambda *a, **k: {"p": 0.9, "latency_ms": 1, "usage": {}})
    act(runner)
    assert runner.state["status"] == "done"


def test_unsure_done_goes_on_with_feedback_then_ends_unverified_out_of_steps(runner, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_VERIFY_DONE", "on")
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("DONE", "DONE"))
    monkeypatch.setattr(verify, "done_probability", lambda *a, **k: {"p": 0.1, "latency_ms": 1, "usage": {}})
    act(runner)
    assert runner.state["status"] == "ready" and runner.state["history"][-1]["kind"] == "verify"
    assert "not done yet (p=0.10)" in runner.state["history"][-1]["action"]
    act(runner)  # still unsure: go on while steps are left
    assert runner.state["status"] == "ready"
    runner.state["history"].extend([{"kind": "click", "action": "x"}] * (loop.MAX_STEPS - len(runner.state["history"])))
    act(runner)
    assert runner.state["status"] == "unverified"


def test_no_verdict_ends_unverified_never_a_repeat(runner, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_VERIFY_DONE", "on")
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("DONE", "DONE"))
    monkeypatch.setattr(verify, "done_probability", lambda *a, **k: {"p": None, "latency_ms": 1, "usage": {}})
    act(runner)
    assert runner.state["status"] == "unverified"


def test_done_check_failure_keeps_the_decision(runner, monkeypatch):
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("DONE", "DONE"))
    monkeypatch.setattr(verify, "done_probability", lambda *a, **k: {"p": None, "latency_ms": 1, "usage": {}})
    act(runner)
    assert runner.state["status"] == "done"


def test_verify_question_is_one_yes_no_about_the_after_screen():
    b = verify.body(screen(), "delete old.zip", [{"action": "Move to Trash", "kind": "menu", "text": None, "screen_changed": True}])
    assert list(b["questions"]) == ["done"] and b["questions"]["done"]["type"] == "noul"
    assert b["state"]["elements"][0]["label"] == "old.zip"


# ---------------------------------------------------------------- text read from the screen


def test_compose_is_offered_when_no_goal_span_fits(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.delenv("TEXT_MODEL_API_KEY", raising=False)
    seen = []
    st = screen()
    st["actions"].insert(0, {"id": "e0", "kind": "fill", "label": "Note", "role": "textarea", "value": "", "node": 5})
    st["fingerprint"] = fingerprint(st)

    def post(_url, _key, body):
        seen.append(body)
        q = body["questions"]
        return {"answers": {"operation": choice(q["operation"]["criteria"], "TYPE_TEXT"),
                            "type_text_target": choice(q["type_text_target"]["criteria"], "1"),
                            "text_value": choice(q["text_value"]["criteria"], "compose")}}

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(policy, "post_json", post)
    out = policy.choose(st, "copy Ana's phone number into a new note", [], text_model=False, vision=False)
    assert "compose" in seen[0]["questions"]["text_value"]["criteria"] and out["selected_text"] is None


def test_compose_writes_with_the_openrouter_model_when_no_text_helper(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.delenv("TEXT_MODEL_API_KEY", raising=False)
    calls = []

    def post(url, key, body):
        calls.append((url, body["model"]))
        return {"choices": [{"message": {"content": '{"text": "+41 79 555 12 34"}'}}], "usage": {}}

    monkeypatch.setattr(policy, "post_json", post)
    text, meta = policy.field_text({"goal": "g", "field": {}, "screen": {}, "recent_actions": []})
    assert text == "+41 79 555 12 34" and calls[0][0].endswith("/chat/completions")


# ---------------------------------------------------------------- eval harness (headless browser)

from spacedive.evals.browser import agent_browser  # noqa: E402

needs_browser = pytest.mark.skipif(agent_browser() is None, reason="agent-browser not installed")


@pytest.fixture(scope="module")
def desk():
    from spacedive.evals.run import PAGES
    from spacedive.evals.webdesk import WebDesk

    w = WebDesk(f"file://{PAGES / 'mail.html'}", session=f"spacedive-test-eval-{os.getpid()}")
    yield w
    w.shutdown()


@needs_browser
def test_eval_page_looks_like_a_native_app(desk):
    s = desk.observe()
    labels = [a["label"] for a in s["actions"]]
    assert s["app"] == "Mail" and "New Message" in labels and "Search" in labels
    assert any(m["path"] == "Message › Reply" and m["shortcut"] == "⌘R" for m in s["menu"])


@needs_browser
def test_eval_right_click_opens_a_context_menu_the_next_look_reads(desk):
    from spacedive.evals.run import PAGES

    desk.open(f"file://{PAGES / 'mail.html'}")
    s = desk.observe()
    row = next(a for a in s["actions"] if "Lisa Chen" in a["label"])
    desk.act({**row, "kind": "right_click"}, s)
    s2 = desk.observe()
    assert any(a.get("role") == "menuitem" and a["label"] == "Move to" for a in s2["actions"])


@needs_browser
def test_eval_typing_appends_to_a_rich_editor_and_menu_commands_run(desk):
    from spacedive.evals.run import PAGES

    desk.open(f"file://{PAGES / 'mail.html'}")
    s = desk.observe()
    new = next(m for m in s["menu"] if m["path"] == "File › New Message")
    desk.act({"id": "menu", "kind": "menu", "menu_id": new["id"], "label": "x"}, s)
    s = desk.observe()
    body = next(a for a in s["actions"] if a["kind"] == "fill" and a["label"] == "Message body")
    desk.goal_hint = "write hello"
    desk.act(body, s, text="Hello")
    s = desk.observe()
    body = next(a for a in s["actions"] if a["kind"] == "fill" and a["label"] == "Message body")
    desk.goal_hint = "add the line Bye"
    desk.act(body, s, text="Bye")
    assert desk.js("document.querySelector('#body').innerText").strip().splitlines() == ["Hello", "Bye"]


# ---------------------------------------------------------------- what the table offers


def test_password_sliders_and_labelled_items_are_actionable():
    tree = {"app": "Music", "pid": 9, "title": "Music", "window": {"id": "w", "role": "AXWindow", "frame": [0, 0, 1000, 700], "children": [
        {"id": "pw", "role": "AXTextField", "subrole": "AXSecureTextField", "desc": "Password", "value": "", "frame": [10, 10, 200, 24]},
        {"id": "vol", "role": "AXSlider", "desc": "Volume", "value": "50", "frame": [10, 50, 200, 20]},
        {"id": "clip", "role": "AXGroup", "desc": "Clip: Beach 0:05-0:12", "frame": [10, 100, 120, 60]},
        {"id": "big", "role": "AXGroup", "desc": "Timeline", "frame": [0, 90, 1000, 500], "children": [
            {"id": "b", "role": "AXButton", "title": "Play", "frame": [10, 600, 50, 20]}]},
        {"id": "plain", "role": "AXGroup", "frame": [300, 10, 50, 50]}]}}
    st = axjson.screen_from_json(tree, d.Identity(), [])
    kinds = {(a["label"], a["kind"]) for a in st["actions"] if a["kind"] in ("click", "fill")}
    assert ("Password", "fill") in kinds and ("Volume", "fill") in kinds
    assert ("Clip: Beach 0:05-0:12", "click") in kinds
    assert not any(lbl == "Timeline" for lbl, _ in kinds)  # holds a finer control: not an item
    assert typ.plan("set the volume to 30", "AXSlider", "50", "30").mode == "replace"
    assert typ.landed("", "••••••••", typ.plan("x", "AXTextField", "", "hunter22"))


def test_password_field_text_never_reaches_the_screen_text():
    tree = {"app": "Safari", "pid": 9, "title": "Sign in", "window": {"id": "w", "role": "AXWindow", "frame": [0, 0, 800, 600], "children": [
        {"id": "u", "role": "AXTextField", "desc": "Email", "value": "anna@example.com", "frame": [10, 10, 200, 24]},
        {"id": "pw", "role": "AXTextField", "subrole": "AXSecureTextField", "desc": "Password", "value": "hunter22",
         "frame": [10, 50, 200, 24]}]}}
    st = axjson.screen_from_json(tree, d.Identity(), [])
    assert "hunter22" not in str(st) and "anna@example.com" in str(st)
    assert any(a["label"] == "Password" and a["kind"] == "fill" for a in st["actions"])  # still fillable


def test_a_password_field_never_gets_model_written_text(runner, monkeypatch):
    st = screen()
    st["actions"].insert(0, {"id": "e9", "kind": "fill", "label": "Password", "role": "textfield", "subrole": "SecureTextField",
                             "value": "", "node": 30})
    st["fingerprint"] = fingerprint(st)
    runner.state["screen"] = st
    runner.desktop.observe.return_value = st
    monkeypatch.setattr(loop, "choose", lambda *a, **k: dec("TYPE_TEXT", "e9", target="1"))
    monkeypatch.setattr(loop, "field_text", lambda ctx: ("guessed", {"model": "openai/gpt-6-luna", "latency_ms": 1}))
    act(runner)
    assert runner.state["status"] == "blocked" and not runner.desktop.act.called


def test_app_ping_pong_and_repeated_clicks_are_not_offered_again(runner):
    h = runner.state["history"]
    st = {**runner.state["screen"], "actions": runner.state["screen"]["actions"] + [
        {"id": "app:Notes", "kind": "open_app", "label": "Notes"}, {"id": "app:Contacts", "kind": "open_app", "label": "Contacts"}]}
    h.append({"operation": "OPEN_APP", "kind": "open_app", "action": "Finder", "from_app": "Contacts", "app": "Finder"})
    avoid = runner._decision_view(st)["avoid"]
    assert {"open_app:Notes", "open_app:Contacts"} <= set(avoid)  # just switched: act here first
    h[-1] = {**h[-1], "app": "Contacts"}  # the switch did not happen: only going back is ruled out
    assert runner._decision_view({**st, "app": "Contacts"})["avoid"] == ["open_app:Contacts"]
    fp = runner.state["screen"]["fingerprint"]
    h[:] = [{"operation": "CLICK", "kind": "click", "action": "Checklist", "from_fp": fp}] * 2  # toggled on and off here
    assert "click:Checklist" in runner._decision_view(runner.state["screen"])["avoid"]
    h[:] = [{"operation": "CLICK", "kind": "click", "action": "Continue", "from_fp": f"step{i}"} for i in range(4)]
    assert "avoid" not in runner._decision_view(runner.state["screen"])  # a wizard: a new screen each time
    h[:] = [{"operation": "PRESS_KEY", "kind": "key", "action": "press down", "from_fp": fp}] * 4  # keys repeat on purpose
    assert "avoid" not in runner._decision_view(runner.state["screen"])
