"""Onboarding round: accounts already on this Mac first, resume where the window was left, the speech model fetched
in the background (spacedive/accounts.py, spacedive/setup.py progress, spacedive/speech_model.py, Onboarding.swift, SpeechFetch.swift).

No network, no real Codex, no real data folder: fake transports, fake CLIs in tmp_path, temp data folders."""
from __future__ import annotations

import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from spacedive import accounts, setup, speech_model
from spacedive.accounts import Route
from spacedive.brain import providers

ROOT = Path(__file__).resolve().parents[1]
WORDS = providers.SIGN_IN_WORDS


# ------------------------------------------------------------------ a. accounts already signed in come first


def ids(routes):
    return [r.id for r in routes]


def test_chatgpt_plan_comes_first_and_is_picked():
    routes = accounts.survey(codex={"ok": True, "login": "plan"}, endings={}, on_disk=[])
    assert ids(routes) == ["chatgpt", "openrouter", "local"]
    assert routes[0] == Route("chatgpt", "ChatGPT via Codex", "Signed in to ChatGPT, no key needed", True)
    assert accounts.pick(routes) == "chatgpt"


def test_every_ready_route_before_every_to_do_route():
    routes = accounts.survey(codex={"ok": True, "login": "plan"}, endings={"openrouter": "ab12", "gemini": "cd34"},
                             on_disk=["gemma4:latest"])
    assert ids(routes) == ["chatgpt", "openrouter", "gemini", "local"] and all(r.ready for r in routes)
    assert routes[1].detail == "Saved in your Keychain, ends in ab12"
    assert routes[3].detail == "gemma4 is already on this Mac"


def test_a_saved_key_goes_ahead_of_a_codex_that_is_signed_out():
    routes = accounts.survey(codex={"ok": False, "login": "out", "fix": WORDS["out"][1]}, endings={"openrouter": "ab12"},
                             on_disk=["gemma4:latest"])
    assert ids(routes) == ["openrouter", "local", "chatgpt"]
    chat = routes[-1]
    assert not chat.ready and (chat.detail, chat.fix) == WORDS["out"]
    assert accounts.pick(routes) == "openrouter"
    assert accounts.pick(routes, "local") == "local"          # what Settings names wins when it works
    assert accounts.pick(routes, "chatgpt") == "openrouter"   # … and not when it doesn't


def test_nothing_ready_keeps_the_page_order_and_says_what_to_do():
    routes = accounts.survey(codex={"ok": False, "login": "absent"}, endings={}, on_disk=[])
    assert ids(routes) == ["openrouter", "chatgpt", "local"] and not any(r.ready for r in routes)
    assert routes[0].fix == "Paste a key from openrouter.ai/keys"
    assert (routes[1].detail, routes[1].fix) == WORDS["absent"]
    assert routes[2].fix == "Install Ollama, then: ollama pull gemma4"
    assert accounts.pick(routes) == "openrouter"
    assert "gemini" not in ids(routes)                        # no Gemini row without a saved key


@pytest.mark.parametrize("state", sorted(set(WORDS) - {"plan"}))
def test_chatgpt_row_words_come_from_sign_in_words(state):
    r = accounts.chatgpt_route({"ok": False, "login": state})
    assert (r.detail, r.fix) == WORDS[state] and not r.ready


def test_signed_in_but_shell_cannot_be_switched_off_is_not_called_signed_in():
    r = accounts.chatgpt_route({"ok": False, "login": "plan", "fix": "Update Codex"})
    assert not r.ready and r.detail == WORDS["no-shell-off"][0] and r.fix == "Update Codex"


def test_a_managed_mac_line_is_kept_as_is():
    r = accounts.chatgpt_route({"ok": False, "login": "missing", "why": "Your company turned this off"})
    assert r.detail == "Your company turned this off" and not r.ready


def test_local_route_reads_the_named_model():
    assert accounts.local_route(["qwen3:8b"], "qwen3:8b").ready
    assert not accounts.local_route(["qwen3:8b"], "qwen3").ready
    assert accounts.local_route(["qwen3:latest"], "qwen3").detail == "qwen3 is already on this Mac"


def fake_codex(tmp_path: Path, body: str) -> Path:
    exe = tmp_path / "bin" / "codex"
    exe.parent.mkdir(mode=0o755)
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(0o755)
    return exe


def test_real_status_check_through_the_bounded_runner(tmp_path, monkeypatch):
    exe = fake_codex(tmp_path, 'case "$1 $2" in\n'
                               '  "login status") echo "Logged in using ChatGPT" ;;\n'
                               '  "features list") echo "shell_tool stable true" ;;\n'
                               'esac\n')
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(exe))
    try:
        r = accounts.chatgpt_route()
    finally:
        providers._status_cache.clear()
    assert r.ready and r.detail == "Signed in to ChatGPT, no key needed"


def test_a_hanging_cli_is_stopped_whole(tmp_path):
    marker = tmp_path / "child.pid"
    exe = fake_codex(tmp_path, f'sleep 30 &\necho $! > "{marker}"\nwait\n')
    t0 = time.monotonic()
    assert accounts.bounded_run([str(exe), "login", "status"], timeout=0.5) is None
    assert time.monotonic() - t0 < 4
    child = int(marker.read_text())
    for _ in range(40):  # the group got SIGKILL; give the kernel a moment to reap it
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True).stdout.strip()
        assert out in ("", "Z"), f"child still running: {out}"


def test_bounded_run_caps_output_and_handles_a_missing_binary(tmp_path):
    exe = fake_codex(tmp_path, f"head -c {accounts.OUTPUT_CAP * 3} /dev/zero | tr '\\0' x\n")
    r = accounts.bounded_run([str(exe)])
    assert r is not None and r.returncode == 0 and len(r.stdout) == accounts.OUTPUT_CAP
    assert accounts.bounded_run([str(tmp_path / "nope")]) is None


def test_bounded_run_passes_no_api_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-not-real-0000")
    exe = fake_codex(tmp_path, "env\n")
    r = accounts.bounded_run([str(exe)])
    assert r is not None and "OPENROUTER_API_KEY" not in r.stdout and "sk-or-test" not in r.stdout


def test_cli_json_has_routes_and_pick_and_no_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "ollama"))
    lib = tmp_path / "ollama" / "manifests" / "registry.ollama.ai" / "library" / "gemma4"
    lib.mkdir(parents=True)
    (lib / "latest").write_text("{}")
    assert accounts.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["pick"] == "local" and out["routes"][0]["id"] == "local"
    assert {r["id"] for r in out["routes"]} >= {"chatgpt", "openrouter", "local"}
    assert set(out["routes"][0]) == {"id", "title", "detail", "ready", "fix"}


# ------------------------------------------------------------------ b. the window opens where it was left


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    return d


def perms(data: Path, **p):
    f = data / "runtime" / "permissions.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"perms": p}))


def test_progress_keeps_the_furthest_page(data):
    assert setup.save_progress("model", data) == "model"
    assert setup.save_progress("permissions", data) == "model"   # Back never loses the place
    assert setup.save_progress("talk", data) == "talk"
    assert setup.save_progress("nonsense", data) == ""
    assert setup.load_state(data)[setup.PROGRESS_KEY] == "talk"


@pytest.mark.parametrize("reached, off, page", [
    ("", [], ""),
    ("welcome", [], ""),
    ("permissions", ["accessibility"], "permissions"),
    ("permissions", [], "model"),       # every switch is on by now: nothing left on that page
    ("model", ["accessibility"], "model"),
    ("privacy", [], "privacy"),
    ("done", [], "done"),
    ("garbage", [], ""),
])
def test_resume_step(reached, off, page):
    assert setup.resume_step(reached, off) == page


def test_resume_page_from_saved_progress(data):
    setup.save_progress("privacy", data)
    assert setup.resume_page(data, onboarded=False) == "privacy"
    assert setup.resume_page(data, onboarded=False) == "privacy"  # not read once: the window may close again
    assert setup.resume_page(data, onboarded=True) == ""


def test_resume_page_skips_a_permissions_page_with_nothing_left(data):
    setup.save_progress("permissions", data)
    perms(data, accessibility=False, input_monitoring=True)
    assert setup.resume_page(data, onboarded=False) == "permissions"
    perms(data, accessibility=True, input_monitoring=True, microphone="authorized")
    assert setup.resume_page(data, onboarded=False) == "model"


def test_setup_restart_wins_once_then_progress(data):
    setup.save_progress("talk", data)
    st = setup.load_state(data)
    st["resume_onboarding"] = "permissions"
    setup.save_state(st, data)
    assert setup.resume_page(data, onboarded=True) == "permissions"
    assert setup.resume_page(data, onboarded=False) == "talk"


def test_still_off_reads_the_last_start(data):
    assert setup.still_off(data) == []
    perms(data, accessibility=False, input_monitoring=False, microphone="denied", screen_recording=False)
    assert setup.still_off(data) == ["accessibility", "input_monitoring", "microphone"]
    (data / "runtime" / "permissions.json").write_text("not json")
    assert setup.still_off(data) == []


def test_main_opens_the_window_where_it_was(data, tmp_path, monkeypatch):
    from spacedive import config, main

    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(setup.ONBOARDING_ENV, raising=False)
    setup.save_progress("privacy", data)
    assert main.onboarding_page(onboarded=False) == "privacy"
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "onboarded").write_text("x")
    assert main.onboarding_page(onboarded=True) is None


@pytest.mark.filterwarnings("ignore:.*found in sys.modules:RuntimeWarning")
def test_progress_cli(data, monkeypatch, capsys):
    from spacedive import config

    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setattr(sys, "argv", ["spacedive.setup", "progress", "model"])
    with pytest.raises(SystemExit) as e:
        runpy.run_module("spacedive.setup", run_name="__main__")
    assert e.value.code == 0 and json.loads(capsys.readouterr().out) == {"reached": "model"}
    assert setup.load_state(data)[setup.PROGRESS_KEY] == "model"


# ------------------------------------------------------------------ c. the speech model, in the background


BLOB = bytes(range(256)) * 40  # 10 KB stands in for the 148 MB model
NAME = "ggml-test.bin"


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setitem(speech_model.KNOWN, NAME, (len(BLOB), hashlib.sha256(BLOB).hexdigest()))
    monkeypatch.setattr(speech_model, "STEP", 1000)
    monkeypatch.setattr(speech_model, "EVERY_S", 0.0)
    monkeypatch.delenv("SPACEDIVE_SPEECH_MODEL", raising=False)
    return tmp_path / "models" / NAME


class Server:
    """A fake Hugging Face: answers ranges, counts requests, can lie, fail or break mid-way."""

    def __init__(self, blob=BLOB, *, ranges=True, status=None, break_at=None):
        self.blob, self.ranges, self.status, self.break_at = blob, ranges, status, break_at
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        assert request.url.host == "huggingface.co" and request.url.path.endswith("/" + NAME)
        if self.status:
            return httpx.Response(self.status)
        m = re.fullmatch(r"bytes=(\d+)-", request.headers.get("range", ""))
        start = int(m.group(1)) if m and self.ranges else 0
        body = self.blob[start:]
        if self.break_at is not None:
            cut = self.break_at - start

            def chunks():
                yield body[:cut]
                raise httpx.ReadError("connection dropped")
            return httpx.Response(206 if start else 200, content=chunks())
        return httpx.Response(206 if start else 200, content=body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def test_fresh_fetch_lands_whole_and_checked(model):
    server, lines = Server(), []
    final = speech_model.install(model, server.client(), progress=lines.append)
    assert final["state"] == "ready" and model.read_bytes() == BLOB
    assert not model.with_name(NAME + ".part").exists() and not model.with_name(NAME + ".lock").exists()
    assert lines and all(x["state"] == "downloading" for x in lines) and lines[-1]["done"] == len(BLOB)
    assert [x["done"] for x in lines] == sorted(x["done"] for x in lines)
    assert speech_model.status(model)["state"] == "ready"


def test_a_model_already_there_is_never_fetched_again(model):
    speech_model.install(model, Server().client())
    again = Server()
    assert speech_model.install(model, again.client())["state"] == "ready" and again.seen == []


def test_goes_on_from_the_part_left_before(model):
    model.parent.mkdir(parents=True)
    model.with_name(NAME + ".part").write_bytes(BLOB[:3000])
    assert speech_model.status(model) | {} == {"name": NAME, "state": "partial", "done": 3000, "total": len(BLOB)}
    server = Server()
    assert speech_model.install(model, server.client())["state"] == "ready" and model.read_bytes() == BLOB
    assert server.seen[0].headers["range"] == "bytes=3000-"


def test_a_server_that_ignores_the_range_starts_over(model):
    model.parent.mkdir(parents=True)
    model.with_name(NAME + ".part").write_bytes(BLOB[:3000])
    assert speech_model.install(model, Server(ranges=False).client())["state"] == "ready"
    assert model.read_bytes() == BLOB


def test_a_damaged_file_is_dropped_and_not_installed(model):
    bad = BLOB[:-1] + b"\x00"
    final = speech_model.install(model, Server(bad).client())
    assert final["state"] == "failed" and not model.exists() and not model.with_name(NAME + ".part").exists()
    assert speech_model.install(model, Server().client())["state"] == "ready"  # the next run starts over


def test_closing_the_window_keeps_the_part(model):
    lines = []
    final = speech_model.install(model, Server().client(), progress=lines.append,
                                 stop=lambda: bool(lines) and lines[-1]["done"] >= 4000)
    assert final["state"] == "partial" and 4000 <= final["done"] < len(BLOB) and not model.exists()
    assert speech_model.status(model)["state"] == "partial"
    server = Server()
    assert speech_model.install(model, server.client())["state"] == "ready"
    assert server.seen[0].headers["range"] == f"bytes={final['done']}-"


def test_a_dropped_connection_keeps_what_came_in(model):
    final = speech_model.install(model, Server(break_at=5000).client())
    assert final["state"] == "partial" and final["done"] == 5000 and final["error"] == "ReadError"
    assert speech_model.install(model, Server().client())["state"] == "ready" and model.read_bytes() == BLOB


def test_http_error_says_so(model):
    final = speech_model.install(model, Server(status=503).client())
    assert final["state"] == "missing" and final["error"] == "HTTP 503" and not model.exists()


def test_a_second_fetch_while_one_runs_is_busy(model):
    model.parent.mkdir(parents=True)
    lock = model.with_name(NAME + ".lock")
    lock.write_text(str(os.getppid()))  # a live process that is not this one
    server = Server()
    assert speech_model.install(model, server.client())["state"] == "busy" and server.seen == []
    assert lock.exists()


def test_a_lock_left_by_a_process_that_is_gone_is_taken_over(model):
    model.parent.mkdir(parents=True)
    gone = subprocess.Popen(["true"])
    gone.wait()
    model.with_name(NAME + ".lock").write_text(str(gone.pid))
    assert speech_model.install(model, Server().client())["state"] == "ready"


def test_off_and_unknown_never_fetch(model, tmp_path, monkeypatch):
    server = Server()
    monkeypatch.setenv("SPACEDIVE_SPEECH_MODEL", "off")
    assert speech_model.install(model, server.client())["state"] == "off"
    monkeypatch.delenv("SPACEDIVE_SPEECH_MODEL")
    other = tmp_path / "models" / "my-own-model.bin"
    assert speech_model.install(other, server.client())["state"] == "unknown"
    assert server.seen == [] and not other.exists()


def test_status_rechecks_a_file_that_changed(model):
    speech_model.install(model, Server().client())
    model.write_bytes(BLOB[:-1] + b"\x01")  # same size, other bytes
    os.utime(model, (time.time() + 5, time.time() + 5))
    assert speech_model.status(model)["state"] == "missing"


def test_cli_lines(model, monkeypatch, capsys):
    monkeypatch.setattr(speech_model, "target", lambda: model)
    server = Server()
    real = httpx.Client
    monkeypatch.setattr(speech_model.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(server)))
    assert speech_model.main(["install", "--lines"]) == 0
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert out[0]["state"] == "downloading" and out[-1] == {**out[-1], "state": "ready", "final": True}
    assert speech_model.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "ready"


def test_known_models_are_pinned():
    for name, (size, sha) in speech_model.KNOWN.items():
        assert name.startswith("ggml-") and size > 100_000_000 and re.fullmatch(r"[0-9a-f]{64}", sha)
    from spacedive import config

    assert Path(config.WHISPER_MODEL).name in speech_model.KNOWN


# ------------------------------------------------------------------ the Swift side speaks the same words


def swift(name: str) -> str:
    return (ROOT / "apps/mac/buddy" / name).read_text()


def test_swift_page_keys_are_the_python_pages():
    s = swift("Onboarding.swift")
    cases = re.search(r"case (welcome, [a-z, ]+)\n", s).group(1)
    assert tuple(c.strip() for c in cases.split(",")) == setup.PAGES


def test_swift_calls_the_python_commands():
    s = swift("Onboarding.swift")
    assert '["-m", "spacedive.accounts", "--json"]' in s and '["-m", "spacedive.setup", "progress", page]' in s
    assert "saveProgress(key)" in s and "adoptAccounts(" in s and "speech.stop()" in s
    f = swift("SpeechFetch.swift")
    assert '["-m", "spacedive.speech_model", "install", "--lines"]' in f


def test_swift_maps_every_speech_state():
    f = swift("SpeechFetch.swift")
    states = {"ready", "downloading", "partial", "missing", "busy", "failed", "off", "unknown"}
    for st in states:
        assert f'"{st}"' in f, st
    doc = speech_model.__doc__ or ""
    assert all(st in doc for st in states)
