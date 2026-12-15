"""Spoken words for instant keys, in English, German, French, Italian and Spanish.

Every phrase is written the way `normalize()` leaves it: lower case, no accents
("giù" -> "giu", "rückgängig" -> "ruckgangig"), single spaces.
"""
from __future__ import annotations

# key name -> phrases that mean it
KEY_WORDS: dict[str, tuple[str, ...]] = {
    "up": (
        "up", "arrow up", "up arrow", "go up",
        "hoch", "oben", "nach oben", "rauf", "pfeil hoch", "pfeil nach oben",
        "haut", "en haut", "vers le haut", "fleche haut", "fleche du haut",
        "su", "in alto", "sopra", "freccia su",
        "arriba", "hacia arriba", "flecha arriba",
    ),
    "down": (
        "down", "arrow down", "down arrow", "go down",
        "runter", "unten", "nach unten", "herunter", "pfeil runter", "pfeil nach unten",
        "bas", "en bas", "vers le bas", "fleche bas", "fleche du bas",
        "giu", "in basso", "sotto", "freccia giu",
        "abajo", "hacia abajo", "flecha abajo",
    ),
    "left": (
        "left", "arrow left", "left arrow", "go left",
        "links", "nach links", "pfeil links", "pfeil nach links",
        "gauche", "a gauche", "vers la gauche", "fleche gauche", "fleche de gauche",
        "sinistra", "a sinistra", "freccia sinistra",
        "izquierda", "a la izquierda", "hacia la izquierda", "flecha izquierda",
    ),
    "right": (
        "right", "arrow right", "right arrow", "go right",
        "rechts", "nach rechts", "pfeil rechts", "pfeil nach rechts",
        "droite", "a droite", "vers la droite", "fleche droite", "fleche de droite",
        "destra", "a destra", "freccia destra",
        "derecha", "a la derecha", "hacia la derecha", "flecha derecha",
    ),
    "space": (
        "space", "spacebar", "space bar", "jump",
        "springen", "spring", "spring mal", "leertaste",
        "espace", "barre d espace", "saute", "sauter", "saut",
        "spazio", "barra spaziatrice", "salta", "saltare",
        "espacio", "barra espaciadora", "saltar", "salto",
    ),
    "enter": (
        "enter", "return",
        "eingabe", "eingabetaste", "bestatigen",
        "entree", "valider", "valide",
        "invio", "conferma",
        "intro", "aceptar",
    ),
    "escape": (
        "escape", "esc", "escape key",
        "escape taste",
        "echap", "echappe", "echappement",
        "esci",
    ),
    "undo": (
        "undo",
        "ruckgangig", "rueckgaengig", "ruckgangig machen", "mach ruckgangig",
        "annuler", "annule",
        "annulla",
        "deshacer", "deshaz",
    ),
    "tab": (
        "tab", "tab key",
        "tabulator", "tabulatortaste",
        "tabulation",
        "tabulazione",
        "tabulador",
    ),
    "page_down": (
        "page down", "pagedown",
        "bild runter", "bild ab", "bild nach unten", "seite runter", "seite nach unten",
        "page suivante", "page bas", "page vers le bas",
        "pagina giu",
        "pagina abajo", "avanzar pagina",
    ),
    "page_up": (
        "page up", "pageup",
        "bild hoch", "bild auf", "bild nach oben", "seite hoch", "seite nach oben",
        "page precedente", "page haut", "page vers le haut",
        "pagina su",
        "pagina arriba", "retroceder pagina",
    ),
    "backspace": ("backspace", "back space", "rucktaste", "retour arriere"),
}

# Words a speech recogniser often writes instead of a short command. Game mode only.
GAME_ALIASES: dict[str, str] = {
    "write": "right", "rite": "right", "wright": "right", "riot": "right",
    "lift": "left",
    "recht": "rechts", "link": "links", "lings": "links",
    "hoc": "hoch", "rufe": "runter",
    "ou": "haut",  # French "haut" sounds like "ou" / "au"
    "abazo": "abajo", "abaho": "abajo",
    # "ok" / "okay" alone is mostly a reply, not a key. With the talk key (and in hands-free follow-ups)
    # it must not press return in a chat app, so it means enter only in game mode.
    "ok": "enter", "okay": "enter",
}

NUMBERS: dict[str, float] = {
    # en
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "half": 0.5,
    # de
    "eins": 1, "zwei": 2, "drei": 3, "vier": 4, "funf": 5, "fuenf": 5, "sechs": 6, "sieben": 7, "acht": 8,
    "neun": 9, "zehn": 10, "halbe": 0.5,
    # fr
    "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
    "demi": 0.5, "demie": 0.5,
    # it
    "uno": 1, "due": 2, "tre": 3, "quattro": 4, "cinque": 5, "sei": 6, "sette": 7, "otto": 8, "nove": 9, "dieci": 10,
    "mezzo": 0.5,
    # es
    "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    "medio": 0.5,
}

# One word that already means "n times".
NUMBER_TIMES: dict[str, int] = {
    "once": 1, "twice": 2, "thrice": 3,
    "einmal": 1, "zweimal": 2, "dreimal": 3, "viermal": 4, "funfmal": 5, "fuenfmal": 5, "sechsmal": 6,
    "siebenmal": 7, "achtmal": 8, "neunmal": 9, "zehnmal": 10,
}

TIMES_WORDS = ("times", "time", "x", "mal", "fois", "volte", "volta", "veces", "vez")

HOLD_WORDS = (
    "hold", "hold down", "keep", "keep holding",
    "halte", "halt", "halten", "gedruckt halten", "festhalten", "drucken und halten",
    "maintiens", "maintenir", "maintiens appuye", "reste appuye sur",
    "tieni", "tenere", "tieni premuto", "mantieni",
    "manten", "mantener", "manten pulsado", "mantener pulsado",
)

RELEASE_WORDS = ("release", "let go", "let go of", "loslassen", "lass los", "lache", "relache", "rilascia", "lascia", "suelta", "soltar")

SECOND_WORDS = (
    "second", "seconds", "sec", "secs", "s",
    "sekunde", "sekunden",
    "seconde", "secondes",
    "secondo", "secondi",
    "segundo", "segundos",
)

# Words that carry no meaning in a short command ("press the left arrow please").
FILLERS = (
    "spacedive", "hey spacedive", "ok spacedive",
    "press", "push", "hit", "tap", "key", "the", "a", "an", "please", "and", "then", "for", "now", "again",
    "bitte", "gedruckt", "druck", "drucke", "drucken", "taste", "die", "den", "und", "dann", "fur", "jetzt", "nochmal", "eine", "einen",
    "appuie", "appuie sur", "appuyer", "appuyer sur", "touche", "appuye", "la", "le", "et", "puis", "pendant", "s il te plait",
    "s il vous plait", "encore",
    "premi", "premere", "premuto", "tasto", "il", "e", "poi", "per", "per favore", "ancora", "di",
    "pulsa", "presiona", "pulsado", "tecla", "el", "y", "luego", "durante", "por favor", "otra vez",
)

# Game mode switch. Matched on normalized text; see game.toggle().
GAME_NAMES = r"(?:game ?mode|gaming mode|spiel ?modus|spiele ?modus|mode (?:de )?jeu|modalita (?:di )?gioco|modo (?:de )?juego)"
ON_WORDS = (
    r"(?:on|an|ein|start|starten|starte|enable|einschalten|aktivieren|active|activer|activez|attiva|attivare|"
    r"activa|activar|activado|lance|turn on|switch on)"
)
OFF_WORDS = (
    r"(?:off|aus|stop|end|exit|quit|leave|disable|turn off|switch off|beenden|beende|ausschalten|deaktivieren|"
    r"desactive|desactiver|desactivez|arrete|arreter|quitte|quitter|sors du|disattiva|disattivare|esci dalla|esci da|"
    r"desactiva|desactivar|desactivado|apaga|apagar|apagado|sal del|salir del)"
)
