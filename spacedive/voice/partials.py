"""Mid-sentence execution: act on partial transcripts before the phrase ends.

Feed growing transcripts, debounce, ask Spacedive, act early when `complete` is high
enough for a closed-set action (open_app / open_website / …). Free-text payloads
(type_text, web_search, new_item titles) wait for a final or silence — except
web_search may *early-open* the search engine (Google) the moment the phrase is
clearly a search, then fill the query when the rest arrives.

Everyday use is gated: PartialController only acts while the F8 hold session is
armed. Idle mic audio must not open apps.

"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from spacedive.brain.brain import Brain, Plan, split_compound
from spacedive import config

DEBOUNCE_MS = 200
SILENCE_COMPLETE_MS = 900
PAYLOAD_SILENCE_MS = 600
COMPLETE_THRESHOLD = 0.6
INTENT_CONFIDENCE = 0.55

# Closed-set actions that may fire mid-sentence once verb + object are present.
EARLY_ACTIONS = {
    "open_app",
    "open_website",
    "open_folder",
    "shortcut",
    "scroll",
    "volume",
    "media",
    "screenshot",
    "system",
    "stop",
}
# Need the full free-text payload before acting (browser PAYLOAD_INTENTS).
PAYLOAD_ACTIONS = {"web_search", "type_text", "new_item", "task"}

_CMD_WORDS = re.compile(
    r"\b(?:please|can\s+you|could\s+you|google|search(?:\s+for)?|look\s+up|find|show\s+me|pull\s+up|on\s+google)\b",
    re.I,
)
_GOOGLE_PHRASE = re.compile(r"\b(?:google(?:\s+search)?|search(?:\s+(?:on\s+)?google)|google\s+it)\b", re.I)


def search_query_incomplete(utterance: str, query: str) -> bool:
    """True when we know it is a search but the query words are not in yet."""
    q = " ".join((query or "").split()).strip()
    utt = " ".join((utterance or "").split()).strip()
    if not utt:
        return True
    if not q:
        return True
    stripped = _CMD_WORDS.sub(" ", q)
    stripped = " ".join(stripped.split()).strip(" .,!?")
    if len(stripped.split()) < 2:
        return True
    if q.lower() == utt.lower():
        return True
    return False


@dataclass
class PartialDecision:
    decision: str  # act | wait | ignore | early_search
    plan: Plan | None = None
    summary: str = ""
    reasons: list[str] = field(default_factory=list)


def evaluate_partial(plan: Plan, *, silent_ms: float = 0.0, is_final: bool = False) -> PartialDecision:
    """Desktop version of the browser evaluatePolicy, for early open_app / wait."""
    from spacedive.brain import guard

    plan = guard.reroute(plan)  # a named field or shortcut: never an early Google open or a compound split
    reasons: list[str] = []
    addressed = float(plan.args.get("addressed") or 0)
    if plan.action == "none" and is_final:  # held-key speech is said to Spacedive: the router decides, never dropped
        reasons.append(f"addressed={addressed} action=none, final → router")
        return PartialDecision("act", plan, "to the router", reasons)
    if addressed < 0.5 and plan.action == "none":  # a partial: nothing early, the whole sentence decides at key up
        reasons.append(f"addressed={addressed} action=none → wait for the final")
        return PartialDecision("ignore", plan, "the whole sentence decides", reasons)

    if plan.action == "none" or plan.confidence < INTENT_CONFIDENCE:
        reasons.append(f"action={plan.action} conf={plan.confidence:.2f} → wait")
        return PartialDecision("wait", plan, "intent not confident yet", reasons)

    # Compound "open Notes and create a note…" — open the app on the first clear
    # half before `complete` is high on the whole free-text phrase (Andy Gao).
    if (
        not is_final
        and plan.action in PAYLOAD_ACTIONS
        and plan.args.get("compound")
    ):
        parts = split_compound(plan.utterance)
        if len(parts) > 1 and len(parts[0].split()) >= 2:
            reasons.append(f"compound early-split before complete: {parts[0]!r}")
            return PartialDecision("act", plan, f"compound early: {parts[0]}", reasons)

    # Google search: open the engine as soon as the phrase is clearly a search,
    # without waiting for silence or the query words (Norbert Wiener).
    if plan.action == "web_search" and not is_final:
        query = str(plan.args.get("query") or "")
        if search_query_incomplete(plan.utterance, query) and (
            _GOOGLE_PHRASE.search(plan.utterance) or plan.args.get("engine") in (None, "google", "google_maps")
        ):
            reasons.append("web_search incomplete query → early open Google")
            return PartialDecision("early_search", plan, "open Google", reasons)

    complete = float(plan.answers.get("complete", {}).get("noul", 0) or 0)
    silent = silent_ms >= SILENCE_COMPLETE_MS or is_final
    complete_ok = complete >= COMPLETE_THRESHOLD or silent
    reasons.append(f"complete={complete:.2f} silent={silent} → {'ok' if complete_ok else 'wait'}")
    if not complete_ok:
        return PartialDecision("wait", plan, "waiting for the rest of the command", reasons)

    if plan.action in PAYLOAD_ACTIONS and not (is_final or silent_ms >= PAYLOAD_SILENCE_MS):
        if plan.args.get("compound"):
            parts = split_compound(plan.utterance)
            if parts and len(parts) > 1:
                reasons.append(f"compound payload → early-split first part: {parts[0]!r}")
                return PartialDecision("act", plan, f"compound early: {parts[0]}", reasons)
        reasons.append(f"payload action {plan.action} needs final/silence")
        return PartialDecision("wait", plan, "waiting for end of free-text phrase", reasons)

    if plan.action in EARLY_ACTIONS or plan.action in PAYLOAD_ACTIONS or is_final or silent:
        return PartialDecision("act", plan, f"{plan.action}", reasons)

    return PartialDecision("wait", plan, "no early path", reasons)


PREP_ACTIONS = {"task"}


def prep_worthy(plan: Plan) -> bool:
    """A screen task still waiting for the rest of the sentence: worth preparing (read-only) now."""
    if plan.action in PREP_ACTIONS:
        return plan.confidence >= INTENT_CONFIDENCE
    return plan.action == "none" and float(plan.args.get("addressed") or 0) >= 0.5


# Half a sentence ends on a word that needs another one after it ("Open the", "Open a new", "Geh zu").
_DANGLING = {"the", "a", "an", "to", "my", "new", "and", "or", "of", "in", "on", "at", "for", "with", "into", "onto",
             "from", "some", "der", "die", "das", "den", "dem", "ein", "eine", "einen", "zu", "zum",
             "zur", "und", "oder", "mit", "in", "im", "auf", "neue", "neuen", "neues", "mein", "meine", "le", "la",
             "les", "un", "une", "de", "du", "des", "il", "lo", "gli", "el", "los", "las"}


# "Turn it on", "log in", "zoom in", "mach es an": a particle that ends a phrasal verb ends the sentence.
_PARTICLES = {"on", "in", "off", "up", "at", "an", "aus", "ein", "zu", "auf"}
_PHRASAL = {"turn", "switch", "log", "sign", "zoom", "check", "plug", "tune", "hold", "try", "put", "move", "carry",
            "go", "come", "scroll", "look", "pick", "dial", "mach", "mache", "schalt", "schalte", "dreh", "drehe",
            "melde", "log", "logg", "zoom", "zoome", "mach's", "machs"}


def _ends_phrasal(words: list[str]) -> bool:
    if not words or words[-1] not in _PARTICLES or len(words) > 6:
        return False
    if len(words) >= 2 and words[-2] in ("the", "a", "an", "der", "die", "das", "den", "ein", "eine", "my", "mein"):
        return False
    return any(w in _PHRASAL for w in words[:-1])


def incomplete(text: str) -> bool:
    """True for a fragment that is not a whole command: empty, or ending on an article / preposition / "new"
    ("turn it on", "log in" are whole)."""
    words = [w for w in "".join(c if c.isalnum() or c.isspace() else " " for c in (text or "").lower()).split() if w]
    return not words or (words[-1] in _DANGLING and not _ends_phrasal(words))


# Said alone, these are not a request: dropped without a model call.
_FILLERS = {"um", "uh", "uhm", "umm", "hmm", "hm", "mhm", "er", "erm", "ah", "äh", "ähm", "aeh", "oh", "okay", "ok",
            "so", "well", "yeah", "yes", "hey", "hi", "hello", "spacedive", "hey spacedive", "also", "na ja", "naja",
            "euh", "bon", "eh", "allora", "pues", "bueno", "thanks", "thank you", "danke", "merci", "grazie", "gracias"}
# A request cut off before its object: kept and joined with what comes next.
_DANGLING_MORE = {"but", "so", "then", "because", "if", "when", "this", "these", "that", "your", "our", "please",
                  "also", "aber", "dann", "weil", "wenn", "bitte", "diese", "diesen", "dieses", "auch"}
_LEAD_INS = ("can you", "could you", "would you", "will you", "i want", "i want to", "i need", "i need to",
             "i'd like", "i'd like to", "i would like to", "let's", "lets", "go ahead and", "and then", "please",
             "kannst du", "könntest du", "koenntest du", "ich möchte", "ich moechte", "ich will", "ich brauche",
             "mach mal", "peux tu", "est ce que tu peux", "je veux", "puedes", "quiero", "puoi", "voglio")
# Said at the end, these close a request: "close this tab please", "schliess den Tab bitte", "scroll down now".
_CLOSERS = {"please", "bitte", "thanks", "danke", "now", "jetzt", "merci", "grazie", "gracias", "plz", "pls"}
_ASKS = {"you", "du", "can", "could", "would", "will", "kannst", "könntest", "koenntest", "mal"}
CARRY_S = 8.0  # an unfinished request waits this long for the rest


def _words(text: str) -> list[str]:
    t = (text or "").lower().replace("’", "'")
    return [w for w in "".join(c if c.isalnum() or c.isspace() or c == "'" else " " for c in t).split() if w]


def judge(text: str) -> str:
    """"filler" (um, okay, hey: nothing to do), "incomplete" (cut off before its object: "Open the", "can you"),
    or "complete"."""
    words = _words(text)
    if not words:
        return "filler"
    joined = " ".join(words)
    if joined in _FILLERS or all(w in _FILLERS for w in words):
        return "filler"
    while len(words) > 1 and words[-1] in _CLOSERS and words[-2] not in _ASKS:
        words = words[:-1]  # "close this tab please": a polite ending closes the request ("can you please" does not)
    if (words[-1] in _DANGLING and not _ends_phrasal(words)) or words[-1] in _DANGLING_MORE:
        return "incomplete"
    if joined in _LEAD_INS or any(joined.endswith(" " + x) for x in _LEAD_INS if len(x.split()) > 1):
        return "incomplete"
    return "complete"


def on_release(text: str) -> str | None:
    """The talk key is up: the sentence is final and never dropped. Only sounds with no words in them ("um", "äh")
    get a short "Yes?" back; everything else, also a sentence that sounds unfinished, goes on to the router."""
    if judge(text) != "filler":
        return None
    from spacedive import lang

    lang.heard(text)
    return lang.t("Ja?", "Yes?")


def join_carry(carry: tuple[str, float] | None, text: str, now: float) -> str:
    """The rest of a request cut off within CARRY_S: "can you" + "open Safari" → "can you open Safari"."""
    if not carry or not carry[0] or now - carry[1] > CARRY_S:
        return text
    head, said = carry[0].strip(), (text or "").strip()
    if not said or said.lower().startswith(head.lower()):
        return said or head
    return f"{head} {said}"


_COMPOUND_TEXT = re.compile(r"\b(?:and|then|und|dann|danach|after\s+that)\b", re.I)


def looks_compound_text(text: str) -> bool:
    """Words that join two steps: "open Safari and go to LinkedIn" waits (the second step may still be coming)."""
    return bool(_COMPOUND_TEXT.search(text or ""))


def act_on_partials() -> bool:
    """Mid-sentence acting (open the app while you are still talking). Off by default: on a real Mac a stable partial
    "Open the" / "Open a new" ran before "…LinkedIn" arrived. SPACEDIVE_ACT_ON_PARTIALS=1 turns it back on."""
    import os

    return (os.environ.get("SPACEDIVE_ACT_ON_PARTIALS") or "0").strip().lower() in ("1", "on", "true", "yes")


# Acting while the key is still held: once the live words stop changing for STABLE_MS, a safe instant action
# (open an app or a website, switch app or tab, scroll, volume, zoom) runs at once. Nothing typed, sent, closed or
# deleted, nothing that asks for approval, no compound in progress: those still wait for the key to go up.
STABLE_MS = 700
EARLY_CONFIDENCE = 0.85
SAFE_EARLY = {"open_app", "open_website", "open_folder", "scroll", "volume"}
SAFE_SHORTCUTS = {"new_tab", "next_tab", "previous_tab", "switch_app", "next_window", "zoom_in", "zoom_out"}
_LEAD = re.compile(r"^(?:(?:hey|hi|hello|ok|okay|so|um|uh|please|spacedive|jev)\b[\s,.!]*)+|"
                   r"^(?:can|could|would|will)\s+you\s+(?:please\s+)?", re.I)
_JOIN = re.compile(r"^(?:and\s+then|and|then|also|und\s+dann|und|dann|auch)\b[\s,]*", re.I)


def SAFE_INSTANT(inst: Any) -> bool:  # noqa: N802
    """An instant command (spacedive/fast/instant.py) that may run while the key is held: open, scroll, tab switch, zoom.
    Never typing, clicking or any other key combination."""
    kind = getattr(inst, "kind", "")
    if kind in ("open_app", "open_folder", "scroll", "repeat"):
        return True
    if kind == "press":
        key, mods = getattr(inst, "key", ""), tuple(getattr(inst, "mods", ()))
        return (key == "code:48" and mods in (("control",), ("control", "shift"))) or \
            (key in ("=", "-") and mods == ("command",))
    return False


def early_enabled() -> bool:
    import os

    return (os.environ.get("SPACEDIVE_EARLY_ACT") or "on").strip().lower() not in ("0", "off", "false", "no")


def core_words(text: str) -> list[str]:
    """The words of a command without a greeting or polite lead-in: "Hey, open Safari." → ["open", "safari"]."""
    t = (text or "").strip()
    for _ in range(3):
        t2 = _LEAD.sub("", t).strip()
        if t2 == t:
            break
        t = t2
    return re.findall(r"[^\W_]+", t.lower())


def safe_early(plan: Plan | None) -> bool:
    """A plan that may run while the key is still held: closed set, high confidence, one step, nothing generated."""
    if plan is None or plan.confidence < EARLY_CONFIDENCE:
        return False
    a = plan.args or {}
    if a.get("compound") or a.get("requires_generation") or a.get("message_seller"):
        return False
    if float(a.get("addressed") or 1.0) < 0.5:
        return False
    if plan.action == "shortcut":
        return a.get("shortcut") in SAFE_SHORTCUTS
    if plan.action == "volume":
        return True
    return plan.action in SAFE_EARLY


class PartialController:
    """Feed partial transcripts; act as soon as policy says act (browser Controller)."""

    def __init__(
        self,
        brain: Brain,
        execute: Callable[[Plan], str],
        *,
        dry: bool = False,
        debounce_ms: int = DEBOUNCE_MS,
        armed: Callable[[], bool] | None = None,
        prepare: Callable[[str], Any] | None = None,
        partials_act: bool | None = None,
        holding: Callable[[], bool] | None = None,
        instant: Callable[[str], str | None] | None = None,
        stable_ms: int = STABLE_MS,
        early: bool | None = None,
    ) -> None:
        self.brain = brain
        # Act while held (STABLE_MS of unchanged words, safe action only). `holding`: the key is still down;
        # `instant`: runs a safe instant command without the model and returns its reply (None: not one).
        self.early_on = (early_enabled() if early is None else early) and holding is not None
        self.holding = holding or (lambda: False)
        self.instant = instant
        self.stable_ms = stable_ms
        self._stable: threading.Timer | None = None
        self.early: dict[str, Any] | None = None  # {"text", "words", "reply", "done": Event}: what already ran
        self.partials_act = act_on_partials() if partials_act is None else partials_act
        # Eager start (spacedive/prep.py): read-only preparation on a stable partial. Never executes anything.
        self.prepare = prepare
        self._plans: dict[str, Plan] = {}  # Spacedive intent per exact transcript, reused when the final repeats a partial
        self.execute = execute
        self.dry = dry
        self.debounce_ms = debounce_ms
        # Everyday: only True while F8 is held (or briefly after release for the final).
        self.armed = armed or (lambda: True)
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._silence: threading.Timer | None = None
        self.text = ""
        self.final = False
        self.updated_at = 0.0
        self.acts = 0  # commands started, ever: reset_utterance (a key up or a new press) never clears it
        self.acted_on = False
        self.acted_text = ""
        self.consumed_prefix = ""
        self.early_search_opened = False
        self.history: list[dict[str, Any]] = []
        self.last_decision: PartialDecision | None = None
        self._deciding = False

    def reset_utterance(self) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
            if self._silence:
                self._silence.cancel()
            self.text = ""
            self.final = False
            self.acted_on = False
            self.acted_text = ""
            self.consumed_prefix = ""
            self.early_search_opened = False
            self.history.clear()
            self.last_decision = None
            self._deciding = False
            self._plans.clear()
            if self._stable:
                self._stable.cancel()
            self.early = None

    def plan_for(self, text: str) -> Plan | None:
        """The intent Spacedive already gave for exactly this transcript in this utterance (no second request)."""
        return self._plans.get(" ".join(text.strip().split()))

    def _evaluate(self, text: str) -> Plan:
        plan = self._plans.get(text)
        if plan is None:
            plan = self.brain.evaluate(text)
            self._plans[text] = plan
        return plan

    def handle_transcript(self, text: str, *, final: bool = False, utterance_id: str = "u0") -> None:
        if not self.armed():
            return
        clean = " ".join(text.strip().split())
        if not clean:
            return
        if self.consumed_prefix and clean.lower().startswith(self.consumed_prefix.lower()):
            rest = clean[len(self.consumed_prefix) :].strip(" ,.")
            if len(rest.split()) < 2 and not final:
                return
            clean = rest
            self.acted_on = False
        with self._lock:
            if clean == self.text and final == self.final:
                return
            self.text = clean
            self.final = self.final or final
            self.updated_at = time.monotonic()
            if self.acted_on and not final:
                return
            if self.early_on and not final and self.early is None:
                if self._stable:
                    self._stable.cancel()
                self._stable = threading.Timer(self.stable_ms / 1000, self._stable_fire, args=(clean,))
                self._stable.daemon = True
                self._stable.start()
            if final and self._stable:
                self._stable.cancel()
            if self._timer:
                self._timer.cancel()
            if final:
                # Do not drop the release/final behind an in-flight wait-decide.
                # Schedule immediately; on_final waits for history before reset.
                self._timer = threading.Timer(0, self._decide, args=("final",))
            else:
                delay = self.debounce_ms / 1000
                self._timer = threading.Timer(delay, self._decide, args=("debounce",))
            self._timer.daemon = True
            self._timer.start()

    def deciding_final(self) -> bool:
        """The final is being planned (or waits for its turn) and has not acted yet."""
        with self._lock:
            return bool(self.final and not self.acted_on
                        and (self._deciding or (self._timer is not None and self._timer.is_alive())))

    def claimed(self) -> bool:
        """The final of this utterance already started acting (its reply may still be on the way)."""
        with self._lock:
            return bool(self.final and self.acted_on)

    def wait_until_idle(self, timeout_s: float = 6.0) -> None:
        """Block until no decide is running (used after final so reset does not race)."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._lock:
                busy = self._deciding or (self._timer is not None and self._timer.is_alive())
            if not busy:
                # One beat so a just-finished decide can append history.
                time.sleep(0.05)
                with self._lock:
                    busy = self._deciding
                if not busy:
                    return
            time.sleep(0.05)

    def _decide(self, trigger: str) -> None:
        if not self.armed():
            return
        with self._lock:
            is_final = self.final
            if self.acted_on or not self.text or self._deciding:
                # A final must not be skipped while a prior wait-decide holds _deciding.
                if is_final and self.text and not self.acted_on and self._deciding:
                    if self._timer:
                        self._timer.cancel()
                    self._timer = threading.Timer(0.12, self._decide, args=("final-retry",))
                    self._timer.daemon = True
                    self._timer.start()
                return
            text = self.text
            silent_ms = (time.monotonic() - self.updated_at) * 1000
            self._deciding = True
        if not is_final and not self.partials_act:
            # Only the final transcript (after release / end of speech) is ever acted on; a partial may only warm up
            # the read-only preparation (spacedive/prep.py).
            try:
                if self.prepare is not None and not incomplete(text):
                    self.prepare(text)
            except Exception as e:  # noqa: BLE001
                print(f"  ! prepare: {e}", flush=True)
            finally:
                with self._lock:
                    self._deciding = False
            return
        try:
            # Local fast-path (Andy Gao): "Google search" opens Google before the query
            # words arrive — do not wait for high Spacedive confidence on an incomplete phrase.
            if (
                not self.early_search_opened
                and not is_final
                and _GOOGLE_PHRASE.search(text)
                and search_query_incomplete(text, text)
            ):
                with self._lock:
                    if self.early_search_opened:
                        return
                    self.early_search_opened = True
                    consume = text
                    for pat in (
                        r"(?i)^(?:please\s+|can you\s+|could you\s+)?(?:google\s+search|search(?:\s+on)?\s+google|google)\s*",
                        r"(?i)^(?:please\s+|can you\s+|could you\s+)?(?:search|look\s*up|find)\s+(?:for\s+)?",
                    ):
                        m = re.match(pat, text)
                        if m:
                            consume = m.group(0).strip() or text
                            break
                    self.consumed_prefix = (self.consumed_prefix + " " + consume).strip().lower()
                    self.acted_on = True
                    self.acts += 1
                    self.acted_text = consume
                if self.dry:
                    reply = "[dry] open Google"
                else:
                    from spacedive.modes.browser_search import open_google

                    reply = open_google()
                self.history.append({
                    "trigger": trigger,
                    "text": consume,
                    "action": "early_search",
                    "args": {"engine": "google"},
                    "reply": reply,
                    "at": time.time(),
                })
                print(f"  ∿ [{trigger}] \"{text}\" → early_search: open Google")
                print(f"  ◀ early open Google: {reply}")
                with self._lock:
                    self.acted_on = False
                return

            try:
                plan = self._evaluate(text)
            except Exception as e:  # noqa: BLE001
                print(f"  ! partial jev: {e}")
                return
            if is_final:
                from spacedive.voice import turn_timing

                turn_timing.mark("intent")
            decision = evaluate_partial(plan, silent_ms=silent_ms, is_final=is_final)
            if decision.decision == "wait" and not is_final and self.prepare is not None and prep_worthy(plan):
                try:
                    self.prepare(text)  # background, read-only: route, observe, first decision
                except Exception as e:  # noqa: BLE001
                    print(f"  ! prepare: {e}")
            if (
                decision.decision == "act"
                and plan.args.get("compound")
                and plan.action in PAYLOAD_ACTIONS
                and not is_final
            ):
                parts = split_compound(text)
                if len(parts) > 1:
                    try:
                        first = self.brain.evaluate(parts[0])
                    except Exception as e:  # noqa: BLE001
                        print(f"  ! partial split: {e}")
                        return
                    decision = evaluate_partial(first, silent_ms=silent_ms, is_final=True)
                    plan = first
                    text = parts[0]
            self.last_decision = decision
            print(f"  ∿ [{trigger}] \"{text}\" → {decision.decision}: {decision.summary}  ({plan})")

            if decision.decision == "early_search" and decision.plan is not None:
                if self.early_search_opened:
                    return
                with self._lock:
                    if self.early_search_opened:
                        return
                    self.early_search_opened = True
                    consume = text
                    for pat in (
                        r"(?i)^(?:please\s+|can you\s+|could you\s+)?(?:google\s+search|search(?:\s+on)?\s+google|google)\s*",
                        r"(?i)^(?:please\s+|can you\s+|could you\s+)?(?:search|look\s*up|find)\s+(?:for\s+)?",
                    ):
                        m = re.match(pat, text)
                        if m:
                            consume = m.group(0).strip()
                            break
                    self.consumed_prefix = (self.consumed_prefix + " " + consume).strip().lower()
                    self.acted_on = True
                    self.acts += 1
                    self.acted_text = consume
                if self.dry:
                    reply = f"[dry] open Google ({decision.plan.args.get('engine', 'google')})"
                else:
                    from spacedive.modes.browser_search import open_google

                    reply = open_google()
                self.history.append({
                    "trigger": trigger,
                    "text": consume,
                    "action": "early_search",
                    "args": dict(decision.plan.args),
                    "reply": reply,
                    "at": time.time(),
                })
                print(f"  ◀ early open Google: {reply}")
                with self._lock:
                    self.acted_on = False
                return

            if decision.decision != "act" or decision.plan is None:
                if decision.decision == "wait" and not is_final:
                    self._schedule_silence()
                return
            with self._lock:
                if self.acted_on:
                    return
                consume = text
                live = self.text
                if plan.action == "open_app" and live.lower().startswith(text.lower()):
                    tail = live[len(text) :].lstrip()
                    if tail.lower().startswith("app"):
                        consume = (text + " " + tail.split()[0]).strip()
                self.acted_on = True
                self.acts += 1
                self.acted_text = consume
                self.consumed_prefix = (self.consumed_prefix + " " + consume).strip().lower()
                if self._timer:
                    self._timer.cancel()
                if self._silence:
                    self._silence.cancel()
            if plan.action == "web_search" and self.early_search_opened and not self.dry:
                from spacedive.modes.browser_search import google_query

                q = str(plan.args.get("query") or text)
                reply = google_query(q)
            else:
                reply = self.execute(decision.plan)
            self.history.append({
                "trigger": trigger,
                "text": consume,
                "action": decision.plan.action,
                "args": dict(decision.plan.args),
                "reply": reply,
                "at": time.time(),
            })
            if not is_final:  # the final's reply was already shown and spoken once by deliver(): never a second line
                print(f"  ◀ early {decision.plan.action}: {reply}")
        finally:
            with self._lock:
                grew = self.text != text and not self.acted_on
                self._deciding = False
                if grew:
                    if self._timer:
                        self._timer.cancel()
                    self._timer = threading.Timer(self.debounce_ms / 1000, self._decide, args=("catchup",))
                    self._timer.daemon = True
                    self._timer.start()

    def note_partial(self, text: str) -> None:
        """A partial kept away from the model (an instant command): only the act-while-held timer watches it."""
        if not self.early_on or not self.armed():
            return
        clean = " ".join(text.strip().split())
        if not clean:
            return
        with self._lock:
            if self.final or self.early is not None or clean == self.text:
                return
            self.text = clean
            self.updated_at = time.monotonic()
            if self._stable:
                self._stable.cancel()
            self._stable = threading.Timer(self.stable_ms / 1000, self._stable_fire, args=(clean,))
            self._stable.daemon = True
            self._stable.start()

    def _stable_fire(self, text: str) -> None:
        """The live words have not changed for stable_ms while the key is held: run a safe instant action now."""
        try:
            if not (self.armed() and self.holding()):
                return
            with self._lock:
                if self.final or self.text != text or self.early is not None or self.acted_on:
                    return
            if judge(text) != "complete" or incomplete(text) or looks_compound_text(text):
                return
            core = " ".join(core_words(text))
            reply = None
            if self.instant is not None and core:
                with self._lock:
                    if self.final or self.text != text or self.early is not None:
                        return
                    self.early = {"text": text, "words": core.split(), "reply": None, "done": threading.Event()}
                try:
                    reply = self.instant(core)
                except Exception as e:  # noqa: BLE001
                    print(f"  ! early instant: {e}", flush=True)
                    reply = None
                if reply is not None:
                    self._early_done(text, "instant", {}, reply)
                    return
                with self._lock:
                    self.early = None
            try:
                plan = self._evaluate(text)
            except Exception as e:  # noqa: BLE001
                print(f"  ! early intent: {e}", flush=True)
                return
            from spacedive.brain import guard

            plan = guard.reroute(plan)
            if not safe_early(plan):
                print(f"  · held, not acting early: {plan}", flush=True)
                return
            with self._lock:
                if self.final or self.text != text or self.early is not None or not self.holding():
                    return  # more words came, or the key went up meanwhile: the final decides
                self.early = {"text": text, "words": core.split(), "reply": None, "done": threading.Event()}
            reply = self.execute(plan)
            self._early_done(text, plan.action, dict(plan.args), reply)
        except Exception as e:  # noqa: BLE001  (acting early is optional: the final still runs)
            print(f"  ! early act: {e}", flush=True)
            with self._lock:
                if self.early is not None and not self.early["done"].is_set():
                    self.early["done"].set()

    def _early_done(self, text: str, action: str, args: dict[str, Any], reply: Any) -> None:
        e = self.early
        if e is None:
            return
        e["reply"] = reply
        self.history.append({"trigger": "stable", "text": text, "action": action, "args": args, "reply": reply,
                             "at": time.time()})
        print(f"  ⚡ done while held: {text!r} → {action}: {reply}", flush=True)
        e["done"].set()

    def early_match(self, final: str, wait_s: float = 6.0) -> tuple[str | None, str]:
        """The final words against what already ran while the key was held. ("same", "") : done, never again;
        ("rest", words): only the part after it is left ("open Safari and go to LinkedIn" → "go to LinkedIn");
        (None, final): nothing ran early (or the words differ): the final as usual. Never undoes anything."""
        with self._lock:
            e = self.early
            self.early = None
            if self._stable:
                self._stable.cancel()
        if e is None:
            return None, final
        e["done"].wait(wait_s)  # the early action finishes first: the rest never races it
        head = e["words"]
        words = core_words(final)
        if words == head or (set(words) <= set(head) and len(words) >= len(head) - 1):
            return "same", ""
        if words[:len(head)] == head:
            # the rest, in the final's own spelling: skip the words of the head, then "and"/"then"
            toks = re.findall(r"\S+", _LEAD.sub("", final.strip()))
            seen, i = 0, 0
            while i < len(toks) and seen < len(head):
                seen += len(re.findall(r"[^\W_]+", toks[i].lower()))
                i += 1
            rest = _JOIN.sub("", " ".join(toks[i:]).lstrip(" ,.;")).strip()
            return ("rest", rest) if re.search(r"[^\W_]", rest) else ("same", "")
        return None, final

    def _schedule_silence(self) -> None:
        if self._silence:
            self._silence.cancel()
        wait = max(0.05, (SILENCE_COMPLETE_MS / 1000) - (time.monotonic() - self.updated_at))
        self._silence = threading.Timer(wait, self._decide, args=("silence",))
        self._silence.daemon = True
        self._silence.start()

    def feed_words(self, phrase: str, *, word_ms: int = 280, final: bool = True) -> list[dict[str, Any]]:
        """Demo/proof: feed a phrase word-by-word like browser scripts/demo.js."""
        words = phrase.split()
        uid = f"feed-{int(time.time() * 1000)}"
        acted_at: int | None = None
        for i in range(len(words)):
            partial = " ".join(words[: i + 1])
            self.handle_transcript(partial, final=False, utterance_id=uid)
            time.sleep(word_ms / 1000)
            if self.history and acted_at is None:
                acted_at = i + 1
                print(f"  ★ acted at word {acted_at}/{len(words)} on partial \"{partial}\"")
        if final:
            time.sleep(0.15)
            self.handle_transcript(phrase, final=True, utterance_id=uid)
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                time.sleep(0.25)
                if self.history and (self.final or time.monotonic() > deadline - 0.5):
                    if self.consumed_prefix and not self.acted_on:
                        continue
                    if len(self.history) >= 1 and (len(self.history) >= 2 or self.acted_on):
                        time.sleep(0.8)
                        break
        return list(self.history)

    def close(self) -> None:
        if self._stable:
            self._stable.cancel()
        if self._timer:
            self._timer.cancel()
        if self._silence:
            self._silence.cancel()
