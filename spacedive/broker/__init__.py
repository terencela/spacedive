"""Approval broker: nothing that changes the screen, a file or a website happens without a yes.

Pointing, scrolling, waiting and reading are free. Everything else (click, type, key, MCP writes,
browser clicks/fills, shell) asks the approver first. Every decision is appended to
runs/audit.jsonl, one JSON object per line, chained by hash so a changed line shows (spacedive/audit.py,
`spacedive audit verify`); secrets in it are hidden (spacedive/scrub.py).

Before any of that, spacedive/safety.py: while everything is paused, or in an app set read-only, a step that is not free
is refused and never asked. When the screen tried to give orders, the next step that is not free asks first. A risky
step's question carries what it would send (`Request.payload`, the countdown's `detail`).

Approvers:
- KeyApprover (alias F8Approver): caption "…? § = ja"; pressing the talk key within the timeout is yes,
  anything else is no. The key listener in main.py calls `answer_pending(True)` before it starts listening.
- TerminalApprover: y/N prompt on the terminal (for `spacedive --goal`).
- AutoApprover: fixed answer (tests; SPACEDIVE_APPROVE=all for development only).
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Protocol

RISKY = __import__("re").compile(
    # English word forms first: a model writes "Sending reply", "Delete forever", "Payment", "Sign in"
    r"\b(sends|sending|deletes|deleting|deleted|payment|payments|paying|purchase|purchasing|checkout|check out|"
    r"transfer|transferring|trash|erase|wipe|unsubscribe|password|passwort|credentials|log in|login|sign in|"
    r"signing|submitting|publishing|posting|confirming|"
    r"send|senden|absenden|submit|einreichen|delete|löschen|loeschen|entfernen|remove|pay|bezahlen|kaufen|buy|"
    r"bestellen|order|überweisen|publish|veröffentlichen|post|posten|sign|unterschreiben|freigeben|confirm|bestätigen|"
    # French, Italian, Spanish, Portuguese: labels a model writes in the reply language must still ask
    r"envoyer|envoie|supprimer|supprime|effacer|payer|acheter|commander|publier|signer|confirmer|valider|"
    r"inviare|invia|eliminare|elimina|cancellare|cancella|pagare|comprare|ordinare|pubblicare|firmare|confermare|"
    r"enviar|envía|envia|eliminar|borrar|borra|pagar|comprar|pedir|publicar|firmar|confirmar|excluir|exclui|apagar|"
    r"apaga|assinar)\b",
    __import__("re").I)
# Never run, whatever the policy, an "Always allow" or the approver says: commands that fetch a script from the
# internet and run it, take the Mac's own protections off, or wipe a disk or a folder tree. Checked on what would
# be typed into a terminal and on every script, shell or tool call. The person can still run them by hand.
REFUSE = __import__("re").compile(
    r"(?:curl|wget|fetch)\b[^\n|;&]*\|\s*(?:sudo\s+)?(?:ba|z|da|k|c|tc|fi)?sh\b"  # curl … | sh
    r"|(?:curl|wget|fetch)\b[^\n|;&]*\|\s*(?:sudo\s+)?(?:python[0-9.]*|perl|ruby|node|osascript)\b"
    r"|(?:ba|z|da|k)?sh\s+(?:-c\s+)?[\"']?\$\(\s*(?:curl|wget|fetch)\b"  # sh -c "$(curl …)"
    r"|(?:ba|z|da|k)?sh\s+<\(\s*(?:curl|wget)\b"  # bash <(curl …)
    r"|\bxattr\s+[^\n]*-[a-z]*[dc][a-z]*\b[^\n]*quarantine"  # take the download flag off
    r"|\bxattr\s+(?:-[a-z]*\s+)*-[a-z]*c[a-z]*\s"
    r"|\bspctl\s+--(?:master|global)-disable\b|\bcsrutil\s+disable\b"
    r"|\brm\s+(?:-[a-z]+\s+)*-[a-z]*(?:rf|fr)[a-z]*\s+(?:--\s+)?[\"']?(?:/|~|\$HOME|\*)"  # rm -rf / ~ $HOME *
    r"|\bsudo\s+rm\b|\bmkfs(?:\.\w+)?\b|\bdd\s+[^\n]*\bof=/dev/|\bdiskutil\s+(?:erase|zero|secureErase)"
    r"|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"  # fork bomb
    r"|(?:ba|z)?sh\s+[\"']?(?:~|\$HOME|/\S+)/Downloads/",  # run a downloaded script
    __import__("re").I)
TERMINALS = frozenset({"terminal", "iterm", "iterm2", "warp", "ghostty", "kitty", "alacritty", "wezterm", "hyper",
                       "tabby", "rio"})
SCRIPT_KINDS = frozenset({"shell", "script", "mcp"})


def refused(kind: str, label: str, detail: str = "", app: str = "") -> str:
    """The dangerous command found, or "". Text typed anywhere but a terminal is only text, so it is not checked."""
    in_terminal = app.strip().lower().removesuffix(".app") in TERMINALS
    if kind not in SCRIPT_KINDS and not (kind in ("type", "fill", "key") and in_terminal):
        return ""
    m = REFUSE.search(f"{label}\n{detail}")
    return m.group(0).strip() if m else ""


FREE_KINDS = frozenset({"point", "scroll", "wait", "observe", "read", "done", "snapshot"})
APPROVAL_TIMEOUT_S = float(os.environ.get("SPACEDIVE_APPROVAL_TIMEOUT", "10"))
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
        from spacedive import lang

        if self.ask:
            return self.ask
        de = lang.german()
        verb = (VERBS_DE if de else VERBS_EN).get(self.kind, "Machen" if de else "Do")
        if not de:
            verb = lang.tr(verb)  # English stays English; other languages: built-in table or cached translation
        target = self.label[:60]
        quote = "«{}»" if de or lang.current() in ("fr", "it") else '"{}"'
        extra = " " + quote.format(self.detail[:40]) if self.detail and self.kind in ("type", "fill") else ""
        return f"{verb}: {target}{extra}?"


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
    return (f'display dialog "{text}" with title "Spacedive" buttons {{"{not_now}", "{always}", "{once}"}} '
            f'default button "{once}" giving up after {int(timeout_s)}')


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


class TerminalApprover:
    def ask(self, req: Request) -> bool:
        if not sys.stdin.isatty():
            return False
        try:
            return input(f"  ? {req.question()} [y/N] ").strip().lower() in YES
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
        self._cid = ""  # the countdown pill's id for the question now waiting
        self._held = False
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

    def answer_pending(self, yes: bool) -> bool:
        """Called by the F8 listener. Returns True if a question was waiting (the press is consumed)."""
        with self._lock:
            ev = self._event
            if ev is None:
                return False
            self._answer = yes
            ev.set()
            return True

    def ask(self, req: Request) -> bool:
        with self._lock:
            self._event, self._answer, self._held = threading.Event(), False, False
            self._seq += 1
            self._cid = f"c{os.getpid()}-{self._seq}"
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
            while not ev.wait(0.1):
                if self._held and deadline < limit:
                    deadline += 0.1
                elif time.monotonic() >= deadline:
                    break
            return self._answer
        finally:
            with self._lock:
                self._event, self._cid = None, ""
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

    def check(self, kind: str, label: str, *, app: str = "", detail: str = "", route: str = "",
              always_ask: bool = False, key: str = "") -> bool:
        """always_ask: ask even in the "risky" policy (e.g. relaunching an app); "Always allow" still counts.
        key: what "Always allow" / "Not now" remember when `label` is translated. Callers pass the German label,
        so the memory is the same in both languages and approvals saved before still apply."""
        req = Request(kind=kind, label=label, app=app, detail=detail, route=route, key=key)
        from spacedive import safety

        stop, line = safety.blocked(kind, app)  # paused, or a read-only app: refused, never asked
        if stop:
            safety.say(line)
            self._audit(req, False, stop)
            return False
        if refused(kind, label, detail, app):
            approved, how = False, "refused"  # never asked: no yes, no "Always allow", no policy runs it
        elif kind in FREE_KINDS:
            approved, how = True, "free"
        elif safety.orders_waiting() and not self._orders_ok(req):
            approved, how = False, "orders"  # the page tried to give orders and the person said no
        elif self.policy == "risky" and not always_ask and not RISKY.search(f"{label} {detail} {key}"):
            approved, how = True, "auto"
        elif _key(req) in always_allowed():
            approved, how = True, "always"
        elif self.snoozed.get(_key(req), 0) > time.time():
            approved, how = False, "not_now"
        else:
            if RISKY.search(f"{label} {detail} {key}"):
                req.payload = safety.payload(app)  # the countdown shows exactly what would go out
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
        if approved:
            safety.approved_step(kind, label, app, detail)
        self._audit(req, approved, how)
        return approved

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
        self._audit(ask, yes, type(self.approver).__name__)
        return yes


    def _audit(self, req: Request, approved: bool, how: str) -> None:
        if self.audit_path is None:
            return
        from spacedive import audit, scrub

        row = {k: v for k, v in asdict(req).items() if k != "payload" and not (k == "ask" and not v)}
        row.update(approved=approved, by=how)
        audit.append(self.audit_path, scrub.deep(row))  # chained: prev + hash (spacedive/audit.py), secrets hidden


SNOOZE_S = 30 * 60


def _key(req: Request) -> str:
    """What "Immer erlauben" remembers: route/app + kind + label without numbers (so "Notiz «X» anlegen" covers all notes)."""
    import re

    label = re.sub(r"«[^»]*»|\d+", "…", (req.key or req.label).lower()).strip()
    return f"{req.route or req.app}|{req.kind}|{label}"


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
