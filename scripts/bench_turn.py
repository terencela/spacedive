"""Key up → first spoken word, step by step, with the real models. No microphone, no screen actions, no keys.

    .venv/bin/python scripts/bench_turn.py            # 3 runs per case
    .venv/bin/python scripts/bench_turn.py -n 5 --no-stt

Each case is spoken by macOS `say` into a clip. Steps timed (ms, median over the runs):

  stt      the whole clip → text (spacedive/voice/clip.py, the configured model; key up → text when nothing was early)
  intent   Brain.evaluate (the intent model)
  before   the old path: route model (router.decide), then the answer model (answer.handle / explain.ask_model on a
           small fake screen), then the voice makes the whole first sentence
  after    the new path: one streamed quick call (spacedive/modes/quick.py) until its first sentence is complete, then the
           voice makes that sentence; the call was started at key up, beside the intent model
  tts      the voice (ElevenLabs when its key is set, else skipped): one short sentence, request → file ready

"key up → first audio" adds the steps the way the app runs them: before = stt + intent + route + answer + tts;
after = stt + max(intent, quick first sentence) + tts. Keys come from the usual places and are never printed.
"""
from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SPACEDIVE_BUDDY_OFF", "1")

import numpy as np  # noqa: E402

import spacedive.config  # noqa: E402,F401  (loads the keys)

CASES = [  # (voice, words, expected quick kind)
    ("Daniel", "What is Control Space?", "answer"),
    ("Samantha", "Hey, how are you?", "answer"),
    ("Daniel", "What's the capital of France?", "answer"),
    ("Anna", "Wie spät ist es?", "answer"),
    ("Samantha", "Where is the share button?", "screen"),
    ("Daniel", "Can you open Safari?", "task"),
    ("Samantha", "So I told him we would meet at noon, right", "silent"),
]

FAKE_SCREEN = [{"id": "b1", "role": "button", "label": "Share", "rect": {"x": 10, "y": 10, "w": 40, "h": 20}},
               {"id": "b2", "role": "button", "label": "New note", "rect": {"x": 60, "y": 10, "w": 40, "h": 20}}]


def clip_of(voice: str, words: str, folder: Path) -> np.ndarray:
    out = folder / f"{abs(hash((voice, words)))}.wav"
    subprocess.run(["say", "-v", voice, "--data-format=LEI16@16000", "-o", str(out), "[[slnc 300]] " + words], check=True)
    with wave.open(str(out)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000


def first_sentence(chunks) -> str:  # noqa: ANN001
    from spacedive.voice import speech_text

    raw = ""
    for c in chunks:
        raw += c
        if speech_text._split(raw)[0]:
            break
    return raw


def hold_live(args, speaker, brain) -> None:  # noqa: ANN001
    """--live: the app's own order. The clip is fed in real time to the ClipRecorder (early start and the quick call
    on the early words while the key is held), the key goes up `--gap` s after the last word, then the final text,
    the intent model and the quick call race, and the voice starts streaming. Times are from key up."""
    import threading

    from spacedive import lang
    from spacedive.modes import quick
    from spacedive.voice import clip

    folder = Path(tempfile.mkdtemp())
    rows = []
    for voice, words, want in CASES:
        pcm = clip_of(voice, words, folder)
        st: dict[str, list[float]] = {k: [] for k in ("text", "intent", "first", "audio", "total")}
        kinds, early_used = [], 0
        for _ in range(args.n):
            try:
                quick.clear()
                lang.reset()
                rec = clip.ClipRecorder()
                rec.on_early = quick.early
                audio = np.concatenate([pcm, np.zeros(int(args.gap * 16000), np.float32)])
                t0 = time.monotonic()
                for i in range(0, len(audio), 1024):
                    rec.feed(audio[i:i + 1024], 16000)
                    if (d := t0 + (i + 1024) / 16000 - time.monotonic()) > 0:
                        time.sleep(d)
                up = time.perf_counter()
                text = rec.finish(8.0) or ""
                early_used += rec.used_early
                st["text"].append(ms(up))
                lang.heard(text)
                if quick.enabled():
                    from spacedive.voice import talk

                    if talk.is_question(text):
                        quick.start(text)
                box = {}
                th = threading.Thread(target=lambda: box.update(plan=brain.evaluate(text, front="Notes")))
                th.start()
                c = quick._take(text) or quick.Call(text, front="Notes")
                it = c.pieces()
                head = first_sentence(it)
                first = ms(up)
                th.join()
                st["intent"].append(ms(up))
                m = quick._TAG.match(head)
                kind = m.group(1).lower() if m else "answer"
                kinds.append(kind)
                body = (head[m.end():] if m else head).strip()
                for _ in it:
                    pass
                st["first"].append(first)
                ready = max(first, st["intent"][-1])
                if kind == "answer" and body:
                    t1 = time.perf_counter()
                    live = speaker._stream_first(body, lang.current())
                    if live is not None:
                        live.terminate()  # measured, never played
                        tts_ms = ms(t1)
                    else:
                        speaker._synthesize(body, lang=lang.current())
                        tts_ms = ms(t1) + 40  # afplay start
                    st["audio"].append(tts_ms)
                    st["total"].append(ready + tts_ms)
                else:
                    st["total"].append(ready)
            except Exception as e:  # noqa: BLE001
                print(f"  ! run failed: {type(e).__name__}: {str(e)[:100]}", flush=True)
        med = {k: (statistics.median(v) if v else 0.0) for k, v in st.items()}
        ok = sum(k == want for k in kinds)
        rows.append((words, med, ok))
        print(f"{words[:38]:38} text {med['text']:5.0f} (early {early_used}/{args.n}) intent {med['intent']:4.0f} "
              f"quick 1st sentence {med['first']:5.0f} voice {med['audio']:4.0f} = {med['total']:5.0f} | "
              f"kind {kinds[0] if kinds else '-'} ({ok}/{len(kinds)} {want})", flush=True)
    print(f"\nmedian key up → first audio (or decision when silent): {statistics.median(r[1]['total'] for r in rows):.0f} ms; "
          f"answers only {statistics.median(r[1]['total'] for r in rows if r[1]['audio']):.0f} ms; "
          f"kinds right {sum(r[2] for r in rows)}/{args.n * len(rows)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--no-stt", action="store_true")
    ap.add_argument("--no-before", action="store_true")
    ap.add_argument("--live", action="store_true", help="the app's order: real-time hold, early words, streamed voice")
    ap.add_argument("--gap", type=float, default=0.35, help="--live: seconds from the last word to key up")
    args = ap.parse_args()
    if args.live:
        from spacedive.brain.brain import Brain
        from spacedive.voice import tts

        return hold_live(args, tts.Speaker(enabled=True), Brain())

    from spacedive import lang, router
    from spacedive.brain.brain import Brain
    from spacedive.modes import answer, explain, quick
    from spacedive.voice import tts

    brain = Brain()
    speaker = tts.Speaker(enabled=True)
    has_voice = speaker.engine in ("elevenlabs", "openrouter")
    folder = Path(tempfile.mkdtemp())
    rows = []
    for voice, words, want in CASES:
        pcm = None if args.no_stt else clip_of(voice, words, folder)
        st: dict[str, list[float]] = {k: [] for k in ("stt", "intent", "route", "answer", "tts", "quick", "quick_tts")}
        kinds = []

        def run_once() -> None:
            if pcm is not None:
                from spacedive.voice import clip

                t0 = time.perf_counter()
                clip.transcribe(pcm, 16000)
                st["stt"].append(ms(t0))
            lang.reset()
            lang.heard(words)
            t0 = time.perf_counter()
            brain.evaluate(words, front="Notes")
            st["intent"].append(ms(t0))
            if not args.no_before:
                t0 = time.perf_counter()
                route = router.decide(words, router.available_routes())
                st["route"].append(ms(t0))
                t0 = time.perf_counter()
                if route == "ask":
                    said = str(explain.ask_model(words, "Notes", "Notes", FAKE_SCREEN).get("answer") or "")
                elif route == "ignore":
                    said = answer.handle(words)
                else:
                    said = ""
                st["answer"].append(ms(t0))
                if said and has_voice:
                    from spacedive.voice import speech_text

                    t0 = time.perf_counter()
                    speaker._synthesize(speech_text.sentences(speech_text.clean(said, "en"))[0],
                                        lang=lang.current())
                    st["tts"].append(ms(t0))
            # after: the quick call, first sentence complete
            quick.clear()
            t0 = time.perf_counter()
            c = quick.Call(words, front="Notes")
            it = c.pieces()
            head = first_sentence(it)
            st["quick"].append(ms(t0))
            m = quick._TAG.match(head)
            kind = m.group(1).lower() if m else "answer"
            kinds.append(kind)
            text = head[m.end():] if m else head
            for _ in it:
                pass
            if kind == "answer" and text.strip() and has_voice:
                t0 = time.perf_counter()
                speaker._synthesize(text.strip(), lang=lang.current())
                st["quick_tts"].append(ms(t0))
        for _ in range(args.n):
            try:
                run_once()
            except Exception as e:  # noqa: BLE001  (a network hiccup: that run is left out)
                print(f"  ! run failed: {type(e).__name__}: {str(e)[:100]}", flush=True)

        med = {k: (statistics.median(v) if v else 0.0) for k, v in st.items()}
        before = med["stt"] + med["intent"] + med["route"] + med["answer"] + (med["tts"] if med["answer"] else 0)
        after = med["stt"] + max(med["intent"], med["quick"]) + (med["quick_tts"] if med["quick_tts"] else 0)
        ok = sum(k == want for k in kinds)
        rows.append((words, med, before, after, ok))
        print(f"{words[:38]:38} stt {med['stt']:5.0f} intent {med['intent']:4.0f} | before: route {med['route']:5.0f} "
              f"answer {med['answer']:5.0f} tts {med['tts']:4.0f} = {before:5.0f} | after: quick {med['quick']:5.0f} "
              f"tts {med['quick_tts']:4.0f} = {after:5.0f} | kind {kinds[0]} ({ok}/{len(kinds)} {want})", flush=True)
    print(f"\nmedian key up → first audio: before {statistics.median(r[2] for r in rows):.0f} ms, "
          f"after {statistics.median(r[3] for r in rows):.0f} ms; kinds right {sum(r[4] for r in rows)}/"
          f"{args.n * len(rows)}")


if __name__ == "__main__":
    main()
