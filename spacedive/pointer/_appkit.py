"""AppKit pointer: a small click-through panel with a cursor triangle and a caption.

Same window rules as voice/overlay.py: borderless, non-activating, above everything, all Spaces,
and it ignores the mouse so it can never take a click away from the app underneath.
"""
from __future__ import annotations

import threading
import time

import objc  # type: ignore  # noqa: F401
from AppKit import (  # type: ignore
    NSAnimationContext,
    NSApplication,
    NSBackingStoreBuffered,
    NSBezierPath,
    NSColor,
    NSFont,
    NSMakeRect,
    NSPanel,
    NSScreen,
    NSStatusWindowLevel,
    NSTextField,
    NSView,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorStationary,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)
from Foundation import NSDate, NSRunLoop, NSThread  # type: ignore
from PyObjCTools import AppHelper  # type: ignore

from spacedive.pointer import Rect, to_cocoa

W, H = 260.0, 44.0
ACCENT = (0.98, 0.55, 0.15)  # one warm accent, nothing else coloured


class _Arrow(NSView):
    def drawRect_(self, _rect) -> None:  # noqa: N802
        p = NSBezierPath.bezierPath()
        p.moveToPoint_((2, 26))
        p.lineToPoint_((2, 4))
        p.lineToPoint_((8, 10))
        p.lineToPoint_((13, 1))
        p.lineToPoint_((16, 3))
        p.lineToPoint_((11, 12))
        p.lineToPoint_((19, 12))
        p.closePath()
        NSColor.colorWithCalibratedRed_green_blue_alpha_(*ACCENT, 1.0).setFill()
        p.fill()
        NSColor.whiteColor().setStroke()
        p.setLineWidth_(1.2)
        p.stroke()


class PointerView:
    def __init__(self) -> None:
        self.panel = None
        self.caption = None
        self._gen = 0
        self._lock = threading.Lock()

    def _build(self) -> None:
        NSApplication.sharedApplication()
        style = NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
        p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, W, H), style, NSBackingStoreBuffered, False)
        p.setLevel_(NSStatusWindowLevel + 1)
        p.setOpaque_(False)
        p.setBackgroundColor_(NSColor.clearColor())
        p.setHasShadow_(False)
        p.setHidesOnDeactivate_(False)
        p.setIgnoresMouseEvents_(True)
        p.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary)
        root = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        p.setContentView_(root)
        root.addSubview_(_Arrow.alloc().initWithFrame_(NSMakeRect(0, H - 28, 22, 28)))
        cap = NSTextField.alloc().initWithFrame_(NSMakeRect(22, H - 40, W - 26, 22))
        cap.setBezeled_(False)
        cap.setEditable_(False)
        cap.setSelectable_(False)
        cap.setDrawsBackground_(True)
        cap.setBackgroundColor_(NSColor.colorWithCalibratedWhite_alpha_(0.08, 0.88))
        cap.setTextColor_(NSColor.whiteColor())
        cap.setFont_(NSFont.systemFontOfSize_weight_(13.0, 0.3))
        cap.setLineBreakMode_(4)
        cap.cell().setUsesSingleLineMode_(True)
        cap.setWantsLayer_(True)
        cap.layer().setCornerRadius_(6)
        root.addSubview_(cap)
        self.panel, self.caption = p, cap

    def _frame_for(self, target: Rect) -> tuple[float, float]:
        primary_h = NSScreen.screens()[0].frame().size.height
        t = to_cocoa(target, primary_h)
        cx, cy = t.x + t.w / 2, t.y + t.h / 2
        # Arrow tip sits at the panel's top-left; put the tip on the control's centre.
        return cx - 2, cy - H + 2

    def _show(self, target: Rect, label: str, gen: int, hold_s: float) -> None:
        if self.panel is None:
            self._build()
        self.caption.setStringValue_(label or "Hier")
        self.caption.sizeToFit()
        f = self.caption.frame()
        self.caption.setFrame_(NSMakeRect(22, H - 40, min(W - 26, f.size.width + 12), 22))
        x, y = self._frame_for(target)
        if not self.panel.isVisible():
            # Start near the real mouse pointer so the glide reads as "the buddy goes there".
            from AppKit import NSEvent  # type: ignore

            m = NSEvent.mouseLocation()
            self.panel.setFrame_display_(NSMakeRect(m.x - 2, m.y - H + 2, W, H), True)
            self.panel.orderFrontRegardless()
        NSAnimationContext.beginGrouping()
        NSAnimationContext.currentContext().setDuration_(0.45)
        self.panel.animator().setFrame_display_(NSMakeRect(x, y, W, H), True)
        NSAnimationContext.endGrouping()

        def _hide() -> None:
            if self._gen == gen and self.panel is not None:
                self.panel.orderOut_(None)

        AppHelper.callLater(hold_s, _hide)

    def point(self, target: Rect, label: str, *, hold_s: float = 2.6) -> None:
        with self._lock:
            self._gen += 1
            gen = self._gen
        if NSThread.isMainThread():
            self._show(target, label, gen, hold_s)
            # No event loop is running on the CLI path: pump the run loop so the glide is drawn.
            end = time.monotonic() + hold_s + 0.2
            while time.monotonic() < end:
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
        else:
            AppHelper.callAfter(self._show, target, label, gen, hold_s)
