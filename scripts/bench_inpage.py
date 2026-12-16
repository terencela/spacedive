"""Everyday in-page requests: does each one reach the screen loop (or stay on an exact fast path), and does the screen
loop pick the right thing on the page? Nothing is clicked, typed or opened.

    uv run python scripts/bench_inpage.py --record          # ask the intent model once per request, keep its answers
    uv run python scripts/bench_inpage.py                   # replay the kept answers through today's code (no network)
    uv run python scripts/bench_inpage.py --screen          # also ask the screen model what it would click (fixtures)

Requests: tests/fixtures/inpage/requests.json. Kept answers: tests/fixtures/inpage/intent_answers.json (only choice,
confidence and yes/no values, no app lists). Screens: tests/fixtures/inpage/screens/*.json. Keys are never printed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import spacedive.config  # noqa: E402,F401  (loads the keys)

FIX = ROOT / "tests" / "fixtures" / "inpage"
TITLES = {"linkedin_de": "(3) Feed | LinkedIn", "linkedin_en": "(3) Feed | LinkedIn", "google_results": "wetter zürich - Google Suche",
          "github_repo": "anna-meier/notes: Plain notes · GitHub", "youtube_results": "lofi - YouTube", "finder": "Downloads",
          "notes": "Meeting notes", "system_settings": "Erscheinungsbild", "mail": "Eingang (12 Nachrichten)",
          "linkedin_unread": "Anna Meier | LinkedIn",
          "safari_other_tab": "Enhance Speech from Adobe | Free AI filter for cleaning up spoken audio"}


def front_line(c: dict) -> str:
    return f'The app in front is {c["front"]}, window "{TITLES.get(c.get("screen", ""), "")}".'


def cases() -> list[dict]:
    return json.loads((FIX / "requests.json").read_text())


def trim(answers: dict) -> dict:
    out = {}
    for k, a in answers.items():
        if isinstance(a, dict):
            out[k] = {x: a[x] for x in ("choice", "confidence", "noul") if x in a}
    return out


def record(only: set[str], runs: int = 1, routes_only: bool = False) -> None:
    from spacedive import router
    from spacedive.brain.brain import Brain

    path = FIX / "intent_answers.json"
    kept = json.loads(path.read_text()) if path.exists() else {}
    brain = Brain()
    for c in cases():
        if only and c["id"] not in only:
            continue
        available = router.available_routes()
        router.front_context = lambda c=c: front_line(c)  # the app the request was said to, not this terminal
        keep_page, router.on_page = router.on_page, (lambda r, *a, **k: r)  # the route model's own answer
        try:
            routes = [router.decide(c["text"], available) for _ in range(runs)]
        finally:
            router.on_page = keep_page
        print(f"{c['id']:22} routes {routes}")
        if routes_only:
            kept.setdefault(c["id"], {})["routes"] = routes
            continue
        got = []
        for _ in range(runs):  # the model is not deterministic: several answers per request
            plan = brain.evaluate(c["text"], front=c["front"])
            got.append(trim(plan.answers))
            print(f"{c['id']:22} {plan.action:13} conf {plan.confidence:.2f}  {plan.args.get('app') or plan.args.get('site') or plan.args.get('op') or ''}")
        kept[c["id"]] = {"text": c["text"], "front": c["front"], "runs": got, "routes": routes}
    path.write_text(json.dumps(kept, ensure_ascii=False, indent=1) + "\n")


def replay(before: bool = False) -> list[dict]:
    """Each kept answer through the code: instant keys, the intent answer, the settle step (not --before), the route
    answer kept for it, the browser-in-front check (not --before). `got` is where the request ends up."""
    from spacedive import config, fast, router
    from spacedive.brain import brain as B, guard
    from spacedive.fast import instant as I
    from spacedive.brain import settle

    kept = json.loads((FIX / "intent_answers.json").read_text())
    rows = []
    for c in cases():
        k = kept.get(c["id"])
        hit = I.match(c["text"], apps=lambda: ["Safari", "Finder", "Notes", "Mail", "System Settings", "Messages"])
        instant = fast.parse(c["text"], strict=True) is not None or hit is not None
        if k is None:
            rows.append({**c, "got": "(no kept answer)", "ok": False})
            continue
        for n, answers in enumerate(k["runs"]):
            plan = B.Brain._to_plan(None, c["text"], answers, B.text_candidates(c["text"]), 0)  # type: ignore[arg-type]
            if not before:
                plan = settle.settle(plan, front=c["front"], title=TITLES.get(c.get("screen", ""), ""))
            plan = guard.reroute(plan)
            route = ""
            if instant:
                got = "instant"
            elif plan.action == "task" and plan.args.get("screen_only"):
                got = "screen"
            elif plan.action == "task":
                route = k["routes"][n % len(k["routes"])]
                if not before:
                    route = router.on_page(route, c["text"], front=c["front"], title=front_line(c).lower())
                got = "screen" if route == "desktop" else route
            elif plan.action == "none":
                got = "none"
            elif plan.confidence < config.ACTION_MIN_CONFIDENCE:
                got = "not sure"
            else:
                got = plan.action
            want = c["expect"].split("|")
            exact_route = got in ("script", "apple") and c["front"] not in ("Safari",)  # the app's own scripting
            ok = got == "instant" or got in want or ("screen" in want and exact_route)
            if got == "open_website" and c.get("page"):
                ok = c["page"] in str(plan.args.get("url") or "")  # the site's own page for it, opened at once
            if c.get("url") and c["url"] not in str(plan.args.get("url") or ""):
                ok = False  # the address said, path and all
            rows.append({**c, "run": n, "got": got, "conf": round(plan.confidence, 2), "args": {a: v for a, v in plan.args.items()
                         if a in ("app", "site", "url", "shortcut", "op", "settled")}, "ok": bool(ok)})
    return rows


def screen_bench(runs: int, only: set[str]) -> list[dict]:
    """The screen loop's first step on each recorded screen (tests/fixtures/inpage/screens): what would it click?"""
    import copy

    from spacedive.act.agent import shape_actions
    from spacedive.brain import policy

    rows = []
    for c in cases():
        if not c.get("screen") or (only and c["id"] not in only):
            continue
        base = json.loads((FIX / "screens" / f"{c['screen']}.json").read_text())
        for n in range(runs):
            st = shape_actions(copy.deepcopy(base), c["text"])
            d = policy.choose(st, c["text"], [], text_model=False, vision=False)
            act = next((a for a in st["actions"] if a["id"] == d["choice"]), None)
            label = (act or {}).get("label") or d.get("choice")
            if d["operation"] == "MENU" and d.get("menu"):
                label = str(d["menu"].get("title") or d["menu"])
            wrong_place = bool(act and (act.get("chrome") and not c.get("tab_ok") or act.get("kind") == "open_app"))
            want = c.get("target")
            ok = (not wrong_place and d["operation"] not in ("BLOCKED", "DONE") and
                  (not want or any(t.lower() in str(label).lower() for t in want)))
            if c.get("blocked_ok") and d["operation"] == "BLOCKED":
                ok = True
            rows.append({"id": c["id"], "run": n, "op": d["operation"], "label": label, "chrome": wrong_place, "ok": ok,
                         "conf": round(d.get("target_confidence") or d["confidence"], 2)})
            print(f"{'ok ' if ok else 'BAD'} {c['id']:22} {d['operation']:10} {str(label)[:70]}")
    ids = {r["id"] for r in rows}
    print(f"\n{sum(r['ok'] for r in rows)}/{len(rows)} first steps right; {sum(all(x['ok'] for x in rows if x['id'] == i) for i in ids)}"
          f"/{len(ids)} requests right in every run; {sum(r['chrome'] for r in rows)} picked the browser's own toolbar or tabs, or another app")
    return rows


def threshold() -> None:
    """Confidence of the intent answers that pass the word checks: right ones vs wrong ones. SURE goes in the gap."""
    from spacedive.brain import brain as B, settle

    kept = json.loads((FIX / "intent_answers.json").read_text())
    right, wrong = [], []
    keep, settle.SURE = settle.SURE, 0.0
    try:
        for c in cases():
            for answers in kept[c["id"]]["runs"]:
                raw = B.Brain._to_plan(None, c["text"], answers, B.text_candidates(c["text"]), 0)  # type: ignore[arg-type]
                if raw.action in ("task", "none", "stop"):
                    continue
                plan = settle.settle(raw, front=c["front"], title=TITLES.get(c.get("screen", ""), ""))
                if plan.action == "task":
                    continue  # the word checks already send it to the screen
                if plan.args.get("url") and plan.args.get("url") != raw.args.get("url"):
                    continue  # a site, address or site page read from the words: confidence plays no part
                good = plan.action in c["expect"].split("|") or (c.get("page") and c["page"] in str(plan.args.get("url")))
                (right if good else wrong).append((round(raw.confidence, 2), c["id"]))
    finally:
        settle.SURE = keep
    print("right:", sorted(right)[:6], "… lowest", min(right)[0])
    print("wrong:", sorted(wrong, reverse=True))
    hi = max([w[0] for w in wrong] or [0.0])
    print(f"gap: wrong ≤ {hi}, right ≥ {min(right)[0]}; SURE = {settle.SURE}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--routes-only", action="store_true", help="with --record: ask only the route model again")
    ap.add_argument("--json", default="")
    ap.add_argument("--before", action="store_true", help="the old path: no settle step")
    ap.add_argument("--threshold", action="store_true", help="where SURE must sit, from the kept answers")
    ap.add_argument("--screen", action="store_true", help="ask the screen model for its first step on each fixture screen")
    a = ap.parse_args()
    only = {x for x in a.only.split(",") if x}
    if a.threshold:
        threshold()
        return
    if a.screen:
        rows = screen_bench(a.runs, only)
        if a.json:
            Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    only = {x for x in a.only.split(",") if x}
    if a.record:
        record(only, a.runs, a.routes_only)
        return
    rows = replay(a.before)
    for r in rows:
        if r.get("run", 0) == 0 or not r["ok"]:
            print(f"{'ok ' if r['ok'] else 'BAD'} {r['id']:22} want {r['expect']:18} got {r['got']:12} conf {r.get('conf', '-')} {r.get('args', '')}")
    ids = {r["id"] for r in rows}
    all_ok = sum(all(x["ok"] for x in rows if x["id"] == i) for i in ids)
    print(f"\n{sum(r['ok'] for r in rows)}/{len(rows)} answers routed right; {all_ok}/{len(ids)} requests right in every run")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
