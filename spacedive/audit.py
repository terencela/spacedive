"""The audit log can show when it was changed: every entry is chained to the one before it.

runs/audit.jsonl gets one JSON object per decision (spacedive/broker). Each new entry carries

    "prev": the hash of the entry before it ("" for the first chained entry)
    "hash": sha256 over prev + the entry's canonical JSON (sorted keys, no spaces, without "prev" and "hash")

Editing, removing or reordering a line breaks the chain from there on. The last hash and the count are also kept
next to the log (audit.jsonl.head), so cutting lines off the end shows too. Lines written before the chain existed
have no hash: they are reported as "before the chain", never as changed.

    spacedive audit verify [PATH]     check the whole chain (exit 1 when it was changed)
    spacedive audit [-n 20] [PATH]    the last entries, one line each
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterator


def canonical(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k not in ("prev", "hash")}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(prev: str, entry: dict[str, Any]) -> str:
    return hashlib.sha256((prev + canonical(entry)).encode("utf-8")).hexdigest()


def head_path(path: Path) -> Path:
    return path.with_name(path.name + ".head")


def _last_hash(path: Path) -> str:
    """The hash of the last chained line ("" when there is none yet). Reads only the end of the file."""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            back = min(size, 65536)
            f.seek(size - back)
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(tail):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("hash"):
            return str(row["hash"])
    return ""


def _count_chained(path: Path) -> int:
    n = 0
    for _, row in _rows(path):
        if isinstance(row, dict) and row.get("hash"):
            n += 1
    return n


def append(path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Add one chained entry. One writer at a time (a lock next to the file). Returns the entry as written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(str(path.with_name(path.name + ".lock")), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        prev = _last_hash(path)
        row = {k: v for k, v in entry.items() if k not in ("prev", "hash")}
        row["prev"] = prev
        row["hash"] = digest(prev, row)
        # Only this user can read the log: it names apps, labels and what was typed (secrets already hidden).
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.fchmod(fd, 0o600)  # a file made before this rule is tightened too
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        head = head_path(path)
        try:
            count = int(json.loads(head.read_text()).get("count", 0)) + 1 if head.exists() else _count_chained(path)
        except (OSError, ValueError):
            count = _count_chained(path)
        tmp = head.with_name(head.name + ".tmp")
        tfd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(tfd, "w") as f:
            f.write(json.dumps({"hash": row["hash"], "count": count}))
        os.replace(tmp, head)
        return row
    finally:
        os.close(lock_fd)


def _rows(path: Path) -> Iterator[tuple[int, Any]]:
    try:
        f = Path(path).open(encoding="utf-8", errors="replace")
    except OSError:
        return
    with f:
        for i, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                yield i, json.loads(line)
            except ValueError:
                yield i, None


def entries(path: Path) -> list[dict[str, Any]]:
    """Every readable entry, oldest first (lines that are not JSON are skipped)."""
    return [row for _, row in _rows(path) if isinstance(row, dict)]


def check(path: Path) -> dict[str, Any]:
    """{"ok", "entries", "chained", "before_chain", "first_bad", "why"}. first_bad is a 1-based line number, 0 if ok."""
    path = Path(path)
    out: dict[str, Any] = {"ok": True, "entries": 0, "chained": 0, "before_chain": 0, "first_bad": 0, "why": ""}

    def bad(line: int, why: str) -> dict[str, Any]:
        out.update(ok=False, first_bad=line, why=why)
        return out

    prev: str | None = None  # None = the chain has not started yet
    last_line = 0
    for i, row in _rows(path):
        last_line = i
        out["entries"] += 1
        if not isinstance(row, dict):
            return bad(i, "this line is not a readable entry")
        if not row.get("hash"):
            if prev is None:
                out["before_chain"] += 1
                continue
            return bad(i, "this entry has no hash inside the chain")
        want_prev = prev or ""
        if str(row.get("prev", "")) != want_prev:
            return bad(i, "an entry before this one was changed, removed or moved")
        if digest(want_prev, row) != row["hash"]:
            return bad(i, "this entry was changed")
        prev = str(row["hash"])
        out["chained"] += 1
    head = head_path(path)
    if head.exists():
        try:
            h = json.loads(head.read_text())
        except (OSError, ValueError):
            h = {}
        if h.get("hash") and h.get("hash") != (prev or ""):
            return bad(last_line + 1, "entries were removed from the end")
        if h.get("count") and int(h["count"]) != out["chained"]:
            return bad(last_line + 1, "the number of entries does not match")
    return out


def verify(path: Path) -> tuple[bool, int]:
    """(ok, first_bad_line). first_bad_line is 0 when the chain is whole."""
    r = check(path)
    return r["ok"], r["first_bad"]


def default_path() -> Path:
    from spacedive import broker

    return broker.default_audit_path()


def _line(row: dict[str, Any]) -> str:
    import time

    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(row.get("at") or 0)))
    yes = "allowed" if row.get("approved") else "refused"
    app = f" in {row['app']}" if row.get("app") else ""
    return f"{when}  {yes:7}  {row.get('kind', '?')}: {str(row.get('label', ''))[:60]}{app}  ({row.get('by', '')})"


def main(argv: list[str] | None = None, out=None) -> int:  # noqa: ANN001
    out = out or sys.stdout
    args = list(argv or [])
    verb = "verify" if args[:1] == ["verify"] else "show"
    if args[:1] == ["verify"]:
        args = args[1:]
    n = 20
    if "-n" in args:
        i = args.index("-n")
        try:
            n = max(1, int(args[i + 1]))
        except (IndexError, ValueError):
            print("usage: spacedive audit [verify] [-n 20] [PATH]", file=out)
            return 1
        del args[i:i + 2]
    path = Path(args[0]).expanduser() if args else default_path()
    if not path.exists():
        print(f"No audit log yet ({path}).", file=out)
        return 0
    if verb == "show":
        for row in entries(path)[-n:]:
            print(_line(row), file=out)
        return 0
    r = check(path)
    before = f", {r['before_chain']} before the chain" if r["before_chain"] else ""
    if r["ok"]:
        print(f"Audit log intact: {r['chained']} chained entries{before}.", file=out)
        return 0
    print(f"Audit log was changed at line {r['first_bad']}: {r['why']}.", file=out)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
