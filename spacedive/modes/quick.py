"""One fast call per spoken question or remark: answer out loud, look at the screen, do it, or stay quiet.

Before, a question took two model calls in a row (the route model, then the answer model, ~1 s each) and the answer
was spoken only once it was complete. Now one streamed call to the fastest model decides and answers at once:

    ANSWER: <spoken reply>   a question or remark meant for Spacedive: the reply is spoken from its first sentence
    SCREEN                   a question about what is on the screen: the screen look answers (spacedive/modes/explain.py)
    TASK                     something to do: the usual routes and the click loop (spacedive/router.py)
    SILENT                   not meant for Spacedive (talking to someone else, thinking aloud, half a sentence): nothing

The call can start the moment the words are in (`start`, from the key-up path), while the intent model still runs;
`decide` then takes the call already in flight for the same words. The reply is always written in the language of
the words just said (spacedive.lang.say_in after spacedive.lang.heard), never the language of earlier turns or of the screen.

SPACEDIVE_QUICK=off: the old path (route model, then the answer). SPACEDIVE_REPLY_MODEL: the model (OpenRouter id).
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

# Measured 16 Dec 2026 (streamed, OpenRouter, time to the kind word, 16 requests EN/DE, all four kinds):
# llama-3.3-70b on the fastest provider 292 ms 16/16, gpt-oss-120b 484 ms 16/16, qwen3-32b 544 ms 14/16,
# gpt-oss-20b 489 ms 12/16, gemini-3.5-flash-lite 952 ms 16/16. The second model answers when the first fails.
MODEL = os.environ.get("SPACEDIVE_REPLY_MODEL", "meta-llama/llama-3.3-70b-instruct")
FALLBACK_MODEL = os.environ.get("SPACEDIVE_REPLY_FALLBACK", "google/gemini-3.5-flash-lite")
MAX_AGE_S = 20.0
WAIT_S = float(os.environ.get("SPACEDIVE_REPLY_TIMEOUT", "6"))
KINDS = ("answer", "screen", "task", "silent")

SYSTEM = """You are Spacedive, a voice assistant on the user's Mac. The user holds Control+Space and speaks to you.
Decide what the words just said need. Start your reply with exactly one of these four words:
ANSWER - a question or remark meant for you that needs no look at the screen: facts, general how-to, small talk,
  what Spacedive is or does. Then a colon and the spoken answer: one short sentence (two only when asked for detail), plain words, no lists,
  no markdown, no emoji. A playful question gets a playful answer.
SCREEN - a question about something on the screen or in the app in front ("what is this?", "where is the share
  button?", "what does this error mean?", "summarise this page"). Write nothing after it.
TASK - something to do on the Mac: open, write, send, reply, click, change, play, search, remember, make a note,
  remind, also when asked as a question ("can you open Safari?", "kannst du Anna schreiben?"). Write nothing after it.
SILENT - not meant for you: talking to someone else, thinking aloud, half a sentence, noise. Write nothing after it.
Write the answer in {lang}: the language of the words just said, even when earlier turns, the screen or the user's
Mac are in another language. In German write ss instead of ß and keep ä, ö, ü as they are.
About Spacedive: hold Control+Space (the talk key) and speak; let go and it answers or does it. Esc stops it.
It clicks and types in any Mac app, answers questions about the screen, and remembers what you tell it to.
Right now it is {now}.{front}"""

_TAG = re.compile(r"^\W*(ANSWER|SCREEN|TASK|SILENT)\b\W*", re.I)
_DOC = re.compile(r"\b(pdf|document|dokument|datei|file|word|docx|report|bericht|paper)\b", re.I)


# Plainly about the screen: no model needs to decide that, the screen look starts at once (~0.7 s sooner).
_SCREEN_Q = re.compile(
    r"^\W*(?:(?:hey|ok(?:ay)?|so|please)\W+)*(?:"
    r"what\s+(?:do|can)\s+you\s+see(?:\s+(?:on|in)\s+(?:my|the|this)\s+(?:screen|window|page))?|"
    r"what(?:'s|\s+is)\s+on\s+(?:my|the|this)\s+(?:screen|window|page)|"
    r"what\s+am\s+i\s+(?:looking\s+at|seeing)|"
    r"(?:describe|summari[sz]e|explain)\s+(?:my|the|this)\s+(?:screen|window|page|error)|"
    r"was\s+siehst\s+du(?:\s+(?:auf\s+dem|am)\s+bildschirm)?|"
    r"was\s+(?:ist|steht)\s+(?:auf\s+(?:dem|meinem)\s+bildschirm|hier)|"
    r"(?:beschreib|erklär|erklaer|fass)\w*\s+(?:den|die|das|diese[nsr]?|meinen)\s+(?:bildschirm|seite|fenster|fehler)"
    r")\W*$", re.I)


def obvious_screen(utterance: str) -> bool:
    """"What do you see on the screen?", "was siehst du?": a screen question, known without a model call."""
    return bool(_SCREEN_Q.match(utterance or ""))


class Spoken(str):
    """A reply already spoken while it was written: the caller shows it but does not speak it again."""

    spoken = True


@dataclass
class Result:
    kind: str  # answer | screen | task | silent | error
    text: str = ""
    ms_first: int = 0  # request start → the kind was known
    ms_total: int = 0


def enabled() -> bool:
    return (os.environ.get("SPACEDIVE_QUICK") or "on").strip().lower() not in ("0", "off", "no", "false")


def wanted(utterance: str, intent: str | None) -> bool:
    """Worth one quick call: the intent model saw no screen command ("none"), or a screen task said as a question."""
    if not enabled() or not (utterance or "").strip():
        return False
    if intent == "none":
        return True
    if intent == "task":
        from spacedive.voice import talk

        return talk.is_question(utterance)
    return False


def key(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", (text or "").lower()))


def system_prompt(front: str | None = None, code: str | None = None) -> str:
    """`code`: the reply language (default: the language now in use, after lang.heard)."""
    from spacedive import lang

    if front is None:
        try:
            from spacedive.act import actions

            front = actions.frontmost_app() or ""
        except Exception:  # noqa: BLE001
            front = ""
    return SYSTEM.format(lang=lang.say_in(code), now=time.strftime("%A %d %B %Y, %H:%M"),
                         front=f" The app in front is {front}." if front else "")


def _user(utterance: str) -> str:

    recent = []
    lines = [f"Earlier: {r['said']} -> {r['answer']}" for r in recent if r.get("said")]
    return "\n".join([*lines, f"Just said: {utterance}"])


# ------------------------------------------------------------------ the model call, streamed

def _openrouter_stream(system: str, user: str, model: str | None = None) -> Iterator[str]:
    """The reply as it is written. A failure before the first word asks FALLBACK_MODEL once."""
    sent = False
    try:
        for piece in _openrouter_once(system, user, model or MODEL):
            sent = True
            yield piece
    except Exception:
        if sent or (model or MODEL) == FALLBACK_MODEL or not FALLBACK_MODEL:
            raise
        yield from _openrouter_once(system, user, FALLBACK_MODEL)


def _openrouter_once(system: str, user: str, model: str) -> Iterator[str]:
    from spacedive.brain import llm

    body: dict[str, Any] = {"model": model, "stream": True, "temperature": 0, "max_tokens": 160,
                            "provider": {"sort": "latency"}}  # the fastest host of this model right now
    if model.startswith("google/"):
        body["reasoning"] = {"effort": "minimal", "exclude": True}
    body["messages"] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    url = "https://openrouter.ai/api/v1/chat/completions"
    with llm.shared_client().stream("POST", url, json=body, timeout=WAIT_S,
                                    headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"}) as r:
        if r.status_code >= 400:
            r.read()
            raise RuntimeError(f"reply model HTTP {r.status_code}")
        for line in r.iter_lines():
            if not line.startswith("data: ") or line.strip() == "data: [DONE]":
                continue
            try:
                d = json.loads(line[6:])
            except ValueError:
                continue
            ch = d.get("choices") or [{}]
            s = (ch[0].get("delta") or {}).get("content")
            if s:
                yield s


def _plain_call(system: str, user: str) -> Iterator[str]:
    """No OpenRouter key (Gemini key, ChatGPT plan, local mode): one non-streamed call through the providers."""
    from spacedive import local

    if local.enabled():
        from spacedive.brain import llm

        r = llm.shared_client().post(f"{llm.base()}/chat/completions", headers={"Authorization": f"Bearer {llm.key()}"},
                                     json={"model": llm.pick_model(), "temperature": 0, "max_tokens": 160,
                                           "messages": [{"role": "system", "content": system},
                                                        {"role": "user", "content": user}]})
        r.raise_for_status()
        yield r.json()["choices"][0]["message"].get("content") or ""
        return
    from spacedive.brain import providers

    text, _usage, _m = providers.chat(system, user, purpose="text", max_tokens=160)
    yield text or ""


def default_stream(system: str, user: str) -> Iterator[str]:
    from spacedive import local

    if os.environ.get("OPENROUTER_API_KEY") and not local.enabled():
        try:
            from spacedive.brain import providers

            if providers.for_purpose("text") == "openrouter":
                return _openrouter_stream(system, user)
        except Exception:  # noqa: BLE001
            return _openrouter_stream(system, user)
    return _plain_call(system, user)


class Call:
    """One call on its own thread: text pieces are queued as they arrive, so a reader can start speaking early."""

    def __init__(self, utterance: str, stream: Callable[[str, str], Iterable[str]] | None = None,
                 front: str | None = None, code: str | None = None) -> None:
        from spacedive import lang

        self.key = key(utterance)
        self.lang = lang.norm(code) or lang.current()
        self.started = time.monotonic()
        self.q: "queue.Queue[Any]" = queue.Queue()
        self.error = ""
        self.cancelled = False
        system, user = system_prompt(front, self.lang), _user(utterance)
        fn = stream or default_stream

        def run() -> None:
            try:
                for piece in fn(system, user):
                    if self.cancelled:  # other words came: stop reading (the connection closes with the stream)
                        break
                    self.q.put(piece)
            except Exception as e:  # noqa: BLE001  (the caller falls back to the route model)
                self.error = f"{type(e).__name__}: {str(e)[:160]}"
            finally:
                self.q.put(None)

        threading.Thread(target=run, daemon=True, name="spacedive-quick").start()

    def pieces(self, timeout: float = WAIT_S) -> Iterator[str]:
        deadline = self.started + timeout
        while True:
            try:
                p = self.q.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                self.error = self.error or "reply model too slow"
                return
            if p is None:
                return
            yield p


_LOCK = threading.Lock()
_PENDING: Call | None = None


def start(utterance: str, *, stream: Callable[[str, str], Iterable[str]] | None = None,
          code: str | None = None) -> Call | None:
    """Start the call for these words now, before the intent model has answered: at key up, or already while the
    key is held when the early transcript is in (`code`: the language of these words; default the one in use).
    The same words again reuse the call in flight; other words cancel it and start a new one."""
    global _PENDING
    from spacedive import lang

    if not enabled() or not key(utterance):
        return None
    want = lang.norm(code) or lang.current()
    with _LOCK:
        old = _PENDING
        if old is not None and old.key == key(utterance) and old.lang == want and not old.cancelled \
                and time.monotonic() - old.started < MAX_AGE_S:
            return old
    if old is not None:
        old.cancelled = True
    c = Call(utterance, stream, code=want)
    with _LOCK:
        _PENDING = c
    return c


def early(text: str) -> Call | None:
    """The early transcript while the key is still held: a question gets its quick call started now. Never raises."""
    try:
        from spacedive import lang
        from spacedive.voice import talk

        if not talk.is_question(text):
            return None
        return start(text, code=lang.detect(text) or lang.current())
    except Exception as e:  # noqa: BLE001
        print(f"  ! early quick reply: {e}", flush=True)
        return None


def _take(utterance: str) -> Call | None:
    global _PENDING
    with _LOCK:
        c, _PENDING = _PENDING, None
    from spacedive import lang

    if c is not None and c.key == key(utterance) and c.lang == lang.current() and not c.cancelled \
            and time.monotonic() - c.started < MAX_AGE_S:
        return c
    if c is not None:
        c.cancelled = True  # other words (or another language): redo
    return None


def clear() -> None:
    global _PENDING
    with _LOCK:
        _PENDING = None


def decide(utterance: str, *, speaker: Any = None, stream: Callable[[str, str], Iterable[str]] | None = None,
           remember: bool = False) -> Result:
    """The kind for these words, and for ANSWER the reply (spoken from its first sentence when a speaker is given)."""
    from spacedive import lang

    lang.heard(utterance)
    c = _take(utterance) if stream is None else None
    c = c or Call(utterance, stream)
    it = c.pieces()
    head = ""
    kind = None
    for p in it:
        head += p
        m = _TAG.match(head)
        if m:
            kind = m.group(1).lower()
            if kind != "answer" or len(head) > m.end():
                head = head[m.end():]
                break
            continue
        if len(head.lstrip()) >= 8:  # no tag: an answer written straight away
            kind = "answer"
            break
    else:
        if kind is None:
            if c.error or not head.strip():
                return Result("error" if c.error else "silent", ms_first=_ms(c))
            kind = "answer"
        else:
            m = _TAG.match(head)
            head = head[m.end():] if m else head
    first = _ms(c)
    if kind != "answer":
        for _ in it:  # let the call finish (nothing more is expected)
            pass
        return Result(kind, ms_first=first, ms_total=_ms(c))
    parts: list[str] = [head]
    done = threading.Event()

    def rest() -> Iterator[str]:
        try:
            yield head
            for p in it:
                parts.append(p)
                yield p
        finally:
            done.set()

    spoken = False
    if speaker is not None and _speaks_answers(speaker):
        try:
            spoken = bool(speaker.say_stream(rest(), lang=lang.heard_clearly(), kind="answer"))  # the text decides
        except Exception as e:  # noqa: BLE001  (speech never takes the reply down)
            print(f"  ! quick reply not spoken: {e}", flush=True)
    if not done.is_set():
        if spoken:
            done.wait(WAIT_S)
        else:
            for _ in rest():
                pass
    text = " ".join("".join(parts).split()).strip()
    if text.strip(" .-–—") == "":
        return Result("silent", ms_first=first, ms_total=_ms(c))
    return Result("answer", Spoken(text) if spoken else text, ms_first=first, ms_total=_ms(c))


def _speaks_answers(speaker: Any) -> bool:
    from spacedive.voice import talk

    return bool(getattr(speaker, "enabled", True)) and talk.allowed("answer") and hasattr(speaker, "say_stream")


def _ms(c: Call) -> int:
    return round((time.monotonic() - c.started) * 1000)


def wants_document(utterance: str) -> bool:
    return bool(_DOC.search(utterance or ""))
