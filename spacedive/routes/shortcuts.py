"""Your saved Shortcuts (Shortcuts app) by voice: "Starte den Kurzbefehl Tagesplan", "run Resize Image".

Only a clear match runs: the shortcut's name appears in the command, or the command is almost exactly the name.
Running a shortcut can change anything, so every run goes through the broker. Text after ":" or "mit"/"with"
is passed as input (a temporary file, `shortcuts run NAME --input-path FILE`).
"""
from __future__ import annotations

import difflib
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from spacedive import broker

FILLER = re.compile(r"\b(bitte|please|run|start|starte|starten|führe|fuehre|aus|ausführen|mach|mache|öffne|open|the|den|die|das|"
                    r"my|mein|meinen|shortcut|shortcuts|kurzbefehl|kurzbefehle)\b", re.I)
MIN_RATIO = 0.88
_CACHE: tuple[float, list[str]] | None = None


def list_shortcuts(max_age: float = 300) -> list[str]:
    """`shortcuts list` (names, one per line), cached for five minutes. Empty when the tool is missing."""
    global _CACHE
    if _CACHE is not None and time.time() - _CACHE[0] < max_age:
        return _CACHE[1]
    try:
        r = subprocess.run(["shortcuts", "list"], capture_output=True, text=True, timeout=10)
        names = [x.strip() for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired):
        names = []
    _CACHE = (time.time(), names)
    return names


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w ]+", " ", s.lower())).strip()


def match(utterance: str, names: list[str]) -> tuple[str, str] | None:
    """(shortcut name, input text) when one shortcut clearly matches, else None."""
    u = _norm(utterance)
    best: tuple[int, str] | None = None
    for n in names:
        nn = _norm(n)
        if len(nn) >= 3 and re.search(rf"(?<!\w){re.escape(nn)}(?!\w)", u) and (best is None or len(nn) > best[0]):
            best = (len(nn), n)
    if best is None:
        stripped = _norm(FILLER.sub(" ", re.split(r":\s", utterance, maxsplit=1)[0]))
        scored = sorted(((difflib.SequenceMatcher(None, stripped, _norm(n)).ratio(), n) for n in names), reverse=True)
        if scored and scored[0][0] >= MIN_RATIO and (len(scored) < 2 or scored[1][0] < scored[0][0] - 0.05):
            best = (0, scored[0][1])
    if best is None:
        return None
    name = best[1]
    # The input: "<name> with/mit/für/for …" first, else what follows ": " ("Übersetze: Hallo"). A colon inside a URL
    # ("https://…") or a time ("10:30") is part of the input, never where it starts.
    m = re.search(rf"{re.escape(name)}\s+(?:mit|with|für|for)\s+(.+)$", utterance, re.I | re.S)
    if not m:
        m = re.search(r":\s+(.+)$", utterance, re.S)
    return name, m.group(1).strip() if m else ""


def run_shortcut(name: str, text: str = "", timeout: float = 90) -> str:
    with tempfile.TemporaryDirectory() as d:
        cmd = ["shortcuts", "run", name, "--output-path", str(Path(d) / "out.txt")]
        if text:
            src = Path(d) / "in.txt"
            src.write_text(text)
            cmd += ["--input-path", str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "shortcut failed")
        out = Path(d) / "out.txt"
        return (out.read_text(errors="replace") if out.exists() else r.stdout).strip()


def handle(utterance: str, *, names: list[str] | None = None, run: Callable[[str, str], str] = run_shortcut) -> str | None:
    """None = no shortcut clearly matches (the caller falls back to the click loop)."""
    hit = match(utterance, list_shortcuts() if names is None else names)
    if hit is None:
        print("  ⇢ shortcut: no clear match")
        return None
    from spacedive.lang import german, t

    name, give = hit
    key = f"Kurzbefehl «{name}» ausführen"  # what "Always allow" remembers, in every language
    label = key if german() else f'Run shortcut "{name}"'
    if not broker.get().check("shortcut", label, detail=give, route="shortcut", app="Shortcuts", key=key):
        return t("Abgebrochen.", "Cancelled.")
    try:
        out = run(name, give)
    except Exception as e:  # noqa: BLE001
        from spacedive.routes.apple import plain_error

        if isinstance(e, subprocess.TimeoutExpired):  # its text is the whole command line: never said
            return t("Der Kurzbefehl «{n}» hat zu lange gebraucht.", 'The shortcut "{n}" took too long.', n=name)
        return plain_error(e, failed=t("Der Kurzbefehl «{n}» hat nicht geklappt", 'The shortcut "{n}" failed', n=name))
    return out[:400] if out else t("Kurzbefehl «{n}» ist gelaufen.", 'Shortcut "{n}" ran.', n=name)
