"""`spacedive try`: a 30-second self test that never touches the screen.

    spacedive try            key, router (3 sentences), one spoken command the way Spacedive plans it ("open Safari"),
                             one click decision on a recorded window, voice, microphone
    spacedive try --json     the same as JSON

Nothing is clicked, typed or opened: the click decision is made on a recorded Mail window (text only), the voice is
rendered into a file (not played), the planned command is only planned (Safari is not opened), and the microphone
state is only read. Costs a fraction of a cent (3 router calls, 1 command plan, 1 Spacedive decision).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

ROUTER_LIMIT_S = 1.0     # the router should answer within this ("slow" above it, a failure above ROUTER_FAIL_S)
ROUTER_FAIL_S = 3.0
DECISION_LIMIT_S = 1.5   # one Spacedive click decision
STEP_TIMEOUT_S = 8.0     # a step that hangs longer counts as failed; the test goes on

ROUTES = {
    "desktop": "Click and type in the Mac app that is in front: any native app, menus, settings, forms.",
    "ask": "A question about what is on the screen or how to do something in the app in front: explain and point, do not act.",
    "document": "A question about the document or file open in front (PDF, Word, text): summarise it, find something in it, explain it.",
    "apple": "Apple Notes, Reminders or Calendar: make a note, a reminder, a calendar event, or read them.",
    "ignore": "Not a command for the computer: chatter, thinking aloud, a remark, a question that needs no action.",
    "browser": "Work on websites: open pages, search, read, click, fill forms.",
}
SENTENCES = [
    ("turn on dark mode in the settings app", "desktop"),
    ("remind me tomorrow at 9 to call the bank", "apple"),
    ("Wo ist der Teilen-Knopf?", "ask"),
]
GOAL = "write Sam Miller an email with the subject Lunch"
COMMAND, COMMAND_FRONT, COMMAND_APP = "open Safari", "Finder", "Safari"  # planned like a real command, never run


@dataclass
class Result:
    name: str
    status: str      # pass | fail | slow (worked, but slower than it should) | later (macOS asks on first use) | skip
    ms: int
    detail: str
    fix: str = ""


def recorded_mail_window() -> dict[str, Any]:
    """A Mail compose window as Spacedive reads it through Accessibility (recorded shape; no real screen)."""
    from spacedive.see.desktop import KEYS, fingerprint

    acts: list[dict[str, Any]] = []

    def add(kind: str, label: str, role: str) -> None:
        n = len(acts)
        acts.append({"id": f"e{n + 1}", "kind": kind, "label": label, "role": role, "value": "", "node": 100 + n,
                     "rect": {"x": 100 + n * 3, "y": 80 + n * 22, "w": 120, "h": 20}})
        if kind == "fill":
            acts.append({"id": f"e{n + 2}", "kind": "click", "label": f"Focus {label}", "role": role, "value": "", "node": 100 + n,
                         "rect": acts[-1]["rect"]})

    add("fill", "To:", "AXTextField")
    add("fill", "Subject:", "AXTextField")
    add("fill", "Message body", "AXTextArea")
    for b in ("Send", "Attach", "Format", "Close"):
        add("click", b, "AXButton")
    for row in ("Inbox", "Drafts", "Sent", "Sam Miller — Lunch tomorrow?"):
        add("click", row, "AXStaticText")
    acts.append({"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": 560, "at": None})
    for k, d in KEYS.items():
        acts.append({"id": f"key:{k}", "kind": "key", "label": d, "key": k})
    st = {"app": "Mail", "pid": 4242, "title": "New Message", "url": "Mail · New Message",
          "text": "New Message\nTo:\nCc:\nSubject:\nInbox\nSam Miller\nLunch tomorrow?",
          "actions": acts, "marker": [4242, "New Message", []], "page_key": [4242, "New Message", []], "guards": {},
          "view": {"x": 0, "y": 0, "w": 1512, "h": 982}}
    st["fingerprint"] = fingerprint(st)
    return st


def _timed(fn: Callable[[], Any], timeout: float = STEP_TIMEOUT_S) -> tuple[Any, BaseException | None, int]:
    """Run fn in a thread; give up after `timeout` (the thread is left to finish on its own)."""
    box: dict[str, Any] = {}

    def go() -> None:
        try:
            box["v"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["e"] = e

    t0 = time.perf_counter()
    th = threading.Thread(target=go, daemon=True)
    th.start()
    th.join(timeout)
    ms = int((time.perf_counter() - t0) * 1000)
    if th.is_alive():
        return None, TimeoutError(f"nothing came back in {timeout:.0f} s"), ms
    return box.get("v"), box.get("e"), ms


# ------------------------------------------------------------------ steps

def step_key(client=None) -> Result:
    from spacedive import apikey

    v, err, ms = _timed(lambda: apikey.current(client=client))
    if err or v is None:
        return Result("key", "fail", ms, str(err), "Check the internet connection.")
    st, res = v
    note = (" Note: " + " ".join(res.notes)) if res.notes else ""
    detail = f"{st.masked} from {st.source}: {st.message}{note}" if st.masked else st.message
    return Result("key", "pass" if st.status in apikey.OK_STATES else "fail", st.ms or ms, detail, st.fix)


def step_router(chat=None) -> list[Result]:
    from spacedive import router
    from spacedive.brain import llm

    chat = chat or llm.chat_json
    out = []
    for text, want in SENTENCES:
        got, err, ms = _timed(lambda text=text: router.decide(text, ROUTES, chat=chat))
        if err:
            out.append(Result("router", "fail", ms, f'"{text}": {err}', "Run: spacedive key"))
            continue
        right = got == want
        fast = ms <= ROUTER_LIMIT_S * 1000
        why = "" if right else f" (expected {want})"
        slow = "" if fast else f" (slower than {ROUTER_LIMIT_S:.0f} s)"
        status = "fail" if not right or ms > ROUTER_FAIL_S * 1000 else ("pass" if fast else "slow")
        out.append(Result("router", status, ms, f'"{text}" -> {got}{why}{slow}',
                          "" if fast else "A slow network or a busy model. Run it again; if it stays slow, try another Wi-Fi."))
    return out


def step_command(evaluate: Callable[[str, str], Any] | None = None) -> Result:
    """The path a real spoken command takes (Brain().evaluate, the same request and model), not the router's chat
    call: "open Safari" with Finder in front must plan open_app Safari. Only planned; nothing is opened."""
    def plan() -> Any:
        if evaluate is not None:
            return evaluate(COMMAND, COMMAND_FRONT)
        from spacedive.brain.brain import Brain

        return Brain().evaluate(COMMAND, front=COMMAND_FRONT)

    p, err, ms = _timed(plan)
    if isinstance(err, SystemExit):  # Brain() without a key
        return Result("command", "fail", ms, str(err.code or "no key"), "Run: spacedive key")
    if err or p is None:
        return Result("command", "fail", ms, f'"{COMMAND}": the model did not answer: {err or "no plan"}', "Run: spacedive key")
    action = getattr(p, "action", "?")
    if action == "no_model":
        from spacedive.brain import providers

        return Result("command", "fail", ms, f'"{COMMAND}": no model yet', providers.no_model_line())
    app = str((getattr(p, "args", None) or {}).get("app") or "")
    right = action == "open_app" and app.lower() == COMMAND_APP.lower()
    fast = ms <= DECISION_LIMIT_S * 1000
    got = f"{action} {app}".strip()
    status = "fail" if not right or ms > ROUTER_FAIL_S * 1000 else ("pass" if fast else "slow")
    return Result("command", status, ms,
                  f'"{COMMAND}" (Finder in front) -> {got}' + ("" if right else f" (expected open_app {COMMAND_APP})")
                  + ("" if fast else f" (slower than {DECISION_LIMIT_S} s)"),
                  "" if right and fast else ("Run it again; if it stays slow, try another Wi-Fi." if right else "Run: spacedive key"))


def step_decision(choose=None) -> Result:
    from spacedive.brain import policy

    screen = recorded_mail_window()
    choose = choose or (lambda: policy.choose(screen, GOAL, [], text_model=False, vision=False, batch=False))
    d, err, ms = _timed(choose)
    if err or not isinstance(d, dict):
        return Result("click decision", "fail", ms, f"The model did not answer: {err or 'no decision'}", "Run: spacedive key")
    labels = {a["id"]: a.get("label", "") for a in screen["actions"]}
    what = d.get("operation", "?")
    target = labels.get(d.get("choice", ""), d.get("choice", ""))
    sensible = what in ("TYPE_TEXT", "CLICK") and target in ("To:", "Focus To:", "Subject:", "Focus Subject:", "Message body",
                                                              "Focus Message body", "Sam Miller — Lunch tomorrow?")
    fast = ms <= DECISION_LIMIT_S * 1000
    text = f' "{d["selected_text"]}"' if d.get("selected_text") else ""
    return Result("click decision", "pass" if sensible and fast else "fail", ms,
                  f"recorded Mail window, goal \"{GOAL}\": {what} {target}{text} ({d.get('model') or 'jev'})"
                  + ("" if sensible else " (not a sensible first step)") + ("" if fast else f" (slower than {DECISION_LIMIT_S} s)"))


def step_voice(out_dir: Path | None = None, run: Callable = subprocess.run) -> Result:
    """Render one sentence with the Mac's voice into a file. Played: never."""
    from spacedive import setup

    text = setup.ready_text()
    try:
        from spacedive.voice.tts import say_voice_for

        voice = say_voice_for(text)
    except Exception:  # noqa: BLE001
        voice = ""
    d = Path(out_dir or tempfile.mkdtemp(prefix="spacedive-try-"))
    f = d / "ready.aiff"
    cmd = ["/usr/bin/say", *(["-v", voice] if voice else []), "-o", str(f), text]
    r, err, ms = _timed(lambda: run(cmd, capture_output=True, timeout=STEP_TIMEOUT_S))
    size = f.stat().st_size if f.exists() else 0
    if err or getattr(r, "returncode", 1) != 0 or size < 1000:
        return Result("voice", "fail", ms, f"the Mac voice made no sound file ({err or getattr(r, 'stderr', b'')!s:.80})",
                      "System Settings > Accessibility > Spoken Content: pick a System voice and let it download.")
    quiet = ""
    try:
        from spacedive.voice import talk  # type: ignore[attr-defined]

        if not talk.say_voice_ok(voice):
            quiet = "; a basic voice, so Spacedive stays quiet and shows captions (a Premium or Enhanced voice fixes that)"
    except ImportError:
        pass
    return Result("voice", "pass", ms, f"rendered \"{text}\" with {voice or 'the default voice'} ({size // 1024} KB, not played){quiet}")


def step_elevenlabs(client=None) -> Result | None:
    from spacedive import apikey

    k, src = apikey.eleven_key()
    if not k:
        return None
    st, err, ms = _timed(lambda: apikey.check_elevenlabs(k, client=client))
    if err:
        return Result("ElevenLabs", "fail", ms, str(err))
    return Result("ElevenLabs", "pass" if st.status == "ok" else "fail", st.ms or ms, f"{st.masked} from {src}: {st.message}", st.fix)


def mic_state(data: Path | None = None, probe: Callable[[], dict] | None = None) -> tuple[str, str]:
    """(state, whose): from Spacedive.app's last start when there is one, else this terminal's, read only."""
    from spacedive import doctor

    f = (data or doctor.home()) / "runtime" / "permissions.json"
    try:
        saved = json.loads(f.read_text())
        return str(saved.get("perms", {}).get("microphone", "unknown")), f"Spacedive.app, at its last start ({saved.get('time', '?')})"
    except (OSError, ValueError):
        pass
    if doctor.inside_our_app():
        return str((probe or doctor.probe)().get("microphone", "unknown")), "Spacedive.app"
    p = (probe or _mic_only)()
    return str(p.get("microphone", "unknown")), "this terminal (Spacedive.app has not started yet)"


def _mic_only() -> dict:
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio  # type: ignore

        return {"microphone": {0: "not_asked", 1: "restricted", 2: "denied", 3: "granted"}.get(
            int(AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)), "unknown")}
    except Exception:  # noqa: BLE001
        return {"microphone": "unknown"}


def step_mic(**kw) -> Result:
    t0 = time.perf_counter()
    state, whose = mic_state(**kw)
    ms = int((time.perf_counter() - t0) * 1000)
    if state == "granted":
        return Result("microphone", "pass", ms, f"allowed for {whose}")
    if state == "not_asked":
        return Result("microphone", "later", ms, f"not asked yet for {whose}; macOS asks the first time you speak")
    if state in ("denied", "restricted"):
        return Result("microphone", "fail", ms, f"{state} for {whose}",
                      "System Settings > Privacy & Security > Microphone: turn on Spacedive.")
    return Result("microphone", "skip", ms, f"could not read it for {whose}")


# ------------------------------------------------------------------ run

def run(out=print, steps: dict[str, Callable[[], Any]] | None = None) -> list[Result]:
    from spacedive import local

    if local.enabled():
        out("Local only mode: `spacedive try` checks the hosted models. Run without --local / SPACEDIVE_LOCAL.")
        return []
    s = steps or {}
    results: list[Result] = []

    def add(r: Result | list[Result] | None) -> None:
        for x in (r if isinstance(r, list) else [r] if r else []):
            results.append(x)
            out(line(x))

    out("Spacedive self test (nothing on screen is touched)\n")
    from spacedive.brain import llm

    add(s.get("key", lambda: step_key(client=llm.shared_client()))())  # same kept-alive connection the router uses
    add(s.get("router", step_router)())
    add(s.get("command", step_command)())
    add(s.get("decision", step_decision)())
    add(s.get("voice", step_voice)())
    add(s.get("elevenlabs", step_elevenlabs)())
    add(s.get("mic", step_mic)())
    return results


MARK = {"pass": "pass ", "fail": "FAIL ", "slow": "slow ", "later": "later", "skip": "-    "}


def line(r: Result) -> str:
    t = f"{r.ms:>5} ms" if r.ms else "        "
    s = f"  {MARK.get(r.status, r.status)}  {r.name:<15}{t}   {r.detail}"
    return s + (f"\n{'':>33}-> {r.fix}" if r.fix and r.status in ("fail", "slow") else "")


def summary(results: list[Result], total_s: float) -> str:
    fails = [r for r in results if r.status == "fail"]
    passed = sum(r.status == "pass" for r in results)
    slow = sum(r.status == "slow" for r in results)
    note = f" ({slow} slow: run it again)" if slow else ""
    if not fails:
        return f"\n{passed} of {len(results)} passed in {total_s:.1f} s{note}. Start it: spacedive"
    return f"\n{len(fails)} failed, {passed} passed in {total_s:.1f} s. See the -> lines above."


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    from spacedive import config  # noqa: F401  (loads .env and the Keychain key, exactly like Spacedive does)

    t0 = time.perf_counter()
    if "--json" in args:
        results = run(out=lambda *_: None)
        print(json.dumps({"results": [asdict(r) for r in results], "seconds": round(time.perf_counter() - t0, 2)}, indent=2))
    else:
        results = run()
        if results:  # local only mode prints its own line and runs nothing
            print(summary(results, time.perf_counter() - t0))
    return 1 if any(r.status == "fail" for r in results) else 0


if __name__ == "__main__":
    os.environ.setdefault("SPACEDIVE_BUDDY_OFF", "1")
    sys.exit(main())
