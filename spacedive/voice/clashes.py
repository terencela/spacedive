"""Who else answers to a talk key: macOS itself, a known app, or any app that registered the chord.

Read only. Nothing here changes a setting, presses a key or asks for a permission.

Three sources, best first:
  1. macOS's own shortcuts: com.apple.symbolichotkeys › AppleSymbolicHotKeys (Spotlight, Finder search, the keyboard
     switch, screenshots, Mission Control …), plus what the fn (Globe) key does (com.apple.HIToolbox › AppleFnUsageType).
  2. Known apps, from their own preference files: Grok (spotlight-settings.json), ChatGPT (KeyboardShortcuts in
     com.openai.chat), Raycast (raycastGlobalHotkey), Alfred (hotkey/prefs.plist), and a dictation app's
     own shortcut list where one is known.
     Only for an app that is installed or running; a missing value means the app's factory key.
  3. Any other app: Carbon's RegisterEventHotKey (Electron globalShortcut, KeyboardShortcuts, most menu bar apps) is
     asked to take the chord exclusively for an instant. "Already exists" (-9878) means another app holds it; the
     chord is let go at once. This finds the owner of no event-tap based shortcut (those are read from prefs above).

`owners(key)` lists who answers; `line(...)` says it in one sentence.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

# CGEventFlags bits (the same values com.apple.symbolichotkeys stores)
SHIFT, CONTROL, OPTION, COMMAND, FN = 0x20000, 0x40000, 0x80000, 0x100000, 0x800000
MODS = SHIFT | CONTROL | OPTION | COMMAND
SPACE = 49

# US key codes by name, for app preferences that store names (Electron accelerators)
_US = {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
       "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
       "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
       "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
       "space": 49, "return": 36, "enter": 36, "tab": 48, "backspace": 51, "delete": 117, "escape": 53, "esc": 53,
       "up": 126, "down": 125, "left": 123, "right": 124, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
       "plus": 24, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101,
       "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79,
       "f19": 80, "f20": 90}
KEY_NAMES = {49: "Space", 36: "Return", 48: "Tab", 51: "Delete", 117: "Fwd Delete", 53: "Esc", 126: "↑", 125: "↓",
             123: "←", 124: "→", 10: "§", 50: "`", 115: "Home", 119: "End", 116: "Page Up", 121: "Page Down",
             **{code: name.upper() for name, code in _US.items() if len(name) == 1 or name.startswith("f")}}
# keys that are modifiers on their own (a held talk key), with the name people know them by
MODIFIER_KEYS = {54: "Right ⌘", 55: "⌘", 56: "⇧", 57: "Caps Lock", 58: "⌥", 59: "⌃", 60: "Right ⇧", 61: "Right ⌥",
                 62: "Right ⌃", 63: "fn"}
_MOD_OF_KEY = {54: COMMAND, 55: COMMAND, 56: SHIFT, 60: SHIFT, 58: OPTION, 61: OPTION, 59: CONTROL, 62: CONTROL, 63: FN}


def mods_label(mods: int) -> str:
    return "".join(s for bit, s in ((FN, "fn "), (CONTROL, "⌃"), (OPTION, "⌥"), (SHIFT, "⇧"), (COMMAND, "⌘"))
                   if mods & bit)


@dataclass(frozen=True)
class Key:
    """A talk key: a chord (`code` with `mods`), or a modifier key held on its own (`held`, e.g. 61 right Option)."""
    code: int
    mods: int = 0
    held: bool = False

    @property
    def label(self) -> str:
        if self.held:
            return MODIFIER_KEYS.get(self.code, f"key {self.code}")
        return mods_label(self.mods) + KEY_NAMES.get(self.code, f"key {self.code}")

    def same(self, other: "Key") -> bool:
        if self.held or other.held:
            return self.held and other.held and self.code == other.code
        return self.code == other.code and (self.mods & (MODS | FN)) == (other.mods & (MODS | FN))


@dataclass(frozen=True)
class Owner:
    """Someone else who answers to a key: `who` ("Grok", "macOS", "" when unknown), `what` it does, where to change it."""
    who: str
    key: Key
    what: str = ""
    where: str = ""

    @property
    def is_macos(self) -> bool:
        return self.who == "macOS"


# ------------------------------------------------------------------ macOS

# AppleSymbolicHotKeys numbers people would recognise, with the factory chord of the ones that are on when the entry is
# absent (a Mac where nobody touched Keyboard Shortcuts). 60/61 only count with two or more keyboards (hotkey.py).
SYMBOLIC = {
    7: "moves focus to the menu bar", 8: "moves focus to the Dock", 9: "moves focus to the window",
    27: "switches windows", 28: "takes a screenshot", 29: "copies a screenshot", 30: "takes a screenshot",
    31: "copies a screenshot", 32: "opens Mission Control", 33: "shows the app's windows", 36: "shows the desktop",
    52: "hides the Dock", 60: "switches the keyboard", 61: "switches the keyboard", 64: "opens Spotlight",
    65: "searches in Finder", 79: "switches Spaces", 80: "switches Spaces", 81: "switches Spaces",
    82: "switches Spaces", 118: "switches to Desktop 1", 119: "switches to Desktop 2", 160: "opens Launchpad",
    162: "opens accessibility controls", 163: "opens Notification Center", 175: "turns on Do Not Disturb",
    184: "opens the screenshot tools", 222: "turns on Stage Manager",
}
FACTORY = {60: (SPACE, CONTROL), 61: (SPACE, CONTROL | OPTION), 64: (SPACE, COMMAND), 65: (SPACE, COMMAND | OPTION),
           27: (50, COMMAND), 28: (20, SHIFT | COMMAND), 29: (20, SHIFT | CONTROL | COMMAND), 30: (21, SHIFT | COMMAND),
           31: (21, SHIFT | CONTROL | COMMAND), 184: (23, SHIFT | COMMAND), 32: (126, CONTROL), 33: (125, CONTROL),
           79: (123, CONTROL), 81: (124, CONTROL)}
KEYBOARD_SWITCH = (60, 61)
SYSTEM_SHORTCUTS = "System Settings › Keyboard › Keyboard Shortcuts"
# AppleFnUsageType: 0 does nothing, 1 switches the keyboard, 2 shows Emoji & Symbols, 3 starts Dictation
FN_USES = {1: "switches the keyboard", 2: "opens Emoji & Symbols", 3: "starts Dictation"}


def _cf(key: str, domain: str):  # noqa: ANN202
    try:
        from CoreFoundation import CFPreferencesCopyAppValue  # type: ignore

        return CFPreferencesCopyAppValue(key, domain)
    except Exception:  # noqa: BLE001
        return None


def macos_owners(symbolic: dict | None, keyboards: int, fn_usage: int | None = None) -> list[Owner]:
    """Every live macOS shortcut. `symbolic`: AppleSymbolicHotKeys; `keyboards`: typing input sources."""
    out: list[Owner] = []
    seen: set[int] = set()
    for number, entry in (symbolic or {}).items():
        try:
            n = int(number)
        except (TypeError, ValueError):
            continue
        seen.add(n)
        try:
            if not int(entry.get("enabled", 0)):
                continue
            params = (entry.get("value") or {}).get("parameters") or []
            code, flags = int(params[1]), int(params[2])
        except (AttributeError, TypeError, ValueError, IndexError):
            if n not in FACTORY:
                continue
            code, flags = FACTORY[n]  # a shape we can't read: believe macOS still has its factory chord
        if code >= 0xFFFF or (n in KEYBOARD_SWITCH and keyboards < 2):
            continue
        out.append(Owner("macOS", Key(code, flags & (MODS | FN)), SYMBOLIC.get(n, "uses it"), SYSTEM_SHORTCUTS))
    for n, (code, flags) in FACTORY.items():
        if n not in seen and not (n in KEYBOARD_SWITCH and keyboards < 2):
            out.append(Owner("macOS", Key(code, flags), SYMBOLIC.get(n, "uses it"), SYSTEM_SHORTCUTS))
    if fn_usage in FN_USES:
        out.append(Owner("macOS", Key(63, held=True), FN_USES[fn_usage], "System Settings › Keyboard (Press 🌐 key to)"))
    return out


def read_macos() -> list[Owner]:
    from spacedive.voice import hotkey

    shortcuts, enabled = hotkey._read_input_prefs()
    fn = _cf("AppleFnUsageType", "com.apple.HIToolbox")
    try:
        fn = int(fn) if fn is not None else None
    except (TypeError, ValueError):
        fn = None
    return macos_owners(shortcuts, hotkey._typing_sources(enabled), fn)


# ------------------------------------------------------------------ apps, from their own preference files


def electron_key(accelerator: str) -> Key | None:
    """"Alt+Space" / "CommandOrControl+Shift+K" (Electron) → Key, on a Mac."""
    mods, code = 0, None
    for part in str(accelerator or "").replace(" ", "").split("+"):
        p = part.lower()
        if p in ("command", "cmd", "commandorcontrol", "cmdorctrl", "super", "meta"):
            mods |= COMMAND
        elif p in ("control", "ctrl"):
            mods |= CONTROL
        elif p in ("alt", "option"):
            mods |= OPTION
        elif p == "shift":
            mods |= SHIFT
        elif p in _US and code is None:
            code = _US[p]
        else:
            return None
    return Key(code, mods) if code is not None else None


def carbon_key(code: int, carbon_mods: int) -> Key:
    """Carbon modifier bits (cmdKey 0x100, shiftKey 0x200, optionKey 0x800, controlKey 0x1000) → Key."""
    mods = 0
    for bit, flag in ((0x100, COMMAND), (0x200, SHIFT), (0x800, OPTION), (0x1000, CONTROL)):
        if carbon_mods & bit:
            mods |= flag
    return Key(int(code), mods)


def word_key(value: str) -> Key | None:
    """Raycast's "Option-49" / "Command-Shift-49" → Key."""
    mods, code = 0, None
    for part in str(value or "").split("-"):
        p = part.strip().lower()
        flag = {"command": COMMAND, "cmd": COMMAND, "option": OPTION, "alt": OPTION, "control": CONTROL,
                "ctrl": CONTROL, "shift": SHIFT}.get(p)
        if flag:
            mods |= flag
        elif p.isdigit():
            code = int(p)
        else:
            return None
    return Key(code, mods) if code is not None else None


def keycode_list_key(combo: str) -> Key | None:
    """"49+63" (key codes joined by +, modifiers among them) → Key; "63" alone is fn held."""
    try:
        codes = [int(c) for c in str(combo).split("+") if c.strip()]
    except ValueError:
        return None
    plain = [c for c in codes if c not in _MOD_OF_KEY and c != 57]
    mods = 0
    for c in codes:
        mods |= _MOD_OF_KEY.get(c, 0)
    if not plain:
        return Key(codes[0], held=True) if len(codes) == 1 else None
    return Key(plain[0], mods) if len(plain) == 1 else None


@dataclass(frozen=True)
class App:
    name: str
    bundles: tuple[str, ...]  # bundle ids (running check)
    paths: tuple[str, ...]    # app bundles (installed check)
    read: Callable[["Reader"], list[Key] | None]  # None: nothing stored, use `factory`
    factory: tuple[Key, ...] = ()
    where: str = ""


class Reader:
    """Where app preferences are read from; tests point it at a folder and plain dicts."""

    def __init__(self, home: Path | None = None, defaults: Callable[[str, str], object] | None = None) -> None:
        self.home = Path(home) if home else Path.home()
        self.defaults = defaults or (lambda domain, key: _cf(key, domain))

    def json(self, rel: str) -> dict | None:
        try:
            data = json.loads((self.home / rel).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None


def _grok(r: Reader) -> list[Key] | None:
    s = r.json("Library/Application Support/Grok Bot/spotlight-settings.json")
    if s is None:
        return None
    if s.get("isEnabled") is False:
        return []
    key = electron_key(s.get("shortcut", ""))
    return [key] if key else []


def _chatgpt(r: Reader) -> list[Key] | None:
    raw = r.defaults("com.openai.chat", "KeyboardShortcuts_toggleLauncher")
    if raw is None:
        return None
    try:
        data = json.loads(str(raw))
        return [carbon_key(int(data["carbonKeyCode"]), int(data["carbonModifiers"]))]
    except (ValueError, TypeError, KeyError):
        return []  # "0" / false: turned off


def _raycast(r: Reader) -> list[Key] | None:
    raw = r.defaults("com.raycast.macos", "raycastGlobalHotkey")
    if raw is None:
        return None
    key = word_key(str(raw))
    return [key] if key else []


def _alfred(r: Reader) -> list[Key] | None:
    import glob
    import plistlib

    roots = [r.home / "Library/Application Support/Alfred/Alfred.alfredpreferences"]
    sync = r.defaults("com.runningwithcrayons.Alfred-Preferences", "syncfolder")
    if sync:
        roots.insert(0, Path(os.path.expanduser(str(sync))) / "Alfred.alfredpreferences")
    for root in roots:
        for p in sorted(glob.glob(str(root / "preferences/local/*/hotkey/prefs.plist"))):
            try:
                with open(p, "rb") as f:
                    d = plistlib.load(f)
                return [Key(int(d["key"]), int(d.get("mod", 0)) & MODS)]
            except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
                continue
    return None




APPS: tuple[App, ...] = (
    App("Grok", ("com.anysphere.sand",), ("Grok Bot.app",), _grok,
        (Key(SPACE, OPTION),), "Grok's settings"),
    App("ChatGPT", ("com.openai.chat",), ("ChatGPT Classic.app",), _chatgpt, (Key(SPACE, OPTION),), "ChatGPT's settings"),
    App("Raycast", ("com.raycast.macos",), ("Raycast.app",), _raycast, (Key(SPACE, OPTION),), "Raycast's settings"),
    App("Alfred", ("com.runningwithcrayons.Alfred",), ("Alfred 5.app", "Alfred 4.app", "Alfred.app"), _alfred,
        (Key(SPACE, OPTION),), "Alfred's settings"),
)


def _on_this_mac(bundles: tuple[str, ...]) -> bool | None:
    """Is one of these apps running or installed (Launch Services knows it)? None when AppKit can't be asked."""
    try:
        from AppKit import NSWorkspace  # type: ignore

        ws = NSWorkspace.sharedWorkspace()
        running = {str(a.bundleIdentifier()) for a in ws.runningApplications() if a.bundleIdentifier()}
        return bool(running & set(bundles)) or any(ws.URLForApplicationWithBundleIdentifier_(b) for b in bundles)
    except Exception:  # noqa: BLE001
        return None


def app_owners(reader: Reader | None = None, present: Callable[[App], bool] | None = None,
               apps: Iterable[App] = APPS) -> list[Owner]:
    """Shortcuts of the known apps on this Mac (installed or running)."""
    reader = reader or Reader()
    if present is None:
        dirs = (Path("/Applications"), reader.home / "Applications")

        def present(app: App) -> bool:  # noqa: F811
            known = _on_this_mac(app.bundles)
            return known if known is not None else any((d / p).exists() for d in dirs for p in app.paths)

    out: list[Owner] = []
    for app in apps:
        if not present(app):
            continue
        try:
            keys = app.read(reader)
        except Exception:  # noqa: BLE001  (a strange preference file never breaks Settings)
            keys = None
        for k in (list(app.factory) if keys is None else keys):
            out.append(Owner(app.name, k, "", app.where))
    return out


# ------------------------------------------------------------------ any app: a Carbon hotkey already registered

EXISTS = -9878  # eventHotKeyExistsErr
F_KEYS = frozenset({122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90})


def carbon_mods(mods: int) -> int:
    return sum(c for flag, c in ((COMMAND, 0x100), (SHIFT, 0x200), (OPTION, 0x800), (CONTROL, 0x1000)) if mods & flag)


def held_by_another_app(key: Key) -> bool | None:
    """True when another app registered this chord with RegisterEventHotKey; None when it can't be asked."""
    if key.held or not (key.mods & (CONTROL | OPTION | COMMAND) or key.code in F_KEYS):
        return None  # a modifier held alone, or a plain key: no app registers those as a hotkey
    try:
        import ctypes

        carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")

        class HotKeyID(ctypes.Structure):
            _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

        carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
        carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, HotKeyID, ctypes.c_void_p,
                                               ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        carbon.RegisterEventHotKey.restype = ctypes.c_int32
        carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        ref = ctypes.c_void_p()
        status = carbon.RegisterEventHotKey(key.code, carbon_mods(key.mods), HotKeyID(0x53505344, 1),  # 'SPSD'
                                            carbon.GetApplicationEventTarget(), 1, ctypes.byref(ref))  # exclusive
        if ref.value:
            carbon.UnregisterEventHotKey(ref)
        return status == EXISTS
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ putting it together


class Scan:
    """One look at this Mac: macOS shortcuts, the known apps, and (optionally) the Carbon question."""

    def __init__(self, macos: list[Owner] | None = None, apps: list[Owner] | None = None,
                 probe: Callable[[Key], bool | None] | None = None) -> None:
        self.macos = read_macos() if macos is None else macos
        self.apps = app_owners() if apps is None else apps
        self.probe = probe

    def owners(self, key: Key) -> list[Owner]:
        found = [o for o in self.macos + self.apps if o.key.same(key)]
        if not any(not o.is_macos for o in found) and self.probe is not None and self.probe(key):
            found.append(Owner("", key))  # some other app registered it
        seen, out = set(), []
        for o in found:
            if (o.who, o.what) not in seen:
                seen.add((o.who, o.what))
                out.append(o)
        return out


def _names(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def line(key: Key, owners: list[Owner]) -> str:
    """One plain sentence, "" when nobody else answers."""
    if not owners:
        return ""
    label = key.label
    mac = next((o for o in owners if o.is_macos), None)
    apps = list(dict.fromkeys(o.who for o in owners if not o.is_macos and o.who))
    if mac is not None:
        return f"macOS also uses {label}: it {mac.what}. Pick another key or change it in {mac.where}."
    if apps:
        verb = "uses" if len(apps) == 1 else "use"
        where = f"in {apps[0]}" if len(apps) == 1 else "there"
        return f"{_names(apps)} also {verb} {label}. Pick another key or change it {where}."
    return f"Another app also uses {label}. Pick another key."
