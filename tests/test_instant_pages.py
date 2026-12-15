"""Scroll by pages with no model: "scroll down a page", "page down", "half a page", "another page" (spacedive/fast/instant.py)."""
from __future__ import annotations

import pytest

from spacedive.fast import instant
from spacedive.fast.instant import FakeHands, Runner, match, page_pixels


@pytest.mark.parametrize("said,pages", [
    ("scroll down a page", 1.0), ("scroll up one page", -1.0), ("scroll down 2 pages", 2.0),
    ("go down two pages", 2.0), ("scroll down half a page", 0.5), ("scroll up half a page", -0.5),
    ("move down one screen", 1.0), ("scroll a page down", 1.0), ("page down", 1.0), ("page up", -1.0),
    ("Scroll down a full page, please.", 1.0),
    ("eine Seite runter", 1.0), ("zwei Seiten nach oben scrollen", -2.0), ("halbe Seite runter", 0.5),
    ("Seite hoch", -1.0), ("scroll down by 3 pages", 3.0),
])
def test_page_phrases(said, pages):
    inst = match(said, apps=lambda: [])
    assert inst is not None and inst.kind == "scroll" and inst.pages == pages and inst.lines == 0


@pytest.mark.parametrize("said", [
    "scroll down 11 pages", "scroll down zero pages", "next page", "nächste Seite", "page down and reply",
    "scroll down a page in Safari and then click Send",
])
def test_not_page_scrolls(said):
    inst = match(said, apps=lambda: [])
    assert inst is None or inst.pages == 0


def test_old_scrolls_unchanged():
    inst = match("scroll down 5", apps=lambda: [])
    assert inst.kind == "scroll" and inst.lines == 15 and inst.pages == 0


def test_another_page_repeats_the_last_scroll_or_goes_a_page_down():
    t = [100.0]
    r = Runner(hands=FakeHands(), clock=lambda: t[0], gate=lambda *a: True, show=lambda *a: None, apps=lambda: [])
    assert r.handle("scroll up half a page") == "Scroll up half a page"
    assert r.hands.done[-1] == ("scroll_px", -425)  # 85 % of the 1000 pt fake window, halved
    t[0] += 5
    assert r.handle("another page") == "Scroll up half a page"  # the same scroll again
    t[0] += 60
    assert r.handle("one more page") == "Scroll down 1 page"  # too long ago: a page down
    assert r.hands.done[-1] == ("scroll_px", 850)
    t[0] += 1
    assert r.handle("a little more") == "Scroll down half a page"  # half of the last page scroll


def test_line_scroll_then_another_page_repeats_lines():
    t = [0.0]
    r = Runner(hands=FakeHands(), clock=lambda: t[0], gate=lambda *a: True, show=lambda *a: None, apps=lambda: [])
    r.handle("scroll down 2")
    t[0] += 1
    r.handle("another page")
    assert r.hands.done == [("scroll", 6), ("scroll", 6)]


def test_page_pixels():
    assert page_pixels(1, 1000) == 850
    assert page_pixels(-2, 600) == -1020
    assert page_pixels(0.5, 10) == 51  # tiny window: at least 120 pt counts
    assert page_pixels(1, 0) == 102


def test_dry_run_and_gate():
    seen = []
    r = Runner(hands=FakeHands(), gate=lambda kind, label, app: seen.append((kind, label)) or False,
               show=lambda *a: None, apps=lambda: [])
    assert r.handle("page down") == "Not approved: Scroll down 1 page" and seen == [("scroll", "Scroll down 1 page")]
    assert r.hands.done == []
    assert r.handle("page down", dry=True) == "[dry] Scroll down 1 page"
    assert r.hands.done == []


def test_describe():
    assert instant.Instant("scroll", pages=-3.0).describe() == "Scroll up 3 pages"
