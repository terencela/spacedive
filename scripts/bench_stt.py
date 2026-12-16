"""Hold-to-talk bench without a microphone: macOS `say` speaks each case into a WAV, the WAV is fed to the real
ClipRecorder in real time (1024-sample blocks, like the mic tap), the key goes up `--gap` seconds after the last
word, and we time key up → text, and text → first planned action (dry run: nothing is clicked or opened).

    uv run python scripts/bench_stt.py                    # default model, early start on and off
    uv run python scripts/bench_stt.py --stt gemini:gemini-3.1-flash-lite --no-plan
    uv run python scripts/bench_stt.py --only url_linkedin,de_pause

Accuracy: share of each case's key words (scripts/stt_cases.json) found in the text, compared without spaces or
punctuation, so "linkedin.com/in/annameier" must come out as written. Keys are read from the usual places and never
printed.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import unicodedata
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import spacedive.config  # noqa: E402,F401  (loads the keys)
from spacedive.voice import clip  # noqa: E402


def squash(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", s).lower() if ch.isalnum())


def score(case: dict, text: str) -> tuple[float, float]:
    keys = sum(squash(k) in squash(text) for k in case["keys"]) / len(case["keys"])
    return keys, difflib.SequenceMatcher(None, squash(case["expect"]), squash(text)).ratio()


def make_wav(case: dict, folder: Path) -> tuple[np.ndarray, int]:
    out = folder / f"{case['id']}.wav"
    subprocess.run(["say", "-v", case["voice"], "--data-format=LEI16@16000", "-o", str(out),
                    "[[slnc 400]] " + case["say"]], check=True)
    with wave.open(str(out)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768, w.getframerate()


def hold(pcm: np.ndarray, rate: int, gap: float, early: bool, wait: float) -> tuple[str | None, float, bool]:
    rec = clip.ClipRecorder(early=early)
    block = 1024
    audio = np.concatenate([pcm, np.zeros(int(gap * rate), np.float32)])
    t0 = time.monotonic()
    for i in range(0, len(audio), block):
        rec.feed(audio[i:i + block], rate)
        due = t0 + (i + block) / rate
        if (d := due - time.monotonic()) > 0:
            time.sleep(d)
    up = time.monotonic()
    text = rec.finish(wait)
    return text, time.monotonic() - up, rec.used_early


def plan_ms(text: str) -> tuple[float, str]:
    """Text → the first action the brain picks (no screen action is run)."""
    from spacedive import fast
    from spacedive.brain.brain import Brain

    t0 = time.monotonic()
    quick = fast.on_final(text, dry=True)
    if quick is not None:
        return (time.monotonic() - t0) * 1000, f"instant: {quick}"
    plan = Brain().evaluate(text)
    return (time.monotonic() - t0) * 1000, str(getattr(plan, "intent", plan))[:60]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stt", help="SPACEDIVE_STT for this run (default: auto)")
    ap.add_argument("--gap", type=float, default=0.35, help="seconds from the last word to key up")
    ap.add_argument("--wait", type=float, default=2.5, help="the listener's CLIP_WAIT_S")
    ap.add_argument("--only")
    ap.add_argument("--no-plan", action="store_true")
    ap.add_argument("--modes", default="early,plain")
    a = ap.parse_args()
    if a.stt:
        os.environ["SPACEDIVE_STT"] = a.stt
    # The cases name "Anna Meier": stand-in for the Mac user's own full name, which the word list carries.
    os.environ.setdefault("SPACEDIVE_STT_WORDS", "Anna Meier, annameier")
    print("model:", ":".join(clip.choice()))
    cases = json.loads((ROOT / "scripts/stt_cases.json").read_text())
    if a.only:
        cases = [c for c in cases if c["id"] in a.only.split(",")]
    folder = Path(tempfile.mkdtemp(prefix="stt-bench-"))
    wavs = {c["id"]: make_wav(c, folder) for c in cases}
    clip.transcribe(np.zeros(RATE := 16000, np.float32))  # imports, hints
    for mode in a.modes.split(","):
        rows = []
        for c in cases:
            pcm, rate = wavs[c["id"]]
            text, wait_s, used = hold(pcm, rate, a.gap, mode == "early", a.wait)
            k, s = score(c, text or "")
            row = {"id": c["id"], "text": text, "keyup_ms": wait_s * 1000, "keys": k, "sim": s, "early": used}
            if not a.no_plan and text:
                row["plan_ms"], row["plan"] = plan_ms(text)
            rows.append(row)
            print(f"  {mode:5s} {c['id']:16s} {wait_s * 1000:6.0f} ms  keys {k:.2f}  {'early ' if used else ''}"
                  f"{('plan %5.0f ms ' % row['plan_ms']) if 'plan_ms' in row else ''}{(text or '')[:70]!r}", flush=True)
        lat = [r["keyup_ms"] for r in rows]
        line = (f"{mode}: key words {statistics.mean(r['keys'] for r in rows):.2f}, similarity "
                f"{statistics.mean(r['sim'] for r in rows):.2f}, key up → text median {statistics.median(lat):.0f} ms, "
                f"max {max(lat):.0f} ms, early used {sum(r['early'] for r in rows)}/{len(rows)}")
        if not a.no_plan:
            pl = [r["plan_ms"] for r in rows if "plan_ms" in r]
            tot = [r["keyup_ms"] + r["plan_ms"] for r in rows if "plan_ms" in r]
            if pl:
                line += f"; text → plan median {statistics.median(pl):.0f} ms; key up → plan median {statistics.median(tot):.0f} ms"
        print(line, flush=True)


if __name__ == "__main__":
    main()
