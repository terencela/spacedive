"""Speed work: vision fallback, batched follow-ups, eager preparation on partials. Fakes only: no API, no screen."""

import threading
import time
from unittest.mock import Mock

import pytest

from spacedive import prep, router
from spacedive.act import agent as loop
from spacedive.brain import llm, policy, vision
from spacedive.brain.brain import Plan
from spacedive.see.desktop import StaleScreen, fingerprint
from spacedive.voice.partials import PartialController

SHOT = "x" * 5000  # base64 stand-in, long enough to count as a real capture


def screen(title="Compose", values=("", ""), clicks=1, pid=1):
    acts = [
        {"id": "e1", "kind": "fill", "label": "To", "role": "textfield", "value": values[0], "node": 10},
        {"id": "e2", "kind": "fill", "label": "Subject", "role": "textfield", "value": values[1], "node": 11},
        *[{"id": f"c{i}", "kind": "click", "label": f"Button {i}", "role": "button", "node": 20 + i} for i in range(clicks)],
        {"id": "wait", "kind": "wait", "label": "Wait"},
        {"id": "key:enter", "kind": "key", "label": "press enter", "key": "enter"},
        {"id": "key:tab", "kind": "key", "label": "press tab", "key": "tab"},
    ]
    st = {"app": "Mail", "pid": pid, "title": title, "text": "", "actions": acts, "marker": [pid, title, list(values)],
          "page_key": [pid, title, []], "guards": {}, "view": {"x": 0, "y": 0, "w": 1000, "h": 500}}
    st["fingerprint"] = fingerprint(st)
    return st


def choice(ids, selected, p=1.0):
    ids = list(ids)
    rest = (1 - p) / (len(ids) - 1) if len(ids) > 1 else 0.0
    return {"choice": selected, "confidence": p, "probabilities": {i: (p if i == selected else rest) for i in ids}}


def make_agent(first, observed, goal="mail Sam"):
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
    a.desktop = Mock(fresh=Mock(return_value=True), observe=Mock(side_effect=list(observed)),
                     screenshot=Mock(return_value=SHOT), view=Mock(return_value=first["view"]))
    a.state = {"screen": first, "decision": None, "goal": goal, "history": [], "decisions": [], "status": "predicted",
               "started_at": time.perf_counter(), "record": False, "text_calls": [], "elapsed_ms": 0}
    return a


def decision(choice_id, operation, *, batch=None, text=None, confidence=1.0):
    return {"choice": choice_id, "operation": operation, "target": "1", "confidence": confidence,
            "probabilities": {choice_id: confidence}, "latency_ms": 10, "usage": {}, "selected_text": text, "batch": batch or []}


def act(a, d):
    a.state["decision"] = d
    return a.command("act", {"fingerprint": a.state["screen"]["fingerprint"]})


# ------------------------------------------------------------------ vision request + parsing


def test_vision_body_inline_image_and_box_question():
    body = vision.vision_body("save it", "QUJD", [{"action": "Wall", "kind": "click"}])
    assert body["model"] == vision.MODEL
    assert body["questions"]["target"] == {"type": "box", "instructions": vision.BOX_RULES}
    assert body["questions"]["visible"]["type"] == "noul"
    part = body["state"][-1]
    assert part == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}
    assert "save it" in body["state"][0]


def test_vision_body_assets_map_references_the_image_once():
    body = vision.vision_body("save it", "QUJD", fmt="assets")
    (ref, asset), = body["assets"].items()
    assert asset == {"type": "image", "format": "jpg", "data_base64": "QUJD"}
    assert body["state"]["screenshot"] == ref and ref in body["questions"]["target"]["instructions"]


@pytest.mark.parametrize("bad", [
    {"type": "refusal"},
    {"type": "box", "box": {"top": 0.5, "bottom": 0.4, "left": 0.1, "right": 0.2}, "confidence": 0.9},
    {"type": "box", "box": {"top": 0.1, "bottom": 0.4, "left": 0.1}, "confidence": 0.9},
    {"type": "box", "box": {"top": -0.1, "bottom": 0.4, "left": 0.1, "right": 0.2}, "confidence": 0.9},
    {"type": "box", "box": {"top": float("nan"), "bottom": 0.4, "left": 0.1, "right": 0.2}, "confidence": 0.9},
])
def test_malformed_box_is_not_found(bad):
    out = vision.locate("x", SHOT, post=lambda *_a: {"answers": {"visible": {"type": "noul", "noul": 0.99}, "target": bad}})
    assert out["found"] is False


def answer(box=(0.2, 0.3, 0.6, 0.7), conf=0.95, visible=0.95):
    top, bottom, left, right = box
    return {"answers": {"visible": {"type": "noul", "noul": visible},
                        "target": {"type": "box", "box": {"top": top, "bottom": bottom, "left": left, "right": right}, "confidence": conf}},
            "usage": {"input_tokens": 900}}


def test_locate_returns_centre_and_sends_the_image_header():
    seen = {}

    def post(url, key, body, headers):
        seen.update(headers=headers, body=body)
        return answer()

    out = vision.locate("save", SHOT, post=post)
    assert seen["headers"] == {"TypeSafe-Danger-Zone-Images": "true"}
    assert out["found"] and out["centre"] == pytest.approx({"x": 0.65, "y": 0.25})
    assert vision.to_screen(out["centre"], {"x": 100, "y": 50, "w": 1000, "h": 500}) == pytest.approx((750, 175))


@pytest.mark.parametrize("kw", [{"conf": 0.2}, {"visible": 0.3}, {"box": (0.0, 0.9, 0.0, 0.9)}])
def test_locate_fails_closed_when_unsure_or_box_too_big(kw):
    assert vision.locate("save", SHOT, post=lambda *_a: answer(**kw))["found"] is False


def test_locate_skips_a_blank_capture_without_a_request():
    post = Mock()
    assert vision.locate("save", "tiny", post=post)["found"] is False
    post.assert_not_called()


def test_vision_offered_only_on_sparse_screens_in_auto(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    assert vision.offered(2) and not vision.offered(40)
    monkeypatch.setenv("AUTODO_VISION", "off")
    assert not vision.offered(0)
    monkeypatch.setenv("AUTODO_VISION", "on")
    assert vision.offered(40)


def test_policy_offers_look_and_click_and_returns_it(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    sent = {}

    def post(_u, _k, body):
        sent.update(body)
        return {"answers": {"operation": choice(body["questions"]["operation"]["criteria"], policy.LOOK)}}

    monkeypatch.setattr(policy, "post_json", post)
    d = policy.choose(screen(clicks=1), "click the wall tool", [], text_model=True, batch=False)
    assert policy.LOOK in sent["questions"]["operation"]["criteria"]
    assert d["choice"] == policy.LOOK and d["operation"] == policy.LOOK


# ------------------------------------------------------------------ vision in the agent loop


def test_look_and_click_clicks_the_box_centre(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    first = screen()
    a = make_agent(first, [screen(title="Done")])
    a.locate.return_value = {"found": True, "centre": {"x": 0.5, "y": 0.2}, "box": {"top": 0.1, "bottom": 0.3, "left": 0.4, "right": 0.6},
                             "confidence": 0.9, "visible": 0.9, "latency_ms": 200, "usage": {}}
    act(a, decision(policy.LOOK, policy.LOOK))
    a.desktop.screenshot.assert_called_once_with(first["view"], max_side=vision.MAX_SIDE)
    a.desktop.click_at.assert_called_once_with(500.0, 100.0, first)
    assert a.state["history"][-1]["operation"] == policy.LOOK
    assert a.state["text_calls"][-1]["model"] == "jev:vision"


def test_look_and_click_not_found_chooses_again_without_clicking(monkeypatch):
    # Reel: Spacedive chose LOOK on a recipe page, the box was too large; the note field was still there in the AX tree.
    monkeypatch.setenv("AUTODO_VISION", "auto")
    a = make_agent(screen(), [])
    a.locate.return_value = {"found": False, "reason": "not sure", "latency_ms": 200, "usage": {}}
    act(a, decision(policy.LOOK, policy.LOOK))
    a.desktop.click_at.assert_not_called()
    assert a.state["status"] == "ready" and "Not found" in a.state["last_error"]
    assert a.last_decision is None  # the cached LOOK is not replayed on the same screen
    assert not a._vision_fallback_ok(a.state["screen"])  # and this screen gets no second look


def test_blocked_then_look_not_found_still_blocks(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    a = make_agent(screen(), [])
    a.locate.return_value = {"found": False, "reason": "not sure", "latency_ms": 200, "usage": {}}
    act(a, decision("BLOCKED", "BLOCKED"))
    a.desktop.click_at.assert_not_called()
    assert a.state["status"] == "blocked" and "found nothing" in a.state["last_error"]
    assert a.state["last_error"].startswith("Stopped: ")  # said in plain words, never "blocked"


def test_look_and_click_rejects_a_screen_that_changed_while_looking(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    a = make_agent(screen(), [])
    a.locate.return_value = {"found": True, "centre": {"x": 0.5, "y": 0.5}, "box": {"top": 0.4, "bottom": 0.6, "left": 0.4, "right": 0.6},
                             "confidence": 0.9, "visible": 0.9}
    a.desktop.fresh.return_value = False
    with pytest.raises(StaleScreen):
        act(a, decision(policy.LOOK, policy.LOOK))
    a.desktop.click_at.assert_not_called()


def test_blocked_falls_back_to_one_look_per_screen(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    first = screen()
    a = make_agent(first, [first])
    a.locate.return_value = {"found": True, "centre": {"x": 0.5, "y": 0.5}, "box": {"top": 0.4, "bottom": 0.6, "left": 0.4, "right": 0.6},
                             "confidence": 0.9, "visible": 0.9}
    act(a, decision("BLOCKED", "BLOCKED"))
    assert a.locate.call_count == 1 and a.desktop.click_at.call_count == 1
    # Same screen again, still BLOCKED: no second look, the run stops.
    act(a, decision("BLOCKED", "BLOCKED"))
    assert a.locate.call_count == 1 and a.state["status"] == "blocked"


def test_vision_off_keeps_blocked(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "off")
    a = make_agent(screen(), [])
    act(a, decision("BLOCKED", "BLOCKED"))
    a.locate.assert_not_called()
    assert a.state["status"] == "blocked"


# ------------------------------------------------------------------ batched follow-ups


def batch_questions(cands):
    return {"then_key": {"criteria": {"none": "", "enter": "", "tab": ""}},
            "then_field": {"criteria": {"none": "", "1": {}, "2": {}}}, "then_value": {"criteria": cands}}


def test_batch_plan_needs_confident_valid_heads():
    _, targets, _ = policy.action_space(screen()["actions"])
    cands = {"c0": "Sam", "c1": "Lunch"}
    q = batch_questions(cands)
    answers = {"then_field": choice(["none", "1", "2"], "2", 0.9), "then_value": choice(["c0", "c1"], "c1", 0.9),
               "then_key": choice(["none", "enter", "tab"], "enter", 0.95)}
    plan = policy.batch_plan(answers, q, targets, cands, "TYPE_TEXT", "1", "Sam")
    assert plan == [{"id": "e2", "node": 11, "kind": "fill", "text": "Lunch"}, {"id": "key:enter", "kind": "key", "key": "enter", "text": None}]
    # Hesitant, malformed, or not after typing: nothing is batched.
    assert policy.batch_plan({**answers, "then_key": choice(["none", "enter", "tab"], "enter", 0.6), "then_field": {"choice": "x"}},
                             q, targets, cands, "TYPE_TEXT", "1", "Sam") == []
    assert policy.batch_plan(answers, q, targets, cands, "CLICK", "1", None) == []


def test_choose_sends_batch_heads_and_returns_follow_ups(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.delenv("TEXT_MODEL_API_KEY", raising=False)

    def post(_u, _k, body):
        q = body["questions"]
        cands = q["text_value"]["criteria"]
        sam = next(k for k, v in cands.items() if v == "Sam")
        return {"answers": {"operation": choice(q["operation"]["criteria"], "TYPE_TEXT"), "type_text_target": choice(["1", "2"], "1"),
                            "text_value": choice(cands, sam), "then_key": choice(q["then_key"]["criteria"], "enter", 0.9)}}

    monkeypatch.setattr(policy, "post_json", post)
    d = policy.choose(screen(), "type Sam", [], vision=False, batch=True)
    assert d["selected_text"] == "Sam"
    assert d["batch"] == [{"id": "key:enter", "kind": "key", "key": "enter", "text": None}]


def test_batch_runs_fill_then_key_with_rechecks_between():
    first = screen()
    after1, after2, after3 = screen(values=("Sam", "")), screen(values=("Sam", "Lunch")), screen(title="Sent")
    a = make_agent(first, [after1, after2, after3])
    d = decision("e1", "TYPE_TEXT", text="Sam", batch=[{"id": "e2", "node": 11, "kind": "fill", "text": "Lunch"},
                                                       {"id": "key:enter", "kind": "key", "key": "enter", "text": None}])
    act(a, d)
    calls = [(c.args[0]["id"], c.kwargs.get("text")) for c in a.desktop.act.call_args_list]
    assert calls == [("e1", "Sam"), ("e2", "Lunch"), ("key:enter", None)]
    assert [h["batched"] for h in a.state["history"]] == [False, True, True]
    assert a.state["screen"] is after3 and a.state["status"] == "ready"


def test_batch_stops_when_the_typed_value_did_not_land():
    a = make_agent(screen(), [screen(values=("Sa", ""))])
    act(a, decision("e1", "TYPE_TEXT", text="Sam", batch=[{"id": "key:enter", "kind": "key", "key": "enter", "text": None}]))
    assert [c.args[0]["id"] for c in a.desktop.act.call_args_list] == ["e1"]
    assert a.state["batch_stop"] == "typed value not visible"


def test_batch_stops_when_the_window_changed():
    a = make_agent(screen(), [screen(title="Other", values=("Sam", ""))])
    act(a, decision("e1", "TYPE_TEXT", text="Sam", batch=[{"id": "key:enter", "kind": "key", "key": "enter", "text": None}]))
    assert len(a.desktop.act.call_args_list) == 1 and a.state["batch_stop"] == "window changed"


def test_batch_stops_when_the_user_takes_over():
    a = make_agent(screen(), [screen(values=("Sam", ""))])

    def typed(*_a, **_k):
        a.cancel.set()  # the takeover watch sets cancel when the user moves the mouse

    a.desktop.act.side_effect = typed
    act(a, decision("e1", "TYPE_TEXT", text="Sam", batch=[{"id": "key:enter", "kind": "key", "key": "enter", "text": None}]))
    assert len(a.desktop.act.call_args_list) == 1 and a.state["batch_stop"] == "cancelled"


# ------------------------------------------------------------------ eager preparation


@pytest.fixture(autouse=True)
def _fresh_prep(monkeypatch):
    monkeypatch.delenv("AUTODO_EAGER", raising=False)
    prep.clear()
    yield
    prep.clear()


def test_prepare_reuses_route_and_first_decision_only_for_the_same_text_and_screen():
    s = screen()
    observe, choose = Mock(return_value=s), Mock(return_value={"choice": "e1", "operation": "TYPE_TEXT"})
    prep.start("mail Sam about lunch", decide_route=lambda t: "desktop", observe=observe, choose=choose, background=False)
    assert prep.route_for("mail Sam about") is None              # a different (shorter) final: nothing reused
    assert prep.route_for("mail  Sam about lunch.") == "desktop"   # same words, spacing / final period aside
    assert prep.route_for("Mail Sam about lunch") == "desktop"    # the route: same words, case aside (16 Dec 2026)
    assert prep.seed_for("mail Sam about lunch", screen(title="Changed")) is None
    assert prep.seed_for("Mail Sam about lunch", s) is None         # the first step: case matters (typed text)
    assert prep.seed_for("mail Sam about lunch", s)["choice"] == "e1"
    assert prep.seed_for("mail Sam about lunch", s) is None        # used once


def test_prepare_never_observes_while_a_task_runs():
    observe = Mock()
    with prep.task_running():
        prep.start("mail Sam", decide_route=lambda t: "desktop", observe=observe, choose=Mock(), background=False)
    observe.assert_not_called()
    assert prep.route_for("mail Sam") == "desktop"


def test_prepare_off(monkeypatch):
    monkeypatch.setenv("AUTODO_EAGER", "off")
    assert prep.start("mail Sam", decide_route=Mock(), background=False) is None


def test_router_uses_the_prepared_route(monkeypatch):
    prep.start("open the settings app and turn on dark mode", decide_route=lambda t: "ask", observe=Mock(), choose=Mock(), background=False)
    monkeypatch.setattr(router, "decide", Mock(side_effect=AssertionError("no second routing call")))
    from spacedive.modes import explain

    monkeypatch.setattr(explain, "handle", lambda u: "erklärt")
    assert router.handle("open the settings app and turn on dark mode", available={"desktop": "", "ask": ""}) == "erklärt"


def test_agent_starts_from_the_prepared_decision(monkeypatch):
    s = screen()
    seed = {"choice": "e1", "operation": "TYPE_TEXT"}
    prep.start("mail Sam", decide_route=lambda t: "desktop", observe=lambda: s, choose=lambda *_: seed, background=False)
    desk = Mock(observe=Mock(return_value=s))
    a = loop.Agent("mail Sam", desktop=desk)
    assert a.last_decision == {"fingerprint": s["fingerprint"], "history_len": 0, "decision": seed}


def task_plan(text):
    return Plan(text, "task", 0.9, {"addressed": 1.0, "compound": False}, {"complete": {"noul": 0.95}})


def test_partials_prepare_but_never_act_before_the_final():
    brain = Mock(evaluate=Mock(side_effect=task_plan))
    executed, prepared = [], []
    ctrl = PartialController(brain, lambda plan: executed.append(plan.utterance) or "ok", debounce_ms=0, prepare=prepared.append)
    try:
        ctrl.handle_transcript("reply to Sam saying yes", final=False)
        ctrl.wait_until_idle(2)
        assert prepared == ["reply to Sam saying yes"] and executed == []
        ctrl.handle_transcript("reply to Sam saying yes", final=True)
        ctrl.wait_until_idle(2)
        assert executed == ["reply to Sam saying yes"]
        assert brain.evaluate.call_count == 1  # the final reuses the partial's intent: no second Spacedive request
    finally:
        ctrl.close()


# ------------------------------------------------------------------ fast text model


def test_fast_model_defaults_to_luna_with_reasoning_off():
    assert llm.MODEL == "openai/gpt-6-luna" or llm.MODEL == __import__("os").environ.get("SPACEDIVE_FAST_MODEL")
    assert llm.body_reasoning("openai/gpt-6-luna") == {"effort": llm.REASONING}
    assert llm.body_reasoning("google/gemini-3.8-flash") is None


def _with_canvas(st, w, h):
    st["actions"].append({"id": "cv", "kind": "click", "label": "Canvas", "role": "group", "node": 99,
                          "rect": {"x": 0, "y": 0, "w": w, "h": h}, "at": {"x": w / 2, "y": h / 2}})
    st["fingerprint"] = fingerprint(st)
    return st


def test_click_on_a_canvas_becomes_a_look(monkeypatch):
    """Spacedive picks the whole canvas element: clicking its middle is a guess, so it looks instead (benchmark: 0/6 → 6/6)."""
    monkeypatch.setenv("AUTODO_VISION", "auto")
    first = _with_canvas(screen(), 900, 400)  # 72 % of a 1000×500 view
    a = make_agent(first, [screen(title="Done")])
    a.locate.return_value = {"found": True, "centre": {"x": 0.3, "y": 0.4}, "box": {"top": 0.35, "bottom": 0.45, "left": 0.25, "right": 0.35},
                             "confidence": 0.9, "visible": 0.9, "latency_ms": 200, "usage": {}}
    act(a, decision("cv", "CLICK"))
    a.locate.assert_called_once()
    a.desktop.click_at.assert_called_once_with(300.0, 200.0, first)
    assert a.state["history"][-1]["operation"] == policy.LOOK


def test_small_element_is_clicked_without_a_look(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    from spacedive.act.agent import _is_canvas
    st = _with_canvas(screen(), 200, 100)  # 4 %
    assert not _is_canvas(st["actions"][-1], st)
    assert _is_canvas(_with_canvas(screen(), 600, 300)["actions"][-1], st)


def test_canvas_rule_off_when_vision_is_off(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "off")
    monkeypatch.setenv("SPACEDIVE_VISION", "off")
    first = _with_canvas(screen(), 900, 400)
    a = make_agent(first, [screen(title="Done")])
    act(a, decision("cv", "CLICK"))
    a.locate.assert_not_called()


def test_jev_miss_gets_one_second_look(monkeypatch):
    """Spacedive's box finds nothing → gpt-6-luna looks once (engine benchmark: 15/15 on the vision fixtures)."""
    from spacedive.brain import multimodal

    monkeypatch.setenv("AUTODO_VISION", "auto")
    monkeypatch.setenv("SPACEDIVE_SECOND_LOOK", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    first = screen()
    a = make_agent(first, [screen(title="Done")])
    a.locate.return_value = {"found": False, "reason": "not sure", "latency_ms": 200, "usage": {}}
    calls = []
    monkeypatch.setattr(multimodal, "chat_locate", lambda goal, shot, hist: calls.append(goal) or {
        "found": True, "centre": {"x": 0.5, "y": 0.2}, "box": {"top": 0.1, "bottom": 0.3, "left": 0.4, "right": 0.6},
        "confidence": 0.9, "visible": 1.0, "latency_ms": 900, "usage": {}})
    act(a, decision(policy.LOOK, policy.LOOK))
    assert len(calls) == 1
    a.desktop.click_at.assert_called_once_with(500.0, 100.0, first)
    assert [c["model"] for c in a.state["text_calls"]][-2:] == ["jev:vision", "chat:vision"]


def test_second_look_needs_a_key_and_can_be_turned_off(monkeypatch):
    from spacedive.act.agent import _second_look_ok

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("TEXT_MODEL_API_KEY", raising=False)
    monkeypatch.setenv("SPACEDIVE_SECOND_LOOK", "1")
    assert not _second_look_ok()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    assert _second_look_ok()
    monkeypatch.setenv("SPACEDIVE_SECOND_LOOK", "0")
    assert not _second_look_ok()


@pytest.mark.parametrize("raw,want", [
    ({"top": 0.1, "bottom": 0.2, "left": 0.3, "right": 0.4}, {"top": 0.1, "bottom": 0.2, "left": 0.3, "right": 0.4}),
    ({"top": 100, "bottom": 200, "left": 300, "right": 400}, {"top": 0.1, "bottom": 0.2, "left": 0.3, "right": 0.4}),
    ([100, 300, 200, 400], {"top": 0.1, "left": 0.3, "bottom": 0.2, "right": 0.4}),  # Gemini [ymin, xmin, ymax, xmax]
])
def test_chat_boxes_on_the_gemini_grid_become_fractions(raw, want):
    from spacedive.brain.multimodal import _unit_box

    assert _unit_box(raw) == pytest.approx(want)


def test_chat_locate_reads_a_gemini_grid_box():
    from spacedive.brain import multimodal

    reply = {"choices": [{"message": {"content": '{"found": true, "box": [400, 450, 450, 550], "confidence": 0.9}'}}], "usage": {}}
    out = multimodal.chat_locate("click save", "A" * 5000, [], post=lambda *_a: reply)
    assert out["found"] and out["centre"] == pytest.approx({"x": 0.5, "y": 0.425})
