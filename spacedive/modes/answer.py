"""Something said while holding the talk key with nothing to do on screen: the model judges whether a reply fits.

A question or a remark meant for Spacedive gets a short spoken reply (the chosen voice, e.g. ElevenLabs).
Held-key speech is always meant for Spacedive, so it always gets a reply (unclear words: what was understood, and a question).
"""
from __future__ import annotations

SYSTEM = (
    "You are Spacedive, a voice assistant on the user's Mac. The user said this to you out loud. "
    "Reply in {lang}, the language of the words just said, in one short spoken sentence (two only when asked for detail), plain words, no lists, no markdown. "
    "A playful question or a tongue twister gets a playful, witty answer. In German use ss instead of ß. "
    "The user held the talk key, so the words are meant for you: always reply. If they are unclear, say in one short "
    "sentence what you understood and ask what to do."
)


def handle(utterance: str) -> str:
    text = (utterance or "").strip()
    if not text:
        return ""
    from spacedive.voice import talk

    # The reply is an answer: spoken in the default "answers only" mode even when the user did not phrase a
    # question ("Peter Piper picked a peck of pickled peppers" was answered, then only shown and chimed).
    talk.last_route = "answer"
    try:
        from spacedive.brain import providers

        import time

        now = time.strftime("%A %d %B %Y, %H:%M %Z")  # "what time is it in Tokyo" needs the real now
        from spacedive import lang

        reply, _usage, _model = providers.chat(SYSTEM.replace("{lang}", lang.say_in()) + f" Right now it is {now} where the user is.", text,
                                               purpose="text", max_tokens=160)
    except Exception as e:  # noqa: BLE001  (no model or no network: say so instead of staying silent)
        print(f"  ! answer: {e}", flush=True)
        from spacedive import lang

        return lang.t("Dazu habe ich gerade keine Antwort.", "I can't answer that right now.")
    reply = " ".join((reply or "").split())
    return "" if reply.strip(" .-–—") == "" else reply
