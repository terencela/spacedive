"""Hide secrets before text is logged, written to the audit file, or sent to a model.

    scrub.text("pay with 4111 1111 1111 1111")   → "pay with [card number hidden]"
    scrub.text(screen_text, keep=goal)            → the same, but what the person said stays as it is

What is hidden, each with a readable placeholder:
- API keys and tokens: sk-…, sk_…, ghp_/gho_/ghs_/github_pat_…, xoxb-/xoxp-…, AKIA/ASIA…, AIza…, xi-…, glpat-…, npm_…,
  hf_…, JWT-like eyJ….….…, "Bearer …", and the value after api_key= / token: / secret= / password=.
- Credentials whatever they look like: an Authorization header's value with any scheme (Basic, Token, ApiKey, Digest,
  OAuth or a custom word; the scheme stays), the password in user:password@ of a link, ?key= / &token= / &password=
  in a query, and quoted fields like "api_key": "…".
- The exact values of environment variables named *_KEY, *_TOKEN, *_SECRET, *_PASSWORD.
- Signed links: the signature and credential of a pre-signed URL (X-Amz-Signature, X-Amz-Credential,
  X-Amz-Security-Token, X-Goog-Signature, X-Goog-Credential, Azure SAS sig=, CloudFront Signature/Policy/Key-Pair-Id)
  and connection-string secrets (AccountKey=, SharedAccessKey=, SharedAccessSignature=): the link stays readable,
  what makes it work is hidden. Anyone holding a signed link can use it until it expires.
- Long tokens of no known shape: a run of 24+ letters, digits and -_+/= whose pieces mix upper case, lower case and
  digits with many different characters (a random key or a base64 secret), and keys shown half masked
  ("gsk_ab12****wxyz"). Words, paths, hex hashes, UUIDs, dates, tracking numbers and request or trace ids
  ("req_…", "request id: …") are left as they are.
- IBANs, only when the mod-97 check passes (so a random code is left alone).
- Card numbers, 13–19 digits with a card prefix (2–6), only when the Luhn check passes.

`keep`: text the person said or typed themselves (the goal). A secret that is in it is left visible, so a field
that holds exactly what they asked to type still reads as what they asked for. What they asked to type is never
scrubbed: this module is only used on what goes out (logs, audit, prompts), never on what is typed.
"""
from __future__ import annotations

import os
import re

KEY = "[key hidden]"
TOKEN = "[token hidden]"
CARD = "[card number hidden]"
IBAN = "[IBAN hidden]"
SECRET = "[secret hidden]"
SIGNED = "[signature hidden]"

# Whole-match patterns: the match is replaced by the placeholder.
_WHOLE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}"), TOKEN),  # JWT-like
    (re.compile(r"\bsk-(?:or-v1-|or-|ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{16,}"), KEY),
    (re.compile(r"\b[sr]k_(?:live_|test_)?[A-Za-z0-9]{20,}"), KEY),  # Stripe and ElevenLabs style
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"), TOKEN),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), TOKEN),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"), TOKEN),  # Slack
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), KEY),  # AWS access key id
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), KEY),  # Google
    (re.compile(r"\bxi-[A-Za-z0-9_\-]{16,}"), KEY),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"), TOKEN),  # GitLab
    (re.compile(r"\bnpm_[A-Za-z0-9]{30,}"), TOKEN),
    (re.compile(r"\bhf_[A-Za-z0-9]{30,}"), TOKEN),  # Hugging Face
)
# Name-then-value patterns: the name stays, the value goes.
_NAMED = (
    re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=\-]{12,})"),
    re.compile(r"(?i)(\b(?:api[_-]?key|apikey|x-api-key|xi-api-key|access[_-]?token|auth[_-]?token|client[_-]?secret|"
               r"secret[_-]?key|token|secret|password|passwd|pwd)\b[\"']?\s*[=:]\s*[\"']?)([^\s,;&\"'()\[\]{}<>]{6,})"),
)
# Authorization header or field with any scheme (Basic, Token, ApiKey, Digest, OAuth, a custom word): the scheme stays,
# the credential goes. With no scheme word the whole value goes.
_AUTH_HEADER = re.compile(
    r"(?i)(\bauthorization\"?\s*[:=]\s*\"?)(?:(bearer|basic|token|apikey|api-key|oauth|digest|negotiate|hawk|mac|hmac|"
    r"aws4-hmac-sha256|[a-z][a-z0-9_-]{0,30})\s+)?([^\s\"',;}]{4,}(?:[ ,][a-z]+=\"?[^\s\"',;}]+\"?)*)")
# A scheme word the pattern above does not read (over 31 characters, or with "." or other signs: "Token-v2.1",
# "My.Scheme") followed by a value: everything up to the end of the line or the closing quote goes.
_AUTH_ODD = re.compile(r"(?i)(\bauthorization\"?\s*[:=]\s*\"?)([^\s\"',;}]++)(\s++[^\s\"',;}]{4,}+[^\n\"]*+)")
_PLAIN_SCHEME = re.compile(r"(?i)[a-z][a-z0-9_-]{0,30}")
# A key, token, secret or password in a link's query: the value goes, whatever it looks like (?key=…, &token=…).
_QUERY_SECRET = re.compile(
    r"(?i)([?&;](?:key|api[_-]?key|apikey|access[_-]?token|auth[_-]?token|token|secret|client[_-]?secret|password|"
    r"passwd|pwd)=)([^&#\s\"'<>]+)")
# The same names as a quoted JSON field: "api_key": "<any value>".
_JSON_SECRET = re.compile(
    r"(?i)(\"(?:api[_-]?key|apikey|x-api-key|access[_-]?token|auth[_-]?token|refresh[_-]?token|token|secret|"
    r"client[_-]?secret|secret[_-]?key|password|passwd|private[_-]?key)\"\s*:\s*\")([^\"]{4,})(?=\")")
# A signed link's query: these values are the signature or the credential, whatever they look like.
_SIGNED_PARAM = re.compile(
    r"(?i)([?&;](?:x-amz-signature|x-amz-credential|x-amz-security-token|x-goog-signature|x-goog-credential|"
    r"sig|signature|policy|key-pair-id|x-ms-signature)=)([^&#\s\"'<>]{4,})")
# Outside a query: an AWS SigV4 header's Signature=, Azure connection-string keys (base64, so "/", "+" and "=").
_SIGNED_FIELD = re.compile(
    r"(?i)(\b(?:signature|accountkey|sharedaccesskey|sharedaccesssignature)\"?\s*=\s*\"?)([^\s\"',;&}]{6,})")
# Long tokens of no known shape (see `_random_run`), and a key shown with a "****" mask in the middle.
_RUN = re.compile(r"(?<![A-Za-z0-9_\-+/=*])[A-Za-z0-9_\-+/=*]{24,}(?![A-Za-z0-9_\-+/=*])")
_MASKED = re.compile(r"\b[A-Za-z0-9_\-]{2,}\*{4,}[A-Za-z0-9_\-]{2,}\b")
# Ids people quote to support are never secrets: the value after "request id", "trace id", "cf-ray", "correlation id",
# and req_… / gen-… style ids.
_SUPPORT_LABEL = re.compile(r"(?i)\b(?:request|trace|correlation|span)[\s_-]?id\b[\"':=\s(]*$|\bcf[\s_-]?ray[\"':=\s(]*$")
_SUPPORT_ID = re.compile(r"^(?:req|gen|chatcmpl|msg|run|resp)[_-][A-Za-z0-9]", re.I)


def _random_piece(piece: str) -> bool:
    """A piece that reads as made by a random generator: 20+ characters with upper case, lower case and digits
    mixed all through it, and at least 12 different characters. A hex hash or a UUID has no upper case, a tracking
    number no lower case, and a long CamelCase name ("ReportForQ3Testing2024") has long runs of lower case and its
    digits in one or two places."""
    if len(piece) < 20 or len(set(piece)) < 12:
        return False
    if not (any(c.isupper() for c in piece) and any(c.islower() for c in piece)):
        return False
    if sum(c.isdigit() for c in piece) < 2 or max(map(len, re.findall(r"[a-z]+", piece)), default=0) >= 6:
        return False
    flips = sum(a.isdigit() != b.isdigit() for a, b in zip(piece, piece[1:]))
    return flips >= 3


def _word_piece(piece: str) -> bool:
    """A plain part of a path or a name: lower-case letters, a capitalised word, or a number."""
    return not piece or piece.isdigit() or bool(re.fullmatch(r"[A-Z]?[a-z]+|[a-z]{1,3}\d*", piece))


def _hide_run(m: "re.Match[str]") -> str:
    """The run with its random-looking parts hidden (see `_random_piece`); support ids are kept."""
    run = m.group(0)
    if _SUPPORT_ID.match(run) or _SUPPORT_LABEL.search(m.string[max(0, m.start() - 32):m.start()]):
        return run
    pieces = re.split(r"([-_+/=*]+)", run)
    words = [p for p in pieces[::2] if p]
    # A base64 secret ("wJalr…/K7MD…/bPxR…+…=") is one secret, whatever its slashes: no part of it is a word.
    if not any(_word_piece(p) for p in words) and _random_piece(re.sub(r"[-_+/=*]", "", run)):
        return KEY
    if not any(_random_piece(p) for p in words):
        return run
    # A path or a link with an id in it ("/document/d/<id>/edit"): only that part goes.
    return "".join(KEY if i % 2 == 0 and _random_piece(p) else p for i, p in enumerate(pieces))


_ENV_NAME = re.compile(r"(_API_KEY|_KEY|_TOKEN|_SECRET|_PASSWORD)$")
# IBAN: two letters, two check digits, then 11–30 letters/digits, spaces allowed every few characters.
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b")
# Card: 13–19 digits, single spaces or dashes between groups allowed.
_CARD = re.compile(r"(?<![\d\-])[2-6]\d{3}(?:[ \-]?\d){9,15}(?![\d\-])")
_ALNUM = re.compile(r"[^0-9a-z]+")


def luhn_ok(digits: str) -> bool:
    total, double = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if double:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        double = not double
    return total % 10 == 0


def iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "").upper()
    if not 15 <= len(s) <= 34 or not s[:2].isalpha() or not s[2:4].isdigit():
        return False
    moved = s[4:] + s[:4]
    try:
        number = int("".join(str(int(c, 36)) for c in moved))
    except ValueError:
        return False
    return number % 97 == 1


def _hide_url_login(m: "re.Match[str]") -> str:
    """scheme://user:password@host: the password goes, the user and the host stay. The password may hold "/" or
    "@", so it runs to the last "@" of the token (find/rfind: one pass, no backtracking)."""
    token = m.group(0)
    start = token.find("://")
    at = token.rfind("@")
    if start < 0 or at < start + 3:
        return token
    login = token[start + 3:at]
    colon = login.find(":")
    if colon < 0 or colon == len(login) - 1 or login[colon + 1:].startswith("["):
        return token
    return token[:start + 3] + login[:colon + 1] + SECRET + token[at:]


_TOKEN = re.compile(r"\S+")


def _looks_secret(value: str) -> bool:
    """A value after "token:" or "password=": hidden when it looks made, not a word ("Token: Settings" stays)."""
    if value.startswith("[") or set(value) <= {"•", "*", "●"}:
        return False
    has_digit = any(c.isdigit() for c in value)
    has_alpha = any(c.isalpha() for c in value)
    return len(value) >= 20 or (has_digit and has_alpha) or (len(value) >= 8 and not value.isalpha())


def _flat(s: str) -> str:
    return _ALNUM.sub("", s.lower())


def _env_secrets() -> list[str]:
    return [v for k, v in os.environ.items() if v and len(v) >= 8 and _ENV_NAME.search(k)]


def text(value: object, keep: str = "") -> str:
    """`value` with every secret replaced by a placeholder. Secrets that appear in `keep` stay visible."""
    out = "" if value is None else str(value)
    if not out:
        return out
    kept = _flat(keep) if keep else ""

    def kept_here(found: str) -> bool:
        f = _flat(found)
        return bool(kept) and len(f) >= 4 and f in kept

    for v in _env_secrets():
        if v in out and not kept_here(v):
            out = out.replace(v, KEY)
    for pat, place in _WHOLE:
        out = pat.sub(lambda m, p=place: m.group(0) if kept_here(m.group(0)) else p, out)
    for pat in _NAMED:
        out = pat.sub(lambda m: m.group(1) + SECRET if _looks_secret(m.group(2)) and not kept_here(m.group(2))
                      else m.group(0), out)

    def auth(m: "re.Match[str]") -> str:
        scheme, value = m.group(2), m.group(3)
        if kept_here(value) or value.startswith("[") or (not scheme and not _looks_secret(value)):
            return m.group(0)  # "Authorization: Required" on a settings page stays readable
        return m.group(1) + (scheme + " " if scheme else "") + SECRET

    def odd_auth(m: "re.Match[str]") -> str:
        if _PLAIN_SCHEME.fullmatch(m.group(2)) or m.group(2).startswith("[") or kept_here(m.group(3).strip()):
            return m.group(0)
        return m.group(1) + SECRET

    out = _AUTH_ODD.sub(odd_auth, out)
    out = _AUTH_HEADER.sub(auth, out)
    if "://" in out and "@" in out:
        out = _TOKEN.sub(lambda m: _hide_url_login(m) if "://" in m.group(0) and "@" in m.group(0) else m.group(0), out)
    out = _QUERY_SECRET.sub(lambda m: m.group(0) if kept_here(m.group(2)) or m.group(2).startswith("[")
                            else m.group(1) + SECRET, out)
    out = _JSON_SECRET.sub(lambda m: m.group(0) if kept_here(m.group(2)) or m.group(2).startswith("[")
                           else m.group(1) + SECRET, out)
    out = _SIGNED_PARAM.sub(lambda m: m.group(0) if kept_here(m.group(2)) else m.group(1) + SIGNED, out)
    out = _SIGNED_FIELD.sub(lambda m: m.group(0) if kept_here(m.group(2)) or m.group(2).startswith("[")
                            else m.group(1) + SIGNED, out)
    out = _MASKED.sub(lambda m: m.group(0) if kept_here(m.group(0)) else KEY, out)
    out = _RUN.sub(lambda m: m.group(0) if kept_here(m.group(0)) else _hide_run(m), out)

    def iban(m: re.Match[str]) -> str:
        s = m.group(0)
        for end in range(len(s), 14, -1):  # the match may run into a following word in capitals: try shorter
            part = s[:end].rstrip()
            if part[-1:].isalnum() and iban_ok(part):
                return s if kept_here(part) else IBAN + s[len(part):]
        return s

    def card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits) and not kept_here(digits):
            return CARD
        return m.group(0)

    out = _IBAN.sub(iban, out)
    out = _CARD.sub(card, out)
    return out


def has_secret(value: object) -> bool:
    return text(value) != ("" if value is None else str(value))


def deep(value: object, keep: str = "") -> object:
    """Scrub every string inside dicts and lists (an audit row, a payload). Keys are left alone."""
    if isinstance(value, str):
        return text(value, keep)
    if isinstance(value, dict):
        return {k: deep(v, keep) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [deep(v, keep) for v in value]
    return value
