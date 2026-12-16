"""The on-device speech model (whisper.cpp's ggml file at config.WHISPER_MODEL), fetched while onboarding runs.

    python -m spacedive.speech_model status            → one JSON line: {"state", "name", "done", "total"}
    python -m spacedive.speech_model install [--lines] → fetches it; --lines: a JSON line per progress step, then the
                                                   final status with "final": true

States: ready (on disk, size and SHA-256 match) · partial (a download stopped part way; the next install goes on from
there) · missing · downloading · busy (another install is fetching it right now) · failed (damaged: the part is
dropped and the next install starts over) · unknown (a model file we hold no checksum for: left alone) · off.

Why it is safe to start on its own during onboarding: it only writes one file in Spacedive's data folder, never asks
for anything, never blocks a page (the window shows the progress and moves on), stops cleanly when the window closes,
and keeps what it fetched. Sizes and SHA-256 are Hugging Face's own LFS records for ggerganov/whisper.cpp (checked
against a copy downloaded earlier: same hash). SPACEDIVE_SPEECH_MODEL=off turns the background fetch off.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

import httpx

SOURCE = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"
# name: (bytes, sha256), from huggingface.co/api/models/ggerganov/whisper.cpp/tree/main (lfs.oid), 16 Dec 2026
KNOWN: dict[str, tuple[int, str]] = {
    "ggml-base.en.bin": (147_964_211, "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002"),
    "ggml-base.bin": (147_951_465, "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"),
    "ggml-small-q5_1.bin": (190_085_487, "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb"),
}
STEP = 1 << 20  # bytes per read
EVERY_S = 0.4  # at most this often a progress line


DEFAULT = "ggml-small-q5_1.bin"  # multilingual: German, French, Italian … commands work, not only English
ENGLISH_ONLY = "ggml-base.en.bin"  # the old default; a copy fetched earlier is still used until the new one is there


def target() -> Path:
    """The model to fetch and run: WHISPER_MODEL when set, else the multilingual default in Spacedive's models
    folder."""
    from spacedive import config

    path = Path(config.WHISPER_MODEL)
    if os.environ.get("WHISPER_MODEL") or path.name != ENGLISH_ONLY:
        return path
    return path.with_name(DEFAULT)


def _complete(path: Path) -> bool:
    """On disk at its full size (no hashing: cheap enough to ask on every hold)."""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    known = KNOWN.get(path.name)
    return size > 0 and (known is None or size == known[0])


def usable() -> Path | None:
    """The model file the local speech server can load now: the chosen one when it is all there, else an
    English-only one fetched earlier. None: nothing on disk yet."""
    t = target()
    if _complete(t):
        return t
    old = t.with_name(ENGLISH_ONLY)
    return old if _complete(old) else None


def enabled() -> bool:
    return (os.environ.get("SPACEDIVE_SPEECH_MODEL") or "on").strip().lower() not in ("0", "off", "no", "false")


def _part(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _stamp(path: Path) -> Path:
    """Remembers the size and time of a file already checked, so `status` does not hash 148 MB each time."""
    return path.with_name(path.name + ".checked")


def _hash_file(path: Path, h: Any = None) -> Any:
    h = h or hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(STEP), b""):
            h.update(block)
    return h


def _checked(path: Path, sha: str) -> bool:
    st = path.stat()
    mark = f"{st.st_size}:{int(st.st_mtime)}:{sha}"
    try:
        if _stamp(path).read_text() == mark:
            return True
    except OSError:
        pass
    if _hash_file(path).hexdigest() != sha:
        return False
    try:
        _stamp(path).write_text(mark)
    except OSError:
        pass
    return True


def status(path: Path | None = None) -> dict[str, Any]:
    path = path or target()
    known = KNOWN.get(path.name)
    out: dict[str, Any] = {"name": path.name, "done": 0, "total": known[0] if known else 0}
    if not enabled():
        return {**out, "state": "off"}
    if known is None:
        return {**out, "state": "ready" if path.exists() else "unknown"}
    if path.exists() and path.stat().st_size == known[0] and _checked(path, known[1]):
        return {**out, "state": "ready", "done": known[0]}
    part = _part(path)
    if part.exists() and 0 < part.stat().st_size < known[0]:
        return {**out, "state": "partial", "done": part.stat().st_size}
    return {**out, "state": "missing"}


class _Lock:
    """One fetch at a time per file: O_EXCL on a lock file; one left by a process that is gone is taken over."""

    def __init__(self, path: Path) -> None:
        self.file = path.with_name(path.name + ".lock")
        self.held = False

    def __enter__(self) -> "_Lock":
        for _ in range(2):
            try:
                fd = os.open(self.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if self._owner_alive():
                    return self
                self.file.unlink(missing_ok=True)
                continue
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            self.held = True
            return self
        return self

    def _owner_alive(self) -> bool:
        try:
            pid = int(self.file.read_text().strip() or 0)
            os.kill(pid, 0)
            return pid != os.getpid()
        except (OSError, ValueError):
            return False

    def __exit__(self, *exc: object) -> None:
        if self.held:
            self.file.unlink(missing_ok=True)


def install(path: Path | None = None, client: httpx.Client | None = None,
            progress: Callable[[dict[str, Any]], None] | None = None,
            stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Fetch the model into `path` (default config.WHISPER_MODEL), going on from a part left by an earlier run.
    Returns the final status. Idempotent: a model already there is only checked; a second install while one runs
    answers "busy" and writes nothing. `stop()` true: ends at the next read and keeps the part ("partial")."""
    path = path or target()
    now = status(path)
    if now["state"] in ("ready", "off", "unknown"):
        return now
    size, sha = KNOWN[path.name]
    path.parent.mkdir(parents=True, exist_ok=True)
    with _Lock(path) as lock:
        if not lock.held:
            return {**now, "state": "busy"}
        part = _part(path)
        have = part.stat().st_size if part.exists() else 0
        if have >= size:  # a part that is already too long cannot be trusted
            part.unlink(missing_ok=True)
            have = 0
        h = _hash_file(part) if have else hashlib.sha256()
        own = client is None
        client = client or httpx.Client(timeout=httpx.Timeout(20.0, read=60.0), follow_redirects=True)
        shown = 0.0

        def tell(state: str, done: int) -> dict[str, Any]:
            line = {"state": state, "name": path.name, "done": done, "total": size}
            if progress is not None and state == "downloading":
                progress(line)
            return line

        try:
            headers = {"Range": f"bytes={have}-"} if have else {}
            with client.stream("GET", SOURCE + path.name, headers=headers) as r:
                if have and r.status_code == 200:  # the server sent the whole file: start over
                    have, h = 0, hashlib.sha256()
                elif r.status_code not in (200, 206):
                    return tell("partial" if have else "missing", have) | {"error": f"HTTP {r.status_code}"}
                with part.open("ab" if have else "wb") as f:
                    done = have
                    tell("downloading", done)
                    for block in r.iter_bytes(STEP):
                        if stop is not None and stop():
                            return tell("partial", done)
                        f.write(block)
                        h.update(block)
                        done += len(block)
                        if time.monotonic() - shown >= EVERY_S:
                            shown = time.monotonic()
                            tell("downloading", done)
        except httpx.HTTPError as e:
            kept = part.stat().st_size if part.exists() else 0
            return tell("partial" if kept else "missing", kept) | {"error": type(e).__name__}
        finally:
            if own:
                client.close()
        if done != size or h.hexdigest() != sha:
            part.unlink(missing_ok=True)
            return tell("failed", 0) | {"error": "the file did not match its checksum"}
        part.replace(path)
        _checked(path, sha)
        return tell("ready", size)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        print(json.dumps(status()))
        return 0
    if cmd == "install":
        lines = "--lines" in argv
        emit = (lambda line: print(json.dumps(line), flush=True)) if lines else None  # noqa: E731
        final = install(progress=emit)
        print(json.dumps({**final, "final": True}), flush=True)
        return 0 if final["state"] in ("ready", "off", "unknown", "busy") else 1
    print("usage: python -m spacedive.speech_model status | install [--lines]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
