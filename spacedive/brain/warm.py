"""Warm the model connections the moment listening starts, so the first decision does not wait for a handshake.

A spoken command takes a few seconds to say. The first model request after it goes to a host whose kept-alive
connection has usually closed by then (httpx drops an idle one after 5 s), so it pays for DNS, TCP and TLS first:
100–400 ms on a good line, more on a slow one, on the path to the first action. When the talk key goes down
(`listen_started`), a background thread sends one empty HEAD request to each host the command may use, on the very
client that will send the real request, so that client's pool holds an open connection when the words are in. Those
clients keep an idle connection for `KEEP_S` (30 s) instead of 5.

Nothing about the screen, the words or a key is sent (the request has no body; a client's own default headers are
its business, and that host gets them with the next request anyway). Skipped when no model is set up, for the
zero-key provider (it answers on this Mac), for hosts warmed in the last `AGAIN_S` seconds, and for hosts the
organisation does not allow. In local mode the local server is touched the same way. `SPACEDIVE_WARM=off` turns it
off. A failure changes nothing: the real request reports it as before.
"""
from __future__ import annotations

import os
import threading
import time
import weakref
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

KEEP_S = 30.0  # idle connections kept this long by the model clients (httpx's own default: 5 s)
AGAIN_S = 15.0  # a host warmed this recently is left alone
TIMEOUT_S = 3.0
_LOCK = threading.Lock()
_WARMED: dict[str, float] = {}  # origin -> time.monotonic of the last warm-up
_CLIENTS: "list[tuple[weakref.ref, Callable[[], str]]]" = []  # clients that registered themselves, with their URL


def limits() -> httpx.Limits:
    """Pool limits for a model client: idle connections kept long enough to outlast a spoken sentence."""
    return httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=KEEP_S)


def enabled() -> bool:
    return (os.environ.get("SPACEDIVE_WARM") or "on").strip().lower() not in ("0", "off", "no", "false")


def register(client: httpx.Client, url: str | Callable[[], str]) -> None:
    """A client whose next request goes to `url` (or to what `url()` returns then)."""
    get = url if callable(url) else (lambda u=url: u)
    with _LOCK:
        _CLIENTS[:] = [(r, g) for r, g in _CLIENTS if r() is not None and r() is not client]
        _CLIENTS.append((weakref.ref(client), get))


def origin(url: str) -> str:
    u = urlsplit(url or "")
    return f"{u.scheme}://{u.netloc}" if u.scheme in ("http", "https") and u.netloc else ""


def targets() -> list[tuple[httpx.Client, str]]:
    """(client, origin) pairs for the hosts the next command may use. Empty when there is nothing worth warming."""
    from spacedive import config, local
    from spacedive.brain import llm, policy, providers

    try:
        if providers.no_model():
            return []
    except Exception:  # noqa: BLE001
        return []
    pairs: list[tuple[httpx.Client, str]] = []
    if local.enabled():
        try:
            pairs.append((llm.shared_client(), origin(local.chat_base())))
        except Exception:  # noqa: BLE001  (a local URL the guard refuses: nothing to warm)
            return []
    else:
        pairs.append((policy.CLIENT, origin(config.TYPESAFE_URL)))  # the desktop loop's decisions
        pairs.append((llm.shared_client(), origin(llm.base())))  # the fast text model
    with _LOCK:
        registered = [(r(), g) for r, g in _CLIENTS]
    for client, get in registered:
        if client is not None:
            try:
                pairs.append((client, origin(get())))
            except Exception:  # noqa: BLE001
                pass
    out, seen = [], set()
    for client, o in pairs:
        if not o or providers.SENTINEL_HOST in o or (id(client), o) in seen:
            continue
        seen.add((id(client), o))
        out.append((client, o))
    return out


def warm_now(pairs: list[tuple[Any, str]], *, clock: Callable[[], float] = time.monotonic) -> list[str]:
    """One HEAD per origin not warmed in the last AGAIN_S seconds. Returns the origins touched."""
    done = []
    for client, o in pairs:
        now = clock()
        with _LOCK:
            if now - _WARMED.get(o, -1e9) < AGAIN_S:
                continue
            _WARMED[o] = now
        try:
            client.head(o + "/", timeout=TIMEOUT_S)
        except Exception:  # noqa: BLE001  (the real request will say what is wrong)
            pass
        done.append(o)
    return done


def listen_started(*, background: bool = True) -> threading.Thread | list[str] | None:
    """The talk key went down: warm the model connections while the person speaks. Never blocks the caller."""
    if not enabled():
        return None
    try:
        pairs = targets()
    except Exception:  # noqa: BLE001
        return None
    if not pairs:
        return None
    if not background:
        return warm_now(pairs)
    t = threading.Thread(target=warm_now, args=(pairs,), daemon=True, name="spacedive-warm")
    t.start()
    return t


def reset() -> None:
    with _LOCK:
        _WARMED.clear()
