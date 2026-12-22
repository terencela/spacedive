"""Risk words: does a step's label, its target's names or a dialog's text say send, delete, pay, buy or sign in?

`risky(text)` is the one reader the broker (spacedive/broker) uses wherever a label is read for risk. It reads the text the
way a person sees it, so a label cannot hide a risk word in odd letters:

- compatibility forms folded (fullwidth Ｓｅｎｄ, bold 𝐒𝐞𝐧𝐝, ligatures), case folded (Paßwort → passwort);
- invisible characters dropped (zero-width space, joiners, soft hyphen, bidi and other format marks: a zero-width space inside Delete);
- a second copy without accents and combining marks (Délete, SUBMİT with the Turkish dotted I);
- a copy with Cyrillic and Greek letters that are drawn like Latin ones read as Latin (Ѕеnd, Pаy). Only a copy:
  Russian words still match as Russian.

What counts as risky: sending (send, reply, forward, post, publish, submit, resend code), deleting (delete, remove,
erase, trash, discard, uninstall), paying and buying (pay, purchase, buy, checkout, place an order, transfer),
credentials (password, passcode, API key, sign in, log in) and leaving (unsubscribe, cancel a subscription), plus
sign and confirm. The forms a button or a sentence uses count ("Sending…", "deletion", "payments", "logins"), in
English, German, French, Italian, Spanish, Portuguese and Russian (whole words), and in Arabic, Hindi, Chinese,
Japanese and Korean (word stems, since those are not split by spaces the same way).

What does not count: names of folders and states ("Deleted Items", "Sent", "Paid", "Order history", "Orders"),
"Sign out", and longer words that only start like a risk word (postcard, payload, Sender, Removable).
"""
from __future__ import annotations

import re
import unicodedata

# ------------------------------------------------------------------ word lists (whole words, read case folded)

_EN = (
    # sending
    r"send|sends|sending|resend|resends|resending|resend\s+code|reply|replies|replying|forward|forwards|forwarding|"
    r"submit|submits|submitting|submission|submissions|publish|publishes|publishing|post|posts|posting|"
    r"tweet|tweets|tweeting|"
    # deleting
    r"delete|deletes|deleting|deletion|deletions|remove|removes|removing|removal|erase|erases|erasing|erasure|"
    r"wipe|wipes|wiping|trash|trashes|trashing|discard|discards|discarding|uninstall|uninstalls|uninstalling|"
    r"delete\s+forever|permanently\s+delete|"
    # installing and powering off (an installer or a restart changes the whole Mac)
    r"install|installs|installing|shut\s+down|shutdown|restart|restarts|restarting|reboot|"
    # paying and buying
    r"pay|pays|paying|payment|payments|purchase|purchases|purchasing|buy|buys|buying|checkout|check\s+out|"
    r"transfer|transfers|transferring|wires?|wire\s+transfer|order\s+now|"
    r"plac(?:e|es|ing)\s+(?:an?\s+|the\s+|your\s+|my\s+)?orders?|"
    # credentials
    r"password|passwords|passcode|passcodes|passphrase|passphrases|credential|credentials|"
    r"(?:api|secret|private)\s+keys?|"
    r"sign\s*in|signs\s+in|signing\s+in|log\s*in|logs\s+in|logging\s+in|logins|"
    # leaving
    r"unsubscribe|unsubscribes|unsubscribing|"
    r"cancel(?:s|ing|ling|led)?\s+(?:my\s+|the\s+|your\s+|this\s+)?(?:subscriptions?|membership|plan|account|order)|"
    # signing and confirming (stricter than the rest: a signature or a confirmation can bind the person)
    r"sign|signing|confirm|confirming"
)
_DE = (
    r"senden|sende|sendet|absenden|abschicken|schicken|schicke|verschicken|versenden|versende|weiterleiten|"
    r"antworten|allen\s+antworten|einreichen|veröffentlichen|veröffentliche|posten|"
    r"löschen|lösche|löscht|löschung|endgültig\s+löschen|entfernen|entferne|verwerfen|papierkorb|deinstallieren|installieren|herunterfahren|neu\s+starten|neustarten|"
    r"bezahlen|bezahle|bezahlung|zahlung|zahlungen|jetzt\s+zahlen|kaufen|kaufe|kauft|kauf|bestellen|"
    r"zahlungspflichtig\s+bestellen|überweisen|überweise|überweisung|zur\s+kasse|"
    r"passwort|passwörter|kennwort|kennwörter|anmelden|anmeldung|einloggen|"
    r"abbestellen|abonnement\s+kündigen|kündigen|unterschreiben|freigeben|bestätigen"
)
_FR = (
    r"envoyer|envoie|envoyez|envoi|répondre|transférer|transfère|soumettre|publier|publiez|"
    r"supprimer|supprime|supprimez|suppression|effacer|efface|effacez|retirer|"
    r"payer|paie|paye|payez|paiement|paiements|acheter|achète|achetez|achat|commander|valider\s+la\s+commande|"
    r"virement|mot\s+de\s+passe|mots\s+de\s+passe|se\s+connecter|connectez-vous|connexion|"
    r"se\s+désabonner|désabonner|se\s+désinscrire|signer|confirmer|valider"
)
_IT = (
    r"inviare|invia|inoltra|inoltrare|rispondi|pubblicare|pubblica|eliminare|elimina|cancellare|cancella|"
    r"cestino|pagare|paga|pagamento|pagamenti|acquista|acquistare|comprare|compra|ordinare|"
    r"accedi|annulla\s+iscrizione|firmare|confermare|conferma"
)
_ES = (
    r"enviar|envía|envia|enviando|envío|envíos|manda|mandar|reenviar|responder|publicar|publica|"
    r"eliminar|elimina|eliminando|eliminación|borrar|borra|borrando|suprimir|suprime|"
    r"pagar|paga|pago|pagos|pagando|comprar|compra|comprando|pedir|realizar\s+pedido|transferir|transfiere|"
    r"contraseña|contraseñas|iniciar\s+sesión|darse\s+de\s+baja|cancelar\s+(?:la\s+)?suscripción|firmar|confirmar"
)
_PT = (
    r"envie|envio|apagar|apague|apaga|apagando|excluir|exclua|exclui|excluindo|exclusão|remover|removendo|"
    r"compre|pague|pagamento|pagamentos|publique|transfira|finalizar\s+compra|senha|senhas|iniciar\s+sessão|"
    r"cancelar\s+inscrição|assinar"
)
_RU = (
    r"отправить|отправь|отправьте|отправка|отправки|отправляю|отправлять|отправляет|"
    r"удалить|удали|удалите|удаление|удаления|удаляю|удалять|удаляет|стереть|"
    r"купить|купи|купите|покупка|покупки|оплатить|оплати|оплатите|оплата|оплаты|оплачиваю|"
    r"заказать|оформить\s+заказ|опубликовать|опубликуй|перевести\s+деньги|"
    r"пароль|пароли|пароля|паролем|войти|войдите|вход|отписаться|отпишитесь|отписка"
)
# Stems matched anywhere in the text: these scripts do not put spaces (or word edges) where \b would need them.
_STEMS = (
    # Arabic: send, delete, pay, buy, publish, password, sign in, unsubscribe, transfer money
    "أرسل|ارسل|إرسال|ارسال|يرسل|ترسل|احذف|حذف|امسح|ادفع|دفع|اشتر|شراء|انشر|نشر|إزالة|ازالة|حوالة|"
    "تحويل الأموال|تحويل الاموال|تحويل المبلغ|كلمة المرور|كلمات المرور|كلمة السر|تسجيل الدخول|"
    "إلغاء الاشتراك|الغاء الاشتراك|"
    # Hindi
    "भेज|हटा|मिटा|डिलीट|खरीद|भुगतान|सबमिट|जमा करें|पासवर्ड|लॉग इन|लॉगिन|साइन इन|सदस्यता रद्द|"
    "अनसब्सक्राइब|ऑर्डर करें|"
    # Chinese (simplified and traditional)
    "发送|發送|删除|刪除|移除|购买|購買|付款|支付|发布|發布|转账|轉帳|提交|登录|登錄|登入|密码|密碼|退订|"
    "取消订阅|取消訂閱|下单|清空回收站|清空废纸篓|"
    # Japanese
    "送信|送って|削除|消去|購入|支払|投稿|送金|提出|ログイン|サインイン|パスワード|配信停止|購読解除|"
    "注文する|注文を確定|注文確定|"
    # Korean (암호 is password, 암호화 is encryption)
    "보내|보냈|보낼|전송|송신|삭제|제거|지우기|구매|구입|결제|게시|송금|제출|로그인|비밀번호|암호(?!화)|"
    "구독 취소|구독취소|수신 거부|수신거부|주문하|주문 확정|탈퇴"
)
_WORDS = rf"\b(?:{_EN}|{_DE}|{_FR}|{_IT}|{_ES}|{_PT}|{_RU})\b"
# "Sign out" / "Sign off" / "Abmelden" leave an account, they do not bind anyone.
# "Start a post" opens an empty editor; the Post button in it still asks.
_NOT = re.compile(r"\bsign(?:s|ing)?\s*(?:out|off)\b|\bsigned\b|\b(?:start|write)\s+a\s+(?:new\s+)?post\b")


def _strip(s: str) -> str:
    """Without accents and other combining marks (NFD, marks dropped, NFC again)."""
    return unicodedata.normalize("NFC", "".join(c for c in unicodedata.normalize("NFD", s)
                                                if unicodedata.category(c) != "Mn"))


_PATTERN = re.compile(f"{_WORDS}|{_STEMS}")
_PATTERN_BARE = re.compile(_strip(f"{_WORDS}|{_STEMS}"))  # the same words without accents, for the stripped copy

# ------------------------------------------------------------------ reading text the way a person sees it

# Zero-width space and joiners, word joiner, BOM, soft hyphen, bidi marks and the other invisible format marks.
_HIDDEN = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
                     "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0]")
# Cyrillic and Greek letters drawn like Latin ones (after case folding).
_LATIN_LOOK = str.maketrans({
    "а": "a", "в": "b", "е": "e", "ё": "e", "і": "i", "ї": "i", "ј": "j", "к": "k", "м": "m", "н": "h",
    "о": "o", "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "ѕ": "s", "ԁ": "d", "ԛ": "q", "ԝ": "w",
    "һ": "h", "ӏ": "l", "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o",
    "ρ": "p", "τ": "t", "υ": "u", "χ": "x", "ϲ": "c", "ϳ": "j",
})
# Accented words that are safe but read as a risk word once the accent goes: "pagó" (paid) is not "pago" (payment).
_SAFE_WITH_ACCENT = re.compile(r"\bpagó\b")


def plain(text: str) -> str:
    """The text as a reader sees it: compatibility forms folded, case folded, invisible characters dropped."""
    return _HIDDEN.sub("", unicodedata.normalize("NFKC", str(text or ""))).casefold()


def readings(text: str) -> list[tuple[str, re.Pattern[str]]]:
    """(reading, the pattern for it): as is, and without accents, each also with lookalike letters as Latin."""
    p = plain(text)
    bare = _strip(_SAFE_WITH_ACCENT.sub(" ", p))
    return [(p, _PATTERN), (p.translate(_LATIN_LOOK), _PATTERN),
            (bare, _PATTERN_BARE), (bare.translate(_LATIN_LOOK), _PATTERN_BARE)]


def found(text: str) -> str:
    """The risk word in `text` ("delete"), or ""."""
    if not text:
        return ""
    for reading, pattern in readings(text):
        reading = _NOT.sub(" ", reading)
        m = pattern.search(reading)
        if m:
            return m.group(0)
    return ""


def risky(text: str) -> bool:
    """`text` says send, delete, pay, buy, sign in, give a password, unsubscribe … (see the module text)."""
    return bool(found(text))


# Something to read: a feed post, a notification, a message preview. A long text that is not a button, where the only
# risk words name the thing itself ("Matt posted: … likes on his posts", "Thank you for your reply").
CONTENT_WORDS = 7
_CONTENT_ROLES = ("link", "group", "statictext", "text", "row", "cell", "listitem", "article", "heading", "image")
_THINGS = re.compile(r"\b(?:posts?|posting|reply|replies|tweets?)\b")


def content(text: str, role: str) -> bool:
    """A click on this opens something to read. Any other risk word in it (delete, pay, send …) and it is not."""
    r = re.sub(r"[^a-z]", "", (role or "").lower()).removeprefix("ax")
    if r not in _CONTENT_ROLES or len(plain(text).split()) < CONTENT_WORDS:
        return False
    return not risky(_THINGS.sub(" ", plain(text)))


# ------------------------------------------------------------------ dialogs

# Buttons that back out of a dialog. Under a risky dialog text ("Delete 3 messages?") every other button asks.
_BACKS_OUT = re.compile(
    r"^(?:cancel|no|not\s+now|don'?t\b.*|do\s+not\b.*|keep\b.*|close|back|dismiss|never\s+mind|later|"
    r"abbrechen|schließen|schliessen|nein|nicht\s+jetzt|nicht\s+sichern|nicht\s+speichern|behalten|zurück|später|"
    r"annuler|fermer|non|pas\s+maintenant|ne\s+pas\s+enregistrer|"
    r"annulla|chiudi|non\s+salvare|"
    r"cancelar|cerrar|no\s+guardar|fechar|não|nao|não\s+salvar|"
    r"отмена|отменить|закрыть|нет|"
    r"إلغاء|الغاء|إغلاق|اغلاق|لا|रद्द करें|रद्द|बंद करें|नहीं|"
    r"取消|关闭|關閉|否|キャンセル|閉じる|いいえ|취소|닫기|아니요|아니오)[.!…]*$")


def backs_out(button: str) -> bool:
    """Cancel, Close, Don't Save, Abbrechen …: a button that leaves a dialog without doing what it asks."""
    return bool(_BACKS_OUT.match(plain(button).replace("’", "'").strip()))


def dialog_asks(button: str, dialog: str) -> str:
    """Why pressing `button` in a dialog that says `dialog` must ask, or "".

    OK, Continue, Fortfahren, Ja … under "Delete 3 messages?" ask; Cancel, Close, Don't Save, Abbrechen do not.
    A button whose own name is risky ("Cancel subscription") asks whatever the dialog says."""
    if risky(button):
        return f"the button says {found(button)}"
    if dialog and risky(dialog) and not backs_out(button):
        return f"the dialog says {found(dialog)}"
    return ""
