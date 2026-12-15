"""Start of Spacedive.app: key, permissions, ready. A double-click is enough.

Runs inside the app (SPACEDIVE_HOME is set by the launcher) before voice mode starts:
  1. The OpenRouter key (spacedive/apikey.py): none, or one OpenRouter refuses -> a native dialog with hidden input asks
     for it, checks it, stores it in the Keychain. No credits, rate limit or no internet -> one notification and one
     spoken sentence, then it starts anyway.
  2. macOS permissions of this app: microphone and speech are asked by macOS's own dialogs. A switch that reads as
     off here is checked again in a fresh process of the app (a long-running process can keep a stale "off"). What is
     really off is shown in the buddy's onboarding window (Onboarding.swift, live switches); without the buddy, one
     osascript dialog per switch with a button for exactly that page of System Settings. Each switch is shown at most
     once per run and not again on later launches (runtime/setup-state.json); at most one restart per 15 minutes.
     Screen Recording is optional and never asked for here.
  3. Once: "Start Spacedive when you log in?" (spacedive/login.py).
  4. "Ready. Hold § (left of 1) or ⌃Space and speak." (a notification; spoken only when spacedive/voice/talk.py allows it).

Every macOS call goes through `Mac`, so the tests run the whole flow with fakes (no dialog, no Settings, no speech).
The state of the permissions is written to <data>/runtime/permissions.json for `spacedive status`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx

from spacedive import apikey, config

PANES = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "input_monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "speech": "x-apple.systempreferences:com.apple.preference.security?Privacy_SpeechRecognition",
}
ORDER = ("accessibility", "input_monitoring", "microphone", "speech")


def _t(de: str, en: str) -> str:
    from spacedive.lang import t

    return t(de, en)


def name_of(perm: str) -> str:
    return {"accessibility": _t("Bedienungshilfen", "Accessibility"), "input_monitoring": _t("Eingabeüberwachung", "Input Monitoring"),
            "microphone": _t("Mikrofon", "Microphone"), "speech": _t("Spracherkennung", "Speech Recognition")}[perm]


def why_of(perm: str) -> str:
    return {"accessibility": _t("damit Spacedive für dich klicken und tippen kann", "so Spacedive can click and type for you"),
            "input_monitoring": _t("damit Spacedive die Sprechtaste hört", "so Spacedive hears the talk key"),
            "microphone": _t("damit Spacedive dich hört", "so Spacedive can hear you"),
            "speech": _t("damit Spacedive versteht, was du sagst", "so Spacedive understands what you say")}[perm]


def ready_text(keys: str | None = None) -> str:
    """keys: how the talk keys read ("§ or ⌃Space"), from spacedive/voice/hotkey.py when None."""
    if keys is None:
        try:
            from spacedive.voice import hotkey

            keys = hotkey.talk_label()
        except Exception:  # noqa: BLE001
            keys = "§"
    if "⌃" in keys:  # one key to show: the chord works on every keyboard
        keys = keys[keys.index("⌃"):]
    return _t(f"Bereit. Halte {keys} gedrückt und sprich.", f"Ready. Hold {keys} and speak.")


# ------------------------------------------------------------------ old helpers (kept: doctor and tests use them)

def have_key() -> bool:
    return bool(os.environ.get("OPENROUTER_API_KEY") or os.environ.get("TYPESAFE_API_KEY"))


def valid_key_format(key: str) -> bool:
    return apikey.shape(key)[0] in ("ok", "unusual")


def validate_key(key: str, client: httpx.Client | None = None) -> bool:
    """True when OpenRouter accepts the key. Network errors count as 'not validated' (False)."""
    return apikey.check(key, client=client).status in ("ok", "low_credits", "no_credits", "key_limit")


def save_key(key: str, path: Path | None = None, keychain_write=None) -> Path | str:
    """Keychain first (service "spacedive"); a 0600 .env file in the data folder when the Keychain refuses."""
    if path is None:
        where, _ = apikey.store(key, data=config.DATA, keychain_write=keychain_write)
        use_key_now(key)
        return "keychain" if where == "keychain" else Path(where)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [ln for ln in (path.read_text().splitlines() if path.exists() else []) if not ln.startswith("OPENROUTER_API_KEY=")]
    lines.append(f"OPENROUTER_API_KEY={key}")
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)
    use_key_now(key)
    return path


def use_key_now(key: str) -> None:
    """A key entered after spacedive/config.py ran: wire it up in this process the way config does at import."""
    os.environ["OPENROUTER_API_KEY"] = key
    if not os.environ.get("TYPESAFE_API_KEY") or os.environ.get("TYPESAFE_API_KEY") == config.TYPESAFE_API_KEY:
        os.environ["TYPESAFE_API_KEY"] = key
        os.environ.setdefault("TYPESAFE_URL", "https://openrouter.ai/api/v1/systemone")
        os.environ.setdefault("SPACEDIVE_MODEL", "typesafe/jev-1.13")
        config.TYPESAFE_API_KEY = key
        config.TYPESAFE_URL = os.environ["TYPESAFE_URL"]
        config.SPACEDIVE_MODEL = os.environ["SPACEDIVE_MODEL"]


# ------------------------------------------------------------------ macOS, behind one seam

def _q(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _osa(script: str, timeout: float = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)


def ask_key(message: str = "") -> str | None:
    """Hidden-input dialog. Returns the text, or None when the person cancels."""
    text = message or _t("Spacedive braucht einen OpenRouter-Schlüssel. Erstelle einen auf openrouter.ai/settings/keys und füge ihn hier ein. "
                         "Er bleibt auf diesem Mac (Schlüsselbund) und geht nur an OpenRouter.\n\nOhne Schlüssel: melde dich mit "
                         "deinem ChatGPT-Abo in der Codex CLI an (codex login) oder trage einen kostenlosen Gemini-Schlüssel in den "
                         "Einstellungen ein, dann Spacedive neu öffnen. Oder starte ohne: Sofort-Befehle (scrollen, Tabs, "
                         "Zoom, Tasten, Apps öffnen) brauchen kein Modell.",
                         "Spacedive needs an OpenRouter key. Make one at openrouter.ai/settings/keys and paste it here. "
                         "It stays on this Mac (Keychain) and goes only to OpenRouter.\n\nNo key? Sign in to the Codex CLI with "
                         "your ChatGPT plan (codex login) or add a free Gemini key in Settings, then open Spacedive again. "
                         "Or start without one: instant commands (scroll, tabs, zoom, keys, open apps) need no model.")
    title, cancel, go = (_t("Spacedive einrichten", "Set up Spacedive"), _t("Ohne Schlüssel starten", "Start without a key"),
                         _t("Weiter", "Continue"))
    try:
        r = _osa(f'text returned of (display dialog "{_q(text)}" with title "{_q(title)}" default answer "" with hidden answer '
                 f'buttons {{"{_q(cancel)}", "{_q(go)}"}} default button "{_q(go)}" cancel button "{_q(cancel)}" with icon note)')
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def notify(message: str) -> None:
    if os.environ.get("AUTODO_NOTIFY", os.environ.get("SPACEDIVE_NOTIFY", "1")) == "0":
        return
    try:
        _osa(f'display notification "{_q(message)}" with title "Spacedive"', timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def speak(text: str, kind: str = "fail") -> None:
    """One sentence in the Mac's voice for that language (does not wait).

    Follows spacedive/voice/talk.py when it is there (SPACEDIVE_TALK; "Ready" is chatter and stays a notification by
    default; never a basic, robotic macOS voice)."""
    if os.environ.get("SPACEDIVE_VOICE", "on") == "off":
        return
    try:
        from spacedive.voice import talk  # type: ignore[attr-defined]
    except ImportError:
        talk = None
    if talk is not None and not talk.allowed(kind):
        return
    try:
        from spacedive.voice.tts import say_voice_for

        name = say_voice_for(text)
    except Exception:  # noqa: BLE001
        name = ""
    if talk is not None and not talk.say_voice_ok(name):
        return
    try:
        subprocess.Popen(["/usr/bin/say", *(["-v", name] if name else []), text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def _dialog(text: str, buttons: list[str], default: str, title: str = "") -> str:
    """The pressed button ("" when closed some other way)."""
    title = title or _t("Spacedive einrichten", "Set up Spacedive")
    bl = ", ".join(f'"{_q(b)}"' for b in buttons)
    try:
        r = _osa(f'button returned of (display dialog "{_q(text)}" with title "{_q(title)}" buttons {{{bl}}} '
                 f'default button "{_q(default)}" with icon note)')
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _wait_dialog(text: str, buttons: list[str], default: str, until: Callable[[], bool], timeout: float = 600) -> str:
    """A dialog that closes by itself as soon as until() is true (then returns "auto")."""
    title = _t("Spacedive einrichten", "Set up Spacedive")
    bl = ", ".join(f'"{_q(b)}"' for b in buttons)
    script = (f'button returned of (display dialog "{_q(text)}" with title "{_q(title)}" buttons {{{bl}}} '
              f'default button "{_q(default)}" with icon note giving up after {int(timeout)})')
    try:
        p = subprocess.Popen(["osascript", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return ""
    end = time.time() + timeout
    while p.poll() is None and time.time() < end:
        if until():
            p.terminate()
            return "auto"
        time.sleep(0.5)
    out = (p.communicate(timeout=5)[0] or "").strip() if p.poll() is not None else ""
    if p.poll() is None:
        p.kill()
    return "auto" if until() else out


def _request(perm: str) -> None:
    """Let macOS put Spacedive in the list (its own small prompt may appear)."""
    try:
        if perm == "accessibility":
            from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt  # type: ignore

            AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        elif perm == "input_monitoring":
            import Quartz  # type: ignore

            Quartz.CGRequestListenEventAccess()
    except Exception:  # noqa: BLE001
        pass


def _bundle_path() -> str:
    try:
        from Foundation import NSBundle  # type: ignore

        p = str(NSBundle.mainBundle().bundlePath())
        return p if p.endswith(".app") else ""
    except Exception:  # noqa: BLE001
        return ""


def _relaunch() -> bool:
    """Start this app again in one second (a fresh process sees new permissions); this one then exits."""
    app = _bundle_path()
    if not app:
        return False
    subprocess.Popen(["/bin/sh", "-c", f'sleep 1; /usr/bin/open -n "{app}"'], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def _has(perm: str) -> bool:
    """One permission, read only (cheap enough to poll twice a second)."""
    try:
        if perm == "accessibility":
            from ApplicationServices import AXIsProcessTrusted  # type: ignore

            return bool(AXIsProcessTrusted())
        if perm == "input_monitoring":
            import Quartz  # type: ignore

            return bool(Quartz.CGPreflightListenEventAccess())
        if perm == "microphone":
            from AVFoundation import AVCaptureDevice, AVMediaTypeAudio  # type: ignore

            return int(AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)) == 3
        if perm == "speech":
            from Speech import SFSpeechRecognizer  # type: ignore

            return int(SFSpeechRecognizer.authorizationStatus()) == 3
    except Exception:  # noqa: BLE001
        return False
    return False


def _probe() -> dict:
    from spacedive import doctor

    return doctor.probe()


def _ask_mic_and_speech(perms: dict) -> dict:
    from spacedive import doctor

    return doctor.request({**perms, "input_monitoring": True, "accessibility": True}, wait_s=120)


def fresh_probe() -> dict | None:
    """The permissions as a brand-new process of this app sees them (`open -W -n -g <app> --args doctor --probe-json`,
    spacedive/doctor.probe_in_app). None outside the app or when it gave no answer."""
    app = _bundle_path()
    if not app or os.environ.get("SPACEDIVE_FRESH_PROBE", "on") == "off":
        return None
    try:
        from spacedive import doctor

        return doctor.probe_in_app(Path(app), timeout=20)
    except Exception:  # noqa: BLE001
        return None


def buddy_ok() -> bool:
    """The buddy binary is there: its SwiftUI onboarding window shows the switches instead of osascript dialogs."""
    if os.environ.get("SPACEDIVE_ONBOARDING", "1") == "0":
        return False
    try:
        from spacedive.pointer import buddy

        return buddy.Buddy().available
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Mac:
    """Everything the first start does to macOS. Tests pass fakes."""
    ask_key: Callable[[str], str | None] = ask_key
    notify: Callable[[str], None] = notify
    speak: Callable[..., None] = speak
    dialog: Callable[..., str] = _dialog
    wait_dialog: Callable[..., str] = _wait_dialog
    open_url: Callable[[str], object] = field(default=lambda url: subprocess.run(["/usr/bin/open", url], check=False))
    probe: Callable[[], dict] = _probe
    has: Callable[[str], bool] = _has
    request: Callable[[str], None] = _request
    ask_mic_and_speech: Callable[[dict], dict] = _ask_mic_and_speech
    relaunch: Callable[[], bool] = _relaunch
    fresh_probe: Callable[[], dict | None] = field(default=lambda: fresh_probe())
    buddy_ok: Callable[[], bool] = field(default=lambda: buddy_ok())
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    data: Path | None = None  # where setup-state.json / permissions.json go (None = config.DATA)
    client: httpx.Client | None = None
    keychain_write: Callable[[str], bool] | None = None
    zero_key: Callable[[], list[dict]] | None = None  # spacedive/brain/providers.describe (tests pass fakes)


# ------------------------------------------------------------------ 1. key

def ensure_key(mac: Mac) -> bool:
    """False when there is no usable key and the person cancelled."""
    from spacedive import local

    if local.enabled():
        return True
    client = mac.client or httpx.Client(timeout=6.0)
    st, _ = apikey.current(client=client)
    missing = st.status == "missing"
    if missing:
        ready = zero_key_ready(mac)
        if ready:  # the ChatGPT plan (Codex CLI) or a Gemini key answers instead (spacedive/brain/providers.py)
            mac.notify(_t(f"Spacedive startet ohne OpenRouter-Schlüssel und nutzt {ready}.",
                          f"Spacedive starts without an OpenRouter key and uses {ready}."))
            return True
        if mac.buddy_ok():
            # The onboarding window's model page offers the ChatGPT plan, a key, the demo and local mode. No dialog
            # in front of it: start now, instant commands work without a model (spacedive/brain/providers.no_model).
            mac.notify(no_model_notice())
            return True
    if st.status in apikey.NEEDS_NEW_KEY:
        message = "" if missing else st.message + "\n\n" + _t("Füge einen neuen Schlüssel ein.", "Paste a new key.")
        for _ in range(3):
            raw = mac.ask_key(message)
            if raw is None:
                if missing:  # "Start without a key": instant commands now, the rest says what to add
                    mac.notify(no_model_notice())
                    return True
                mac.notify(_t("Spacedive braucht einen OpenRouter-Schlüssel. Öffne Spacedive wieder, wenn du einen hast.",
                              "Spacedive needs an OpenRouter key. Open Spacedive again when you have one."))
                return False
            if not apikey.clean(raw):  # "Continue" with an empty field: ask again, not "no key found in .env or Keychain"
                message = _t("Das Feld war leer. Füge den Schlüssel ein (er beginnt mit sk-or-v1-).",
                             "The field was empty. Paste the key (it starts with sk-or-v1-).")
                continue
            st = apikey.check(raw, client=client)
            if st.status not in apikey.NEEDS_NEW_KEY:
                key = apikey.clean(raw)
                apikey.store(key, data=config.DATA, keychain_write=mac.keychain_write)
                use_key_now(key)
                break
            message = st.message + "\n\n" + _t("Versuch es noch einmal.", "Please try again.")
        else:
            mac.notify(_t("Der Schlüssel wurde nicht akzeptiert. Spacedive startet nicht.", "That key was not accepted. Spacedive does not start."))
            return False
    if st.status not in apikey.OK_STATES and st.status != "unchecked":  # no credits, limit, rate limit, offline: say it once, start anyway
        mac.notify(f"{st.message} {st.fix}".strip())
        mac.speak(spoken(st))
    elif st.status == "low_credits":
        mac.notify(f"{st.message} {st.fix}".strip())
    return True


def no_model_notice() -> str:
    """The one line shown when Spacedive starts with no model at all."""
    return _t("Spacedive läuft ohne Modell: Sofort-Befehle wie «scroll runter» oder «öffne Safari» gehen. Für mehr: "
              "codex login (ChatGPT-Abo) oder ein Schlüssel in den Einstellungen. Ausprobieren: spacedive demo",
              "Spacedive runs without a model: instant commands like \"scroll down\" or \"open Safari\" work. For more: "
              "codex login (ChatGPT plan) or a key in Settings. Try it: spacedive demo")


def zero_key_ready(mac: "Mac | None" = None) -> str:
    """The label of a ready alternative to an OpenRouter key ("ChatGPT plan (Codex CLI)", "Gemini key (free tier)"), or ""."""
    try:
        describe = getattr(mac, "zero_key", None)
        if describe is None:
            from spacedive.brain import providers

            describe = providers.describe
        return next((r["label"] for r in describe() if r["status"] == "ok"), "")
    except Exception:  # noqa: BLE001
        return ""


def spoken(st: apikey.KeyStatus) -> str:
    return {
        "no_credits": _t("Dein OpenRouter-Guthaben ist leer. Lade es auf openrouter.ai auf.", "Your OpenRouter account has no credits. Add some on openrouter.ai."),
        "key_limit": _t("Dein OpenRouter-Schlüssel hat sein Limit erreicht.", "Your OpenRouter key reached its spending limit."),
        "rate_limited": _t("OpenRouter bremst gerade. Versuch es in einer Minute.", "OpenRouter is rate limiting right now. Try again in a minute."),
        "server_error": _t("OpenRouter hat gerade ein Problem.", "OpenRouter has a problem right now."),
        "offline": _t("Ich komme nicht ins Internet. Prüfe die Verbindung.", "I can't reach the internet. Check the connection."),
    }.get(st.status, st.message)


# ------------------------------------------------------------------ 2. permissions

def required_missing(perms: dict) -> list[str]:
    """Switches that must be on. Screen Recording is optional (vision only): never in this list, never nagged."""
    out = [p for p in ("accessibility", "input_monitoring") if perms.get(p) is False]
    out += [p for p in ("microphone", "speech") if perms.get(p) in ("denied", "restricted")]
    return out


def granted(perms: dict, perm: str) -> bool:
    v = perms.get(perm)
    return v is True or v == "granted"


def save_permissions(perms: dict, data: Path | None = None) -> None:
    f = (data or config.DATA) / "runtime" / "permissions.json"
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M"), "app": _bundle_path(), "perms": perms}, indent=1))
    except OSError:
        pass


# What the first start remembers between launches (<data>/runtime/setup-state.json):
#   "asked":      {perm: "YYYY-MM-DD HH:MM"}  the person was already shown that switch (dialog or onboarding window)
#   "relaunched": epoch seconds of the last restart setup did itself
# A switch that is seen on is forgotten from "asked", so turning it off later asks once more.
RELAUNCH_WINDOW_S = 15 * 60  # one restart per 15 minutes: a second one in that window would be a loop
FRESH_EVERY_S = 4.0  # while a dialog waits: how often to ask a fresh process (each read starts the app hidden, ~1-2 s)
ONBOARDING_ENV = "SPACEDIVE_ONBOARDING_PAGE"  # set here, read by main._start_panel: open the onboarding window there


def state_path(data: Path | None = None) -> Path:
    return (data or config.DATA) / "runtime" / "setup-state.json"


def load_state(data: Path | None = None) -> dict:
    try:
        st = json.loads(state_path(data).read_text())
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(st: dict, data: Path | None = None) -> None:
    f = state_path(data)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(st, indent=1))
    except OSError:
        pass


def was_asked(st: dict, perm: str) -> bool:
    return perm in (st.get("asked") or {})


def mark_asked(st: dict, perms: list[str]) -> None:
    asked = dict(st.get("asked") or {})
    for p in perms:
        asked.setdefault(p, time.strftime("%Y-%m-%d %H:%M"))
    st["asked"] = asked


def forget_granted(st: dict, perms: dict) -> None:
    st["asked"] = {p: t for p, t in (st.get("asked") or {}).items() if not granted(perms, p)}


def may_relaunch(st: dict, now: float | None = None) -> bool:
    last = st.get("relaunched") or 0
    return (time.time() if now is None else now) - float(last) > RELAUNCH_WINDOW_S


def merge_fresh(perms: dict, fresh: dict | None) -> tuple[dict, list[str]]:
    """The in-process answers, corrected by what a brand-new process of the app sees.

    A long-running process can keep reading Accessibility / Input Monitoring as off after the switch went on (seen on
    a real Mac: about 100 dialogs while `doctor --probe-json` in a fresh process said both were on). A fresh "on" wins.
    Returns (merged, stale): stale = the switches this process still reads wrong."""
    if not fresh:
        return dict(perms), []
    out, stale = dict(perms), []
    for p in ("accessibility", "input_monitoring", "screen_recording"):
        if fresh.get(p) is True and perms.get(p) is not True:
            out[p] = True
            stale.append(p)
    for p in ("microphone", "speech"):
        if fresh.get(p) == "granted" and perms.get(p) != "granted":
            out[p] = "granted"
            stale.append(p)
    return out, stale


def _turned_on(mac: "Mac", perm: str) -> Callable[[], bool]:
    """The check a waiting dialog polls: this process's answer, and every FRESH_EVERY_S a fresh process's."""
    last = [-1e9]

    def check() -> bool:
        if mac.has(perm):
            return True
        now = mac.clock()
        if now - last[0] < FRESH_EVERY_S:
            return False
        last[0] = now
        fresh = mac.fresh_probe()
        return bool(fresh) and granted(fresh, perm)

    return check


def ensure_permissions(mac: Mac) -> str:
    """"ok" (start now) | "relaunch" (start again, a fresh process sees the switch) | "later" (the person said not now).

    Never loops: each switch is shown at most once per run, and a switch the person was already shown on an earlier
    launch is not shown again (a notification says what is off). "Granted" is decided by a fresh process of the app
    too, never only by this process's possibly stale answer. At most one restart per RELAUNCH_WINDOW_S. When the
    buddy can show the onboarding window, that window (live switches) replaces the dialogs."""
    st = load_state(mac.data)
    perms = mac.probe()
    if "not_asked" in (perms.get("microphone"), perms.get("speech")):
        perms = mac.ask_mic_and_speech(perms)  # macOS's own Allow / Don't Allow dialogs (macOS shows them once)
    stale: list[str] = []
    if required_missing(perms):
        perms, stale = merge_fresh(perms, mac.fresh_probe())
    missing = required_missing(perms)
    save_permissions(perms, mac.data)
    forget_granted(st, perms)
    if not missing:
        save_state(st, mac.data)
        return _maybe_relaunch(mac, st, [p for p in stale if p in ("accessibility", "input_monitoring")])
    new = [p for p in missing if not was_asked(st, p)]
    mark_asked(st, missing)
    save_state(st, mac.data)
    if mac.buddy_ok():
        # The SwiftUI onboarding window (Onboarding.swift) shows the switches live; main opens it once the buddy runs.
        if new:
            os.environ[ONBOARDING_ENV] = "permissions"
        else:
            _still_off(mac, missing)
        return "ok"
    if not new:
        _still_off(mac, missing)  # shown on an earlier launch: no dialog again
        return "ok"
    return _dialogs(mac, st, new, missing)


def _dialogs(mac: Mac, st: dict, ask: list[str], missing: list[str]) -> str:
    """The fallback without the buddy: one osascript dialog per switch, each at most once."""
    turned_on: list[str] = []
    later, done = _t("Später", "Later"), _t("Fertig", "Done")
    for i, perm in enumerate(ask, 1):
        rest = [name_of(p) for p in ask[i:]]
        steps = _t(f"Schritt {i} von {len(ask)}", f"Step {i} of {len(ask)}")
        after = (_t(" Danach: ", " Then: ") + ", ".join(rest) + ".") if rest else ""
        go = _t(f"{name_of(perm)} öffnen", f"Open {name_of(perm)}")
        text = _t(f"{steps}: Spacedive braucht {name_of(perm)}, {why_of(perm)}.{after}\n\n"
                  f"Klick auf «{go}», dann in der Liste Spacedive einschalten.",
                  f"{steps}: Spacedive needs {name_of(perm)}, {why_of(perm)}.{after}\n\n"
                  f"Click \"{go}\", then turn on Spacedive in the list.")
        if mac.dialog(text, [later, go], go) != go:
            return _later(mac, missing)
        mac.request(perm)
        mac.open_url(PANES[perm])
        wait = _t(f"Schalte Spacedive unter {name_of(perm)} ein. Nicht in der Liste? Klick auf +, wähle Spacedive im Ordner "
                  "Programme (in deinem Benutzerordner). Dieses Fenster schliesst sich von selbst.",
                  f"Turn on Spacedive under {name_of(perm)}. Not in the list? Click +, choose Spacedive in the Applications "
                  "folder (in your home folder). This window closes by itself.")
        r = mac.wait_dialog(wait, [later, done], done, until=_turned_on(mac, perm))
        if r not in ("auto", done):
            return _later(mac, missing)
        turned_on.append(perm)
    perms, stale = merge_fresh(mac.probe(), mac.fresh_probe())
    save_permissions(perms, mac.data)
    forget_granted(st, perms)
    save_state(st, mac.data)
    still = required_missing(perms)
    if still:
        _still_off(mac, still)  # no second round of dialogs: start, and say what is off
    need = {*stale} | ({"input_monitoring"} if "input_monitoring" in turned_on and "input_monitoring" not in still else set())
    return _maybe_relaunch(mac, st, sorted(need & {"accessibility", "input_monitoring"}))


def _maybe_relaunch(mac: Mac, st: dict, need: list[str]) -> str:
    """One restart so a fresh process gets the switches this one reads as off (the talk key's event tap above all).
    Not a second time within RELAUNCH_WINDOW_S: then this process starts as it is."""
    if not need or not may_relaunch(st, mac.wall()):
        return "ok"
    st["relaunched"] = mac.wall()
    st["relaunched_for"] = need
    save_state(st, mac.data)
    return "relaunch" if mac.relaunch() else "ok"


def _still_off(mac: Mac, missing: list[str]) -> None:
    mac.notify(_t(", ".join(name_of(p) for p in missing) + " ist noch aus. Einschalten: spacedive onboarding "
                  "(oder: spacedive doctor --fix).",
                  ", ".join(name_of(p) for p in missing) + " is still off. To turn it on: spacedive onboarding "
                  "(or: spacedive doctor --fix)."))


def on_buddy_permission(perm: str, on: bool, mac: "Mac | None" = None) -> str:
    """The onboarding window saw a switch flip (Onboarding.swift → {"event":"permission",…}). Remember it; after Input
    Monitoring, restart once (the talk key's tap is only made at start). Returns "relaunch" or ""."""
    if not on:
        return ""
    mac = mac or Mac()
    st = load_state(mac.data)
    forget_granted(st, {perm: True})
    save_state(st, mac.data)
    if perm != "input_monitoring":
        return ""
    if not may_relaunch(st, mac.wall()):
        return ""
    st["resume_onboarding"] = "permissions"  # the new process reopens the window where the person was
    return "relaunch" if _maybe_relaunch(mac, st, [perm]) == "relaunch" else ""


def resume_page(data: Path | None = None) -> str:
    """The onboarding page to reopen after setup's own restart ("" = none). Read once."""
    st = load_state(data)
    page = str(st.pop("resume_onboarding", "") or "")
    if page:
        save_state(st, data)
    return page


def _later(mac: Mac, missing: list[str]) -> str:
    mac.notify(_t("Spacedive läuft noch nicht: " + ", ".join(name_of(p) for p in missing) + " ist aus. Öffne Spacedive wieder, "
                  "wenn es eingeschaltet ist (oder: spacedive doctor --fix).",
                  "Spacedive is not running yet: " + ", ".join(name_of(p) for p in missing) + " is off. Open Spacedive again when "
                  "it is on (or run: spacedive doctor --fix)."))
    return "later"


# ------------------------------------------------------------------ 3. start at login, asked once

def ask_login_once(mac: Mac, data: Path | None = None) -> None:
    from spacedive import login

    marker = (data or config.DATA) / "runtime" / "login-asked"
    if marker.exists() or login.enabled():
        return
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(time.strftime("%Y-%m-%d"))
    except OSError:
        return
    no, yes = _t("Nicht jetzt", "Not now"), _t("Beim Anmelden starten", "Start at login")
    if mac.dialog(_t("Soll Spacedive starten, wenn du dich am Mac anmeldest? (Ändern: spacedive login on|off)",
                     "Start Spacedive when you log in to this Mac? (Change later: spacedive login on|off)"), [no, yes], yes) == yes:
        app = _bundle_path()
        if app:
            login.turn_on(Path(app))


# ------------------------------------------------------------------ run

def run(mac: Mac | None = None) -> bool:
    """Make Spacedive ready. False when it should not start now (no key, a switch still off, or restarting)."""
    mac = mac or Mac()
    if not ensure_key(mac):
        return False
    state = ensure_permissions(mac)
    if state != "ok":
        return False
    ask_login_once(mac)
    return True


def ready(mac: Mac | None = None) -> None:
    mac = mac or Mac()
    mac.notify(ready_text())
    mac.speak(ready_text(), kind="chatter")


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
