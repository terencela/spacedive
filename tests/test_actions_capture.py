"""Which windows go into the picture of the front window: the window itself plus menus, popups, dropdown lists and
tooltips floating over it, never our own windows or the system's. Pure: no capture is taken."""
from __future__ import annotations

from spacedive.see import screen


def info(wid, pid, layer, x, y, w, h, owner="App", alpha=1.0):
    return {"kCGWindowNumber": wid, "kCGWindowOwnerPID": pid, "kCGWindowLayer": layer, "kCGWindowOwnerName": owner,
            "kCGWindowAlpha": alpha, "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}}


TARGET = {"window_id": 10, "bounds": {"x": 100, "y": 100, "w": 800, "h": 600}}


def test_menus_and_popups_over_the_window_are_captured_with_it():
    infos = [
        info(1, 900, 101, 300, 200, 200, 300, owner="Safari"),            # its context menu
        info(2, 901, 101, 850, 650, 150, 100, owner="Safari Web Content"),  # a web dropdown, overlapping the corner
        info(3, 902, 200, 120, 120, 80, 20, owner="Mail"),                 # a tooltip
        info(4, 555, 101, 200, 200, 100, 100, owner="Spacedive"),          # our own pill: never
        info(5, 777, 102, 0, 0, 2000, 2000, owner="jev-helper"),           # our helper overlay: never
        info(6, 1, 25, 0, 0, 2000, 24, owner="Window Server"),              # menu bar layer: never
        info(7, 900, 101, 2000, 2000, 50, 50, owner="Safari"),             # a menu elsewhere: not over the window
        info(8, 903, 0, 150, 150, 300, 300, owner="Notes"),                # another app's normal window: not ours to show
        info(9, 904, 101, 300, 300, 50, 50, owner="Other", alpha=0.0),     # invisible
        info(10, 900, 0, 100, 100, 800, 600, owner="Safari"),              # the target
        info(11, 905, 101, 300, 300, 50, 50, owner="Behind"),              # behind the target: never
    ]
    own = screen.own_pids(infos, me=555)
    assert own == {555, 777}
    assert screen.capture_list(TARGET, infos, own) == [1, 2, 3, 10]


def test_with_nothing_floating_only_the_window_is_captured():
    infos = [info(10, 900, 0, 100, 100, 800, 600)]
    assert screen.capture_list(TARGET, infos, set()) == [10]


def test_dock_and_notification_layers_are_left_out():
    infos = [info(1, 50, 20, 100, 600, 800, 80, owner="Dock"), info(2, 51, 23, 700, 100, 300, 80, owner="Banner"),
             info(10, 900, 0, 100, 100, 800, 600)]
    assert screen.capture_list(TARGET, infos, set()) == [10]
