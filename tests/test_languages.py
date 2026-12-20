"""Every language, not only German and English: detection, fixed texts (built-in tables → disk cache → one model
translation → English), local mode never translating over the network, prompts naming the language, the listening
locale, and the fast paths in French, Italian, Spanish and Portuguese.

Fakes only, except the tests marked `live` (they need OPENROUTER_API_KEY and are skipped without it):
    uv run --env-file .env pytest -q tests/test_languages.py -k live
"""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from pathlib import Path

import pytest

from spacedive import broker, lang, local
from spacedive.brain.brain import domain_guess, text_candidates

ROOT = Path(__file__).resolve().parents[1]
LIVE = bool(os.environ.get("OPENROUTER_API_KEY")) and not local.enabled()
live = pytest.mark.skipif(not LIVE, reason="needs OPENROUTER_API_KEY (live model test)")

# SFSpeechRecognizer.supportedLocales() on macOS 26 (read on this Mac, 14 Dec 2026): 63 locales, 34 languages.
APPLE_LOCALES = ("ar-SA ca-ES cs-CZ da-DK de-AT de-CH de-DE el-GR en-AE en-AU en-CA en-GB en-ID en-IE en-IN en-NZ en-PH "
                 "en-SA en-SG en-US en-ZA es-419 es-CL es-CO es-ES es-MX es-US fi-FI fr-BE fr-CA fr-CH fr-FR he-IL hi-IN "
                 "hi-IN-translit hi-Latn hr-HR hu-HU id-ID it-CH it-IT ja-JP ko-KR ms-MY nb-NO nl-BE nl-NL pl-PL pt-BR "
                 "pt-PT ro-RO ru-RU sk-SK sv-SE th-TH tr-TR uk-UA vi-VN wuu-CN yue-CN zh-CN zh-HK zh-TW").split()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in ("SPACEDIVE_LANG", "AUTODO_LANG", "SPACEDIVE_LANG", "SPACEDIVE_LISTEN_LOCALE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(lang, "mac_language", lambda: None)
    monkeypatch.setattr(lang, "mac_locale_tag", lambda: None)
    monkeypatch.setattr(lang, "mac_region", lambda: None)
    monkeypatch.setenv("SPACEDIVE_LANG_CACHE", str(tmp_path / "langcache"))
    monkeypatch.setenv("AUTODO_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setenv("AUTODO_HELPERS", str(tmp_path / "helpers"))
    monkeypatch.setenv("AUTODO_SUGGESTIONS", str(tmp_path / "sugg.json"))
    monkeypatch.setenv("AUTODO_ROUTINES", str(tmp_path / "routines.json"))
    monkeypatch.setenv("AUTODO_ALWAYS", str(tmp_path / "approvals.json"))
    monkeypatch.setenv("AUTODO_NOTIFY", "0")
    lang._tables.clear()
    lang._tried.clear()
    lang._prefetching.clear()
    yield
    lang._tables.clear()
    lang._tried.clear()
    lang._prefetching.clear()


def speak(code, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LANG", code)


# ---------------------------------------------------------------- detection

@pytest.mark.parametrize("text, code", [
    ("ouvre Safari et cherche la météo à Lausanne", "fr"),
    ("crée une note appelée Courses", "fr"),
    ("envoie un message à Marie", "fr"),
    ("mets la musique en pause", "fr"),
    ("apri Safari e cerca il meteo a Lugano", "it"),
    ("crea una nota chiamata Spesa", "it"),
    ("manda una mail a Marco", "it"),
    ("abre Safari y busca el tiempo en Madrid", "es"),
    ("crea una nota llamada Compras", "es"),
    ("abre o Safari e pesquisa o tempo em Lisboa", "pt"),
    ("cria uma nota chamada Compras", "pt"),
    ("open Safari en zoek het weer in Amsterdam", "nl"),
    ("otwórz Safari i wyszukaj pogodę w Warszawie", "pl"),
    ("Safari aç ve İstanbul için hava durumunu ara", "tr"),
    ("öppna Safari och sök vädret i Stockholm", "sv"),
    ("åbn Safari og søg efter vejret i København", "da"),
    ("åpne Safari og søk etter været i Oslo", "no"),
    ("avaa Safari ja hae sää Helsingissä", "fi"),
    ("otevři Safari a najdi počasí v Praze", "cs"),
    ("deschide Safari și caută vremea în București", "ro"),
    ("nyisd meg a Safarit és keresd az időjárást", "hu"),
    ("buka Safari dan cari cuaca di Jakarta", "id"),
    ("mở Safari và tìm thời tiết ở Hà Nội", "vi"),
    ("Safariを開いて東京の天気を検索して", "ja"),
    ("사파리를 열고 서울 날씨를 검색해 줘", "ko"),
    ("打开Safari搜索北京的天气", "zh"),
    ("открой Safari и найди погоду в Москве", "ru"),
    ("відкрий Safari і знайди погоду в Києві", "uk"),
    ("افتح سفاري وابحث عن الطقس في دبي", "ar"),
    ("سافاری را باز کن و هوای تهران را پیدا کن", "fa"),
    ("פתח את ספארי וחפש את מזג האוויר", "he"),
    ("सफारी खोलो और दिल्ली का मौसम खोजो", "hi"),
    ("άνοιξε το Safari και ψάξε τον καιρό στην Αθήνα", "el"),
    ("เปิด Safari แล้วค้นหาสภาพอากาศ", "th"),
    ("öffne Safari und such Wetter Zürich", "de"),
    ("fasse das Dokument zusammen", "de"),
    ("open Safari and search the weather in London", "en"),
    ("take a screenshot", "en"),
    ("go to youtube.com", "en"),
])
def test_detect_many_languages(text, code):
    assert lang.detect(text) == code


@pytest.mark.parametrize("text", ["Spotify", "Tagesplan", "Strasse", "ok", "Safari", "Zoom", "abre Safari", "", "   "])
def test_no_clear_signal_is_none(text):
    assert lang.detect(text) is None


@pytest.mark.parametrize("text", [
    "play the next song", "type hello world", "new tab", "go back", "scroll down", "close this window",
    "search for flights to Rome", "reply to the last email", "click the blue button", "show me the downloads folder",
    "write an email to Marco about the meeting", "delete this file", "select all", "lock the screen",
])
def test_english_commands_never_flip_to_another_language(text):
    assert lang.detect(text) in ("en", None)


@pytest.mark.parametrize("text", [
    "nächster Song", "schreib Hallo Anna", "neuer Tab", "geh zurück", "scroll runter", "mach einen Screenshot",
    "öffne Slack und schick Anna eine Nachricht", "was steht heute in meinem Kalender", "schliess das Fenster",
    "such Flüge nach Rom", "klick auf den blauen Knopf", "lösch diese Datei", "Bildschirm sperren",
])
def test_german_commands_stay_german(text):
    assert lang.detect(text) in ("de", None)


def test_detection_is_fast():
    texts = ["ouvre Safari et cherche la météo à Lausanne", "apri Safari e cerca il meteo", "Safariを開いて",
             "open the downloads folder", "such Wetter Zürich"] * 200
    t0 = time.perf_counter()
    for s in texts:
        lang.detect(s)
    per_call_us = (time.perf_counter() - t0) / len(texts) * 1e6
    assert per_call_us < 500, per_call_us  # measured ~15 µs on an M-series Mac


def test_heard_follows_any_language_and_keeps_it_without_signal():
    assert lang.heard("ouvre Safari et cherche la météo") == "fr"
    assert lang.heard("Spotify") == "en"  # no signal: English, the earlier language does not stick
    assert lang.heard("apri il calendario") == "it"
    assert lang.heard("Safariを開いて") == "ja"
    assert lang.heard("open the downloads folder") == "en"


def test_router_hint_only_fills_in_when_the_words_gave_no_signal():
    lang.heard("open the downloads folder")
    assert lang.hint("es") == "en"            # clear English: the model's guess is ignored
    lang.heard("abre Safari")                 # Spanish or Portuguese: no clear winner
    assert lang.current() == "en"
    assert lang.hint("pt-BR") == "pt"         # the router's "lang" decides
    assert lang.hint("es") == "pt"            # only once per utterance
    assert lang.hint("klingon!") == "pt"


def test_router_decide_passes_lang_to_hint():
    from spacedive import router

    lang.heard("Spotify pausa")               # no signal
    assert router.decide("Spotify pausa", {"desktop": "d", "script": "s"},
                         chat=lambda *a, **k: {"route": "script", "lang": "it"}) == "script"
    assert lang.current() == "it"
    assert "German or English" not in router.SYSTEM and '"lang"' in router.SYSTEM


@pytest.mark.parametrize("raw, code", [
    ("fr-CH", "fr"), ("pt_BR", "pt"), ("zh-Hant-TW", "zh"), ("nb", "no"), ("iw", "he"), ("de", "de"), ("EN-us", "en"),
    ("es-419", "es"), ("yue-CN", "yue"), ("", None), ("123", None), ("français", None),
])
def test_norm(raw, code):
    assert lang.norm(raw) == code


def test_configured_and_mac_language_any_code(monkeypatch):
    assert lang.current() == "en"
    monkeypatch.setattr(lang, "mac_language", lambda: "it")
    assert lang.current() == "it"
    speak("fr-CH", monkeypatch)
    assert lang.current() == "fr"
    with lang.using("ja"):
        assert lang.current() == "ja"
    assert lang.current() == "fr"


def test_a_job_keeps_its_language():
    lang.heard("cherche des hôtels à Lugano")
    with lang.using(lang.current()):
        lang.heard("open the downloads folder")  # inside the job: only the job follows
        assert lang.current() == "en"
    assert lang.current() == "fr"


# ---------------------------------------------------------------- names in prompts

@pytest.mark.parametrize("code, want", [("fr", "French"), ("it", "Italian"), ("es", "Spanish"), ("pt", "Portuguese"),
                                        ("ja", "Japanese"), ("ar", "Arabic"), ("en", "English"), ("xh", "xh")])
def test_say_in_names_the_language(code, want, monkeypatch):
    speak(code, monkeypatch)
    assert lang.say_in() == want


def test_say_in_german_keeps_swiss_spelling(monkeypatch):
    speak("de-CH", monkeypatch)
    assert "Swiss Standard German" in lang.say_in()


def test_no_prompt_says_german_or_english_only():
    hits = [str(p.relative_to(ROOT)) for p in (ROOT / "spacedive").rglob("*.py") if "(German or English)" in p.read_text(encoding="utf-8")]
    assert hits == []




# ---------------------------------------------------------------- fixed texts

def test_builtin_tables_cover_the_code_and_keep_placeholders():
    from spacedive import lang_tables

    texts = lang_tables.english_texts()
    assert len(texts) >= 80
    for code in ("fr", "it", "es", "pt"):
        tab = lang.builtin(code)
        covered = sum(s in tab for s in texts) / len(texts)
        assert covered >= 0.9, (code, [s for s in texts if s not in tab])  # new texts: python -m spacedive.lang_tables --draft
        for en, tr in tab.items():
            assert tr.strip(), (code, en)
            assert lang._fields(tr) == lang._fields(en), (code, en, tr)
            assert tr[:1].isspace() == en[:1].isspace() and tr[-1:].isspace() == en[-1:].isspace(), (code, en, tr)


def test_t_in_french_italian_spanish_portuguese(monkeypatch):
    for code, want in (("fr", "Annulé."), ("it", "Annullato."), ("es", "Cancelado."), ("pt", "Cancelado.")):
        speak(code, monkeypatch)
        assert lang.t("Abgebrochen.", "Cancelled.") == want
    speak("fr", monkeypatch)
    assert lang.t("Läuft im Hintergrund: {name}.", "Running in the background: {name}.", name="{x}") == "En cours en arrière-plan : {x}."
    speak("de", monkeypatch)
    assert lang.t("Abgebrochen.", "Cancelled.") == "Abgebrochen."
    speak("en", monkeypatch)
    assert lang.t("Abgebrochen.", "Cancelled.") == "Cancelled."


def test_fallback_chain_cache_then_model_then_english(monkeypatch, tmp_path):
    speak("nl", monkeypatch)
    monkeypatch.setenv("SPACEDIVE_TRANSLATE", "off")
    assert lang.t("Abgebrochen.", "Cancelled.") == "Cancelled."           # nothing known, no model: English

    cache = Path(os.environ["SPACEDIVE_LANG_CACHE"])
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "nl.json").write_text(json.dumps({"Cancelled.": "Geannuleerd."}), encoding="utf-8")
    lang._tables.clear()
    assert lang.t("Abgebrochen.", "Cancelled.") == "Geannuleerd."         # translated earlier on this Mac

    calls = []
    monkeypatch.setenv("SPACEDIVE_TRANSLATE", "on")
    monkeypatch.setattr(lang, "can_translate", lambda: True)
    real = lang.translate

    def fake_translate(texts, code, chat=None):
        calls.append((tuple(texts), code))
        return real(texts, code, chat=lambda system, user, max_tokens: {k: "Klaar: {l}." for k in user})

    monkeypatch.setattr(lang, "translate", fake_translate)
    assert lang.t("Erledigt: {l}.", "Done: {l}.", l="X") == "Klaar: X."  # one model call …
    assert lang.t("Erledigt: {l}.", "Done: {l}.", l="Y") == "Klaar: Y."  # … then from memory
    assert calls == [(("Done: {l}.",), "nl")]
    assert json.loads((cache / "nl.json").read_text(encoding="utf-8"))["Done: {l}."] == "Klaar: {l}."  # and on disk
    lang._tables.clear()
    assert lang.t("Erledigt: {l}.", "Done: {l}.", l="Z") == "Klaar: Z." and len(calls) == 1


def test_bad_translations_are_dropped():
    got = lang.translate(["Done: {l}.", "Stopped.", " (paused.)"], "nl",
                         chat=lambda s, u, max_tokens: {"Done: {l}.": "Klaar: {x}.", "Stopped.": "", " (paused.)": "(gepauzeerd.)"})
    assert got == {" (paused.)": " (gepauzeerd.)"}                       # wrong placeholder and empty text stay English
    assert lang.translate(["Stopped."], "nl", chat=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))) == {}


def test_a_failed_translation_is_not_retried(monkeypatch):
    speak("sw", monkeypatch)
    monkeypatch.setattr(lang, "can_translate", lambda: True)
    calls = []
    monkeypatch.setattr(lang, "translate", lambda texts, code, chat=None: calls.append(texts) or {})
    assert lang.t("Gestoppt.", "Stopped.") == "Stopped."
    assert lang.t("Gestoppt.", "Stopped.") == "Stopped."
    assert len(calls) == 1


def test_local_mode_never_translates_over_the_network(monkeypatch):
    monkeypatch.setattr(local, "enabled", lambda: True)
    monkeypatch.setenv("SPACEDIVE_TRANSLATE", "on")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-not-real")
    speak("nl", monkeypatch)

    def no(*a, **k):
        raise AssertionError("network call in local mode")

    import httpx

    monkeypatch.setattr(httpx.Client, "send", no)
    monkeypatch.setattr(lang, "translate", no)
    assert lang.can_translate() is False
    assert lang.t("Abgebrochen.", "Cancelled.") == "Cancelled."            # English fallback
    assert lang.heard("open Safari en zoek het weer") == "nl"               # heard: no prefetch thread either
    assert "nl" not in lang._prefetching
    lang.reset()
    speak("fr", monkeypatch)
    assert lang.t("Abgebrochen.", "Cancelled.") == "Annulé."               # built-in tables still work offline


def test_prefetch_translates_the_catalog_once_in_the_background(monkeypatch):
    monkeypatch.setattr(lang, "can_translate", lambda: True)
    calls = []
    monkeypatch.setattr(lang, "translate", lambda texts, code, chat=None: calls.append((len(texts), code)) or {"Done.": "Klaar."})
    lang.heard("open Safari en zoek het weer in Amsterdam")
    lang.heard("maak een nieuwe notitie")
    for _ in range(100):
        if calls and "Done." in lang.table("nl"):
            break
        time.sleep(0.01)
    assert len(calls) == 1 and calls[0][0] >= 80 and calls[0][1] == "nl"
    assert lang.table("nl")["Done."] == "Klaar."
    lang.heard("ouvre Safari et cherche la météo")                          # built-in: nothing to fetch
    assert len(calls) == 1


# ---------------------------------------------------------------- approvals, replies

def test_dialog_and_question_in_french(monkeypatch):
    speak("fr", monkeypatch)
    assert broker.dialog_buttons() == ("Pas maintenant", "Toujours autoriser", "Autoriser une fois")
    script = broker.dialog_script(broker.Request("type", "Objet", detail="Bonjour"))
    assert '"Autoriser une fois"' in script and "Saisir: Objet «Bonjour»?" in script
    assert broker.parse_dialog("button returned:Toujours autoriser, gave up:false") == "always"
    assert broker.parse_dialog("button returned:Consenti una volta, gave up:false") is True   # Italian, from the table
    assert broker.parse_dialog("button returned:Always allow, gave up:false") == "always"
    assert broker.parse_dialog("button returned:Nicht jetzt, gave up:false") == "not_now"
    shown = []
    broker.KeyApprover(shown.append, lambda: None, timeout_s=0.01).ask(broker.Request("click", "Envoyer"))
    assert shown == ["Cliquer: Envoyer? § = oui"]


def test_always_allow_key_is_the_same_in_every_language(monkeypatch, tmp_path):
    from spacedive.routes import apple

    args = {"title": "Courses"}
    keys = set()
    for code in ("de", "en", "fr", "it"):
        speak(code, monkeypatch)
        keys.add(apple.label_for("note_create", args, "de"))
    assert keys == {"Notiz «Courses» anlegen"}
    speak("fr", monkeypatch)
    assert apple.label_for("note_create", args) == "Créer la note « Courses »"
    assert apple._done("note_create", args) == "C’est fait : la note « Courses » a été créée."


def test_risky_policy_asks_for_labels_in_other_languages():
    ap = broker.AutoApprover(False)
    b = broker.Broker(ap, None, policy="risky")
    for label in ("Supprimer la note", "Invia il messaggio", "Borrar el archivo", "Apagar o ficheiro", "Envoyer"):
        assert b.check("script", label) is False, label
    assert b.check("script", "Ajouter une ligne", key="Zeile löschen") is False   # the German key counts too
    assert b.check("script", "Ajouter une ligne") is True
    assert len(ap.asked) == 6






def test_persona_flavor_is_english_only(monkeypatch):
    from spacedive.brain import persona

    monkeypatch.setattr(persona, "PERSONA", "alfred")
    speak("fr", monkeypatch)
    assert persona.flavor("C’est fait.") == "C’est fait."
    speak("en", monkeypatch)
    assert persona.flavor("Done.") != "Done."


# ---------------------------------------------------------------- fast paths

@pytest.mark.parametrize("utterance, span", [
    ("cherche la météo à Lausanne", "la météo à Lausanne"),
    ("cherche sur Google la météo à Genève", "la météo à Genève"),
    ("cerca voli per Roma", "voli per Roma"),
    ("busca hoteles en Madrid", "hoteles en Madrid"),
    ("pesquisa voos para Lisboa", "voos para Lisboa"),
    ("écris Bonjour Anna", "Bonjour Anna"),
    ("scrivi Ciao Marco", "Ciao Marco"),
    ("escribe Hola Ana", "Hola Ana"),
    ("escreve Olá Ana", "Olá Ana"),
    ("such Wetter Zürich", "Wetter Zürich"),
])
def test_search_and_type_spans(utterance, span):
    assert span in text_candidates(utterance).values()


@pytest.mark.parametrize("utterance, dom", [
    ("ouvre youtube", "youtube.com"), ("va sur le site galaxus", "galaxus.com"), ("apri il sito di repubblica", "repubblica.com"),
    ("abre amazon", "amazon.com"), ("abra o site da globo", "globo.com"), ("vai su wikipedia punto com", "wikipedia.com"),
    ("ouvre galaxus.ch", "galaxus.ch"), ("open youtube", "youtube.com"),
])
def test_open_website_in_other_languages(utterance, dom):
    assert domain_guess(utterance) == dom


# ---------------------------------------------------------------- listening locale

def test_listen_tag_from_settings(monkeypatch):
    assert lang.listen_tag() is None                                        # nothing known: the recognizer's default
    monkeypatch.setattr(lang, "mac_locale_tag", lambda: "de-CH")
    assert lang.listen_tag() == "de-CH"                                     # first macOS language
    speak("fr", monkeypatch)
    monkeypatch.setattr(lang, "mac_region", lambda: "CH")
    assert lang.listen_tag() == "fr-CH"                                     # bare code + the Mac's region
    speak("pt-BR", monkeypatch)
    assert lang.listen_tag() == "pt-BR"
    monkeypatch.setenv("SPACEDIVE_LISTEN_LOCALE", "it_CH")
    assert lang.listen_tag() == "it-CH"                                     # listening can differ from replies
    assert lang.listen_code() == "it"


@pytest.mark.parametrize("want, region, got", [
    ("fr-CH", None, "fr-CH"), ("fr", "CH", "fr-CH"), ("fr", None, "fr-FR"), ("it", "CH", "it-CH"), ("it", "US", "it-IT"),
    ("pt", None, "pt-PT"), ("pt-BR", "CH", "pt-BR"), ("de", "CH", "de-CH"), ("de", "AT", "de-AT"), ("en-US", "CH", "en-US"),
    ("en", "CH", "en-US"), ("ja", "CH", "ja-JP"), ("zh-TW", None, "zh-TW"), ("nb", None, "nb-NO"), ("no", None, "nb-NO"),
    ("es-419", None, "es-419"), ("es", "MX", "es-MX"), ("sw", None, None), ("", None, None),
])
def test_pick_locale(want, region, got):
    assert lang.pick_locale(want, APPLE_LOCALES, region) == got


def test_region_of():
    assert lang.region_of("en_US@rg=chzzzz") == "CH"
    assert lang.region_of("de_CH") == "CH"
    assert lang.region_of("es-419") == "419"
    assert lang.region_of("zh-Hant-TW") == "TW"
    assert lang.region_of("fr") is None


def test_live_speech_listens_in_the_configured_locale(monkeypatch):
    live_speech = pytest.importorskip("spacedive.voice.live_speech")
    speak("it", monkeypatch)
    monkeypatch.setattr(lang, "mac_region", lambda: "CH")
    assert live_speech.listen_locale(APPLE_LOCALES) == "it-CH"
    speak("sw", monkeypatch)
    assert live_speech.listen_locale(APPLE_LOCALES) is None                 # not an Apple language: system default
    found = live_speech.supported_locales()                                 # class method only: no recognizer, no prompt
    assert not found or "fr-CH" in found


def test_whisper_language(monkeypatch):
    from spacedive import config
    from spacedive.voice import stt

    speak("fr", monkeypatch)
    monkeypatch.setattr(config, "WHISPER_MODEL", Path("/x/ggml-base.en.bin"))
    assert stt._whisper_language() == "en"                                  # English-only model
    monkeypatch.setattr(config, "WHISPER_MODEL", Path("/x/ggml-large-v3-turbo.bin"))
    assert stt._whisper_language() == "fr"


# ---------------------------------------------------------------- text to speech

def test_speak_passes_lang_when_the_speaker_takes_it(monkeypatch):
    speak("it", monkeypatch)

    class Old:
        def say(self, text, wait=False):
            self.got = (text, wait)

    class New:
        def say(self, text, wait=False, lang=None):
            self.got = (text, lang)

    class Kw:
        def say(self, text, **kw):
            self.got = (text, kw)

    o, n, k = Old(), New(), Kw()
    lang.speak(o, "Fatto.")
    lang.speak(n, "Fatto.")
    lang.speak(k, "Fatto.", wait=True)
    assert o.got == ("Fatto.", False) and n.got == ("Fatto.", "it") and k.got == ("Fatto.", {"wait": True, "lang": "it"})


# ---------------------------------------------------------------- review: German and English keep their old rule

@pytest.mark.parametrize("prev, text, code", [
    ("open the downloads folder", "Wetter Zürich", "de"),      # ü is also Turkish and Hungarian: German wins the tie
    ("open the downloads folder", "Termin um 3", "de"),
    ("open the downloads folder", "Hallo Anna", "de"),         # "hallo" is also Dutch
    ("open the downloads folder", "Lautstärke 60", "de"),
    ("open the downloads folder", "Neue E-Mail", "de"),
    ("öffne den Kalender", "do number one", "en"),             # "do" is also Polish and Portuguese
    ("öffne den Kalender", "open Le Monde", "en"),
    ("öffne den Kalender", "not now", "en"),                   # "not" was Turkish only
    ("öffne den Kalender", "save as PDF", "en"),               # "as" was Portuguese only
    ("öffne den Kalender", "ruf Ben an", "en"),                # a name is not Turkish; no signal: English
    ("öffne den Kalender", "Ende Mai", "en"),                  # "Mai" is not Vietnamese; no signal: English
    ("öffne den Kalender", "call Finn", "en"),                 # "Finn" is not Norwegian; no signal: English
    ("öffne den Kalender", "Wecker um 7", "en"),               # "um" is not Portuguese; no signal: English
    ("ouvre le calendrier", "hier", "fr"),                     # a tie that includes the language in use keeps it
    ("apri il calendario", "no", "en"),                        # en/pt tie without Italian: English
])
def test_ties_and_names_keep_german_and_english(prev, text, code):
    lang.heard(prev)
    assert lang.heard(text) == code


@pytest.mark.parametrize("text, hinted", [("Spotify", "en"), ("Pause", "en"), ("Netflix", "en"), ("Despacito", "es"),
                                          ("Spotify Tagesplan", "de"), ("Spotify Pause", "en")])
def test_router_hint_never_flips_on_a_name_or_to_german_or_english(text, hinted):
    for prev, code in (("öffne den Kalender", "en"), ("open the downloads folder", "en")):  # no signal: English
        lang.heard(prev)
        lang.heard(text)
        assert lang.hint(hinted) == code, (prev, text)


def test_dialog_buttons_that_merge_fall_back_to_english(monkeypatch):
    speak("nl", monkeypatch)
    monkeypatch.setattr(lang, "tr", lambda en, code=None, **k: {"Not now": "Niet nu"}.get(en, "Toestaan"))
    assert broker.dialog_buttons() == ("Not now", "Always allow", "Allow once")
    monkeypatch.setattr(lang, "tr", lambda en, code=None, **k: {"Not now": 'Niet "nu"', "Always allow": "Altijd toestaan",
                                                                "Allow once": "Eenmalig toestaan"}.get(en, en))
    script = broker.dialog_script(broker.Request("click", "OK"))
    assert 'buttons {"Niet \\"nu\\"", "Altijd toestaan", "Eenmalig toestaan"}' in script


# ---------------------------------------------------------------- live (real models, a few cents at most)

@live
@pytest.mark.parametrize("utterance, code, title, reply", [
    ("crée une note appelée Courses", "fr", "Courses", "C’est fait : la note « Courses » a été créée."),
    ("crea una nota chiamata Spesa", "it", "Spesa", "Fatto: nota «Spesa» creata."),
])
def test_live_french_and_italian_through_the_router(utterance, code, title, reply, monkeypatch):
    """Real router (gpt-6-luna) and the real Apple-route planner; the AppleScript is NOT run (fake runner)."""
    from spacedive import router
    from spacedive.routes import apple

    available = {"desktop": "Click and type in the Mac app that is in front.",
                 "apple": "Apple Notes, Reminders or Calendar: make a note, a reminder, a calendar event, or read them.",
                 "browser": "Work on websites: open pages, search, read, click, fill forms.",
                 "ignore": "Not a command for the computer."}
    assert lang.heard(utterance) == code
    t0 = time.perf_counter()
    route = router.decide(utterance, available)
    ms = (time.perf_counter() - t0) * 1000
    print(f"\n  router {code}: {route} in {ms:.0f} ms")
    assert route == "apple"
    ran = []
    monkeypatch.setattr(apple, "run_osascript", lambda s: ran.append(s) or "")
    said = apple.handle(utterance, run=lambda s: ran.append(s) or "")
    assert said == reply, said
    assert ran and title in ran[0] and 'tell application "Notes"' in ran[0]


@live
def test_live_router_lang_for_an_ambiguous_command():
    from spacedive import router

    lang.heard("open the downloads folder")
    lang.heard("Spotify, pausa")  # no clear signal locally: English stays …
    assert lang.current() == "en"
    route = router.decide("Spotify, pausa", {"desktop": "d", "script": "AppleScript for Spotify, Music, Finder"})
    print(f"\n  router: {route}, lang now {lang.current()}")
    assert route in ("script", "desktop") and lang.current() in ("it", "es", "pt", "ca")  # … until the router's lang fills in


@live
def test_live_translation_on_first_use_is_cached(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TRANSLATE", "on")
    speak("nl", monkeypatch)
    t0 = time.perf_counter()
    first = lang.t("Abgebrochen.", "Cancelled.")
    ms_first = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    again = lang.t("Abgebrochen.", "Cancelled.")
    ms_again = (time.perf_counter() - t0) * 1000
    print(f"\n  first use nl: {first!r} in {ms_first:.0f} ms; cached: {ms_again:.2f} ms")
    assert first != "Cancelled." and first == again and ms_again < 5
    assert lang.t("Erledigt: {l}.", "Done: {l}.", l="X").count("X") == 1
    cached = json.loads((Path(os.environ["SPACEDIVE_LANG_CACHE"]) / "nl.json").read_text(encoding="utf-8"))
    assert cached["Cancelled."] == first
