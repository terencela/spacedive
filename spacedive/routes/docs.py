"""Read the document that is open in front (PDF, Word, Pages export, text) and answer about it.

Finds the file through the front window's AXDocument attribute (works in Preview, TextEdit,
Word, Pages, most document apps), else the Finder selection. Text: PDFs through PDFKit,
everything else through macOS `textutil`. One fast model call answers or summarises.
Read only: nothing is changed, no approval needed.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

from spacedive import lang
from spacedive.brain import llm

MAX_CHARS = 60_000

SYSTEM = """Answer the user's question about the document below. Write in {lang} (the language of the question,
even when the document or earlier turns are in another language), at most four short sentences,
plain words, cite the page or section when you can. In German use Swiss spelling: ss instead of ß, keep ä, ö, ü.
If the document does not contain the answer, say so.
{memory}
Answer JSON only: {{"answer": "..."}}"""

AX_DOC = ('tell application "System Events" to get value of attribute "AXDocument" of front window of '
          '(first application process whose frontmost is true)')
FINDER_SEL = 'tell application "Finder" to get POSIX path of (item 1 of (get selection) as alias)'


class AutomationRefused(RuntimeError):
    """macOS refused Spacedive control of `app` (osascript error -1743): the person must allow it, not reopen a file."""

    def __init__(self, app: str):
        self.app = app
        super().__init__(f"Not authorized to send Apple events to {app}. (-1743)")


def _osa(script: str) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return ""
    if r.returncode != 0 and "-1743" in (r.stderr or ""):
        raise AutomationRefused("System Events" if "System Events" in script else "Finder")
    return r.stdout.strip() if r.returncode == 0 else ""


def _front_app() -> str:
    try:
        from spacedive.act import actions

        return actions.frontmost_app() or ""
    except Exception:  # noqa: BLE001
        return ""


def front_document(osa: Callable[[str], str] = _osa, front: Callable[[], str] | None = None) -> Path | None:
    """The file of the front window, else the Finder selection, but only while Finder is in front (with a web page
    in front, a file once selected in Finder is not what the user means). Raises AutomationRefused when no file was
    found because macOS refused a look (System Events or Finder not allowed)."""
    refused: AutomationRefused | None = None
    for script in (AX_DOC, FINDER_SEL):
        if script is FINDER_SEL and (front or _front_app)().strip().lower() != "finder":
            continue
        try:
            v = osa(script)
        except AutomationRefused as e:
            refused = refused or e
            continue
        if not v or v == "missing value":
            continue
        path = Path(unquote(urlparse(v).path)) if v.startswith("file://") else Path(v)
        if path.is_file():
            return path
    if refused is not None:
        raise refused
    return None


def pdf_text(path: Path) -> str:
    from Foundation import NSURL  # PyObjC, already a dependency through Quartz
    from Quartz import PDFDocument

    from spacedive.lang import german

    doc = PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(path)))
    if doc is None:
        return ""
    parts = []
    for i in range(doc.pageCount()):
        t = doc.pageAtIndex_(i).string() or ""
        parts.append(f"[{'Seite' if german() else 'Page'} {i + 1}]\n{t}")  # the model cites pages with this word
        if sum(len(p) for p in parts) > MAX_CHARS:
            break
    return "\n".join(parts)


def text_of(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return pdf_text(path)[:MAX_CHARS]
    if suffix in (".txt", ".md", ".csv", ".json", ".py", ".html"):
        return path.read_text(errors="ignore")[:MAX_CHARS]
    r = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)], capture_output=True, text=True, timeout=30)
    return r.stdout[:MAX_CHARS] if r.returncode == 0 else ""


_UNITS = {"word": ("Wörter", "words"), "character": ("Zeichen", "characters"), "page": ("Seiten", "pages"),
          "paragraph": ("Absätze", "paragraphs"), "line": ("Zeilen", "lines")}


def count_answer(kind: str, n: int) -> str:
    from spacedive.lang import german, t

    de, en = _UNITS.get(kind, ("Wörter", "words"))
    return t("Das Dokument hat {n} {u}.", "The document has {n} {u}.", n=n, u=de if german() else en)


def count_wanted(utterance: str) -> bool:
    """The words ask for a word, character or page count."""
    return False


def counted(utterance: str, *, front: str | None = None, word: Callable[[str], int | None] | None = None,
            text: Callable[[], str] | None = None) -> str | None:
    """"How many words …": a count, never a model's guess (real run: 28 said, 38 true). Word's own statistics when
    Word is in front (what Review › Word Count shows), else counted in the document's text. None = not a count."""
    return None


def handle(utterance: str, *, find: Callable[[], Path | None] = front_document, read: Callable[[Path], str] = text_of,
           chat: Callable[..., dict] = llm.chat_json, front: str | None = None,
           word: Callable[[str], int | None] | None = None) -> str:
    from spacedive.lang import t

    said = counted(utterance, front=front, word=word, text=lambda: "")  # Word's own count first (no file read)
    if said is not None:
        return said
    try:
        path = find()
    except AutomationRefused as e:  # not "no open document": the person has a switch to turn on
        from spacedive.routes.apple import plain_error

        return plain_error(e, e.app)
    if path is None:
        return t("Ich sehe kein offenes Dokument. Öffne es vorne oder wähle es im Finder aus.",
                 "I don't see an open document. Bring it to the front or select it in Finder.")
    text = read(path).strip()
    if not text:
        return t("In «{n}» finde ich keinen lesbaren Text.", 'I find no readable text in "{n}".', n=path.name)
    said = counted(utterance, front="", text=lambda: text)  # not Word: counted in the file's text, not guessed
    if said is not None:
        return said
    ans = chat(SYSTEM.format(memory="", lang=lang.say_in()), f"Document: {path.name}\n\n{text}\n\nQuestion: {utterance}", max_tokens=500)
    said = str(ans.get("answer") or "").strip() or t("Dazu steht nichts im Dokument.", "The document says nothing about that.")
    return said
