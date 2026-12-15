"""`spacedive ask "…"`, `spacedive apps [--json]`, `spacedive settings …` and more."""
from __future__ import annotations

import sys

from spacedive.lang import t


def main(argv: list[str]) -> int:
    cmd, rest = argv[0], argv[1:]
    if cmd == "ask":
        from spacedive.modes import explain

        print(explain.handle(" ".join(rest)) if rest else "usage: autodo ask \"What does this button do?\"")
        return 0
    if cmd == "settings":
        from spacedive import settings

        return settings.main(rest)
    if cmd == "audit":  # spacedive audit [verify] [-n 20] [PATH]: the approval log, chained by hash
        from spacedive import audit

        return audit.main(rest)
    if cmd == "apps":
        from spacedive import coverage

        return coverage.main(rest)
    print(__doc__)
    return 1





if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
