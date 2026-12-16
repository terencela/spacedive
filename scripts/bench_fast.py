"""Speed and accuracy of instant voice keys (spacedive/fast). Never presses a key on this Mac.

    uv run python scripts/bench_fast.py                 # unit + stream + fake game (headless Chromium)
    uv run python scripts/bench_fast.py --stt           # + real speech: macOS `say` audio -> whisper.cpp partials -> keys
    uv run python scripts/bench_fast.py --live          # + the old path for the same words (Spacedive intent call), costs < $0.01

Sections
  unit     final text -> first key down, through the real worker thread, fake sink        p50 / p95
           same with real CGEvents built (QuartzSink post=False: built, never sent)
  stream   game mode, partial transcripts replayed in real time (Apple-speech-like stream) -> key downs
  game     final text -> key event acknowledged by a game page in headless Chromium (CDP), and the game state
  stt      say "hoch hoch links" (5 languages) -> wav -> whisper.cpp on growing prefixes = partials -> keys
  live     Brain.evaluate on the same words (what every command waited for before)
"""
from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SPACEDIVE_BUDDY_OFF", "1")
os.environ.setdefault("SPACEDIVE_NO_KEYCHAIN", "1")

from spacedive.fast import keys as K  # noqa: E402
from spacedive.fast.core import Fast  # noqa: E402
from spacedive.fast.mapping import MappingFile, parse_text  # noqa: E402

PHRASES = ["up", "3 times up", "dreimal hoch", "up up left", "trois fois à gauche", "tre volte giù", "arriba arriba izquierda",
           "press enter", "hold left for 2 seconds", "page down"]


class Mapping(MappingFile):
    def __init__(self, text: str = "") -> None:
        super().__init__(Path("/nonexistent"))
        self.settings = parse_text(text)

    def get(self):  # noqa: ANN201
        return self.settings


def pct(xs: list[float], p: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(len(s) * p))]


def show(label: str, xs: list[float], unit: str = "ms") -> None:
    print(f"  {label:<58} p50 {statistics.median(xs):8.3f} {unit}   p95 {pct(xs, 0.95):8.3f} {unit}   n={len(xs)}")


def make(sink, **kw) -> Fast:  # noqa: ANN001
    f = Fast(sink=sink, mapping=Mapping(), frontmost=lambda: "", listen=False, **kw)
    f.dispatcher.tap_s = 0.0
    f.dispatcher.gap_s = 0.0
    return f


class TimedSink:
    """Wraps a sink and notes when the first key down of a command happened."""

    def __init__(self, inner) -> None:  # noqa: ANN001
        self.inner = inner
        self.first: float | None = None
        import threading

        self.ev = threading.Event()

    def down(self, k) -> None:  # noqa: ANN001
        self.inner.down(k)
        if self.first is None:
            self.first = time.perf_counter()
            self.ev.set()

    def up(self, k) -> None:  # noqa: ANN001
        self.inner.up(k)

    def arm(self) -> None:
        self.first = None
        self.ev.clear()


def unit(n: int) -> None:
    print("unit: final text -> first key down")
    from spacedive.fast.parse import normalize, parse

    xs = []
    for i in range(n):
        normalize.cache_clear()  # every sentence new to the parser
        t0 = time.perf_counter()
        parse(PHRASES[i % len(PHRASES)])
        xs.append((time.perf_counter() - t0) * 1000)
    show("parse only (strict, no cache)", xs)
    for label, inner in [("fake sink", K.FakeSink()), ("real CGEvents built, not posted", K.QuartzSink(post=False))]:
        sink = TimedSink(inner)
        f = make(sink)
        xs = []
        for i in range(n):
            sink.arm()
            normalize.cache_clear()
            t0 = time.perf_counter()
            f.on_final(PHRASES[i % len(PHRASES)])
            sink.ev.wait(1)
            xs.append((sink.first - t0) * 1000)
            f.dispatcher.wait_idle()
            f.dispatcher.release()
        show(f"parse + dispatch, {label}", xs)
    xs = []
    f = make(K.FakeSink())
    for i in range(n):
        t0 = time.perf_counter()
        f.on_final("open the folder up there and send it to Sam")
        xs.append((time.perf_counter() - t0) * 1000)
    show("a normal sentence: cost before it goes on to the router", xs)


# An Apple-speech-like stream: (ms after the first word starts, transcript so far). Each word shows up ~250-400 ms
# after it starts, the recogniser repeats and re-capitalises, the final repeats the last partial.
STREAMS = [
    ("en", [(320, "Up"), (420, "Up"), (700, "Up up"), (820, "Up up"), (1150, "Up up left"), (1300, "Up up left"),
            (1650, "Up up left jump"), (2400, "Up up left jump.")], ["up", "up", "left", "space"]),
    ("de", [(300, "Hoch"), (650, "Hoch hoch"), (700, "Hoch, hoch"), (1100, "Hoch, hoch links"), (1500, "Hoch, hoch, links, springen"),
            (2200, "Hoch, hoch, links, springen.")], ["up", "up", "left", "space"]),
    ("fr", [(350, "Haut"), (800, "Haut bas"), (1200, "Haut bas gauche"), (1250, "Haut, bas, à gauche"), (2000, "Haut, bas, à gauche.")],
     ["up", "down", "left"]),
    ("it", [(300, "Su"), (700, "Su giù"), (1100, "Su giù destra"), (1900, "Su, giù, destra.")], ["up", "down", "right"]),
    ("es", [(330, "Arriba"), (750, "Arriba abajo"), (1200, "Arriba abajo izquierda"), (2000, "Arriba, abajo, izquierda.")],
     ["up", "down", "left"]),
    ("en, revisions", [(300, "Up"), (420, "App"), (700, "Up up"), (1000, "Up up lift"), (1100, "Up up left"), (1800, "Up up left.")],
     ["up", "up", "left"]),
    ("en, counts", [(300, "Three"), (500, "Three times"), (800, "Three times up"), (1300, "Three times up left"),
                    (2000, "Three times up left.")], ["up", "up", "up", "left"]),
]


def stream() -> None:
    print("stream: game mode, partial transcripts replayed in real time -> key downs (fake sink)")
    lat: list[float] = []
    ok = 0
    for name, seq, expected in STREAMS:
        sink = K.FakeSink()
        f = make(sink)
        f.on_final("game mode on")
        f.begin_utterance()
        start = time.perf_counter()
        for i, (ms, text) in enumerate(seq):
            while (time.perf_counter() - start) * 1000 < ms:
                time.sleep(0.0005)
            before = len(sink.downs())
            t0 = time.perf_counter()
            if i == len(seq) - 1:
                f.on_final(text)
            else:
                f.on_partial(text)
            f.dispatcher.wait_idle()
            downs = [e for e in sink.events if e[1] == "down"]
            if len(downs) > before:  # this partial carried a new word: time to its first key down
                lat.append((downs[before][0] - t0) * 1000)
        downs = [e for e in sink.events if e[1] == "down"]
        got = [e[2] for e in downs]
        good = got == expected
        ok += good
        print(f"    {name:<15} fired {got}  {'ok' if good else 'WRONG, expected ' + str(expected)}")
        f.close()
    print(f"    {ok}/{len(STREAMS)} streams fired exactly the spoken keys, each once")
    show("partial with a new word -> key down", lat)


def game(n: int) -> None:
    print("game: final text -> key event acknowledged by a game page in headless Chromium (CDP)")
    from spacedive.fast.testgame import FakeGame

    g = FakeGame()
    try:
        sink = TimedSink(g.sink())
        f = make(sink)
        xs = []
        for i in range(n):
            sink.arm()
            t0 = time.perf_counter()
            f.on_final(["up", "down", "left", "right"][i % 4])
            f.dispatcher.wait_idle()
            xs.append((sink.first - t0) * 1000)
        show("final text -> keyDown delivered to the page (round trip)", xs)
        g.eval("Object.assign(window.state, {x: 4, y: 4, jumps: 0})")
        f.on_final("game mode on")
        f.begin_utterance()
        for p in ["Up", "Up up", "Up up left", "Up up left jump"]:
            f.on_partial(p)
        f.on_final("Up up left jump.")
        f.dispatcher.wait_idle()
        s = g.state()
        print(f"    game mode 'Up up left jump' -> player at x={s['x']} y={s['y']}, jumps={s['jumps']} (expected x=3 y=2 jumps=1)")
        f.close()
    finally:
        g.close()


STT_CASES = [
    ("en", "Samantha", "up, up, left, jump", ["up", "up", "left", "space"]),
    ("de", "Anna", "hoch, hoch, links, springen", ["up", "up", "left", "space"]),
    ("fr", "Thomas", "haut, bas, gauche, droite", ["up", "down", "left", "right"]),
    ("it", "Alice", "su, giù, sinistra, destra", ["up", "down", "left", "right"]),
    ("es", "Mónica", "arriba, abajo, izquierda, derecha", ["up", "down", "left", "right"]),
    ("en", "Samantha", "three times up", ["up", "up", "up"]),
    ("de", "Anna", "dreimal rechts", ["right", "right", "right"]),
]


def stt(step_ms: int) -> None:
    """Real speech recognition, offline: `say` writes audio to a file (nothing is played), whisper.cpp reads it."""
    print(f"stt: say -> wav -> whisper.cpp on growing prefixes every {step_ms} ms = partials -> game mode keys")
    import httpx

    model = next((p for p in [ROOT / "models" / "ggml-small-q5_1.bin", Path.home() / "Documents" / "Spacedive" / "models" / "ggml-small-q5_1.bin"]
                  if p.exists()), None)
    if model is None:
        print("    skipped: multilingual whisper model ggml-small-q5_1.bin not found")
        return
    import shutil

    exe = next((str(p) for p in [Path(os.environ.get("WHISPER_SERVER", "/nonexistent")), ROOT / "bin" / "whisper-server",
                                 Path.home() / "Documents" / "Spacedive" / "bin" / "whisper-server"] if p.is_file()), None) or shutil.which("whisper-server")
    if exe is None:
        print("    skipped: whisper-server not found")
        return
    import wave

    http = httpx.Client(timeout=30)
    ok = 0
    infer: list[float] = []
    with tempfile.TemporaryDirectory() as tmp:
        for n_lang, lang in enumerate(dict.fromkeys(c[0] for c in STT_CASES)):
            port = 8199 + n_lang
            # whisper-server reads the language at start only (the per-request field is ignored, "auto" guesses English on short clips)
            proc = subprocess.Popen([exe, "-m", str(model), "--host", "127.0.0.1", "--port", str(port), "-t", "4", "-nt", "-l", lang],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(300):
                    if proc.poll() is not None:
                        raise RuntimeError(f"whisper-server exited ({proc.returncode})")
                    try:
                        http.get(f"http://127.0.0.1:{port}/", timeout=1)
                        break
                    except Exception:  # noqa: BLE001
                        time.sleep(0.1)
                for _lang, voice, text, expected in [c for c in STT_CASES if c[0] == lang]:
                    wav = Path(tmp) / f"{lang}.wav"
                    subprocess.run(["say", "-v", voice, "-o", str(wav), "--data-format=LEI16@16000", text], check=True)
                    with wave.open(str(wav)) as w:
                        rate = w.getframerate()
                        pcm = w.readframes(w.getnframes())
                    sink = K.FakeSink()
                    f = make(sink)
                    f.on_final("game mode on")
                    f.begin_utterance()
                    partials = []
                    step = int(rate * step_ms / 1000) * 2
                    cuts = list(range(step, len(pcm), step)) + [len(pcm)]
                    for j, cut in enumerate(cuts):
                        buf = Path(tmp) / "part.wav"
                        with wave.open(str(buf), "wb") as o:
                            o.setnchannels(1)
                            o.setsampwidth(2)
                            o.setframerate(rate)
                            o.writeframes(pcm[:cut])
                        t0 = time.perf_counter()
                        r = http.post(f"http://127.0.0.1:{port}/inference", files={"file": ("a.wav", buf.read_bytes(), "audio/wav")},
                                      data={"response_format": "json"})
                        infer.append((time.perf_counter() - t0) * 1000)
                        said = (r.json().get("text") or "").strip()
                        if not said or said.startswith("[") or said.startswith("("):
                            continue
                        partials.append(said)
                        (f.on_final if j == len(cuts) - 1 else f.on_partial)(said)
                    f.dispatcher.wait_idle()
                    got = sink.downs()
                    good = got == expected
                    ok += good
                    print(f"    {lang} {text!r:<36} partials {partials} -> {got} {'ok' if good else 'WRONG, said ' + str(expected)}")
                    f.close()
            finally:
                proc.terminate()
                proc.wait(5)
    print(f"    {ok}/{len(STT_CASES)} spoken phrases fired exactly the right keys")
    show("whisper.cpp inference per partial (not Apple speech)", infer)


def live(n: int) -> None:
    print("live: the old path, Brain.evaluate (Spacedive intent) on the same words")
    for d in [ROOT, *ROOT.parents, Path.home() / "Documents" / "Spacedive"]:
        env = d / ".env"
        if env.is_file():
            for line in env.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
            break
    if not (os.environ.get("TYPESAFE_API_KEY") or os.environ.get("OPENROUTER_API_KEY")):
        print("    skipped: no key")
        return
    from spacedive.brain.brain import Brain

    b = Brain()
    xs = []
    words = ["up", "3 times up", "dreimal hoch", "page down", "press enter"]
    for i in range(n):
        t0 = time.perf_counter()
        plan = b.evaluate(words[i % len(words)], front="Finder")
        xs.append((time.perf_counter() - t0) * 1000)
        shown = {k: v for k, v in plan.args.items() if k in ("direction", "shortcut", "times", "key", "op")}
        print(f"    {words[i % len(words)]!r:<16} -> {plan.action} {shown}")
    show(f"Brain.evaluate ({b.model}) before any key", xs)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("-n", type=int, default=2000)
    p.add_argument("--stt", action="store_true")
    p.add_argument("--live", action="store_true")
    p.add_argument("--live-n", type=int, default=5)
    p.add_argument("--step-ms", type=int, default=250)
    p.add_argument("--no-game", action="store_true")
    a = p.parse_args()
    unit(a.n)
    stream()
    if not a.no_game:
        try:
            game(min(a.n, 300))
        except Exception as e:  # noqa: BLE001
            print(f"  game: skipped ({e})")
    if a.stt:
        stt(a.step_ms)
    if a.live:
        live(a.live_n)


if __name__ == "__main__":
    main()
