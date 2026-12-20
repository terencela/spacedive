"""Return in a chat, compose or comment box asks first in any app, not only the known chat and mail apps
(spacedive/broker send_box): ChatGPT or WhatsApp in a browser, a desktop chat we don't list, a reply field on a site.
A search field, the address bar and a document's text still take Return without a question."""
from __future__ import annotations

import pytest

from spacedive.broker import AutoApprover, Broker, pressed, send_box
from spacedive.see.desktop import KEYS


def asks(kind, label, **kw) -> bool:
    ap = AutoApprover(False)
    kw.setdefault("goal", "")
    Broker(ap, None, policy="risky").check(kind, label, **kw)
    return bool(ap.asked)


ENTER = dict(keys=("enter", None))


@pytest.mark.parametrize("app,focus,where", [
    ("Safari", {"role": "textarea", "label": "Message ChatGPT", "web": True}, "ChatGPT"),
    ("Google Chrome", {"role": "textarea", "label": "", "web": True}, "WhatsApp"),
    ("Arc", {"role": "textarea", "label": "Ask anything", "web": True}, "Claude"),
    ("Safari", {"role": "textfield", "label": "Type a message", "web": True}, ""),
    ("Safari", {"role": "textfield", "label": "Add a comment…", "web": True}, "Pull request #12 · GitHub"),
    ("Firefox", {"role": "textfield", "label": "Schreib eine Nachricht", "web": True}, ""),
    ("ChatGPT", {"role": "textarea", "label": ""}, ""),
    ("Beeper", {"role": "AXTextArea", "label": "Write a message"}, ""),
    ("Safari", {"role": "group", "subrole": "contenteditable", "label": "", "web": True}, "Gmail"),
    ("Safari", {"role": "textfield", "label": "", "web": True}, "WhatsApp"),
    ("Cursor", {"role": "textarea", "label": "Ask the agent"}, ""),  # an editor's chat box
])
def test_return_in_a_send_like_box_asks(app, focus, where):
    assert asks("key", KEYS["enter"], app=app, focus=focus, where=where, **ENTER)


@pytest.mark.parametrize("app,focus,where", [
    ("Safari", {"role": "textfield", "label": "Search", "web": True}, "ChatGPT"),
    ("Safari", {"role": "textfield", "subrole": "SearchField", "label": "Search messages", "web": True}, "Slack"),
    ("Google Chrome", {"role": "textfield", "label": "Address and search bar", "chrome": True}, "ChatGPT"),
    ("Notes", {"role": "textarea", "label": "Note body"}, ""),
    ("TextEdit", {"role": "textarea", "label": ""}, ""),
    ("Safari", {"role": "textarea", "label": "", "web": True}, "Q3 plan - Google Docs"),
    ("Safari", {"role": "textfield", "label": "City", "web": True}, "Weather"),
    ("Safari", {"role": "textfield", "label": "Postal code", "web": True}, "Checkout"),
    ("Finder", {"role": "textfield", "label": "Name"}, ""),
])
def test_return_in_a_search_address_or_document_field_runs(app, focus, where):
    assert not asks("key", KEYS["enter"], app=app, focus=focus, where=where, **ENTER)


def test_unknown_focus_on_a_web_chat_asks_but_a_plain_page_runs():
    assert asks("key", "Return", app="Safari", where="ChatGPT")
    assert asks("key", "Return", app="Google Chrome", where="(3) WhatsApp")
    assert not asks("key", "Return", app="Safari", where="Wikipedia")
    assert not asks("key", "Return", app="Safari", where="Budget - Google Sheets")


def test_space_in_a_chat_box_types_a_space():
    assert not asks("key", "Space", app="Safari", focus={"role": "textarea", "label": "Message", "web": True},
                    where="ChatGPT", keys=("space", None))


def test_a_console_in_an_editor_asks():
    assert asks("key", "Return", app="Visual Studio Code", focus={"role": "textarea", "label": "Terminal 1, zsh"})


def test_more_spellings_of_return_are_return():
    for name in ("ret", "kpenter", "numpad_enter", "keypad_enter", "carriage_return", "newline"):
        assert pressed(name, (name, None)) == (set(), "return"), name


def test_send_box_reason_names_the_box():
    assert "Message ChatGPT" in send_box({"role": "textarea", "label": "Message ChatGPT"}, "Safari")
    assert send_box({"role": "button", "label": "Message"}, "Safari") == ""


def test_live_type_and_submit_in_a_web_chat_asks():
    from spacedive.live import tools

    label, must = tools.key_gate("enter", "Safari", {"role": "AXTextArea", "label": "Message ChatGPT"})
    assert must and "(send)" in label


def test_live_type_with_submit_in_a_browser_chat_asks_and_sends_nothing_on_no():
    from spacedive import broker
    from spacedive.live.tools import ToolBox

    class Hands:
        def __init__(self) -> None:
            self.calls: list[tuple] = []

        def front_app(self) -> str:
            return "Safari"

        def focused(self) -> dict:
            return {"role": "AXTextArea", "label": "Message ChatGPT"}

        def elements(self) -> list:
            return []

        def type_text(self, text: str) -> None:
            self.calls.append(("type", text))

        def key(self, combo: str) -> None:
            self.calls.append(("key", combo))

    ap = broker.AutoApprover(False)
    broker.use(broker.Broker(ap, None, policy="risky"))
    h = Hands()
    assert ToolBox(h).run("type_text", {"text": "hello", "submit": True}).get("declined")
    assert h.calls == [] and ap.asked
