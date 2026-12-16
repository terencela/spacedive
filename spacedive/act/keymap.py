"""Which physical key types a letter on the keyboard layout in use.

Mac key codes are places on the keyboard, not letters. On a Swiss or German keyboard the key at the US "Z" place
types "y", on a French one the US "A" place types "q". A shortcut such as Command-Z must go out on the key that types
"z" here, or the app gets Command-Y (redo) or Command-Q (quit).

* ``build_table(probe)`` (pure): asks `probe(code, flags)` what each main key types on the plain, Shift, Option and
  Shift+Option layers and keeps the first key for each character.
* ``stroke(char)``: (key code, extra modifier flags) for a character on the current layout. The table is read once
  per layout and read again when the person switches layouts (the layout id in the HIToolbox preferences changes).
* ``shortcut_code(char, us_code, flags)``: the key code for a shortcut. Only letters held with Command or Control are
  mapped; a key pressed alone or with Shift keeps its place (games read places: W A S D stay where they are).

The layout is read with UCKeyTranslate (Carbon), which only reads layout data and never sends input. Carbon's input
source calls must run on the main thread, so from any other thread the same reading runs in a short child process.
When none of that works, the US places are used, as before.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from typing import Callable

SHIFT, OPTION, CONTROL, COMMAND = 0x20000, 0x80000, 0x40000, 0x100000  # CGEventFlags
LAYERS = (0, SHIFT, OPTION, SHIFT | OPTION)
MAIN_CODES = (*range(51), 93, 94)  # the typing keys (ISO § and JIS keys included), not the keypad
US_LETTERS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
}
RECHECK_S = 0.5  # how often the layout id is looked at again


def build_table(probe: Callable[[int, int], str]) -> dict[str, tuple[int, int]]:
    """Character → (key code, layer flags), lower-case, first key wins (plain layer before Shift before Option)."""
    table: dict[str, tuple[int, int]] = {}
    for flags in LAYERS:
        for code in MAIN_CODES:
            try:
                ch = (probe(code, flags) or "").lower()
            except Exception:  # noqa: BLE001
                ch = ""
            if len(ch) == 1 and ord(ch) >= 0x20 and ch not in table:
                table[ch] = (code, flags)
    return table


# Runs in this process on the main thread, else as `python -I -c` in a child: plain ctypes, no imports from spacedive.
PROBE_SRC = r'''
import ctypes, ctypes.util

def table():
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    vp = ctypes.c_void_p
    for fn, res, args in (("TISCopyCurrentKeyboardLayoutInputSource", vp, []),
                          ("TISCopyCurrentASCIICapableKeyboardLayoutInputSource", vp, []),
                          ("TISGetInputSourceProperty", vp, [vp, vp]), ("LMGetKbdType", ctypes.c_uint8, [])):
        f = getattr(carbon, fn); f.restype = res; f.argtypes = args
    cf.CFDataGetBytePtr.restype = vp; cf.CFDataGetBytePtr.argtypes = [vp]
    cf.CFRelease.argtypes = [vp]
    carbon.UCKeyTranslate.restype = ctypes.c_int32
    carbon.UCKeyTranslate.argtypes = [vp, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint32,
                                      ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_ulong,
                                      ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_uint16)]
    prop = vp.in_dll(carbon, "kTISPropertyUnicodeKeyLayoutData")
    kbd = carbon.LMGetKbdType()
    out = {}
    for getter in ("TISCopyCurrentKeyboardLayoutInputSource", "TISCopyCurrentASCIICapableKeyboardLayoutInputSource"):
        src = getattr(carbon, getter)()
        if not src:
            continue
        data = carbon.TISGetInputSourceProperty(src, prop)
        if data:
            layout = cf.CFDataGetBytePtr(data)
            for flags, mods in ((0, 0), (0x20000, 2), (0x80000, 8), (0xA0000, 10)):
                for code in list(range(51)) + [93, 94]:
                    dead = ctypes.c_uint32(0); n = ctypes.c_ulong(0); buf = (ctypes.c_uint16 * 4)()
                    if carbon.UCKeyTranslate(layout, code, 3, mods, kbd, 1, ctypes.byref(dead), 4, ctypes.byref(n), buf) == 0 and n.value == 1:
                        ch = chr(buf[0]).lower()
                        if ord(ch) >= 0x20 and ch not in out:
                            out[ch] = [code, flags]
        cf.CFRelease(src)
    return out
'''


def _carbon_table() -> dict[str, tuple[int, int]]:
    if threading.current_thread() is threading.main_thread():
        ns: dict = {}
        exec(PROBE_SRC, ns)  # noqa: S102  (our own constant source)
        raw = ns["table"]()
    else:
        exe = sys.executable or ""
        if "python" not in exe.rsplit("/", 1)[-1].lower():
            return {}
        out = subprocess.run([exe, "-I", "-c", PROBE_SRC + "\nimport json\nprint(json.dumps(table()))"],
                             capture_output=True, text=True, timeout=3)
        raw = json.loads(out.stdout or "{}") if out.returncode == 0 else {}
    return {str(k): (int(v[0]), int(v[1])) for k, v in raw.items()}


def layout_id() -> str:
    """The keyboard layout in use, from the HIToolbox preferences (safe from any thread)."""
    try:
        from CoreFoundation import CFPreferencesAppSynchronize, CFPreferencesCopyAppValue  # type: ignore

        CFPreferencesAppSynchronize("com.apple.HIToolbox")
        return str(CFPreferencesCopyAppValue("AppleCurrentKeyboardLayoutInputSourceID", "com.apple.HIToolbox") or "")
    except Exception:  # noqa: BLE001
        return ""


class Keymap:
    """The current layout's table, cached; rebuilt when the layout id changes. `reader` and `ident` are swappable."""

    def __init__(self, reader: Callable[[], dict[str, tuple[int, int]]] = _carbon_table,
                 ident: Callable[[], str] = layout_id, clock: Callable[[], float] = time.monotonic) -> None:
        self.reader, self.ident, self.clock = reader, ident, clock
        self.table: dict[str, tuple[int, int]] | None = None
        self.layout: str | None = None
        self.checked = -1e9
        self.lock = threading.Lock()

    def current(self) -> dict[str, tuple[int, int]]:
        with self.lock:
            now = self.clock()
            if self.table is not None and now - self.checked < RECHECK_S:
                return self.table
            self.checked = now
            lid = self.ident()
            if self.table is None or lid != self.layout:
                try:
                    self.table = self.reader() or {}
                except Exception:  # noqa: BLE001  (no Carbon access: US places)
                    self.table = {}
                self.layout = lid
            return self.table

    def stroke(self, char: str) -> tuple[int, int] | None:
        ch = (char or "").lower()
        if len(ch) != 1:
            return None
        hit = self.current().get(ch)
        if hit is not None:
            return hit
        return (US_LETTERS[ch], 0) if ch in US_LETTERS else None

    def shortcut_code(self, char: str, us_code: int, flags: int) -> int:
        """The key code to send for `char` with `flags`: the layout's key for a letter held with Command or Control
        (only a key that types it on the plain layer, so the modifiers stay what the shortcut says), else `us_code`."""
        ch = (char or "").lower()
        if len(ch) != 1 or not ch.isalpha() or not (flags & (COMMAND | CONTROL)):
            return us_code
        hit = self.stroke(ch)
        if hit is None or hit[1]:
            return us_code
        return hit[0]


KEYMAP = Keymap()


def shortcut_code(char: str, us_code: int, flags: int) -> int:
    try:
        return KEYMAP.shortcut_code(char, us_code, flags)
    except Exception:  # noqa: BLE001
        return us_code
