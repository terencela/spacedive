"""Routing eval: what said while holding the talk key ends up as, against the real router model.

    OPENROUTER_API_KEY=… python scripts/eval_routing.py [--set heldout|dev|all] [--old] [--jobs 16]

Each line of tests/fixtures/routing_utterances.txt has the app in front, the expected kind (task, answer, cancel) and
the words. The real route model decides (spacedive/router.decide); a route that only answers then goes through the real
quick call (spacedive/modes/quick.py), which may still see something to do. Only the Mac reads are replaced (the app in front),
never the routing itself. Nothing on the screen is touched: no route is run.

--old: the routing before held-key speech was always for Spacedive (the quick call first, an "ignore" route).
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "routing_utterances.txt"
FRONTS = {"S": ("Safari", "Feed | LinkedIn"), "M": ("Mail", "Inbox"), "F": ("Finder", "Downloads"),
          "W": ("Microsoft Word", "Report.docx"), "K": ("Keynote", "Pitch.key"), "J": ("Safari", "Apply: Product Designer"),
          "Y": ("System Settings", "Appearance"), "P": ("Spotify", "Spotify Premium"), "N": ("Notes", "Notes"),
          "X": ("Microsoft Excel", "Budget.xlsx"), "R": ("Freeform", "Board"), "D": ("Preview", "Contract.pdf"),
          "G": ("Safari", "flights to lisbon - Google Search"), "T": ("Terminal", "zsh")}
ANSWERING = {"answer", "ask", "document"}


def load() -> list[dict]:
    rows = []
    for line in FIXTURE.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        front, expect, words = line.split("|", 2)
        i = len(rows)
        rows.append({"i": i, "front": front, "expect": expect, "words": words.strip(),
                     "set": "heldout" if i % 3 == 2 else "dev"})
    return rows


_TLS = threading.local()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="all")
    ap.add_argument("--old", action="store_true")
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    from spacedive import router
    from spacedive.act import actions
    from spacedive.modes import quick

    actions.frontmost_app = lambda: getattr(_TLS, "app", "")  # the app in front, per row (no Mac read)
    router.front_context = lambda: getattr(_TLS, "front", "")
    from spacedive.routes import script

    script.front_app_name = lambda: ""
    av = router.available_routes()
    rows = [r for r in load() if a.set == "all" or r["set"] == a.set]

    def one(r: dict) -> dict:
        app, title = FRONTS[r["front"]]
        _TLS.app, _TLS.front = app, f'The app in front is {app}, window "{title}".'
        t0 = time.perf_counter()
        how = []
        try:
            if a.old:  # the old flow for a sentence the intent model called "none": the quick call first
                q = quick.decide(r["words"])
                how.append(f"quick:{q.kind}")
                if q.kind in ("answer", "screen"):
                    got = "answer"
                elif q.kind == "silent":
                    got = "ignore"
                else:
                    route = router.decide(r["words"], av)
                    how.append(route)
                    got = "ignore" if route == "ignore" else "answer" if route in ANSWERING else "task"
            else:
                route = router.decide(r["words"], av, front=_TLS.front)
                how.append(route)
                got = "cancel" if route == "cancel" else "ignore" if route == "ignore" else "task"
                if route in ANSWERING:
                    got = "answer"
                    if route == "answer":  # the quick call writes the answer and may still see something to do
                        q = quick.decide(r["words"])
                        how.append(f"quick:{q.kind}")
                        got = "task" if q.kind == "task" else "answer"
        except Exception as e:  # noqa: BLE001
            how.append(f"error:{e}")
            got = "error"
        return {**r, "got": got, "how": how, "ms": round((time.perf_counter() - t0) * 1000)}

    with ThreadPoolExecutor(a.jobs) as ex:
        res = list(ex.map(one, rows))
    for part in ("dev", "heldout", "all"):
        rs = [x for x in res if part == "all" or x["set"] == part]
        if not rs:
            continue
        ok = sum(x["got"] == x["expect"] for x in rs)
        cmd_ignored = sum(x["expect"] == "task" and x["got"] in ("ignore", "error") for x in rs)
        any_ignored = sum(x["got"] in ("ignore", "error") for x in rs)
        cmd_answered = sum(x["expect"] == "task" and x["got"] == "answer" for x in rs)
        print(f"{part:8s} {ok}/{len(rs)} = {100 * ok / len(rs):.1f} %   commands to ignore: {cmd_ignored}   "
              f"anything to ignore: {any_ignored}   commands answered: {cmd_answered}")
    for x in res:
        if x["got"] != x["expect"] and (a.set != "heldout" or True):
            print(f"  ✗ [{x['set']}] {x['words']!r} ({x['front']}) expected {x['expect']}, got {x['got']} {x['how']}")
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
