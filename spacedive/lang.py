"""Which language Spacedive answers in: any language, by its BCP-47 base code ("de", "fr", "it", "ja" …).

Rule, first match wins:
1. a language pinned for this thread (`using(...)`: a background job keeps the language it started in),
2. the language of the most recent user utterance (`heard(text)`, called at the start of every command;
   when the words give no signal, the router's "lang" answer may fill in through `hint(code)`),
3. SPACEDIVE_LANG (or AUTODO_LANG / SPACEDIVE_LANG), any code: de, fr-CH, it, pt-BR, ja …,
4. the first macOS preferred language (`defaults read -g AppleLanguages`, read once),
5. English.

Detection is local and takes microseconds (no model): the script for Japanese, Korean, Chinese, Cyrillic, Greek,
Hebrew, Arabic, Indic and Thai text; telltale letters (ß, ñ, ã, ł, ğ, ř …) and command words for Latin-script
languages. No clear winner ("Spotify", "Tagesplan") → the previous language stands.

Fixed texts are written as t(German, English):

    t("Gemerkt.", "Got it.")                   → German, English, or the English text translated
    t("Läuft: {name}.", "Running: {name}.", name=job.name)

Other languages: built-in tables (spacedive/lang_data/<code>.json: fr, it, es, pt), else one cheap-model translation on
first use, cached on disk (<data>/cache/lang/<code>.json). Local mode (SPACEDIVE_LOCAL) and SPACEDIVE_TRANSLATE=off
never translate over the network: those texts stay English.
"""
from __future__ import annotations

import contextlib
import inspect
import json
import os
import re
import string
import subprocess
import threading
from functools import lru_cache
from pathlib import Path

from spacedive.lang_words import ALIASES, DEFAULT_REGION, LETTERS, NAMES, PERSIAN, SCRIPTS, UKRAINIAN, URDU, WORDS

LANGS = ("de", "en", "fr", "it", "es", "pt")  # reply languages with every fixed text built in (no model needed)
BUILTIN_DIR = Path(__file__).with_name("lang_data")

_WORD = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*")
_URL = re.compile(r"\S*[\w-]\.[a-z]{2,}\S*")

_last: dict[str, object] = {"code": None, "signal": False}
_local = threading.local()
_lock = threading.Lock()


# ---------------------------------------------------------------- codes and names

def norm(v: str | None) -> str | None:
    """Any BCP-47 tag or locale ("fr-CH", "pt_BR", "zh-Hant", "nb") → its base code ("fr", "pt", "zh", "no")."""
    v = (v or "").strip().lower().replace("-", "_")
    if not v:
        return None
    if v in ALIASES:
        return ALIASES[v]
    base = v.split("_")[0].split("@")[0].split(".")[0]
    base = ALIASES.get(base, base)
    return base if re.fullmatch(r"[a-z]{2,3}", base) else None


def name(code: str | None = None) -> str:
    """English name of a language, for model prompts ("fr" → "French"). Unknown codes stay as given."""
    code = norm(code) if code else current()
    return NAMES.get(code or "en", code or "English")


# ---------------------------------------------------------------- detection

def _script_lang(text: str) -> str | None:
    latin = sum(1 for ch in text if ch.isalpha() and ord(ch) < 0x250)
    counts: dict[str, int] = {}
    for ch in text:
        o = ord(ch)
        if o < 0x370:
            continue
        for lo, hi, code in SCRIPTS:
            if lo <= o <= hi:
                counts[code] = counts.get(code, 0) + 1
                break
    if not counts:
        return None
    if counts.get("ja"):  # kana anywhere: Japanese (Kanji are shared with Chinese)
        counts["ja"] += counts.pop("zh", 0)
    code, n = max(counts.items(), key=lambda kv: kv[1])
    if 2 * n <= latin:  # a Kanji or Cyrillic letter says more than a Latin one ("Safariを開いて" is Japanese)
        return None
    if code == "ru" and any(ch in UKRAINIAN for ch in text):
        return "uk"
    if code == "ar":
        if any(ch in URDU for ch in text):
            return "ur"
        if any(ch in PERSIAN for ch in text):
            return "fa"
    return code


def scores(text: str) -> dict[str, int]:
    """Points per Latin-script language: one per command word, plus telltale letters."""
    out: dict[str, int] = {}
    src = _URL.sub(" ", text.replace("’", "'"))  # "youtube.com" says nothing about the language
    low = src.lower()
    for i, raw in enumerate(_WORD.findall(src)):
        w = raw.lower()
        hits = WORDS.get(w)
        if hits is None and ("'" in w or "-" in w):
            hits = tuple(c for part in re.split(r"['\-]", w) for c in WORDS.get(part, ()))
        if hits and i and raw.istitle():
            # A capitalised word inside the sentence is a name or a German noun: "ruf Ben an" is not Turkish,
            # "Ende Mai" not Vietnamese. It still counts for German and English.
            hits = tuple(c for c in hits if c in ("de", "en"))
        for c in hits or ():
            out[c] = out.get(c, 0) + 1
    for ch in set(low):
        for c in LETTERS.get(ch, ()):
            out[c] = out.get(c, 0) + 1
    return out


def detect(text: str) -> str | None:
    """The language code of `text`, or None when there is no clear signal (then the previous language stands)."""
    if not text or not text.strip():
        return None
    code = _script_lang(text)
    if code:
        return code
    s = scores(text)
    if not s:
        return None
    best = max(s.values())
    top = [c for c, n in s.items() if n == best]
    if len(top) == 1:
        return top[0]
    # A tie. The language in use stays when it is one of the tied ones. German and English keep the rule they had
    # before every language was added: "Wetter Zürich" (ü: de, tr, hu), "Termin um 3", "do number one" (en, pl, pt)
    # are German or English, not "no signal" (a German user after an English command got English back).
    cur = current()
    if cur in top:
        return cur
    home = [c for c in ("de", "en") if c in top]
    return home[0] if len(home) == 1 and cur in ("de", "en") else None


def is_german(text: str) -> bool:
    return detect(text) == "de"


def heard(text: str) -> str:
    """Call with what the user just said or typed. Returns the language now in use.

    Words with no clear signal ("Spotify", "open the thing") reset to English: a German turn before never sticks to
    the next one. "ja" / "nein" and other short German answers are detected as German, so a German conversation
    goes on in German. The language set in Settings (SPACEDIVE_LANG) still applies when nothing is clear."""
    code = detect(text)
    if code:
        if getattr(_local, "code", None):
            _local.code = code  # inside a job: only that job follows the new language
        else:
            with _lock:
                _last["code"] = code
    elif (text or "").strip() and not getattr(_local, "code", None):
        with _lock:
            _last["code"] = norm(configured()) or "en"
    with _lock:
        _last["signal"] = bool(code)
        _last["words"] = len(_WORD.findall(_URL.sub(" ", text or "")))
        _last["text"] = _key(text)
    if code and code not in ("de", "en"):
        prefetch(code)
    return current()


def _key(text: str | None) -> str:
    return " ".join(_WORD.findall((text or "").lower()))


def hint(code: str | None, text: str | None = None) -> str:
    """A model's guess of the last utterance's language (the router answers "lang" with the route). Used only when
    the words themselves gave no signal, so it never overrides a clear local detection. It never switches to German
    or English (their word lists are complete enough; models call a bare "Spotify" or "Pause" English) and needs two
    words or more: one word or a name ("Netflix", "Despacito") keeps the language in use.

    `text`: the words the model judged. A guess about other words (a half sentence routed while the person was still
    speaking, an earlier command) never changes the language of what was just said."""
    code = norm(code)
    with _lock:
        if not code or code in ("de", "en") or code not in NAMES or _last["signal"] or int(_last.get("words") or 0) < 2:
            return current()
        if text is not None and _key(text) != _last.get("text"):
            return current()
        _last["signal"] = True
    if getattr(_local, "code", None):
        _local.code = code
    else:
        with _lock:
            _last["code"] = code
    if code not in ("de", "en"):
        prefetch(code)
    return current()


# ---------------------------------------------------------------- configured and macOS language

def _mac_languages() -> list[str]:
    try:
        out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return re.findall(r'"?([A-Za-z]{2,3}(?:[-_][A-Za-z0-9]+)*)"?', out.replace("(", " ").replace(")", " "))


@lru_cache(maxsize=1)
def mac_language() -> str | None:
    """First entry of the macOS preferred languages ("de-CH" → "de", "fr-CH" → "fr"). None when unknown."""
    tags = _mac_languages()
    return norm(tags[0]) if tags else None


@lru_cache(maxsize=1)
def mac_locale_tag() -> str | None:
    """First macOS preferred language as a full tag ("de-CH")."""
    tags = _mac_languages()
    return tags[0].replace("_", "-") if tags else None


@lru_cache(maxsize=1)
def mac_region() -> str | None:
    """The Mac's region ("CH"), from AppleLocale ("en_US@rg=chzzzz" → CH, "de_CH" → CH)."""
    try:
        out = subprocess.run(["defaults", "read", "-g", "AppleLocale"], capture_output=True, text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return region_of(out)


def region_of(locale: str) -> str | None:
    m = re.search(r"rg=([a-z]{2})", locale, re.I)
    if m:
        return m.group(1).upper()
    m = re.match(r"[A-Za-z]{2,3}[-_](?:[A-Za-z]{4}[-_])?([A-Za-z]{2}|\d{3})\b", locale)
    return m.group(1).upper() if m else None


def _configured_raw() -> str | None:
    for var in ("SPACEDIVE_LANG", "AUTODO_LANG", "SPACEDIVE_LANG"):
        v = (os.environ.get(var) or "").strip()
        if norm(v):
            return v
    return None


def configured() -> str | None:
    return norm(_configured_raw())


def heard_clearly() -> str | None:
    """The language of the words just heard, only when those words clearly showed it (else None)."""
    code = getattr(_local, "code", None)
    if code:
        return norm(code)
    with _lock:
        return norm(_last["code"]) if _last.get("signal") and _last.get("code") else None


def current() -> str:
    code = getattr(_local, "code", None) or _last["code"] or configured() or mac_language()
    return norm(code) or "en"  # type: ignore[arg-type]


def german() -> bool:
    return current() == "de"


# ---------------------------------------------------------------- fixed texts

_tables: dict[str, dict[str, str]] = {}
_tried: set[tuple[str, str]] = set()  # (code, English) asked once this run, even when it failed
_prefetching: set[str] = set()
_io = threading.Lock()


def _fields(s: str) -> set[str]:
    try:
        return {f for _, f, _, _ in string.Formatter().parse(s) if f is not None}
    except ValueError:
        return {"<bad>"}


def cache_dir() -> Path:
    from spacedive import config

    return Path(os.environ.get("SPACEDIVE_LANG_CACHE") or (config.DATA / "cache" / "lang"))


def builtin(code: str) -> dict[str, str]:
    p = BUILTIN_DIR / f"{code}.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str) and not k.startswith("_")}


def table(code: str) -> dict[str, str]:
    """English text → text in `code`: the built-in table, then what was translated earlier on this Mac."""
    with _io:
        if code not in _tables:
            t_ = builtin(code)
            try:
                cached = json.loads((cache_dir() / f"{code}.json").read_text(encoding="utf-8"))
                t_ = {**{k: v for k, v in cached.items() if isinstance(v, str)}, **t_}  # built-in wins
            except (OSError, ValueError):
                pass
            _tables[code] = t_
        return _tables[code]


def _save(code: str, new: dict[str, str]) -> None:
    with _io:
        _tables.setdefault(code, {}).update(new)
        d = cache_dir()
        p = d / f"{code}.json"
        try:
            d.mkdir(parents=True, exist_ok=True)
            old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            old.update(new)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(old, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
            tmp.replace(p)
        except (OSError, ValueError) as e:
            print(f"  ! lang cache: {e}")


def can_translate() -> bool:
    """A model may translate fixed texts: not in local mode, not switched off, and a key is there."""
    if os.environ.get("SPACEDIVE_TRANSLATE", "on").strip().lower() in ("0", "off", "no", "false"):
        return False
    from spacedive import local

    if local.enabled():
        return False
    try:
        from spacedive.brain import llm

        return bool(llm.key())
    except Exception:  # noqa: BLE001
        return False


TRANSLATE_SYSTEM = """You translate the fixed interface texts of Spacedive, a voice assistant on the Mac, into {lang}.
Short, natural, polite spoken {lang}, the way a native app would say it. Keep every {{placeholder}} exactly as it is
(same name, same braces), keep quotes, «§» and other symbols, keep product names (Spacedive, Spacedive, OpenRouter,
Finder). Answer JSON only: an object with the same English keys and the {lang} texts as values."""
TRANSLATE_MODEL = os.environ.get("SPACEDIVE_TRANSLATE_MODEL", "")  # empty: the fast text model (gpt-6-luna)
TRANSLATE_TIMEOUT_S = float(os.environ.get("SPACEDIVE_TRANSLATE_TIMEOUT", "4"))


def translate(texts: list[str], code: str, *, chat=None) -> dict[str, str]:
    """Translate English texts into `code` with one model call. Returns only the texts that came back with the
    same {placeholders}; the rest stay English. Never raises."""
    texts = [s for s in dict.fromkeys(texts) if s]
    if not texts:
        return {}
    try:
        if chat is None:
            import httpx

            from spacedive.brain import llm

            def chat(system, user, max_tokens):  # noqa: ANN001
                with httpx.Client(timeout=TRANSLATE_TIMEOUT_S) as c:
                    return llm.chat_json(system, user, model=TRANSLATE_MODEL or None, max_tokens=max_tokens, client=c)
        ans = chat(TRANSLATE_SYSTEM.format(lang=name(code)), {s: s for s in texts}, max_tokens=120 + 60 * len(texts))
    except Exception as e:  # noqa: BLE001
        print(f"  ! translate ({code}): {e}")
        return {}
    out = {}
    for s in texts:
        v = ans.get(s) if isinstance(ans, dict) else None
        if isinstance(v, str) and v.strip() and _fields(v) == _fields(s):
            out[s] = _same_edges(s, v)
    return out


def _same_edges(src: str, text: str) -> str:
    """The translation with the source's leading and trailing spaces (" (paused …)" is appended to a sentence)."""
    lead = src[: len(src) - len(src.lstrip())]
    trail = src[len(src.rstrip()):]
    return lead + text.strip() + trail


def catalog() -> list[str]:
    """Every English fixed text the app uses (the keys of the French built-in table, kept complete by
    python -m spacedive.lang_tables)."""
    return list(builtin("fr"))


def prefetch(code: str) -> None:
    """First time a language without a built-in table is heard: translate the whole catalog in the background
    (one call), so later replies need no model at all."""
    code = norm(code) or ""
    if not code or code in LANGS or code in _prefetching or not can_translate():
        return
    _prefetching.add(code)
    missing = [s for s in catalog() if s not in table(code)]
    if not missing:
        return

    def run() -> None:
        got = translate(missing, code)
        if got:
            _save(code, got)

    threading.Thread(target=run, name=f"lang-prefetch-{code}", daemon=True).start()


def tr(en: str, code: str | None = None, **fmt: object) -> str:
    """`en` (English) in language `code` (default: current()). German and English return `en` unchanged:
    callers with a German text use t(de, en)."""
    code = norm(code) if code else current()
    s = en
    if code and code not in ("de", "en"):
        tab = table(code)
        if en in tab:
            s = tab[en]
        elif (code, en) not in _tried and can_translate():
            _tried.add((code, en))
            got = translate([en], code)
            if got:
                _save(code, got)
                s = got[en]
    return s.format(**fmt) if fmt else s


def t(de: str, en: str, **fmt: object) -> str:
    """The text in the current language: German, English, or the English text translated. Keyword arguments
    fill {placeholders}."""
    code = current()
    s = de if code == "de" else en if code == "en" else tr(en, code)
    return s.format(**fmt) if fmt else s


def say_in(code: str | None = None) -> str:
    """For model prompts: the language and spelling user-facing text must be written in."""
    code = norm(code) if code else current()
    if code == "de":
        return "Swiss Standard German (write ss, never ß)"
    return name(code)


def reply_lang(text: str) -> str:
    """The language a reply is spoken in: its own when the text clearly shows it (its script, or 2+ points and a lead
    of 2 over the next language), else the session language. An English page title in a German session gets the
    English voice; "Der Button heisst Submit." stays German."""
    code = _script_lang(text or "")
    if code:
        return code
    s = scores(text or "")
    if s:
        ranked = sorted(s.items(), key=lambda kv: kv[1], reverse=True)
        best, n = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0
        if n >= 2 and n - second >= 2:
            return best
    return current()


def clear_lang(text: str) -> str | None:
    """The text's own language when it clearly shows one (its script, or 2+ points and a lead of 2), else None."""
    code = _script_lang(text or "")
    if code:
        return code
    s = scores(text or "")
    if s:
        ranked = sorted(s.items(), key=lambda kv: kv[1], reverse=True)
        best, n = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0
        if n >= 2 and n - second >= 2:
            return best
    return detect(text or "") or None


def speak(speaker, text: str, **kw):  # noqa: ANN001
    """speaker.say(text) in the reply's language (reply_lang). Passes lang= when the speaker takes it
    (tts.Speaker.say(text, lang=)), else calls it the old way."""
    try:
        params = inspect.signature(speaker.say).parameters
        takes = "lang" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        takes = False
    if takes and "lang" not in kw:
        kw["lang"] = reply_lang(text)
    return speaker.say(text, **kw)


# ---------------------------------------------------------------- listening (speech recognition)

def listen_tag() -> str | None:
    """The locale speech recognition should listen in, before matching it to what the recognizer supports.
    SPACEDIVE_LISTEN_LOCALE, else SPACEDIVE_LANG (a bare code gets the Mac's region: "fr" on a Swiss Mac → fr-CH),
    else the first macOS preferred language ("de-CH"). None: the recognizer's own default."""
    raw = (os.environ.get("SPACEDIVE_LISTEN_LOCALE") or "").strip() or _configured_raw()
    if (raw or "").lower() in ("auto", "detect", "system", "default"):  # "hear which language it is": no fixed locale
        return None
    if raw:
        raw = raw.replace("_", "-")
        code = norm(raw)
        if code and region_of(raw) is None:
            region = mac_region() or DEFAULT_REGION.get(code)
            return f"{code}-{region}" if region else code
        return raw
    return mac_locale_tag()


def pick_locale(want: str | None, supported: list[str], region: str | None = None) -> str | None:
    """Best supported recognizer locale for `want` ("fr", "fr-CH", "pt_BR"). Exact match, else the same language
    in `region`, then in its usual country (fr-FR, pt-PT), else any locale of that language. None: not supported."""
    if not want:
        return None
    sup = {s.replace("_", "-").lower(): s for s in supported}
    w = want.replace("_", "-").lower()
    if w in sup:
        return sup[w]
    code = norm(want)
    if not code:
        return None
    same = sorted(v for k, v in sup.items() if norm(k) == code)
    if not same:
        return None
    for r in (region_of(want), region, DEFAULT_REGION.get(code)):
        if r:
            for s in same:
                if s.replace("_", "-").lower() == f"{code}-{r}".lower():
                    return s
    return same[0]


def listen_code() -> str:
    """Base code of the listening language (for whisper-server's `language`)."""
    return norm(listen_tag()) or "en"


# ---------------------------------------------------------------- threads and tests

@contextlib.contextmanager
def using(code: str | None):
    """Pin the language for this thread (a background job answers in the language it was started in)."""
    prev = getattr(_local, "code", None)
    _local.code = norm(code)
    try:
        yield
    finally:
        _local.code = prev


def reset() -> None:
    """Forget the last heard language (tests)."""
    with _lock:
        _last["code"] = None
        _last["signal"] = False
        _last["words"] = 0
        _last["text"] = ""
    _local.code = None
