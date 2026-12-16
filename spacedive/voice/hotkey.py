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
# key:<keycode>[:<modifier flags>] (a recorded shortcut). Modifier keys arrive as flagsChanged events.
F5_KEYCODE = 96
FN_KEYCODE = 63
FLAG_OPTION = 0x80000        # kCGEventFlagMaskAlternate
FLAG_FN = 0x800000           # kCGEventFlagMaskSecondaryFn
MODIFIER_MASK = 0x1E0000     # shift | control | option | command
MODIFIER_KEYS = {_k: _f for _k, _f in ((61, FLAG_OPTION), (FN_KEYCODE, FLAG_FN))}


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
        if 0 <= code < 256:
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
    return mods_label(mods) + ("Space" if keycode == SPACE_KEYCODE else f"key {keycode}")


class LayoutClash:
    """Whether macOS would take a chord to switch keyboards, and the plain words for it. Truthy when it would."""

    def __init__(self, chord: tuple[int, int], keyboards: int, switch_chords: frozenset[tuple[int, int]]) -> None:
        self.chord, self.keyboards, self.switch_chords = chord, keyboards, switch_chords

    def __bool__(self) -> bool:
        return self.keyboards >= 2 and self.chord in self.switch_chords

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
    if v not in COMBOS:  # auto: ⌃Space unless this Mac switches keyboards with it
        v = "ctrl_shift_space" if detect_layout_clash(prefs=prefs) else "ctrl_space"
    key = TalkKey(frozenset({SPACE_KEYCODE}), mods=COMBOS[v], name=v)
    if main is not None and not main.is_modifier and SPACE_KEYCODE in main.keycodes and main.mods in (0, key.mods):
        return None  # the main talk key already is this chord (a recorded bare Space catches it too)
    return key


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
        return clash.moved_line() if clash else ""
    clash = detect_layout_clash(SPACE_KEYCODE, key.mods, prefs)
    return clash.kept_line() if clash else ""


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
            names.append({"section": "§", "right_option": "Right ⌥", "fn": "fn", "f5": "F5"}.get(k.name, "the talk key"))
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
                    self.on_press()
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
        self._tap = None

    def _dispatch(self, fn: Callable[[], None]) -> None:
        """Run press/release off the tap thread so a slow SFSpeech start cannot disable the tap."""
        threading.Thread(target=fn, daemon=True, name="f8-hold-cb").start()

    def _watchdog(self) -> None:
        import Quartz  # type: ignore

        while True:
            time.sleep(1.0)
            tap = self._tap
            if tap is None:
                continue
            try:
                if not Quartz.CGEventTapIsEnabled(tap):
                    print("  · event tap was disabled; re-enabling", flush=True)
                    Quartz.CGEventTapEnable(tap, True)
            except Exception:
                return

    def handle(self, what: str, code: int, flags: int) -> bool:
        """One key event for a talk key ("down", "up" or "flags"). True = let it through, False = it was ours.

        A plain key (§) is always ours. A chord (⌃Space) is ours only with its modifiers; once a hold started, the
        repeats and the key up are ours whatever is still held (letting go of ⌃ first must not type spaces), and a
        key up is only taken when its key down was."""
        if what == "flags":
            key = next((k for k in self.keys if k.is_modifier and code in k.keycodes), None)
            if key is None:
                return True
            pressed = bool(flags & key.flag)
            if pressed and not self.down:
                self.down, self.active = True, key
                self._dispatch(self.on_press)
            elif not pressed and self.down and self.active is key:
                self.down, self.active = False, None
                self._dispatch(self.on_release)
            return True  # modifier state must reach the system, or Option would stick
        if what == "down":
            if self.down and self.active is not None and code in self.active.keycodes:
                self._swallowed.add(code)
                return False  # auto-repeat while held
            key = next((k for k in self.keys if not k.is_modifier and k.matches_down(code, flags)), None)
            if key is None:
                return True  # a chord's key without its modifiers keeps typing (Space stays Space)
            self._swallowed.add(code)
            if not self.down:
                self.down, self.active = True, key
                print(f"  · listen key down ({key.name})", flush=True)
                self._dispatch(self.on_press)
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

    def _run(self) -> None:
        import Quartz  # type: ignore

        # keyDown + keyUp only. The key left of 1 is a normal key.
        # No flagsChanged (that is Fn/Globe). No NX_SYSDEFINED (media/F-row).
        mask = (1 << Quartz.kCGEventKeyDown) | (1 << Quartz.kCGEventKeyUp)
        if any(k.is_modifier for k in self.keys):  # Settings chose right Option or Fn: those only send flagsChanged
            mask |= 1 << Quartz.kCGEventFlagsChanged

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
            if code not in self.keycodes:
                return event
            what = {Quartz.kCGEventKeyDown: "down", Quartz.kCGEventKeyUp: "up",
                    Quartz.kCGEventFlagsChanged: "flags"}.get(kind)
            if what is None:
                return event
            return event if self.handle(what, int(code), int(Quartz.CGEventGetFlags(event))) else None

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
        src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        threading.Thread(target=self._watchdog, daemon=True, name="f8-hold-watchdog").start()
        print(
            f"  · event tap installed (mode={mode}, mask=keyDown|keyUp, "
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
