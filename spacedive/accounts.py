"""What can already think for Spacedive on this Mac, so the onboarding's model page starts with it.

    python -m spacedive.accounts --json   → {"routes": [{"id", "title", "detail", "ready", "fix"}, …], "pick": "chatgpt"}

The model page (apps/mac/buddy/Onboarding.swift) lists its choices in the order of `routes` and preselects `pick`.
A route that works right now comes first, in this order:

1. the ChatGPT plan, when the Codex CLI on this Mac is signed in to ChatGPT (no key to paste at all);
2. an OpenRouter or Gemini key that is already in the Keychain (read by its last four characters only);
3. Spacedive's local model, when Ollama already has it on disk.

Then the routes that still need a step, each with the one sentence that says what to do (`fix`).

How each one is found, without a prompt and without opening anyone's credentials:
- Codex: its own `codex login status` (and `codex features list`, which says whether its shell can be switched off),
  through spacedive/brain/providers.codex_status, run here with a hard deadline in a process group of its own, so a CLI
  that hangs (or leaves a child behind) is stopped whole. What it prints is matched for a sign-in state and dropped.
- Keys: spacedive/settings.key_ending, the same last four the Settings window shows.
- Ollama: the model names in its manifest folder (spacedive/local.ollama_models_on_disk). No server is called.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DEADLINE_S = 6.0  # one status command; a signed-in Codex answers in well under a second
OUTPUT_CAP = 32 * 1024  # bytes of a status command that are read at all

# Choices on the model page that can stand first. The Demo choice is never a "ready" account: it is always offered
# last by the page itself.
READY_ORDER = ("chatgpt", "openrouter", "gemini", "local")
TODO_ORDER = ("openrouter", "chatgpt", "local")


@dataclass(frozen=True)
class Route:
    id: str
    title: str
    detail: str
    ready: bool
    fix: str = ""


def bounded_run(argv: list[str], *, timeout: float = DEADLINE_S, input: str | None = None,
                cwd: str | None = None) -> subprocess.CompletedProcess | None:
    """providers' runner with a hard stop: own process group (killed whole on time-out), the trimmed environment
    Codex gets anyway (no API keys), home as the working folder, and at most OUTPUT_CAP bytes of output."""
    from spacedive.brain import providers

    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=providers.child_env(argv[0]),
                             cwd=cwd or str(Path.home()), start_new_session=True)
    except OSError:
        return None
    try:
        out, err = p.communicate(input.encode() if input is not None else None, timeout=min(timeout, DEADLINE_S))
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        try:
            p.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        return None
    text = lambda b: (b or b"")[:OUTPUT_CAP].decode("utf-8", "replace")  # noqa: E731
    return subprocess.CompletedProcess(argv, p.returncode, text(out), text(err))


def chatgpt_route(status: dict[str, Any] | None = None) -> Route:
    """The ChatGPT plan through Codex. `status`: a providers.codex_status() answer (tests pass one)."""
    from spacedive.brain import providers

    st = status if status is not None else providers.codex_status(run=bounded_run, fresh=True)
    state = st.get("login") if st.get("login") in providers.SIGN_IN_WORDS else ""
    if state == providers.SIGNED_IN and not st.get("ok"):  # signed in, but its shell can't be switched off
        state = "no-shell-off"
    said, todo = providers.SIGN_IN_WORDS[state] if state else (st.get("why") or "", st.get("fix") or "")
    if st.get("ok"):
        return Route("chatgpt", "ChatGPT via Codex", f"{said}, no key needed", True)
    return Route("chatgpt", "ChatGPT via Codex", said or "Codex wasn't checked", False, st.get("fix") or todo)


def key_routes(endings: dict[str, str]) -> list[Route]:
    """OpenRouter and Gemini by the last four characters of a key already saved (empty = none)."""
    out = []
    for kid, name in (("openrouter", "OpenRouter key"), ("gemini", "Gemini key")):
        end = (endings.get(kid) or "").strip()
        if end:
            out.append(Route(kid, name, f"Saved in your Keychain, ends in {end}", True))
        elif kid == "openrouter":
            out.append(Route(kid, name, "Any model, pay per use", False, "Paste a key from openrouter.ai/keys"))
    return out


def local_route(on_disk: list[str] | None = None, model: str | None = None) -> Route:
    from spacedive import local

    try:
        want = model or local.text_model()
    except Exception:  # noqa: BLE001  (a cloud model set by hand is not a local one)
        want = local.DEFAULT_MODEL
    have = local.ollama_models_on_disk() if on_disk is None else on_disk
    if local.has_model(want, have):
        return Route("local", "Local", f"{want} is already on this Mac", True)
    return Route("local", "Local", "Every model runs on this Mac", False, f"Install Ollama, then: ollama pull {want}")


def ordered(routes: list[Route]) -> list[Route]:
    """Working routes first (READY_ORDER), then the rest (TODO_ORDER); anything else keeps its place at the end."""
    def rank(r: Route) -> tuple[int, int]:
        if r.ready:
            return 0, READY_ORDER.index(r.id) if r.id in READY_ORDER else len(READY_ORDER)
        return 1, TODO_ORDER.index(r.id) if r.id in TODO_ORDER else len(TODO_ORDER)

    return sorted(routes, key=rank)


def pick(routes: list[Route], provider: str = "auto") -> str:
    """The choice to preselect: what Settings already names when it works, else the first route that works, else
    the OpenRouter key (the page's old default)."""
    ready = [r.id for r in routes if r.ready]
    if provider in ready:
        return provider
    return ready[0] if ready else "openrouter"


def survey(*, codex: dict[str, Any] | None = None, endings: dict[str, str] | None = None,
           on_disk: list[str] | None = None) -> list[Route]:
    """Every route, ordered. All inputs can be given (tests); missing ones are read from this Mac."""
    if endings is None:
        from spacedive import settings

        endings = {k: settings.key_ending(k) for k in ("openrouter", "gemini")}
    return ordered([chatgpt_route(codex), *key_routes(endings), local_route(on_disk)])


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    routes = survey()
    try:
        from spacedive import settings

        provider = settings.current().get("provider", "auto")
    except Exception:  # noqa: BLE001
        provider = "auto"
    choice = pick(routes, provider)
    if "--json" in argv:
        print(json.dumps({"routes": [asdict(r) for r in routes], "pick": choice}, ensure_ascii=False))
        return 0
    for r in routes:
        mark = "ready" if r.ready else "to do"
        print(f"{r.title}: {r.detail} ({mark})" + (f". {r.fix}" if r.fix else ""))
    print(f"Preselected: {choice}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
