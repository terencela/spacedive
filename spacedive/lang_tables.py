"""Built-in translation tables for fixed texts (spacedive/lang_data/<code>.json).

    uv run python -m spacedive.lang_tables --check         # which English texts a table is missing
    uv run python -m spacedive.lang_tables --draft fr it es pt  # translate the missing ones with a cheap model (needs a key)

The English texts are found in the code: the English half of every t("…", "…") call and the first argument of every
tr("…") call with a literal string, plus EXTRA (texts passed to tr() through a variable). Drafts keep the
{placeholders}; review them before committing (a native speaker, or at least a second model).
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "spacedive" / "lang_data"

# Texts that reach lang.tr() through a variable, so the scan below cannot see them.
EXTRA = [
    # broker: approval verbs and dialog buttons
    "Click", "Type", "Fill in", "Press", "Open app", "Run", "Restart", "In the browser", "Command", "Do",
    "Not now", "Always allow", "Allow once",
    # Apple Notes / Reminders / Calendar route
    'Create note "{title}"', "Search notes", 'Create reminder "{title}"', "Read reminders",
    'Add event "{title}" on {start}', "Read events",
    'Done: note "{title}" created.', 'Done: reminder "{title}" created.', 'Done: event "{title}" added for {start}.',
    # routine days
    "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun",
]


def english_texts(root: Path = ROOT / "spacedive") -> list[str]:
    found: list[str] = []
    for p in sorted(root.rglob("*.py")):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            fn = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
            args = n.args
            if fn == "t" and len(args) >= 2 and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in args[:2]):
                found.append(args[1].value)
            elif fn == "tr" and args and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
                found.append(args[0].value)
    return list(dict.fromkeys(found + EXTRA))


def load(code: str) -> dict[str, str]:
    p = DATA / f"{code}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save(code: str, table: dict[str, str]) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    order = english_texts()
    keys = [k for k in order if k in table] + sorted(k for k in table if k not in order)
    (DATA / f"{code}.json").write_text(json.dumps({k: table[k] for k in keys}, ensure_ascii=False, indent=1) + "\n",
                                        encoding="utf-8")


def missing(code: str) -> list[str]:
    have = load(code)
    return [s for s in english_texts() if s not in have]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--draft", nargs="*", default=None, metavar="CODE")
    a = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    codes = a.draft if a.draft else ["fr", "it", "es", "pt"]
    if a.draft is not None:
        from spacedive import (
            config,  # noqa: F401  (reads .env: the key)
            lang,
        )

        for code in codes:
            todo = missing(code)
            table = load(code)
            for i in range(0, len(todo), 40):
                got = lang.translate(todo[i:i + 40], code)
                table.update(got)
                print(f"{code}: {len(got)}/{len(todo[i:i + 40])} translated")
            save(code, table)
    bad = 0
    for code in codes:
        m = missing(code)
        print(f"{code}: {len(english_texts()) - len(m)}/{len(english_texts())} texts" + (f"; missing: {m}" if m else ""))
        bad += len(m)
    return 1 if (a.check and bad) else 0


if __name__ == "__main__":
    raise SystemExit(main())
