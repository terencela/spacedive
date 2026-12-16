"""A short local trail of the last steps, and "Report a problem" (a zip in ~/Downloads that never leaves the Mac).

Each step is one line in ~/Library/Logs/Spacedive/trail.jsonl (0600), only the last 100 are kept:

    {"t": "2026-12-16 14:38:02", "kind": "heard",  "text": "open my notes"}
    {"t": "…", "kind": "route",  "text": "open_app", "app": "Notes"}
    {"t": "…", "kind": "action", "text": "click New Note", "app": "Notes", "ok": true, "by": "auto"}
    {"t": "…", "kind": "result", "text": "Opened Notes."}
    {"t": "…", "kind": "error",  "text": "tts: elevenlabs timed out …"}

Every text goes through the app log's scrub first (spacedive/applog.redact: keys, tokens, card numbers, IBANs) plus
e-mail addresses, and is cut to 200 characters. `record()` never raises: a full disk never stops a task.

`report()` (the menu's "Report a Problem…", `spacedive report`) writes Spacedive-report-<date>.zip to ~/Downloads with
trail.jsonl (scrubbed once more) and version.txt, and returns its path. Nothing is uploaded or sent anywhere.

SPACEDIVE_TRAIL=off keeps no trail. SPACEDIVE_LOG_DIR moves the folder, SPACEDIVE_REPORT_DIR the zip.
"""
from __future__ import annotations

import json
import os
import platform
import re
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

KEEP = 100
KINDS = ("heard", "route", "action", "result", "error")
_lock = threading.Lock()
_count = [0]
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")


def enabled() -> bool:
    return (os.environ.get("SPACEDIVE_TRAIL") or "").strip().lower() not in ("off", "0", "no", "false")


def path() -> Path:
    from spacedive import applog

    return applog.log_dir() / "trail.jsonl"


def clean(text: Any, limit: int = 200) -> str:
    """One line, keys and personal numbers hidden (the app log's scrub), e-mail addresses hidden, at most `limit`."""
    from spacedive import applog

    s = " ".join(str(text).split())
    s = _EMAIL.sub("[email hidden]", applog.redact(s))
    return s if len(s) <= limit else s[: limit - 1] + "…"


def record(kind: str, text: Any = "", **extra: Any) -> None:
    """Add one step. Extra fields: short values only (app, ok, by …); strings are scrubbed like the text."""
    if not enabled():
        return
    try:
        row: dict[str, Any] = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": clean(text)}
        for k, v in extra.items():
            if v is None or v == "":
                continue
            row[k] = v if isinstance(v, (bool, int, float)) else clean(v, 120)
        line = json.dumps(row, ensure_ascii=False)
        p = path()
        with _lock:
            p.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            _count[0] += 1
            if _count[0] % 20 == 0 or p.stat().st_size > 400 * KEEP:  # trim now and then, not on every step
                _trim(p)
    except Exception:  # noqa: BLE001  (the trail never takes a task down)
        pass


def _trim(p: Path) -> None:
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    if len(lines) > KEEP:
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines[-KEEP:]) + "\n")
        os.replace(tmp, p)


def steps() -> list[dict[str, Any]]:
    """The last 100 steps, oldest first (lines that do not read are skipped)."""
    try:
        lines = path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-KEEP:]:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def version() -> str:
    try:
        from importlib.metadata import version as v

        for dist in ("spacedive", "jev"):
            try:
                return v(dist)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return "dev"


def report(dest: Path | str | None = None) -> Path:
    """Save the trail and the version as a zip in ~/Downloads (or `dest`). Returns the zip's path. Never uploads."""
    folder = Path(dest or os.environ.get("SPACEDIVE_REPORT_DIR") or Path.home() / "Downloads").expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    out = folder / f"Spacedive-report-{stamp}.zip"
    rows = steps()
    for row in rows:  # once more, in case an older line was written before a scrub rule existed
        for k, v in list(row.items()):
            if isinstance(v, str) and k != "t":
                row[k] = clean(v)
    info = (f"Spacedive {version()}\nmacOS {platform.mac_ver()[0] or platform.platform()}\n"
            f"Python {sys.version.split()[0]} ({platform.machine()})\nSaved {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Steps {len(rows)}\n\nThis file stayed on your Mac. Keys, card numbers, IBANs and e-mail addresses are "
            f"hidden. Look inside before you share it.\n")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("trail.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        z.writestr("version.txt", info)
    os.chmod(out, 0o600)
    return out


def report_and_show(reveal: bool = True) -> str:
    """The menu's Report a Problem: save the zip, show it in Finder, return the line for the notice."""
    from spacedive import lang

    try:
        out = report()
    except OSError as e:
        return lang.t("Bericht nicht gespeichert: {e}", "Couldn't save the report: {e}", e=e.strerror or e)
    if reveal and os.environ.get("SPACEDIVE_NO_REVEAL") != "1":
        try:
            import subprocess

            subprocess.Popen(["open", "-R", str(out)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    return lang.t("{name} in {folder} gespeichert. Nichts wurde gesendet.",
                  "Saved {name} in {folder}. Nothing was sent.", name=out.name, folder=out.parent.name)


def main(argv: list[str] | None = None) -> int:
    """spacedive report [--path]: save the zip and print where it is. --path prints the trail file only."""
    argv = list(argv or [])
    if "--path" in argv:
        print(path())
        return 0
    try:
        out = report()
    except OSError as e:
        print(f"Couldn't save the report: {e.strerror or e}", file=sys.stderr)
        return 1
    print(f"Saved {out}\nIt holds the last {KEEP} steps (keys and personal numbers hidden) and the version. "
          "Nothing was sent; attach it to an issue if you like.")
    return 0
