"""Menu-bar item, always shown while Spacedive listens (also with --quiet and --no-overlay).

    Spacedive
    Type a command…    ⌘⇧Space (the buddy's own shortcut, SPACEDIVE_TYPE_KEY)
    Stop task          ⌃⌥⎋
    ─────────
    Settings…          ⌘,
    Quit Spacedive

Stop task sets the running agent's cancel event; Quit ends Spacedive and its helpers (spacedive/control.py).
With a current buddy the menu-bar item is the buddy's own panel (apps/mac/buddy/Panel.swift): then this item is left
out (show_item=False) and only the Cocoa loop runs here.
All AppKit work runs on the main thread; `run_app` pumps the Cocoa loop there and the worker on a thread.
"""
from __future__ import annotations

import threading
from typing import Callable

import objc  # type: ignore
from AppKit import (  # type: ignore
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSEventModifierFlagControl,
    NSEventModifierFlagOption,
    NSImage,
    NSMenu,
    NSMenuItem,
    NSStatusBar,
    NSVariableStatusItemLength,
)
from Foundation import NSObject, NSProcessInfo, NSTimer  # type: ignore
from PyObjCTools import AppHelper  # type: ignore

from spacedive.control import PRODUCT

TYPE_TITLE = "Type a command…"
STOP_TITLE = "Stop task"
JOBS_TITLE = "Jobs…"
SETTINGS_TITLE = "Settings…"
QUIT_TITLE = f"Quit {PRODUCT}"


class _Target(NSObject):
    """Receives the menu actions; forwards to Python callables off the main thread."""

    owner = None

    @objc.typedSelector(b"v@:@")
    def stopTask_(self, _sender) -> None:  # noqa: N802
        if self.owner is not None:
            threading.Thread(target=self.owner.on_stop, daemon=True, name="menu-stop").start()

    @objc.typedSelector(b"v@:@")
    def typeCommand_(self, _sender) -> None:  # noqa: N802
        if self.owner is not None and self.owner.on_type is not None:
            threading.Thread(target=self.owner.on_type, daemon=True, name="menu-type").start()

    @objc.typedSelector(b"v@:@")
    def showJobs_(self, _sender) -> None:  # noqa: N802
        if self.owner is not None and self.owner.on_jobs is not None:
            threading.Thread(target=self.owner.on_jobs, daemon=True, name="menu-jobs").start()

    @objc.typedSelector(b"v@:@")
    def showSettings_(self, _sender) -> None:  # noqa: N802
        if self.owner is not None and self.owner.on_settings is not None:
            threading.Thread(target=self.owner.on_settings, daemon=True, name="menu-settings").start()

    @objc.typedSelector(b"v@:@")
    def quitApp_(self, _sender) -> None:  # noqa: N802
        if self.owner is not None:
            threading.Thread(target=self.owner.on_quit, daemon=True, name="menu-quit").start()

    @objc.typedSelector(b"v@:@")
    def tick_(self, _timer) -> None:  # noqa: N802
        """Gives Python a moment on the main thread, so SIGTERM/SIGINT handlers run while Cocoa waits."""
        return None


class MenuBar:
    def __init__(self, on_stop: Callable[[], None], on_quit: Callable[[], None],
                 on_jobs: Callable[[], None] | None = None, on_settings: Callable[[], None] | None = None,
                 on_type: Callable[[], None] | None = None, show_item: bool = True) -> None:
        self.on_stop, self.on_quit, self.on_jobs, self.on_type = on_stop, on_quit, on_jobs, on_type
        self.show_item = show_item
        self.on_settings = on_settings or _open_settings
        self.item = None
        self.menu = None
        self._target = None
        self._timer = None

    def titles(self) -> list[str]:
        return [PRODUCT] + ([TYPE_TITLE] if self.on_type else []) + [STOP_TITLE] + ([JOBS_TITLE] if self.on_jobs else []) + [SETTINGS_TITLE, QUIT_TITLE]

    def build(self) -> None:
        """Main thread only."""
        self._target = _Target.alloc().init()
        self._target.owner = self
        if not self.show_item:  # the buddy's panel is the menu-bar item; keep only the signal tick
            self._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.5, self._target, "tick:", None, True)
            return
        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        button = self.item.button()
        image = None
        try:
            image = NSImage.imageWithSystemSymbolName_accessibilityDescription_("waveform", PRODUCT)
        except Exception:  # noqa: BLE001  (macOS < 11)
            image = None
        if image is not None:
            image.setTemplate_(True)
            button.setImage_(image)
        else:
            button.setTitle_(PRODUCT)
        button.setToolTip_(PRODUCT)

        menu = NSMenu.alloc().initWithTitle_(PRODUCT)
        menu.setAutoenablesItems_(False)
        head = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(PRODUCT, None, "")
        head.setEnabled_(False)
        menu.addItem_(head)
        if self.on_type is not None:
            typ = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(TYPE_TITLE, "typeCommand:", "")
            typ.setTarget_(self._target)
            menu.addItem_(typ)
        stop = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(STOP_TITLE, "stopTask:", "\x1b")
        stop.setKeyEquivalentModifierMask_(NSEventModifierFlagControl | NSEventModifierFlagOption)  # shows ⌃⌥⎋
        stop.setTarget_(self._target)
        menu.addItem_(stop)
        if self.on_jobs is not None:
            jobs = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(JOBS_TITLE, "showJobs:", "")
            jobs.setTarget_(self._target)
            menu.addItem_(jobs)
        menu.addItem_(NSMenuItem.separatorItem())
        settings = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(SETTINGS_TITLE, "showSettings:", ",")
        settings.setTarget_(self._target)
        menu.addItem_(settings)
        quit_ = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(QUIT_TITLE, "quitApp:", "")
        quit_.setTarget_(self._target)
        menu.addItem_(quit_)
        self.item.setMenu_(menu)
        self.menu = menu
        self._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.5, self._target, "tick:", None, True)


def _open_settings() -> None:
    from spacedive import settings

    settings.open_window()


def run_app(worker: Callable[[], None], menubar: MenuBar, overlay=None) -> None:
    """Accessory app (no Dock icon): menu-bar item, optional pill, worker on a thread, Cocoa loop on this one."""
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    # A hidden accessory app looks unused to AppKit, which then sends a quit AppleEvent. Keep the process.
    NSProcessInfo.processInfo().disableAutomaticTermination_("autodo-listener")
    NSProcessInfo.processInfo().disableSuddenTermination()
    app.disableRelaunchOnLogin()
    if overlay is not None and hasattr(overlay, "_build"):
        overlay._build()
    menubar.build()

    def _thread() -> None:
        try:
            worker()
        finally:
            AppHelper.callAfter(AppHelper.stopEventLoop)

    threading.Thread(target=_thread, daemon=True, name="autodo-worker").start()
    AppHelper.runEventLoop(installInterrupt=False)  # our own SIGINT/SIGTERM handlers (spacedive/control.py)
