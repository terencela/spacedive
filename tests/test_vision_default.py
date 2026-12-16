"""Vision on by default: on-device reading merged with the AX tree, cloud image only as the last fallback.

Fixture images only (tests/fixtures/vision, drawn by scripts/make_vision_fixtures.py): no real screen is captured
(conftest sets SPACEDIVE_NO_CAPTURE=1). Live tests need an OpenRouter key and skip without one.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vision_fixtures import GOALS, ORIGIN, TRUTH, ax_screen, frame, inside, truth_rect  # noqa: E402

from spacedive import config  # noqa: E402,F401  (reads .env so live tests see the key)
from spacedive.act import agent as loop  # noqa: E402
from spacedive.brain import multimodal, policy, vision  # noqa: E402
from spacedive.see import screen as scr
from spacedive.see.desktop import StaleScreen  # noqa: E402

try:
    import Vision  # type: ignore  # noqa: F401

    HAVE_VISION = True
except Exception:  # noqa: BLE001
    HAVE_VISION = False

ondev = pytest.mark.skipif(not HAVE_VISION, reason="Apple Vision framework not available")
HAVE_KEY = bool(os.environ.get("OPENROUTER_API_KEY")) and os.environ.get("SPACEDIVE_LIVE", "1") != "0"
live = pytest.mark.skipif(not HAVE_KEY, reason="no OpenRouter key (live model test)")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_VISION", raising=False)
    monkeypatch.delenv("SPACEDIVE_LOCAL", raising=False)
    monkeypatch.delenv("SPACEDIVE_LOCAL_VISION_MODEL", raising=False)
    scr.CACHE.clear()
    yield
    scr.CACHE.clear()


def enriched(name: str, goal: str | None = None) -> dict:
    return multimodal.enrich(ax_screen(name), goal or GOALS[name], frame=frame(name))


def by_label(screen: dict, label: str) -> dict:
    return next(a for a in screen["actions"] if a.get("source") == "vision" and a["label"] == label)


# ------------------------------------------------------------------ settings


def test_modes_and_aliases(monkeypatch):
    assert multimodal.mode() == "auto"
    for v, want in (("always", "always"), ("on", "always"), ("off", "off"), ("0", "off"), ("weird", "auto")):
        monkeypatch.setenv("SPACEDIVE_VISION", v)
        assert multimodal.mode() == want


def test_auto_reads_pixels_only_when_ax_is_poor_or_canvas_like(monkeypatch):
    rich = ax_screen("calendar")
    rich["actions"] = [*[{"id": f"e{i}", "kind": "click", "label": f"B{i}", "node": i} for i in range(20)], *rich["actions"]]
    rich["app"], rich["title"] = "Mail", "Inbox"
    assert multimodal.needs_vision(rich, "reply to Sam") == (False, "AX is enough")
    assert multimodal.needs_vision(rich, "drag the whale clip")[0]                      # visual goal
    assert multimodal.needs_vision({**rich, "app": "Calendar"}, "x")[0]                  # canvas app
    assert multimodal.needs_vision({**rich, "title": "2048"}, "x")[0]                    # canvas page
    assert multimodal.needs_vision(ax_screen("timeline"), "x")[1].startswith("few AX")   # poor AX
    monkeypatch.setenv("SPACEDIVE_VISION", "always")
    assert multimodal.needs_vision(rich, "reply to Sam") == (True, "always")
    monkeypatch.setenv("SPACEDIVE_VISION", "off")
    assert multimodal.needs_vision(ax_screen("timeline"), "drag the clip") == (False, "off")


def test_off_never_captures_and_leaves_the_screen_alone(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_VISION", "off")
    cache = scr.FrameCache(capture=Mock(side_effect=AssertionError("captured")))
    s = ax_screen("calendar")
    assert multimodal.enrich(s, "click Thursday 10:00", cache=cache) is s
    cache.prime()
    assert multimodal.fallback_mode() == "off" and not vision.offered(0)


def test_no_capture_means_ax_only_and_same_object():
    s = ax_screen("calendar")
    assert multimodal.enrich(s, "x") is s           # SPACEDIVE_NO_CAPTURE: capture refused, AX decides alone
    assert scr.capture_front() is None


def test_local_mode_keeps_on_device_vision_and_uses_the_local_model_as_fallback(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    monkeypatch.setenv("AUTODO_VISION", "off")       # what local.apply_env sets: no hosted Spacedive boxes
    assert multimodal.mode() == "auto" and multimodal.fallback_mode() == "off"
    monkeypatch.setenv("SPACEDIVE_LOCAL_VISION_MODEL", "gemma4")
    assert multimodal.fallback_mode() == "chat" and vision.offered(0)
    monkeypatch.delenv("SPACEDIVE_LOCAL")
    monkeypatch.setenv("AUTODO_VISION", "auto")
    assert multimodal.fallback_mode() == "jev"


# ------------------------------------------------------------------ on-device reading on fixtures


@ondev
def test_calendar_grid_cell_for_thursday_10():
    s = enriched("calendar")
    cell = by_label(s, "Thu 17 · 10:00")
    assert cell["role"].startswith("grid cell")
    slot = truth_rect("calendar", "slot")
    assert inside(cell["at"]["x"], cell["at"]["y"], slot)
    assert abs(cell["rect"]["x"] - slot[0]) <= 4 and abs(cell["rect"]["y"] - slot[1]) <= 4
    assert s["vision"]["used"] and s["vision"]["elements"] >= 84
    assert s["fingerprint"] != ax_screen("calendar")["fingerprint"]


@ondev
def test_timeline_whale_text_grows_to_the_whole_clip_despite_the_playhead():
    s = enriched("timeline")
    whale = by_label(s, "whale")
    want = truth_rect("timeline", "whale")
    r = whale["rect"]
    assert abs(r["x"] - want[0]) <= 3 and abs(r["x"] + r["w"] - want[2]) <= 3 and abs(r["y"] - want[1]) <= 3
    assert inside(whale["at"]["x"], whale["at"]["y"], want) and whale["role"].startswith("box with text")


@ondev
def test_vision_elements_skip_what_ax_already_has_and_come_before_keys():
    s = ax_screen("calendar")
    s["actions"].insert(0, {"id": "e0", "kind": "click", "label": "Thu 17", "role": "AXButton", "node": 99,
                            "rect": {"x": ORIGIN[0] + 650, "y": ORIGIN[1] + 80, "w": 60, "h": 25}})
    out = multimodal.enrich(s, GOALS["calendar"], frame=frame("calendar"))
    labels = [a["label"] for a in out["actions"] if a.get("source") == "vision"]
    assert "Thu 17" not in labels and "Mon 14" in labels
    kinds = [a["kind"] for a in out["actions"]]
    assert kinds.index("wait") > max(i for i, a in enumerate(out["actions"]) if a.get("source") == "vision")
    assert {"key:arrow_left", "key:arrow_right"} <= {a["id"] for a in out["actions"]}








# ------------------------------------------------------------------ the decision gets AX + on-device elements


@ondev
def test_decision_payload_has_ax_and_vision_elements_and_no_image(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    sent = {}

    def post(_u, _k, body, headers=None):
        sent.update(body)
        ids = body["questions"]["click_target"]["criteria"]
        target = next(i for i, c in ids.items() if c["element"].endswith("Thu 17 · 10:00"))
        op = body["questions"]["operation"]["criteria"]
        return {"answers": {"operation": {"choice": "CLICK", "confidence": 0.9, "probabilities": {k: (1.0 if k == "CLICK" else 0.0) for k in op}},
                            "click_target": {"choice": target, "confidence": 0.9, "probabilities": {k: (1.0 if k == target else 0.0) for k in ids}}}}

    monkeypatch.setattr(policy, "post_json", post)
    s = enriched("calendar")
    d = policy.choose(s, GOALS["calendar"], [], text_model=True, batch=False)
    labels = [e["label"] for e in sent["state"]["elements"]]
    assert "Today" in labels and "Thu 17 · 10:00" in labels           # AX and on-device in ONE list
    assert "image_url" not in str(sent) and "base64" not in str(sent)  # no pixels leave the Mac
    assert d["choice"] == by_label(s, "Thu 17 · 10:00")["id"]


def make_agent(first, observed):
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
    a.goal_text = "x"
    a.desktop = Mock(fresh=Mock(return_value=True), observe=Mock(side_effect=list(observed)),
                     screenshot=Mock(return_value="x" * 5000), view=Mock(return_value=first["view"]))
    a.state = {"screen": first, "decision": None, "goal": "x", "history": [], "decisions": [], "status": "predicted",
               "started_at": time.perf_counter(), "record": False, "text_calls": [], "elapsed_ms": 0}
    return a


def vision_screen():
    s = ax_screen("timeline")
    s["actions"].insert(0, {"id": "v1", "node": "v1", "kind": "click", "label": "whale", "role": "box with text (seen on screen)",
                            "source": "vision", "rect": {"x": 389, "y": 609, "w": 314, "h": 57}, "at": {"x": 546, "y": 637}})
    return s


def test_agent_clicks_a_vision_element_at_its_box_centre():
    first = vision_screen()
    after = ax_screen("timeline")
    a = make_agent(first, [after])
    a.state["decision"] = {"choice": "v1", "operation": "CLICK", "target": "1", "confidence": 0.9, "probabilities": {"v1": 0.9},
                           "latency_ms": 10, "usage": {}, "selected_text": None, "batch": []}
    a.command("act", {"fingerprint": first["fingerprint"]})
    a.desktop.click_at.assert_called_once_with(546, 637, first)
    a.desktop.act.assert_not_called()                                    # never an AX call with a vision node
    assert a.state["history"][-1]["action"] == "whale"


def test_agent_refuses_a_vision_click_on_a_changed_screen():
    first = vision_screen()
    a = make_agent(first, [])
    a.desktop.fresh.return_value = False
    a.state["decision"] = {"choice": "v1", "operation": "CLICK", "target": "1", "confidence": 0.9, "probabilities": {"v1": 0.9},
                           "latency_ms": 10, "usage": {}, "selected_text": None, "batch": []}
    with pytest.raises(StaleScreen):
        a.command("act", {"fingerprint": first["fingerprint"]})
    a.desktop.click_at.assert_not_called()


def test_cloud_fallback_sends_only_the_front_window_from_memory(monkeypatch):
    monkeypatch.setenv("AUTODO_VISION", "auto")
    first = ax_screen("timeline")
    first["vision"] = {"used": True}
    f = frame("timeline")
    scr.CACHE.put(f)
    a = make_agent(first, [ax_screen("timeline")])
    a.locate.return_value = {"found": True, "centre": {"x": 0.5, "y": 0.5}, "box": {"top": 0.4, "bottom": 0.6, "left": 0.4, "right": 0.6},
                             "confidence": 0.9, "visible": 0.9}
    a.state["decision"] = {"choice": policy.LOOK, "operation": policy.LOOK, "target": None, "confidence": 0.9,
                           "probabilities": {policy.LOOK: 0.9}, "latency_ms": 10, "usage": {}, "selected_text": None, "batch": []}
    a.command("act", {"fingerprint": first["fingerprint"]})
    a.desktop.screenshot.assert_not_called()                             # not the whole screen
    shot = a.locate.call_args.args[1]
    assert len(shot) > 2000
    b = f.bounds
    a.desktop.click_at.assert_called_once_with(b["x"] + 0.5 * b["w"], b["y"] + 0.5 * b["h"], first)


def test_jpeg_fallback_is_downscaled_to_1280():
    import base64
    import io

    from PIL import Image

    big = scr.frame_from_file(str(Path(__file__).parent / "fixtures" / "vision" / "timeline.png"))
    img = Image.open(io.BytesIO(base64.b64decode(scr.jpeg_b64(big.image))))
    assert img.format == "JPEG" and max(img.size) == 1280


def test_chat_locate_parses_a_box_and_fails_closed():
    ok = {"choices": [{"message": {"content": '{"found": true, "box": {"left": 0.2, "top": 0.6, "right": 0.4, "bottom": 0.7}, "confidence": 0.8}'}}]}
    out = multimodal.chat_locate("whale", "QUJD", post=lambda *_a: ok)
    assert out["found"] and out["centre"] == pytest.approx({"x": 0.3, "y": 0.65})
    bad = {"choices": [{"message": {"content": '{"found": true, "box": {"left": 0, "top": 0, "right": 1, "bottom": 1}, "confidence": 0.9}'}}]}
    assert not multimodal.chat_locate("whale", "QUJD", post=lambda *_a: bad)["found"]
    assert not multimodal.chat_locate("whale", "QUJD", post=Mock(side_effect=RuntimeError("down")))["found"]


def test_frame_cache_prime_get_invalidate_clear(monkeypatch):
    monkeypatch.setattr(scr, "capture_allowed", lambda: True)
    f = frame("calendar", pid=7)
    capture = Mock(return_value=f)
    cache = scr.FrameCache(capture=capture)
    monkeypatch.setattr(scr, "front_window", lambda pid=None: None)
    monkeypatch.setattr(multimodal, "read", lambda fr: {"texts": [], "ms": 1})
    cache.prime()
    assert cache.get(7) is f and capture.call_count == 1                 # primed at key-down, reused
    cache.invalidate()
    cache.get(7)
    assert capture.call_count == 2                                       # after an action: re-capture
    cache.clear()
    assert cache._frame is None


def test_doctor_screen_recording_is_optional_with_a_note_about_vision():
    from spacedive import doctor

    perms = {"accessibility": True, "input_monitoring": True, "screen_recording": False, "microphone": "granted", "speech": "granted"}
    on = {c.id: c for c in doctor.evaluate(perms, "Spacedive", 26, vision=True)}["screen_recording"]
    off = {c.id: c for c in doctor.evaluate(perms, "Spacedive", 26, vision=False)}["screen_recording"]
    assert not on.required and on.status == "optional" and "Screen & System Audio Recording: turn on Spacedive" in on.fix
    assert "blind to canvases" in on.detail
    assert not off.required and off.status == "optional"


def test_doctor_never_requests_the_permission():
    src = (Path(__file__).resolve().parent.parent / "spacedive" / "see" / "screen.py").read_text()
    src += (Path(__file__).resolve().parent.parent / "spacedive" / "doctor.py").read_text()
    assert "CGRequestScreenCaptureAccess" not in src


# ------------------------------------------------------------------ live (real models, fixture images)


def _live_choose(name: str) -> tuple[dict, dict, int]:
    s = enriched(name)
    t0 = time.perf_counter()
    d = policy.choose(s, GOALS[name], [], text_model=True, batch=False)
    return s, d, round((time.perf_counter() - t0) * 1000)


def _acted_on(s: dict, d: dict) -> dict:
    """The element a decision acts on: an offered control (choice = its id), or a pointer gesture's target
    (CLICK_AT and friends since the real-screen gym: choice = the operation, the element in d["pointer"])."""
    if d.get("pointer"):
        return d["pointer"]["target"]
    return next(x for x in s["actions"] if x["id"] == d["choice"])


@live
@ondev
def test_live_calendar_decision_picks_the_thursday_10_cell():
    s, d, ms = _live_choose("calendar")
    a = _acted_on(s, d)
    print(f"\n  calendar: {d['operation']} {a.get('label')} in {ms} ms")
    assert inside(a["at"]["x"], a["at"]["y"], truth_rect("calendar", "slot"))


@live
@ondev
def test_live_timeline_decision_picks_the_whale_clip():
    s, d, ms = _live_choose("timeline")
    a = _acted_on(s, d)
    print(f"\n  timeline: {d['operation']} {a.get('label')} in {ms} ms")
    assert inside(a["at"]["x"], a["at"]["y"], truth_rect("timeline", "whale"))


@live
@pytest.mark.parametrize("name,goal,key", [
    pytest.param("calendar", "click the empty Thursday 10:00 slot", "slot",
                 marks=pytest.mark.xfail(reason="cloud box misses empty grid cells (1/5); on-device path is 8/8", strict=False)),
                                          ("timeline", "click the clip named whale", "whale")])
def test_live_cloud_fallback_box_on_the_window_crop(name, goal, key):
    f = frame(name)
    out = vision.locate(goal, scr.jpeg_b64(f.image), [])
    print(f"\n  jev-1.14 {name}: found={out['found']} {out.get('reason', '')} in {out['latency_ms']} ms")
    assert out["found"]
    x, y = f.to_screen(out["centre"]["x"], out["centre"]["y"])
    assert inside(x, y, truth_rect(name, key))


@live
@pytest.mark.parametrize("name,goal,key", [("calendar", "click the empty Thursday 10:00 slot", "slot"),
                                          ("timeline", "click the clip named whale", "whale")])
def test_live_second_look_model_on_the_window_crop(name, goal, key):
    """The second look (SPACEDIVE_VISION_CHAT_MODEL, default gemini-3.5-flash) lands inside the target."""
    f = frame(name)
    out = multimodal.chat_locate(goal, scr.jpeg_b64(f.image), [])
    print(f"\n  second look {name}: found={out['found']} {out.get('reason', '')} in {out['latency_ms']} ms")
    reason = out.get("reason", "")
    if "connection failed" in reason or "returned HTTP 5" in reason or "unavailable" in reason:
        pytest.skip(f"provider outage, not a placement result: {reason}")  # the network, not the second look
    assert out["found"]
    x, y = f.to_screen(out["centre"]["x"], out["centre"]["y"])
    assert inside(x, y, truth_rect(name, key))


def test_post_json_retries_transient_provider_errors(monkeypatch):
    """A 502 from the router or a refused connection is tried again; a 400 or a timeout is not (fast failure)."""
    import httpx

    monkeypatch.setattr(policy.time, "sleep", lambda s: None)
    calls: list[int] = []

    def answers(*codes):
        def post(url, json=None, headers=None):
            calls.append(1)
            code = codes[min(len(calls), len(codes)) - 1]
            if code == "refused":
                raise httpx.ConnectError("refused")
            if code == "timeout":
                raise httpx.ReadTimeout("slow")
            return httpx.Response(code, json={"ok": code}, request=httpx.Request("POST", url))
        return post

    monkeypatch.setattr(policy.CLIENT, "post", answers(502, "refused", 200))
    assert policy.post_json("https://x/chat", "k", {}) == {"ok": 200} and len(calls) == 3
    calls.clear()
    monkeypatch.setattr(policy.CLIENT, "post", answers(400))
    with pytest.raises(RuntimeError, match="HTTP 400"):
        policy.post_json("https://x/chat", "k", {})
    assert len(calls) == 1
    calls.clear()
    monkeypatch.setattr(policy.CLIENT, "post", answers("timeout"))
    with pytest.raises(RuntimeError, match="connection failed"):
        policy.post_json("https://x/chat", "k", {})
    assert len(calls) == 1
