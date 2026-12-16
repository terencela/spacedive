"""Risk words: the forms a button or a sentence uses, many languages, and letters disguised to slip past
(spacedive/broker/words.py). Folder and state names do not ask."""
from __future__ import annotations

import pytest

from spacedive.broker import RISKY, AutoApprover, Broker
from spacedive.broker.words import backs_out, dialog_asks, risky

ASK = [
    # English forms
    "Reply", "Reply All", "replying", "Forward", "forwarding the email", "Uninstall", "uninstalling", "Tweet",
    "tweeting", "Post", "submission", "deletion", "removal", "removing the report", "erasure", "Password",
    "passwords", "passcodes", "Passphrase", "Purchases", "buying", "buys", "Log in", "Login", "logins",
    "logging in", "Sign in", "Sign In with Google", "signing in", "Resend code", "resending", "API key",
    "Secret key", "Private keys", "Place order", "Place the orders", "placing an order", "Order now",
    "Cancel subscription", "cancelling my subscription", "cancels the membership", "Discard", "Discard draft",
    "Move to Trash", "Empty Trash", "trashing", "Deleting…", "Send messages", "Pay invoices", "Remove members",
    "Change passwords", "Checkout", "Unsubscribe", "unsubscribing", "wires", "transferring money",
    # German
    "Anmelden", "Einloggen", "Kennwort", "Passwörter", "Abschicken", "Absenden", "Verwerfen", "Entwurf verwerfen",
    "In den Papierkorb legen", "Papierkorb entleeren", "Weiterleiten", "Antworten", "Allen antworten", "versenden",
    "Löschung", "Bezahlung", "Zur Kasse", "Zahlungspflichtig bestellen", "Überweisung", "Abonnement kündigen",
    # French
    "Se connecter", "Mot de passe", "mots de passe", "Transférer", "Supprimer", "suppression", "Répondre",
    "envoyez", "paiements", "achetez",
    # Italian, Spanish, Portuguese
    "Invia", "Inoltra", "Rispondi", "Accedi", "Annulla iscrizione", "Sposta nel cestino", "Paga", "Acquista",
    "Pago", "Pagar ahora", "pagando", "Iniciar sesión", "contraseñas", "eliminación", "Eliminación", "borrando",
    "enviando el correo", "exclusão", "pagamentos", "senhas",
    # Russian, Arabic, Hindi, Chinese, Japanese, Korean
    "Удалить", "Отправить", "Войти", "удаляю", "отправьте", "оплаты", "пароли",
    "حذف", "إرسال", "دفع", "شراء", "تسجيل الدخول", "يحذف الملف", "ترسل", "الدفع", "كلمات المرور", "تحويل الأموال",
    "हटाएं", "भेजें", "भुगतान करें", "सबमिट करें", "भेजना", "हटाया",
    "删除", "发送", "提交", "登录", "已删除", "正在发送", "清空回收站",
    "削除", "送信", "ログイン", "送信済み", "削除しました", "注文する",
    "삭제", "보내기", "제출", "로그인", "보냈습니다", "삭제하기", "주문하기", "암호 입력",
]
CALM = [
    "Deleted Items", "Order", "Orders", "Your Orders", "Recent orders", "Order history", "Sign out", "Sign Out",
    "postcard", "Postpone", "Postal code", "payload", "deleterious", "spending", "Sender", "Formatting", "wired",
    "Design inbox", "Catalog index", "Erasmus", "Buyer", "Removable", "Repayment", "Transference", "Paid",
    "Posted", "Pagó", "PAGÓ", "Ya se pagó", "Abmelden", "Cancel", "Search", "Options", "Open Settings", "Next",
    "注文履歴", "تحويل الملف", "清空搜索", "암호화", "주문 내역", "مسح البحث",
]
DISGUISED = ["Ｓｅｎｄ", "𝐒𝐞𝐧𝐝", "Ѕеnd", "Dеlеtе", "Pаy", "De\u200blete", "Se\u00adnd", "Paßwort", "SUBMİT", "SİGN IN",
             "Délete", "Del\u200dete", "Sub\u2060mit"]


@pytest.mark.parametrize("label", ASK)
def test_risk_words_in_their_forms_and_languages_ask(label):
    assert risky(label), label


@pytest.mark.parametrize("label", CALM)
def test_folders_states_and_lookalike_words_stay_calm(label):
    assert not risky(label), label


@pytest.mark.parametrize("label", DISGUISED)
def test_disguised_letters_are_read_as_a_person_reads_them(label):
    assert risky(label), label


def test_old_name_reads_the_same_way():
    assert RISKY.search("Ѕеnd") and not RISKY.search("Deleted Items")


@pytest.mark.parametrize("label", ["Ｓｅｎｄ", "Resend code", "Anmelden", "Удалить"])
def test_a_click_on_a_risk_word_asks_under_the_risky_policy(label):
    ap = AutoApprover(False)
    assert Broker(ap, None, policy="risky").check("click", label, app="Mail") is False and ap.asked


@pytest.mark.parametrize("label", ["Deleted Items", "Order history", "Sign out"])
def test_a_click_on_a_folder_runs_under_the_risky_policy(label):
    ap = AutoApprover(False)
    assert Broker(ap, None, policy="risky").check("click", label, app="Mail") is True and not ap.asked


@pytest.mark.parametrize("button", ["OK", "Continue", "Fortfahren", "Ja", "Delete"])
def test_dialog_buttons_under_a_risky_text_ask(button):
    assert dialog_asks(button, "Delete 3 messages? This cannot be undone.")


@pytest.mark.parametrize("button", ["Cancel", "Close", "Don't Save", "Don’t Save", "Abbrechen", "Annuler", "取消"])
def test_dialog_back_out_buttons_do_not_ask(button):
    assert backs_out(button) and not dialog_asks(button, "Delete 3 messages?")


def test_dialog_rules():
    assert dialog_asks("Cancel subscription", "Are you sure?")  # the button's own name
    assert not dialog_asks("OK", "Saved to Downloads.")
