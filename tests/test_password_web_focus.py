"""Password fields on web pages: a browser may name the whole page (AXWebArea) as the focused element. The mask then
asks the page for its own focused element (frame by frame), and that element or a parent counts when it is a password
field: by subrole AXSecureTextField, by the page's input type, or by how the browser describes it. Fails closed.
Fake Accessibility only: no screen is read."""
from __future__ import annotations

import pytest

from spacedive.see import mask

FIELD = {"x": 100.0, "y": 200.0, "w": 180.0, "h": 24.0}


class El:
    def __init__(self, role, subrole=None, *, desc=None, dom=None, kids=1, focused=None, parent=None, frame=FIELD,
                 fail=False):
        self.role, self.subrole, self.desc, self.dom = role, subrole, desc, dom
        self.kids, self.focused, self.parent, self.frame_, self.fail = kids, focused, parent, frame, fail


class FakeAX:
    def kind(self, el):
        if el.fail:
            raise mask.ReadFailed("role")
        return {"role": el.role, "subrole": el.subrole, "description": el.desc, "dom_type": el.dom}

    def frame(self, el):
        return el.frame_

    def child_count(self, el):
        if el.fail:
            raise mask.ReadFailed("AXChildren")
        return el.kids

    def get(self, el, name):
        if el.fail:
            raise mask.ReadFailed(name)
        return {"AXFocusedUIElement": el.focused, "AXParent": el.parent}.get(name)

    def same(self, a, b):
        return a is b


def check(el, secure_input=False):
    return mask.focused_field(el, FakeAX(), secure_input=lambda: secure_input)


def page(focused, **kw):
    return El("AXWebArea", focused=focused, **kw)


def test_a_native_password_field_as_before():
    assert check(El("AXTextField", "AXSecureTextField")) == (True, FIELD)
    assert check(El("AXSecureTextField")) == (True, FIELD)
    assert check(El("AXTextField")) == (False, None)


@pytest.mark.parametrize("field", [
    El("AXTextField", "AXSecureTextField"),            # Safari, Chrome
    El("AXTextField", dom="password"),                  # the page's input type
    El("AXTextField", desc="secure text field"),        # how the browser names it
    El("AXTextField", desc="Sicheres Textfeld"),
])
def test_the_page_focus_is_asked_when_the_web_area_is_focused(field):
    assert check(page(field)) == (True, FIELD)


def test_a_normal_field_on_the_page_is_not_masked():
    assert check(page(El("AXTextField", desc="text field"))) == (False, None)


def test_the_focus_inside_a_password_field_counts_as_the_field():
    field = El("AXTextField", "AXSecureTextField")
    text_run = El("AXStaticText", parent=El("AXGroup", parent=field), frame=None)
    assert check(page(text_run)) == (True, FIELD)


def test_parents_are_not_followed_past_the_page():
    area = page(None)
    text_run = El("AXStaticText", parent=area)
    area.focused = text_run
    assert check(area) == (False, None)


def test_a_frame_inside_the_page_is_asked_in_turn():
    inner = page(El("AXTextField", "AXSecureTextField"))
    assert check(page(inner)) == (True, FIELD)


def test_frames_nested_too_deep_hold():
    deep = page(El("AXTextField", "AXSecureTextField"))
    for _ in range(mask.WEB_DEPTH):
        deep = page(deep)
    assert check(deep) == (True, None)


def test_a_page_with_the_focus_on_itself():
    area = page(None)
    assert check(area) == (False, None)
    area.focused = area
    assert check(area) == (False, None)


def test_a_failed_read_holds():
    assert check(page(El("AXTextField", fail=True))) == (True, None)
    assert check(El("AXWebArea", fail=True)) == (True, None)


def test_a_hidden_page_holds_only_under_secure_input():
    hidden = page(None, kids=0)
    assert check(hidden, secure_input=False) == (False, None)
    assert check(hidden, secure_input=True) == (True, None)


def test_a_password_field_without_a_frame_holds_the_picture(monkeypatch):
    monkeypatch.setattr(mask, "_trusted", lambda: True)
    monkeypatch.setattr(mask, "_scanned", lambda pid: [])
    monkeypatch.setattr(mask, "_focused", lambda pid: check(page(El("AXTextField", "AXSecureTextField", frame=None))))
    assert mask.secure_rects(42) is None
    monkeypatch.setattr(mask, "_focused", lambda pid: check(page(El("AXTextField", dom="password"))))
    assert mask.secure_rects(42) == [FIELD]


def test_is_password():
    assert mask.is_password({"role": "AXTextField", "dom_type": "PASSWORD "})
    assert not mask.is_password({"role": "AXTextField", "dom_type": "text", "description": "search text field"})
