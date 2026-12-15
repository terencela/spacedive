"""Text made for the ear: what a reply sounds like, and where it can be cut into sentences.

`clean(text, lang)`: markdown, code blocks and inline code, links ("a link"), emoji, long numbers and IDs are
removed or replaced, and common units after a number are spelled out (English and German).

`sentences(text)` cuts the cleaned text into short pieces for sentence-streamed speech: the first piece is
kept short so the first sound comes quickly; later short pieces are merged so the voice does not stutter.
`SentenceStream` does the same for text that is still arriving (a reply that is still being written).
"""
from __future__ import annotations

import re

MAX_CHARS = 3000
CHUNK = 200

_LINK_WORD = {"en": "a link", "de": "ein Link", "fr": "un lien", "it": "un link", "es": "un enlace", "pt": "um link",
              "nl": "een link"}

_FENCE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_FENCE_OPEN = re.compile(r"```[\s\S]*$")  # unfinished block (streaming)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:[^()]|\([^)]*\))*\)")
_URL = re.compile(r"\b(?:https?://|ftp://|www\.)[^\s<>()\[\]]+[^\s<>()\[\].,;:!?\"')]", re.I)
_BARE_DOMAIN = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|ai|app|dev|ch|de|fr|it|co|uk)/\S*", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
# Emoji and pictographs (Python's re has no \p{Extended_Pictographic}): symbol blocks, flags, keycaps, joiners.
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF☀-➿⬀-⯿⌀-⏿←-⇿"
    "︎️‍⃣\U000E0020-\U000E007F]"
)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_QUOTE = re.compile(r"^\s*>\s?", re.M)
_BULLET = re.compile(r"^\s*[-*•+]\s+", re.M)
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+", re.M)
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.M)
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$", re.M)
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])|(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])")
_STRIKE = re.compile(r"~~(.+?)~~")
_INLINE_CODE = re.compile(r"`([^`\n]*)`")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")
# Long numbers and IDs: 7+ digits in a row (order numbers, phone digits run together), UUIDs, hashes, and
# long tokens that mix letters and digits (a1b2c3d4e5, INV-2026-000123-X). Amounts with separators stay (1,234,567).
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_LONG_DIGITS = re.compile(r"(?<![\d.,'’])\d{7,}(?![\d.,'’]\d)")
_MIXED_ID = re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9_-]{9,}\b")
_HEX = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b", re.I)

# number + unit → words. (singular, plural) per language; matched case-sensitively after a number.
_UNITS_EN = {
    "km/h": ("kilometre per hour", "kilometres per hour"), "mph": ("mile per hour", "miles per hour"),
    "km": ("kilometre", "kilometres"), "cm": ("centimetre", "centimetres"), "mm": ("millimetre", "millimetres"),
    "m": ("metre", "metres"), "mi": ("mile", "miles"), "ft": ("foot", "feet"), "kg": ("kilogram", "kilograms"),
    "g": ("gram", "grams"), "mg": ("milligram", "milligrams"), "lb": ("pound", "pounds"), "lbs": ("pound", "pounds"),
    "l": ("litre", "litres"), "ml": ("millilitre", "millilitres"), "h": ("hour", "hours"), "hrs": ("hour", "hours"),
    "min": ("minute", "minutes"), "s": ("second", "seconds"), "sec": ("second", "seconds"),
    "ms": ("millisecond", "milliseconds"), "°C": ("degree Celsius", "degrees Celsius"),
    "°F": ("degree Fahrenheit", "degrees Fahrenheit"), "°": ("degree", "degrees"), "%": ("percent", "percent"),
    "KB": ("kilobyte", "kilobytes"), "MB": ("megabyte", "megabytes"), "GB": ("gigabyte", "gigabytes"),
    "TB": ("terabyte", "terabytes"), "GHz": ("gigahertz", "gigahertz"), "MHz": ("megahertz", "megahertz"),
    "kWh": ("kilowatt hour", "kilowatt hours"), "kW": ("kilowatt", "kilowatts"), "W": ("watt", "watts"),
    "CHF": ("Swiss franc", "Swiss francs"), "EUR": ("euro", "euros"), "USD": ("dollar", "dollars"),
}
_UNITS_DE = {
    "km/h": ("Kilometer pro Stunde", "Kilometer pro Stunde"), "km": ("Kilometer", "Kilometer"),
    "cm": ("Zentimeter", "Zentimeter"), "mm": ("Millimeter", "Millimeter"), "m": ("Meter", "Meter"),
    "kg": ("Kilogramm", "Kilogramm"), "g": ("Gramm", "Gramm"), "mg": ("Milligramm", "Milligramm"),
    "l": ("Liter", "Liter"), "ml": ("Milliliter", "Milliliter"), "h": ("Stunde", "Stunden"), "Std": ("Stunde", "Stunden"),
    "min": ("Minute", "Minuten"), "Min": ("Minute", "Minuten"), "s": ("Sekunde", "Sekunden"), "Sek": ("Sekunde", "Sekunden"),
    "ms": ("Millisekunde", "Millisekunden"), "°C": ("Grad Celsius", "Grad Celsius"), "°": ("Grad", "Grad"),
    "%": ("Prozent", "Prozent"), "KB": ("Kilobyte", "Kilobyte"), "MB": ("Megabyte", "Megabyte"),
    "GB": ("Gigabyte", "Gigabyte"), "TB": ("Terabyte", "Terabyte"), "GHz": ("Gigahertz", "Gigahertz"),
    "kWh": ("Kilowattstunde", "Kilowattstunden"), "kW": ("Kilowatt", "Kilowatt"), "W": ("Watt", "Watt"),
    "CHF": ("Franken", "Franken"), "Fr.": ("Franken", "Franken"), "EUR": ("Euro", "Euro"), "USD": ("Dollar", "Dollar"),
}
_UNITS = {"en": _UNITS_EN, "de": _UNITS_DE}
_PREFIX_MONEY = {"en": {"$": ("dollar", "dollars"), "€": ("euro", "euros"), "£": ("pound", "pounds")},
                 "de": {"$": ("Dollar", "Dollar"), "€": ("Euro", "Euro"), "£": ("Pfund", "Pfund")}}
_NUM = r"(\d+(?:[.,']\d+)*)"


def _unit_re(units: dict) -> re.Pattern:
    alts = "|".join(re.escape(u) for u in sorted(units, key=len, reverse=True))
    # number, optional space, unit, then not a letter (so "5 min" matches but "5 minutes" and "5 mi" in "5 mice" do not)
    return re.compile(_NUM + r"\s?(" + alts + r")(?![A-Za-zÄÖÜäöüß])")


_UNIT_RES = {lang: _unit_re(u) for lang, u in _UNITS.items()}


def _is_one(num: str) -> bool:
    return num.strip() in ("1", "1.0", "1,0")


def expand_units(text: str, lang: str = "en") -> str:
    units = _UNITS.get(lang)
    if not units:
        return text
    out = _UNIT_RES[lang].sub(lambda m: f"{m.group(1)} {units[m.group(2)][0 if _is_one(m.group(1)) else 1]}", text)
    money = _PREFIX_MONEY.get(lang, {})
    if money:
        out = re.sub(r"([$€£])\s?" + _NUM, lambda m: f"{m.group(2)} {money[m.group(1)][0 if _is_one(m.group(2)) else 1]}", out)
    return out


def clean(text: str, lang: str = "en") -> str:
    """What should be heard for `text`. Empty when nothing is worth saying (only a link, only code)."""
    if not text:
        return ""
    lang = (lang or "en")[:2].lower()
    link = _LINK_WORD.get(lang, _LINK_WORD["en"])
    s = text.replace("\r", "")
    s = re.sub(r"\[FOLLOWUPS:[\s\S]*?\]|\[FOLLOWUPS:[\s\S]*$", " ", s, flags=re.I)
    s = _FENCE.sub(" ", s)
    s = _FENCE_OPEN.sub(" ", s)
    s = _HTML.sub(" ", s)
    s = _IMAGE.sub(" ", s)
    s = _MD_LINK.sub(lambda m: m.group(1) if not _URL.fullmatch(m.group(1).strip()) else link, s)
    s = _URL.sub(link, s)
    s = _BARE_DOMAIN.sub(link, s)
    s = _EMAIL.sub(lambda m: m.group(0).replace("@", " at ").replace(".", " dot "), s)
    s = _EMOJI.sub(" ", s)
    s = _TABLE_SEP.sub(" ", s)
    s = _RULE.sub(" ", s)
    s = _HEADING.sub("", s)
    s = _QUOTE.sub("", s)
    s = _BULLET.sub("", s)
    s = _NUMBERED.sub("", s)
    s = _BOLD.sub(lambda m: m.group(1) or m.group(2) or "", s)
    s = _STRIKE.sub(r"\1", s)
    s = _ITALIC.sub(lambda m: m.group(1) or m.group(2) or "", s)
    # Inline code: a short word or name is read ("press `Enter`"); a command or path is left out.
    s = _INLINE_CODE.sub(lambda m: m.group(1) if re.fullmatch(r"[\w .+-]{1,24}", m.group(1)) else " ", s)
    s = _UUID.sub(" ", s)
    s = _HEX.sub(" ", s)
    s = _MIXED_ID.sub(" ", s)
    s = _LONG_DIGITS.sub(" ", s)
    s = re.sub(r"\s*[—–]\s*", ", ", s)  # em/en dash: a pause
    s = s.replace("|", " ").replace("*", " ").replace("#", " ").replace("`", " ")
    s = expand_units(s, lang)
    s = re.sub(r"&", " and " if lang == "en" else " und " if lang == "de" else " & ", s)
    # Tidy: list lines become sentences, no space before punctuation, no empty brackets or doubled commas.
    lines = [ln.strip() for ln in s.split("\n")]
    s = " ".join(ln if not ln or ln[-1] in ".!?:;,…" else ln + "." for ln in lines if ln)
    s = re.sub(r"\(\s*\)|\[\s*\]", " ", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\s+([,.;:!?…])", r"\1", s)
    s = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", s)
    s = re.sub(r"[,;:]\s*([.!?])", r"\1", s)
    s = re.sub(r"^[\s,.;:]+", "", s)
    s = re.sub(r"([.!?])(?:\s*\.)+", r"\1", s)
    s = s.strip()
    if not re.search(r"\w", s):
        return ""
    return s[:MAX_CHARS]


# ------------------------------------------------------------------ sentences

# Abbreviations that end with a dot but do not end a sentence.
_ABBREV = {"e.g.", "i.e.", "etc.", "vs.", "mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "no.", "approx.", "z.b.", "z. b.",
           "d.h.", "bzw.", "usw.", "ca.", "nr.", "inkl.", "evtl.", "ggf.", "u.a.", "fr.", "mme.", "m.", "sig.", "sr.", "sra."}
_SENT_END = re.compile(r"[.!?…。！？]+[\"”’')\]]*(?=\s|$)")


def _split(text: str) -> tuple[list[str], str]:
    """(complete sentences, the unfinished rest)."""
    out, start = [], 0
    for m in _SENT_END.finditer(text):
        end = m.end()
        piece = text[start:end].strip()
        last_word = piece.rsplit(None, 1)[-1].lower() if piece else ""
        if last_word in _ABBREV or re.fullmatch(r"\w\.", last_word) or re.search(r"\d\.$", piece) and end < len(text) and text[end:end + 2].strip()[:1].isdigit():
            continue
        if piece:
            out.append(piece)
        start = end
    return out, text[start:].lstrip()


def _cut_long(s: str, max_chars: int) -> list[str]:
    pieces, rest = [], s
    while len(rest) > max_chars:
        cut = max(rest.rfind(", ", 0, max_chars), rest.rfind("; ", 0, max_chars))
        if cut < max_chars * 0.4:
            cut = rest.rfind(" ", 0, max_chars)
        if cut < max_chars * 0.4:
            cut = max_chars
        pieces.append(rest[: cut + 1].strip())
        rest = rest[cut + 1:].strip()
    if rest:
        pieces.append(rest)
    return pieces


def sentences(text: str, max_chars: int = CHUNK) -> list[str]:
    """Cleaned text → speakable pieces. The first piece stays alone (fast first sound); short later ones merge."""
    done, rest = _split(text)
    if rest.strip():
        done.append(rest.strip())
    pieces = [p for s in done for p in _cut_long(s, max_chars)]
    chunks: list[str] = []
    for p in pieces:
        if len(chunks) >= 2 and len(chunks[-1]) + len(p) + 1 <= max_chars and len(chunks[-1]) < 60:
            chunks[-1] = f"{chunks[-1]} {p}"
        else:
            chunks.append(p)
    return chunks


class SentenceStream:
    """Feed text as it arrives; get finished sentences back, already cleaned for speech.

        st = SentenceStream("en")
        for delta in reply_tokens:
            for s in st.feed(delta): speak(s)
        for s in st.close(): speak(s)
    """

    def __init__(self, lang: str = "en", max_chars: int = CHUNK) -> None:
        self.lang, self.max_chars = lang, max_chars
        self.buf = ""

    def feed(self, delta: str) -> list[str]:
        self.buf += delta or ""
        if self.buf.count("```") % 2:  # inside a code block: wait until it closes
            return []
        self.buf = _FENCE.sub(" ", self.buf)
        done, rest = _split(self.buf)
        if not done and len(rest) > self.max_chars * 1.5:  # very long sentence: cut at a comma
            parts = _cut_long(rest, self.max_chars)
            done, rest = parts[:-1], parts[-1]
        self.buf = rest
        return [c for s in done for c in _cut_long(clean(s, self.lang), self.max_chars) if c]

    def close(self) -> list[str]:
        rest, self.buf = self.buf, ""
        text = clean(rest, self.lang)
        return _cut_long(text, self.max_chars) if text else []
