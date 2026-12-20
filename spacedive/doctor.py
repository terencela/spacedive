"""`spacedive doctor`: is this Mac ready? Read-only unless --fix.

    spacedive doctor            what is missing, and exactly what to click
    spacedive doctor --fix      also asks for a missing key and opens the right System Settings pages
    spacedive doctor --json     the same as JSON
    spacedive doctor --offline  skip the one OpenRouter call that checks the key
    spacedive doctor --no-app   check this terminal's permissions instead of asking Spacedive.app

macOS gives permissions to the app that runs Spacedive, not to "Spacedive" in general. Started with `spacedive`
(or a double-click), that app is Spacedive.app. So the doctor starts Spacedive.app hidden for a second and asks it
for its own permission state (it only reads; nothing is requested). Without the app it reads this terminal's.
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import httpx

KEY_URL = "https://openrouter.ai/api/v1/key"
OUR_BUNDLE_IDS = ("app.spacedive", "app.autodo")
PANES = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "input_monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "camera": "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera",
    "speech": "x-apple.systempreferences:com.apple.preference.security?Privacy_SpeechRecognition",
    "screen_recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
}
AUTOMATION_TARGETS = {"Notes": "com.apple.Notes", "Reminders": "com.apple.reminders", "Calendar": "com.apple.iCal"}
TERMINALS = {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code", "WarpTerminal": "Warp", "ghostty": "Ghostty"}


@dataclass
class Check:
    id: str
    label: str
    status: str  # ok | missing | later (macOS asks on first use) | optional (not needed to start) | unknown
    detail: str = ""
    fix: str = ""
    required: bool = True


# ------------------------------------------------------------------ where Spacedive lives

def home() -> Path:
    h = os.environ.get("SPACEDIVE_HOME") or os.environ.get("AUTODO_HOME") or os.environ.get("SPACEDIVE_HOME")
    return Path(h) if h else Path.home() / "Library" / "Application Support" / "Spacedive"


def app_candidates() -> list[Path]:
    env = os.environ.get("SPACEDIVE_APP") or os.environ.get("AUTODO_APP")
    if env:
        return [Path(env)]
    h = Path.home()
    return [h / "Applications/Spacedive.app", Path("/Applications/Spacedive.app"), h / "Applications/Spacedive.app", Path("/Applications/Spacedive.app")]


def bundle_info(app: Path) -> dict:
    try:
        with open(app / "Contents" / "Info.plist", "rb") as f:
            return plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return {}


def our_bundle_ids() -> tuple[str, ...]:
    """OUR_BUNDLE_IDS, plus SPACEDIVE_BUNDLE_ID when install-app.sh was told to build under another id (test installs)."""
    extra = os.environ.get("SPACEDIVE_BUNDLE_ID", "").strip()
    return OUR_BUNDLE_IDS + ((extra,) if extra and extra not in OUR_BUNDLE_IDS else ())


def find_app() -> Path | None:
    """The first installed app whose launcher is ours (it understands `doctor --probe-json`)."""
    for app in app_candidates():
        if bundle_info(app).get("CFBundleIdentifier") in our_bundle_ids():
            return app
    return None


def app_data_home(app: Path) -> Path:
    """The launcher keeps user data in ~/Library/Application Support/<executable name> (SPACEDIVE_HOME overrides)."""
    if os.environ.get("SPACEDIVE_HOME"):
        return Path(os.environ["SPACEDIVE_HOME"])
    name = bundle_info(app).get("CFBundleExecutable") or app.stem
    return Path.home() / "Library" / "Application Support" / name


def inside_our_app() -> str:
    """The app's name when this process runs inside an app that declares speech use, else ""."""
    try:
        from Foundation import NSBundle  # type: ignore

        b = NSBundle.mainBundle()
        if b.objectForInfoDictionaryKey_("NSSpeechRecognitionUsageDescription") is not None:
            return str(b.bundlePath().lastPathComponent())
    except Exception:
        pass
    return ""


# ------------------------------------------------------------------ read-only permission probe (this process)

def _automation_status(bundle_id: str) -> str:
    """AEDeterminePermissionToAutomateTarget with askUserIfNeeded=false: reads, never asks."""
    try:
        cs = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreServices.framework/CoreServices")

        class AEDesc(ctypes.Structure):
            _fields_ = [("descriptorType", ctypes.c_uint32), ("dataHandle", ctypes.c_void_p)]

        def fcc(s: str) -> int:
            return struct.unpack(">I", s.encode())[0]

        cs.AECreateDesc.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(AEDesc)]
        cs.AEDeterminePermissionToAutomateTarget.argtypes = [ctypes.POINTER(AEDesc), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_bool]
        cs.AEDeterminePermissionToAutomateTarget.restype = ctypes.c_int32
        cs.AEDisposeDesc.argtypes = [ctypes.POINTER(AEDesc)]
        d, b = AEDesc(), bundle_id.encode()
        if cs.AECreateDesc(fcc("bund"), b, len(b), ctypes.byref(d)) != 0:
            return "unknown"
        try:
            r = cs.AEDeterminePermissionToAutomateTarget(ctypes.byref(d), fcc("****"), fcc("****"), False)
        finally:
            cs.AEDisposeDesc(ctypes.byref(d))
    except Exception:
        return "unknown"
    return {0: "granted", -1743: "denied", -1744: "not_asked", -600: "not_running"}.get(r, "unknown")


def probe() -> dict:
    """This process's permissions. Only status reads: no prompt, no System Settings."""
    out: dict = {}
    try:
        from ApplicationServices import AXIsProcessTrusted  # type: ignore

        out["accessibility"] = bool(AXIsProcessTrusted())
    except Exception:
        out["accessibility"] = None
    try:
        import Quartz  # type: ignore

        out["input_monitoring"] = bool(Quartz.CGPreflightListenEventAccess())
        out["screen_recording"] = bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        out["input_monitoring"] = out.get("input_monitoring")
        out["screen_recording"] = None
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio  # type: ignore

        out["microphone"] = {0: "not_asked", 1: "restricted", 2: "denied", 3: "granted"}.get(
            int(AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)), "unknown")
    except Exception:
        out["microphone"] = "unknown"
    try:
        from Speech import SFSpeechRecognizer  # type: ignore

        out["speech"] = {0: "not_asked", 1: "denied", 2: "restricted", 3: "granted"}.get(int(SFSpeechRecognizer.authorizationStatus()), "unknown")
    except Exception:
        out["speech"] = "unknown"
    out["on_device_speech"] = None
    if inside_our_app():  # a recognizer is only made inside the app (plain Python without a speech usage text gets killed)
        try:
            from spacedive.voice.live_speech import make_recognizer

            r = make_recognizer()  # the listening language (SPACEDIVE_LANG), as Spacedive listens
            out["on_device_speech"] = bool(r is not None and r.supportsOnDeviceRecognition())
        except Exception:
            pass
    out["automation"] = {name: _automation_status(bid) for name, bid in AUTOMATION_TARGETS.items()}
    return out


def request(perms: dict, wait_s: float = 120) -> dict:
    """--fix, inside the app: let macOS ask for what is missing. Each prompt names the app and adds it to the list in
    System Settings (Accessibility and Input Monitoring then only need the switch turned on).
    Only what the free path needs: Microphone, Accessibility, Input Monitoring. Never Speech Recognition (optional
    live text), Camera or Automation: those are asked the first time they are used, if ever."""
    done: list[str] = []
    try:
        if perms.get("microphone") == "not_asked":
            from AVFoundation import AVCaptureDevice, AVMediaTypeAudio  # type: ignore

            AVCaptureDevice.requestAccessForMediaType_completionHandler_(AVMediaTypeAudio, lambda ok: done.append("microphone"))
        else:
            done.append("microphone")
        from Foundation import NSDate, NSRunLoop  # type: ignore

        end = time.time() + wait_s
        while not done and time.time() < end:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.25))
        if perms.get("input_monitoring") is False:
            import Quartz  # type: ignore

            Quartz.CGRequestListenEventAccess()
        if perms.get("accessibility") is False:
            from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt  # type: ignore

            AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
    except Exception as e:  # never crash the fix run on an API difference between macOS versions
        print(f"request: {e}", file=sys.stderr)
    return probe()


def probe_in_app(app: Path, run: Callable = subprocess.run, timeout: float = 45, mode: str = "--probe-json") -> dict | None:
    """Start the app (hidden for a read) with `doctor --probe-json` and read its answer. None when it gave none.
    mode="--request" lets the app ask macOS for what is missing (only from --fix)."""
    with tempfile.TemporaryDirectory() as tmp:
        outf = Path(tmp) / "probe.txt"
        outf.touch()
        hidden = ["-g"] if mode == "--probe-json" else []
        try:
            run(["/usr/bin/open", "-W", "-n", *hidden, "--stdout", str(outf), "--stderr", str(outf), str(app), "--args", "doctor", mode],
                capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return parse_probe(outf.read_text(errors="replace"))


def parse_probe(text: str) -> dict | None:
    for line in reversed(text.splitlines()):
        if line.startswith("PROBE "):
            try:
                return json.loads(line[6:])
            except ValueError:
                return None
    return None


# ------------------------------------------------------------------ the key

def find_key(keychain_read: Callable[[], str] | None = None, code: Path | None = None) -> tuple[str, str]:
    """(key, where it came from), in the order Spacedive uses (spacedive/apikey.py): shell environment, data folder .env,
    code folder .env, Keychain."""
    from spacedive import apikey

    res = apikey.resolve(data=home(), code=code, keychain_read=keychain_read)
    if not res.source:
        return "", ""
    return res.key, _source_label(res.source)


def _source_label(src) -> str:
    return {"environment": "environment (OPENROUTER_API_KEY)", "keychain": 'Keychain (service "spacedive")'}.get(
        src.where, src.label.replace("the file ", "file "))


def validate_key(key: str, client: httpx.Client | None = None) -> str:
    """ok | invalid | no_credits | key_limit | unreachable. Free requests (key info, credits), no tokens spent.
    A key without credits or over its own limit is not "ok": every command would fail with HTTP 402.
    Details: key_status()."""
    from spacedive import apikey

    st = apikey.check(key, client=client)
    if st.status in apikey.OK_STATES:
        return "ok"
    if st.status in ("no_credits", "key_limit"):
        return st.status
    return "invalid" if st.status in apikey.NEEDS_NEW_KEY else "unreachable"


def key_status_check(st, notes: list[str] | None = None) -> Check:
    """A full spacedive.apikey.KeyStatus as a doctor line (no credits, limits and rate limits get their own words)."""
    from spacedive import apikey

    who = f"{apikey.ENV} from {st.source}: " if st.masked else ""  # the name only, never any part of the value
    if st.status in apikey.OK_STATES:
        c = Check("key", "OpenRouter key", "ok", who + st.message, st.fix)
    elif st.status == "unchecked":
        c = Check("key", "OpenRouter key", "ok", who + st.message)
    elif st.status in ("offline", "rate_limited", "server_error"):
        c = Check("key", "OpenRouter key", "unknown", who + st.message, st.fix)
    else:  # missing, malformed, invalid, no_credits, key_limit: Spacedive cannot work
        c = Check("key", "OpenRouter key", "missing", who + st.message, st.fix)
    if notes:
        c.detail += "  Note: " + " ".join(notes)
    return c


ALTERNATIVES = ("No OpenRouter key? Two ways to start without one: your ChatGPT plan through the Codex CLI "
                "(install it, then run: codex login), or a free Gemini key (aistudio.google.com/apikey, then: "
                "spacedive settings key gemini). Or try it with no key at all: spacedive demo")


def zero_key_checks(key: Check, no_key: bool, describe: Callable[[], list[dict]] | None = None) -> list[Check]:
    """The alternatives to an OpenRouter key (spacedive/brain/providers.py): the ChatGPT plan (Codex CLI) and a Gemini key.
    Always listed. With no OpenRouter key at all (`no_key`) but one of them ready, the key line turns optional and
    Spacedive starts; with none ready, the key line's fix names them."""
    try:
        from spacedive.brain import providers

        rows = (describe or providers.describe)()
    except Exception as e:  # noqa: BLE001
        return [Check("zero_key", "Without a key (ChatGPT plan, Gemini)", "unknown", str(e)[:120], required=False)]
    out = [Check(f"zero_key_{r['id']}", f"Instead of a key: {r['label']}", "ok" if r["status"] == "ok" else "optional",
                 r.get("detail", ""), r.get("fix", ""), required=False) for r in rows]
    ready = [r for r in rows if r["status"] == "ok"]
    if no_key and ready:
        key.status, key.required = "optional", False
        key.detail = f"none; Spacedive uses {ready[0]['label']} instead"
        key.fix = "An OpenRouter key (openrouter.ai/settings/keys) is faster: spacedive doctor --fix"
    elif no_key:
        key.fix = (key.fix + "  " if key.fix else "") + ALTERNATIVES
    return out


def mask(key: str) -> str:
    return f"{key[:6]}…{key[-4:]}" if len(key) > 12 else "…"


def key_check(key: str, source: str, validity: str | None) -> Check:
    if not key:
        return Check("key", "OpenRouter key", "missing", "none found (environment, .env or Keychain)",
                     "Get a key at https://openrouter.ai/keys, then run: spacedive doctor --fix  (stores it in the Keychain)")
    if validity == "invalid":
        return Check("key", "OpenRouter key", "missing", f"OPENROUTER_API_KEY from {source} was refused by OpenRouter",
                     "Make a new key at https://openrouter.ai/keys, then run: spacedive doctor --fix")
    if validity == "unreachable":
        return Check("key", "OpenRouter key", "unknown", f"OPENROUTER_API_KEY from {source}; could not reach openrouter.ai to check it",
                     "Check the internet connection, then run spacedive doctor again.")
    return Check("key", "OpenRouter key", "ok", f"OPENROUTER_API_KEY from {source}" + ("" if validity else " (not checked: --offline)"))


# ------------------------------------------------------------------ turn the probe into checks with exact clicks

def _pane_name(macos_major: int, which: str) -> str:
    if which == "screen_recording":
        return "Screen & System Audio Recording" if macos_major >= 15 else "Screen Recording"
    return {"accessibility": "Accessibility", "input_monitoring": "Input Monitoring", "microphone": "Microphone",
            "speech": "Speech Recognition", "automation": "Automation", "camera": "Camera"}[which]


def evaluate(perms: dict, holder: str, macos_major: int, app_path: str = "", vision: bool | None = None) -> list[Check]:
    where = lambda w: f"System Settings > Privacy & Security > {_pane_name(macos_major, w)}"  # noqa: E731
    add = f" Not in the list? Click +, choose {app_path or holder}, then turn it on." if app_path else ""
    out = []
    for pid, label, extra in (("accessibility", "Accessibility (click and type for you)", ""),
                              ("input_monitoring", "Input Monitoring (the talk key)", " Then quit Spacedive (menu bar > Quit) and start it again.")):
        v = perms.get(pid)
        if v is True:
            out.append(Check(pid, label, "ok", holder))
        elif v is None:
            out.append(Check(pid, label, "unknown", f"could not read it for {holder}"))
        else:
            out.append(Check(pid, label, "missing", f"not on for {holder}", f"{where(pid)}: turn on {holder}.{add}{extra}"))
    v = perms.get("microphone")
    if v == "granted":
        out.append(Check("microphone", "Microphone", "ok", holder))
    elif v == "not_asked":
        out.append(Check("microphone", "Microphone", "later", f"{holder} has not asked yet",
                         "Start Spacedive, hold ⌃Space and speak once. Click Allow when macOS asks for Microphone."))
    elif v in ("denied", "restricted"):
        hint = " (blocked by a device profile: ask whoever manages this Mac)" if v == "restricted" else ""
        out.append(Check("microphone", "Microphone", "missing", f"{v} for {holder}{hint}", f"{where('microphone')}: turn on {holder}."))
    else:
        out.append(Check("microphone", "Microphone", "unknown", f"could not read it for {holder}"))
    out.append(speech_check(perms.get("speech"), holder, where("speech")))
    v = perms.get("screen_recording")
    if vision is None:
        from spacedive.brain import multimodal

        vision = multimodal.mode() != "off"
    # One rule with setup and onboarding (setup.required_missing): Screen Recording is optional. With vision on
    # (SPACEDIVE_VISION=auto, the default) it lets Spacedive see canvases, games and grids; without it Spacedive works
    # from the window's text. Only read here (CGPreflightScreenCaptureAccess); never requested.
    if vision:
        label = "Screen Recording (optional: vision sees canvases, games, timelines, grids)"
        note = "off for {}; Spacedive works from the window's text, but is blind to canvases, games and grids"
    else:
        label = "Screen Recording (optional: questions about what is on screen)"
        note = "off for {}; Spacedive still works from the window's text"
    if v is True:
        out.append(Check("screen_recording", label, "ok", holder, required=False))
    else:
        out.append(Check("screen_recording", label, "optional", note.format(holder),
                         f"{where('screen_recording')}: turn on {holder}.{add} Then quit Spacedive (menu bar > Quit) and start it again.",
                         required=False))
    for app, st in (perms.get("automation") or {}).items():
        label = f"Automation: {app} (optional)"
        if st == "granted":
            out.append(Check(f"automation_{app.lower()}", label, "ok", holder, required=False))
        elif st == "denied":
            out.append(Check(f"automation_{app.lower()}", label, "optional", f"{holder} was refused control of {app}",
                             f"{where('automation')} > {holder}: turn on {app}.", required=False))
        elif st == "not_asked":
            out.append(Check(f"automation_{app.lower()}", label, "later", "macOS asks the first time Spacedive uses it",
                             f"Ask Spacedive to use {app} once; click OK when macOS asks \"{holder} wants to control {app}\".", required=False))
        else:
            out.append(Check(f"automation_{app.lower()}", label, "unknown", f"{app} is not running, so macOS cannot say", required=False))
    return out


def local_checks(st: dict, on_device_speech: bool | None = None) -> list[Check]:
    """Local only (SPACEDIVE_LOCAL=1): server reachable, models there, speech on-device. Read-only: nothing is pulled."""
    if not st["enabled"]:
        detail = "off; models run hosted (OpenRouter)"
        if st["reachable"]:
            detail += f"; a local server answers at {st['base']}"
        return [Check("local", "Local only", "optional", detail, "Turn on: spacedive --local  (or SPACEDIVE_LOCAL=1 in .env)", required=False)]
    out = []
    if not st["local_base"]:
        out.append(Check("local", "Local only: model server", "missing", f"{st['base']} is not on this Mac",
                         "Set SPACEDIVE_LOCAL_BASE_URL to a server on this Mac, e.g. http://127.0.0.1:11434/v1"))
    elif not st["reachable"] and st.get("found"):
        other = st["found"][0]
        out.append(Check("local", "Local only: model server", "missing",
                         f"nothing answers at {st['base']}, but a model server answers at {other['base']}",
                         f"To use it: SPACEDIVE_LOCAL_BASE_URL={other['base']}"))
    elif not st["reachable"]:
        out.append(Check("local", "Local only: model server", "missing", f"nothing answers at {st['base']}",
                         "Start Ollama (open the Ollama app, or run: ollama serve)"))
    else:
        out.append(Check("local", "Local only: model server", "ok", st["base"]))
    from spacedive.local import has_model

    for cid, label, name, required in (("local_model", "Local only: text model", st["model"], True),
                                        ("local_vision", "Local only: vision model", st["vision_model"], False)):
        if not name and cid == "local_vision" and st.get("text_sees"):
            out.append(Check(cid, label, "ok", f"{st['model']} (the text model reads images too)", required=False))
        elif not name:
            out.append(Check(cid, label, "optional", "none; screen questions use the Accessibility text only",
                             "For screenshots: SPACEDIVE_LOCAL_VISION_MODEL=gemma4", required=False))
        elif cid == "local_vision" and st.get("vision_sees") is False:
            out.append(Check(cid, label, "missing", f"{name} can't read images",
                             "Pick a model that reads images, e.g. SPACEDIVE_LOCAL_VISION_MODEL=gemma4", required=False))
        elif not st["reachable"]:
            there = has_model(name, st["models"])
            out.append(Check(cid, label, "unknown" if there else "missing",
                             f"{name} {'is downloaded' if there else 'not found in Ollama'}; server not running",
                             "" if there else f"Run: ollama pull {name}", required=required))
        elif has_model(name, st["models"]):
            out.append(Check(cid, label, "ok", name, required=required))
        else:
            out.append(Check(cid, label, "missing", f"{name} is not installed", f"Run: ollama pull {name}", required=required))
    out.append(Check("local_web", "Local only: websites", "optional", "on (SPACEDIVE_LOCAL_WEB=1)" if st["web"] else
                     "off: browser, web search and web-service routes are hidden", required=False))
    if on_device_speech is True:
        out.append(Check("local_speech", "Local only: speech on this Mac", "ok", "Apple recognizes speech on-device"))
    elif on_device_speech is False:
        out.append(Check("local_speech", "Local only: speech on this Mac", "missing",
                         "on-device recognition is not available for this language, so Spacedive will not listen",
                         "System Settings > Keyboard > Dictation: add the language, wait for its download"))
    else:
        out.append(Check("local_speech", "Local only: speech on this Mac", "unknown", "checked inside Spacedive.app only",
                         required=False))
    return out


def local_status() -> dict:
    """local.status() plus what the server says the models can do (does the vision model, or the text model, read images)."""
    from spacedive import local

    st = local.status()
    if st["enabled"] and st["reachable"]:
        try:
            if st["vision_model"]:
                caps = local.capabilities(st["vision_model"])
                st["vision_sees"] = None if caps is None else "vision" in caps
            else:
                caps = local.capabilities(st["model"])
                st["text_sees"] = bool(caps and "vision" in caps)
        except Exception:  # noqa: BLE001
            pass
    return st


def buddy_check(root: Path, has_swiftc: bool) -> Check:
    from spacedive.pointer.buddy import stale_sources

    b = root / "bin" / "spacedive-buddy"
    if b.exists() and os.access(b, os.X_OK):
        newer = stale_sources(b, root / "apps" / "mac" / "buddy")
        if not newer:
            return Check("buddy", "Buddy cursor (optional)", "ok", str(b), required=False)
        fix = (f"Run: {root}/apps/mac/scripts/build-buddy.sh" if has_swiftc
               else "Install Xcode Command Line Tools (xcode-select --install), then run: " + f"{root}/apps/mac/scripts/build-buddy.sh")
        return Check("buddy", "Buddy cursor (optional)", "optional",
                     f"out of date: {', '.join(newer[:3])} changed since it was built, so pointing and marks can fail",
                     fix, required=False)
    fix = (f"Run: {root}/apps/mac/scripts/build-buddy.sh" if has_swiftc
           else "Install Xcode Command Line Tools (xcode-select --install), then run: " + f"{root}/apps/mac/scripts/build-buddy.sh")
    return Check("buddy", "Buddy cursor (optional)", "optional", "not built; Spacedive uses a plain pointer instead", fix, required=False)


def browser_check(which: Callable[[str], str | None] = shutil.which) -> Check:
    p = which("agent-browser") or (str(Path.home() / ".local/bin/agent-browser") if (Path.home() / ".local/bin/agent-browser").exists() else None)
    if p:
        return Check("agent_browser", "agent-browser (optional: website tasks)", "ok", p, required=False)
    return Check("agent_browser", "agent-browser (optional: website tasks)", "optional", "not installed; website tasks use the screen instead",
                 "npm install -g agent-browser && agent-browser install", required=False)


def app_check(app: Path | None, data: Path | None) -> Check:
    if app is None:
        return Check("app", "Spacedive.app (holds the permissions)", "missing", "not found in ~/Applications or /Applications",
                     "Run the installer again: curl -fsSL https://raw.githubusercontent.com/terencela/spacedive/main/install.sh | sh")
    if data is not None and not (data / "runtime" / "paths").exists():
        return Check("app", "Spacedive.app (holds the permissions)", "missing", f"{app} is there but not set up",
                     "Run the installer again (it sets up Python), or double-click the app once.")
    return Check("app", "Spacedive.app (holds the permissions)", "ok", str(app))


def voice_check(langs: list[str] | None = None, engines: list[str] | None = None,
                say_voice: Callable[[str], str | None] | None = None) -> Check:
    """Spoken replies. Spacedive never talks with a robotic (basic) macOS voice: when that is all there is for a
    language, its replies only show as captions. Lists `say -v ?` only (no sound, no permission)."""
    from spacedive import lang as jlang
    from spacedive.voice import talk, tts

    label = "Voice for spoken answers (optional)"
    if talk.mode() == "off":
        return Check("voice", label, "ok", "spoken replies are off (SPACEDIVE_TALK=off)", required=False)
    if langs is None:
        langs = list(dict.fromkeys(["en", tts.norm_lang(jlang.current()) or "en"]))
    engines = tts.chain() if engines is None else engines
    say_voice = say_voice or tts.say_voice_for_lang
    good, robotic = [], []
    for code in langs:
        eng = next((e for e in engines if e != "say" and tts.supports(e, code)), None)
        if eng:
            good.append(f"{code}: {eng}")
            continue
        v = say_voice(code) or ""
        if v and talk.say_voice_ok(v):
            good.append(f"{code}: {v}")
        else:
            robotic.append(code)
    if not robotic:
        return Check("voice", label, "ok", ", ".join(good), required=False)
    names = {"en": "English", "de": "German", "fr": "French", "it": "Italian", "es": "Spanish", "pt": "Portuguese"}
    which = " and ".join(names.get(c, c) for c in robotic)
    has_kokoro_lang = any(c == "en" or c in tts.KOKORO_BY_LANG for c in robotic)
    fix = (f"Download a Premium voice: System Settings > Accessibility > Spoken Content > System voice > "
           f"Manage Voices, pick {'an' if which[:1] in 'AEIOU' else 'a'} {which} voice marked Premium (or Enhanced). "
           + ("Or get the free on-device voice: spacedive voice install kokoro. " if has_kokoro_lang else
              "Or get a free on-device voice: spacedive voice install piper. ")
           + "See every option: spacedive voice")
    return Check("voice", label, "optional",
                 f"only robotic macOS voices for {which}: those answers show as captions, not speech", fix, required=False)


# ------------------------------------------------------------------ run

def speech_check(st: str | None, holder: str, where: str) -> Check:
    """Speech Recognition (optional: your words live in the pill). Never asked: the talk key's clip is turned into text
    by the model provider, Apple's speech only adds live text when it is already allowed. Never "missing"."""
    label = "Speech Recognition (optional: live text while you hold the talk key)"
    if st == "granted":
        return Check("speech", label, "ok", holder, required=False)
    if st in ("denied", "restricted"):
        hint = " (blocked by a device profile)" if st == "restricted" else ""
        return Check("speech", label, "optional", f"{st} for {holder}{hint}; your words still turn into text after you let go",
                     f"{where}: turn on {holder}.", required=False)
    if st == "not_asked":
        return Check("speech", label, "optional", "not asked; not needed, your words turn into text after you let go",
                     required=False)
    return Check("speech", label, "unknown", f"could not read it for {holder}", required=False)




def gather(offline: bool = False, use_app: bool = True, run: Callable = subprocess.run, client: httpx.Client | None = None,
           keychain_read: Callable[[], str] | None = None) -> tuple[list[Check], str, Path | None]:
    from spacedive import config, local

    checks: list[Check] = []
    if local.enabled():  # no key needed, and no request to OpenRouter
        checks.append(Check("key", "OpenRouter key", "optional", "not used in local mode", required=False))
    else:
        from spacedive import apikey

        st, res = apikey.current(offline=offline, client=client, for_app=not inside_our_app(), data=home(), keychain_read=keychain_read)
        if st.source:
            st.source = _source_label(res.app_source if not inside_our_app() and res.app_source else res.source)
        checks.append(key_status_check(st, res.notes))
        checks += zero_key_checks(checks[-1], no_key=st.status == "missing")
        ek, esrc = apikey.eleven_key()
        if ek:
            el = apikey.check_elevenlabs(ek, client=None) if not offline else apikey.KeyStatus("unchecked", "not checked: --offline")
            checks.append(Check("elevenlabs", "ElevenLabs key (optional: nicer voice)", "ok" if el.status in ("ok", "unchecked") else "optional",
                                f"ELEVENLABS_API_KEY from {esrc}: {el.message}" if el.masked else el.message, el.fix, required=False))

    me = inside_our_app()
    app = None if me else find_app()
    macos = int((platform.mac_ver()[0] or "0").split(".")[0] or 0)
    if me:
        holder, perms, app_path = me, probe(), ""
    else:
        data = app_data_home(app) if app else None
        checks.append(app_check(app, data))
        perms = None
        if app and use_app and checks[-1].status == "ok":
            perms = probe_in_app(app, run)
            if perms is None:
                checks.append(Check("probe", "Permission check inside the app", "unknown",
                                    f"{app.name} did not answer; showing this terminal's permissions instead",
                                    f"Start it once by double-clicking {app} and see what macOS asks.", required=False))
        if perms is not None:
            holder, app_path = app.stem, str(app)
            _remember_perms(perms, data)
        else:
            term = TERMINALS.get(os.environ.get("TERM_PROGRAM", ""), os.environ.get("TERM_PROGRAM") or "this terminal")
            holder, perms, app_path = term, probe(), ""
    checks += evaluate(perms, holder, macos, app_path)
    checks += local_checks(local_status(), (perms or {}).get("on_device_speech"))
    if not me:
        checks.append(signing_check(app))
    checks.append(mode_check())
    checks.append(buddy_check(config.ROOT, bool(shutil.which("swiftc")) and _clt()))
    try:  # holds that recorded only zeros (spacedive/voice/mic_health.py), noted by the app in its data folder
        from spacedive.voice import mic_health

        checks.append(mic_health.doctor_check(None if me else (app_data_home(app) if app else None)))
    except Exception as e:  # noqa: BLE001
        checks.append(Check("mic_signal", "Microphone signal", "unknown", str(e)[:120], required=False))
    checks.append(browser_check())
    try:
        checks.append(voice_check())
    except Exception as e:  # noqa: BLE001
        checks.append(Check("voice", "Voice for spoken answers (optional)", "unknown", str(e)[:120], required=False))
    return checks, holder, app


def _remember_perms(perms: dict, data: Path | None) -> None:
    """The app's permissions as just read, for `spacedive status` (which never starts the app)."""
    try:
        from spacedive import setup

        setup.save_permissions(perms, data)
    except Exception:  # noqa: BLE001
        pass


def _clt() -> bool:
    try:
        return subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# ------------------------------------------------------------------ keys by name, signing, mode, the fix list

KEY_NAMES = (("OPENROUTER_API_KEY", "openrouter", "the model (required)"),
             ("ELEVENLABS_API_KEY", "elevenlabs", "a nicer voice (optional)"),
             ("GEMINI_API_KEY", "gemini", "Live mode (optional)"))


def key_names(environ: dict | None = None, env_file: dict | None = None,
              keychain_read: Callable[[str], str] | None = None) -> list[str]:
    """Which keys Spacedive can see and where: names only, never a value or any part of one."""
    from spacedive import settings

    environ = os.environ if environ is None else environ
    env_file = settings.read_env() if env_file is None else env_file
    if keychain_read is None:
        from spacedive import keychain

        keychain_read = (lambda account: keychain.read(account=account)) if keychain.enabled() else (lambda account: "")
    out = []
    for name, account, what in KEY_NAMES:
        where = []
        if (environ.get(name) or "").strip():
            where.append("environment")
        if (env_file.get(name) or "").strip():
            where.append(f"{_tilde(settings.env_path())}")
        try:
            if keychain_read(account):
                where.append(f'Keychain (service "spacedive", account "{account}")')
        except Exception:  # noqa: BLE001
            pass
        out.append(f"  {name:<20} {'found in ' + ', '.join(where) if where else 'missing'}  ({what})")
    return out


def _tilde(p) -> str:
    s, h = str(p), str(Path.home())
    return "~" + s[len(h):] if s.startswith(h + "/") else s


def signing_check(app: Path | None) -> Check:
    """Ad-hoc signed apps lose their permissions on every rebuild; the stable local identity keeps them."""
    label = "App signature (keeps permissions across rebuilds)"
    if app is None:
        return Check("signing", label, "optional", "no app found", required=False)
    try:
        signed = (app / "Contents" / "Resources" / "signed-with").read_text().strip()
    except OSError:
        signed = "adhoc"
    if signed.startswith("stable:"):
        return Check("signing", label, "ok", "stable local identity: a rebuild keeps the permissions", required=False)
    return Check("signing", label, "optional", "ad-hoc: every rebuild drops Accessibility, Input Monitoring and Microphone",
                 f"Rebuild once with the stable identity (asks for the permissions one last time): "
                 f"sh apps/mac/app/install-app.sh '{app}'  (or apps/mac/app/build.sh --stable)", required=False)


def mode_check() -> Check:
    from spacedive.act import run_mode

    m = run_mode.current()
    return Check("mode", "Mode", "ok", run_mode.label(m) + "  (Settings > Mode, or spacedive settings set mode drive|background|dry_run)",
                 required=False)


def to_fix(checks: list[Check]) -> list[str]:
    """What is missing, in plain words, each with its fix (and the System Settings page to open). Empty: all good."""
    out = []
    for c in checks:
        if c.status != "missing" or not c.fix:
            continue
        pane = c.id if c.id in PANES else ("automation" if c.id.startswith("automation_") else "")
        line = f"{c.label.split(' (')[0]} is off: {c.fix}"
        if pane:
            line += f"  Open it: open '{PANES[pane]}'"
        if c.id == "key":
            line += "  To try it first without a key: spacedive demo"
        out.append(line)
    return out


MARK = {"ok": "ok     ", "missing": "MISSING", "later": "later  ", "optional": "-      ", "unknown": "?      "}


def render(checks: list[Check], holder: str, keys: list[str] | None = None) -> str:
    lines = [f"Spacedive doctor (permissions belong to: {holder})", ""]
    for c in checks:
        lines.append(f"  {MARK.get(c.status, c.status)}  {c.label}" + (f": {c.detail}" if c.detail else ""))
        if c.fix and c.status != "ok":
            lines.append(f"             -> {c.fix}")
    if keys:
        lines += ["", "Keys (names only, values are never shown):", *keys]
    bad = [c for c in checks if c.required and c.status == "missing"]
    fixes = to_fix(checks)
    if fixes:
        lines += ["", f"To fix ({len(fixes)}):", *(f"  {i}. {f}" for i, f in enumerate(fixes, 1))]
    lines += ["", "Ready. Start it with: spacedive   (or try a safe dry run: spacedive --dry-run \"open my Downloads\")"
              if not bad else f"{len(bad)} thing(s) to fix before Spacedive works (see To fix above).",
              "Nothing was changed. `spacedive doctor --fix` asks for a missing key and opens the right System Settings pages."]
    return "\n".join(lines)


def ready(checks: list[Check]) -> bool:
    return not any(c.required and c.status == "missing" for c in checks)


def fix(checks: list[Check], opener: Callable[[str], object] | None = None, ask_key: Callable[[], str] | None = None,
        store_key: Callable[[str], object] | None = None, client: httpx.Client | None = None, out=print,
        app: Path | None = None, run: Callable = subprocess.run, holder: str = "", macos_major: int = 14) -> list[Check]:
    """--fix: ask for the key (terminal, hidden); let the app ask macOS for its permissions; then open the System
    Settings page for each required permission that is still off. Returns the checks after the fix."""
    opener = opener or (lambda url: subprocess.run(["/usr/bin/open", url], check=False))
    for c in checks:
        if c.id == "key" and c.status == "missing" and not any(w in c.detail for w in ("no credits", "spending limit")):
            import getpass

            from spacedive import apikey

            key = apikey.clean((ask_key or (lambda: getpass.getpass("OpenRouter key (https://openrouter.ai/settings/keys, input hidden): ")))())
            if not key:
                out("  key: skipped")
                continue
            st = apikey.check(key, client=client)
            if st.status in apikey.NEEDS_NEW_KEY:
                out(f"  key: {st.message} Nothing stored.")
                continue
            from spacedive import setup

            where = (store_key or setup.save_key)(key)
            out(f"  key: stored in {'the Keychain' if where == 'keychain' else where}. {st.message} {st.fix}".rstrip())
        elif c.id == "buddy" and c.status == "optional" and "build-buddy.sh" in c.fix and not c.fix.startswith("Install"):
            out("  buddy: building")
            subprocess.run([c.fix.split("Run: ", 1)[1]], check=False)
    perm_ids = {"accessibility", "input_monitoring", "microphone"}  # what --request asks; never Speech, Camera, Automation
    if app is not None and any(c.id in perm_ids and c.status in ("missing", "later") for c in checks):
        out(f"  asking macOS for {app.stem}'s permissions: answer the dialogs that appear (up to 2 minutes)")
        perms = probe_in_app(app, run, timeout=150, mode="--request")
        if perms is not None:
            byid = {c.id: c for c in evaluate(perms, holder or app.stem, macos_major, str(app))}
            checks = [byid.get(c.id, c) if c.id in perm_ids else c for c in checks]
    opened = set()
    for c in checks:
        pane = c.id if c.id in PANES else ("automation" if c.id.startswith("automation_") else "")
        if not pane or pane in opened:
            continue
        if c.status == "missing" and c.fix.startswith("System Settings"):
            opened.add(pane)
            out(f"  opening System Settings: {c.label} -> {c.fix}")
            opener(PANES[pane])
    return checks


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    if "--probe-json" in args:  # inside the app: report this process's permissions
        print("PROBE " + json.dumps(probe()), flush=True)
        return 0
    if "--request" in args:  # inside the app, from --fix: let macOS ask
        print("PROBE " + json.dumps(request(probe())), flush=True)
        return 0
    checks, holder, app = gather(offline="--offline" in args, use_app="--no-app" not in args)
    if "--json" in args:
        print(json.dumps({"holder": holder, "ready": ready(checks), "checks": [asdict(c) for c in checks]}, indent=2))
    else:
        try:
            names = key_names()
        except Exception:  # noqa: BLE001
            names = None
        print(render(checks, holder, names))
    if "--fix" in args:
        print("")
        macos = int((platform.mac_ver()[0] or "0").split(".")[0] or 0)
        checks = fix(checks, app=app if (app and holder == app.stem) else None, holder=holder, macos_major=macos)
        if ask := [c for c in checks if c.status == "later" and c.required]:
            print("  " + ask[0].fix)
    return 0 if ready(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
