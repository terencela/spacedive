"""One app log: ~/Library/Logs/Spacedive/spacedive.log (rotating, 1 MB x 3 old files).

Several processes write it (the app, the Settings helper, the CLI). Only the app rotates it (install_thread_hook(),
called once at app start, makes this process the one that rolls the file over); every other process appends without
ever rolling over and re-opens the file when the app has rotated it, so no two processes rename the same file.

Every line has the same shape, so `grep ERROR` finds every failure:

    2026-12-15 10:42:07.123 ERROR tts: elevenlabs timed out after 4.0 s, using the on-device voice (TimeoutError)
    2026-12-15 10:42:07.456 INFO  tts: first sound 0.21 s (kokoro, 2 sentences)

`error(area, message, exc)` writes one line (never a traceback over several lines) and hides API keys.
`spacedive log` shows the last 40 lines and keeps following (`-n 100`, `--no-follow`, `--path`).

SPACEDIVE_LOG_DIR moves the folder (tests point it at a temp folder). SPACEDIVE_LOG=off writes nothing.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys
import threading
import time
from pathlib import Path

NAME = "spacedive"
MAX_BYTES = 1_000_000
BACKUPS = 3
FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-5s %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"

_lock = threading.Lock()
_logger: logging.Logger | None = None
_path: Path | None = None

# Things that look like a key: provider prefixes, bearer tokens, long hex/base64 runs after key=.
_SECRET_PATTERNS = (
    re.compile(r"\b(sk-(?:or-|ant-|proj-)?[A-Za-z0-9_\-]{8,})"),
    re.compile(r"\b(xi-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"\b(sk_[A-Za-z0-9]{20,})"),  # ElevenLabs keys (sk_ + 48 hex), also when not in the environment
    re.compile(r"\b(AIza[0-9A-Za-z_\-]{20,})"),
    re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-]{8,})"),
    re.compile(r"(?i)((?:api[_-]?key|xi-api-key|token|secret|password)\s*[=:]\s*)([^\s,;&\"'()\[\]{}]{6,})"),
)
_KEY_ENV = re.compile(r"(_API_KEY|_KEY|_TOKEN|_SECRET)$")


def log_dir() -> Path:
    d = os.environ.get("SPACEDIVE_LOG_DIR") or os.environ.get("AUTODO_LOG_DIR")
    return Path(d).expanduser() if d else Path.home() / "Library" / "Logs" / "Spacedive"


def log_path() -> Path:
    return log_dir() / "spacedive.log"


def enabled() -> bool:
    return (os.environ.get("SPACEDIVE_LOG") or "").strip().lower() not in ("off", "0", "no", "false")


def redact(text: str) -> str:
    """Hide anything that looks like an API key, plus the exact values of *_KEY / *_TOKEN env variables, then
    everything spacedive/scrub.py hides (tokens, JWTs, card numbers, IBANs)."""
    out = str(text)
    for name, value in os.environ.items():
        if value and len(value) >= 8 and _KEY_ENV.search(name) and value in out:
            out = out.replace(value, "***")
    for pat in _SECRET_PATTERNS:
        if pat.groups == 2:
            out = pat.sub(lambda m: m.group(1) + "***", out)
        else:
            out = pat.sub("***", out)
    from spacedive import scrub

    return scrub.text(out)  # tokens, card numbers and IBANs too, with readable placeholders


def one_line(text: str, limit: int = 400) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


class _Private:
    """The log tells what was asked and done on this Mac, so only this user may read it (0600), from the first line
    and again after every rollover (a rolled file keeps the mode it was renamed with)."""

    def _open(self):  # noqa: ANN202
        stream = super()._open()  # type: ignore[misc]
        try:
            os.chmod(self.baseFilename, 0o600)  # type: ignore[attr-defined]
        except OSError:
            pass
        return stream


class _PrivateLog(_Private, logging.handlers.RotatingFileHandler):
    """The app's handler: the only one that rolls the file over."""


class _SharedLog(_Private, logging.handlers.WatchedFileHandler):
    """Every other process: appends, never rolls over, re-opens the file after the app rotated it."""


_rotates = False  # this process is the app: it rotates the log (own_rotation())


def own_rotation() -> None:
    """This process rotates the log from now on (the app; called by install_thread_hook)."""
    global _rotates, _path
    with _lock:
        if not _rotates:
            _rotates, _path = True, None  # the next logger() call opens the rotating handler


def logger() -> logging.Logger:
    """The rotating file logger. Re-opened when SPACEDIVE_LOG_DIR changes (tests)."""
    global _logger, _path
    path = log_path()
    with _lock:
        if _logger is not None and _path == path:
            return _logger
        lg = logging.getLogger(NAME)
        lg.setLevel(logging.INFO)
        lg.propagate = False
        for h in list(lg.handlers):
            lg.removeHandler(h)
            h.close()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if _rotates:
                h: logging.Handler = _PrivateLog(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
            else:
                h = _SharedLog(path, encoding="utf-8")
            h.setFormatter(logging.Formatter(FORMAT, DATEFMT))
            lg.addHandler(h)
        except OSError:
            lg.addHandler(logging.NullHandler())  # a read-only home must never stop the app
        _logger, _path = lg, path
        return lg


def line(area: str, message: str, exc: BaseException | None = None) -> str:
    """The single error-line format: `<area>: <message> (<ExceptionType>: <detail>)`, one line, keys hidden."""
    msg = f"{area}: {message}"
    if exc is not None:
        detail = one_line(str(exc), 200)
        msg += f" ({type(exc).__name__}: {detail})" if detail else f" ({type(exc).__name__})"
    return one_line(redact(msg))


def error(area: str, message: str, exc: BaseException | None = None) -> str:
    text = line(area, message, exc)
    if enabled():
        logger().error(text)
    try:  # the short trail behind Report a Problem (spacedive/trail.py)
        from spacedive import trail

        trail.record("error", text)
    except Exception:  # noqa: BLE001
        pass
    return text


def warn(area: str, message: str, exc: BaseException | None = None) -> str:
    text = line(area, message, exc)
    if enabled():
        logger().warning(text)
    return text


def info(area: str, message: str) -> str:
    text = line(area, message)
    if enabled():
        logger().info(text)
    return text


def install_thread_hook() -> None:
    """Called once at app start. Uncaught errors in background threads and on the main (AppKit) thread land in the
    log as one ERROR line, then go to the previous hook (they still print). This process also becomes the one that
    rotates the log. Calling it again changes nothing."""
    own_rotation()
    if not getattr(threading.excepthook, "_spacedive", False):
        prev_thread = threading.excepthook

        def thread_hook(args):  # noqa: ANN001
            try:
                error("thread " + (args.thread.name if args.thread else "?"), "uncaught error", args.exc_value)
            except Exception:  # noqa: BLE001 - logging must never hide the real error
                pass
            prev_thread(args)

        thread_hook._spacedive = True  # type: ignore[attr-defined]
        threading.excepthook = thread_hook
    if not getattr(sys.excepthook, "_spacedive", False):
        prev_main = sys.excepthook

        def main_hook(kind, value, tb):  # noqa: ANN001
            if not issubclass(kind, KeyboardInterrupt):
                try:
                    error("main thread", "uncaught error", value)
                except Exception:  # noqa: BLE001
                    pass
            prev_main(kind, value, tb)

        main_hook._spacedive = True  # type: ignore[attr-defined]
        sys.excepthook = main_hook


# ------------------------------------------------------------------ `spacedive log`


def tail_lines(path: Path, n: int) -> list[str]:
    if not path.exists():
        return []
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        size, block, data = f.tell(), 8192, b""
        while size > 0 and data.count(b"\n") <= n:
            step = min(block, size)
            size -= step
            f.seek(size)
            data = f.read(step) + data
    return data.decode("utf-8", "replace").splitlines()[-n:]


def follow(path: Path, out=None, poll: float = 0.25, stop=lambda: False) -> None:  # noqa: ANN001
    """Print new lines as they are written; survives rotation (the file is re-opened when it shrinks)."""
    out = out or sys.stdout
    pos = path.stat().st_size if path.exists() else 0
    while not stop():
        try:
            size = path.stat().st_size if path.exists() else 0
            if size < pos:
                pos = 0  # rotated
            if size > pos:
                with path.open("rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
                out.write(chunk.decode("utf-8", "replace"))
                out.flush()
            time.sleep(poll)
        except KeyboardInterrupt:
            return


def main(argv: list[str] | None = None, out=None) -> int:  # noqa: ANN001
    """spacedive log [-n 40] [--no-follow] [--path] [--errors]"""
    out = out or sys.stdout
    argv = list(argv or [])
    path = log_path()
    if "--path" in argv:
        print(path, file=out)
        return 0
    n = 40
    if "-n" in argv:
        i = argv.index("-n")
        try:
            n = max(1, int(argv[i + 1]))
        except (IndexError, ValueError):
            print("usage: spacedive log [-n 40] [--no-follow] [--errors] [--path]", file=out)
            return 1
    lines = tail_lines(path, n if "--errors" not in argv else 5000)
    if "--errors" in argv:
        lines = [x for x in lines if " ERROR " in x][-n:]
    if not lines and not path.exists():
        print(f"No log yet ({path}). It starts when Spacedive runs.", file=out)
        if "--no-follow" in argv or "-1" in argv:
            return 0
    for x in lines:
        print(x, file=out)
    out.flush()
    if "--no-follow" in argv or "-1" in argv or "--errors" in argv:
        return 0
    print(f"(following {path}; Ctrl-C stops)", file=out)
    follow(path, out)
    return 0
