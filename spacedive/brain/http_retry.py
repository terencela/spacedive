"""One retry rule for every model request: try again on a refused connection or a passing server hiccup.

Retried: a connection refused/reset before the request went out, and HTTP 429/500/502/503/504/529. The wait is what the
server asks for in Retry-After (seconds or an HTTP date) when it is at most MAX_WAIT_S, else 0.5 s, 1 s, ...
A Retry-After longer than MAX_WAIT_S is not waited out: the answer goes back at once, so the user hears
"try again in N s" (spacedive/apikey.explain) instead of a silent stall. A timeout is never retried (three of them would
stall a command for over a minute). A stopped task is not retried.
"""
from __future__ import annotations

import time
from email.utils import parsedate_to_datetime
from typing import Callable

import httpx

RETRY_STATUS = frozenset({429, 500, 502, 503, 504, 529})
MAX_WAIT_S = 4.0


def retry_after(response: httpx.Response | None, now: float | None = None) -> float | None:
    """Seconds the server asks us to wait (Retry-After: seconds or an HTTP date), or None."""
    if response is None:
        return None
    raw = (response.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw).timestamp()
    except (TypeError, ValueError, IndexError):
        return None
    return max(0.0, when - (time.time() if now is None else now))


def _stopped() -> bool:
    try:
        from spacedive import control

        return control.cancelled()
    except Exception:  # noqa: BLE001
        return False


def send(fn: Callable[[], httpx.Response], attempts: int = 3, *, sleep: Callable[[float], None] | None = None) -> httpx.Response:
    """Call fn() (one HTTP request) up to `attempts` times. Returns the last response; raises the last ConnectError."""
    pause = sleep or (lambda s: time.sleep(s))
    for n in range(attempts):
        last = n == attempts - 1
        try:
            response = fn()
        except httpx.ConnectError:
            if last or _stopped():
                raise
            pause(0.5 * 2**n)
            continue
        if response.status_code not in RETRY_STATUS or last:
            return response
        asked = retry_after(response)
        if asked is not None and asked > MAX_WAIT_S:
            return response  # too long to wait inside a spoken command: say when to try again instead
        if _stopped():
            return response
        pause(asked if asked is not None else 0.5 * 2**n)
    raise RuntimeError("unreachable")  # pragma: no cover
