"""One place for the OpenRouter key: where it comes from, whether it looks right, and whether OpenRouter takes it.

Where Spacedive looks, first match wins (the same order spacedive/config.py loads it):
  1. OPENROUTER_API_KEY in the environment Spacedive started with (a shell `export`). Spacedive.app started from
     the Dock or Finder never sees shell variables, so a key that lives only there works in the terminal only.
  2. OPENROUTER_API_KEY=... in the data folder's .env  (~/Library/Application Support/Spacedive/.env)
  3. OPENROUTER_API_KEY=... in the code folder's .env  (a developer checkout)
  4. the macOS Keychain, service "spacedive", account "openrouter" (where the installer and the app store it)

Checks, in order: present -> looks like an OpenRouter key -> OpenRouter accepts it (GET /api/v1/key, free) ->
money left (GET /api/v1/credits, and the key's own limit). Each problem has one plain message and one fix.
The key itself is never printed or logged: only `sk-or-v1-…1a2b` (last four characters).

    python -m spacedive.apikey check [--json] [--offline]   where the key comes from and whether it works
    python -m spacedive.apikey set                          ask (hidden), check, store in the Keychain (or: pbpaste | … set)
    python -m spacedive.apikey install                      what install.sh runs (OPENROUTER_API_KEY, or ask, or keep)
    python -m spacedive.apikey brief                        one line, for `spacedive` before it starts the app

SPACEDIVE_OPENROUTER_URL / SPACEDIVE_ELEVENLABS_URL point the checks at another server (tests).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import httpx

ENV = "OPENROUTER_API_KEY"
KEYS_PAGE = "https://openrouter.ai/settings/keys"
CREDITS_PAGE = "https://openrouter.ai/settings/credits"
LOW_USD = 0.50  # below this the key still works, but we say so

OK_STATES = ("ok", "low_credits")
# Problems that a new key fixes (the app asks for one); the others keep the key and only warn.
NEEDS_NEW_KEY = ("missing", "malformed", "invalid")


def base_url() -> str:
    return os.environ.get("SPACEDIVE_OPENROUTER_URL", "https://openrouter.ai/api/v1").rstrip("/")


def eleven_url() -> str:
    return os.environ.get("SPACEDIVE_ELEVENLABS_URL", "https://api.elevenlabs.io/v1").rstrip("/")


# ------------------------------------------------------------------ shape

def clean(raw: str) -> str:
    """What people paste: surrounding spaces and quotes, `Bearer `, `OPENROUTER_API_KEY=` (or any other `NAME_API_KEY=`,
    e.g. GEMINI_API_KEY), `export `, a trailing `# comment`."""
    k = re.sub(r"\s+#.*$", "", (raw or "").strip())
    for _ in range(3):
        k = re.sub(r"^(export\s+)?[A-Z][A-Z0-9_]*_API_KEY\s*=\s*", "", k).strip()
        k = re.sub(r"^Bearer\s+", "", k, flags=re.I).strip()
        k = k.strip("\"'`“”‘’ \t\r\n")
    return k


def mask(key: str) -> str:
    """`sk-or-v1-…1a2b`: enough to tell two keys apart, useless to anyone who reads it."""
    if not key:
        return ""
    head = "sk-or-v1-" if key.startswith("sk-or-v1-") else ("sk-or-" if key.startswith("sk-or-") else key[:3])
    return f"{head}…{key[-4:]}" if len(key) > 12 else "…"


def shape(key: str) -> tuple[str, str]:
    """("ok" | "unusual" | "malformed" | "missing", plain reason). No network.

    "unusual": starts right but is not the 73 characters OpenRouter keys have today. Not refused on its own
    (OpenRouter may change the format); if OpenRouter then refuses it, the message says a part is likely missing."""
    if not key:
        return "missing", "No key."
    if re.search(r"\s", key):
        return "malformed", "The key has a space or a line break inside. Copy it again with the copy button on the keys page."
    if key.startswith(("sk-proj-", "sk-svcacct-", "sk-admin-")) or (key.startswith("sk-") and len(key) in (51, 56) and not key.startswith("sk-or-")):
        return "malformed", "That is an OpenAI key. Spacedive needs an OpenRouter key: it starts with sk-or-v1-."
    if key.startswith("sk-ant-"):
        return "malformed", "That is an Anthropic key. Spacedive needs an OpenRouter key: it starts with sk-or-v1-."
    if key.startswith("AIza"):
        return "malformed", "That is a Google key. Spacedive needs an OpenRouter key: it starts with sk-or-v1-."
    if key.startswith("sk_") and len(key) >= 40:
        return "malformed", "That looks like an ElevenLabs key (it goes in ELEVENLABS_API_KEY). Spacedive needs an OpenRouter key: it starts with sk-or-v1-."
    if not key.startswith("sk-or-"):
        return "malformed", "That is not an OpenRouter key. OpenRouter keys start with sk-or-v1-."
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
        return "malformed", "The key has characters a key never has (quotes, dots or symbols). Copy it again."
    if len(key) < 30:
        return "malformed", f"The key is only {len(key)} characters long; OpenRouter keys have 73. Part of it is missing. Copy it again."
    if key.startswith("sk-or-v1-") and re.fullmatch(r"[0-9a-f]{64}", key[9:]):
        return "ok", ""
    return "unusual", f"The key is {len(key)} characters long; OpenRouter keys usually have 73."


# ------------------------------------------------------------------ where it comes from

@dataclass
class Source:
    where: str      # environment | data_env | code_env | keychain
    label: str      # plain words for people
    key: str = field(repr=False)


def _env_file_key(path: Path, name: str = ENV) -> str:
    try:
        for ln in path.read_text().splitlines():
            ln = re.sub(r"^export\s+", "", ln.strip())  # read exactly like spacedive/config.py reads .env (so both agree on the winner)
            if ln and not ln.startswith("#") and "=" in ln and ln.split("=", 1)[0].strip() == name:
                return ln.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def data_dir() -> Path:
    h = os.environ.get("SPACEDIVE_HOME") or os.environ.get("AUTODO_HOME") or os.environ.get("SPACEDIVE_HOME")
    return Path(h) if h else Path.home() / "Library" / "Application Support" / "Spacedive"


def code_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def sources(environ: dict | None = None, data: Path | None = None, code: Path | None = None,
            keychain_read: Callable[[], str] | None = None) -> list[Source]:
    """Every place that holds a key, in the order Spacedive uses them (the first one wins).

    spacedive/config.py copies .env values into the environment and, when there is none, the Keychain key too. So an
    environment value equal to one of those is reported as that place, and "environment" means a key that exists
    only in the shell."""
    env = os.environ if environ is None else environ
    data = data_dir() if data is None else data
    code = code_dir() if code is None else code
    if keychain_read is None:
        from spacedive import keychain

        keychain_read = keychain.read
    found: list[Source] = []
    files = [("data_env", data / ".env"), ("code_env", code / ".env")]
    seen_files: set[Path] = set()
    for where, path in files:
        rp = path.resolve() if path.exists() else path
        if rp in seen_files:
            continue
        seen_files.add(rp)
        k = clean(_env_file_key(path))
        if k:
            found.append(Source(where, f"the file {path}", k))
    try:
        kc = clean(keychain_read() or "")
    except Exception:  # noqa: BLE001  (a locked or missing Keychain is "no key there")
        kc = ""
    if kc:
        found.append(Source("keychain", 'the macOS Keychain (service "spacedive")', kc))
    shell = clean(env.get(ENV, "") or "")
    if shell and shell not in {s.key for s in found}:
        found.insert(0, Source("environment", f"the shell variable {ENV}", shell))
    return found


def _stray_names(environ: dict | None, data: Path | None, code: Path | None) -> list[tuple[str, str]]:
    """Names that look like an OpenRouter key but are not the one Spacedive reads (OPENROUTER_KEY, OPENROUTER_API_KEY_X…)."""
    out: list[tuple[str, str]] = []
    pat = re.compile(r"^(?:export\s+)?(OPENROUTER[A-Z0-9_]*|OPEN_ROUTER[A-Z0-9_]*)\s*=\s*\S")
    for path in dict.fromkeys(((data if data is not None else data_dir()) / ".env", (code if code is not None else code_dir()) / ".env")):
        try:
            for ln in path.read_text().splitlines():
                m = pat.match(ln.strip())
                if m and m.group(1) != ENV:
                    out.append((m.group(1), f"the file {path}"))
        except OSError:
            pass
    env = os.environ if environ is None else environ
    for k, v in env.items():
        if (k.startswith("OPENROUTER") or k.startswith("OPEN_ROUTER")) and k != ENV and v and clean(v).startswith("sk-or-") \
                and not any(k == n for n, _ in out):
            out.append((k, "the environment"))
    return out


@dataclass
class Resolution:
    key: str = field(repr=False)
    source: Source | None
    all: list[Source]
    app_key: str = field(default="", repr=False)   # what Spacedive.app (no shell variables) would use
    app_source: Source | None = None
    notes: list[str] = field(default_factory=list)


def resolve(**kw) -> Resolution:
    """The key that wins, plus plain notes when two places disagree or the app would use a different key."""
    srcs = sources(**kw)
    win = srcs[0] if srcs else None
    app = next((s for s in srcs if s.where != "environment"), None)
    notes: list[str] = []
    # A shell-only key is covered by the terminal-vs-app note below; compare what the app uses with what it hides.
    top = app if win and win.where == "environment" else win
    for s in (srcs[srcs.index(top) + 1:] if top else []):
        if s.key != top.key:
            notes.append(f"Two different keys: {mask(top.key)} in {top.label} wins over {mask(s.key)} in {s.label}. "
                         f"Keep one: remove the other, or run `spacedive key set` to store one key everywhere.")
    # A key under another name only matters when no OPENROUTER_API_KEY was found at all.
    for name, where in ([] if srcs else _stray_names(kw.get("environ"), kw.get("data"), kw.get("code"))):
        notes.append(f"{name} in {where} is not read by Spacedive; it reads {ENV}. To use that key, rename the line to "
                     f"{ENV}, or run `spacedive key set` and paste it.")
    if win and win.where == "environment":
        if app is None:
            notes.append(f"The key is only in this shell ({ENV}). Spacedive.app does not see shell variables, so it "
                         "will ask for a key. Store it once: spacedive key set")
        elif app.key != win.key:
            notes.append(f"This terminal uses {mask(win.key)} from {ENV}; Spacedive.app uses {mask(app.key)} from {app.label}.")
    return Resolution(win.key if win else "", win, srcs, app.key if app else "", app, list(dict.fromkeys(notes)))


# ------------------------------------------------------------------ does OpenRouter take it

@dataclass
class KeyStatus:
    status: str          # ok | low_credits | missing | malformed | invalid | no_credits | key_limit | rate_limited | server_error | offline | unchecked
    message: str         # one plain sentence
    fix: str = ""        # the exact next step ("" when nothing to do)
    masked: str = ""
    source: str = ""
    usd_left: float | None = None
    ms: int = 0

    @property
    def ok(self) -> bool:
        return self.status in OK_STATES or self.status == "unchecked"

    def line(self) -> str:
        where = f" from {self.source}" if self.source else ""
        who = f"{self.masked}{where}: " if self.masked else ""
        return f"{who}{self.message}" + (f" Fix: {self.fix}" if self.fix else "")


FIX_NEW_KEY = f"Make a key at {KEYS_PAGE}, then run: spacedive key set"


def _money(x: float | None) -> str:
    return "" if x is None else f"${x:,.2f}"


def check(key: str, client: httpx.Client | None = None, offline: bool = False, timeout: float = 8.0) -> KeyStatus:
    """Shape first, then OpenRouter (key info + credits; both free). Never raises."""
    key = clean(key)
    m = mask(key)
    sh, why = shape(key)
    if sh == "missing":
        return KeyStatus("missing", "No OpenRouter key found (shell, .env or Keychain).", FIX_NEW_KEY)
    if sh == "malformed":
        return KeyStatus("malformed", why, FIX_NEW_KEY, m)
    if offline:
        return KeyStatus("unchecked", "Looks like an OpenRouter key (not checked online).", "", m)
    c = client or httpx.Client(timeout=timeout)
    t0 = time.monotonic()
    try:
        try:
            r = c.get(f"{base_url()}/key", headers={"Authorization": f"Bearer {key}"})
        except httpx.TimeoutException:
            return KeyStatus("offline", "openrouter.ai did not answer in time.",
                             "Check the internet connection (Wi-Fi, VPN, proxy), then try again: spacedive key", m,
                             ms=int((time.monotonic() - t0) * 1000))
        except httpx.HTTPError:
            return KeyStatus("offline", "No connection to openrouter.ai.",
                             "Check the internet connection (Wi-Fi, VPN, proxy), then try again: spacedive key", m,
                             ms=int((time.monotonic() - t0) * 1000))
        st = _from_response(r.status_code, _json(r), key, sh, why, m)
        if st.status == "ok":
            st = _with_credits(st, c, key)
        st.ms = int((time.monotonic() - t0) * 1000)
        return st
    finally:
        if client is None:
            c.close()


def _json(r: httpx.Response) -> dict:
    try:
        d = r.json()
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _from_response(code: int, body: dict, key: str, sh: str, why: str, m: str) -> KeyStatus:
    if code in (401, 403):
        hint = f" {why} Part of it may be missing." if sh == "unusual" else ""
        return KeyStatus("invalid", f"OpenRouter does not know this key (it was deleted, disabled or mistyped).{hint}", FIX_NEW_KEY, m)
    if code == 402:
        return KeyStatus("no_credits", "The OpenRouter account has no credits left.", f"Add credits at {CREDITS_PAGE} (5 dollars last a long time).", m)
    if code == 429:
        return KeyStatus("rate_limited", "OpenRouter says: too many requests right now.", "Wait a minute, then try again. The key itself is fine.", m)
    if code >= 500:
        return KeyStatus("server_error", f"OpenRouter has a problem right now (error {code}).",
                         "Try again in a few minutes; status page: https://status.openrouter.ai", m)
    if code != 200:
        return KeyStatus("server_error", f"OpenRouter answered with an unexpected error {code}.", "Try again in a minute.", m)
    data = body.get("data") or {}
    left = data.get("limit_remaining")
    if isinstance(left, (int, float)) and left <= 0:
        lim = data.get("limit")
        return KeyStatus("key_limit", f"This key reached its own spending limit{' of ' + _money(lim) if isinstance(lim, (int, float)) else ''}.",
                         f"Raise the limit of this key at {KEYS_PAGE}, or make a new key.", m, usd_left=0.0)
    return KeyStatus("ok", "OpenRouter accepts the key.", "", m, usd_left=float(left) if isinstance(left, (int, float)) else None)


def _with_credits(st: KeyStatus, c: httpx.Client, key: str) -> KeyStatus:
    """Account balance (total credits minus usage). The key may also have its own lower limit: the smaller one counts."""
    try:
        r = c.get(f"{base_url()}/credits", headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError:
        return st
    if r.status_code == 402:
        return KeyStatus("no_credits", "The OpenRouter account has no credits left.", f"Add credits at {CREDITS_PAGE}.", st.masked, usd_left=0.0)
    if r.status_code != 200:
        return st  # some key types cannot read the balance; the key itself works
    d = _json(r).get("data") or {}
    tc, tu = d.get("total_credits"), d.get("total_usage")
    if not isinstance(tc, (int, float)) or not isinstance(tu, (int, float)):
        return st
    acct = float(tc) - float(tu)
    left = acct if st.usd_left is None else min(acct, st.usd_left)
    if acct <= 0:
        return KeyStatus("no_credits", "The OpenRouter account has no credits left.",
                         f"Add credits at {CREDITS_PAGE} (5 dollars last a long time).", st.masked, usd_left=0.0)
    if left < LOW_USD:
        return KeyStatus("low_credits", f"The key works, but only {_money(left)} is left.", f"Add credits soon at {CREDITS_PAGE}.",
                         st.masked, usd_left=left)
    return KeyStatus("ok", f"OpenRouter accepts the key; {_money(left)} left.", "", st.masked, usd_left=left)


def current(offline: bool = False, client: httpx.Client | None = None, for_app: bool = False, **kw) -> tuple[KeyStatus, Resolution]:
    """Find the key the way Spacedive does and check it. for_app=True: the key Spacedive.app would use."""
    res = resolve(**kw)
    key, src = (res.app_key, res.app_source) if for_app else (res.key, res.source)
    st = check(key, client=client, offline=offline)
    st.source = src.label if src else ""
    return st, res


# ------------------------------------------------------------------ ElevenLabs (optional: nicer voice)

def eleven_key() -> tuple[str, str]:
    k = clean(os.environ.get("ELEVENLABS_API_KEY", ""))
    if k:
        return k, "ELEVENLABS_API_KEY"
    for p in (data_dir() / ".env", code_dir() / ".env"):
        k = clean(_env_file_key(p, "ELEVENLABS_API_KEY"))
        if k:
            return k, f"the file {p}"
    return "", ""


def check_elevenlabs(key: str, client: httpx.Client | None = None, timeout: float = 8.0) -> KeyStatus:
    """Optional key. No key: replies use the Mac's own voice (status "unchecked", no problem)."""
    if not key:
        return KeyStatus("unchecked", "Not set: spoken replies use the Mac's own voice (free). Optional.")
    m = f"{key[:3]}…{key[-4:]}" if len(key) > 10 else "…"
    fallback = " Until then replies use the Mac's own voice."
    if key.startswith("sk-or-"):
        return KeyStatus("malformed", "ELEVENLABS_API_KEY holds an OpenRouter key.",
                         "Put the ElevenLabs key there (elevenlabs.io > Developers > API keys), or remove the line." + fallback, m)
    c = client or httpx.Client(timeout=timeout)
    t0 = time.monotonic()
    try:
        try:
            r = c.get(f"{eleven_url()}/user", headers={"xi-api-key": key})
        except httpx.HTTPError:
            return KeyStatus("offline", "No connection to api.elevenlabs.io.", "Check the internet connection." + fallback, m)
        ms = int((time.monotonic() - t0) * 1000)
        detail = _json(r).get("detail") or {}
        status = detail.get("status") if isinstance(detail, dict) else ""
        if r.status_code in (400, 401, 403) and status == "missing_permissions":
            return KeyStatus("ok", "ElevenLabs accepts the key (it may not read account details, which is fine).", "", m, ms=ms)
        if r.status_code in (400, 401, 403):
            return KeyStatus("invalid", "ElevenLabs does not accept this key.",
                             "Make a new key at elevenlabs.io > Developers > API keys, put it in ELEVENLABS_API_KEY." + fallback, m, ms=ms)
        if r.status_code == 429:
            return KeyStatus("rate_limited", "ElevenLabs says: too many requests right now.", "Wait a minute.", m, ms=ms)
        if r.status_code != 200:
            return KeyStatus("server_error", f"ElevenLabs answered with error {r.status_code}.", "Try again later." + fallback, m, ms=ms)
        sub = _json(r).get("subscription") or {}
        used, limit = sub.get("character_count"), sub.get("character_limit")
        if isinstance(used, int) and isinstance(limit, int) and limit > 0:
            left = limit - used
            if left <= 0:
                return KeyStatus("no_credits", "ElevenLabs: no characters left this month.",
                                 "Upgrade or wait for the monthly reset at elevenlabs.io." + fallback, m, ms=ms)
            return KeyStatus("ok", f"ElevenLabs accepts the key; {left:,} characters left this month.", "", m, ms=ms)
        return KeyStatus("ok", "ElevenLabs accepts the key.", "", m, ms=ms)
    finally:
        if client is None:
            c.close()


# ------------------------------------------------------------------ store

def store(key: str, data: Path | None = None, keychain_write: Callable[[str], bool] | None = None) -> tuple[str, list[str]]:
    """Store the key so it wins next time: Keychain first; then remove a different key from the data folder's .env
    (it would win over the Keychain). Keychain refused or off: a 0600 .env in the data folder.
    Returns (where, notes)."""
    from spacedive import keychain

    key = clean(key)
    data = data_dir() if data is None else data
    envf = data / ".env"
    notes: list[str] = []
    if (keychain_write or keychain.write)(key):
        if envf.exists():
            lines = envf.read_text().splitlines()
            keep = [ln for ln in lines if not re.match(rf"^\s*(export\s+)?{ENV}\s*=", ln)]
            if len(keep) != len(lines):
                envf.write_text("\n".join(keep) + ("\n" if keep else ""))
                notes.append(f"removed the old key line from {envf} (it would have won over the Keychain)")
        os.environ[ENV] = key
        return "keychain", notes
    data.mkdir(parents=True, exist_ok=True)
    lines = [ln for ln in (envf.read_text().splitlines() if envf.exists() else []) if not re.match(rf"^\s*(export\s+)?{ENV}\s*=", ln)]
    lines.append(f"{ENV}={key}")
    tmp = envf.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.chmod(0o600)
    tmp.replace(envf)
    envf.chmod(0o600)
    os.environ[ENV] = key
    return str(envf), notes


# ------------------------------------------------------------------ command line

def stored_where(where: str) -> str:
    return 'the macOS Keychain (service "spacedive")' if where == "keychain" else f"{where} (readable by you only)"


def _ask_hidden(prompt: str) -> str:
    import getpass

    try:
        return getpass.getpass(prompt)  # reads /dev/tty, also when stdin is a pipe (curl | sh)
    except (EOFError, KeyboardInterrupt, OSError):
        return ""


def _can_ask() -> bool:
    if os.environ.get("SPACEDIVE_NO_PROMPT", "0") in ("1", "true", "yes"):
        return False
    try:
        os.close(os.open("/dev/tty", os.O_RDWR))  # (open(..., "r+") fails on a terminal: not seekable)
        return True
    except OSError:
        return False


def ask_and_store(out=print, ask: Callable[[str], str] = _ask_hidden, tries: int = 3, client: httpx.Client | None = None,
                  data: Path | None = None, keychain_write: Callable[[str], bool] | None = None, offline: bool = False) -> KeyStatus | None:
    """Hidden prompt, check, store. None when skipped (empty answer) or refused three times."""
    for _ in range(tries):
        key = clean(ask("Paste your OpenRouter key (input hidden, Enter to skip): "))
        if not key:
            out("  skipped. Add it later with: spacedive key set")
            return None
        st = check(key, client=client, offline=offline)
        if st.status in NEEDS_NEW_KEY:
            out(f"  {st.message}")
            continue
        where, notes = store(key, data=data, keychain_write=keychain_write)
        out(f"  {st.masked}: {st.message}" + (f" {st.fix}" if st.fix else ""))
        out(f"  stored in {stored_where(where)}")
        for n in notes:
            out(f"  {n}")
        return st
    out(f"  no key stored. Make one at {KEYS_PAGE}, then run: spacedive key set")
    return None


def _report(st: KeyStatus, res: Resolution, el: KeyStatus | None, out=print) -> None:
    mark = "ok" if st.status in OK_STATES else ("?" if st.status in ("unchecked",) else "PROBLEM")
    out(f"OpenRouter key: {mark}")
    if st.masked:
        out(f"  key:    {st.masked}  (from {st.source})")
    out(f"  check:  {st.message}" + (f"  ({st.ms} ms)" if st.ms else ""))
    if st.fix:
        out(f"  fix:    {st.fix}")
    for n in res.notes:
        out(f"  note:   {n}")
    if res.all:
        out("  order:  " + " > ".join(f"{s.where}{'*' if s is res.source else ''}" for s in res.all) + "   (* = used)")
    if el is not None:
        out(f"ElevenLabs key (optional): {'ok' if el.status == 'ok' else ('-' if el.status == 'unchecked' else 'PROBLEM')}")
        if el.masked:
            out(f"  key:    {el.masked}  (from {el.source})")
        out(f"  check:  {el.message}")
        if el.fix:
            out(f"  fix:    {el.fix}")



# ------------------------------------------------------------------ a failed command, in one plain sentence

EXPLAIN_EVERY_S = 60.0  # the same sentence at most once a minute (a burst of failures is said once)
_said: dict[str, float] = {}
_HTTP_CODE = re.compile(r"\bHTTP (\d{3})\b")


def _explain_kind(exc: BaseException) -> tuple[str, str]:
    """(kind, provider message) for an error from a model request: invalid | no_credits | rate_limited |
    server_error | offline | missing | provider | "" (not a key or connection problem)."""
    from spacedive.brain import providers

    code: int | None = None
    if isinstance(exc, providers.ProviderError):  # raised directly (or re-raised by a caller from a 424 answer)
        return "provider", str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if _out_of_credit(exc.response):  # OpenAI-style 429 "insufficient_quota", Gemini billing: no credits, not a wait
            return "no_credits", ""
        if code == providers.FAILED_STATUS:  # the ChatGPT plan / Gemini key behind the zero-key hook said why
            try:
                said = str(((exc.response.json() or {}).get("error") or {}).get("message") or "")
            except (ValueError, AttributeError):
                said = ""
            return "provider", said
    elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "offline", ""
    elif isinstance(exc, httpx.TimeoutException):
        return "server_error", ""
    elif isinstance(exc, (RuntimeError, SystemExit)):
        text = str(exc.code if isinstance(exc, SystemExit) else exc)
        if "API_KEY is not set" in text:
            return "missing", ""
        if "connection failed" in text.lower():  # spacedive/brain/policy.py post_json, Gemini
            return "offline", ""
        m = _HTTP_CODE.search(text)  # "Model provider returned HTTP 402; no action executed."
        code = int(m.group(1)) if m else None
    if code is None:
        return "", ""
    if code in (401, 403):
        return "invalid", ""
    if code == 402:
        return "no_credits", ""
    if code == 429:
        return "rate_limited", ""
    if code >= 500:
        return "server_error", ""
    return "", ""


# Error codes that mean the account is out of money or plan quota, whatever the HTTP status says.
_NO_CREDIT_CODES = {"insufficient_quota", "billing_hard_limit_reached", "quota_exceeded", "out_of_usage",
                    "credit_balance_too_low", "insufficient_credits", "payment_required"}


def _error_fields(response: httpx.Response) -> list[str]:
    try:
        err = (response.json() or {}).get("error")
    except (ValueError, AttributeError, TypeError):
        return []
    if not isinstance(err, dict):
        return [str(err).lower()] if err else []
    return [str(err.get(k) or "").lower() for k in ("code", "type", "status", "message")]


def _out_of_credit(response: httpx.Response) -> bool:
    code, kind, status, message = (_error_fields(response) + ["", "", "", ""])[:4]
    if code in _NO_CREDIT_CODES or kind in _NO_CREDIT_CODES:
        return True
    return status == "resource_exhausted" and "billing" in message  # Gemini: the free tier is used up, billing needed


def _provider_name(exc: BaseException) -> str:
    """Who answered, from the request's host: "OpenRouter" (also the default), "Gemini", "OpenAI" or "local"."""
    try:
        host = (exc.request.url.host or "").lower()  # type: ignore[attr-defined]
    except (AttributeError, RuntimeError):
        return "OpenRouter"
    if "generativelanguage" in host or host.endswith("googleapis.com"):
        return "Gemini"
    if host.endswith("openai.com"):
        return "OpenAI"
    if host in ("127.0.0.1", "localhost", "::1", "[::1]"):
        return "local"
    return "OpenRouter"


def _wait_line(exc: BaseException) -> str:
    """ "Try again in N s." when the server said how long to wait (Retry-After, at most 5 minutes)."""
    from spacedive import lang
    from spacedive.brain import http_retry

    response = getattr(exc, "response", None) if isinstance(exc, httpx.HTTPStatusError) else None
    wait = http_retry.retry_after(response)
    if wait is None or wait > 300:
        return ""
    n = max(1, round(wait))
    return " " + lang.t(f"Versuch es in {n} s wieder.", f"Try again in {n} s.")


def explain(exc: BaseException, *, clock: Callable[[], float] = time.monotonic, again: bool = False) -> str | None:
    """One plain sentence (German or English, the language in use) for a command that failed because of the key,
    the account, the provider or the connection: refused key (401/403), no credits (402), too many requests (429),
    the provider's own problem (5xx, a timeout), no internet, no key, or the ChatGPT plan's own reason (424 from the
    zero-key hook). None: not such a problem (keep the real error). "" (empty): the same sentence was already given
    less than a minute ago; say nothing new. again=True: the reply to a command, always said (never "")."""
    from spacedive import lang
    from spacedive.brain import providers

    kind, said = _explain_kind(exc)
    if not kind:
        return None
    text = {
        "invalid": lang.t("OpenRouter kennt diesen Schlüssel nicht (gelöscht, deaktiviert oder vertippt). Lege einen neuen an "
                          "auf openrouter.ai/settings/keys und füge ihn in den Einstellungen ein.",
                          "OpenRouter does not know this key (it was deleted, disabled or mistyped). Make a new one at "
                          "openrouter.ai/settings/keys and paste it in Settings."),
        "no_credits": lang.t("Dein OpenRouter-Guthaben ist leer. Lade es auf openrouter.ai auf.",
                             "Your OpenRouter account has no credits. Add some on openrouter.ai."),
        "rate_limited": lang.t("OpenRouter bremst gerade. Versuch es in einer Minute.",
                               "OpenRouter is rate limiting right now. Try again in a minute."),
        "server_error": lang.t("Der Modelldienst hat gerade ein Problem. Versuch es gleich noch einmal.",
                               "The model service has a problem right now. Try again in a moment."),
        "offline": lang.t("Ich komme nicht ins Internet. Prüfe die Verbindung.",
                          "I can't reach the internet. Check the connection."),
        "missing": providers.no_model_line(),
        "provider": said or lang.t("Das Modell konnte nicht antworten. Es wurde nichts ausgeführt.",
                                   "The model could not answer. Nothing was executed."),
    }[kind]
    name = _provider_name(exc)
    if name != "OpenRouter" and kind in ("invalid", "no_credits", "rate_limited"):  # never blame OpenRouter for Gemini
        who_de, who_en = ("das lokale Modell", "the local model") if name == "local" else (name, name)
        text = {
            "invalid": lang.t(f"{who_de} nimmt diesen Schlüssel nicht an. Prüfe ihn in den Einstellungen.",
                              f"{who_en} does not accept this key. Check it in Settings."),
            "no_credits": lang.t(f"Bei {who_de} ist kein Guthaben oder Kontingent mehr übrig.",
                                 f"{who_en} says there are no credits or quota left on this account."),
            "rate_limited": lang.t(f"{who_de} bremst gerade.", f"{who_en} is rate limiting right now."),
        }[kind]
        text = text[:1].upper() + text[1:]
        if kind == "rate_limited" and not _wait_line(exc):
            text += lang.t(" Versuch es in einer Minute.", " Try again in a minute.")
    if kind in ("rate_limited", "server_error"):
        wait = _wait_line(exc)
        if wait:  # the server said how long: that replaces the vague "in a minute / in a moment"
            for vague in (" Versuch es in einer Minute.", " Try again in a minute.",
                          " Versuch es gleich noch einmal.", " Try again in a moment."):
                text = text.replace(vague, "")
            text += wait
    now = clock()
    last = _said.get(text)
    if not again and last is not None and now - last < EXPLAIN_EVERY_S:
        return ""
    _said[text] = now
    return text


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args and not args[0].startswith("-") else "check"
    from spacedive import local

    if cmd in ("-h", "--help", "help") or "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    if cmd == "check":
        if local.enabled():
            print("Local only mode: no OpenRouter key is needed or sent.")
            return 0
        st, res = current(offline="--offline" in args)
        ek, esrc = eleven_key()
        el = None if "--offline" in args else check_elevenlabs(ek)
        if el is not None and esrc:
            el.source = esrc
        if "--json" in args:
            print(json.dumps({"openrouter": asdict(st), "notes": res.notes, "order": [s.where for s in res.all],
                              "used": res.source.where if res.source else "", "elevenlabs": asdict(el) if el else None}, indent=2))
        else:
            _report(st, res, el)
        return 0 if st.ok else 1
    if cmd == "brief":  # one line before `spacedive` starts the app; never blocks the start
        if local.enabled():
            print("Key: not needed (local only).")
            return 0
        st, res = current(for_app=True, client=httpx.Client(timeout=3.0))
        print(f"Key: {st.line()}")
        for n in res.notes:
            print(f"  note: {n}")
        return 0
    if cmd == "set":  # hidden prompt, or from a pipe: pbpaste | spacedive key set
        piped = not sys.stdin.isatty()
        if piped:
            raw = sys.stdin.read()
            ask: Callable[[str], str] = lambda _p: raw  # noqa: E731
        elif _can_ask():
            ask = _ask_hidden
        else:
            print("No terminal to ask in. Run `spacedive key set` in Terminal, or: pbpaste | spacedive key set")
            return 2
        st = ask_and_store(ask=ask, tries=1 if piped else 3)
        if not st:
            return 1
        res = resolve()
        if res.app_key and res.app_key != clean(os.environ.get(ENV, "")):
            print(f"  note: Spacedive.app will still use {mask(res.app_key)} from {res.app_source.label if res.app_source else '?'}, "
                  "which comes first. Remove that line to use the new key.")
        for n in res.notes:
            print(f"  note: {n}")
        print("  If Spacedive is running, restart it to use the new key: spacedive stop; spacedive")
        return 0
    if cmd == "install":  # install.sh step 5
        offline = os.environ.get("SPACEDIVE_OFFLINE", "0") == "1"  # installer test mode: no network at all
        given = clean(os.environ.get(ENV, ""))
        if given:
            st = check(given, offline=offline)
            if st.status in NEEDS_NEW_KEY:
                print(f"  OPENROUTER_API_KEY: {st.message}\n  {st.fix}")
                return 3
            where, notes = store(given)
            print(f"  {st.masked}: {st.message}" + (f" {st.fix}" if st.fix else ""))
            print(f"  stored in {stored_where(where)}")
            for n in notes:
                print(f"  {n}")
            return 0
        os.environ.pop(ENV, None)
        st, res = current(for_app=True, offline=offline)
        if st.status not in ("missing",):
            print(f"  already stored: {st.line()}")
            for n in res.notes:
                print(f"  note: {n}")
            if st.status not in NEEDS_NEW_KEY:
                return 0
            print("  That key does not work. Paste a new one.")
        if not _can_ask():
            print("  no terminal to ask in. Spacedive asks for the key when you open it, or run: spacedive key set")
            return 0
        print(f"  Spacedive uses OpenRouter for its model calls. Make a key at {KEYS_PAGE}")
        ask_and_store(offline=offline)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
