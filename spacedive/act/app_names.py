"""Open apps by the name people say, in their language: "Rechner" is Calculator, "Calculatrice" too.

macOS keeps each app's name in every language it ships: in the bundle's `Resources/InfoPlist.loctable` (one plist
holding every language, how Apple's own apps do it) or in `Resources/<lang>.lproj/InfoPlist.strings` (other apps).
`resolve(name)` looks the said name up in three tiers, stopping at the first that has any match:

1. identity: the .app file name, the bundle id, or CFBundleName / CFBundleDisplayName in its own Info.plist;
2. localized: one of those names in any of its languages;
3. loose: the same, ignoring accents and case ("Apercu" for "Aperçu", "kalender");
4. squashed: also ignoring spaces and punctuation, as speech-to-text splits and joins names ("text edit" is TextEdit,
   "photobooth" is Photo Booth). A part of a name is never enough: "photo" is neither Photos nor Photo Booth.

A translation never takes another app's own name: when some app is called "Rechner" itself, "Rechner" opens that
app, not Calculator. Two apps at the deciding tier is no answer (None): opening a guess is worse than asking.
Only names are read: no app is started, nothing is sent anywhere. The index is built on the first miss (a few
hundred small plist reads) and kept for `TTL_S`.
"""
from __future__ import annotations

import plistlib
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

TTL_S = 600.0
NAME_KEYS = ("CFBundleDisplayName", "CFBundleName")


@dataclass
class App:
    path: Path
    own: set[str] = field(default_factory=set)  # file name, bundle id, Info.plist names
    translated: set[str] = field(default_factory=set)  # names in other languages

    @property
    def name(self) -> str:
        """What `open -a` takes: the file name without .app."""
        return self.path.stem


_ACCENTS = re.compile(r"[\u0300-\u036f]")  # combining marks left after NFKD: "Aperçu" -> "Apercu"


def _clean(s: str) -> str:
    """A name as it is said: soft hyphens and other invisible marks out ("System\u00adeinstellungen")."""
    invisible = [ch for ch in s if unicodedata.category(ch) == "Cf"]
    return s.translate({ord(ch): None for ch in invisible}).strip()


def _fold(s: str) -> str:
    bare = _ACCENTS.sub("", unicodedata.normalize("NFKD", _clean(s)))
    return " ".join(bare.split()).casefold()


def _plist(p: Path) -> dict:
    try:
        with p.open("rb") as f:
            data = plistlib.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001  (old-style text .strings, a broken file: read below or skipped)
        return {}


_STRINGS_LINE = re.compile(r'^\s*"?(\w+)"?\s*=\s*"((?:[^"\\]|\\.)*)"\s*;', re.M)


def _strings(p: Path) -> dict:
    """An InfoPlist.strings file: a binary or XML plist, or the classic `"key" = "value";` text (UTF-16 or UTF-8)."""
    data = _plist(p)
    if data:
        return data
    try:
        raw = p.read_bytes()
    except OSError:
        return {}
    for enc in ("utf-16", "utf-8"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        found = dict(_STRINGS_LINE.findall(text))
        if found:
            return found
    return {}


def read_bundle(path: Path) -> App:
    app = App(path, own={path.stem})
    contents = path / "Contents"
    info = _plist(contents / "Info.plist")
    for k in ("CFBundleIdentifier", *NAME_KEYS):
        v = info.get(k)
        if isinstance(v, str) and _clean(v):
            app.own.add(_clean(v))
    res = contents / "Resources"
    table = _plist(res / "InfoPlist.loctable")
    for per_lang in table.values():
        if isinstance(per_lang, dict):
            app.translated.update(_clean(str(per_lang[k])) for k in NAME_KEYS if isinstance(per_lang.get(k), str))
    try:
        lprojs = [d for d in res.iterdir() if d.suffix == ".lproj"] if res.is_dir() else []
    except OSError:
        lprojs = []
    for d in lprojs:
        strings = d / "InfoPlist.strings"
        if strings.is_file():
            got = _strings(strings)
            app.translated.update(_clean(str(got[k])) for k in NAME_KEYS if isinstance(got.get(k), str))
    app.translated -= app.own
    app.translated.discard("")
    return app


def default_dirs() -> list[Path]:
    from spacedive.act.actions import APP_DIRS

    return list(APP_DIRS)


def scan(dirs: Iterable[Path]) -> list[App]:
    """Every app bundle in `dirs`, one subfolder deep too (suites keep their apps in a folder of their own)."""
    from spacedive.act.actions import app_bundles

    return [read_bundle(p) for p in app_bundles(list(dirs)) if p.is_dir()]


def pick(said: str, apps: list[App]) -> App | None:
    """The one app `said` names, by the tiers above, or None (no match, or two at the deciding tier)."""
    q = said.strip()
    if not q or "/" in q:
        return None
    found = _tier_hits(q, apps)
    return found[0] if len(found) == 1 else None


BUNDLE_ID = re.compile(r"[\w-]+(?:\.[\w-]+){2,}")  # com.apple.TextEdit: no word of it is a name people say


def _squash(s: str) -> str:
    return re.sub(r"[\W_]+", "", _fold(s))


def _tier_hits(q: str, apps: list[App]) -> list[App]:
    """The apps matching `q` at the first tier that has any match ([] when none does)."""
    low, loose, squashed = q.casefold(), _fold(q), _squash(q)
    tiers = (
        lambda a: any(n.casefold() == low for n in a.own),
        lambda a: any(n.casefold() == low for n in a.translated),
        lambda a: any(_fold(n) == loose for n in a.own | a.translated),
        lambda a: bool(squashed) and any(_squash(n) == squashed for n in a.own | a.translated),
    )
    for hit in tiers:
        found = {a.path.resolve(): a for a in apps if hit(a)}
        if found:
            return list(found.values())
    return []


def ties(said: str, apps: list[App]) -> list[str]:
    """Two or more apps match `said` equally well: their names (to ask which one), else []."""
    q = (said or "").strip()
    if not q or "/" in q:
        return []
    found = _tier_hits(q, apps)
    return sorted({a.name for a in found}, key=str.lower) if len(found) > 1 else []


def suggest(said: str, apps: list[App] | list[str], n: int = 3) -> list[str]:
    """Near misses for a name that matched nothing: apps where a word of `said` (3+ letters) begins a word of the
    app's name, or the other way round ("photo" → Photo Booth, Photos)."""
    words = [w for w in _fold(said).replace("-", " ").split() if len(w) >= 3]
    if not words:
        return []
    out: list[str] = []
    for a in apps:
        name = a if isinstance(a, str) else a.name
        names = [name] if isinstance(a, str) else [name, *(x for x in a.own | a.translated if not BUNDLE_ID.fullmatch(x))]
        toks = {t for nm in names for t in re.split(r"[\W_]+", _fold(nm)) if len(t) >= 2}
        if any(t.startswith(w) or (len(t) >= 3 and w.startswith(t)) for w in words for t in toks):
            if name not in out:
                out.append(name)
    out.sort(key=str.lower)
    return out[:n]


class Index:
    def __init__(self, dirs: Iterable[Path] | None = None, ttl_s: float = TTL_S) -> None:
        self.dirs = list(dirs) if dirs is not None else None
        self.ttl_s = ttl_s
        self._apps: list[App] | None = None
        self._at = 0.0
        self._lock = threading.Lock()

    def apps(self) -> list[App]:
        with self._lock:
            if self._apps is None or time.monotonic() - self._at > self.ttl_s:
                self._apps = scan(self.dirs if self.dirs is not None else default_dirs())
                self._at = time.monotonic()
            return self._apps

    def resolve(self, said: str) -> str | None:
        app = pick(said, self.apps())
        return app.name if app else None


_INDEX = Index()


def resolve(said: str, index: Index | None = None) -> str | None:
    """The app name for `open -a` that `said` means (its file name), or None. Exact file names are answered without
    reading any bundle."""
    q = (said or "").strip().removesuffix(".app")
    if not q:
        return None
    try:
        from spacedive.act.actions import installed_apps

        for n in installed_apps():
            if n.casefold() == q.casefold():
                return n
    except Exception:  # noqa: BLE001
        pass
    try:
        return (index or _INDEX).resolve(q)
    except Exception:  # noqa: BLE001  (an unreadable folder: no answer, the caller goes on as before)
        return None


def same_app(front: str, name: str, index: Index | None = None) -> bool:
    """Is the app in front (its localized name, "Rechner") the app `name` ("Calculator")?"""
    a, b = (front or "").strip(), (name or "").strip()
    if not a or not b:
        return False
    if a.casefold() == b.casefold():
        return True
    try:
        for app in (index or _INDEX).apps():
            names = {n.casefold() for n in app.own | app.translated}
            if b.casefold() in {n.casefold() for n in app.own} and a.casefold() in names:
                return True
    except Exception:  # noqa: BLE001
        pass
    return False
