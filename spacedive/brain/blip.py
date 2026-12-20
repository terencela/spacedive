"""A model call that failed for a passing reason (a "blip"): the server was busy or broke for a moment, or the
answer took too long. The desktop task asks the model again a bounded number of times instead of ending the whole
task on one bad answer (spacedive/act/agent.py `_choose`). Only the model call is repeated; it happens before the step
runs, so no click, key or typing is ever done twice.

Blips: HTTP 408, 425, 429, 500, 502, 503, 504, 520-524, 529; a timeout; a refused or dropped connection.
Not blips: a wrong key (401/403), a bad request (400/404/422), a spent budget, local mode refusing, an answer that
could not be read (that has its own retry), and a 429 that asks to wait longer than http_retry.MAX_WAIT_S (the
person hears when to try again instead of a long silent stall).
"""
from __future__ import annotations

import re

import httpx

BLIP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529})
RETRIES = 2              # model calls asked again after a blip, per decision
WAIT_S = (1.0, 2.0)      # backoff before each retry
TIMEOUT_RETRIES = 1      # a timeout already cost the full wait: one more try only
_TEXT = re.compile(r"\bHTTP\s*(?:408|425|429|5\d\d)\b|timed?\s*out|timeout|connection failed|connection (?:reset|refused)|"
                   r"temporarily unavailable|overloaded|server error|bad gateway|service unavailable", re.I)
_TIMEOUT = re.compile(r"timed?\s*out|timeout", re.I)


class ModelConnectionError(RuntimeError):
    """The model service could not be reached or did not answer in time. Nothing was executed."""

    def __init__(self, message: str, *, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout


def _chain(e: BaseException | None):
    seen = 0
    while e is not None and seen < 8:
        yield e
        e = e.__cause__ or e.__context__
        seen += 1


def _status(e: BaseException) -> int | None:
    resp = getattr(e, "response", None)
    code = getattr(resp, "status_code", None)
    return code if isinstance(code, int) else None


def kind(e: BaseException) -> str:
    """"timeout", "blip" or "" (not a passing failure: do not ask again)."""
    from spacedive.brain import http_retry

    for x in _chain(e):
        if isinstance(x, httpx.TimeoutException) or (isinstance(x, ModelConnectionError) and x.timeout):
            return "timeout"
        code = _status(x)
        if code is not None:
            if code not in BLIP_STATUS:
                return ""
            wait = http_retry.retry_after(getattr(x, "response", None))
            return "" if wait is not None and wait > http_retry.MAX_WAIT_S else "blip"
        if isinstance(x, (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError,
                          ModelConnectionError)):
            return "blip"
    text = str(e)
    if isinstance(e, (RuntimeError, OSError)) and _TEXT.search(text):
        return "timeout" if _TIMEOUT.search(text) else "blip"
    return ""
