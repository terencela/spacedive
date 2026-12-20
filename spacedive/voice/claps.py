"""Hearing a clap: a single clap and a double clap, from the microphone, on this Mac only.

Opt-in. The microphone is opened for this only while a clap rule exists (or the person said "listen for claps"), and
only when Microphone access is already granted: this module never asks macOS for it, so it never shows a prompt.

What it does with the sound: short frames of samples go through a few numbers (loudness, how fast it rose and fell,
where its energy sits in the spectrum) and are dropped. Nothing is recorded, stored or sent anywhere, and no speech
recognition runs on this stream.

A clap is a short loud transient:
  - onset: the level jumps well above the room's floor within a few milliseconds;
  - decay: 40-80 ms later it has fallen by 12 dB, and by 100-200 ms it is near the floor again (a vowel stays loud);
  - spectrum: noise-like and bright (energy above 1 kHz, a flat spectrum, little below 300 Hz), unlike a voiced
    sound (harmonic, dark) or a knock on the desk (low thump);
  - context: quiet just before it, and not part of a run of clicks (typing) or of talking.
A loud finger snap passes the same checks, so it counts as a clap.

Two claps 0.12-0.7 s apart are a double clap. Three or more in a row are applause or typing: nothing. A single clap is
reported once no second one came within PAIR_S. After an event, CLAP_COOLDOWN_S passes before the next one; each
event carries its own number, so it fires at most once.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np

HOP_S = 0.0025          # one level reading every 2.5 ms
ATTACK_HOPS = 8         # the 20 ms before the onset it must rise over
LOOK_S = 0.21           # how long after an onset the shape is judged
PAIR_S = 0.7            # a second clap later than this is not a double clap
PAIR_MIN_S = 0.12       # closer than this is the same clap (its echo)
TAIL_S = 0.35           # after a double clap: quiet this long (no third clap, no typing run)
CLAP_COOLDOWN_S = 0.8   # after an event, claps are not heard for this long
QUIET_BEFORE_S = 0.3    # no other sound onset this long before the first clap
BUSY_WINDOW_S = 2.0     # more than BUSY_ONSETS onsets in this window before the first clap: typing or talking
BUSY_ONSETS = 2


def _env_db(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


PEAK_DBFS = _env_db("SPACEDIVE_CLAP_PEAK_DB", -20.0)  # the loudest sample of a clap reaches at least this
OVER_FLOOR_DB = 26.0     # and this far above the room's floor
RISE_DB = 15.0           # its level jumps this much over the 20 ms before it
ONSET_DB = 12.0          # any sound onset (for the quiet/busy checks): this jump, 15 dB over the floor
MID_DROP_DB = 12.0       # 40-80 ms after the onset: at least this far below the peak
LATE_DROP_DB = 18.0      # 100-200 ms after: at least this far below the peak
LOUD_MAX_S = 0.035       # time spent within 10 dB of the peak
MIN_CENTROID_HZ = 900.0
MIN_FLATNESS = 0.10
MAX_LOW_SHARE = 0.40     # energy below 300 Hz
MIN_HIGH_SHARE = 0.45    # energy above 1 kHz


def _db(x: float) -> float:
    return 20.0 * float(np.log10(max(x, 1e-10)))


@dataclass(frozen=True)
class ClapEvent:
    """One heard gesture: count 1 (a clap) or 2 (a double clap), `at` in seconds of audio since the stream began."""
    id: int
    count: int
    at: float

    @property
    def kind(self) -> str:
        return "double" if self.count == 2 else "single"


def spectrum_ok(samples: np.ndarray, rate: int) -> bool:
    """The first ~20 ms of a transient sound like a clap: bright and noise-like, not voiced, not a low thump."""
    x = np.asarray(samples, dtype=np.float64)
    if x.size < 32:
        return False
    x = x - x.mean()
    win = np.hanning(x.size)
    p = np.abs(np.fft.rfft(x * win)) ** 2
    f = np.fft.rfftfreq(x.size, 1.0 / rate)
    total = float(p.sum())
    if total <= 0:
        return False
    centroid = float((f * p).sum() / total)
    low = float(p[f < 300].sum()) / total
    high = float(p[f >= 1000].sum()) / total
    band = p[(f >= 300) & (f <= min(8000.0, rate / 2 - 1))]
    if band.size < 4:
        return False
    band = band + 1e-20
    flatness = float(np.exp(np.mean(np.log(band))) / np.mean(band))
    return (centroid >= MIN_CENTROID_HZ and flatness >= MIN_FLATNESS and low <= MAX_LOW_SHARE
            and high >= MIN_HIGH_SHARE)


class ClapDetector:
    """Feed mono float32 samples (any rate from 16 kHz up); get ClapEvents back. Pure numpy, no device, no clock:
    time is the number of samples fed, so tests drive it with generated waveforms."""

    def __init__(self, rate: int = 48000) -> None:
        self.rate = 0
        self._reset(rate)
        self._next_id = 1

    # -- state

    def _reset(self, rate: int) -> None:
        self.rate = int(rate)
        self.hop = max(16, int(round(self.rate * HOP_S)))
        self.n = 0                     # samples fed so far
        self._left = np.zeros(0, np.float32)
        self._ring = np.zeros(0, np.float32)  # the last second of samples (for the spectrum check)
        self._ring_start = 0           # sample index of _ring[0]
        self._levels: deque[tuple[int, float, float]] = deque(maxlen=int(3.0 / HOP_S))  # (hop start, rms dB, peak dB)
        self._floor = -70.0
        self._pending: list[tuple[int, float]] = []  # onsets waiting for their shape: (sample index, peak dB so far)
        self._onsets: deque[float] = deque(maxlen=64)  # times (s) of every sound onset, claps included
        self._claps: list[float] = []  # accepted claps of the gesture now forming
        self._quiet_until = -1.0       # cooldown: no clap starts before this time (s)
        self._last_cand = -1.0         # time (s) of the last clap candidate

    def reset(self) -> None:
        """Forget everything heard so far (used across a pause, so sound from before never joins sound after)."""
        self._reset(self.rate)

    @property
    def now(self) -> float:
        return self.n / self.rate if self.rate else 0.0

    # -- feeding

    def feed(self, samples: np.ndarray, rate: int | None = None) -> list[ClapEvent]:
        if rate and int(rate) != self.rate:
            self._reset(int(rate))
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return []
        if x.size > 4096:  # a long stretch at once (a file, a test): in tap-sized pieces, so the ring keeps up
            out: list[ClapEvent] = []
            for i in range(0, x.size, 1024):
                out += self.feed(x[i:i + 1024])
            return out
        self._ring = np.concatenate([self._ring, x])
        keep = self.rate  # one second
        if self._ring.size > keep:
            cut = self._ring.size - keep
            self._ring = self._ring[cut:]
            self._ring_start += cut
        data = np.concatenate([self._left, x]) if self._left.size else x
        start = self.n - self._left.size
        events: list[ClapEvent] = []
        i = 0
        while i + self.hop <= data.size:
            frame = data[i:i + self.hop]
            events += self._hop(start + i, frame)
            i += self.hop
        self._left = data[i:].copy()
        self.n += x.size
        return events

    def _hop(self, at: int, frame: np.ndarray) -> list[ClapEvent]:
        rms = _db(float(np.sqrt(np.mean(frame.astype(np.float64) ** 2))))
        peak = _db(float(np.max(np.abs(frame))))
        before = [lv for _, lv, _ in list(self._levels)[-ATTACK_HOPS:]]
        self._levels.append((at, rms, peak))
        t = at / self.rate
        if before:
            rise = rms - max(before)
            if rise >= ONSET_DB and rms >= self._floor + 15.0 and (not self._onsets or t - self._onsets[-1] > 0.05):
                self._onsets.append(t)
            # A clap's attack can straddle two readings: the second one may be the one that qualifies.
            if rise >= RISE_DB and rms >= self._floor + OVER_FLOOR_DB - 6.0 and t - self._last_cand > 0.05:
                self._last_cand = t
                self._pending.append((at, peak))
        # the room's floor: falls at once, rises slowly (about 10 dB per second)
        if rms < self._floor:
            self._floor = rms
        else:
            self._floor = min(rms, self._floor + 10.0 * HOP_S)
        events: list[ClapEvent] = []
        due = [p for p in self._pending if at - p[0] >= LOOK_S * self.rate]
        if due:
            self._pending = [p for p in self._pending if at - p[0] < LOOK_S * self.rate]
            for onset, _ in due:
                if self._is_clap(onset):
                    self._claps_add(onset / self.rate)
        events += self._decide(t)
        return events

    # -- one transient

    def _is_clap(self, onset: int) -> bool:
        return not self.judge(onset)

    def judge(self, onset: int) -> str:
        """Why the sound starting at sample `onset` is not a clap ("" when it is one)."""
        # The shape is judged up to the next sound onset: a second clap 150 ms later is not "still loud".
        after = [o for o in self._onsets if o * self.rate > onset + 0.05 * self.rate]
        end = round(min(after) * self.rate) if after else float("inf")
        levels = [(a, r, p) for a, r, p in self._levels if onset <= a < end]
        if not levels:
            return "no level"
        first = [p for a, _, p in levels if a < onset + 0.015 * self.rate]
        peak = max(first) if first else levels[0][2]
        peak_rms = max(r for a, r, _ in levels if a < onset + 0.015 * self.rate)
        floor_before = min((r for a, r, _ in self._levels if onset - 0.2 * self.rate <= a < onset), default=-70.0)
        if peak < PEAK_DBFS:
            return "quiet"
        if peak_rms - floor_before < OVER_FLOOR_DB:
            return "near the floor"

        def mean_db(a0: float, a1: float) -> float | None:
            vals = [r for a, r, _ in levels if onset + a0 * self.rate <= a < onset + a1 * self.rate]
            if not vals:
                return None
            return _db(float(np.sqrt(np.mean(np.power(10.0, np.array(vals) / 10.0)))))

        mid, late = mean_db(0.04, 0.08), mean_db(0.10, 0.20)
        if mid is None or peak_rms - mid < MID_DROP_DB:
            return "slow decay"
        if late is not None and peak_rms - late < LATE_DROP_DB:
            return "long tail"
        loud = sum(1 for _, r, _ in levels if r >= peak_rms - 10.0) * HOP_S
        if loud > LOUD_MAX_S:
            return "too long"
        i0 = onset - self._ring_start - int(0.001 * self.rate)
        i1 = i0 + int(0.021 * self.rate)
        if i0 < 0 or i1 > self._ring.size:
            return "no samples"
        return "" if spectrum_ok(self._ring[i0:i1], self.rate) else "spectrum"

    # -- the gesture

    def _claps_add(self, t: float) -> None:
        if t < self._quiet_until:
            return
        if self._claps and t - self._claps[-1] < PAIR_MIN_S:
            return  # the same clap (its echo)
        if not self._claps:
            recent = [o for o in self._onsets if t - BUSY_WINDOW_S <= o < t - 0.02]
            if any(o >= t - QUIET_BEFORE_S for o in recent) or len(recent) > BUSY_ONSETS:
                return  # typing or talking just before: not a clap gesture
        self._claps.append(t)

    def _decide(self, now: float) -> list[ClapEvent]:
        if not self._claps:
            return []
        first, last = self._claps[0], self._claps[-1]
        if len(self._claps) == 2 and last - first > PAIR_S:  # too far apart: the first was a clap on its own
            self._claps = [first]
            later = last
        else:
            later = None
        if self._pending:
            return []  # a sound is still being judged: it may be the next clap of this gesture
        others = [o for o in self._onsets if o > first + 0.02 and all(abs(o - c) > 0.03 for c in self._claps)]
        if len(self._claps) >= 3:
            if now - last >= TAIL_S:
                self._claps = []  # applause or a run of clicks: nothing
            return []
        if len(self._claps) == 2:
            if now - last < TAIL_S:
                return []
            self._claps = []
            if any(o > last for o in others) or len(others) > 1:
                return []  # a third sound right after (more claps, talking, typing): not a double clap
            return [self._emit(2, now)]
        if now - first < PAIR_S:
            return []
        self._claps = [later] if later is not None else []
        if [o for o in others if later is None or o < later - 0.03]:
            return []  # sound right after the clap (talking, typing): not a deliberate clap
        return [self._emit(1, now)]

    def _emit(self, count: int, now: float) -> ClapEvent:
        ev = ClapEvent(self._next_id, count, round(now, 3))
        self._next_id += 1
        self._quiet_until = now + CLAP_COOLDOWN_S
        return ev


# ---------------------------------------------------------------- the microphone (opt-in)

def mic_allowed() -> bool | None:
    """Microphone access is already granted to this process. Read only: never asks. None when it cannot be told."""
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio  # type: ignore

        return int(AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)) == 3
    except Exception:  # noqa: BLE001
        return None


# Apps whose microphone use means a call: while one of them records, claps are not listened for.
CALL_BUNDLES = ("us.zoom.", "com.microsoft.teams", "com.apple.facetime", "com.apple.avconferenced", "com.cisco.webex",
                "com.webex.", "com.tinyspeck.slackmacgap", "com.hnc.discord", "com.skype.", "com.google.chrome",
                "com.apple.webkit", "com.apple.safari", "company.thebrowser.", "com.microsoft.edgemac", "org.mozilla.",
                "com.brave.", "com.vivaldi.", "com.operasoftware.", "net.whatsapp.", "ru.keepcoder.telegram",
                "com.whereby.", "com.loom.", "com.around.", "com.gather.", "com.ringcentral.", "com.logmein.")


def call_in(processes: list[tuple[int, str, bool]], own_pid: int | None = None) -> str:
    """The bundle id of a call app that records from the microphone now, "" if none. `processes`: (pid, bundle id,
    records input) for each process using audio."""
    own = os.getpid() if own_pid is None else own_pid
    for pid, bundle, records in processes:
        b = (bundle or "").lower()
        if records and pid != own and b and any(b.startswith(p) for p in CALL_BUNDLES):
            return bundle
    return ""


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


def audio_processes() -> list[tuple[int, str, bool]] | None:
    """(pid, bundle id, records input) for every process using audio (CoreAudio, macOS 14.2+). None when it cannot
    be read (older macOS): then a call is not detectable and claps are still heard."""
    import ctypes
    import ctypes.util

    try:
        ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    except OSError:
        return None

    class Addr(ctypes.Structure):
        _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("elem", ctypes.c_uint32)]

    get_size = ca.AudioObjectGetPropertyDataSize
    get_size.argtypes = [ctypes.c_uint32, ctypes.POINTER(Addr), ctypes.c_uint32, ctypes.c_void_p,
                         ctypes.POINTER(ctypes.c_uint32)]
    get = ca.AudioObjectGetPropertyData
    get.argtypes = [ctypes.c_uint32, ctypes.POINTER(Addr), ctypes.c_uint32, ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    glob = _fourcc("glob")

    def read(obj: int, sel: str, ctype):  # noqa: ANN001, ANN202
        a = Addr(_fourcc(sel), glob, 0)
        out = ctype()
        size = ctypes.c_uint32(ctypes.sizeof(out))
        if get(obj, ctypes.byref(a), 0, None, ctypes.byref(size), ctypes.byref(out)) != 0:
            return None
        return out.value if hasattr(out, "value") else out

    a = Addr(_fourcc("prs#"), glob, 0)
    size = ctypes.c_uint32(0)
    if get_size(1, ctypes.byref(a), 0, None, ctypes.byref(size)) != 0 or size.value == 0:
        return None
    count = size.value // 4
    ids = (ctypes.c_uint32 * count)()
    if get(1, ctypes.byref(a), 0, None, ctypes.byref(size), ids) != 0:
        return None
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    out = []
    for obj in ids[: size.value // 4]:
        pid = read(obj, "ppid", ctypes.c_int32)
        records = read(obj, "piri", ctypes.c_uint32)
        ref = read(obj, "pbid", ctypes.c_void_p)
        bundle = ""
        if ref:
            buf = ctypes.create_string_buffer(256)
            if cf.CFStringGetCString(ref, buf, 256, 0x08000100):  # UTF-8
                bundle = buf.value.decode("utf-8", "replace")
            cf.CFRelease(ref)
        out.append((int(pid or 0), bundle, bool(records)))
    return out


def call_now() -> str:
    """The call app that records from the microphone right now, "" if none or not detectable."""
    try:
        procs = audio_processes()
    except Exception:  # noqa: BLE001
        return ""
    return call_in(procs) if procs else ""


class ClapListener:
    """Hears claps from the default input while on. Its own AVAudioEngine tap, next to the talk key's: both read the
    same input and neither changes it. While `quiet()` says so (Spacedive speaks, the talk key is held, a call is on,
    everything is paused) the samples are dropped unread and the detector starts over afterwards."""

    def __init__(self, on_event: Callable[[ClapEvent], None], quiet: Callable[[], str] | None = None) -> None:
        self.on_event = on_event
        self.quiet = quiet or (lambda: "")
        self.detector = ClapDetector()
        self._engine = None
        self._lock = threading.Lock()
        self._q: deque[tuple[np.ndarray, int]] = deque(maxlen=200)
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None
        self._on = False
        self._muted = ""   # why the samples are dropped now ("" = listening)
        self._call = ""
        self._call_checked = 0.0
        self.error = ""

    @property
    def on(self) -> bool:
        return self._on

    def start(self) -> str:
        """Starts listening. Returns "" on success, else one plain reason (nothing was opened then)."""
        with self._lock:
            if self._on:
                return ""
            allowed = mic_allowed()
            if allowed is not True:  # not granted (or not asked yet): never open the mic, never prompt
                self.error = "no_permission"
                return "no_permission"
            try:
                from AVFoundation import AVAudioEngine  # type: ignore

                from spacedive.pointer.level import LoudestChannel
                from spacedive.voice.live_speech import buffer_samples

                engine = AVAudioEngine.alloc().init()
                node = engine.inputNode()
                fmt = node.outputFormatForBus_(0)
                if fmt is None or fmt.channelCount() < 1 or not fmt.sampleRate():
                    self.error = "no_input"
                    return "no_input"
                rate = int(fmt.sampleRate())
                picker = LoudestChannel()

                def tap(buffer, _when) -> None:  # noqa: ANN001  (audio thread: copy and hand over, nothing more)
                    if not self._on:
                        return
                    try:
                        self._q.append((buffer_samples(buffer, picker), rate))
                        self._wake.set()
                    except Exception:  # noqa: BLE001
                        pass

                node.installTapOnBus_bufferSize_format_block_(0, 1024, fmt, tap)
                if not engine.startAndReturnError_(None):
                    node.removeTapOnBus_(0)
                    self.error = "no_start"
                    return "no_start"
            except Exception as e:  # noqa: BLE001
                self.error = f"error: {e}"
                return "no_start"
            self._engine = engine
            self._on = True
            self.error = ""
            self.detector = ClapDetector(rate)
            self._worker = threading.Thread(target=self._work, daemon=True, name="claps")
            self._worker.start()
            return ""

    def stop(self) -> None:
        with self._lock:
            self._on = False
            engine, self._engine = self._engine, None
            self._wake.set()
        if engine is not None:
            try:
                engine.inputNode().removeTapOnBus_(0)
            except Exception:  # noqa: BLE001
                pass
            try:
                engine.stop()
            except Exception:  # noqa: BLE001
                pass
        self._q.clear()

    def muted_by(self) -> str:
        """Why claps are not heard right now ("" while they are)."""
        return self._muted

    def _quiet_now(self) -> str:
        why = ""
        try:
            why = self.quiet() or ""
        except Exception:  # noqa: BLE001
            why = ""
        if not why:
            now = time.monotonic()
            if now - self._call_checked >= 2.0:  # a call starts rarely: look every 2 s
                self._call_checked = now
                self._call = call_now()
            if self._call:
                why = "call"
        return why

    def _work(self) -> None:
        while self._on:
            self._wake.wait(0.5)
            self._wake.clear()
            while self._q and self._on:
                samples, rate = self._q.popleft()
                self.feed(samples, rate)

    def feed(self, samples: np.ndarray, rate: int) -> list[ClapEvent]:
        """One buffer from the tap (tests call it with generated audio)."""
        why = self._quiet_now()
        if why:
            if not self._muted:
                self.detector.reset()  # nothing heard before the pause joins what comes after it
            self._muted = why
            return []
        if self._muted:
            self._muted = ""
            self.detector.reset()
        events = self.detector.feed(samples, rate)
        for ev in events:
            try:
                self.on_event(ev)
            except Exception as e:  # noqa: BLE001  (a failing rule never stops the listening)
                print(f"  ! clap rule: {e}", flush=True)
        return events
