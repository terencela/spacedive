"""`spacedive settings`: the Settings window and the small store behind it.

    spacedive settings                     open the Settings window (bin/spacedive-buddy --settings)
    spacedive settings get [--json]        every setting, key endings (last 4) and permissions-free status
    spacedive settings set NAME VALUE      change one setting (voice, talk, language, talk_key, talk_combo, vision, local, mode, login)
    spacedive settings key NAME            store a key read from stdin in the Keychain (openrouter, elevenlabs, gemini)
    spacedive settings key-rm NAME         remove that key
    spacedive settings validate NAME       ok | invalid | unreachable | missing (one free request, no tokens)
    spacedive settings test-voice ENGINE   speak one short line with elevenlabs | kokoro | say
    spacedive settings restart             restart Spacedive when it runs, so new settings apply
    spacedive settings read-only [list|add APP|remove APP] [--json]
                                           apps where Spacedive only reads, points and scrolls (spacedive/safety.py)

Settings live in <data>/.env (~/Library/Application Support/Spacedive/.env), mode 0600, written atomically.
The engine reads that file at start (spacedive/config.py). Keys go to the Keychain, service "spacedive".
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

# ------------------------------------------------------------------ where


def home() -> Path:
    h = os.environ.get("SPACEDIVE_HOME") or os.environ.get("AUTODO_HOME") or os.environ.get("SPACEDIVE_HOME")
    return Path(h) if h else Path.home() / "Library" / "Application Support" / "Spacedive"


def env_path() -> Path:
    return Path(os.environ.get("SPACEDIVE_SETTINGS_FILE") or home() / ".env")


# ------------------------------------------------------------------ the .env file


def read_env(path: Path | None = None) -> dict[str, str]:
    path = path or env_path()
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return out
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def write_env(updates: dict[str, str | None], path: Path | None = None) -> Path:
    """Set (or with None remove) keys; keeps comments, order and every other line. Atomic, 0600."""
    path = path or env_path()
    for k, v in updates.items():
        if not _NAME_RE.match(k):
            raise ValueError(f"bad name: {k!r}")
        if v is not None and ("\n" in v or "\r" in v):
            raise ValueError(f"bad value for {k}")
    path.parent.mkdir(parents=True, exist_ok=True)
    # One writer at a time: the Settings window starts a `settings set` process per change, so two quick changes
    # run at once; without the lock both read the old file and the second write drops the first change.
    lock_fd = os.open(str(path.parent / ".env.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        return _write_env_locked(updates, path)
    finally:
        os.close(lock_fd)  # closing releases the lock


def _write_env_locked(updates: dict[str, str | None], path: Path) -> Path:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        lines = []
    done: set[str] = set()
    out: list[str] = []
    for line in lines:
        s = line.strip()
        name = s.split("=", 1)[0].strip() if ("=" in s and not s.startswith("#")) else ""
        if name in updates:
            if name in done:
                continue  # a duplicate line: drop it, the first one wins
            done.add(name)
            if updates[name] is not None:
                out.append(f"{name}={updates[name]}")
            continue
        out.append(line)
    for k, v in updates.items():
        if k not in done and v is not None:
            out.append(f"{k}={v}")
    fd, tmp = tempfile.mkstemp(prefix=".env.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(out) + ("\n" if out else ""))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)
    return path


# ------------------------------------------------------------------ the settings


@dataclass(frozen=True)
class Field:
    env: str
    choices: tuple[str, ...]
    default: str
    aliases: tuple[str, ...] = ()  # older names read too (first match wins), removed when written


LANGS = ("auto", "en", "de", "fr", "it", "es")
TALK_KEYS = ("section", "right_option", "fn", "f5")

FIELDS: dict[str, Field] = {
    "voice": Field("TTS_ENGINE", ("elevenlabs", "kokoro", "say"), "say"),
    "talk": Field("SPACEDIVE_TALK", ("answers", "all", "off"), "answers", ("AUTODO_TALK", "SPACEDIVE_TALK")),
    "language": Field("SPACEDIVE_LANG", LANGS, "auto", ("AUTODO_LANG", "SPACEDIVE_LANG")),
    "talk_key": Field("SPACEDIVE_TALK_KEY", TALK_KEYS, "section"),
    # spacedive/voice/hotkey.py: a held chord that also talks. auto = ⌃Space, or ⌃⇧Space where macOS switches the
    # keyboard input source on ⌃Space (several keyboards on); off = only the talk key
    "talk_combo": Field("SPACEDIVE_TALK_COMBO", ("auto", "ctrl_space", "ctrl_shift_space", "off"), "auto"),
    "vision": Field("SPACEDIVE_VISION", ("auto", "always", "off"), "auto"),  # spacedive/brain/multimodal.py
    "local": Field("SPACEDIVE_LOCAL", ("on", "off"), "off"),
    "mouse_speed": Field("SPACEDIVE_MOUSE_SPEED", ("deliberate", "balanced", "fast"), "fast"),  # OverlayWindow.swift
    "click_with": Field("SPACEDIVE_CLICK", ("mouse", "ax"), "mouse"),  # spacedive/act/mouse.py: real cursor or invisible AXPress
    # spacedive/modes/guide.py: "ask" = teach when the wording asks ("show me how", "zeig mir"); "always" = teach every
    # screen task instead of doing it; "off" = always do it.
    "guide": Field("SPACEDIVE_GUIDE", ("ask", "always", "off"), "ask"),
    # spacedive/act/run_mode.py: drive = real mouse, background = pointer stays put, dry_run = shows, posts nothing
    "mode": Field("SPACEDIVE_RUN_MODE", ("drive", "background", "dry_run"), "drive"),
    # spacedive/brain/providers.py: which zero-key brain answers without an OpenRouter key (onboarding: the ChatGPT sign-in choice)
    "provider": Field("SPACEDIVE_PROVIDER", ("auto", "chatgpt", "gemini"), "auto"),
    # spacedive/control.py: quick = a real grab of the mouse (24 pt within 0.2 s) or any key, click or scroll stops a task;
    # steady = only a click or a long, clear move (head or eye pointers, shaky hands); never = only Esc and the stop
    # keys. Old values strict / assistive / off are read as quick / steady / never.
    "takeover": Field("SPACEDIVE_TAKEOVER", ("quick", "steady", "never"), "quick", ("AUTODO_TAKEOVER",)),
}
KEYS = {"openrouter": "OPENROUTER_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY", "gemini": "GEMINI_API_KEY"}
_CUSTOM_KEY = re.compile(r"^key:\d{1,3}(:\d{1,10})?$")
_TRUE = ("1", "true", "yes", "on")


def _normalise(name: str, value: str) -> str:
    v = (value or "").strip().lower()
    if name == "vision" and v in ("on", "1", "true"):
        return "always"
    if name == "vision" and v in ("0", "false", "no"):
        return "off"
    if name == "local":
        return "on" if v in _TRUE else "off" if v in ("0", "false", "no", "off", "") else v
    if name == "takeover":
        from spacedive.control import preset_name

        return preset_name(v) if v else v
    if name == "talk" and v == "everything":
        return "all"
    if name == "talk" and v == "silent":
        return "off"
    if name == "voice" and v in ("free", "on-device", "ondevice"):
        return "kokoro"
    if name == "voice" and v in ("macos", "premium", "system"):
        return "say"
    if name == "mode":
        from spacedive.act import run_mode

        return run_mode.normalise(v) or v
    return v


def valid(name: str, value: str) -> bool:
    f = FIELDS.get(name)
    if f is None:
        return name == "login" and value in ("on", "off")
    v = _normalise(name, value)
    return v in f.choices or (name == "talk_key" and bool(_CUSTOM_KEY.match(v)) and int(v.split(":")[1]) < 256)


def current(env: dict[str, str] | None = None) -> dict[str, str]:
    env = read_env() if env is None else env
    out: dict[str, str] = {}
    for name, f in FIELDS.items():
        raw = next((env[k] for k in (f.env, *f.aliases) if env.get(k)), "")
        if not raw and name == "voice":
            raw = "elevenlabs" if env.get("ELEVENLABS_API_KEY") or _has_key("elevenlabs") else "say"
        v = _normalise(name, raw) if raw else f.default
        out[name] = v if valid(name, v) else f.default
    out["login"] = "on" if login_enabled() else "off"
    return out


def set_value(name: str, value: str) -> dict:
    """Change one setting. Returns {"ok", "name", "value", "restart"}."""
    if not valid(name, value):
        raise ValueError(f"{name}: {value!r} is not one of the choices")
    if name == "login":
        set_login(value == "on")
        return {"ok": True, "name": name, "value": value, "restart": False}
    f = FIELDS[name]
    v = _normalise(name, value)
    updates: dict[str, str | None] = {a: None for a in f.aliases}
    if (name == "language" and v == "auto") or (name == "local" and v == "off") or (name == "provider" and v == "auto"):
        updates[f.env] = None  # the default: no line at all
    else:
        updates[f.env] = "1" if name == "local" else v
    write_env(updates)
    return {"ok": True, "name": name, "value": v, "restart": bool(running())}


# ------------------------------------------------------------------ keys


def _has_key(name: str) -> bool:
    return bool(key_value(name))


def key_value(name: str) -> str:
    from spacedive import keychain

    v = keychain.read(account=name) if keychain.enabled() else ""
    return v or read_env().get(KEYS[name], "")


def key_ending(name: str) -> str:
    v = key_value(name)
    return v[-4:] if len(v) >= 8 else ""


def store_key(name: str, key: str) -> str:
    """Keychain first; the 0600 .env only when the Keychain is off. Returns where it went.
    What people paste is cleaned first (spacedive/apikey.py clean): spaces, quotes, `Bearer `, `NAME_API_KEY=`, a comment."""
    from spacedive import apikey, keychain

    key = apikey.clean(key)
    if name not in KEYS:
        raise ValueError(f"unknown key {name!r}")
    if not keychain.KEY_RE.match(key):
        raise ValueError("That does not look like a key (letters, digits, - and _ only, 20–200 long).")
    if keychain.write(key, account=name):
        write_env({KEYS[name]: None})  # an old copy in .env would win over the Keychain
        return "keychain"
    write_env({KEYS[name]: key})
    return "file"


def remove_key(name: str) -> dict:
    """Takes the key out of the Keychain and the .env. `restart`: the running app still holds the old key until it
    starts again (the same flag setting a key returns)."""
    from spacedive import keychain

    if name not in KEYS:
        raise ValueError(f"unknown key {name!r}")
    keychain.delete(account=name)
    write_env({KEYS[name]: None})
    return {"ok": True, "name": name, "restart": bool(running())}


def validate(name: str, key: str | None = None, client=None) -> str:
    """ok | invalid | unreachable | missing, and for OpenRouter also no_credits | key_limit (the key is right but
    every command would fail with HTTP 402). One free request; local mode never sends it."""
    key = key if key is not None else key_value(name)
    if not key:
        return "missing"
    if os.environ.get("SPACEDIVE_LOCAL", "").lower() in _TRUE or current().get("local") == "on":
        return "unreachable"
    import httpx

    if name == "openrouter":
        from spacedive import doctor

        return doctor.validate_key(key, client=client)
    url, headers = {
        "elevenlabs": ("https://api.elevenlabs.io/v1/user", {"xi-api-key": key}),
        "gemini": ("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", {"x-goog-api-key": key}),
    }[name]
    c = client or httpx.Client(timeout=10)
    try:
        code = c.get(url, headers=headers).status_code
    except httpx.HTTPError:
        return "unreachable"
    finally:
        if client is None:
            c.close()
    return "ok" if code == 200 else ("invalid" if code in (400, 401, 403) else "unreachable")


# ------------------------------------------------------------------ start at login (spacedive/login.py)


def app_path() -> Path | None:
    from spacedive import doctor

    return doctor.find_app()


def login_enabled() -> bool:
    from spacedive import login

    return login.enabled()


def set_login(on: bool, app: Path | None = None) -> None:
    """The same LaunchAgent as `spacedive login on|off` (spacedive/login.py)."""
    from spacedive import login

    if not on:
        login.turn_off()
        return
    login.turn_on(app or app_path() or Path.home() / "Applications" / "Spacedive.app")


# ------------------------------------------------------------------ the engine


def running() -> list[int]:
    try:
        from spacedive import control

        return sorted({p for ps in control.find_running().values() for p in ps})
    except Exception:  # noqa: BLE001
        return []


def restart() -> bool:
    """Stop Spacedive and start the app again. False when it was not running (nothing to do)."""
    if not running():
        return False
    from spacedive import control

    control.stop_all(out=lambda _s: None)
    app = app_path()
    if app is not None:
        subprocess.Popen(["/usr/bin/open", "-n", str(app)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    return True


def test_voice(engine: str, text: str | None = None) -> bool:
    from spacedive.lang import t
    from spacedive.voice.tts import Speaker

    sp = Speaker(engine=_normalise("voice", engine))
    return bool(sp.say(text or t("So klinge ich.", "This is how I sound."), kind="answer"))


# ------------------------------------------------------------------ the window


def buddy_exe() -> Path:
    from spacedive.pointer import buddy

    return buddy.binary()


def window_env() -> dict[str, str]:
    """What the Swift window needs to call back into Python."""
    from spacedive import config

    env = dict(os.environ)
    env.setdefault("SPACEDIVE_PY", sys.executable)
    env.setdefault("SPACEDIVE_DIR", str(config.ROOT))
    env.setdefault("SPACEDIVE_HOME", str(home()))
    return env


def onboarded_path() -> Path:
    return home() / "onboarded"


def onboarded() -> bool:
    """The first-launch window was finished once (Onboarding.swift → `python -m spacedive.settings onboarded`)."""
    return onboarded_path().exists()


def mark_onboarded() -> Path:
    p = onboarded_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(time.strftime("%Y-%m-%d %H:%M:%S\n"))
    return p


def open_onboarding() -> bool:
    """`spacedive onboarding`: a running Spacedive shows it (so the voice practice hears the engine); else its own
    window. The buddy decides which (Onboarding.swift, runStandalone)."""
    exe = buddy_exe()
    if not (exe.is_file() and os.access(exe, os.X_OK)):
        print(f"Onboarding needs {exe} (build it: apps/mac/scripts/build-buddy.sh).", file=sys.stderr)
        return False
    subprocess.Popen([str(exe), "--onboarding"], env=window_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def open_window() -> bool:
    """Start the Settings window as its own process, so it survives an engine restart."""
    exe = buddy_exe()
    if not (exe.is_file() and os.access(exe, os.X_OK)):
        print(f"Settings window needs {exe} (build it: apps/mac/scripts/build-buddy.sh). "
              f"Until then: spacedive settings get / set NAME VALUE", file=sys.stderr)
        return False
    subprocess.Popen([str(exe), "--settings"], env=window_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return True


# ------------------------------------------------------------------ CLI


def snapshot() -> dict:
    now = current()
    from spacedive import safety

    return {"settings": now, "keys": {n: key_ending(n) for n in KEYS}, "running": bool(running()),
            "path": str(env_path()), "notes": {"talk_combo": _combo_note(now.get("talk_combo", "auto"))},
            "talk": _talk_notes(now),
            "read_only_apps": safety.read_only_apps()}


# ------------------------------------------------------------------ read-only apps (spacedive/safety.py)


def _read_only_write(apps: list[str]) -> list[str]:
    from spacedive import safety

    write_env({safety.READ_ONLY_ENV: ",".join(apps) if apps else None})
    os.environ.pop(safety.READ_ONLY_ENV, None)  # the file is the truth from now on
    return safety.read_only_apps()


def read_only_add(app: str) -> list[str]:
    """Spacedive only reads, points and scrolls in `app` from now on (no restart needed)."""
    from spacedive import safety

    name = " ".join(str(app or "").replace(",", " ").split()).removesuffix(".app")
    if not name:
        raise ValueError("Name an app, for example: spacedive settings read-only add Mail")
    apps = safety.read_only_apps()
    if not safety.is_read_only(name):
        apps.append(name)
    return _read_only_write(apps)


def read_only_remove(app: str) -> list[str]:
    from spacedive import safety

    gone = safety.is_read_only(app)
    return _read_only_write([a for a in safety.read_only_apps() if a != gone])


def _read_only_cli(rest: list[str]) -> int:
    from spacedive import safety

    as_json = "--json" in rest
    rest = [a for a in rest if a != "--json"]
    verb, name = (rest[0], " ".join(rest[1:])) if rest else ("list", "")
    if verb == "add" and name:
        apps, said = read_only_add(name), f"{name} is read-only for Spacedive."
    elif verb in ("remove", "rm") and name:
        known = bool(safety.is_read_only(name))
        apps, said = read_only_remove(name), (f"{name} is no longer read-only." if known else f"{name} was not read-only.")
    elif verb == "list" and not name:
        apps, said = safety.read_only_apps(), ""
    else:
        print("usage: spacedive settings read-only [list | add APP | remove APP] [--json]")
        return 1
    if as_json:
        print(json.dumps({"ok": True, "read_only_apps": apps, "said": said}))
    else:
        print(said or ("\n".join(apps) if apps else "No read-only apps. Add one: spacedive settings read-only add Mail"))
    return 0


def _talk_notes(now: dict[str, str]) -> dict:
    """Per talk key: its label, one line when macOS or another app also uses it, and a one-click free key
    (spacedive/voice/clashes.py; read only). {} when it can't be checked."""
    try:
        from spacedive.voice import hotkey

        return hotkey.talk_notes(now)
    except Exception:  # noqa: BLE001
        return {}


def _combo_note(value: str) -> str:
    """Settings › General shows this under the chord when macOS also uses it on this Mac ("" otherwise)."""
    try:
        from spacedive.voice import hotkey

        return hotkey.combo_note(value)
    except Exception:  # noqa: BLE001
        return ""


def main(argv: list[str]) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if cmd == "":
            return 0 if open_window() else 1
        if cmd == "get":
            snap = snapshot()
            if "--json" in rest:
                print(json.dumps(snap))
            else:
                for k, v in snap["settings"].items():
                    print(f"{k:9} {v}")
                for k, v in snap["keys"].items():
                    print(f"{k + ' key':9} {'…' + v if v else 'not set'}")
            return 0
        if cmd == "set" and len(rest) == 2:
            print(json.dumps(set_value(rest[0], rest[1])))
            return 0
        if cmd == "key" and len(rest) == 1:
            where = store_key(rest[0], sys.stdin.readline())
            print(json.dumps({"ok": True, "name": rest[0], "ending": key_ending(rest[0]), "stored": where,
                              "restart": bool(running())}))
            return 0
        if cmd == "key-rm" and len(rest) == 1:
            print(json.dumps(remove_key(rest[0])))
            return 0
        if cmd == "validate" and len(rest) == 1:
            print(json.dumps({"name": rest[0], "status": validate(rest[0])}))
            return 0
        if cmd == "test-voice" and len(rest) == 1:
            return 0 if test_voice(rest[0]) else 1
        if cmd == "onboarding":
            return 0 if open_onboarding() else 1
        if cmd == "onboarded":
            print(json.dumps({"ok": True, "path": str(mark_onboarded())}))
            return 0
        if cmd == "providers":
            from spacedive.brain import providers

            print(json.dumps({"providers": providers.describe()}))
            return 0
        if cmd == "restart":
            print(json.dumps({"restarted": restart()}))
            return 0
        if cmd == "read-only":
            return _read_only_cli(rest)
    except (ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 2
    print(__doc__)
    return 0 if cmd in ("-h", "--help", "help") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
