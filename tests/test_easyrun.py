"""Easy start: the key (find, shape, OpenRouter's answer, store), the installer's key step, the app's first start,
start at login, `spacedive status` and `spacedive try`. Fakes for macOS and HTTP; a local HTTP server stands in for
OpenRouter in the subprocess tests. Nothing touches the real HOME, Keychain, screen or System Settings.

Live checks against the real OpenRouter (free key endpoints, plus 3 router calls and 1 Spacedive decision for `try`):
    SPACEDIVE_LIVE=1 uv run pytest tests/test_easyrun.py -k live
"""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from spacedive import apikey, easyrun, login, selftest, setup

ROOT = Path(__file__).resolve().parents[1]
GOOD = "sk-or-v1-" + "1a2b3c4d" * 8                       # the real shape: sk-or-v1- + 64 hex = 73 characters
OTHER = "sk-or-v1-" + "9f8e7d6c" * 8
POOR = "sk-or-v1-" + "0badc0de" * 8
LIMITED = "sk-or-v1-" + "11111111" * 8


def client(handler, calls: list | None = None) -> httpx.Client:
    def h(r: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(r.url))
        return handler(r)

    return httpx.Client(transport=httpx.MockTransport(h))


def openrouter(key_resp=None, credits=(100.0, 10.0), credits_code=200):
    """A fake OpenRouter: /key answers key_resp (code, data), /credits the account totals."""
    def h(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/key"):
            code, data = key_resp or (200, {"limit": None, "limit_remaining": None, "usage": 1.0})
            return httpx.Response(code, json={"data": data} if code == 200 else {"error": {"code": code}})
        if r.url.path.endswith("/credits"):
            if credits_code != 200:
                return httpx.Response(credits_code, json={"error": {"code": credits_code}})
            return httpx.Response(200, json={"data": {"total_credits": credits[0], "total_usage": credits[1]}})
        return httpx.Response(404)
    return h


# ------------------------------------------------------------------ shape

@pytest.mark.parametrize("raw", [GOOD, f"  {GOOD}\n", f'"{GOOD}"', f"'{GOOD}'", f"Bearer {GOOD}", f"OPENROUTER_API_KEY={GOOD}",
                                 f'export OPENROUTER_API_KEY="{GOOD}"', f"“{GOOD}”"])
def test_clean_removes_what_people_paste_around_a_key(raw):
    assert apikey.clean(raw) == GOOD


@pytest.mark.parametrize("key,state,words", [
    ("", "missing", "No key"),
    (GOOD, "ok", ""),
    ("sk-proj-" + "a" * 60, "malformed", "OpenAI key"),
    ("sk-" + "a" * 48, "malformed", "OpenAI key"),
    ("sk-ant-api03-" + "a" * 80, "malformed", "Anthropic key"),
    ("AIza" + "a" * 35, "malformed", "Google key"),
    ("sk_" + "a" * 48, "malformed", "ElevenLabs key"),
    ("sk-or-v1-abc def" + "a" * 60, "malformed", "space"),
    ("sk-or-v1-" + "a" * 10, "malformed", "Part of it is missing"),
    ("sk-or-v1-" + "a" * 60 + ".", "malformed", "characters a key never has"),
    ("hello world", "malformed", "space"),
    ("abcdefabcdefabcdefabcdef", "malformed", "not an OpenRouter key"),
    (GOOD[:-5], "unusual", "68 characters"),
])
def test_shape_says_what_is_wrong(key, state, words):
    st, why = apikey.shape(key)
    assert st == state and words in why


def test_mask_never_shows_the_key():
    m = apikey.mask(GOOD)
    assert m == "sk-or-v1-…3c4d" and GOOD[9:-4] not in m
    assert apikey.mask("short") == "…" and apikey.mask("") == ""


# ------------------------------------------------------------------ where it comes from

def _files(tmp_path: Path, data_key: str = "", code_key: str = "") -> tuple[Path, Path]:
    data, code = tmp_path / "data", tmp_path / "code"
    data.mkdir()
    code.mkdir()
    if data_key:
        (data / ".env").write_text(f"OTHER=1\nOPENROUTER_API_KEY={data_key}\n")
    if code_key:
        (code / ".env").write_text(f'OPENROUTER_API_KEY="{code_key}"\n')
    return data, code


def test_precedence_shell_then_data_env_then_code_env_then_keychain(tmp_path):
    data, code = _files(tmp_path, data_key=GOOD, code_key=OTHER)
    kc = lambda: POOR  # noqa: E731
    order = [s.where for s in apikey.sources(environ={"OPENROUTER_API_KEY": LIMITED}, data=data, code=code, keychain_read=kc)]
    assert order == ["environment", "data_env", "code_env", "keychain"]
    res = apikey.resolve(environ={"OPENROUTER_API_KEY": LIMITED}, data=data, code=code, keychain_read=kc)
    assert res.key == LIMITED and res.source.where == "environment"
    assert res.app_key == GOOD and res.app_source.where == "data_env"   # the app never sees shell variables
    assert any("Spacedive.app uses" in n for n in res.notes)
    # without the shell variable: data .env wins, and the note says which key loses
    res = apikey.resolve(environ={}, data=data, code=code, keychain_read=kc)
    assert res.key == GOOD and res.source.where == "data_env"
    assert any("wins over" in n and "Keychain" in n for n in res.notes)
    assert all(GOOD not in n and OTHER not in n and POOR not in n for n in res.notes)  # notes show masked keys only


def test_env_value_loaded_from_a_file_counts_as_that_file(tmp_path):
    """spacedive/config.py copies .env and Keychain values into the environment: still reported as the file/Keychain."""
    data, code = _files(tmp_path, data_key=GOOD)
    res = apikey.resolve(environ={"OPENROUTER_API_KEY": GOOD}, data=data, code=code, keychain_read=lambda: "")
    assert res.source.where == "data_env" and res.notes == []
    res = apikey.resolve(environ={"OPENROUTER_API_KEY": OTHER}, data=tmp_path / "none", code=tmp_path / "none2", keychain_read=lambda: OTHER)
    assert res.source.where == "keychain" and res.notes == []


def test_key_only_in_the_shell_warns_that_the_app_will_not_see_it(tmp_path):
    data, code = _files(tmp_path)
    res = apikey.resolve(environ={"OPENROUTER_API_KEY": GOOD}, data=data, code=code, keychain_read=lambda: "")
    assert res.app_key == "" and any("only in this shell" in n and "spacedive key set" in n for n in res.notes)


def test_same_key_in_two_places_is_not_a_conflict(tmp_path):
    data, code = _files(tmp_path, data_key=GOOD)
    res = apikey.resolve(environ={}, data=data, code=code, keychain_read=lambda: GOOD)
    assert res.notes == [] and [s.where for s in res.all] == ["data_env", "keychain"]


def test_a_key_under_another_name_is_pointed_out(tmp_path):
    data, code = _files(tmp_path)
    (data / ".env").write_text(f"OPENROUTER_API_KEY_SPACEDIVE={GOOD}\nOPENROUTER_KEY={OTHER}\n")
    res = apikey.resolve(environ={"OPENROUTER_TOKEN": OTHER, "OPENROUTER_BASE": "https://x"}, data=data, code=code, keychain_read=lambda: "")
    assert res.key == ""                                        # Spacedive reads only OPENROUTER_API_KEY …
    names = " ".join(res.notes)                                 # … and says so, by name, without showing a key
    assert "OPENROUTER_API_KEY_SPACEDIVE" in names and "OPENROUTER_KEY " in names and "OPENROUTER_TOKEN" in names
    assert "OPENROUTER_BASE" not in names and GOOD not in names and OTHER not in names


def test_keychain_errors_mean_no_key_there(tmp_path):
    def boom():
        raise OSError("locked")

    assert apikey.sources(environ={}, data=tmp_path, code=tmp_path, keychain_read=boom) == []


def test_config_cleans_a_pasted_key(monkeypatch):
    """A key saved with quotes or 'Bearer ' still works at runtime (config uses apikey.clean)."""
    import importlib

    from spacedive import config

    monkeypatch.setenv("OPENROUTER_API_KEY", f"  Bearer {GOOD} ")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_URL", raising=False)
    monkeypatch.delenv("SPACEDIVE_MODEL", raising=False)
    importlib.reload(config)
    try:
        assert os.environ["OPENROUTER_API_KEY"] == GOOD and config.TYPESAFE_API_KEY == GOOD
    finally:
        monkeypatch.undo()
        importlib.reload(config)


# ------------------------------------------------------------------ OpenRouter's answer

def test_ok_key_reports_money_left_from_the_smaller_of_account_and_key_limit():
    st = apikey.check(GOOD, client=client(openrouter((200, {"limit": 10, "limit_remaining": 9.7}), credits=(100, 89.15))))
    assert st.status == "ok" and st.usd_left == pytest.approx(9.7) and "$9.70 left" in st.message and st.fix == ""
    st = apikey.check(GOOD, client=client(openrouter((200, {"limit": None, "limit_remaining": None}), credits=(20, 5))))
    assert st.status == "ok" and "$15.00 left" in st.message


@pytest.mark.parametrize("resp,credits,state,fix_words", [
    ((401, {}), (1, 0), "invalid", "openrouter.ai/settings/keys"),
    ((403, {}), (1, 0), "invalid", "spacedive key set"),
    ((402, {}), (1, 0), "no_credits", "openrouter.ai/settings/credits"),
    ((429, {}), (1, 0), "rate_limited", "Wait a minute"),
    ((503, {}), (1, 0), "server_error", "status.openrouter.ai"),
    ((418, {}), (1, 0), "server_error", "Try again"),
    ((200, {"limit": 10, "limit_remaining": 0}), (100, 1), "key_limit", "Raise the limit"),
    ((200, {"limit_remaining": None}), (5, 5), "no_credits", "Add credits"),
    ((200, {"limit_remaining": None}), (5, 4.8), "low_credits", "Add credits soon"),
])
def test_every_problem_has_its_own_message_and_fix(resp, credits, state, fix_words):
    st = apikey.check(GOOD, client=client(openrouter(resp, credits=credits)))
    assert st.status == state and fix_words in st.fix and GOOD not in st.message + st.fix
    assert st.ok == (state in ("ok", "low_credits"))


def test_network_down_and_timeouts_say_so():
    def down(r):
        raise httpx.ConnectError("no route")

    def slow(r):
        raise httpx.ReadTimeout("slow")

    assert apikey.check(GOOD, client=client(down)).status == "offline"
    st = apikey.check(GOOD, client=client(slow))
    assert st.status == "offline" and "did not answer in time" in st.message and "Wi-Fi" in st.fix


def test_unusual_length_refused_says_part_is_missing():
    st = apikey.check(GOOD[:-5], client=client(openrouter((401, {}))))
    assert st.status == "invalid" and "Part of it may be missing" in st.message


def test_malformed_keys_never_leave_the_mac():
    calls: list = []
    for bad in ("sk-proj-" + "a" * 60, "", "sk-or-v1-x y"):
        assert apikey.check(bad, client=client(openrouter(), calls)).status in ("malformed", "missing")
    assert calls == []


def test_credits_endpoint_refused_still_means_the_key_works():
    st = apikey.check(GOOD, client=client(openrouter(credits_code=403)))
    assert st.status == "ok" and st.usd_left is None


def test_the_key_goes_only_in_the_authorization_header():
    seen: list[httpx.Request] = []

    def h(r):
        seen.append(r)
        return openrouter()(r)

    apikey.check(GOOD, client=client(h))
    assert [r.url.path for r in seen] == ["/api/v1/key", "/api/v1/credits"]
    assert all(r.headers["Authorization"] == f"Bearer {GOOD}" and GOOD not in str(r.url) for r in seen)


# ------------------------------------------------------------------ ElevenLabs (optional)

def test_elevenlabs_checks():
    assert apikey.check_elevenlabs("").status == "unchecked"
    ek = "sk_" + "a" * 48
    ok = client(lambda r: httpx.Response(200, json={"subscription": {"character_count": 1000, "character_limit": 10000}}))
    st = apikey.check_elevenlabs(ek, client=ok)
    assert st.status == "ok" and "9,000 characters left" in st.message
    empty = client(lambda r: httpx.Response(200, json={"subscription": {"character_count": 10000, "character_limit": 10000}}))
    assert apikey.check_elevenlabs(ek, client=empty).status == "no_credits"
    # the real answer for a wrong key (seen live 14 Dec 2026): 400 with status invalid_api_key
    bad = client(lambda r: httpx.Response(400, json={"detail": {"status": "invalid_api_key", "message": "API key is invalid."}}))
    st = apikey.check_elevenlabs(ek, client=bad)
    assert st.status == "invalid" and "Mac's own voice" in st.fix
    scoped = client(lambda r: httpx.Response(401, json={"detail": {"status": "missing_permissions"}}))
    assert apikey.check_elevenlabs(ek, client=scoped).status == "ok"
    assert apikey.check_elevenlabs(GOOD).status == "malformed"            # an OpenRouter key in the wrong variable
    seen = []
    apikey.check_elevenlabs(ek, client=client(lambda r: seen.append(r) or httpx.Response(200, json={})))
    assert seen[0].headers["xi-api-key"] == ek and seen[0].url.path == "/v1/user"


# ------------------------------------------------------------------ store

def test_store_in_keychain_removes_an_old_key_line_that_would_win(tmp_path):
    (tmp_path / ".env").write_text(f"OTHER=1\nOPENROUTER_API_KEY={OTHER}\nMORE=2\n")
    got = []
    where, notes = apikey.store(f" {GOOD} ", data=tmp_path, keychain_write=lambda k: got.append(k) or True)
    assert where == "keychain" and got == [GOOD] and os.environ["OPENROUTER_API_KEY"] == GOOD
    assert (tmp_path / ".env").read_text() == "OTHER=1\nMORE=2\n" and notes


def test_store_without_keychain_writes_a_private_env_file(tmp_path):
    (tmp_path / ".env").write_text(f"OPENROUTER_API_KEY={OTHER}\nOTHER=1\n")
    where, _ = apikey.store(GOOD, data=tmp_path, keychain_write=lambda k: False)
    f = tmp_path / ".env"
    assert where == str(f) and f.read_text() == f"OTHER=1\nOPENROUTER_API_KEY={GOOD}\n"
    assert oct(f.stat().st_mode & 0o777) == "0o600"


def test_ask_and_store_retries_wrong_keys_and_stores_only_a_working_one(tmp_path):
    answers = iter(["sk-proj-" + "a" * 60, OTHER, f'"{GOOD}"'])
    said: list[str] = []
    stored: list[str] = []

    def h(r):
        return openrouter((401, {}))(r) if r.headers["Authorization"].endswith(OTHER) else openrouter()(r)

    st = apikey.ask_and_store(out=said.append, ask=lambda p: next(answers), client=client(h), data=tmp_path,
                              keychain_write=lambda k: stored.append(k) or True)
    assert st and st.status == "ok" and stored == [GOOD]
    text = "\n".join(said)
    assert "OpenAI key" in text and "does not know this key" in text and "Keychain" in text
    assert GOOD not in text and OTHER not in text
    assert apikey.ask_and_store(out=said.append, ask=lambda p: "", data=tmp_path) is None   # Enter = skip


# ------------------------------------------------------------------ installer key step, as a real process

class _FakeOpenRouter(BaseHTTPRequestHandler):
    keys = {GOOD: (200, {"data": {"limit_remaining": None}}), POOR: (402, {"error": {"code": 402}})}

    def do_GET(self):  # noqa: N802
        key = (self.headers.get("Authorization") or "")[7:]
        if self.path.endswith("/credits"):
            code, body = (200, {"data": {"total_credits": 10, "total_usage": 1}}) if key in self.keys else (401, {})
        else:
            code, body = self.keys.get(key, (401, {"error": {"message": "User not found.", "code": 401}}))
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_openrouter():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOpenRouter)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
    srv.shutdown()


def _install_env(tmp_path: Path, url: str, **extra) -> dict:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENROUTER", "SPACEDIVE", "AUTODO", "SPACEDIVE_HOME", "TYPESAFE"))}
    env.update(HOME=str(home), SPACEDIVE_HOME=str(home / "data"), SPACEDIVE_OPENROUTER_URL=url, SPACEDIVE_NO_KEYCHAIN="1",
               SPACEDIVE_NO_PROMPT="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1", **extra)
    return env


def _run_install(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "spacedive.apikey", "install"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


def test_installer_stores_a_checked_key_from_the_environment(tmp_path, fake_openrouter):
    env = _install_env(tmp_path, fake_openrouter, OPENROUTER_API_KEY=f'"{GOOD}"')
    r = _run_install(env)
    envf = tmp_path / "home/data/.env"
    assert r.returncode == 0, r.stdout + r.stderr
    assert envf.read_text() == f"OPENROUTER_API_KEY={GOOD}\n" and oct(envf.stat().st_mode & 0o777) == "0o600"
    assert GOOD not in r.stdout + r.stderr and "sk-or-v1-…3c4d" in r.stdout and "$9.00 left" in r.stdout
    # run again without the variable: keeps it, checks it, asks nothing
    env.pop("OPENROUTER_API_KEY")
    r = _run_install(env)
    assert r.returncode == 0 and "already stored" in r.stdout and "$9.00 left" in r.stdout and GOOD not in r.stdout


def test_installer_refuses_a_wrong_key_and_stores_nothing(tmp_path, fake_openrouter):
    r = _run_install(_install_env(tmp_path, fake_openrouter, OPENROUTER_API_KEY=OTHER))
    assert r.returncode == 3 and "does not know this key" in r.stdout and not (tmp_path / "home/data/.env").exists()
    r = _run_install(_install_env(tmp_path, fake_openrouter, OPENROUTER_API_KEY="sk-proj-" + "a" * 60))
    assert r.returncode == 3 and "OpenAI key" in r.stdout


def test_installer_keeps_a_key_without_credits_and_says_how_to_fix_it(tmp_path, fake_openrouter):
    r = _run_install(_install_env(tmp_path, fake_openrouter, OPENROUTER_API_KEY=POOR))
    assert r.returncode == 0 and "no credits" in r.stdout and "settings/credits" in r.stdout
    assert (tmp_path / "home/data/.env").exists()


def test_installer_without_key_or_terminal_explains_what_happens_next(tmp_path, fake_openrouter):
    r = _run_install(_install_env(tmp_path, fake_openrouter))
    assert r.returncode == 0 and "asks for the key when you open it" in r.stdout


def test_key_set_from_a_pipe_checks_and_stores(tmp_path, fake_openrouter):
    """pbpaste | spacedive key set: the clipboard goes straight in, never shown."""
    env = _install_env(tmp_path, fake_openrouter)
    r = subprocess.run([sys.executable, "-m", "spacedive.apikey", "set"], cwd=ROOT, env=env, input=f"{GOOD}\n", capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "stored in" in r.stdout and GOOD not in r.stdout + r.stderr
    assert (tmp_path / "home/data/.env").read_text() == f"OPENROUTER_API_KEY={GOOD}\n"
    r = subprocess.run([sys.executable, "-m", "spacedive.apikey", "set"], cwd=ROOT, env=env, input="sk-proj-" + "a" * 60, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "OpenAI key" in r.stdout
    assert (tmp_path / "home/data/.env").read_text() == f"OPENROUTER_API_KEY={GOOD}\n"     # the good key stays
    r = subprocess.run([sys.executable, "-m", "spacedive.apikey", "check"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OpenRouter key: ok" in r.stdout and "$9.00 left" in r.stdout and GOOD not in r.stdout


def test_installer_offline_mode_stores_without_network(tmp_path):
    r = _run_install(_install_env(tmp_path, "http://127.0.0.1:9/none", OPENROUTER_API_KEY=GOOD, SPACEDIVE_OFFLINE="1"))
    assert r.returncode == 0 and "not checked online" in r.stdout and (tmp_path / "home/data/.env").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="pty + /dev/tty")
def test_installer_hidden_prompt_on_a_real_terminal(tmp_path, fake_openrouter):
    """The key typed at the prompt is not echoed, is checked, and is stored (pseudo-terminal, like curl | sh)."""
    import pty
    import select

    env = _install_env(tmp_path, fake_openrouter)
    env.pop("SPACEDIVE_NO_PROMPT")
    import fcntl
    import termios

    fd, slave = pty.openpty()

    def make_tty_controlling():  # the pty becomes the child's terminal, so getpass reads /dev/tty
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen([sys.executable, "-m", "spacedive.apikey", "install"], cwd=ROOT, env=env, stdin=slave, stdout=slave,
                            stderr=slave, preexec_fn=make_tty_controlling, close_fds=True)
    os.close(slave)
    out = b""

    def read_until(word: bytes, limit: float = 20, times: int = 1) -> None:
        nonlocal out
        import time

        end = time.time() + limit
        while out.count(word) < times and time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    out += os.read(fd, 4096)
                except OSError:
                    return

    read_until(b"input hidden")
    os.write(fd, (OTHER + "\n").encode())          # refused by "OpenRouter"
    read_until(b"input hidden", times=2)
    os.write(fd, (GOOD + "\n").encode())
    read_until(b"readable by you only")
    proc.wait(timeout=20)
    os.close(fd)
    text = out.decode(errors="replace")
    assert GOOD.encode() not in out and OTHER.encode() not in out, "a key was echoed"
    assert "does not know this key" in text and "stored in" in text
    assert (tmp_path / "home/data/.env").read_text() == f"OPENROUTER_API_KEY={GOOD}\n"


def test_install_script_uses_the_checked_key_path():
    s = (ROOT / "install.sh").read_text()
    assert subprocess.run(["/bin/sh", "-n", str(ROOT / "install.sh")]).returncode == 0
    assert '"$PY" -m spacedive.apikey install' in s and 'SPACEDIVE_HOME="$DATA"' in s
    assert "$KEY" not in s and "printf '%s' \"$1\"" not in s                  # no key ever in shell variables or argv
    assert "spacedive status" in s and "spacedive try" in s and "Double-click Spacedive" in s


# ------------------------------------------------------------------ first start inside the app

class FakeMac:
    def __init__(self, perms=None, keys=(), dialogs=None, wait="auto", relaunch=True):
        self.perms = dict(perms or {"accessibility": True, "input_monitoring": True, "microphone": "granted", "speech": "granted"})
        self.keys = list(keys)
        self.dialogs_answer = dialogs or (lambda text, buttons, default: default)
        self.wait = wait
        self.log: list[tuple] = []
        self.can_relaunch = relaunch

    def mac(self, http) -> setup.Mac:
        def ask_key(msg):
            self.log.append(("ask_key", msg))
            return self.keys.pop(0) if self.keys else None

        def dialog(text, buttons, default):
            self.log.append(("dialog", text, tuple(buttons)))
            return self.dialogs_answer(text, buttons, default)

        def wait_dialog(text, buttons, default, until):
            self.log.append(("wait", text))
            if self.wait == "auto":
                for p in ("accessibility", "input_monitoring"):
                    if self.perms.get(p) is False and setup.PANES[p] == self.opened_last():
                        self.perms[p] = True
                return "auto" if until() else "Later"
            return self.wait

        def ask_mic(p):
            self.log.append(("ask_mic",))
            self.perms.update(microphone="granted")  # only the microphone: Speech is never asked
            return dict(self.perms)

        return setup.Mac(ask_key=ask_key, notify=lambda m: self.log.append(("notify", m)), speak=lambda m, kind="fail": self.log.append(("speak", m)),
                         dialog=dialog, wait_dialog=wait_dialog, open_url=lambda u: self.log.append(("open", u)),
                         probe=lambda: dict(self.perms), has=lambda p: setup.granted(self.perms, p),
                         request=lambda p: self.log.append(("request", p)), ask_mic=ask_mic,
                         relaunch=lambda: self.log.append(("relaunch",)) or self.can_relaunch, client=http,
                         keychain_write=lambda k: self.log.append(("keychain", k)) or True)

    def opened_last(self) -> str:
        return next((e[1] for e in reversed(self.log) if e[0] == "open"), "")

    def kinds(self) -> list[str]:
        return [e[0] for e in self.log]


@pytest.fixture
def app_home(tmp_path, monkeypatch):
    from spacedive import config

    for k in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "TYPESAFE_URL", "SPACEDIVE_MODEL", "SPACEDIVE_LOCAL", "AUTODO_LOCAL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "TYPESAFE_API_KEY", "")
    monkeypatch.setattr(config, "TYPESAFE_URL", "https://api.typesafe.ai/v1/systemone")
    monkeypatch.setattr(config, "SPACEDIVE_MODEL", "jev-latest")
    monkeypatch.setattr(apikey, "code_dir", lambda: tmp_path / "code")
    monkeypatch.setattr("spacedive.keychain.read", lambda *a, **k: "")
    monkeypatch.setattr(setup, "_bundle_path", lambda: "/Applications/Spacedive.app")
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "login-asked").write_text("x")
    return tmp_path


def _or(h=None):
    return client(h or openrouter())


def test_first_start_without_key_asks_checks_stores_and_wires_it_up(app_home):
    from spacedive import config

    fm = FakeMac(keys=["sk-proj-" + "a" * 60, OTHER, f" {GOOD} "])
    h = lambda r: openrouter((401, {}))(r) if r.headers["Authorization"].endswith(OTHER) else openrouter()(r)  # noqa: E731
    assert setup.run(fm.mac(_or(h))) is True
    asks = [e[1] for e in fm.log if e[0] == "ask_key"]
    assert len(asks) == 3 and asks[0] == "" and "OpenAI key" in asks[1] and "does not know this key" in asks[2]
    assert ("keychain", GOOD) in fm.log
    assert os.environ["OPENROUTER_API_KEY"] == GOOD and config.TYPESAFE_API_KEY == GOOD     # this process uses it now
    assert config.TYPESAFE_URL.startswith("https://openrouter.ai/") and "jev" in config.SPACEDIVE_MODEL


def test_first_start_without_a_key_starts_with_instant_commands_and_wrong_keys_do_not(app_home):
    fm = FakeMac(keys=[])  # "Start without a key": instant commands work, the rest says what to add
    assert setup.run(fm.mac(_or())) is True
    notes = [e[1] for e in fm.log if e[0] == "notify"]
    assert any("without a model" in n and "codex login" in n for n in notes)
    fm = FakeMac(keys=[OTHER] * 3)
    assert setup.run(fm.mac(_or(openrouter((401, {}))))) is False and "not accepted" in fm.log[-1][1]


@pytest.mark.parametrize("resp,credits,said", [
    ((402, {}), (1, 0), "no credits"),
    ((429, {}), (1, 0), "rate limiting"),
    ((200, {"limit": 5, "limit_remaining": 0}), (9, 1), "spending limit"),
])
def test_start_with_a_key_problem_says_it_once_and_still_starts(app_home, monkeypatch, resp, credits, said):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    fm = FakeMac()
    assert setup.run(fm.mac(_or(openrouter(resp, credits=credits)))) is True
    assert fm.kinds().count("notify") == 1 and fm.kinds().count("speak") == 1
    assert said in [e[1] for e in fm.log if e[0] == "speak"][0] and "ask_key" not in fm.kinds()


def test_start_offline_says_it_and_starts(app_home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)

    def down(r):
        raise httpx.ConnectError("x")

    fm = FakeMac()
    assert setup.run(fm.mac(client(down))) is True and "internet" in [e[1] for e in fm.log if e[0] == "speak"][0]


def test_start_with_everything_fine_is_silent_until_ready(app_home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    fm = FakeMac()
    m = fm.mac(_or())
    assert setup.run(m) is True and fm.log == []
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "ctrl_space")
    setup.ready(m)
    line = "Ready. Hold ⌃Space and speak."
    assert fm.log == [("notify", line), ("speak", line)]
    saved = json.loads((app_home / "runtime" / "permissions.json").read_text())
    assert saved["perms"]["accessibility"] is True and saved["time"]


def test_missing_switches_get_a_button_for_the_exact_settings_page(app_home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    fm = FakeMac(perms={"accessibility": False, "input_monitoring": False, "microphone": "not_asked", "speech": "not_asked"})
    assert setup.run(fm.mac(_or())) is False                 # restarts itself: a fresh process gets the talk key
    k = fm.kinds()
    assert k.index("ask_mic") < k.index("dialog")            # macOS asks for the microphone first (never Speech)
    dialogs = [e for e in fm.log if e[0] == "dialog"]
    assert dialogs[0][2] == ("Later", "Open Accessibility") and "Step 1 of 2" in dialogs[0][1] and "Then: Input Monitoring" in dialogs[0][1]
    assert dialogs[1][2] == ("Later", "Open Input Monitoring") and "talk key" in dialogs[1][1]
    assert [e[1] for e in fm.log if e[0] == "open"] == [setup.PANES["accessibility"], setup.PANES["input_monitoring"]]
    assert [e[1] for e in fm.log if e[0] == "request"] == ["accessibility", "input_monitoring"]
    assert k[-1] == "relaunch"
    assert all(u.startswith("x-apple.systempreferences:com.apple.preference.security?Privacy_") for u in setup.PANES.values())


def test_only_accessibility_turned_on_starts_without_restart(app_home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    fm = FakeMac(perms={"accessibility": False, "input_monitoring": True, "microphone": "granted", "speech": "granted"})
    assert setup.run(fm.mac(_or())) is True and "relaunch" not in fm.kinds()


def test_later_means_not_now_with_a_clear_notification(app_home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    fm = FakeMac(perms={"accessibility": False, "input_monitoring": True, "microphone": "denied", "speech": "granted"},
                 dialogs=lambda t, b, d: b[0])
    assert setup.run(fm.mac(_or())) is False
    note = [e[1] for e in fm.log if e[0] == "notify"][-1]
    assert "Accessibility, Microphone is off" in note and "spacedive doctor --fix" in note and "open" not in fm.kinds()


def test_done_pressed_while_switch_still_off_starts_without_a_restart_loop(app_home, monkeypatch):
    # The old behaviour restarted here, and each restart asked again: the ~100 dialogs on a real Mac.
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    fm = FakeMac(perms={"accessibility": True, "input_monitoring": False, "microphone": "granted", "speech": "granted"}, wait="Done")
    assert setup.run(fm.mac(_or())) is True and "relaunch" not in fm.kinds()
    assert "Input Monitoring is still off" in [e[1] for e in fm.log if e[0] == "notify"][-1]


def test_german_dialogs(app_home, monkeypatch, german):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    fm = FakeMac(perms={"accessibility": False, "input_monitoring": True, "microphone": "granted", "speech": "granted"})
    setup.run(fm.mac(_or()))
    d = [e for e in fm.log if e[0] == "dialog"][0]
    assert d[2] == ("Später", "Bedienungshilfen öffnen") and "klicken und tippen" in d[1]
    assert setup.ready_text().startswith("Bereit.")


def test_start_at_login_is_asked_once(app_home, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    (app_home / "runtime" / "login-asked").unlink()
    fm = FakeMac(dialogs=lambda t, b, d: "Start at login")
    assert setup.run(fm.mac(_or())) is True
    assert login.enabled() and login.target() == "/Applications/Spacedive.app"
    fm2 = FakeMac(dialogs=lambda t, b, d: pytest.fail("asked twice"))
    login.turn_off(run=lambda *a, **k: None)
    assert setup.run(fm2.mac(_or())) is True and not login.enabled()


def test_local_mode_needs_no_key(app_home, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    fm = FakeMac()
    assert setup.run(fm.mac(client(lambda r: pytest.fail("network in local mode")))) is True and "ask_key" not in fm.kinds()


def test_app_entry_speaks_ready_after_setup():
    s = (ROOT / "apps/mac/scripts/spacedive-entry.py").read_text()
    assert s.index("setup.run()") < s.index("remember()") < s.index("setup.ready()")


# ------------------------------------------------------------------ start at login

def test_login_on_off_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    app = tmp_path / "Applications" / "Spacedive.app"
    calls: list = []
    assert login.main(["on"], find_app=lambda: app) == 0
    p = tmp_path / "Library/LaunchAgents/app.spacedive.login.plist"
    d = plistlib.loads(p.read_bytes())
    assert d["ProgramArguments"] == ["/usr/bin/open", str(app)] and d["RunAtLoad"] is True and d["Label"] == "app.spacedive.login"
    assert d["AssociatedBundleIdentifiers"] == ["app.spacedive"]
    assert login.main(["status"]) == 0 and "on (" in capsys.readouterr().out
    assert login.main(["off"], run=lambda *a, **k: calls.append(a)) == 0 and not p.exists()
    assert calls and calls[0][0][:2] == ["/bin/launchctl", "bootout"] and calls[0][0][2].endswith("/app.spacedive.login")
    assert "already off" in (login.main(["off"], run=lambda *a, **k: None) or capsys.readouterr().out)
    assert login.main(["on"], find_app=lambda: None) == 1
    assert login.main(["sideways"]) == 2


def test_uninstall_removes_the_login_item(tmp_path):
    from spacedive import uninstall

    home = tmp_path / "home"
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True)
    (agents / f"{login.LABEL}.plist").write_text("<plist/>")
    p = uninstall.paths(home, env={})
    assert any(f.name == f"{login.LABEL}.plist" for f in p["agents"].glob("*.plist") if f.name.startswith("app.spacedive"))


# ------------------------------------------------------------------ status

def _status(tmp_path, monkeypatch, perms=None, key_state="ok", pids=()):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if perms is not None:
        (tmp_path / "runtime").mkdir(parents=True, exist_ok=True)
        (tmp_path / "runtime" / "permissions.json").write_text(json.dumps({"time": "2026-12-14 10:03", "perms": perms}))
    st = apikey.KeyStatus(key_state, "OpenRouter accepts the key; $9.70 left." if key_state == "ok" else "OpenRouter does not know this key.",
                          "" if key_state == "ok" else apikey.FIX_NEW_KEY, "sk-or-v1-…3c4d", 'the macOS Keychain (service "spacedive")')
    lines: list[str] = []
    code = easyrun.status(out=lines.append, running=lambda: list(pids), key_status=st, app=Path("/Applications/Spacedive.app"), data=tmp_path)
    return code, lines


ALL_ON = {"accessibility": True, "input_monitoring": True, "microphone": "granted", "speech": "granted"}


def test_status_is_five_plain_lines(tmp_path, monkeypatch):
    code, lines = _status(tmp_path, monkeypatch, ALL_ON, pids=[4242])
    assert code == 0 and len(lines) == 5
    assert lines[0].startswith("Running:") and "pid 4242" in lines[0]
    assert lines[1].startswith("Key:") and "ok" in lines[1] and "$9.70 left" in lines[1]
    assert lines[2] == "Permissions:     all on (checked at the last start, 2026-12-14 10:03)"
    assert lines[3].startswith("Start at login:  off") and lines[4].startswith("Version:         Spacedive 0.")


def test_status_shows_problems_with_the_fix(tmp_path, monkeypatch):
    code, lines = _status(tmp_path, monkeypatch, {**ALL_ON, "input_monitoring": False}, key_state="invalid")
    assert code == 1 and "Running:         no. Start: spacedive" == lines[0]
    assert "PROBLEM" in lines[1] and "spacedive key set" in lines[1]
    assert "off: Input Monitoring" in lines[2] and "spacedive doctor --fix" in lines[2]
    code, lines = _status(tmp_path / "x", monkeypatch, None)
    assert "not checked yet" in lines[2]
    code, lines = _status(tmp_path / "y", monkeypatch, {**ALL_ON, "microphone": "not_asked"})
    assert code == 0 and "Microphone not asked yet" in lines[2]


def test_commands_are_wired(monkeypatch):
    from spacedive import main as m

    seen = []
    monkeypatch.setattr(easyrun, "main", lambda a: seen.append(a) or 0)
    for argv in (["spacedive", "status"], ["spacedive", "try"], ["spacedive", "key", "set"], ["spacedive", "login", "on"]):
        monkeypatch.setattr("sys.argv", argv)
        m.main()
    assert seen == [["status"], ["try"], ["key", "set"], ["login", "on"]]
    launcher = (ROOT / "apps/mac/scripts/spacedive").read_text()
    assert "status|try|key|login) exec \"$PY\" -m spacedive.easyrun" in launcher and "ensure_app" in launcher
    assert subprocess.run(["/bin/sh", "-n", str(ROOT / "apps/mac/scripts/spacedive")]).returncode == 0


def test_launcher_help_and_missing_python(tmp_path):
    r = subprocess.run(["/bin/sh", str(ROOT / "apps/mac/scripts/spacedive"), "--help"], capture_output=True, text=True,
                       env={**os.environ, "HOME": str(tmp_path)})
    if (ROOT / ".venv/bin/python").exists():
        assert r.returncode == 0 and "spacedive try" in r.stdout and "spacedive login on|off" in r.stdout


# ------------------------------------------------------------------ spacedive try

def test_try_router_step_pass_wrong_and_slow():
    answers = {"turn on dark mode in the settings app": "desktop", "remind me tomorrow at 9 to call the bank": "browser"}

    def chat(system, user, **kw):
        if "Teilen" in user:
            import time

            time.sleep(1.1)
            return {"route": "ask"}
        return {"route": answers[user]}

    rs = selftest.step_router(chat=chat)
    assert [r.status for r in rs] == ["pass", "fail", "slow"]
    assert "expected apple" in rs[1].detail and "slower than 1 s" in rs[2].detail and rs[2].ms >= 1000


def test_try_decision_uses_a_recorded_window_and_checks_the_answer():
    screen = selftest.recorded_mail_window()
    to = next(a["id"] for a in screen["actions"] if a["label"] == "To:")
    r = selftest.step_decision(choose=lambda: {"operation": "TYPE_TEXT", "choice": to, "selected_text": "Sam Miller", "model": "typesafe/jev-1.14"})
    assert r.status == "pass" and "TYPE_TEXT To:" in r.detail and "Sam Miller" in r.detail
    r = selftest.step_decision(choose=lambda: {"operation": "CLICK", "choice": "key:cmd+q"})
    assert r.status == "fail" and "not a sensible first step" in r.detail
    r = selftest.step_decision(choose=lambda: (_ for _ in ()).throw(RuntimeError("401")))
    assert r.status == "fail" and "spacedive key" in r.fix


def test_try_voice_renders_a_file_and_never_plays(tmp_path):
    cmds = []

    def run(cmd, **kw):
        cmds.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"F" * 4096)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    r = selftest.step_voice(out_dir=tmp_path, run=run)
    assert r.status == "pass" and "-o" in cmds[0] and cmds[0][0] == "/usr/bin/say" and "not played" in r.detail
    r = selftest.step_voice(out_dir=tmp_path / "none", run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, b"", b"no voice"))
    assert r.status == "fail" and "Spoken Content" in r.fix


def test_try_mic_reads_the_apps_saved_state_first(tmp_path):
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "permissions.json").write_text(json.dumps({"time": "t", "perms": {"microphone": "granted"}}))
    assert selftest.step_mic(data=tmp_path).status == "pass"
    (tmp_path / "runtime" / "permissions.json").write_text(json.dumps({"time": "t", "perms": {"microphone": "not_asked"}}))
    assert selftest.step_mic(data=tmp_path).status == "later"
    assert selftest.step_mic(data=tmp_path / "none", probe=lambda: {"microphone": "denied"}).status == "fail"


def test_try_runs_every_step_and_hung_steps_time_out(monkeypatch):
    monkeypatch.setattr(selftest, "STEP_TIMEOUT_S", 0.3)
    v, err, ms = selftest._timed(lambda: __import__("time").sleep(2), timeout=0.3)
    assert isinstance(err, TimeoutError) and ms < 1500
    R = selftest.Result
    lines: list[str] = []
    rs = selftest.run(out=lines.append, steps={
        "key": lambda: R("key", "pass", 120, "sk-or-v1-…3c4d: ok"),
        "router": lambda: [R("router", "pass", 500, "a -> desktop")] * 3,
        "command": lambda: R("command", "pass", 400, "open_app Safari"),
        "decision": lambda: R("click decision", "pass", 200, "TYPE_TEXT To:"),
        "voice": lambda: R("voice", "pass", 300, "rendered"),
        "elevenlabs": lambda: None,
        "mic": lambda: R("microphone", "later", 0, "not asked"),
    })
    assert len(rs) == 8 and lines[0].startswith("Spacedive self test")
    assert selftest.summary(rs, 2.0).strip() == "7 of 8 passed in 2.0 s. Start it: spacedive"
    rs[2] = R("router", "slow", 1200, "slow", "try again")
    assert "(1 slow: run it again)" in selftest.summary(rs, 2.0)
    rs[1] = R("router", "fail", 1500, "wrong", "try again")
    assert "1 failed" in selftest.summary(rs, 2.0)
    assert "-> try again" in selftest.line(rs[1])


# ------------------------------------------------------------------ live (real OpenRouter; opt in)

live = pytest.mark.skipif(os.environ.get("SPACEDIVE_LIVE") != "1", reason="live: set SPACEDIVE_LIVE=1 (and have a key)")


def _real_key() -> str:
    from spacedive import config  # noqa: F401  (loads .env / Keychain the way Spacedive does)

    k = apikey.resolve().key
    if not k:
        pytest.skip("no OpenRouter key on this Mac")
    return k


@live
def test_live_real_key_is_accepted_and_has_money():
    st = apikey.check(_real_key())
    assert st.status in ("ok", "low_credits"), st.message
    assert st.usd_left is not None and st.ms < 3000


@live
def test_live_wrong_key_is_refused_by_openrouter():
    st = apikey.check("sk-or-v1-" + "0" * 64)
    assert st.status == "invalid"


@live
def test_live_self_test_router_and_decision():
    _real_key()
    rs = selftest.step_router()
    d = selftest.step_decision()
    print("\n".join(selftest.line(r) for r in [*rs, d]))
    assert all(r.status in ("pass", "slow") for r in rs), [r.detail for r in rs]
    assert d.status == "pass" or "slower" in d.detail, d.detail


# ------------------------------------------------------------------ review fixes

def test_shell_key_differs_from_app_key_gives_one_note_not_a_contradiction(tmp_path):
    """`spacedive` (brief) reports the app's key: no "the shell key wins" next to "the app uses the Keychain key"."""
    data, code = _files(tmp_path)
    res = apikey.resolve(environ={"OPENROUTER_API_KEY": GOOD}, data=data, code=code, keychain_read=lambda: OTHER)
    assert not any("Two different keys" in n for n in res.notes)
    assert sum("Spacedive.app uses" in n for n in res.notes) == 1
    # files that disagree among themselves are still pointed out
    (tmp_path / "b").mkdir()
    data2, code2 = _files(tmp_path / "b", data_key=OTHER)
    res = apikey.resolve(environ={"OPENROUTER_API_KEY": GOOD}, data=data2, code=code2, keychain_read=lambda: POOR)
    assert any("Two different keys" in n and "wins over" in n for n in res.notes)


def test_key_under_another_name_is_not_mentioned_when_the_real_one_exists(tmp_path):
    data, code = _files(tmp_path, data_key=GOOD)
    res = apikey.resolve(environ={"OPENROUTER_API_KEY_SPACEDIVE": OTHER}, data=data, code=code, keychain_read=lambda: "")
    assert res.key == GOOD and res.notes == []


def test_export_lines_and_trailing_comments_in_env_are_read(tmp_path):
    data, code = _files(tmp_path)
    (data / ".env").write_text(f"export OPENROUTER_API_KEY={GOOD}  # my key\n")
    res = apikey.resolve(environ={}, data=data, code=code, keychain_read=lambda: "")
    assert res.key == GOOD and res.source.where == "data_env"
    assert apikey.clean(f"{GOOD} # pasted with a comment") == GOOD


def test_config_reads_export_lines_like_apikey(tmp_path):
    (tmp_path / ".env").write_text(f"export OPENROUTER_API_KEY={GOOD}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENROUTER", "TYPESAFE", "SPACEDIVE_HOME", "AUTODO_HOME", "SPACEDIVE_HOME"))}
    env.update(SPACEDIVE_HOME=str(tmp_path), SPACEDIVE_NO_KEYCHAIN="1")
    r = subprocess.run([sys.executable, "-c", "import os, spacedive.config; print(os.environ.get('OPENROUTER_API_KEY') == " + repr(GOOD) + ")"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "True", r.stderr


class _Talk:
    def __init__(self, mode: str, good_voice: bool):
        self.mode, self.good = mode, good_voice

    def allowed(self, kind: str) -> bool:
        return self.mode == "all" or (self.mode == "answers" and kind in ("answer", "fail", "ask"))

    def say_voice_ok(self, voice: str) -> bool:
        return self.good


def _speak_with(monkeypatch, talk, kind: str) -> list:
    import spacedive.voice as voice_pkg

    calls: list = []
    monkeypatch.setenv("SPACEDIVE_VOICE", "on")
    monkeypatch.setattr(voice_pkg, "talk", talk, raising=False)
    monkeypatch.setitem(sys.modules, "spacedive.voice.talk", talk)
    monkeypatch.setattr(setup.subprocess, "Popen", lambda cmd, **k: calls.append(cmd))
    setup.speak("Ready. Hold the key left of 1 and speak.", kind=kind)
    return calls


def test_ready_stays_quiet_by_default_and_never_uses_a_robotic_voice(monkeypatch):
    """main's quiet-by-default rule (spacedive/voice/talk.py): "Ready" is chatter; basic macOS voices are never used."""
    assert _speak_with(monkeypatch, _Talk("answers", True), "chatter") == []          # default: notification only
    assert _speak_with(monkeypatch, _Talk("all", False), "chatter") == []             # robotic voice: quiet
    assert _speak_with(monkeypatch, _Talk("off", True), "fail") == []
    said = _speak_with(monkeypatch, _Talk("answers", True), "fail")                   # a key problem is a failure
    assert said and said[0][0] == "/usr/bin/say"
    assert _speak_with(monkeypatch, _Talk("all", True), "chatter")


def test_try_in_local_mode_prints_no_empty_summary(monkeypatch, capsys):
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    from spacedive import local

    monkeypatch.setattr(local, "enabled", lambda: True)
    assert selftest.main([]) == 0
    out = capsys.readouterr().out
    assert "Local only" in out and "0 of 0" not in out


def test_a_missing_click_decision_is_a_failure_not_a_crash():
    r = selftest.step_decision(choose=lambda: None)
    assert r.status == "fail" and "no decision" in r.detail


def test_review_empty_dialog_answer_asks_again_with_plain_message(monkeypatch, tmp_path):
    from spacedive import apikey, setup

    seen: list[str] = []
    answers = iter(["", None])
    monkeypatch.setattr(apikey, "current", lambda **kw: (apikey.KeyStatus("missing", "No OpenRouter key found."), None))
    mac = setup.Mac(ask_key=lambda m: (seen.append(m), next(answers))[1], notify=lambda m: None, speak=lambda *a, **k: None)
    assert setup.ensure_key(mac) is True  # then "Start without a key": starts with instant commands
    assert len(seen) == 2 and "empty" in seen[1].lower() or "leer" in seen[1].lower()
    assert "Keychain" not in seen[1]
