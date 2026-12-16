"""Drag and drop: gesture, phrases, plan on recorded-style AX trees, policy head, Agent, Desktop.drag, Calendar script.
Fakes only: no events reach the screen, no app is opened, no AppleScript is run."""

import datetime as dt
import threading
import time
from unittest.mock import Mock

import pytest

from spacedive import broker
from spacedive.act import agent as loop
from spacedive.act import drag
from spacedive.brain import policy
from spacedive.routes import calendar_move
from spacedive.see.desktop import fingerprint

TODAY = dt.date(2026, 12, 15)  # a Tuesday


# ------------------------------------------------------------------ gesture


def test_path_is_eased_with_at_least_12_steps_and_ends_exactly():
    pts = drag.path((0, 0), (300, 0), steps=3)
    assert len(pts) == 12
    assert pts[-1] == (300.0, 0.0)
    gaps = [b[0] - a[0] for a, b in zip([(0, 0), *pts], pts)]
    assert gaps[0] < gaps[5] and gaps[-1] < gaps[5]  # slow start, fast middle, slow end
    assert all(g > 0 for g in gaps)
    assert drag.ease_in_out(0) == 0 and drag.ease_in_out(1) == 1 and abs(drag.ease_in_out(0.5) - 0.5) < 1e-9


def test_perform_presses_holds_glides_dwells_releases():
    sink, slept, marks = drag.RecordingSink(), [], []
    drag.perform((10, 20), (210, 120), sink=sink, steps=16, hold_s=0.25, sleep=slept.append, mark=lambda x, y: marks.append((x, y)))
    kinds = [e[0] for e in sink.events]
    assert kinds[:2] == ["move", "down"] and kinds[-1] == "up"
    assert kinds.count("drag") == 16 + 1 and kinds.count("down") == 1 and kinds.count("up") == 1
    assert sink.events[1][1:] == (10, 20) and sink.events[-1][1:] == (210, 120)
    assert slept[1] == 0.25  # hold after the press, before the first move
    assert len(marks) == len(sink.events)  # every point is Spacedive's own move (takeover watch stays quiet)
    assert sum(slept) > 0.25


# ------------------------------------------------------------------ phrases


@pytest.mark.parametrize("text,src,target,pos,date,time_", [
    ("move the crit to tomorrow", "crit", "tomorrow", None, dt.date(2026, 12, 16), None),
    ("Can you move the crit to Friday at 3pm?", "crit", "Friday at 3pm", None, dt.date(2026, 12, 18), (15, 0)),
    ("move the standup to Tuesday", "standup", "Tuesday", None, dt.date(2026, 12, 22), None),
    ("put the whale clip first", "whale clip", "", "first", None, None),
    ("drag report.pdf into the Archive folder", "report.pdf", "Archive folder", None, None, None),
    ("zieh die Datei nach Archiv", "Datei", "Archiv", None, None, None),
    ("verschieb die Kritik auf morgen", "Kritik", "morgen", None, dt.date(2026, 12, 16), None),
    ("kannst du die Kritik auf morgen verschieben", "Kritik", "morgen", None, dt.date(2026, 12, 16), None),
    ("verschiebe das Meeting auf Freitag um 15 Uhr", "Meeting", "Freitag um 15 Uhr", None, dt.date(2026, 12, 18), (15, 0)),
    ("verschieb das Meeting auf den 18.12.", "Meeting", "18.12", None, dt.date(2026, 12, 18), None),
    ("move the crit to Dec 18", "crit", "Dec 18", None, dt.date(2026, 12, 18), None),
    ("zieh den Wal-Clip an den Anfang", "Wal-Clip", "", "first", None, None),
])
def test_parse_phrases(text, src, target, pos, date, time_):
    r = drag.parse(text, TODAY)
    assert r is not None
    assert (r.source, r.target, r.position) == (src, target, pos)
    assert (r.when.date if r.when else None) == date
    assert (r.when.time if r.when else None) == time_


def test_parse_relative_and_not_drags():
    assert drag.parse("move the crit by one day", TODAY).when.days == 1
    assert drag.parse("verschieb die Kritik um eine Woche", TODAY).when.days == 7
    assert drag.parse("move the crit to 3pm", TODAY).when.time == (15, 0)
    for text in ("open safari", "move on to the next step", "drag", "search for whale videos"):
        assert drag.parse(text, TODAY) is None
    assert drag.parse("drag the photo to the trash").explicit
    assert not drag.parse("move the crit to tomorrow").explicit
    assert drag.wanted("verschieb die Kritik auf morgen") and drag.wanted("drag X to Y") and not drag.wanted("open notes")


def test_header_score_names_the_right_day():
    wed = dt.date(2026, 12, 16)
    assert drag.header_score("Wednesday, 16 December 2026", wed) > 0
    assert drag.header_score("Wed 16", wed) > 0
    assert drag.header_score("Mittwoch, 16. Dezember", wed) > 0
    assert drag.header_score("Tue 15", wed) == 0
    assert drag.header_score("Thursday 16", wed) == 0  # wrong weekday
    assert drag.header_score("16 unread", wed) == 0


# ------------------------------------------------------------------ plan on recorded-style AX trees


def calendar_week():
    """Calendar.app week view as the AX walk reports it (Mon 14 – Sun 20 Dec): toolbar buttons are actions; day
    headers and events are drag-only nodes (static text / groups). Columns are 100 pt wide starting at x=100."""
    days = [dt.date(2026, 12, 14) + dt.timedelta(days=i) for i in range(7)]
    headers = [{"id": f"d{i + 1}", "node": 100 + i, "kind": "drag", "role": "statictext", "label": d.strftime("%a %-d"),
                "rect": {"x": 100 + 100 * i, "y": 80, "w": 100, "h": 24}} for i, d in enumerate(days)]
    crit = {"id": "d20", "node": 200, "kind": "drag", "role": "group", "label": "Crit, 10:00 to 11:00, Reviewing the latest designs with Alex",
            "rect": {"x": 205, "y": 400, "w": 90, "h": 50}}  # Tuesday column, 10:00
    lunch = {"id": "d21", "node": 201, "kind": "drag", "role": "group", "label": "Lunch, 12:00 to 13:00",
             "rect": {"x": 305, "y": 500, "w": 90, "h": 50}}
    acts = [{"id": "e1", "kind": "click", "label": "Today", "role": "button", "node": 1, "rect": {"x": 10, "y": 40, "w": 50, "h": 20}},
            {"id": "e2", "kind": "click", "label": "Week", "role": "radiobutton", "node": 2, "rect": {"x": 70, "y": 40, "w": 50, "h": 20}},
            {"id": "wait", "kind": "wait", "label": "Wait"}]
    return make_screen(acts, [*headers, crit, lunch], app="Calendar", title="Calendar")


def timeline():
    clips = [("Intro.mov", 100), ("Beach.mov", 260), ("Whale.mov", 420)]
    nodes = [{"id": f"d{i}", "node": 300 + i, "kind": "drag", "role": "image", "label": name, "rect": {"x": x, "y": 600, "w": 150, "h": 60}}
             for i, (name, x) in enumerate(clips)]
    nodes.append({"id": "d9", "node": 399, "kind": "drag", "role": "group", "label": "Timeline", "rect": {"x": 0, "y": 560, "w": 1200, "h": 200}})
    return make_screen([{"id": "wait", "kind": "wait", "label": "Wait"}], nodes, app="iMovie", title="My Movie")


def finder():
    acts = [{"id": "e1", "kind": "click", "label": "report.pdf", "role": "row", "selected": "false", "node": 11, "rect": {"x": 200, "y": 100, "w": 400, "h": 20}},
            {"id": "e2", "kind": "click", "label": "notes.txt", "role": "row", "selected": "false", "node": 12, "rect": {"x": 200, "y": 120, "w": 400, "h": 20}},
            {"id": "e3", "kind": "click", "label": "Archive", "role": "row", "selected": "false", "node": 13, "rect": {"x": 200, "y": 140, "w": 400, "h": 20}},
            {"id": "wait", "kind": "wait", "label": "Wait"}]
    return make_screen(acts, [], app="Finder", title="Documents")


def make_screen(acts, drag_nodes, app="App", title="Window", pid=7):
    st = {"app": app, "pid": pid, "title": title, "text": "", "actions": acts, "drag_nodes": drag_nodes,
          "marker": [pid, title, []], "page_key": [pid, title, []], "guards": {}, "view": {"x": 0, "y": 0, "w": 1200, "h": 800}}
    st["fingerprint"] = fingerprint(st)
    return st


def test_plan_calendar_tomorrow_drops_in_the_next_column_at_the_same_time():
    screen = calendar_week()
    p = drag.plan(screen, drag.parse("move the crit to tomorrow", TODAY), today=TODAY)
    assert p["need"] is None and p["mode"] == "column"
    assert p["source"]["node"] == 200 and p["target"]["label"] == "Wed 16"
    assert drag.drop_point(p["source"]["rect"], p["target"]["rect"], p["mode"]) == (350, 425)  # Wednesday column, 10:00 row


def test_plan_calendar_friday_and_missing_column():
    p = drag.plan(calendar_week(), drag.parse("move the crit to Friday", TODAY), today=TODAY)
    assert p["target"]["label"] == "Fri 18"
    p = drag.plan(calendar_week(), drag.parse("move the crit to Dec 30", TODAY), today=TODAY)
    assert p["need"] == "date column" and p["source"]["node"] == 200 and p["date"] == dt.date(2026, 12, 30)


def test_plan_timeline_first_and_finder_folder():
    p = drag.plan(timeline(), drag.parse("put the whale clip first"))
    assert p["source"]["label"] == "Whale.mov" and p["target"]["label"] == "Intro.mov" and p["mode"] == "before"
    x, y = drag.drop_point(p["source"]["rect"], p["target"]["rect"], "before")
    assert 100 < x < 110 and y == 630
    p = drag.plan(finder(), drag.parse("drag report.pdf into the Archive folder"))
    assert (p["source"]["node"], p["target"]["node"], p["mode"]) == (11, 13, "centre")
    assert drag.plan(finder(), drag.parse("drag the budget into Archive"))["need"] == "source"


# ------------------------------------------------------------------ policy: DRAG is a choice for the model


def choice(ids, selected, p=0.9):
    ids = list(ids)
    rest = (1 - p) / (len(ids) - 1) if len(ids) > 1 else 0.0
    return {"choice": selected, "confidence": p, "probabilities": {i: (p if i == selected else rest) for i in ids}}


def test_policy_offers_drag_only_for_drag_goals(monkeypatch):
    seen = {}

    def post(url, key, body, headers=None):
        seen["body"] = body
        q = body["questions"]
        answers = {"operation": choice(q["operation"]["criteria"], "DONE")}
        return {"answers": answers}

    monkeypatch.setattr(policy, "post_json", post)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    policy.choose(calendar_week(), "open the settings", [], text_model=False, vision=False, batch=False)
    assert "DRAG" not in seen["body"]["questions"]["operation"]["criteria"]
    policy.choose(calendar_week(), "move the crit to tomorrow", [], text_model=False, vision=False, batch=False)
    q = seen["body"]["questions"]
    assert "DRAG" in q["operation"]["criteria"] and "drag_source" in q and "drag_target" in q
    labels = [e["label"] for e in seen["body"]["state"]["elements"]]
    assert any(l.startswith("Crit") for l in labels) and "Wed 16" in labels


def test_policy_drag_decision_carries_both_ends(monkeypatch):
    def post(url, key, body, headers=None):
        q = body["questions"]
        crit = q["drag_source"]["criteria"]
        src = next(i for i, c in crit.items() if "Crit" in c["element"])
        dst = next(i for i, c in crit.items() if "Wed 16" in c["element"])
        return {"answers": {"operation": choice(q["operation"]["criteria"], "DRAG"),
                            "drag_source": choice(crit, src), "drag_target": choice(crit, dst)}}

    monkeypatch.setattr(policy, "post_json", post)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(drag, "_today", lambda: TODAY)
    d = policy.choose(calendar_week(), "move the crit to tomorrow", [], text_model=False, vision=False, batch=False)
    assert d["operation"] == "DRAG" and d["choice"] == "DRAG"
    assert d["drag"]["source"]["node"] == 200 and d["drag"]["target"]["label"] == "Wed 16"
    # the drop is a day header for the date in the goal → same time, other day (the header's column, the event's row)
    assert d["drag"]["mode"] == "column"


def test_policy_refuses_same_source_and_target(monkeypatch):
    def post(url, key, body, headers=None):
        q = body["questions"]
        crit = q["drag_source"]["criteria"]
        one = next(iter(crit))
        return {"answers": {"operation": choice(q["operation"]["criteria"], "DRAG"),
                            "drag_source": choice(crit, one), "drag_target": choice(crit, one)}}

    monkeypatch.setattr(policy, "post_json", post)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    with pytest.raises(ValueError):
        policy.choose(finder(), "drag report.pdf to Archive", [], text_model=False, vision=False, batch=False)


# ------------------------------------------------------------------ Agent


def make_agent(screen, goal, observed=()):
    a = loop.Agent.__new__(loop.Agent)
    a.screenshots = False
    a.pending_text = None
    a.on_step = None
    a.text_model = False
    a.stale_streak = 0
    a.blocked_grace = 0
    a.last_decision = None
    a.failures = ("", 0)
    a.record_dir = None
    a.cancel = threading.Event()
    a.vision_tries = 0
    a.vision_seen = set()
    a.locate = Mock()
    a.drag_tried = False
    a.desktop = Mock(fresh=Mock(return_value=True), observe=Mock(side_effect=[*observed, screen, screen, screen]),
                     screenshot=Mock(return_value="x" * 5000), view=Mock(return_value=screen["view"]))
    a.state = {"screen": screen, "decision": None, "goal": goal, "history": [], "decisions": [], "status": "ready",
               "started_at": time.perf_counter(), "record": False, "text_calls": [], "elapsed_ms": 0}
    return a


def test_agent_drags_calendar_event_without_a_model_call(monkeypatch):
    monkeypatch.setattr(loop, "choose", Mock(side_effect=AssertionError("no model call for a direct drag")))
    monkeypatch.setattr(drag, "_today", lambda: TODAY)
    screen = calendar_week()
    a = make_agent(screen, "move the crit to tomorrow")
    a.command("predict")
    d = a.state["decision"]
    assert d["operation"] == "DRAG" and d["model"] == "code:drag" and d["latency_ms"] == 0
    a.command("act", {"fingerprint": screen["fingerprint"]})
    action = a.desktop.drag.call_args[0][0]
    assert action["node"] == 200 and action["to_node"] == 102 and action["mode"] == "column"
    assert a.state["history"][-1]["operation"] == "DRAG" and "Crit" in a.state["history"][-1]["action"]
    assert loop.describe_step(action, "DRAG", None).startswith("Drag Crit")


def test_agent_vision_finds_the_day_column_when_the_tree_lacks_it(monkeypatch):
    monkeypatch.setattr(loop, "choose", Mock(side_effect=AssertionError("no model call")))
    screen = calendar_week()
    screen["drag_nodes"] = [n for n in screen["drag_nodes"] if n["node"] >= 200]  # no day headers in the AX tree
    a = make_agent(screen, "move the crit to tomorrow")
    a.locate = Mock(return_value={"found": True, "centre": {"x": 0.3, "y": 0.1}, "box": {}, "confidence": 0.9, "latency_ms": 5})
    a.command("predict")
    a.command("act", {"fingerprint": screen["fingerprint"]})
    action = a.desktop.drag.call_args[0][0]
    assert action["to"] == {"x": 360.0, "y": 425.0} and action["to_node"] is None  # column x from the box, event's y kept
    assert a.locate.call_count == 1


def test_agent_falls_back_to_the_model_when_the_drop_target_is_unknown(monkeypatch):
    def fake_choose(screen, goal, history, text_model=None):
        return {"choice": "DONE", "operation": "DONE", "target": None, "confidence": 1.0, "probabilities": {"DONE": 1.0},
                "latency_ms": 9, "usage": {}, "selected_text": None, "batch": [], "drag": None}

    model = Mock(side_effect=fake_choose)
    monkeypatch.setattr(loop, "choose", model)
    a = make_agent(finder(), "drag report.pdf onto the Budget folder")
    a.command("predict")
    assert model.called and a.state["decision"]["operation"] == "DONE"


def test_dragging_to_the_trash_asks_first(monkeypatch):
    asked = []

    class Ask:
        def ask(self, req):
            asked.append(req)
            return False

    broker.use(broker.Broker(Ask(), None, policy="risky"))
    screen = finder()
    screen["actions"][2]["label"] = "Trash"
    a = make_agent(screen, "drag report.pdf to the Trash")
    a.command("predict")
    a.command("act", {"fingerprint": screen["fingerprint"]})
    assert asked and asked[0].kind == "drag" and not a.desktop.drag.called and a.state["status"] == "blocked"


# ------------------------------------------------------------------ Desktop.drag with a fake event sink


def test_desktop_drag_uses_live_geometry_and_a_fake_sink(monkeypatch):
    from spacedive.see import desktop as dmod

    d = dmod.Desktop.__new__(dmod.Desktop)
    d.display, d.owned, d.after_input = None, set(), None
    rects = {200: {"x": 205, "y": 400, "w": 90, "h": 50}, 102: {"x": 300, "y": 80, "w": 100, "h": 24}}
    monkeypatch.setattr(d, "fresh", lambda page, action=None: True, raising=False)
    monkeypatch.setattr(d, "_live_rect", lambda node: rects[node], raising=False)
    monkeypatch.setattr(dmod.actions, "frontmost_pid", lambda: 7)
    monkeypatch.setattr(drag.time, "sleep", lambda s: None)
    sink = drag.RecordingSink()
    out = d.drag({"node": 200, "to_node": 102, "mode": "column"}, {"pid": 7}, sink=sink)
    assert out["from"] == (250, 425) and out["to"] == (350, 425)
    assert sink.events[1] == ("down", 250, 425) and sink.events[-1] == ("up", 350, 425)
    assert d.after_input == {"kind": "click"} and 7 in d.owned
    monkeypatch.setattr(dmod.actions, "frontmost_pid", lambda: 99)
    with pytest.raises(dmod.StaleScreen):
        d.drag({"node": 200, "to_node": 102}, {"pid": 7}, sink=sink)


# ------------------------------------------------------------------ Calendar: exact AppleScript path (text only)


def test_calendar_script_tomorrow_keeps_time_and_length():
    src = calendar_move.script(drag.parse("move the crit to tomorrow", TODAY))
    assert 'set needles to {"crit"}' in src
    assert "whose summary contains (contents of needle) and start date ≥ winStart" in src
    i1, i2, i3 = src.index("set day of newStart to 1"), src.index("set month of newStart to 12"), src.index("set day of newStart to 16")
    assert i1 < i2 < i3 and "set year of newStart to 2026" in src
    assert "set time of newStart to (time of oldStart)" in src
    assert "set end date of best to newStart + dur" in src and "RECURRING" in src and "NOT_FOUND" in src
    assert src.index("tell application \"Calendar\"") < src.index("set dur to oldEnd - oldStart")
    assert "current date" not in src.split('tell application "Calendar"')[1].split("end tell")[0]  # date maths outside tell


def test_calendar_script_time_relative_and_quoting():
    src = calendar_move.script(drag.parse("verschiebe das Meeting mit Alex auf Freitag um 15 Uhr", TODAY))
    assert 'set needles to {"Meeting mit Alex", "Alex"}' in src
    assert "set day of newStart to 18" in src and "set time of newStart to (15 * hours + 0 * minutes)" in src
    src = calendar_move.script(drag.parse("move the crit by one day", TODAY))
    assert "set newStart to oldStart + (1 * days)" in src and "set year of" not in src
    src = calendar_move.script(drag.DragRequest(source='say "hi"', when=drag.When(days=1)))
    assert 'set needles to {"say \\"hi\\""}' in src


def test_calendar_handle_moves_or_hands_over_to_dragging():
    run = Mock(return_value="MOVED\tCrit\t2026-12-16T10:00:00")
    said = calendar_move.handle("move the crit to tomorrow", front="Calendar", run=run, today=TODAY)
    assert said == "Moved Crit to Wed 16 Dec, 10:00." and "set day of newStart to 16" in run.call_args[0][0]
    for out in ("NOT_FOUND", "RECURRING\tStandup"):
        assert calendar_move.handle("move the crit to tomorrow", front="Calendar", run=Mock(return_value=out), today=TODAY) is None
    assert calendar_move.handle("move the crit to tomorrow", front="Calendar", run=Mock(side_effect=RuntimeError("x")), today=TODAY) is None
    run = Mock()
    assert calendar_move.handle("drag report.pdf to Archive", front="Finder", run=run, today=TODAY) is None
    assert calendar_move.handle("open safari", front="Finder", run=run, today=TODAY) is None
    assert not run.called


def test_calendar_move_asks_the_broker(monkeypatch):
    seen = []

    class No:
        def ask(self, req):
            seen.append(req)
            return False

    broker.use(broker.Broker(No(), None, policy="ask"))
    run = Mock()
    said = calendar_move.handle("move the crit to tomorrow", front="Calendar", run=run, today=TODAY)
    assert said == "Cancelled." and not run.called and seen[0].kind == "script" and "tell application" in seen[0].detail


def test_router_sends_drags_to_the_click_loop_and_date_moves_to_the_script(monkeypatch):
    from spacedive import router

    monkeypatch.setattr(router, "decide", Mock(side_effect=AssertionError("no routing call for a drag")))
    monkeypatch.setattr(calendar_move, "handle", Mock(return_value=None))
    assert router.handle("drag report.pdf into Archive", available={"desktop": "", "script": ""}) is None
    assert router.handle("move the crit to tomorrow", available={"desktop": "", "script": ""}) is None
    calendar_move.handle.return_value = "Moved Crit to Wed 16 Dec, 10:00."
    assert router.handle("move the crit to tomorrow", available={"desktop": "", "script": ""}) == "Moved Crit to Wed 16 Dec, 10:00."


@pytest.mark.skipif(not __import__("shutil").which("osacompile") or __import__("os").environ.get("AUTODO_TEST_OSACOMPILE") != "1",
                    reason="opt-in (AUTODO_TEST_OSACOMPILE=1): compiling may launch Calendar in the background to read its terms")
@pytest.mark.parametrize("said", ["move the crit to tomorrow", "verschiebe das Meeting mit Alex auf Freitag um 15 Uhr",
                                  "move the crit by one day", "move the crit to 3pm"])
def test_calendar_script_compiles(said, tmp_path):
    """Compile only: nothing runs and no event moves, but macOS may launch Calendar (hidden) to read its terms."""
    import subprocess

    src = tmp_path / "move.applescript"
    src.write_text(calendar_move.script(drag.parse(said, TODAY)))
    r = subprocess.run(["osacompile", "-o", str(tmp_path / "move.scpt"), str(src)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr


def test_drag_hint_gives_the_model_the_date_and_the_header(monkeypatch):
    """Live check 15 Dec: without the date Spacedive dropped "tomorrow" on today's header; with this hint it chose Wed 16."""
    monkeypatch.setattr(drag, "_today", lambda: TODAY)
    elements, targets, _ = policy.action_space(calendar_week()["actions"])
    space = policy.drag_space(calendar_week(), elements, targets)
    hint = policy.drag_hint("move the crit to tomorrow", space)
    assert hint["today"] == "Tuesday 15 December 2026" and hint["target_day"] == "Wednesday 16 December 2026"
    assert "Wed 16" in hint["drop_on"]
    assert "FIRST" in policy.drag_hint("put the whale clip first", space)["drop_on"]
    assert set(policy.drag_hint("open notes", space)) == {"today"}


def test_drop_mode_follows_the_phrase(monkeypatch):
    monkeypatch.setattr(drag, "_today", lambda: TODAY)
    assert policy._drag_mode({"label": "Wed 16"}, "move the crit to tomorrow") == "column"
    assert policy._drag_mode({"label": "Intro.mov"}, "put the whale clip first") == "before"
    assert policy._drag_mode({"label": "Intro.mov"}, "move the whale clip after the intro") == "after"
    assert policy._drag_mode({"label": "Archive"}, "drag report.pdf into Archive") == "centre"
