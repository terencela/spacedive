"""Generated test audio for the clap detector: claps, snaps, speech-like and typing-like sound, a desk knock.
No microphone, no recording: every waveform is made from numbers here, with a fixed seed."""
from __future__ import annotations

import numpy as np

RATE = 48000


def _band(noise: np.ndarray, rate: int, lo: float, hi: float) -> np.ndarray:
    spec = np.fft.rfft(noise)
    f = np.fft.rfftfreq(noise.size, 1.0 / rate)
    spec[(f < lo) | (f > hi)] = 0
    out = np.fft.irfft(spec, n=noise.size)
    return out / (np.max(np.abs(out)) + 1e-12)


def silence(seconds: float, rate: int = RATE, level_db: float = -62.0, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(int(seconds * rate)) * 10 ** (level_db / 20)).astype(np.float32)


def clap(rate: int = RATE, peak_db: float = -6.0, tau_ms: float = 7.0, seed: int = 2, reverb_db: float = -24.0,
         lo: float = 600.0, hi: float = 7000.0) -> np.ndarray:
    """A hand clap: a bright noise burst, 0.5 ms attack, fast exponential decay, a faint room tail."""
    rng = np.random.default_rng(seed)
    n = int(0.3 * rate)
    t = np.arange(n) / rate
    burst = _band(rng.standard_normal(n), rate, lo, hi)
    env = np.minimum(t / 0.0005, 1.0) * np.exp(-t / (tau_ms / 1000))
    tail = _band(rng.standard_normal(n), rate, 300, 6000) * np.exp(-t / 0.06) * 10 ** (reverb_db / 20)
    x = burst * env + tail * np.minimum(t / 0.002, 1.0)
    return (x / np.max(np.abs(x)) * 10 ** (peak_db / 20)).astype(np.float32)


def snap(rate: int = RATE, peak_db: float = -10.0, seed: int = 3) -> np.ndarray:
    """A finger snap: shorter and higher than a clap."""
    return clap(rate, peak_db, tau_ms=3.5, seed=seed, reverb_db=-28.0, lo=1500.0, hi=9000.0)


def knock(rate: int = RATE, peak_db: float = -6.0) -> np.ndarray:
    """A knock on the desk: a low thump (mostly under 300 Hz)."""
    n = int(0.3 * rate)
    t = np.arange(n) / rate
    x = (np.sin(2 * np.pi * 140 * t) + 0.5 * np.sin(2 * np.pi * 230 * t)) * np.minimum(t / 0.001, 1) * np.exp(-t / 0.02)
    return (x / np.max(np.abs(x)) * 10 ** (peak_db / 20)).astype(np.float32)


def place(base: np.ndarray, sound: np.ndarray, at_s: float, rate: int = RATE) -> np.ndarray:
    i = int(at_s * rate)
    out = base.copy()
    end = min(out.size, i + sound.size)
    out[i:end] += sound[: end - i]
    return out


def with_claps(times: list[float], seconds: float = 3.0, rate: int = RATE, **kw) -> np.ndarray:
    x = silence(seconds, rate)
    for k, at in enumerate(times):
        x = place(x, clap(rate, seed=10 + k, **kw), at, rate)
    return x


def speech_like(seconds: float = 3.0, rate: int = RATE, peak_db: float = -8.0, seed: int = 4,
                plosives: bool = True) -> np.ndarray:
    """Voiced syllables: a 120-180 Hz buzz shaped by formants, 120-260 ms each, with sharp consonant bursts."""
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    out = silence(seconds, rate, seed=seed)
    t0 = 0.15
    while t0 < seconds - 0.4:
        dur = rng.uniform(0.12, 0.26)
        m = int(dur * rate)
        t = np.arange(m) / rate
        f0 = rng.uniform(120, 180)
        voice = np.zeros(m)
        for k in range(1, 40):
            f = f0 * k
            if f > rate / 2 - 1000:
                break
            w = (np.exp(-((f - 700) / 250) ** 2) + 0.6 * np.exp(-((f - 1200) / 300) ** 2) + 0.25 * np.exp(-((f - 2600) / 400) ** 2)
                 + 0.02)
            voice += w * np.sin(2 * np.pi * f * t + rng.uniform(0, 6.28))
        env = np.minimum(t / 0.02, 1.0) * np.minimum((dur - t) / 0.04, 1.0)
        syl = voice * env
        if plosives and rng.random() < 0.6:  # a "t" or "k": a short bright burst right before the vowel
            b = clap(rate, 0.0, tau_ms=4.0, seed=int(rng.integers(1000)), reverb_db=-40)[: int(0.03 * rate)]
            syl[: b.size] += b * 0.9
        syl = syl / (np.max(np.abs(syl)) + 1e-12) * 10 ** ((peak_db - rng.uniform(0, 6)) / 20)
        i = int(t0 * rate)
        out[i:i + m] += syl[: max(0, min(m, n - i))].astype(np.float32)
        t0 += dur + rng.uniform(0.03, 0.12)
    return out


def typing_like(seconds: float = 3.0, rate: int = RATE, peak_db: float = -24.0, seed: int = 5) -> np.ndarray:
    """Key presses: short bright clicks with a small ring, 6-10 a second."""
    rng = np.random.default_rng(seed)
    out = silence(seconds, rate, seed=seed)
    t0 = 0.1
    while t0 < seconds - 0.1:
        m = int(0.03 * rate)
        t = np.arange(m) / rate
        click = _band(rng.standard_normal(m), rate, 1500, 7000) * np.exp(-t / 0.002)
        click += np.sin(2 * np.pi * rng.uniform(2500, 3500) * t) * np.exp(-t / 0.004) * 0.4
        click = click / np.max(np.abs(click)) * 10 ** ((peak_db - rng.uniform(0, 5)) / 20)
        out = place(out, click.astype(np.float32), t0, rate)
        t0 += rng.uniform(0.08, 0.2)
    return out
