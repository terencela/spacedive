"""Our borderless panels (menu-bar panel, companion, marks, notch bar) stay put and on screen:
- SwiftUI never sizes their windows and never reads the safe area (PanelHosting.swift); on macOS 26 a resize from
  SwiftUI mid-layout over the menu bar or the notch makes AppKit throw.
- The menu-bar panel is sized by one owner (`place()`), on whole pixels, capped to the screen with a scrolling middle,
  and does not re-render with the companion's 120 Hz motion.
- The companion and the notch bar follow display changes; the pill stays inside the screen.
Swift checks compile apps/mac/buddy/Geometry.swift alone with a small driver (no window, no screen)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUDDY = ROOT / "apps/mac/buddy"


def src(name: str) -> str:
    return (BUDDY / name).read_text()


def _func(text: str, name: str) -> str:
    """The body of `func name(` up to the next `    func ` / `    private func ` at the same indent."""
    i = text.index(f"func {name}(")
    j = re.search(r"\n    (?:private |@objc |)func |\n}\n", text[i + 10:])
    return text[i: i + 10 + (j.start() if j else len(text))]


# ---------------------------------------------------------------- source checks
def test_no_bare_hosting_view_in_borderless_panels():
    titled = {"PanelHosting.swift", "Logbook.swift", "Onboarding.swift", "Settings.swift"}
    for f in BUDDY.glob("*.swift"):
        if f.name in titled:
            continue
        text = f.read_text()
        if f.name == "Marks.swift":  # the jobs window is a titled window: keep its standard hosting
            text = text.split("// MARK: - Jobs window")[0]
        if f.name == "Panel.swift":  # the offscreen measurer is never in a window
            text = text.replace("let m = NSHostingView(rootView: AnyView(PanelRoot(store: store)))", "")
        assert "NSHostingView(" not in text, f.name


def test_panel_hosting_never_sizes_the_window_or_reads_the_safe_area():
    h = src("PanelHosting.swift")
    assert "sizingOptions = []" in h and "safeAreaRegions = []" in h and ".ignoresSafeArea()" in h
    assert "#available(macOS 13.3, *)" in h  # built without -target: older systems still run


def test_menu_bar_panel_has_one_size_owner():
    p = src("Panel.swift")
    make = _func(p, "make")
    assert "PanelHosting.make(" in make
    assert "CompanionModel.shared.objectWillChange" not in make  # the 120 Hz motion kept resetting the wait
    assert p.count("setFrame(") == 1 and "setFrame(" in _func(p, "place")
    place = _func(p, "place")
    assert "pixelAligned(panelFrame(" in place and "p.frame == target" in place
    assert "0.4" in place  # shrinks after a short wait, grows at once


def test_panel_does_not_rerender_with_the_companion_motion():
    p = src("Panel.swift")
    assert "@ObservedObject var companion: CompanionModel" not in p
    assert "final class AskWatch" in p and "$confirm.removeDuplicates()" in p
    assert "ScrollView(.vertical) { middle }" in p  # a long task scrolls; ask line and footer stay


def test_companion_and_bar_follow_display_changes():
    o = src("OverlayWindow.swift")
    assert "didChangeScreenParametersNotification" in o and "screensChanged(frames" in o
    b = src("Bubble.swift")
    assert "didChangeScreenParametersNotification" in b and "pixelAligned(" in b
    assert "pillPlacement(" in o  # the pill rule lives in Geometry.swift, checked below


# ---------------------------------------------------------------- Swift geometry
DRIVER = r"""
import CoreGraphics
import Foundation
func r(_ x: CGRect) -> [Double] { [Double(x.minX), Double(x.minY), Double(x.width), Double(x.height)] }
func p(_ x: CGPoint) -> [Double] { [Double(x.x), Double(x.y)] }
var out: [String: Any] = [:]
let odd = CGRect(x: 756.25, y: 911.5, width: 138.5, height: 131.3)
out["px1"] = r(pixelAligned(odd, scale: 1))
out["px2"] = r(pixelAligned(odd, scale: 2))
out["pxbad"] = r(pixelAligned(CGRect(x: CGFloat.nan, y: 3, width: CGFloat.infinity, height: -2), scale: .nan))
let a = [CGRect(x: 0, y: 0, width: 1512, height: 982), CGRect(x: 1512, y: 0, width: 1920, height: 1080)]
out["same"] = screensChanged(a, a)
out["removed"] = screensChanged(a, [a[0]])
out["reordered"] = screensChanged(a, [a[1], a[0]])
let vis = CGRect(x: 0, y: 0, width: 1512, height: 800)
out["tall"] = r(panelFrame(CGRect(x: 600, y: 780 - 2000, width: 372, height: 2000), visible: vis))
out["fits"] = r(panelFrame(CGRect(x: 600, y: 300, width: 372, height: 480), visible: vis))
out["offright"] = r(panelFrame(CGRect(x: 1400, y: 300, width: 372, height: 480), visible: vis))
let screen = CGSize(width: 1512, height: 982), pill = CGSize(width: 180, height: 26)
var pills: [[Double]] = []
for c in [CGPoint(x: 0, y: 0), CGPoint(x: 1512, y: 0), CGPoint(x: 0, y: 982), CGPoint(x: 1512, y: 982), CGPoint(x: 700, y: 975)] {
    pills.append(p(pillPlacement(below: c, pill: pill, screen: screen, avoid: nil, gap: 14)))
}
out["pills"] = pills
let ctl = CGRect(x: 640, y: 940, width: 120, height: 40)  // a control at the bottom edge, the arrow on it
out["avoid"] = p(pillPlacement(below: CGPoint(x: 700, y: 960), pill: pill, screen: screen, avoid: ctl, gap: 14))
print(String(data: try! JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
"""


@pytest.fixture(scope="module")
def geo(tmp_path_factory):
    if shutil.which("swiftc") is None:
        pytest.skip("needs swiftc")
    d = tmp_path_factory.mktemp("geo")
    (d / "main.swift").write_text(DRIVER)
    exe = d / "geo"
    r = subprocess.run(["swiftc", "-o", str(exe), str(BUDDY / "Geometry.swift"), str(d / "main.swift")],
                       capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(subprocess.run([str(exe)], capture_output=True, text=True, timeout=30).stdout)


def test_frames_sit_on_whole_pixels(geo):
    for scale, key in ((1, "px1"), (2, "px2")):
        x, y, w, h = geo[key]
        for v in (x, y, w, h):
            assert abs(v * scale - round(v * scale)) < 1e-9
        assert w >= 138.5 and h >= 131.3  # never smaller: text is not clipped
    x, y, w, h = geo["pxbad"]
    assert all(v == v and abs(v) < 1e9 for v in (x, y, w, h)) and w >= 1 and h >= 1


def test_display_change_detection(geo):
    assert geo["same"] is False and geo["removed"] is True and geo["reordered"] is True


def test_panel_never_runs_off_the_screen(geo):
    x, y, w, h = geo["tall"]
    assert h == 800 - 48 and y >= 0 and y + h == 780  # capped, same top edge, fully inside
    assert geo["fits"] == [600, 300, 372, 480]  # a panel that fits is left alone
    x, y, w, h = geo["offright"]
    assert x + w <= 1512


def test_pill_stays_inside_the_screen_and_off_the_control(geo):
    W, H, w, h, m = 1512, 982, 180, 26, 8
    for cx, cy in geo["pills"]:
        assert cx - w / 2 >= m - 1e-9 and cx + w / 2 <= W - m + 1e-9
        assert cy - h / 2 >= m - 1e-9 and cy + h / 2 <= H - m + 1e-9
    cx, cy = geo["avoid"]
    box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    ctl = (640, 940, 760, 980)
    assert box[2] <= ctl[0] or box[0] >= ctl[2] or box[3] <= ctl[1] or box[1] >= ctl[3]
    assert box[0] >= m and box[2] <= W - m and box[1] >= m and box[3] <= H - m
