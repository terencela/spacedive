"""A microphone that records only zeros.

A muted input, a headset that was unplugged, or a device macOS still lists but that delivers nothing gives samples
that are exactly zero (true room silence is never exactly zero). Each hold of the talk key long enough to judge
(MIN_SECONDS) is noted here; after SILENT_STREAK such holds in a row the mic is reported as silent, by the pill at
once and by `spacedive doctor` later. The note is one small JSON file in the data folder; no audio is kept.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import numpy as np

MIN_SECONDS = 0.5   # shorter holds are taps: too little audio to judge the microphone
SILENT_STREAK = 2   # holds in a row with only zeros before the microphone counts as silent
FILE = "mic-health.json"

LINE_EN = "The microphone sends only silence. Check the input in Sound settings, or plug the headset in again."
LINE_DE = "Das Mikrofon liefert nur Stille. Prüfe den Eingang in den Ton-Einstellungen oder steck das Headset neu ein."


def all_zero(samples: np.ndarray | None) -> bool:
    """True when a capture holds no signal at all (every sample exactly 0)."""
    return samples is not None and samples.size > 0 and not np.any(samples)


def path(data: Path | None = None) -> Path:
    if data is None:
        from spacedive import config

        data = config.DATA
    return Path(data) / FILE


def read(data: Path | None = None) -> dict[str, Any]:
    try:
        got = json.loads(path(data).read_text())
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001  (missing or broken: nothing known yet)
        return {}


def note(silent: bool, seconds: float, device: str = "", data: Path | None = None) -> dict[str, Any]:
    """One hold. Returns the new state ({"streak", "last_silent", "last_sound", "device"})."""
    st = read(data)
    if seconds < MIN_SECONDS:
        return st
    now = time.time()
    if silent:
        st["streak"] = int(st.get("streak", 0)) + 1
        st["last_silent"] = now
    else:
        st["streak"] = 0
        st["last_sound"] = now
    if device:
        st["device"] = device[:120]
    try:
        p = path(data)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(st))
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001  (a read-only data folder only loses the doctor hint)
        pass
    return st


def silent(st: dict[str, Any]) -> bool:
    return int(st.get("streak", 0)) >= SILENT_STREAK


def line() -> str:
    from spacedive import lang

    return lang.t(LINE_DE, LINE_EN)


def doctor_check(data: Path | None = None) -> Any:
    """The doctor's row: "fix" after SILENT_STREAK silent holds in a row, "ok" once a hold had sound, else optional."""
    from spacedive.doctor import Check

    st = read(data)
    where = f" ({st['device']})" if st.get("device") else ""
    if silent(st):
        when = time.strftime("%d %b %H:%M", time.localtime(float(st.get("last_silent", 0))))
        return Check("mic_signal", "Microphone signal", "missing",
                     f"the last {st['streak']} holds{where} recorded only zeros (last {when})",
                     "Unmute the input or pick another one in System Settings › Sound › Input, or plug the headset "
                     "in again; then hold the talk key and speak once.")
    if st.get("last_sound"):
        return Check("mic_signal", "Microphone signal", "ok", f"sound in the last hold{where}", required=False)
    return Check("mic_signal", "Microphone signal", "optional", "not measured yet: hold the talk key and speak once",
                 required=False)
