"""Global push-to-talk hotkeys.

Everyday mode: hold the key immediately left of 1. Swiss ISO sends keycode 10
(kVK_ISO_Section). ANSI sends keycode 50 (kVK_ANSI_Grave). Both are real
keyDown events, no Fn. Release to finish. That key is consumed so it does not
type. Fn (dictation apps), Option, Option-Space, F-keys, media keys, Command,
Control, and Shift pass through. F8 is not the gesture. No hidutil, no Caps
Lock remap, no setup.sh.

Legacy Caps Lock → F18 path remains for `--hold` only; the everyday launcher does not use it.
Needs Accessibility (or Input Monitoring) permission for Spacedive.
"""
from __future__ import annotations

import queue
import subprocess
import threading
import time
from typing import Callable

CAPS_SRC = 0x700000039   # HID usage: Caps Lock
F18_DST = 0x70000006D    # HID usage: F18
F18_KEYCODE = 79         # macOS virtual keycode for F18
# Key immediately left of 1. Real keyDown on either Mac layout. No Fn.
ISO_SECTION = 10         # kVK_ISO_Section — Swiss ISO, the § key
ANSI_GRAVE = 50          # kVK_ANSI_Grave — ANSI, the ` key
LISTEN_KEYCODES = frozenset({ISO_SECTION, ANSI_GRAVE})  # union, for reference only


def keyboard_layout() -> str:
    """'ISO', 'ANSI' or 'JIS' for the current Mac keyboard ('' if unknown)."""
    try:
        import ctypes
        carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
        carbon.LMGetKbdType.restype = ctypes.c_uint8
        carbon.KBGetLayoutType.restype = ctypes.c_uint32
        carbon.KBGetLayoutType.argtypes = [ctypes.c_int16]
        return carbon.KBGetLayoutType(carbon.LMGetKbdType()).to_bytes(4, "big").decode().strip()
    except Exception:
        return ""


def talk_keycodes(layout: str | None = None) -> frozenset[int]:
    """The one key left of 1. On ISO Macs (Swiss) that key is keycode 10 (§) and
    keycode 50 is the < key next to left Shift, so listening to both would also
    swallow <. ANSI/JIS: the key left of 1 is keycode 50."""
    layout = keyboard_layout() if layout is None else layout
    if layout == "ISO":
        return frozenset({ISO_SECTION})
    if layout in ("ANSI", "JIS"):
        return frozenset({ANSI_GRAVE})
    return LISTEN_KEYCODES
HOLD_LABEL = "key left of 1"

# Settings > Talk key (SPACEDIVE_TALK_KEY): section (default, the key left of 1) | right_option | fn | f5 |
# key:<keycode>[:<modifier flags>] (a recorded shortcut). Modifier keys arrive as flagsChanged events: right Option
# (61), fn (63), right Command (54, key:54) and right Control (62, key:62) can be held on their own.
F5_KEYCODE = 96
FN_KEYCODE = 63
FLAG_OPTION = 0x80000        # kCGEventFlagMaskAlternate (either Option key)
FLAG_FN = 0x800000           # kCGEventFlagMaskSecondaryFn
LEFT_OPTION_BIT = 0x20       # NX_DEVICELALTKEYMASK: which Option key is down
RIGHT_OPTION_BIT = 0x40      # NX_DEVICERALTKEYMASK
FLAG_COMMAND_ = 0x100000     # kCGEventFlagMaskCommand (FLAG_COMMAND below, for the chord)
FLAG_CONTROL_ = 0x40000      # kCGEventFlagMaskControl
ESC_KEYCODE = 53             # never a talk key: Esc stops tasks (and ⌃⌥Esc), the tap would swallow it
MODIFIER_MASK = 0x1E0000     # shift | control | option | command
MODIFIER_KEYS = {61: FLAG_OPTION, FN_KEYCODE: FLAG_FN, 54: FLAG_COMMAND_, 62: FLAG_CONTROL_}
# The device bits that say which of the two keys is down: (this key, its twin on the other side).
_DEVICE_BITS = {61: (RIGHT_OPTION_BIT, LEFT_OPTION_BIT), 54: (0x10, 0x08), 62: (0x2000, 0x01)}
HELD_LABELS = {61: "Right ⌥", FN_KEYCODE: "fn", 54: "Right ⌘", 62: "Right ⌃"}


class TalkKey:
    """Which key starts listening: keycodes, the flag a modifier key sets, the modifiers a shortcut needs."""

    def __init__(self, keycodes: frozenset[int], flag: int = 0, mods: int = 0, name: str = "section") -> None:
        self.keycodes, self.flag, self.mods, self.name = keycodes, flag, mods, name

    @property
    def is_modifier(self) -> bool:
        return self.flag != 0

    def matches_down(self, keycode: int, flags: int) -> bool:
        return keycode in self.keycodes and (not self.mods or (flags & MODIFIER_MASK) == self.mods)


def talk_key(value: str | None = None, layout: str | None = None) -> TalkKey:
    import os

    v = (os.environ.get("SPACEDIVE_TALK_KEY", "") if value is None else value).strip().lower()
    if v == "right_option":
        return TalkKey(frozenset({61}), FLAG_OPTION, name=v)
    if v == "fn":
        return TalkKey(frozenset({FN_KEYCODE}), FLAG_FN, name=v)
    if v == "f5":
        return TalkKey(frozenset({F5_KEYCODE}), name=v)
    if v.startswith("key:"):
        parts = v.split(":")
        try:
            code = int(parts[1])
            mods = int(parts[2]) & MODIFIER_MASK if len(parts) > 2 else 0
        except (IndexError, ValueError):
            code = -1
        if 0 <= code < 256 and code != ESC_KEYCODE:
            return TalkKey(frozenset({code}), MODIFIER_KEYS.get(code, 0), mods if code not in MODIFIER_KEYS else 0, v)
    return TalkKey(talk_keycodes(layout), name="section")


# ------------------------------------------------------------------ the chord: hold ⌃Space to talk
#
# Besides the talk key a held chord talks too, ⌃Space by default: easy to find on any keyboard. The catch is a Mac
# with two or more keyboards (Swiss German and U.S., or a Pinyin input next to a layout): macOS then flips between
# them on ⌃Space, and the chord would change the keyboard instead of reaching us. detect_layout_clash() reads the two
# preferences that decide this; "auto" listens on ⌃⇧Space on such a Mac.
#
# SPACEDIVE_TALK_COMBO: auto (default) | ctrl_space | ctrl_shift_space | off
SPACE_KEYCODE = 49
FLAG_SHIFT = 0x20000         # kCGEventFlagMaskShift
FLAG_CONTROL = 0x40000       # kCGEventFlagMaskControl
FLAG_COMMAND = 0x100000      # kCGEventFlagMaskCommand
COMBOS = {"ctrl_space": FLAG_CONTROL, "ctrl_shift_space": FLAG_CONTROL | FLAG_SHIFT}
COMBO_CHOICES = ("auto", "ctrl_space", "ctrl_shift_space", "off")

# macOS numbers its own shortcuts in com.apple.symbolichotkeys › AppleSymbolicHotKeys. Two of them move between
# keyboards: 60, "Select the previous input source" (⌃Space when new), and 61, "Select next source in Input menu"
# (⌃⌥Space). An entry holds {"enabled": 0|1, "value": {"parameters": [character, keycode, modifier flags]}}. On a Mac
# where nobody ever touched Keyboard Shortcuts › Input Sources the entry is simply absent, and the factory chord works.
_KEYBOARD_SWITCHES = {"60": (SPACE_KEYCODE, FLAG_CONTROL), "61": (SPACE_KEYCODE, FLAG_CONTROL | FLAG_OPTION)}
# Entries of com.apple.HIToolbox › AppleEnabledInputSources that type text and so take part in the switching. The
# rest are helpers every Mac carries (the emoji viewer, the accent pop-up) and never switched to.
_TYPING_KINDS = frozenset({"Keyboard Layout", "Keyboard Input Method", "Input Mode"})

InputPrefs = tuple["dict | None", "list | None"]


def mods_label(mods: int) -> str:
    """⌃⌥⇧⌘ in Apple's order for the modifier bits of a chord."""
    return "".join(sym for bit, sym in ((FLAG_CONTROL, "⌃"), (FLAG_OPTION, "⌥"), (FLAG_SHIFT, "⇧"), (FLAG_COMMAND, "⌘"))
                   if mods & bit)


def chord_label(keycode: int, mods: int) -> str:
    from spacedive.voice.clashes import KEY_NAMES

    return mods_label(mods) + KEY_NAMES.get(keycode, f"key {keycode}")


def key_label(value: str | None = None) -> str:
    """The talk key setting as people read it: §, Right ⌥, fn, F5, Right ⌘, ⌥Space, F19."""
    key = talk_key(value)
    if key.name == "section":
        return "§" if ISO_SECTION in key.keycodes else "`"
    code = next(iter(key.keycodes))
    if key.is_modifier:
        return HELD_LABELS.get(code, f"key {code}")
    return chord_label(code, key.mods)


class LayoutClash:
    """Whether macOS would take a chord to switch keyboards, and the plain words for it. Truthy when it would."""

    def __init__(self, chord: tuple[int, int], keyboards: int, switch_chords: frozenset[tuple[int, int]]) -> None:
        self.chord, self.keyboards, self.switch_chords = chord, keyboards, switch_chords

    def __bool__(self) -> bool:
        return self.keyboards >= 2 and self.chord in self.switch_chords

    def talk_key_line(self) -> str:
        """Said under the talk key when the recorded shortcut is the one macOS switches keyboards with."""
        return (f"Your Mac switches keyboards with {self.label}, so holding it may change the keyboard instead of "
                f"talking. Record another talk key.")

    @property
    def label(self) -> str:
        return chord_label(*self.chord)

    def moved_line(self) -> str:
        """Said when "auto" listens on ⌃⇧Space instead."""
        return f"Your Mac switches keyboards with {self.label}, so Spacedive listens on {chord_label(SPACE_KEYCODE, COMBOS['ctrl_shift_space'])}."

    def kept_line(self) -> str:
        """Said when the person chose this chord anyway."""
        return (f"Your Mac switches keyboards with {self.label}, so holding it may change the keyboard instead of "
                f"talking. Pick {chord_label(SPACE_KEYCODE, COMBOS['ctrl_shift_space'])} or Off.")


def _switch_chords(shortcuts: dict | None) -> frozenset[tuple[int, int]]:
    """The keyboard-switch chords that are live, as (keycode, modifier bits)."""
    live: set[tuple[int, int]] = set()
    for number, factory in _KEYBOARD_SWITCHES.items():
        entry = (shortcuts or {}).get(number)
        if entry is None:  # never customised: the factory chord is on
            live.add(factory)
            continue
        try:
            on = int(entry.get("enabled", 0)) != 0
            params = (entry.get("value") or {}).get("parameters") or []
            chord = (int(params[1]), int(params[2]) & MODIFIER_MASK) if len(params) > 2 else factory
        except (AttributeError, TypeError, ValueError, IndexError):
            on, chord = True, factory  # a shape we can't read: believe macOS still has it, so we step aside
        if on:
            live.add(chord)
    return frozenset(live)


def _typing_sources(enabled: list | None) -> int:
    kinds = (src.get("InputSourceKind") if isinstance(src, dict) else None for src in enabled or [])
    return sum(1 for kind in kinds if kind in _TYPING_KINDS)


def _read_input_prefs() -> InputPrefs:
    """The two preference values, read only; (None, None) when they can't be read (no PyObjC, not a Mac)."""
    try:
        from CoreFoundation import CFPreferencesCopyAppValue  # type: ignore

        return (CFPreferencesCopyAppValue("AppleSymbolicHotKeys", "com.apple.symbolichotkeys"),
                CFPreferencesCopyAppValue("AppleEnabledInputSources", "com.apple.HIToolbox"))
    except Exception:  # noqa: BLE001
        return None, None


def detect_layout_clash(keycode: int = SPACE_KEYCODE, mods: int = FLAG_CONTROL,
                        prefs: InputPrefs | None = None) -> LayoutClash:
    """Would macOS switch keyboards on this chord instead of letting it through? `prefs` (symbolic hotkeys, enabled
    input sources) lets tests pass plain dicts; unreadable sources count as one keyboard, the usual Mac."""
    shortcuts, enabled = _read_input_prefs() if prefs is None else prefs
    return LayoutClash((keycode, mods & MODIFIER_MASK), _typing_sources(enabled), _switch_chords(shortcuts))


def combo_key(value: str | None = None, *, prefs: InputPrefs | None = None,
              main: TalkKey | None = None) -> TalkKey | None:
    """The held chord that also talks, or None (off, or the same keys as the main talk key)."""
    import os

    v = (os.environ.get("SPACEDIVE_TALK_COMBO", "") if value is None else value).strip().lower() or "auto"
    if v in ("off", "0", "no", "none", "false"):
        return None
    if v not in COMBOS:  # auto: ⌃Space unless this Mac switches keyboards with it, or a known app uses it
        v = "ctrl_shift_space" if detect_layout_clash(prefs=prefs) or _apps_on(SPACE_KEYCODE, FLAG_CONTROL, prefs) \
            else "ctrl_space"
    key = TalkKey(frozenset({SPACE_KEYCODE}), mods=COMBOS[v], name=v)
    if main is not None and not main.is_modifier and SPACE_KEYCODE in main.keycodes and main.mods in (0, key.mods):
        return None  # the main talk key already is this chord (a recorded bare Space catches it too)
    return key


def _apps_on(keycode: int, mods: int, prefs: InputPrefs | None) -> list[str]:
    """Known apps on this Mac that use this chord, from their own preference files (read only). A test that passes
    `prefs` describes a whole Mac, so then no real app is read."""
    if prefs is not None:
        return []
    try:
        from spacedive.voice import clashes

        key = clashes.Key(keycode, mods)
        return list(dict.fromkeys(o.who for o in clashes.app_owners() if o.key.same(key)))
    except Exception:  # noqa: BLE001
        return []


def combo_note(value: str | None = None, prefs: InputPrefs | None = None) -> str:
    """One line for Settings under the chord: why auto moved to ⌃⇧Space, or that a chosen chord also switches
    keyboards here. "" when nothing needs saying."""
    import os

    v = (os.environ.get("SPACEDIVE_TALK_COMBO", "") if value is None else value).strip().lower() or "auto"
    key = combo_key(v, prefs=prefs)
    if key is None:
        return ""
    if v not in COMBOS:
        clash = detect_layout_clash(prefs=prefs)
        if clash:
            return clash.moved_line()
        apps = _apps_on(SPACE_KEYCODE, FLAG_CONTROL, prefs)
        if apps and key.mods != FLAG_CONTROL:
            who = apps[0] if len(apps) == 1 else ", ".join(apps[:-1]) + " and " + apps[-1]
            return (f"{who} {'uses' if len(apps) == 1 else 'use'} ⌃Space, so Spacedive listens on "
                    f"{chord_label(SPACE_KEYCODE, key.mods)}.")
        return ""
    clash = detect_layout_clash(SPACE_KEYCODE, key.mods, prefs)
    return clash.kept_line() if clash else ""


def talk_key_note(value: str | None = None, prefs: InputPrefs | None = None) -> str:
    """The same check for the talk key itself: a recorded chord (⌃Space, ⌃⌥Space) that macOS uses to switch keyboards
    on this Mac gets a line; "" otherwise."""
    key = talk_key(value)
    if key.is_modifier or not key.mods:
        return ""
    clash = detect_layout_clash(next(iter(key.keycodes)), key.mods, prefs)
    return clash.talk_key_line() if clash else ""


def clash_keys(key: TalkKey) -> list:
    """The talk key as clashes.Key values (the key left of 1 may be two key codes)."""
    from spacedive.voice import clashes

    if key.is_modifier:
        return [clashes.Key(code, held=True) for code in sorted(key.keycodes)]
    return [clashes.Key(code, key.mods) for code in sorted(key.keycodes)]


# What one click switches to when a talk key clashes: the first of these nobody else uses.
_TALK_KEY_FIXES = ("section", "right_option", "f5")
_COMBO_FIXES = ("ctrl_shift_space", "off")


def talk_notes(values: dict[str, str] | None = None, scan=None, prefs: InputPrefs | None = None) -> dict:  # noqa: ANN001
    """For Settings and onboarding: per setting ("talk_key", "talk_combo") the key's label, one plain line when
    someone else also answers to it, and a one-click fix {"value", "label"} to a key nobody else uses (None when
    there is no clash, or no free key).

    `values`: the settings (default: the saved ones); `scan`: a clashes.Scan (default: this Mac, with the Carbon
    question); `prefs`: the keyboard preferences (tests)."""
    from spacedive.voice import clashes

    if values is None:
        from spacedive import settings

        values = settings.current()
    scan = scan or clashes.Scan(probe=clashes.held_by_another_app)

    def owners(key: TalkKey | None) -> list:
        found: list = []
        for k in clash_keys(key) if key is not None else []:
            found += [o for o in scan.owners(k) if o not in found]
        return found

    def overlaps(a: TalkKey, b: TalkKey | None) -> bool:
        return b is not None and bool(a.keycodes & b.keycodes) and a.mods == b.mods

    tk_value, combo_value = values.get("talk_key", "section"), values.get("talk_combo", "auto")
    main = talk_key(tk_value)
    combo = combo_key(combo_value, prefs=prefs, main=main)

    main_owners = owners(main)
    main_line = clashes.line(clash_keys(main)[0], main_owners) if main_owners else talk_key_note(tk_value, prefs)
    main_fix = None
    if main_line:
        for c in _TALK_KEY_FIXES:
            k = talk_key(c)
            if c != main.name and not overlaps(k, combo) and not owners(k):
                main_fix = {"value": c, "label": key_label(c)}
                break

    combo_owners = owners(combo)
    combo_line = ""
    if combo is not None:
        combo_line = clashes.line(clash_keys(combo)[0], combo_owners) if combo_owners else combo_note(combo_value, prefs)
    combo_fix = None
    if combo is not None and (combo_owners or (combo_line and combo_value in COMBOS)):
        for c in _COMBO_FIXES:
            if c == "off":
                combo_fix = {"value": "off", "label": "Off"}
                break
            k = TalkKey(frozenset({SPACE_KEYCODE}), mods=COMBOS[c], name=c)
            if c != combo.name and not overlaps(k, main) and not owners(k) \
                    and not detect_layout_clash(SPACE_KEYCODE, k.mods, prefs):
                combo_fix = {"value": c, "label": chord_label(SPACE_KEYCODE, k.mods)}
                break
    return {"talk_key": {"label": key_label(tk_value), "line": main_line, "fix": main_fix},
            "talk_combo": {"label": chord_label(SPACE_KEYCODE, combo.mods) if combo else "", "line": combo_line,
                           "fix": combo_fix}}


def talk_keys(main: TalkKey | None = None, combo: str | None = None) -> list[TalkKey]:
    """Every key that talks: the talk key, then the chord (when on)."""
    main = main or talk_key()
    extra = combo_key(combo, main=main)
    return [main] + ([extra] if extra is not None else [])


def talk_label(keys: list[TalkKey] | None = None) -> str:
    """"⌃Space" for prompts and notifications (the chord when there is one)."""
    keys = keys if keys is not None else talk_keys()
    names = []
    for k in keys:
        if k.mods and SPACE_KEYCODE in k.keycodes:
            names.append(chord_label(SPACE_KEYCODE, k.mods))
        else:
            names.append({"section": "§", "right_option": "Right ⌥", "fn": "fn", "f5": "F5"}.get(k.name)
                         or (key_label(k.name) if k.name.startswith("key:") else "the talk key"))
    chords = [n for n in names if n.startswith("⌃")]
    return " or ".join(chords or names)  # the chord is the one key we show; a plain key only when it is the sole one

# Modifier keycodes that must always pass through (never consume).
_LEFT_OPTION = 58
_RIGHT_OPTION = 61
_LEFT_COMMAND = 55
_RIGHT_COMMAND = 54
_LEFT_SHIFT = 56
_RIGHT_SHIFT = 60
_LEFT_CONTROL = 59
_RIGHT_CONTROL = 62
_SPACE = 49
_PASS_THROUGH_CODES = frozenset({
    _LEFT_OPTION, _RIGHT_OPTION,
    _LEFT_COMMAND, _RIGHT_COMMAND,
    _LEFT_SHIFT, _RIGHT_SHIFT,
    _LEFT_CONTROL, _RIGHT_CONTROL,
    _SPACE,
})

HIDUTIL_MAPPING = (
    '{"UserKeyMapping":[{"HIDKeyboardModifierMappingSrc":%d,'
    '"HIDKeyboardModifierMappingDst":%d}]}' % (CAPS_SRC, F18_DST)
)


def remap_capslock() -> None:
    subprocess.run(["hidutil", "property", "--set", HIDUTIL_MAPPING],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def capslock_remapped() -> bool:
    out = subprocess.run(["hidutil", "property", "--get", "UserKeyMapping"],
                         capture_output=True, text=True).stdout
    return str(F18_DST) in out or hex(F18_DST) in out or "30064771181" in out


def request_permissions() -> dict[str, bool]:
    """Read-only permission check. Never prompts. Never opens System Settings."""
    out = {}
    try:
        from ApplicationServices import AXIsProcessTrusted  # type: ignore
        out["accessibility"] = bool(AXIsProcessTrusted())
    except Exception:
        out["accessibility"] = False
    try:
        import Quartz  # type: ignore
        pre = getattr(Quartz, "CGPreflightListenEventAccess", None)
        out["input_monitoring"] = bool(pre()) if pre else False
    except Exception:
        out["input_monitoring"] = False
    return out


def open_permission_panes() -> None:
    """No-op. Never open System Settings or re-trigger TCC dialogs."""
    return


def with_press_time(fn: Callable[..., None], at: float | None) -> Callable[[], None]:
    """`fn` to call with no arguments; it gets `at=` (when the key went down) when it takes that keyword."""
    import inspect

    if at is None:
        return fn
    try:
        takes = "at" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        takes = False
    return (lambda: fn(at=at)) if takes else fn


class CapsLockListener:
    def __init__(self, on_press: Callable[[], None], on_release: Callable[[], None]) -> None:
        self.on_press, self.on_release = on_press, on_release
        self.down = False
        self.thread: threading.Thread | None = None
        self.ok = threading.Event()
        self.failed = threading.Event()

    def _run(self) -> None:
        import Quartz  # type: ignore

        mask = (1 << Quartz.kCGEventKeyDown) | (1 << Quartz.kCGEventKeyUp) | (1 << Quartz.kCGEventFlagsChanged)

        def cb(proxy, etype, event, refcon):  # noqa: ANN001
            if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                Quartz.CGEventTapEnable(tap, True)
                return event
            code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
            if code == F18_KEYCODE:
                if etype == Quartz.kCGEventKeyDown and not self.down:
                    self.down = True
                    with_press_time(self.on_press, time.monotonic())()
                elif etype == Quartz.kCGEventKeyUp and self.down:
                    self.down = False
                    self.on_release()
                return None  # swallow so nothing else sees F18
            return event

        tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionDefault, mask, cb, None,
        )
        if tap is None:
            self.failed.set()
            return
        src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        self.ok.set()
        Quartz.CFRunLoopRun()

    def start(self) -> bool:
        self.thread = threading.Thread(target=self._run, daemon=True, name="capslock-tap")
        self.thread.start()
        while not (self.ok.is_set() or self.failed.is_set()):
            self.ok.wait(0.05)
            self.failed.wait(0.01)
        return self.ok.is_set()


_LIVE: list["F8HoldListener"] = []  # the listener that is running (one per app)


def _settings_stamp() -> tuple[int, int] | None:
    """When the settings file last changed (None: no file, or it can't be read)."""
    try:
        from spacedive import settings

        st = settings.env_path().stat()
        return st.st_mtime_ns, st.st_size
    except Exception:  # noqa: BLE001
        return None


def _combo_setting() -> str:
    import os

    return (os.environ.get("SPACEDIVE_TALK_COMBO", "") or "auto").strip().lower()


def key_held() -> bool | None:
    """Is the key that started the current hold still physically down? None: no hold from a key (a click on the
    pill's mic), or no listener, or the state can't be read."""
    listener = _LIVE[-1] if _LIVE else None
    return None if listener is None else listener.physically_held()


def _hid_key_down(code: int) -> bool | None:
    """The key's state as the keyboard reports it (not as apps saw it), None when it can't be read."""
    try:
        import Quartz  # type: ignore

        return bool(Quartz.CGEventSourceKeyState(Quartz.kCGEventSourceStateHIDSystemState, code))
    except Exception:  # noqa: BLE001
        return None


class F8HoldListener:
    """Hold the key left of 1 (or ⌃Space) to talk. Global session CGEventTap.

    Consumes keycode 10 (ISO §) or 50 (ANSI `), and Space only while ⌃ (or ⌃⇧, see `combo_key`) is held with it.
    Fn, Option, Option-Space, F-keys, media keys, Command, Control, Shift, and plain Space pass through. F8 is not
    the gesture. flagsChanged only when Settings chose right Option or Fn. No system-defined.
    """

    def __init__(self, on_press: Callable[[], None], on_release: Callable[[], None]) -> None:
        self.key = talk_key()
        self.keys = talk_keys(self.key)  # the talk key, then the held chord (⌃Space) when it is on
        self.keycodes = frozenset().union(*(k.keycodes for k in self.keys))
        self.on_press, self.on_release = on_press, on_release
        self.down = False
        self.active: TalkKey | None = None  # which key started the current hold
        self._swallowed: set[int] = set()  # key downs we took: their key ups are ours too
        self.thread: threading.Thread | None = None
        self.ok = threading.Event()
        self.failed = threading.Event()
        self.tap_mode: str | None = None
        self.note = ""  # one plain line when the tap can only listen (what to switch on)
        self._tap = None
        self._state = threading.Lock()  # down/active change on the tap thread and in the watchdog
        self._pressed_at = 0.0
        self.key_state: Callable[[int], bool | None] = _hid_key_down  # tests pass a fake
        self.check_every_s = 1.0
        self._quit = threading.Event()
        self._jobs: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self._worker: threading.Thread | None = None
        self._listen_only = False
        self._stamp = _settings_stamp()
        self._values = (self.key.name, _combo_setting())  # the talk key and chord settings in use

    def use(self, talk_key_value: str, combo_value: str) -> None:
        """Listen on these keys from now on (Settings or onboarding changed them; no restart). A hold that is on keeps
        its key until it ends."""
        key = talk_key(talk_key_value)
        keys = [key] if self._listen_only else talk_keys(key, combo_value)
        self._values = (talk_key_value, combo_value)
        with self._state:
            self.key, self.keys = key, keys
            self.keycodes = frozenset().union(*(k.keycodes for k in keys))
        print(f"  · talk key now {talk_label(keys)}", flush=True)

    def reload_if_changed(self) -> bool:
        """The watchdog's look at the settings file: when it changed, use its talk key and chord. True if it did."""
        stamp = _settings_stamp()
        if stamp == self._stamp:
            return False
        self._stamp = stamp
        try:
            import os

            from spacedive import settings

            now = settings.current()
            tk, combo = now.get("talk_key", "section"), now.get("talk_combo", "auto")
        except Exception:  # noqa: BLE001
            return False
        if (tk, combo) == self._values:
            return False
        os.environ["SPACEDIVE_TALK_KEY"], os.environ["SPACEDIVE_TALK_COMBO"] = tk, combo  # labels elsewhere agree
        self.use(tk, combo)
        return True

    def _dispatch(self, fn: Callable[..., None], at: float | None = None) -> None:
        """Run press/release off the tap thread so a slow SFSpeech start cannot disable the tap, one after the other
        on one worker: a quick tap's release never runs before its press has finished starting the microphone.

        `at`: when the key went down (time.monotonic, stamped here on the tap thread). The press callback may run
        much later; an approval question that opened in between must not take this press as its answer."""
        self._jobs.put(with_press_time(fn, at))
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._work, daemon=True, name="f8-hold-cb")
            self._worker.start()

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                job()
            except Exception as e:  # noqa: BLE001  (one failing callback must not stop the next key)
                print(f"  ! talk key callback: {type(e).__name__}: {e}", flush=True)

    def physically_held(self) -> bool | None:
        """The current hold's key, read from the keyboard: True/False, None when no key hold or unreadable."""
        with self._state:
            active = self.active if self.down else None
        if active is None:
            return None
        states = [self.key_state(code) for code in active.keycodes]
        if any(st is True for st in states):
            return True
        return False if states and all(st is False for st in states) else None

    def check_key(self, now: float | None = None) -> bool:
        """The watchdog's look at the keyboard: when the key that started the hold is no longer down but its key up
        never reached the tap (macOS drops events now and then), the release is delivered here. True if it was."""
        now = time.monotonic() if now is None else now
        if not self.down or now - self._pressed_at < 0.5:  # a press this fresh is still being delivered
            return False
        if self.physically_held() is not False:
            return False
        with self._state:
            if not self.down:
                return False  # the real key up came in meanwhile
            self.down, self.active = False, None
        print("  · listen key up (missed; read from the keyboard)", flush=True)
        self._dispatch(self.on_release)
        return True

    def _watchdog(self) -> None:
        import Quartz  # type: ignore

        while not self._quit.wait(self.check_every_s):
            try:
                self.check_key()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.reload_if_changed()
            except Exception:  # noqa: BLE001
                pass
            tap = self._tap
            if tap is None:
                continue
            try:
                if not Quartz.CGEventTapIsEnabled(tap):
                    print("  · event tap was disabled; re-enabling", flush=True)
                    Quartz.CGEventTapEnable(tap, True)
            except Exception:
                return

    def close(self) -> None:
        self._quit.set()
        if self in _LIVE:
            _LIVE.remove(self)

    def _press(self, key: TalkKey) -> None:
        self.down, self.active = True, key
        self._pressed_at = time.monotonic()
        self._dispatch(self.on_press, self._pressed_at)

    def _option_pressed(self, key: TalkKey, flags: int) -> bool:
        """Right Option (or right Command, right Control): the device bits say which of the two keys is down (left held
        while right goes up still has the shared flag). Some keyboards send no device bits: then the shared flag is
        all there is."""
        bits = _DEVICE_BITS.get(next(iter(key.keycodes)))
        if bits and flags & (bits[0] | bits[1]):
            return bool(flags & bits[0])
        return bool(flags & key.flag)

    def handle(self, what: str, code: int, flags: int, repeat: bool | None = None) -> bool:
        """One key event for a talk key ("down", "up" or "flags"). True = let it through, False = it was ours.

        A plain key (§) is always ours. A chord (⌃Space) is ours only with its modifiers; once a hold started, the
        repeats and the key up are ours whatever is still held (letting go of ⌃ first must not type spaces), and a
        key up is only taken when its key down was. `repeat`: the event's auto-repeat mark; a fresh key down while a
        hold is on means its key up was lost, so that hold ends and a new one starts."""
        with self._state:
            return self._handle(what, code, flags, repeat)

    def _handle(self, what: str, code: int, flags: int, repeat: bool | None) -> bool:
        if what == "flags":
            key = next((k for k in self.keys if k.is_modifier and code in k.keycodes), None)
            if key is None:
                return True
            pressed = self._option_pressed(key, flags)
            if pressed and not self.down:
                self._press(key)
            elif not pressed and self.down and self.active is key:
                self.down, self.active = False, None
                self._dispatch(self.on_release)
            return True  # modifier state must reach the system, or Option would stick
        if what == "down":
            if self.down and self.active is not None and code in self.active.keycodes:
                self._swallowed.add(code)
                if repeat is False:  # a new press: the last key up never came
                    print("  · listen key down again (the key up was lost): new hold", flush=True)
                    self._dispatch(self.on_release)
                    self._press(self.active)
                return False  # auto-repeat while held
            key = next((k for k in self.keys if not k.is_modifier and k.matches_down(code, flags)), None)
            if key is None:
                return True  # a chord's key without its modifiers keeps typing (Space stays Space)
            self._swallowed.add(code)
            if not self.down:
                print(f"  · listen key down ({key.name})", flush=True)
                self._press(key)
            return False
        if what == "up":
            if code not in self._swallowed:
                return True
            self._swallowed.discard(code)
            if self.down and self.active is not None and code in self.active.keycodes:
                self.down, self.active = False, None
                print("  · listen key up", flush=True)
                self._dispatch(self.on_release)
            return False
        return True

    LISTEN_ONLY_LINE = ("Spacedive hears the talk key but cannot keep it from typing. Turn on Spacedive in "
                        "Privacy & Security > Accessibility.")

    def listen_only(self) -> None:
        """Only a listen-only tap could be made: the key still types, and ⌃Space would also reach the app in front,
        so the chord is not armed. One plain line says what to switch on."""
        self._listen_only = True
        self.keys = [self.key]
        self.keycodes = frozenset(self.key.keycodes)
        self.note = self.LISTEN_ONLY_LINE
        print(f"  ! {self.note}", flush=True)

    def _run(self) -> None:
        import Quartz  # type: ignore

        # keyDown + keyUp, and flagsChanged so a talk key changed to right Option or fn later works without a new
        # tap (modifier events always pass through untouched). No NX_SYSDEFINED (media/F-row).
        mask = (1 << Quartz.kCGEventKeyDown) | (1 << Quartz.kCGEventKeyUp) | (1 << Quartz.kCGEventFlagsChanged)

        def cb(proxy, etype, event, refcon):  # noqa: ANN001
            if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                print("  · event tap re-enabled after timeout/disable", flush=True)
                Quartz.CGEventTapEnable(tap, True)
                return event
            try:
                kind = int(Quartz.CGEventGetType(event))
            except Exception:
                return event
            code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
            active = self.active
            if code not in self.keycodes and not (active is not None and code in active.keycodes):
                return event
            what = {Quartz.kCGEventKeyDown: "down", Quartz.kCGEventKeyUp: "up",
                    Quartz.kCGEventFlagsChanged: "flags"}.get(kind)
            if what is None:
                return event
            repeat = None
            if what == "down":
                try:
                    repeat = bool(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat))
                except Exception:  # noqa: BLE001
                    repeat = None
            return event if self.handle(what, int(code), int(Quartz.CGEventGetFlags(event)), repeat) else None

        # Session tap sees real keyDown with any app frontmost (Finder included).
        tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionDefault, mask, cb, None,
        )
        mode = "Default"
        if tap is None:
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGHIDEventTap, Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionDefault, mask, cb, None,
            )
            mode = "HID-Default"
        if tap is None:
            # Listen-only still receives events; cannot consume F8.
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionListenOnly, mask, cb, None,
            )
            mode = "ListenOnly"
        if tap is None:
            print("  · CGEventTapCreate returned None (no Input Monitoring / Accessibility)", flush=True)
            self.failed.set()
            return
        self.tap_mode = mode
        self._tap = tap
        if mode == "ListenOnly":
            self.listen_only()
        src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        _LIVE.append(self)  # key_held(): the listener can ask whether the key is still down
        threading.Thread(target=self._watchdog, daemon=True, name="f8-hold-watchdog").start()
        print(
            f"  · event tap installed (mode={mode}, mask=keyDown|keyUp|flagsChanged, "
            f"listen={talk_label(self.keys)}, global=yes, Fn=passthrough, F8=not-captured)",
            flush=True,
        )
        self.ok.set()
        Quartz.CFRunLoopRun()

    def start(self) -> bool:
        self.thread = threading.Thread(target=self._run, daemon=True, name="f8-hold-tap")
        self.thread.start()
        while not (self.ok.is_set() or self.failed.is_set()):
            self.ok.wait(0.05)
            self.failed.wait(0.01)
        return self.ok.is_set()


# Back-compat aliases. Everyday trigger is the key left of 1, not F8.
RightOptionListener = F8HoldListener
OptionSpaceListener = F8HoldListener
OPTION_SPACE_LABEL = HOLD_LABEL


class DoubleTap:
    """True when a key is pressed twice within window_s. (Quitting moved to Esc twice: spacedive/control.py StopKey.)"""

    def __init__(self, window_s: float = 0.45, clock: Callable[[], float] | None = None) -> None:
        import time

        self.window_s = window_s
        self.clock = clock or time.monotonic
        self._last: float | None = None

    def hit(self) -> bool:
        now = self.clock()
        double = self._last is not None and now - self._last <= self.window_s
        self._last = None if double else now
        return double
