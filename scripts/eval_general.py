"""General-agent eval, routes off: the real observe → Spacedive → act loop on fixture apps in a headless browser.

    SPACEDIVE_HOME=~/Documents/Spacedive uv run python scripts/eval_general.py --name before [--only mail] [-j 4]

Writes runs/eval/<name>.json and prints the pass rate by category. Nothing touches the real screen or mouse.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def shard(ids: list[str], out: Path, session: str) -> None:
    from spacedive.evals.run import load_tasks, run_task, setup_env

    setup_env()
    from spacedive.evals.webdesk import WebDesk

    tasks = [t for t in load_tasks() if t["id"] in ids]
    desk = None
    results = []
    try:
        for t in tasks:
            if desk is None:
                from spacedive.evals.run import url

                desk = WebDesk(url(t), session=session)
            try:
                r = run_task(desk, t)
            except Exception as e:  # noqa: BLE001
                r = {"id": t["id"], "cat": t["cat"], "goal": t["goal"], "passed": False, "error": f"harness: {e}", "usd": 0,
                     "step_ms": [], "jev_ms": [], "actions": 0, "decisions": 0, "status": "error"}
            mark = "PASS" if r["passed"] else "fail"
            print(f"  {mark} {t['id']:<14} {r.get('status', ''):<8} {r.get('actions', 0):>2} acts  {r.get('error') or ''}"[:160], flush=True)
            results.append(r)
            out.write_text(json.dumps(results, indent=1))
    finally:
        if desk is not None:
            desk.shutdown()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--name", default="run")
    p.add_argument("--only", nargs="*")
    p.add_argument("-j", type=int, default=4)
    p.add_argument("--shard-ids")
    p.add_argument("--shard-out")
    p.add_argument("--session")
    a = p.parse_args()
    if a.shard_ids:
        return shard(a.shard_ids.split(","), Path(a.shard_out), a.session)
    from spacedive.evals.run import load_tasks

    tasks = load_tasks(a.only)
    outdir = ROOT / "runs" / "eval"
    outdir.mkdir(parents=True, exist_ok=True)
    groups: dict[str, list[str]] = defaultdict(list)  # same page in one shard (one browser per shard)
    for t in tasks:
        groups[t["page"]].append(t["id"])
    shards: list[list[str]] = [[] for _ in range(max(1, a.j))]
    for ids in sorted(groups.values(), key=len, reverse=True):
        min(shards, key=len).extend(ids)
    t0 = time.time()

    def go(i: int, ids: list[str]) -> list[dict]:
        if not ids:
            return []
        out = outdir / f".{a.name}.{i}.json"
        subprocess.run([sys.executable, __file__, "--shard-ids", ",".join(ids), "--shard-out", str(out),
                        "--session", f"spacedive-eval-{os.getpid()}-{i}"], cwd=ROOT, check=False)
        return json.loads(out.read_text()) if out.exists() else []

    with ThreadPoolExecutor(len(shards)) as ex:
        results = [r for part in ex.map(lambda x: go(*x), enumerate(shards)) for r in part]
    order = {t["id"]: i for i, t in enumerate(tasks)}
    results.sort(key=lambda r: order.get(r["id"], 0))
    (outdir / f"{a.name}.json").write_text(json.dumps(results, indent=1))
    report(results, time.time() - t0)


def report(results: list[dict], wall: float = 0.0) -> None:
    by: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        by[r["cat"]].append(r)
    print(f"\n{'category':<22} pass")
    for cat in sorted(by):
        rs = by[cat]
        print(f"{cat:<22} {sum(r['passed'] for r in rs)}/{len(rs)}")
    n = len(results)
    ok = sum(r["passed"] for r in results)
    steps = [s for r in results for s in r.get("step_ms", [])]
    jev = [s for r in results for s in r.get("jev_ms", []) if s]
    usd = sum(r.get("usd") or 0 for r in results)
    print(f"{'total':<22} {ok}/{n} = {ok / max(1, n):.0%}")
    if steps:
        print(f"p50 step {statistics.median(steps):.0f} ms (Spacedive decision p50 {statistics.median(jev) if jev else 0:.0f} ms), "
              f"cost ${usd:.4f} total, ${usd / max(1, n):.5f}/task, false DONE {sum(bool(r.get('false_done')) for r in results)}, wall {wall:.0f}s")


if __name__ == "__main__":
    main()
