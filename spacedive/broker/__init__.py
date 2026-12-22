"""Approval broker: nothing that changes the screen, a file or a website happens without a yes.

Pointing, scrolling, waiting and reading are free. Everything else (click, type, key, MCP writes,
browser clicks/fills, shell) asks the approver first. Every decision is appended to
runs/audit.jsonl, one JSON object per line, chained by hash so a changed line shows (spacedive/audit.py,
`spacedive audit verify`); secrets in it are hidden (spacedive/scrub.py).

Before any of that, spacedive/safety.py: while everything is paused, or in an app set read-only, a step that is not free
is refused and never asked. When the screen tried to give orders, the next step that is not free asks first. A risky
step's question carries what it would send (`Request.payload`, the countdown's `detail`). A step that quits an app
or closes a window or tab (⌘Q, ⌘W, ⌥⌘W, ⌃W, Quit … in a menu, a script's quit) asks every time, whatever the
policy or an earlier "Always allow" says (spacedive/broker/closing.py).

Approvers:
- KeyApprover (alias F8Approver): caption "…? § = ja"; pressing the talk key within the timeout is yes,
  anything else is no. The key listener in main.py calls `answer_pending(True, at=<key down time>)` before it starts
  listening; a press from before the question opened is not an answer (typed-ahead keys never answer).
- TerminalApprover: y/N prompt on the terminal (for `spacedive --goal`); keys typed before it opened are thrown away.
- AutoApprover: fixed answer (tests; SPACEDIVE_APPROVE=all for development only).
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from spacedive.broker import words
from spacedive.broker.words import found as risk_word
from spacedive.broker.words import risky


class _RiskWords:
    """RISKY.search(text): the risk word in `text` or None. The reading is spacedive/broker/words.py `risky` (odd letters,
    hidden characters and accents read the way a person sees them; send, delete, pay, sign in … in many languages)."""

    def search(self, text: str) -> str | None:
        return risk_word(text) or None


RISKY = _RiskWords()
# Never run, whatever the policy, an "Always allow" or the approver says: commands that fetch a script from the
# internet and run it, run as the administrator (sudo), take the Mac's own protections off, or wipe a disk or a
# folder tree. Checked on what would be typed into a terminal or a code editor and on every script, shell or tool
# call, after `shell_plain` undoes the shell's own disguises. The person can still run them by hand.
_SHELLS = r"(?:(?:ba|z|da|k|a|c|tc|mk|ya)?sh|fish)\b"
_RUNNERS = r"(?:python[0-9.]*|perl[0-9.]*|ruby[0-9.]*|node(?:js)?|php[0-9.]*|osascript)\b"
_FETCH = r"\b(?:curl|wget|fetch)\b"
# Programs that run the command after them: `| env -i sh`, `| xargs -0 sh -c`, `| nohup bash`, `| arch -arm64 sh`.
_WRAPPERS = (r"(?:env|command|exec|nohup|xargs|busybox|nice|setsid|time|stdbuf|timeout|sudo|doas|caffeinate|"
             r"unbuffer|arch|ionice|chrt|flock)")
# A pipe that is not `||` and not an empty table cell (`| curl | 8.4 | | bash |`).
_PIPE = r"(?<!\|)(?<!\|\s)\|(?!\|)&?"
# What a download is piped into: a shell or an interpreter, also behind wrappers, any number of brackets (`((sh))`),
# "$SHELL", `source /dev/stdin`, a quoted path ("/my dir/sh"), `which sh` in backquotes or $(…), or a glob as the
# command name (/bin/s?, /bin/[b]ash). Possessive repeats keep the check linear on long odd input.
_TARGET = (rf"(?:[({{]\s*+)*+"
           rf"(?:(?:(?:[\w./-]*/)?{_WRAPPERS}\b[^|;&()\n]*?\s)?"
           rf"(?:(?:[\w./-]*/)?(?:{_SHELLS}|{_RUNNERS})|[\"']?\$\{{?SHELL\b|[\"'][^\"'\n]*/{_SHELLS}[\"']"
           rf"|(?:source|\.)\s++(?:/dev/stdin|/dev/fd/0|-)(?=\s|$|[;&|)])"
           rf"|(?:`|\$\()[^`)|;&\n]*?\b(?:{_SHELLS}|{_RUNNERS}))"
           rf"|(?:{_WRAPPERS}\s++(?:-\S++\s++)*+)?(?:[\w./-]*/)?[\w.-]*+(?:\?|\*|\[[^\]\s/]++\])"
           rf"[\w.?*\[\]-]*+(?=\s|$|[;&|)]))")
_OPEN = r"(?:\$\(|<\(|(?<![\w\]])=\(|`)"
_STARTS = rf"(?:\b{_SHELLS}|\beval\b|\bsource\b|(?:^|(?<=[\s;&|(]))\.(?=\s))"
_CMD = r"(?:^|(?<=[;&|(\n`\"'{])|(?<=\$\())\s*(?:(?:env|nohup|time|exec|command|xargs)\s+)?(?:[\w./-]*/)?"
REFUSE = re.compile(
    # fetched and run: piped into a shell or an interpreter (also through wrappers, tee, >(sh)) …
    rf"{_FETCH}(?:(?!{_FETCH})[^\n])*?(?:{_PIPE}|>\()\s*{_TARGET}"
    # … or an interpreter whose program is the download: `python3 <(curl …)`, `node -e "$(curl …)"` (not
    # `python3 parse.py <(curl …)`, where the download is only data)
    rf"|(?<!-)\b{_RUNNERS}(?:\s++-[\w-]*+)*+\s++(?:<{{1,3}}\s*+)?[\"']?{_OPEN}[^)`\n]*?{_FETCH}"
    rf"|{_CMD}(?:sudo|doas)\b"  # the administrator
    r"|\bxattr\s+[^\n]*-[a-z]*[dc][a-z]*\b[^\n]*quarantine"  # take the download flag off
    r"|\bxattr\s+(?:-[a-z]*\s+)*-[a-z]*c[a-z]*\s"
    r"|\bspctl\s+--(?:master|global)-disable\b|\bcsrutil\s+disable\b"
    r"|\brm\s+(?:-[a-z]+\s+)*-[a-z]*(?:rf|fr)[a-z]*\s+(?:--\s+)?[\"']?(?:/|~|\$HOME|\*)"  # rm -rf / ~ $HOME *
    rf"|\bmkfs(?:\.\w+)?\b|{_CMD}dd\s+[^\n]*\b(?:if|of)=|\bdiskutil\s+(?:erase|zero|secureErase|partitionDisk)"
    r"|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"  # fork bomb
    r"|(?:ba|z)?sh\s+[\"']?(?:~|\$HOME|/\S+)/Downloads/",  # run a downloaded script
    re.I | re.M)
# rm -r -f may clear these build folders; any other target is refused.
RM_SAFE = frozenset({"build", "dist", "out", "target", "node_modules", ".venv", "venv", "__pycache__", ".cache",
                     ".pytest_cache", ".mypy_cache", ".ruff_cache", ".next", ".nuxt", ".parcel-cache", "coverage",
                     ".coverage", "htmlcov", ".tox", ".gradle", "deriveddata", ".build", "tmp"})
_RM = re.compile(rf"{_CMD}rm\s+([^;&|\n`)]*)", re.I | re.M)


# A bare word in matching quotes, or an empty pair of quotes inside a word: 'sh', "bash", ba''sh.
_QUOTED_WORD = re.compile(r"(?P<q>['\"])(?P<word>[\w./-]*)(?P=q)")


# Bash's $'…' with plain characters and \xHH or \NNN escapes: $'\x73h' and $'\163h' both say sh.
_DOLLAR_QUOTE = re.compile(
    r"\$'(?P<body>(?:\\(?:x[0-9A-Fa-f]{1,2}+|[0-7]{1,3}+|u[0-9A-Fa-f]{1,4}+|U[0-9A-Fa-f]{1,8}+|[abefnrtv\\'\"?])|[\w./-])*+)'")
_ESCAPE_CODE = re.compile(r"\\x([0-9a-fA-F]{1,2})|\\([0-7]{1,3})|\\[uU]([0-9a-fA-F]{1,8})|\\([abefnrtv\\'\"?])")


def _dollar_quote_word(m: "re.Match[str]") -> str:
    """The $'…' string as the shell reads it. A NUL ends the string (su$'\\0x'do is sudo); an escape that is not
    a letter, digit, ".", "/", "-" or "_" becomes "_", so it cannot join words."""
    out = []
    pos = 0
    body = m.group("body")
    for e in _ESCAPE_CODE.finditer(body):
        out.append(body[pos:e.start()])
        pos = e.end()
        if e.group(4) is not None:  # \n, \t … : never part of a word
            out.append("_")
            continue
        if e.group(3) is not None:  # \u0073 and \U00000073 (bash reads them as the character)
            code = int(e.group(3), 16)
        else:
            code = int(e.group(1), 16) if e.group(1) is not None else int(e.group(2), 8) & 0xFF
        if code == 0:
            return "".join(out)
        ch = chr(code)
        out.append(ch if (ch.isascii() and (ch.isalnum() or ch in "._/-")) else "_")
    out.append(body[pos:])
    return "".join(out)


def shell_plain(text: str) -> str:
    r"""The command as the shell will run it, for the refusal check only: ${IFS} is a space, a backslash before a
    line break joins the lines, quotes inside or around a bare word vanish (ba''sh, b"a"sh, 'sh', $'curl'), and
    a backslash before a letter, digit, ".", "/" or "-" is dropped (s\udo, \-rf)."""
    out = re.sub(r"\$\{IFS\}|\$IFS\b", " ", text or "")
    out = re.sub(r"\\\r?\n", " ", out)
    out = _DOLLAR_QUOTE.sub(_dollar_quote_word, out)
    out = _QUOTED_WORD.sub(lambda m: m.group("word"), out)
    return re.sub(r"\\(?=[A-Za-z0-9./-])", "", out)  # rm \-rf \/ is rm -rf /


# … or handed to a shell, eval or source through $(…), <(…), zsh's =(…) or backquotes (`_fetched_into_shell`).
_OPEN_FETCH = re.compile(rf"{_OPEN}[^)`\n]*?{_FETCH}", re.I)
_STARTS_RE = re.compile(_STARTS, re.I | re.M)
_SEP = re.compile(r"[;&|\n]")


def _fetched_into_shell(text: str) -> str:
    """`sh -c "$(curl …)"`, `bash <(curl …)`, `eval "$(wget …)"`, `zsh =(curl …)`: a download inside $(…), <(…),
    =(…) or backquotes, in a command that starts with a shell, eval or source. Two short scans instead of one
    pattern, so a long run of openers cannot make the check slow."""
    if not re.search(_FETCH, text, re.I):
        return ""
    import bisect

    seps = [i.start() for i in _SEP.finditer(text)]
    starts = [i.start() for i in _STARTS_RE.finditer(text)]
    for m in _OPEN_FETCH.finditer(text):
        n = bisect.bisect_left(seps, m.start())
        seg = seps[n - 1] + 1 if n else 0
        k = bisect.bisect_left(starts, seg)
        if k < len(starts) and starts[k] < m.start():
            return text[seg:m.end()].strip()
    return ""


def _rm_tree(text: str) -> str:
    """`rm -rf <something>` whose target is not a build folder, or ""."""
    for m in _RM.finditer(text):
        args = m.group(1).split()
        flags = "".join(a.lstrip("-") for a in args if a.startswith("-") and not a.startswith("--"))
        long_ = {a for a in args if a.startswith("--")}
        if not (("r" in flags.lower() or "--recursive" in long_) and ("f" in flags or "--force" in long_)):
            continue
        targets = [a.strip("\"'").rstrip("/").removeprefix("./") for a in args if not a.startswith("-")]
        if any(t.lower() not in RM_SAFE for t in targets):
            return m.group(0).strip()
    return ""


TERMINALS = frozenset({"terminal", "iterm", "iterm2", "warp", "ghostty", "kitty", "alacritty", "wezterm", "hyper",
                       "tabby", "rio"})
# Code editors with a terminal inside: what is typed there is checked for refusals like a terminal.
CODE_EDITORS = frozenset({"code", "visual studio code", "code - insiders", "vscodium", "cursor", "windsurf", "zed",
                          "zed preview", "void", "trae"})
SCRIPT_KINDS = frozenset({"shell", "script", "mcp"})


_ENDS_RUNNER = re.compile(rf"(?<![\w.-]){_RUNNERS}$", re.I)
_REST_OF_COMMAND = re.compile(r"[^|;&\n)`]*")
_PIPED_ON = re.compile(rf"(?:{_PIPE}|>\()\s*{_TARGET}", re.I)
# Interpreter options whose value is the program itself: with one of these the downloaded text may be run.
_CODE_FLAGS = re.compile(r"-[A-Za-z]*[ceEpr][A-Za-z]*|--(?:eval|print|exec)\S*")
_MODULE = re.compile(r"[A-Za-z_][\w.]*")
_SCRIPT_FILE = re.compile(r"[\w./~-]*\.[A-Za-z]\w*")


def _reads_data(text: str, m: "re.Match[str]") -> bool:
    """True when a download piped into an interpreter is only data for a named script or module
    (`| python3 -m json.tool`, `| python3 parse.py`, `| ruby x.rb`): the interpreter's first argument that is not
    an option is a file or module, not "-" or /dev/stdin, no option hands it code, and nothing later in the line
    pipes into a shell again."""
    if not _ENDS_RUNNER.search(m.group(0)):
        return False
    words = _REST_OF_COMMAND.match(text, m.end()).group(0).split()
    named = False
    for k, w in enumerate(words):
        if w == "-m" and k + 1 < len(words) and _MODULE.fullmatch(words[k + 1]):
            named = True  # python3 -m json.tool
            break
        if w.startswith("-"):
            if w == "-" or _CODE_FLAGS.fullmatch(w):
                return False
            continue
        named = bool(_SCRIPT_FILE.fullmatch(w.strip("\"'"))) and not w.strip("\"'").startswith("/dev/")
        break
    if not named:
        return False
    line_end = text.find("\n", m.end())
    return not _PIPED_ON.search(text, m.end(), line_end if line_end >= 0 else len(text))


def refused(kind: str, label: str, detail: str = "", app: str = "") -> str:
    """The dangerous command found, or "". Text typed anywhere but a terminal or a code editor is only text, so it
    is not checked."""
    a = _app_name(app)
    if kind not in SCRIPT_KINDS and not (kind in ("type", "fill", "key") and (a in TERMINALS or a in CODE_EDITORS)):
        return ""
    text = shell_plain(f"{label}\n{detail}")
    for m in REFUSE.finditer(text):
        if not _reads_data(text, m):
            return m.group(0).strip()
    return _fetched_into_shell(text) or _rm_tree(text)


# Commands that only read: typed into a terminal (with Return) they run without a question under the "risky" policy.
_READ_ONLY = frozenset({"ls", "ll", "pwd", "cd", "cat", "head", "tail", "less", "more", "wc", "which", "whereis",
                        "whoami", "id", "date", "cal", "uptime", "df", "du", "file", "stat", "tree", "grep", "rg",
                        "egrep", "fgrep", "man", "clear", "history", "uname", "hostname", "ps", "diff", "echo",
                        "printf", "type", "sw_vers", "mdfind", "true"})
_GIT_READ = frozenset({"status", "log", "diff", "show", "branch", "remote", "rev-parse", "blame", "ls-files",
                       "describe", "shortlog", "reflog", "tag"})


_LIST_FLAGS = frozenset({"-a", "-r", "-v", "-vv", "-l", "--list", "--all"})


def read_only_command(text: str) -> bool:
    """Every line is one command that only reads (ls, cd, cat, git status/log/diff …), with no ; & | > < ` $( …"""
    import shlex

    lines = [ln.strip() for ln in re.split("[" + "".join(LINE_BREAKS) + "]", text or "") if ln.strip()]
    if not lines:
        return False
    for ln in lines:
        if re.search(r"[;&|<>`$(){}\\*?!]", ln):
            return False
        try:
            words_ = shlex.split(ln)
        except ValueError:
            return False
        cmd, args = words_[0], words_[1:]
        if cmd == "git":
            if not args or args[0] not in _GIT_READ:
                return False
            if args[0] in ("branch", "tag", "remote") and any(a not in _LIST_FLAGS for a in args[1:]):
                return False  # only listing; a name or another flag creates, renames or deletes
        elif cmd == "find":
            if any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fls") for a in args):
                return False
        elif cmd not in _READ_ONLY:
            return False
    return True


# ------------------------------------------------------------------ what makes a step ask (the "risky" policy)

# Characters that type as Return: line feed, carriage return, Enter (U+0003), the other line breaks and the Unicode
# line and paragraph separators. Typing one presses Return in whatever has focus, which can send a message.
LINE_BREAKS = frozenset(map(chr, (0x0A, 0x0D, 0x03, 0x0B, 0x0C, 0x1C, 0x1D, 0x1E, 0x85, 0x2028, 0x2029)))
# Apps where Return in the message box sends it.
CHAT_MAIL = frozenset({"messages", "mail", "slack", "whatsapp", "telegram", "discord", "signal", "microsoft teams",
                       "teams", "microsoft outlook", "outlook", "spark", "airmail", "superhuman", "messenger", "wechat",
                       "line", "skype", "element", "threema", "mimestream", "canary mail"})
# Apps where Return in a text area starts a new line: documents, notes, sheets and code editors. A chat or prompt
# box inside one of them (an editor's AI chat, a comment thread) still asks.
EDITOR_APPS = frozenset({"notes", "textedit", "pages", "numbers", "keynote", "microsoft word", "word",
                         "microsoft excel", "excel", "microsoft powerpoint", "powerpoint", "obsidian", "bear", "notion",
                         "craft", "ulysses", "ia writer", "typora", "bbedit", "nova", "xcode", "visual studio code",
                         "code", "cursor", "windsurf", "zed", "sublime text", "intellij idea", "pycharm", "webstorm",
                         "goland", "clion", "rider", "rubymine", "phpstorm", "android studio", "script editor",
                         "stickies", "logseq", "drafts", "scrivener", "libreoffice"})
# Web pages that are documents, by their window title or address: Return there makes a new line.
_DOC_PAGES = re.compile(r"\b(?:google\s+(?:docs|sheets|slides)|docs\.google\.com|notion\.so|overleaf|"
                        r"office\.com/.*(?:word|excel)|onedrive\.live\.com|dropbox\s+paper|quip)\b", re.I)
# Web chats and mail by their window title or address: with nothing known about the focus, Return there may send.
_CHAT_PAGES = re.compile(
    r"\b(?:chatgpt|chat\.openai\.com|claude(?:\.ai)?|gemini|perplexity|copilot|grok|mistral|le\s+chat|deepseek|"
    r"whatsapp|web\.whatsapp\.com|telegram|messenger|discord|slack|microsoft\s+teams|teams\.microsoft\.com|gmail|"
    r"mail\.google\.com|outlook|proton\s*mail|messaging\s*\|\s*linkedin|linkedin\.com/messaging|"
    r"instagram\.com/direct|x\.com/messages|signal|threema|wire|element)\b", re.I)
# A focused field whose name reads like a chat, comment or compose box (EN, DE, FR, IT, ES, PT): Return sends it.
_CHAT_FIELD = re.compile(
    r"\b(?:message|messages|chat|reply|comment|compose|prompt|ask|post|tweet|send|write|talk|"
    r"nachricht|antwort|antworten|kommentar|verfassen|frag|fragen|schreib|schreiben|senden|"
    r"écrire|répondre|commentaire|messaggio|rispondi|commento|scrivi|mensaje|responder|comentario|escribe|"
    r"mensagem|comentário|escreva)(?:s|e|en|n|ing)?\b", re.I)
# A console inside an app (an editor's terminal, a debug console): Return runs the line.
_CONSOLE_FIELD = re.compile(r"\b(?:terminal|console|shell|bash|zsh|powershell|ssh|tty)\b", re.I)
_MODS = {"⌘": "cmd", "cmd": "cmd", "command": "cmd", "befehl": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd",
         "⌃": "ctrl", "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl", "strg": "ctrl",
         "⌥": "alt", "alt": "alt", "option": "alt", "opt": "alt", "wahl": "alt",
         "⇧": "shift", "shift": "shift", "umschalt": "shift", "fn": "fn"}
_KEY_NAMES = {"return": "return", "enter": "return", "↩": "return", "⏎": "return", "⌅": "return", "eingabe": "return",
              "eingabetaste": "return", "code:36": "return", "code:76": "return", "kp_enter": "return",
              "ret": "return", "kpenter": "return", "numpadenter": "return", "numpad_enter": "return",
              "keypad_enter": "return", "keypadenter": "return", "carriage_return": "return", "cr": "return",
              "newline": "return", "linefeed": "return", "line_feed": "return",
              "space": "space", "spacebar": "space", "leertaste": "space", "␣": "space", "code:49": "space",
              "delete": "delete", "backspace": "delete", "⌫": "delete", "code:51": "delete", "rückschritt": "delete",
              "forward_delete": "delete", "forwarddelete": "delete", "fwd_delete": "delete", "⌦": "delete",
              "code:117": "delete", "entf": "delete", "del": "delete",
              "tab": "tab", "⇥": "tab", "escape": "escape", "esc": "escape", "⎋": "escape",
              "up": "up", "down": "down", "left": "left", "right": "right", "↑": "up", "↓": "down", "←": "left",
              "→": "right", "arrow_up": "up", "arrow_down": "down", "arrow_left": "left", "arrow_right": "right",
              "pageup": "pageup", "page_up": "pageup", "pagedown": "pagedown", "page_down": "pagedown",
              "home": "home", "end": "end"}
# Our own key names whose keys are not spelled in the name (spacedive/see/desktop.KEYS, spacedive/act/actions.SHORTCUTS).
_NAMED_CHORDS = {"send_message": ({"cmd"}, "return"), "move_to_trash": ({"cmd"}, "delete")}
# Keys that move the caret or focus or close a popup; their help text never makes them ask.
QUIET_KEYS = frozenset({"delete", "tab", "escape", "up", "down", "left", "right", "pageup", "pagedown", "home", "end"})
_HOLD = frozenset({"cmd", "ctrl", "alt"})


def _app_name(app: str) -> str:
    return (app or "").strip().lower().removesuffix(".app")


# A switch in System Settings (or a site's permission sheet) that lets something in or turns protection off.
SETTINGS_APPS = frozenset({"system settings", "system preferences", "systemeinstellungen", "systemeinstellung",
                           "réglages système", "reglages systeme", "impostazioni di sistema", "ajustes del sistema"})
_SETTING_WORDS = re.compile(
    r"\b(?:allow|enable|disable|turn\s+(?:on|off)|permission|privacy|security|camera|microphone|location|"
    r"screen\s+recording|full\s+disk\s+access|accessibility|input\s+monitoring|firewall|filevault|password|"
    r"login\s+items?|erlauben|zulassen|aktivieren|deaktivieren|berechtigung|datenschutz|sicherheit|kamera|mikrofon|"
    r"ortungsdienste|bildschirmaufnahme|festplattenvollzugriff|bedienungshilfen|autoriser|activer|désactiver|"
    r"confidentialité|consenti|attiva|disattiva|permitir|activar|desactivar)\b", re.I)
_SITE_SETTINGS = re.compile(r"\b(?:site\s+settings|website\s+settings|permissions?|website-einstellungen|"
                            r"berechtigungen)\b", re.I)


def safety_draft_only(goal: str | None) -> bool:
    try:
        from spacedive import safety

        check = getattr(safety, "draft_only", None)
        return bool(check is not None and check(_goal(goal)))
    except Exception:  # noqa: BLE001
        return False


def _DRAFT_LINE() -> str:  # noqa: N802
    from spacedive import lang

    return lang.t("Du hast gesagt, nicht senden. Der Entwurf ist bereit.", "You said not to send it. The draft is ready.")


def setting_change(kind: str, label: str, app: str, names: tuple | list = (), dialog: str = "") -> str:
    """Why a click changes a system or site permission, or "": System Settings switches for the camera, the mic,
    location, screen recording, the firewall …; a browser's site-permission sheet."""
    if kind not in ("click", "double_click", "press", "fill", "key", "right_click"):
        return ""
    text = " ".join([label or "", *[str(n) for n in names or () if n], dialog or ""])
    if _app_name(app) in SETTINGS_APPS and _SETTING_WORDS.search(text):
        return "it changes a system setting"
    if dialog and _SITE_SETTINGS.search(dialog) and _SETTING_WORDS.search(text):
        return "it changes what a website may use"
    return ""


_SEND_WORDS = re.compile(r"\b(?:send|post|submit|publish|reply|tweet|senden|absenden|abschicken|schicken|posten|"
                         r"veröffentlichen|antworten|envoyer|publier|invia|pubblica|enviar|publicar)\b", re.I)


def sends(kind: str, label: str, keys: tuple | None = None, names: tuple | list = ()) -> bool:
    """The step sends something out: a Send/Post/Submit button, or ⌘Return / ⇧⌘D."""
    if kind == "key":
        got = pressed(label, keys)
        if got is not None:
            mods, k = got
            return (k in ("return", "enter") and "cmd" in mods) or (k == "d" and {"cmd", "shift"} <= mods)
        return False
    if kind not in ("click", "double_click", "press"):
        return False
    return bool(_SEND_WORDS.search(" ".join([label or "", *[str(n) for n in names or () if n]])))


def _key_word(tok: str) -> str:
    t = tok.strip().lower()
    return _KEY_NAMES.get(t, t if len(t) == 1 and t.isalnum() else "")


def _combo_text(text: str) -> tuple[set[str], str] | None:
    """"cmd+shift+d", "⌘↩", "command-enter", "rightcmd+delete", "enter / return" -> (modifiers, key) or None."""
    import re

    t = re.sub(r"([⌘⌃⌥⇧↩⌫⌦⇥⎋])", r" \1 ", (text or "").lower())
    toks = [x for x in re.split(r"[\s+]+|(?<=\w)-(?=\w)", t) if x and x != "/"]
    mods, key = set(), ""
    for tok in toks:
        side = re.sub(r"^(?:right|left|r|l)(?=cmd|command|ctrl|control|alt|option|shift)", "", tok)
        if side in _MODS:
            mods.add(_MODS[side])
        elif not key:
            key = _key_word(tok)
            if not key:
                return None  # a word that is not a key: this is not a key spec
    return (mods, key) if key else None


def pressed(label: str, keys: tuple | None = None) -> tuple[set[str], str] | None:
    """The keys a key step presses, as (modifiers, key), from its key spec or its label; None when unknown.

    keys: (name, (key, [modifiers]) or None) as Broker.check gets it. Labels: "Press cmd+option+k",
    "press enter / return: submit …" (our table's help text after the colon is not read), "Return", "⌘↩"."""
    import re

    name, combo = (tuple(keys) + ("", None))[:2] if keys else ("", None)
    name = str(name or "").strip()
    if isinstance(combo, (list, tuple)) and len(combo) == 2 and isinstance(combo[1], (list, tuple)):
        k = _key_word(str(combo[0]))
        if k:
            return {_MODS.get(str(m).lower(), str(m).lower()) for m in combo[1]}, k
    if name.lower() in _NAMED_CHORDS:
        mods, k = _NAMED_CHORDS[name.lower()]
        return set(mods), k
    if name:
        got = _combo_text(re.sub(r"^chord:", "", name, flags=re.I).replace("_", " ") if name.lower() not in _KEY_NAMES
                          else name)
        if got:
            return got
    head = re.split(r":|\s\(", label or "", maxsplit=1)[0]
    head = re.sub(r"^\s*(?:press|drücke|drück|taste|key|hit)\s+(?:the\s+)?", "", head, flags=re.I)
    head = re.sub(r"\s+(?:key|taste|arrow)\s*$", "", head, flags=re.I)
    return _combo_text(head)


def _own_words(label: str) -> str:
    """A key step's label without our own table's help text ("press enter / return: submit the focused field…")."""
    import re

    return re.split(r":", label or "", maxsplit=1)[0] if re.match(r"\s*press\b", label or "", re.I) else (label or "")


def _focus_names(focus: dict | None) -> list[str]:
    if not isinstance(focus, dict):
        return []
    out = [str(focus.get(k) or "") for k in ("label", "name", "title", "help", "placeholder", "identifier",
                                              "description")]
    out += [str(n) for n in (focus.get("names") or ()) if n]
    return [n for n in out if n.strip()]


def _multi_line(focus: dict) -> bool:
    """A message box, a document or another field where Return makes a new line or sends."""
    import re

    what = " ".join(str(focus.get(k) or "") for k in ("role", "kind", "subrole", "type")).lower()
    return bool(focus.get("multiline") or re.search(r"text\s*area|textarea|editor|compose|contenteditable|webarea|"
                                                     r"web area|document", what))


def _one_line(focus: dict) -> bool:
    what = " ".join(str(focus.get(k) or "") for k in ("role", "kind", "subrole", "type")).lower()
    return any(w in what for w in ("search", "textfield", "text field", "combobox", "combo box", "url", "address"))


def _what(focus: dict) -> str:
    return " ".join(str(focus.get(k) or "") for k in ("role", "kind", "subrole", "type")).lower()


def send_box(focus: dict | None, app: str = "", where: str = "") -> str:
    """Why Return in this focused field may send or submit, or "". Any app, not only the known chat and mail apps:
    ChatGPT or WhatsApp in a browser, a comment box, a compose field, a desktop chat we don't list.

    - Browser chrome (the address bar), a search field and a one-line field named like a search: Return searches.
    - A field named like a chat, a reply, a comment or a compose box: asks, one-line or not.
    - A text area or rich-text box (contenteditable) outside a document or code editor: asks; in an editor app or
      on a web document (Google Docs, Notion) Return makes a new line.
    - A one-line field on a page whose title or address is a web chat or web mail: asks.
    - A console inside an app: asks (Return runs the line)."""
    if not isinstance(focus, dict) or not focus:
        return ""
    what = _what(focus)
    if not re.search(r"text|combo|edit|field|input|compose|contenteditable", what):
        return ""  # a button, checkbox or link: its name decides (`_focus_risk`)
    if focus.get("chrome"):
        return ""  # the browser's own address or search bar
    names = " ".join(_focus_names(focus))
    a = _app_name(app)
    chatty = bool(_CHAT_FIELD.search(names))
    if "search" in what or (_one_line(focus) and not chatty and re.search(
            r"search|suche|such|find|filter|address|adresse|url|location|go to|recherche|cerca|buscar", names, re.I)):
        return ""
    label = (str(focus.get("label") or focus.get("name") or "") or "this box")[:40]
    if _CONSOLE_FIELD.search(names):
        return f"Return in {label} runs the line"
    doc = a in EDITOR_APPS or bool(where and _DOC_PAGES.search(where))
    if chatty:
        return f"Return in {label} sends it"
    area = re.search(r"text\s*area|textarea|contenteditable|compose|rich", what) or focus.get("multiline")
    if area and not doc:
        return f"Return in {label} may send it"
    if where and _CHAT_PAGES.search(where) and not doc:
        return f"Return in {label} on a chat or mail page may send it"
    return ""


# Files that run or install something when opened: disk images and installers, apps, shell and AppleScript files,
# Automator workflows, Terminal settings files, Java archives, configuration profiles, system add-ons.
_PROGRAM_FILE = re.compile(r"\.(?:dmg|pkg|mpkg|app|command|tool|sh|zsh|bash|csh|scpt|scptd|applescript|workflow|"
                           r"action|terminal|jar|mobileconfig|prefpane|kext|osax|qlgenerator|saver|plugin|run|"
                           r"exe|msi|bat|cmd|ps1|deb|rpm|appimage)$", re.I)
# Addresses that run code or reach a file or a network share instead of a web page.
_RISKY_SCHEMES = frozenset({"file", "javascript", "vbscript", "data", "smb", "afp", "nfs", "ftp", "x-apple-helpbook",
                            "applescript", "osascript", "terminal", "ssh", "telnet", "vnc"})


def opens_program(target: str) -> str:
    """Why opening this address or file runs or installs something, or "": an installer or script file (also at the
    end of a web address's path, which downloads it), a file, script or network-share address."""
    from urllib.parse import unquote, urlsplit

    t = (target or "").strip().strip("\"'")
    if not t:
        return ""
    if t.startswith(("//", "\\\\")):
        return "it opens a network share"
    m = re.match(r"^([a-z][a-z0-9+.-]*):", t, re.I)
    scheme = m.group(1).lower() if m else ""
    if scheme in _RISKY_SCHEMES:
        return f"a {scheme}: address opens a file or runs code, not a web page"
    if scheme in ("http", "https"):
        path = urlsplit(t).path
    elif t.startswith(("/", "~", ".")):
        path = t  # a file on this Mac
    else:
        path = urlsplit("https://" + t).path  # "example.com/x.dmg"; a bare "notion.app" is a web address
    path = unquote(path).rstrip("/")
    if _PROGRAM_FILE.search(path):
        return "it downloads or opens a program, an installer or a script"
    return ""


def breaks_line(text: str) -> bool:
    return any(ch in LINE_BREAKS for ch in text or "")


def tab_then_press(text: str) -> bool:
    """Tab, Escape or another control key inside typed text, with a space or a line break after it: focus may move
    out of the field and the space or Return then presses whatever took focus."""
    import unicodedata

    for i, ch in enumerate(text or ""):
        if ch not in LINE_BREAKS and unicodedata.category(ch) == "Cc":
            rest = text[i + 1:]
            return " " in rest or breaks_line(rest)
    return False


def _without_key(text: str, k: str) -> str:
    """The words of a key step's label without the key's own name ("Press delete" -> "Press")."""
    import re

    names = [n for n, v in _KEY_NAMES.items() if v == k and n.isalpha()]
    pat = r"\b(?:" + "|".join(map(re.escape, sorted(names, key=len, reverse=True))) + r")\b" if names else ""
    return re.sub(pat, " ", text or "", count=1, flags=re.I) if pat else (text or "")


def _goal(goal: str | None) -> str:
    if goal is not None:
        return goal
    try:
        from spacedive import safety

        return safety.current().goal or ""
    except Exception:  # noqa: BLE001
        return ""


FREE_KINDS = frozenset({"point", "scroll", "wait", "observe", "read", "done", "snapshot"})
COMMAND_FRESH_S = 120.0  # Return in a terminal runs without a question this long after an approved command
OWED_S = 20.0  # a yes whose step could not run yet counts this long, for the same step only
APPROVAL_TIMEOUT_S = float(os.environ.get("SPACEDIVE_APPROVAL_TIMEOUT", "20"))
HOLD_MAX_S = 120.0  # hovering the countdown pill holds its clock at most this long


@dataclass
class Request:
    kind: str
    label: str
    app: str = ""
    detail: str = ""
    route: str = ""
    at: float = field(default_factory=time.time)
    key: str = ""  # what "Always allow" remembers when the label is translated (the same in every language)
    ask: str = ""  # a question of its own instead of "Click: Send?" (orders found on the screen)
    payload: dict = field(default_factory=dict)  # what a risky step sends: app, to, subject, text (the countdown's detail)

    def question(self) -> str:
        import re

        from spacedive import lang

        if self.ask:
            return self.ask
        de = lang.german()
        verb = (VERBS_DE if de else VERBS_EN).get(self.kind, "Machen" if de else "Do")
        if not de:
            verb = lang.tr(verb)  # English stays English; other languages: built-in table or cached translation
        label = self.label
        if self.kind == "key":  # "press enter / return: submit the focused field, …" -> "enter / return"
            label = re.sub(r"^\s*press\s+", "", _own_words(label), flags=re.I).strip() or label
        target = cut(label, 60)
        quote = "«{}»" if de or lang.current() in ("fr", "it") else '"{}"'
        extra = " " + quote.format(cut(self.detail, 40)) if self.detail and self.kind in ("type", "fill") else ""
        return f"{verb}: {target}{extra}?"


def cut(text: str, n: int) -> str:
    """At most n characters, cut at a word boundary with "…" (no half word, no dangling "the")."""
    text = " ".join(str(text or "").split())
    if len(text) <= n:
        return text
    head = text[:n - 1]
    if " " in head[n // 2:]:
        head = head[:head.rindex(" ")]
        last = head.rsplit(" ", 1)
        if len(last) == 2 and last[1].lower() in _SMALL_WORDS:
            head = last[0]
    return head.rstrip(" ,;:/-–(") + "…"


_SMALL_WORDS = frozenset({"the", "a", "an", "to", "of", "and", "or", "in", "on", "for", "with", "der", "die", "das",
                          "den", "dem", "ein", "eine", "und", "oder", "zu", "le", "la", "les", "un", "une", "de", "et"})


VERBS_DE = {"click": "Klicken", "drag": "Ziehen", "type": "Tippen", "fill": "Ausfüllen", "key": "Taste", "open_app": "App öffnen",
            "mcp": "Ausführen", "relaunch": "Neu starten", "browser": "Im Browser", "shell": "Befehl"}
VERBS_EN = {"click": "Click", "drag": "Drag", "type": "Type", "fill": "Fill in", "key": "Press", "open_app": "Open app",
            "mcp": "Run", "relaunch": "Restart", "browser": "In the browser", "shell": "Command"}

# Approval dialog buttons. Whatever language the dialog was shown in, the answer parses the same.
BUTTONS = {"de": ("Nicht jetzt", "Immer erlauben", "Einmal erlauben"),
           "en": ("Not now", "Always allow", "Allow once")}


def dialog_buttons(code: str | None = None) -> tuple[str, str, str]:
    """(not now, always, once) in the current language."""
    from spacedive import lang

    code = code or lang.current()
    if code in BUTTONS:
        return BUTTONS[code]
    got = tuple(lang.tr(b, code) for b in BUTTONS["en"])
    if len({b.strip().casefold() for b in got}) < 3:  # a translation that merges two buttons must not turn "once" into "always"
        return BUTTONS["en"]
    return got  # type: ignore[return-value]


def _all_buttons() -> list[tuple[str, str, str]]:
    """Button sets the dialog may have been shown with: German, English, the current language, the built-in ones."""
    from spacedive import lang

    sets = list(BUTTONS.values())
    for code in dict.fromkeys((lang.current(), *lang.LANGS)):
        if code not in BUTTONS:
            sets.append(dialog_buttons(code))
    return sets


def parse_dialog(stdout: str, returncode: int = 0) -> bool | str:
    """osascript output of the approval dialog → True (once), "always", "not_now", or False (timed out, closed, error)."""
    import re

    if returncode != 0 or "gave up:true" in stdout:
        return False
    m = re.search(r"button returned:([^,\n]*)", stdout)
    pressed = m.group(1).strip() if m else ""
    for not_now, always, once in _all_buttons():
        if pressed == always:
            return "always"
        if pressed == not_now:
            return "not_now"
        if pressed == once:
            return True
    return False


def dialog_script(req: Request, timeout_s: float = 20) -> str:
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731  (button texts may come from a model)
    not_now, always, once = (esc(b) for b in dialog_buttons())
    text = esc(req.question())
    # "Not now" is the default: a stray Return (typed ahead, or meant for another window) never approves.
    return (f'display dialog "{text}" with title "Spacedive" buttons {{"{not_now}", "{always}", "{once}"}} '
            f'default button "{not_now}" giving up after {int(timeout_s)}')


YES = frozenset(("y", "j", "ja", "yes", "o", "oui", "s", "si", "sì", "sí", "sim", "d", "da", "tak", "evet", "igen", "ano"))


class Approver(Protocol):
    def ask(self, req: Request) -> bool: ...


class AutoApprover:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[Request] = []

    def ask(self, req: Request) -> bool:
        self.asked.append(req)
        return self.answer


def drop_typed_ahead(stream=None) -> None:
    """Throw away keys that reached the terminal before the question opened.

    While a task runs, its own typing can land in the terminal (or the person types ahead); a "y" and Return
    waiting in the input buffer would answer the next question before anyone read it. Raises OSError when the
    buffer cannot be cleared, so the caller says no instead of reading keys of unknown age."""
    stream = sys.stdin if stream is None else stream
    if stream is None or not stream.isatty():
        return
    import termios

    termios.tcflush(stream.fileno(), termios.TCIFLUSH)


TERMINAL_TIMEOUT_S = 60.0  # no answer on the terminal within this long is a no


def stdin_ready(timeout_s: float, stream=None) -> bool:
    """A line can be read from the terminal within timeout_s (select on stdin)."""
    import select

    stream = sys.stdin if stream is None else stream
    try:
        ready, _, _ = select.select([stream], [], [], timeout_s)
    except (OSError, ValueError, TypeError):
        return False
    return bool(ready)


class TerminalApprover:
    def ask(self, req: Request) -> bool:
        if not sys.stdin.isatty():
            return False
        try:
            drop_typed_ahead()
        except Exception as e:  # noqa: BLE001  (termios.error too) keys of unknown age: never a yes
            print(f"  ! not asked, the keys typed before the question could not be cleared ({e})", flush=True)
            return False
        print(f"  ? {req.question()} [y/N] ", end="", flush=True)
        if not stdin_ready(TERMINAL_TIMEOUT_S):
            print(f"\n  (no answer in {int(TERMINAL_TIMEOUT_S)} s: no)", flush=True)
            return False
        try:
            return input("").strip().lower() in YES
        except EOFError:
            return False


class DialogApprover:
    """macOS Ja/Nein dialog. Used when there is no terminal (e.g. launched as an app)."""

    def __init__(self, timeout_s: float = 20) -> None:
        self.timeout_s = timeout_s

    def ask(self, req: Request) -> bool:
        import subprocess

        try:
            r = subprocess.run(["osascript", "-e", dialog_script(req, self.timeout_s)], capture_output=True, text=True,
                               timeout=self.timeout_s + 5)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return parse_dialog(r.stdout, r.returncode)  # type: ignore[return-value]


class KeyApprover:
    """Shows the question in the pill and waits for one press of the talk key."""

    def __init__(self, show: Callable[[str], None], hide: Callable[[], None], timeout_s: float = APPROVAL_TIMEOUT_S,
                 key_label: str = "§", countdown=None) -> None:
        """countdown: the buddy (spacedive.pointer.buddy.Buddy) for the countdown pill next to the companion
        ("Send to Anna · in 10 s · Cancel · Now"). Its Now is yes, Cancel or running out is no: the same yes/no
        as the talk key, and it never says yes by itself. Hovering the pill holds the clock."""
        self.show, self.hide, self.timeout_s, self.key_label = show, hide, timeout_s, key_label
        self._event: threading.Event | None = None
        self._answer = False
        self._lock = threading.Lock()
        self._one = threading.Lock()  # held while a question waits (see `ask`)
        self._cid = ""  # the countdown pill's id for the question now waiting
        self._opened_at = float("inf")  # time.monotonic when the question now waiting was put up
        self.early_presses = 0  # talk-key presses that came before the question and so did not answer it
        self._held = False
        self.listening = False  # the person is answering by voice: the clock stands still until the words are in
        self._seq = 0
        self.countdown = countdown
        if countdown is not None:
            countdown.handlers.append(self._on_countdown)

    def _on_countdown(self, ev: dict) -> None:
        """{"event":"confirm","id","approved"} from the pill; {"event":"confirm_hold","id","hold"} while hovered."""
        with self._lock:
            if not self._cid or str(ev.get("id")) != self._cid:
                return
            if ev.get("event") == "confirm_hold":
                self._held = bool(ev.get("hold"))
                return
            if ev.get("event") != "confirm" or self._event is None:
                return
            self._answer = ev.get("approved") is True
            self._event.set()

    @property
    def pending(self) -> bool:
        return self._event is not None

    def answer_pending(self, yes: bool, at: float | None = None) -> bool:
        """Called by the talk-key listener. Returns True if a question was waiting (the press is consumed).

        `at`: when the key went down (time.monotonic, stamped on the listener's thread). A press from before the
        question was put up never answers it, however late its callback runs: it was meant for what was on the
        screen then (talk, stop). It is left to the caller, and the question keeps waiting."""
        with self._lock:
            ev = self._event
            if ev is None:
                return False
            if at is not None and at < self._opened_at:
                self.early_presses += 1
                return False
            self._answer = yes
            ev.set()
            return True

    def ask(self, req: Request) -> bool:
        # One question at a time: a second step that wants to ask waits for the first answer (at most one timeout),
        # so two questions never share one answer. Still waiting after that: no.
        if not self._one.acquire(timeout=self.timeout_s + 1):
            return False
        try:
            return self._ask(req)
        finally:
            self._one.release()

    def _ask(self, req: Request) -> bool:
        with self._lock:
            self._event, self._answer, self._held, self.listening = threading.Event(), False, False, False
            self._seq += 1
            self._cid = f"c{os.getpid()}-{self._seq}"
            self._opened_at = time.monotonic()  # before it shows: a key down after this can be its answer
            ev, cid = self._event, self._cid
        from spacedive import lang

        self.show(f"{req.question()} {self.key_label} = {lang.t('ja', 'yes')}")
        pill = False
        if self.countdown is not None:
            try:
                extra = {"detail": req.payload} if req.payload else {}
                pill = bool(self.countdown.confirm(cid, req.question().rstrip("?"), self.timeout_s, **extra))
            except Exception:  # noqa: BLE001  (the pill is extra; the talk key still answers)
                pill = False
        try:
            # Same timeout as before; while you hover the pill, its clock and this one stand still.
            deadline = time.monotonic() + self.timeout_s
            limit = deadline + HOLD_MAX_S  # a pointer left resting on the pill still ends in no
            from spacedive import control

            with control.asking():  # the hand on the card and the answering key are not a takeover
                while not ev.wait(0.1):
                    if control.cancelled():
                        break  # the task was stopped (Esc, the talk key, a newer command): that is a no
                    if (self._held or self.listening) and deadline < limit:
                        deadline += 0.1
                    elif time.monotonic() >= deadline:
                        break
            return self._answer
        finally:
            with self._lock:
                self._event, self._cid, self._opened_at = None, "", float("inf")
            if pill:
                try:
                    self.countdown.confirm_end(cid)
                except Exception:  # noqa: BLE001
                    pass
            self.hide()


F8Approver = KeyApprover  # old name


class Broker:
    def __init__(self, approver: Approver, audit_path: Path | None = None, policy: str = "ask") -> None:
        """policy: "ask" = every change asks; "risky" = clicks/typing run by themselves, only risky ones
        (send, delete, submit, pay …) ask."""
        self.approver = approver
        self.audit_path = audit_path
        self.policy = policy
        self.snoozed: dict[str, float] = {}  # "Not now": same request is not asked again for 30 min
        self._last_yes: tuple | None = None  # the newest yes: (step, what would go out, when)
        self._owed: tuple | None = None  # a yes whose step never ran (`give_back`)
        self._command_ok: dict[str, float] = {}  # terminal app -> when a typed command was read-only or approved

    def check(self, kind: str, label: str, *, app: str = "", detail: str = "", route: str = "",
              always_ask: bool = False, key: str = "", keys: tuple | None = None, focus: dict | None = None,
              names: tuple | list = (), dialog: str = "", goal: str | None = None, blind: bool = False,
              where: str = "", role: str = "") -> bool:
        """always_ask: ask even in the "risky" policy (e.g. relaunching an app); "Always allow" still counts.
        key: what "Always allow" / "Not now" remember when `label` is translated. Callers pass the German label,
        so the memory is the same in both languages and approvals saved before still apply.
        keys: the step's key spec when it presses keys, (name, (key, [modifiers]) or None), e.g. ("quit_app", None).
        A step that quits an app or closes a window or tab asks every time (spacedive/broker/closing.py).
        focus: the element that has keyboard focus (a screen table row: label/name, role, names), for Return and
        Space. names: the target's other names (title, help, placeholder, identifier). dialog: the text of the
        dialog the target sits in. goal: the task in the person's words (default: the running task's goal).
        blind: the target was found by pixels (a screenshot or the pointer), so its name is unknown: a risky goal
        makes the click risky. where: the window's title or address (a web chat or a web document, for Return).
        role: the target's role: a post or message opened to read it is not a send button (`words.content`).
        What makes a step risky: `Broker.risk`."""
        req = Request(kind=kind, label=label, app=app, detail=detail, route=route, key=key)
        from spacedive import safety
        from spacedive.broker.closing import closing

        stop, line = safety.blocked(kind, app)  # paused, or a read-only app: refused, never asked
        if stop:
            safety.say(line)
            self._decided(req, False, stop)
            return False
        danger = refused(kind, label, detail, app)
        if not danger and kind == "key":
            from spacedive.broker.session_keys import line as session_line, session_chord

            danger = session_chord(keys)  # lock, log out, force quit: never pressed by Spacedive
            if danger:
                safety.say(session_line(danger))
        org_asks = False
        name, combo = (tuple(keys) + ("", None))[:2] if keys else ("", None)
        closes = "" if kind in FREE_KINDS else closing(kind, label, detail, str(name or ""), combo)
        why = "" if kind in FREE_KINDS else self.risk(kind, label, detail=detail, key=key, app=app, keys=keys,
                                                     focus=focus, names=names, dialog=dialog, goal=goal,
                                                     blind=blind, where=where, role=role)
        must = closes or why or ("the organisation asks every time" if org_asks else "")
        draft = kind not in FREE_KINDS and not danger and safety_draft_only(goal) and sends(kind, label, keys, names)
        if draft:
            safety.say(_DRAFT_LINE())
        if danger:
            approved, how = False, "refused"  # never asked: no yes, no "Always allow", no policy runs it
        elif kind in FREE_KINDS:
            approved, how = True, "free"
        elif draft:
            approved, how = False, "draft_only"  # the person said not to send it: never asked, never sent
        elif safety.orders_waiting() and not self._orders_ok(req):
            approved, how = False, "orders"  # the page tried to give orders and the person said no
        elif must:
            # Quit, close, send, pay, delete, a terminal command, the organisation's list: asked every time, whatever
            # the policy. "Always allow" is neither looked up nor stored; pressed here it is a yes for this once.
            # "Not now" still holds the no.
            if self.snoozed.get(_key(req), 0) > time.time():
                approved, how = False, "not_now"
            else:
                if why or org_asks:
                    req.payload = safety.payload(app)  # the countdown shows exactly what would go out
                if not closes and self._use_owed(req):
                    answer = True  # said yes a moment ago, but the page moved before the step could run
                else:
                    answer = self.approver.ask(req)
                    if answer is True:
                        self._last_yes = (self._step(req), time.monotonic())
                how = f"{type(self.approver).__name__} ({must})"
                if answer == "not_now":
                    self.snoozed[_key(req)] = time.time() + SNOOZE_S
                approved = answer is True or answer == "always"
        elif self.policy == "risky" and not always_ask:
            approved, how = True, "auto"
        elif _key(req) in always_allowed():
            approved, how = True, "always"
        elif self.snoozed.get(_key(req), 0) > time.time():
            approved, how = False, "not_now"
        else:
            answer = self.approver.ask(req)
            how = type(self.approver).__name__
            if answer == "always":
                allow_always(req)
                approved, how = True, "always:new"
            elif answer == "not_now":
                self.snoozed[_key(req)] = time.time() + SNOOZE_S
                approved, how = False, "not_now:new"
            else:
                approved = bool(answer)
        if not self._decided(req, approved, how):
            approved = False  # no record of it, so it does not run
        if approved:
            safety.approved_step(kind, label, app, detail)
        if _app_name(app) in TERMINALS and kind in ("type", "fill", "key"):
            if kind != "key" and approved:
                self._command_ok[_app_name(app)] = time.monotonic()
            elif kind == "key":
                self._command_ok.pop(_app_name(app), None)  # one Return per approved command
        return approved

    @staticmethod
    def _step(req: Request) -> tuple:
        return (req.kind, req.label, req.app, req.detail, repr(req.payload))

    def give_back(self) -> None:
        """The step the person just allowed was refused before any input (the page moved). Their yes still counts for
        exactly this step with exactly the same content, once, for a short time."""
        self._owed, self._last_yes = self._last_yes, None

    def _use_owed(self, req: Request) -> bool:
        owed = self._owed
        if owed is None or time.monotonic() - owed[1] > OWED_S:
            self._owed = None
            return False
        if owed[0] != self._step(req):
            return False
        self._owed = None
        self._last_yes = owed  # it may be refused once more; the clock still runs from the person's yes
        return True

    def risk(self, kind: str, label: str, *, detail: str = "", key: str = "", app: str = "", keys: tuple | None = None,
             focus: dict | None = None, names: tuple | list = (), dialog: str = "", goal: str | None = None,
             blind: bool = False, where: str = "", role: str = "") -> str:
        """Why this step is risky (under the "risky" policy it asks), or "".

        - a risk word (send, delete, pay, sign in …, spacedive/broker/words.py) in the label, the typed text, the target's
          other names, or the dialog the button sits in (OK under "Delete 3 messages?"; Cancel never);
        - typed text with a line break (it presses Return), or Tab/Escape followed by a space or a line break;
        - keys: ⌘Return and ⇧⌘D send, ⌘⌫ deletes; Return and Space press what has focus (`_focus_risk`);
          Backspace, arrows, Tab and Escape are never risky because of their help text."""
        kind = (kind or "").lower()
        if kind in ("open", "open_url", "open_file"):
            why = opens_program(detail or label)
            if why:
                return why
        changes = setting_change(kind, label, app, names, dialog)
        if changes:
            return changes
        for n in names or ():
            if n and risky(str(n)) and not (kind in ("click", "double_click") and words.content(str(n), role)):
                return f"its name says {risk_word(str(n))}"
        if dialog:
            why = words.dialog_asks(label, dialog)
            if why:
                return why
        if kind == "key":
            got = pressed(label, keys)
            if got is not None:
                return self._key_risk(got, label, app, focus, goal, where)
        if kind in ("type", "fill") and _app_name(app) in TERMINALS:
            # A command: with Return it runs. Only commands that read run without a question.
            return "" if read_only_command(detail) else "a command typed into the terminal"
        if kind in ("type", "fill"):
            if breaks_line(detail):
                return "the text has a line break, and typing it presses Return"
            if tab_then_press(detail):
                return "a Tab or Escape in the text moves focus, and what follows presses whatever took it"
        w = risk_word(f"{label} {detail} {key}")
        if w and not (kind in ("click", "double_click") and not detail and words.content(label, role)):
            return f"it says {w}"
        if blind and kind in ("click", "double_click", "right_click", "drag", "press"):
            g = _goal(goal)
            if g and risky(g):
                return f"the target was found by pixels and the task says {risk_word(g)}"
        return ""

    def _key_risk(self, got: tuple[set[str], str], label: str, app: str, focus: dict | None, goal: str | None,
                  where: str = "") -> str:
        mods, k = got
        held = mods & _HOLD
        if ("cmd" in mods and k == "return") or ({"cmd", "shift"} <= mods and k == "d"):
            return "these keys send"
        if "cmd" in mods and k == "delete":
            return "these keys delete"
        own = _own_words(label)
        if k == "return" and not held and _app_name(app) in TERMINALS:
            # Return runs what is on the command line: fine right after a command that was read-only or approved.
            seen = self._command_ok.get(_app_name(app), 0.0)
            return "" if time.monotonic() - seen < COMMAND_FRESH_S else "Return runs the command in the terminal"
        if k in ("return", "space") and not held:
            return self._focus_risk(k, own, app, focus, goal, where)
        if k in QUIET_KEYS and not held:
            w = risk_word(_without_key(own, k))  # "Press Delete to delete the message" still asks
            return f"it says {w}" if w else ""
        w = risk_word(label)
        return f"it says {w}" if w else ""

    def _focus_risk(self, k: str, own: str, app: str, focus: dict | None, goal: str | None, where: str = "") -> str:
        """Return and Space press whatever has focus. Known focus: a risky name asks, and so does Return in a
        message box of a chat or mail app, or in any send-like box elsewhere (`send_box`: a web chat, a compose or
        comment field, a text area outside a document app); a search or one-line field runs. Unknown focus: asks
        only when the step's own words or the task are risky, or for Return in a chat or mail app or on a web chat."""
        a = _app_name(app)
        w = risk_word(_without_key(own, k))
        if isinstance(focus, dict) and focus:
            for n in _focus_names(focus):
                if risky(n):
                    return f"the focused element says {risk_word(n)}"
            if k == "return" and a in CHAT_MAIL and _multi_line(focus) and not _one_line(focus):
                return f"Return in a message box in {app} sends it"
            if k == "return":
                box = send_box(focus, app, where)
                if box:
                    return box
            return f"it says {w}" if w else ""
        if w:
            return f"it says {w}"
        g = _goal(goal)
        if g and risky(g):
            return f"what has focus is unknown and the task says {risk_word(g)}"
        if k == "return" and a in CHAT_MAIL:
            return f"Return in {app} may send"
        if k == "return" and where and _CHAT_PAGES.search(where) and not _DOC_PAGES.search(where):
            return "Return on a chat or mail page may send"
        return ""

    def _orders_ok(self, req: Request) -> bool:
        """Text on the screen tried to give orders: ask before this step, whatever the policy or "Always allow"
        says. Yes goes on (the same text is not asked about again in this task); no stops the step."""
        from spacedive import safety

        quote = safety.orders_waiting()
        ask = Request(kind="orders", label=quote, app=req.app, detail=req.label, route=req.route,
                      ask=safety.orders_question(quote), payload={"app": req.app, "injection": quote} if req.app else {"injection": quote})
        answer = self.approver.ask(ask)
        yes = answer is True or answer == "always"  # "Always allow" counts once here
        safety.orders_answered(yes)
        yes = self._decided(ask, yes, type(self.approver).__name__) and yes
        return yes


    def _audit(self, req: Request, approved: bool, how: str) -> None:
        if self.audit_path is None:
            return
        from spacedive import audit, scrub

        row = {k: v for k, v in asdict(req).items() if k != "payload" and not (k == "ask" and not v)}
        row.update(approved=approved, by=how)
        audit.append(self.audit_path, scrub.deep(row))  # chained: prev + hash (spacedive/audit.py), secrets hidden

    def _decided(self, req: Request, approved: bool, how: str) -> bool:
        """Write the decision to the audit log. False when it could not be written: a step that ran without a
        record would break the log's promise, so the caller refuses it and the person hears one plain line."""
        from spacedive import trail

        trail.record("action", f"{req.kind} {req.label}", app=req.app, ok=approved, by=how)
        try:
            self._audit(req, approved, how)
            return True
        except Exception as e:  # noqa: BLE001  (a full disk, a locked or unwritable file)
            print(f"  ! audit log not written ({type(e).__name__}: {e}); step refused", file=sys.stderr, flush=True)
            if approved:
                from spacedive import safety

                safety.say(AUDIT_FAILED_LINE)
            return False


SNOOZE_S = 30 * 60
AUDIT_FAILED_LINE = "Spacedive couldn't write its safety log, so it did not do this step."


def _key(req: Request) -> str:
    """What "Always allow" and "Not now" remember: the app (the route only when there is no app) + kind + label.
    A «quoted» name is left out ("Notiz «X» anlegen" covers every note); digits and amounts stay ("Pay 12 CHF"
    covers only 12 CHF). Risky steps are never remembered (`Broker.check`)."""
    label = re.sub(r"«[^»]*»", "…", (req.key or req.label).lower()).strip()
    return f"{(req.app or req.route).strip().lower()}|{req.kind}|{label}"


def always_path() -> Path:
    from spacedive import config

    return Path(os.environ.get("AUTODO_ALWAYS", config.DATA / "approvals.json"))


def always_allowed() -> set[str]:
    p = always_path()
    try:
        return set(json.loads(p.read_text())) if p.exists() else set()
    except ValueError:
        return set()


def allow_always(req: Request) -> None:
    keys = always_allowed() | {_key(req)}
    p = always_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(sorted(keys), ensure_ascii=False, indent=1))


def default_audit_path() -> Path:
    from spacedive import config

    return Path(os.environ.get("SPACEDIVE_AUDIT", config.DATA / "runs" / "audit.jsonl"))


def default_policy() -> str:
    """SPACEDIVE_APPROVE=risky (default): act by itself, ask only before risky actions. ask: ask every time."""
    return "ask" if os.environ.get("SPACEDIVE_APPROVE", "risky") == "ask" else "risky"


def _default_approver() -> Approver:
    mode = os.environ.get("SPACEDIVE_APPROVE", "ask")
    if mode == "all":
        return AutoApprover(True)
    if mode == "none":
        return AutoApprover(False)
    if sys.stdin.isatty():
        return TerminalApprover()
    return DialogApprover() if sys.platform == "darwin" else AutoApprover(False)


_BROKER: Broker | None = None


def get() -> Broker:
    global _BROKER
    if _BROKER is None:
        _BROKER = Broker(_default_approver(), default_audit_path(), policy=default_policy())
    return _BROKER


def use(broker: Broker) -> Broker:
    """Install a broker for this process (main.py installs the F8 one; tests install an auto one)."""
    global _BROKER
    _BROKER = broker
    return broker
