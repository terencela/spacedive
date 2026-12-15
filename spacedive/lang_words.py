"""Data for `spacedive.lang.detect`: language names, command words per language, telltale letters and scripts.

Kept apart from lang.py so the rules stay readable. Words are lower case. A word may sit in several languages
(it then counts for each); words that many languages share ("in", "no", "me") are left out on purpose.
"""
from __future__ import annotations

# English names (used in model prompts: "write `say` in French"). Covers the ~60 languages Apple dictation knows
# and the common BCP-47 base codes around them.
NAMES = {
    "af": "Afrikaans", "ar": "Arabic", "bg": "Bulgarian", "bn": "Bengali", "ca": "Catalan", "cs": "Czech",
    "cy": "Welsh", "da": "Danish", "de": "German", "el": "Greek", "en": "English", "es": "Spanish", "et": "Estonian",
    "eu": "Basque", "fa": "Persian", "fi": "Finnish", "fil": "Filipino", "fr": "French", "ga": "Irish",
    "gl": "Galician", "gu": "Gujarati", "he": "Hebrew", "hi": "Hindi", "hr": "Croatian", "hu": "Hungarian",
    "hy": "Armenian", "id": "Indonesian", "is": "Icelandic", "it": "Italian", "ja": "Japanese", "ka": "Georgian",
    "kk": "Kazakh", "km": "Khmer", "kn": "Kannada", "ko": "Korean", "lt": "Lithuanian", "lv": "Latvian",
    "mk": "Macedonian", "ml": "Malayalam", "mr": "Marathi", "ms": "Malay", "nl": "Dutch", "no": "Norwegian",
    "pa": "Punjabi", "pl": "Polish", "pt": "Portuguese", "rm": "Romansh", "ro": "Romanian", "ru": "Russian",
    "sk": "Slovak", "sl": "Slovenian", "sq": "Albanian", "sr": "Serbian", "sv": "Swedish", "sw": "Swahili",
    "ta": "Tamil", "te": "Telugu", "th": "Thai", "tl": "Tagalog", "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu",
    "uz": "Uzbek", "vi": "Vietnamese", "wuu": "Shanghainese", "yue": "Cantonese", "zh": "Chinese", "zu": "Zulu",
}
# Old or regional codes → the base code used everywhere here.
ALIASES = {"nb": "no", "nn": "no", "iw": "he", "in": "id", "ji": "yi", "tl": "fil", "zh_hans": "zh", "zh_hant": "zh"}

_WORDS = {
    # de and en: the lists lang.py used before, unchanged, so German/English detection behaves as it did.
    "de": "ich du er sie wir ihr ist sind bin bist nicht und oder aber der die das dem den des ein eine einen einem einer "
          "mit für fuer auf aus bitte danke mach mache machen öffne oeffne öffnen such suche suchen schreib schreibe zeig "
          "zeige zeigen wie wo welche welcher welches warum wann mein meine meinen meinem dein deine dir mir mich dich "
          "merk merke vergiss erstell erstelle erstellen neue neuen neues hintergrund jeden jede jedes täglich werktags "
          "morgen heute gestern uhr nach von vom zum zur im ins auch noch jetzt alle alles kannst kann habe hast hat "
          "geht gibt gib schliess schliesse schließe starte starten spiel spiele nächster nächste naechste lösch lösche "
          "loesch klick klicke tipp tippe hallo ja nein vorschlag vorschläge vorschlaege helfer notiz notizen erinnerung "
          "termin kalender gemerkt fertig läuft erledigt über unter zwischen nochmal einmal immer etwas nichts "
          # added with the other languages: everyday commands that had no German word in the list
          "neuer neu geh gehe zurück runter rauf hoch lauter leiser bildschirm sperren sperre fasse zusammen fenster "
          "ordner datei knopf nachricht pausiere auswählen rückgängig schick schicke antworte kopiere einfügen hier",
    "en": "the a to my me please open what how where why when is are and or with for of on this that it you "
          "your can could would do does show find search write make create remember forget background every daily "
          "weekdays today tomorrow yesterday at new play next close click type send delete run suggest suggestion "
          "suggestions helper helpers note notes reminder reminders event calendar i from into all set turn off "
          "what's whats it's don't hey hello yes no thanks something nothing again always "
          # added with the other languages: everyday commands that had no English word in the list
          "take go back down up mute unmute undo redo screenshot lock screen select copy paste "
          "reply summarise summarize resume louder quieter window folder file button not as",
    "fr": "le les des une et est sont je tu il nous vous ils elle pas avec pour sur dans mon mes ton ta tes ouvre ouvrir "
          "ouvrez cherche chercher recherche recherchez écris écrire écrivez tape tapez taper montre montre-moi montrez "
          "affiche ferme fermer fermez envoie envoyer envoyez supprime supprimer efface joue jouer lance lancer mets fais "
          "faire crée créer créez rappelle rappelle-moi souviens-toi retiens note nouveau nouvelle quel quelle quels "
          "comment pourquoi où quand bonjour salut merci oui s'il plaît stp aujourd'hui demain hier chaque tous toutes "
          "clique cliquez suivant suivante précédent météo cette ces au aux moi mail courriel rendez-vous agenda appelée "
          "appelé intitulée nommée l'heure c'est qu'est-ce oublie en musique fenêtre écran message mets monte baisse",
    "it": "il lo gli della dello delle degli del nella nel sul sulla per con che è sono non apri aprire cerca cercare "
          "scrivi scrivere digita mostra mostrami chiudi chiudere invia inviare manda elimina cancella gioca suona metti "
          "fai crea creare ricorda ricordami ricordati dimentica nota nuovo nuova quale come perché dove quando ciao "
          "grazie sì oggi domani ieri ogni tutti tutte clicca prossimo prossima successivo meteo questo questa quello "
          "mio mia tuo tua uno una di a mail musica finestra schermo messaggio alza abbassa promemoria appuntamento "
          "chiamata chiamato intitolata dimmi per favore ho hai abbiamo aperto aperta salvato salvata fatto fatta "
          "creato creata pronto pronta chiuso chiusa inviato inviata eliminato trovato trovata ecco",
    "es": "el los las del al son está estoy yo usted nosotros para con por sobre abre abrir busca buscar escribe "
          "escribir teclea muestra muéstrame enséñame cierra cerrar envía enviar manda borra elimina juega reproduce pon "
          "haz hacer crea crear recuerda recuérdame olvida nota nuevo nueva cuál cómo qué dónde cuándo hola gracias sí "
          "hoy mañana ayer cada todos todas clic siguiente tiempo este esta ese mi una de y a recordatorio cita llamada "
          "llamado titulada favor dime en música ventana pantalla mensaje sube baja",
    "pt": "o os as do da dos das no na é são está estou eu você nós para com por sobre abre abra abrir procura procure "
          "procurar pesquisa pesquise escreve escreva digita digite mostra mostre fecha feche envia envie manda apaga "
          "apague exclua toca toque joga põe faz faça cria crie lembra lembre-me lembre esquece nota novo nova qual como "
          "porquê onde quando olá obrigado obrigada sim hoje amanhã ontem cada todos todas clica clique próximo próxima "
          "seguinte tempo este esta esse meu minha uma de e a música musica janela ecrã tela mensagem aumenta diminui "
          "lembrete compromisso chamada chamado intitulada favor",
    "nl": "de het een is zijn ik jij je u wij niet en of maar met voor op uit alsjeblieft alstublieft dank bedankt zoek "
          "zoeken schrijf typ toon laat sluit stuur verwijder speel maak nieuw nieuwe welke hoe waar waarom wanneer "
          "hallo ja nee vandaag morgen gisteren elke alle klik volgende weer dit dat mijn jouw onthoud vergeet notitie "
          "herinnering afspraak genaamd naar van",
    "pl": "jest są nie i lub ale z ze dla na w do od proszę dziękuję otwórz otworz szukaj wyszukaj znajdź napisz wpisz "
          "pokaż zamknij wyślij usuń zagraj zrób utwórz stwórz zapamiętaj zapomnij nowy nowa nowe który która jak gdzie "
          "dlaczego kiedy cześć tak dzisiaj jutro wczoraj każdy wszystkie kliknij następny następna pogoda ten ta mój "
          "moja notatkę notatka przypomnienie",
    "tr": "ve veya ama ile için bir bu şu ben sen biz siz değil evet hayır lütfen teşekkürler aç ara bul yaz göster "
          "kapat gönder sil oynat yap oluştur hatırla unut yeni hangi nasıl nerede neden zaman merhaba bugün yarın dün "
          "her tüm tıkla sonraki hava benim senin",
    "sv": "och eller men med för på av till jag han hon vi ni inte är det den ett öppna sök hitta skriv visa stäng "
          "skicka radera spela gör skapa kom ihåg glöm ny nytt nya vilken hur varför när hej tack nej idag imorgon igår "
          "varje alla klicka nästa vädret min mitt mina anteckning påminnelse",
    "da": "og eller men med for på af til jeg han hun vi ikke er det den et åbn søg skriv vis luk send slet spil "
          "lav opret husk glem ny nyt nye hvilken hvordan hvor hvorfor hvornår hej tak nej hver alle klik næste vejret "
          "min mit mine",
    "no": "og eller men med for på av til jeg han hun vi ikke er det den et åpne søk finn skriv vis lukk send slett "
          "spill lag opprett husk glem ny nytt nye hvilken hvordan hvor hvorfor når hei takk nei hver alle klikk neste "
          "været min mitt mine",
    "fi": "ja tai mutta kanssa minä sinä hän me te ei on ovat avaa hae etsi kirjoita näytä sulje lähetä poista soita "
          "tee luo muista unohda uusi uusia mikä miten missä miksi milloin hei kiitos kyllä tänään huomenna eilen joka "
          "kaikki klikkaa seuraava sää minun sinun",
    "cs": "je jsou já ty on ona my vy ne nebo ale pro prosím děkuji otevři hledej najdi napiš zobraz ukaž zavři pošli "
          "smaž přehraj udělej vytvoř zapamatuj zapomeň nový nová nové který jak kde proč kdy ahoj ano dnes zítra "
          "včera každý všechny klikni další počasí můj moje",
    "ro": "și sau dar cu pentru în din eu el ea noi voi nu este sunt deschide caută găsește scrie arată închide "
          "trimite șterge joacă fă creează amintește uită nou nouă care cum unde ce când salut mulțumesc da azi mâine "
          "ieri fiecare toate apasă următor următoarea vremea meu mea",
    "hu": "és vagy de val vel én te ő mi ti nem van vannak nyisd meg keress keresd írd írj mutasd zárd küldd töröld "
          "játszd csináld hozd létre jegyezd új melyik hogyan hol miért mikor szia köszönöm igen ma holnap tegnap "
          "minden kattints következő időjárás az egy",
    "id": "dan atau tetapi dengan untuk di ke dari saya aku kamu dia kami kita tidak bukan adalah buka cari tulis "
          "ketik tunjukkan tampilkan tutup kirim hapus putar mainkan buat ingat lupakan baru yang mana bagaimana dimana "
          "mengapa kapan halo terima kasih ya hari ini besok kemarin setiap semua klik berikutnya cuaca itu",
    "vi": "mở tìm viết gõ hiển thị đóng gửi xóa chơi làm tạo nhớ quên mới cái nào thế ở đâu tại sao khi xin chào cảm "
          "ơn vâng có không hôm nay ngày và hoặc nhưng với cho tôi bạn",
    "ca": "obre cerca escriu tanca envia esborra crea recorda nou nova quin com per què on quan hola gràcies avui demà "
          "ahir cada tots següent els amb una",
}
WORDS: dict[str, tuple[str, ...]] = {}
for _code, _text in _WORDS.items():
    for _w in _text.split():
        WORDS[_w] = WORDS.get(_w, ()) + ((_code,) if _code not in WORDS.get(_w, ()) else ())

# Letters that point at a language. Each distinct letter present adds 1 to every language listed for it.
LETTERS = {
    "ß": ("de", "de"),  # listed twice: worth 2, only German uses it
    "ä": ("de", "sv", "fi"), "ö": ("de", "sv", "fi", "tr", "hu"), "ü": ("de", "tr", "hu"),
    "ñ": ("es",), "¿": ("es", "es"), "¡": ("es", "es"),
    "ã": ("pt", "pt"), "õ": ("pt", "pt"), "ç": ("fr", "pt", "ca", "tr"),
    "œ": ("fr", "fr"), "ê": ("fr", "pt"), "â": ("fr", "pt", "ro"), "î": ("fr", "ro"), "û": ("fr",), "ë": ("fr", "nl"),
    "è": ("fr", "it", "ca"), "ù": ("fr", "it"), "ò": ("it", "ca"), "ì": ("it",),
    "ł": ("pl", "pl"), "ą": ("pl", "pl"), "ę": ("pl", "pl"), "ś": ("pl",), "ź": ("pl",), "ż": ("pl",), "ń": ("pl",),
    "ğ": ("tr", "tr"), "ş": ("tr", "ro"), "ı": ("tr", "tr"), "ș": ("ro", "ro"), "ț": ("ro", "ro"), "ă": ("ro", "vi"),
    "ř": ("cs", "cs"), "ě": ("cs", "cs"), "ů": ("cs", "cs"),
    "ő": ("hu", "hu"), "ű": ("hu", "hu"),
    "å": ("sv", "da", "no"), "ø": ("da", "no"), "æ": ("da", "no"),
    "ơ": ("vi", "vi", "vi"), "ư": ("vi", "vi", "vi"), "đ": ("vi", "vi", "vi"), "ạ": ("vi", "vi"), "ả": ("vi", "vi"),
    "ấ": ("vi", "vi"), "ầ": ("vi", "vi"), "ệ": ("vi", "vi"), "ọ": ("vi", "vi"), "ố": ("vi", "vi"), "ộ": ("vi", "vi"),
}

# Non-Latin scripts: (first, last code point, language). Checked in order; the first script with letters wins
# when it has more letters than the Latin alphabet in the text.
SCRIPTS = (
    (0x3040, 0x30FF, "ja"),   # Hiragana, Katakana: Japanese even when Kanji are mixed in
    (0xAC00, 0xD7AF, "ko"), (0x1100, 0x11FF, "ko"),
    (0x4E00, 0x9FFF, "zh"), (0x3400, 0x4DBF, "zh"),
    (0x0400, 0x04FF, "ru"),   # Cyrillic; Ukrainian letters are checked separately
    (0x0370, 0x03FF, "el"), (0x0590, 0x05FF, "he"), (0x0600, 0x06FF, "ar"),
    (0x0900, 0x097F, "hi"), (0x0980, 0x09FF, "bn"), (0x0A00, 0x0A7F, "pa"), (0x0A80, 0x0AFF, "gu"),
    (0x0B80, 0x0BFF, "ta"), (0x0C00, 0x0C7F, "te"), (0x0C80, 0x0CFF, "kn"), (0x0D00, 0x0D7F, "ml"),
    (0x0E00, 0x0E7F, "th"), (0x10A0, 0x10FF, "ka"), (0x0530, 0x058F, "hy"), (0x1780, 0x17FF, "km"),
)
UKRAINIAN = frozenset("іїєґІЇЄҐ")
PERSIAN = frozenset("پچژگکی")
URDU = frozenset("ٹڈڑںےھ")

# Listening locale when only a language is known and macOS gives no region for it.
DEFAULT_REGION = {"en": "US", "de": "DE", "fr": "FR", "it": "IT", "es": "ES", "pt": "PT", "nl": "NL", "sv": "SE",
                  "da": "DK", "no": "NO", "fi": "FI", "pl": "PL", "cs": "CZ", "sk": "SK", "hu": "HU", "ro": "RO",
                  "hr": "HR", "el": "GR", "tr": "TR", "ru": "RU", "uk": "UA", "ar": "SA", "he": "IL", "hi": "IN",
                  "th": "TH", "vi": "VN", "id": "ID", "ms": "MY", "ja": "JP", "ko": "KR", "zh": "CN", "ca": "ES",
                  "yue": "CN", "wuu": "CN"}
