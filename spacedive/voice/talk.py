"""When Spacedive speaks out loud.

Default (SPACEDIVE_TALK=answers): only when you asked something, when something went wrong, or when it needs you.
"Opening Safari", "Done", "Ready", "Working on it", "Bye" and suggestions are never spoken: a soft chime and
a caption under the pointer say it instead.
SPACEDIVE_TALK=all speaks everything, SPACEDIVE_TALK=off never speaks.

Spacedive also never speaks with a robotic voice: if the only voice is a basic macOS one, it shows the caption
and stays quiet. Good voices: the free on-device voice (`spacedive voice`), a downloaded Premium/Enhanced macOS
voice, or ElevenLabs.
"""
from __future__ import annotations

import os
import re

ANSWER_ROUTES = {"ask", "document", "camera", "answer"}  # camera: "what am I holding" (a written list sets "camera_write"); answer: spacedive/modes/answer.py
last_route: str | None = None  # set by the router for the current command

_QUESTION = re.compile(
    r"\?\s*$|^\s*(what|what's|whats|who|whose|why|how|when|where|which|is|are|was|were|do|does|did|can you tell|"
    r"tell me|explain|summari[sz]e|read me|wer|was|wie|wieso|weshalb|warum|wann|wo|woher|wohin|welche[rsnm]?|"
    r"erklär|erklaer|fass|lies|sag mir|qu[e']|quoi|qui|pourquoi|comment|quand|où|ou est|quel(le)?s?|explique|"
    r"che|cosa|chi|perché|perche|come|quando|dove|quale|spiega|qué|que|quién|por qué|cómo|cuándo|dónde|cuál|explica)\b",
    re.I,
)
_FAIL = re.compile(
    r"^(that failed|i couldn't|i could not|i can't|i don't see|not sure what|sorry|local mode:|"
    r"das konnte ich nicht|ich konnte|ich kann nicht|ich sehe|das hat nicht|nicht sicher|"
    r"je n'ai pas pu|non sono riuscit|no pude)|\bfailed\b|fehlgeschlagen",
    re.I,
)


def mode() -> str:
    for name in ("SPACEDIVE_TALK", "AUTODO_TALK", "SPACEDIVE_TALK"):
        v = (os.environ.get(name) or "").strip().lower()
        if v in ("answers", "all", "off"):
            return v
        if v in ("0", "no", "false", "quiet", "none"):
            return "off"
        if v in ("1", "yes", "true", "on", "everything"):
            return "all"
    return "answers"


def is_question(utterance: str) -> bool:
    return bool(_QUESTION.search(utterance or ""))


def kind_for(utterance: str, reply: str) -> str:
    """answer | fail | action"""
    if _FAIL.search(reply or ""):
        return "fail"
    if last_route in ANSWER_ROUTES or is_question(utterance):
        return "answer"
    return "action"


def allowed(kind: str) -> bool:
    m = mode()
    if m == "off":
        return False
    if m == "all":
        return True
    return kind in ("answer", "fail", "ask")


def say_voice_ok(voice: str) -> bool:
    """A basic macOS voice sounds robotic: only Premium/Enhanced ones (or one the user chose) are used."""
    if os.environ.get("TTS_VOICE") or os.environ.get("TTS_VOICE_DE"):
        return True
    return "(Premium)" in voice or "(Enhanced)" in voice
