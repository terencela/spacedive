"""The reply follows the language of the words just said (16 Dec 2026, engine.log 14:38-14:39).

1. Spoken English "What is this, what is Control Space?" came back from the clip model as German ("Was ist das, was
   Control Space?"): the clip prompt now says that English and German can sound alike and an accent does not change
   the language, and names the Mac's languages only as a hint.
2. Then "What is Control Space?" (English) got a German answer: the screen-question prompt said "the user's
   language", and the recent turns it was given were German. Every answer prompt now names the language of the
   words just said. A route model's language guess about other words (a half sentence) never changes it.
"""
from __future__ import annotations

import json

from spacedive import lang

GERMAN_THEN = "Was ist das, was Control Space?"
ENGLISH_NOW = "What is Control Space?"


def test_detect_both_utterances():
    assert lang.detect(ENGLISH_NOW) == "en"
    assert lang.detect("What is this, what is Control Space?") == "en"
    assert lang.detect(GERMAN_THEN) == "de"


def test_english_after_german_is_english():
    lang.heard(GERMAN_THEN)
    assert lang.current() == "de"
    lang.heard(ENGLISH_NOW)
    assert lang.current() == "en"
    assert lang.say_in() == "English"


def test_hint_never_turns_english_into_german():
    lang.heard(ENGLISH_NOW)
    assert lang.hint("de", ENGLISH_NOW) == "en"
    assert lang.hint("de") == "en"


def test_hint_about_other_words_is_ignored():
    """A route model's guess about a partial ("Was it Elvis") or an earlier command never sets the language."""
    lang.heard("Spotify Despacito")  # no signal: a model hint could fill in
    assert lang.hint("fr", "Was it Elvis") == lang.current() != "fr"
    assert lang.hint("fr", "Spotify Despacito") == "fr"  # about these very words: used


def test_explain_prompt_names_the_language_just_heard(monkeypatch):
    from spacedive.brain import llm
    from spacedive.modes import explain

    monkeypatch.setattr(llm, "key", lambda: "test")
    sent = {}

    class Client:
        def post(self, url, headers=None, json=None):  # noqa: A002
            sent.update(json)

            class R:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {"choices": [{"message": {"content": '{"answer": "A shortcut.", "steps": []}'}}]}

            return R()

    lang.heard(GERMAN_THEN)
    lang.heard(ENGLISH_NOW)
    explain.ask_model(ENGLISH_NOW, "Notes", "Notes", [], client=Client())
    system = sent["messages"][0]["content"]
    assert "Answer in English" in system
    lang.heard(GERMAN_THEN)
    explain.ask_model(GERMAN_THEN, "Notes", "Notes", [], client=Client())
    assert "Answer in Swiss Standard German" in sent["messages"][0]["content"]


def test_answer_prompt_names_the_language_just_heard(monkeypatch):
    from spacedive.brain import providers
    from spacedive.modes import answer

    seen = []
    monkeypatch.setattr(providers, "chat", lambda system, user, **kw: (seen.append(system), ("Hi.", {}, "m"))[1])
    lang.heard(GERMAN_THEN)
    lang.heard(ENGLISH_NOW)
    answer.handle(ENGLISH_NOW)
    assert "Reply in English" in seen[-1]


def test_quick_prompt_names_the_language_just_heard():
    from spacedive.modes import quick

    lang.heard(GERMAN_THEN)
    assert "answer in Swiss Standard German" in quick.system_prompt(front="Notes")
    lang.heard(ENGLISH_NOW)
    assert "answer in English" in quick.system_prompt(front="Notes")


def test_quick_answer_for_english_after_german_turns(monkeypatch):
    """The two utterances from the log, end to end through the quick call (model replaced): the prompt it gets for
    the English question asks for English, whatever the earlier German turn was."""
    from spacedive.modes import quick

    prompts = []

    def stream(system, user):
        prompts.append((system, user))
        yield "ANSWER: Control Space is the talk key."

    r1 = quick.decide(GERMAN_THEN, stream=lambda s, u: iter(["ANSWER: Das ist die Sprechtaste."]))
    assert r1.kind == "answer"
    r2 = quick.decide(ENGLISH_NOW, stream=stream)
    assert r2.kind == "answer" and r2.text == "Control Space is the talk key."
    assert "answer in English" in prompts[-1][0]
    assert lang.current() == "en"


def test_clip_prompt_keeps_accented_english_english(monkeypatch):
    from spacedive.voice import clip

    monkeypatch.setattr(clip, "hints", lambda: "Spacedive")
    p = clip.prompt()
    assert "'what is' and 'was ist'" in p
    assert "accent does not change the language" in p
    assert "never translate" in p


def test_clip_language_line_is_only_a_hint(monkeypatch):
    import sys
    import types

    from spacedive.voice import clip

    fake = types.ModuleType("Foundation")
    fake.NSLocale = types.SimpleNamespace(preferredLanguages=lambda: ["de-CH", "en-US"])
    monkeypatch.setitem(sys.modules, "Foundation", fake)
    monkeypatch.delenv("SPACEDIVE_LISTEN_LOCALE", raising=False)
    monkeypatch.delenv("SPACEDIVE_LANG", raising=False)
    line = clip.language_line()
    assert line == "The speaker may speak German or English (a hint, not the answer)."


def test_router_language_guess_uses_the_words_it_judged(monkeypatch):
    from spacedive import router

    lang.heard("Spotify Despacito")
    router.decide("Was it Elvis", {"ask": "a", "desktop": "b"},
                  chat=lambda *a, **k: {"route": "ask", "lang": "fr"})
    assert lang.current() != "fr"
    lang.heard(ENGLISH_NOW)
    router.decide(ENGLISH_NOW, {"ask": "a", "desktop": "b"}, chat=lambda *a, **k: {"route": "ask", "lang": "de"})
    assert lang.current() == "en"


def test_docs_prompt_names_the_language():
    from spacedive.routes import docs

    assert "{lang}" in docs.SYSTEM
    assert "English" in docs.SYSTEM.format(memory="", lang="English")
    json.dumps(docs.SYSTEM)  # still a plain string
