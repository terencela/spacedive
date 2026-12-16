"""Latency benchmark with live model calls on recorded/fake screens. No clicks, no UI automation.

    uv run python scripts/bench_latency.py            # 10 runs per case
    uv run python scripts/bench_latency.py -n 5 --only router,step

Cases (p50 / p95 over n warm runs; the first, cold call is reported separately):
  intent   Brain.evaluate (the per-utterance Spacedive fan-out)          jev-1.13 vs jev-1.14
  router   route one command                                       fast text model(s) vs a Spacedive choice
  step     one desktop decision on a fake Mail compose screen      jev-1.13 vs jev-1.14, batch heads on/off
  ask      explain/ask call with controls + screenshot             fast vision model(s)
  vision   screenshot → Spacedive 1.14 box (AUTODO_VISION fallback)       + whether the box hit the drawn target
  eager    final transcript → first decision ready                 sequential (old) vs prepared on the partial (new)
  local    local only (SPACEDIVE_LOCAL=1, Ollama running): router JSON, router as a typed choice, one desktop decision
           SPACEDIVE_LOCAL=1 uv run python scripts/bench_latency.py --only local -n 5

OPENROUTER_API_KEY comes from .env (this checkout or a parent checkout); it is never printed.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_env() -> None:
    for d in [ROOT, *ROOT.parents]:
        env = d / ".env"
        if env.is_file():
            for line in env.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
            return


_load_env()
os.environ.setdefault("SPACEDIVE_BUDDY_OFF", "1")

from spacedive import config  # noqa: E402  (after .env)
from spacedive.brain import llm, policy, vision  # noqa: E402

Spacedive = ["typesafe/jev-1.13", "typesafe/jev-1.14"]
FAST = [("google/gemini-3.8-flash", None), ("openai/gpt-6-luna", {"effort": "none"})]

ROUTES = {
    "desktop": "Click and type in the Mac app that is in front: any native app, menus, settings, forms.",
    "ask": "A question about what is on the screen or how to do something in the app in front: explain and point, do not act.",
    "document": "A question about the document or file open in front (PDF, Word, text): summarise it, find something in it, explain it.",
    "apple": "Apple Notes, Reminders or Calendar: make a note, a reminder, a calendar event, or read them.",
    "routine": "Set up a repeating task on a schedule (every day, every Monday at 9, weekdays at 17:00).",
    "ignore": "Not a command for the computer: chatter, thinking aloud, a remark, a question that needs no action.",
    "browser": "Work on websites: open pages, search, read, click, fill forms.",
    "draw": "Draw or change a building model in BimCraft: walls, doors, windows, floors, levels, grids.",
}
ROUTER_CASES = [
    ("Antworte Sam in Mail, dass ich morgen komme", "desktop"),
    ("Wo ist der Teilen-Knopf?", "ask"),
    ("Fasse dieses PDF zusammen", "document"),
    ("Erinnere mich morgen um 9 an den Zahnarzt", "apple"),
    ("Jeden Montag um 9 Uhr öffne meine Mails", "routine"),
    ("ich glaube das Wetter wird schön", "ignore"),
    ("Find the cheapest flight to London on Google Flights", "browser"),
    ("Zeichne eine Wand von 5 Metern mit einer Tür", "draw"),
    ("turn on dark mode in the settings app", "desktop"),
    ("how do I change the line weight here?", "ask"),
]


def fake_mail_screen() -> dict[str, Any]:
    """A recorded-shape Mail compose window: 3 fields, toolbar, sidebar rows, keys, apps (no real AX)."""
    from spacedive.see.desktop import KEYS, fingerprint

    acts: list[dict[str, Any]] = []
    node = 100

    def add(kind: str, label: str, role: str, value: str = "") -> None:
        nonlocal node
        node += 1
        acts.append({"id": f"e{len(acts) + 1}", "kind": kind, "label": label, "role": role, "value": value, "node": node,
                     "rect": {"x": 100 + len(acts) * 3, "y": 80 + len(acts) * 22, "w": 120, "h": 20}})
        if kind == "fill":
            acts.append({"id": f"e{len(acts) + 1}", "kind": "click", "label": f"Focus {label}", "role": role, "value": value, "node": node,
                         "rect": acts[-1]["rect"]})

    add("fill", "To:", "AXTextField")
    add("fill", "Subject:", "AXTextField")
    add("fill", "Message body", "AXTextArea")
    for b in ["Send", "Attach", "Format", "Photo Browser", "Show Fonts", "Show Colors", "Close", "Minimize", "Zoom"]:
        add("click", b, "AXButton")
    for i, row in enumerate(["Inbox", "VIPs", "Flagged", "Drafts", "Sent", "Junk", "Trash", "Archive", "Sam Miller — Lunch tomorrow?",
                             "Anna Keller — Offerte Q1", "GitHub — [jev] PR #212", "Swisscom — Rechnung Dezember"]):
        add("click", row, "AXRow" if i > 7 else "AXStaticText")
    acts.append({"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": 560, "at": None})
    acts.append({"id": "wait", "kind": "wait", "label": "Wait for the screen to update"})
    for k, d in KEYS.items():
        acts.append({"id": f"key:{k}", "kind": "key", "label": d, "key": k})
    for app in ["Google Chrome", "Mail", "Notes", "Finder", "Calendar", "Slack", "Cursor", "Terminal", "System Settings"]:
        if app != "Mail":
            acts.append({"id": f"app:{app}", "kind": "open_app", "label": app, "app": app})
    st = {"app": "Mail", "pid": 4242, "title": "New Message", "url": "Mail · New Message",
          "text": "New Message\nTo:\nCc:\nSubject:\nInbox\nSam Miller\nLunch tomorrow?\nAnna Keller\nOfferte Q1",
          "actions": acts, "marker": [4242, "New Message", []], "page_key": [4242, "New Message", []], "guards": {},
          "view": {"x": 0, "y": 0, "w": 1512, "h": 982}}
    st["fingerprint"] = fingerprint(st)
    return st


def synthetic_shot(target_box: tuple[int, int, int, int] = (1180, 110, 1290, 150)) -> tuple[str, tuple[float, float, float, float]]:
    """A 1512x982 'canvas app' screenshot (JPEG, base64) with a toolbar; the red 'Save' button is the target."""
    from PIL import Image, ImageDraw

    w, h = 1512, 982
    im = Image.new("RGB", (w, h), (236, 236, 236))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w, 40), fill=(210, 210, 214))
    d.rectangle((0, 40, w, 160), fill=(248, 248, 250))
    for i, label in enumerate(["Wall", "Door", "Window", "Floor", "Grid", "Undo"]):
        x = 30 + i * 130
        d.rectangle((x, 110, x + 110, 150), outline=(90, 90, 90), fill=(255, 255, 255))
        d.text((x + 30, 124), label, fill=(20, 20, 20))
    d.rectangle(target_box, fill=(200, 30, 30))
    d.text((target_box[0] + 38, target_box[1] + 14), "Save", fill=(255, 255, 255))
    d.rectangle((60, 200, 1450, 940), fill=(255, 255, 255), outline=(150, 150, 150))
    for gx in range(60, 1450, 80):
        d.line((gx, 200, gx, 940), fill=(230, 230, 240))
    d.rectangle((300, 400, 900, 412), fill=(60, 60, 60))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    x0, y0, x1, y1 = target_box
    return base64.b64encode(buf.getvalue()).decode(), (x0 / w, y0 / h, x1 / w, y1 / h)


# ------------------------------------------------------------------ timing


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return float("nan")
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


ROWS: list[dict[str, Any]] = []


def bench(case: str, variant: str, fn: Callable[[int], Any], n: int, check: Callable[[Any, int], bool] | None = None) -> None:
    times: list[float] = []
    cold = None
    ok = 0
    errors = 0
    for i in range(n + 1):
        t = time.perf_counter()
        try:
            out = fn(i)
            err = None
        except Exception as e:  # noqa: BLE001
            out, err = None, e
        ms = (time.perf_counter() - t) * 1000
        if err is not None:
            errors += 1
            print(f"    ! {case}/{variant} run {i}: {type(err).__name__}: {str(err)[:160]}")
            continue
        if i == 0:
            cold = ms
            continue
        times.append(ms)
        if check is not None and check(out, i):
            ok += 1
    row = {"case": case, "variant": variant, "n": len(times), "cold_ms": round(cold) if cold else None,
           "p50_ms": round(pct(times, 0.5)) if times else None, "p95_ms": round(pct(times, 0.95)) if times else None,
           "mean_ms": round(statistics.mean(times)) if times else None, "errors": errors,
           "correct": f"{ok}/{len(times)}" if check else ""}
    ROWS.append(row)
    print(f"  {case:7} {variant:44} p50 {row['p50_ms']!s:>6} ms  p95 {row['p95_ms']!s:>6} ms  cold {row['cold_ms']!s:>6} ms  {row['correct']}"
          + (f"  errors {errors}" if errors else ""), flush=True)


def fast_chat(model: str, reasoning: dict[str, str] | None) -> Callable[..., dict[str, Any]]:
    import httpx

    client = httpx.Client(timeout=60)

    def chat(system: str, user: Any, *, max_tokens: int = 400, **_kw: Any) -> dict[str, Any]:
        body: dict[str, Any] = {"model": model, "temperature": 0, "max_tokens": max_tokens, "response_format": {"type": "json_object"},
                                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if reasoning:
            body["reasoning"] = reasoning
        r = client.post(f"{llm.BASE}/chat/completions", headers={"Authorization": f"Bearer {llm.key()}"}, json=body)
        r.raise_for_status()
        return llm.parse_json(r.json()["choices"][0]["message"]["content"])

    return chat


# ------------------------------------------------------------------ cases


def case_intent(n: int) -> None:
    from spacedive.brain.brain import Brain

    utts = ["open chrome and go to youtube", "reply to the last email from Sam saying yes", "scroll down a bit", "type buy milk and hit enter"]
    for m in Spacedive:
        b = Brain(model=m)
        bench("intent", m, lambda i, b=b: b.evaluate(utts[i % len(utts)], front="Finder"), n)


def case_router(n: int) -> None:
    from spacedive import router

    def check(out: Any, i: int) -> bool:
        return out == ROUTER_CASES[i % len(ROUTER_CASES)][1]

    for model, reasoning in FAST:
        chat = fast_chat(model, reasoning)
        label = f"llm {model}" + (" reasoning=none" if reasoning else "")
        bench("router", label, lambda i, chat=chat: router.decide(ROUTER_CASES[i % len(ROUTER_CASES)][0], ROUTES, chat=chat), n, check)
    for m in Spacedive:
        os.environ["TYPESAFE_MODEL"] = m
        bench("router", f"jev choice {m}", lambda i: router.decide_jev(ROUTER_CASES[i % len(ROUTER_CASES)][0], ROUTES), n, check)
    os.environ.pop("TYPESAFE_MODEL", None)


def case_step(n: int) -> None:
    screen = fake_mail_screen()
    goal = "write Sam Miller an email with the subject Lunch and send it"
    for m in Spacedive:
        os.environ["TYPESAFE_MODEL"] = m
        for batch in (False, True):
            bench("step", f"{m} batch={'on' if batch else 'off'}",
                  lambda i, batch=batch: policy.choose(screen, goal, [], text_model=False, vision=False, batch=batch), n,
                  check=lambda d, i: d["operation"] in ("TYPE_TEXT", "CLICK"))
    os.environ.pop("TYPESAFE_MODEL", None)


def case_ask(n: int) -> None:
    from spacedive.modes import explain

    shot, _ = synthetic_shot()
    els = [{"id": f"e{i}", "role": "AXButton", "label": lab, "rect": {"x": 30 + i * 130, "y": 110, "w": 110, "h": 40}}
           for i, lab in enumerate(["Wall", "Door", "Window", "Floor", "Grid", "Undo", "Save"])]
    for model, _r in FAST:
        explain.MODEL = model
        bench("ask", f"{model} (+screenshot)", lambda i: explain.ask_model("Wo speichere ich das?", "BimCraft", "Model", els, shot), n,
              check=lambda a, i: any(str(s.get("id")) == "e6" for s in (a.get("steps") or [])))


def case_vision(n: int) -> None:
    shot, (x0, y0, x1, y1) = synthetic_shot()

    def hit(out: Any, _i: int) -> bool:
        c = out.get("centre") if out else None
        return bool(c) and x0 <= c["x"] <= x1 and y0 <= c["y"] <= y1

    for fmt in ("image_url", "assets"):
        os.environ["AUTODO_VISION_FORMAT"] = fmt
        bench("vision", f"jev-1.14 box format={fmt}", lambda i: vision.locate("Save the model", shot, []), n, hit)
    os.environ.pop("AUTODO_VISION_FORMAT", None)


def case_eager(n: int) -> None:
    """Model time between the final transcript and a ready first desktop decision."""
    from spacedive import prep, router
    from spacedive.brain.brain import Brain

    screen = fake_mail_screen()
    partial = "write Sam Miller an email with the subject Lunch"
    final = partial
    brain = Brain(model=config.SPACEDIVE_MODEL)
    chat = fast_chat(llm.MODEL, llm.body_reasoning(llm.MODEL))

    def route(t: str) -> str:
        return router.decide(t, ROUTES, chat=chat)

    def old(_i: int) -> Any:
        brain.evaluate(final, front="Mail")
        route(final)
        return policy.choose(screen, final, [], vision=False)

    bench("eager", f"old: intent+route+decide after final ({llm.MODEL})", old, n)

    def new(_i: int) -> Any:
        prep.clear()
        cache: dict[str, Any] = {partial: brain.evaluate(partial, front="Mail")}          # on the stable partial
        prep.start(partial, decide_route=route, observe=lambda: screen,
                   choose=lambda s, g: policy.choose(s, g, [], vision=False), background=False)
        t = time.perf_counter()                                                         # ← final transcript arrives
        cache.get(final) or brain.evaluate(final, front="Mail")
        r = prep.route_for(final) or route(final)
        seed = prep.seed_for(final, screen) or policy.choose(screen, final, [], vision=False)
        return (time.perf_counter() - t) * 1000, r, seed

    after: list[float] = []

    def new_timed(i: int) -> Any:
        ms, _r, _s = new(i)
        if i:
            after.append(ms)

    for i in range(n + 1):
        new_timed(i)
    ROWS.append({"case": "eager", "variant": "new: prepared on the partial, after final", "n": len(after), "cold_ms": None,
                 "p50_ms": round(pct(after, 0.5), 1), "p95_ms": round(pct(after, 0.95), 1), "mean_ms": round(statistics.mean(after), 1),
                 "errors": 0, "correct": ""})
    print(f"  eager   new: prepared on the partial, after final     p50 {pct(after, .5):.1f} ms  p95 {pct(after, .95):.1f} ms", flush=True)


def case_local(n: int) -> None:
    from spacedive import local, router

    if not local.enabled():
        print("  local   skipped: run with SPACEDIVE_LOCAL=1 (and a local server running)", flush=True)
        return
    m = local.text_model()

    def check(out: Any, i: int) -> bool:
        return out == ROUTER_CASES[i % len(ROUTER_CASES)][1]

    bench("local", f"router json {m}", lambda i: router.decide(ROUTER_CASES[i % len(ROUTER_CASES)][0], ROUTES), n, check)
    bench("local", f"router choice {m}", lambda i: router.decide_jev(ROUTER_CASES[i % len(ROUTER_CASES)][0], ROUTES), n, check)
    screen = fake_mail_screen()
    goal = "write Sam Miller an email with the subject Lunch and send it"
    bench("local", f"step {m}", lambda i: policy.choose(screen, goal, [], vision=False, batch=False), n,
          check=lambda d, i: d["operation"] in ("TYPE_TEXT", "CLICK"))


CASES = {"intent": case_intent, "router": case_router, "step": case_step, "ask": case_ask, "vision": case_vision, "eager": case_eager, "local": case_local}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-n", type=int, default=10)
    p.add_argument("--only", default=",".join(CASES))
    p.add_argument("--json", default=None, help="write the rows here")
    a = p.parse_args()
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("OPENROUTER_API_KEY missing (.env)")
    print(f"endpoint {config.TYPESAFE_URL} · {a.n} warm runs per case (+1 cold)")
    for name in a.only.split(","):
        CASES[name.strip()](a.n)
    if a.json:
        Path(a.json).write_text(json.dumps(ROWS, indent=1))


if __name__ == "__main__":
    main()
