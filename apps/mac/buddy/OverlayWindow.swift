// Third-party code under the MIT License. Copyright notice and license: THIRD-PARTY-NOTICES.md.

//
//  OverlayWindow.swift
//
//  System-wide transparent overlay for Spacedive's companion: one panel per screen, so the arrow follows you
//  across monitors. The companion itself (model, flight, states) is in Companion.swift; its views in
//  CompanionViews.swift; circle-select in CircleSelect.swift; the message protocol in CompanionBridge.swift.
//
//  One model for all screens, stepped once per display frame (FrameClock, .common run-loop modes, so it keeps
//  moving while a menu is open). Each screen draws the part that falls on it.
//

import AppKit
import QuartzCore
import SwiftUI

extension NSWindow {
    /// Our own drawing never lands in a screenshot, screen capture or OCR frame: Spacedive's vision reads the screen,
    /// and its pill, rings and companion must not be read back as part of the app it is working in.
    /// SPACEDIVE_CAPTURE_OWN=1 lets capture see them again (screen recordings of a demo).
    func hideFromCapture() {
        sharingType = ProcessInfo.processInfo.environment["SPACEDIVE_CAPTURE_OWN"] == "1" ? .readOnly : .none
    }
}

/// Transparent, click-through window over one screen. Marks.swift uses it for rings and arrows.
class OverlayWindow: NSWindow {
    init(screen: NSScreen) {
        super.init(contentRect: screen.frame, styleMask: .borderless, backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        level = .screenSaver  // above submenus and popups
        ignoresMouseEvents = true
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary]
        isReleasedWhenClosed = false
        hasShadow = false
        hidesOnDeactivate = false
        hideFromCapture()
        setFrame(screen.frame, display: true)
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

/// The companion's panel: click-through everywhere except over its pill (stop, Cancel, Now), and it never
/// activates Spacedive, so the app you work in keeps focus.
final class CompanionPanel: NSPanel {
    init(screen: NSScreen) {
        super.init(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        level = .screenSaver
        ignoresMouseEvents = true
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        isReleasedWhenClosed = false
        hasShadow = false
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        hideFromCapture()
        setFrame(screen.frame, display: false)
    }

    /// Key only when a click on the pill needs it (becomesKeyOnlyIfNeeded); never main, never activates.
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

private struct CompanionPillFrameKey: PreferenceKey {
    static let defaultValue: CGRect = .null
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
        let n = nextValue()
        if !n.isNull { value = n }
    }
}

private struct CompanionPillSizeKey: PreferenceKey {
    static let defaultValue: CGSize = .zero
    static func reduce(value: inout CGSize, nextValue: () -> CGSize) {
        let n = nextValue()
        if n != .zero { value = n }
    }
}

/// Everything the companion draws on one screen: control outline, circle stroke, trail, landing ripple,
/// the arrow, and its pill.
struct CompanionScreenView: View {
    @ObservedObject var model: CompanionModel
    /// This screen's top-left corner in global top-left points.
    let origin: CGPoint
    let size: CGSize
    @State private var pillSize: CGSize = CGSize(width: 120, height: 26)

    private func local(_ p: CGPoint) -> CGPoint { CGPoint(x: p.x - origin.x, y: p.y - origin.y) }
    private func local(_ r: CGRect) -> CGRect { r.offsetBy(dx: -origin.x, dy: -origin.y) }

    var body: some View {
        let pose = model.pose
        let accent = CompanionTheme.Palette.blue
        let glowTint = CompanionTheme.Palette.violet
        let tip = local(pose.tip)
        let center = CGPoint(x: tip.x + CompanionTheme.Body.tipToCenter.width, y: tip.y + CompanionTheme.Body.tipToCenter.height)
        let onThisScreen = CGRect(origin: .zero, size: size).insetBy(dx: -60, dy: -60).contains(tip)
        ZStack(alignment: .topLeading) {
            Color.clear
            if let g = model.glow {
                let r = local(g.rect)
                CompanionControlGlow(size: r.size, time: pose.time, color: accent)
                    .position(x: r.midX, y: r.midY)
            }
            if let c = model.circle {
                CircleTrailView(points: c.smoothed.map(local), color: accent, closed: c.isClosed)
            }
            if let s = model.circleShown {
                CircleRegionView(rect: local(s.rect), color: accent)
            }
            if !pose.trail.isEmpty && !CompanionTheme.Motion.reduce {
                // The streak leaves from the arrow's notch (8.6 pt right, 13 pt below the tip), not from its point.
                let back = { (q: CGPoint) in CGPoint(x: q.x + 8.6, y: q.y + 13) }
                CometTail(points: ([tip] + pose.trail.map { local($0.point) }).map(back), head: accent, tail: glowTint)
            }
            if let r = model.ripple {
                let k = max(0, (pose.time - r.time) / 0.6)
                Circle().stroke(glowTint, lineWidth: 2)
                    .frame(width: 26, height: 26)
                    .scaleEffect(0.4 + 1.2 * k)
                    .opacity(max(0, 0.7 * (1 - k)))
                    .position(local(r.point))
                    .allowsHitTesting(false)
            }
            if onThisScreen {
                CompanionBody(state: model.state, micLevel: model.micLevel, time: pose.time, breath: pose.breath,
                              burst: model.burstStart.map { pose.time - $0 })
                    .scaleEffect(pose.scale, anchor: UnitPoint(x: 3 / 28, y: 3 / 28))
                    .rotationEffect(.degrees(pose.tilt), anchor: UnitPoint(x: 3 / 28, y: 3 / 28))  // banks around its tip
                    .position(x: tip.x + 11 + pose.shake, y: tip.y + 11)
                    .allowsHitTesting(false)
                pill
                    .background(GeometryReader { g in
                        Color.clear
                            .preference(key: CompanionPillFrameKey.self, value: g.frame(in: .named("companion")))
                            .preference(key: CompanionPillSizeKey.self, value: g.size)
                    })
                    .position(pillCenter(below: center))
            }
        }
        .coordinateSpace(name: "companion")
        .frame(width: size.width, height: size.height)
        .onPreferenceChange(CompanionPillSizeKey.self) { pillSize = $0 }
        .onPreferenceChange(CompanionPillFrameKey.self) { r in
            guard onThisScreen else { return }
            model.pillRect = r.isNull || r.isEmpty ? nil : r.offsetBy(dx: origin.x, dy: origin.y)
        }
    }

    /// Centred under the arrow; above it near the bottom edge; kept 8 pt inside the screen. It never covers the
    /// control the arrow is about to use (Geometry.swift `pillPlacement`).
    private func pillCenter(below c: CGPoint) -> CGPoint {
        pillPlacement(below: c, pill: pillSize, screen: size,
                      avoid: model.glow.map { local($0.rect).insetBy(dx: -6, dy: -6) }, gap: CompanionTheme.Body.pillGap)
    }

    @ViewBuilder private var pill: some View {
        let time = model.pose.time
        Group {
            if let c = model.confirm {
                CompanionAskCard(summary: c.summary, preview: c.detail["text"].map { String($0.prefix(80)) } ?? "",
                                 remaining: c.remaining(at: time), total: c.total, hovering: c.hoverStart != nil,
                                       onApprove: { model.answerConfirm(true) }, onCancel: { model.answerConfirm(false) })
                    .onHover { model.hoverConfirm($0) }
            } else if model.state != .rest && !model.labelText.isEmpty {
                CompanionLabelPill(state: model.state, text: model.labelText, time: time,
                                   onStop: { model.emitter(["event": "stop"]) })
            } else if model.stopVisible {
                CompanionStopControl(key: PanelStore.shared.talkKey) { model.emitter(["event": "stop"]) }
            } else if let n = model.pointNote {
                CompanionLabelPill(state: .rest, text: n.text, time: time, onStop: {})
            }
        }
        .animation(CompanionTheme.Motion.snappy, value: model.state)
    }
}

/// "Stop (§)" by the companion while a task runs without a label. One quiet control: paper surface, ink text,
/// the blue only as a hairline; click = stop (same as Esc or the talk key).
struct CompanionStopControl: View {
    let key: String
    let onStop: () -> Void
    @State private var hover = false
    var body: some View {
        Button(action: onStop) {
            Text(key.isEmpty ? "Stop" : "Stop (\(key))")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(CompanionTheme.Palette.ink)
                .padding(.horizontal, 10)
                .frame(height: 24)
                .background(RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .fill(CompanionTheme.Palette.surface.opacity(hover ? 1 : 0.94)))
                .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .strokeBorder(CompanionTheme.Palette.blue.opacity(hover ? 0.7 : 0.35), lineWidth: 0.5))
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .accessibilityLabel("Stop now")
    }
}

/// While Spacedive's own click goes out ({"cmd":"input","on":true}), our floating panels take no clicks, so a click
/// under the companion's pill or the notch bar reaches the app below. It runs out by itself (a lost "off" message
/// never leaves the panels unclickable for long).
@MainActor
enum SyntheticInput {
    static var until: CFTimeInterval = 0
    static let hold: CFTimeInterval = 0.5
    static var active: Bool { CACurrentMediaTime() < until }
    static func set(_ on: Bool) { until = on ? CACurrentMediaTime() + hold : 0 }
}

// One overlay panel per screen; one display-synced clock steps the shared model.
@MainActor
class OverlayWindowManager {
    private var panels: [CompanionPanel] = []
    private var frames: [CGRect] = []  // the display layout the panels were built for
    private var frameClock: FrameClock?
    private var pendingFade: DispatchWorkItem?
    private var screenWatch: NSObjectProtocol?
    let model = CompanionModel.shared

    init() {
        // A display plugged in, unplugged or rearranged mid-task: rebuild the panels and the clock for the new layout
        // (a clock bound to a display that left stops, and with it every flight and its landing).
        screenWatch = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in MainActor.assumeIsolated { self?.screensDidChange() } }
    }

    /// `companionManager` keeps the old call site; point requests reach the model through CompanionBridge.
    func showOverlay(onScreens screens: [NSScreen], companionManager: CompanionManager) {
        hideOverlay()
        build(on: screens)
    }

    private func build(on screens: [NSScreen]) {
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        frames = NSScreen.screens.map(\.frame)
        for screen in screens {
            let panel = CompanionPanel(screen: screen)
            let origin = CGPoint(x: screen.frame.minX, y: primaryHeight - screen.frame.maxY)
            let host = PanelHosting.make(CompanionScreenView(model: model, origin: origin, size: screen.frame.size))
            host.frame = CGRect(origin: .zero, size: screen.frame.size)
            panel.contentView = host
            panels.append(panel)
            panel.orderFrontRegardless()
        }
        let m = NSEvent.mouseLocation
        let clockScreen = NSScreen.screens.first { $0.frame.contains(m) } ?? NSScreen.main ?? screens.first
        frameClock = FrameClock(screen: clockScreen) { [weak self] t in self?.step(t) }
    }

    private func screensDidChange() {
        let now = NSScreen.screens
        // Nothing up (or fading out): the next show builds for the new layout. No display at all: leave it be.
        guard !panels.isEmpty, !now.isEmpty, screensChanged(frames, now.map(\.frame)) else { return }
        frameClock?.invalidate()
        frameClock = nil
        for p in panels {
            p.orderOut(nil)
            p.contentView = nil
        }
        panels.removeAll()
        model.pillRect = nil
        build(on: now)  // the model (state, flight, question) carries over
    }

    func hideOverlay() {
        pendingFade?.cancel()
        pendingFade = nil
        frameClock?.invalidate()
        frameClock = nil
        for p in panels {
            p.orderOut(nil)
            p.contentView = nil
        }
        panels.removeAll()
        model.pillRect = nil
    }

    /// Fades the panels out. Done, error and paused stay up until they were seen (about 1.4–2.6 s) first.
    func fadeOutAndHideOverlay(duration: TimeInterval = 0.4) {
        pendingFade?.cancel()
        let wait = model.lingerLeft
        let work = DispatchWorkItem { [weak self] in self?.fadeNow(duration: duration) }
        pendingFade = work
        DispatchQueue.main.asyncAfter(deadline: .now() + wait, execute: work)
    }

    private func fadeNow(duration: TimeInterval) {
        pendingFade = nil
        let fading = panels
        panels.removeAll()
        frameClock?.invalidate()
        frameClock = nil
        model.pillRect = nil
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = duration
            context.timingFunction = CAMediaTimingFunction(name: .easeIn)
            for p in fading { p.animator().alphaValue = 0 }
        }, completionHandler: {
            for p in fading {
                p.orderOut(nil)
                p.contentView = nil
            }
        })
    }

    func isShowingOverlay() -> Bool { !panels.isEmpty }

    /// Our own click is about to go out: every panel lets clicks through right now (not only at the next frame).
    func syntheticInput(_ on: Bool) {
        SyntheticInput.set(on)
        if on { for p in panels { p.ignoresMouseEvents = true } }
    }

    /// One display frame: step the model; let clicks reach the pill only while the pointer is over it.
    private func step(_ t: CFTimeInterval) {
        let pointer = CompanionModel.pointer
        model.advance(pointer: pointer, now: t)
        let overPill = !SyntheticInput.active && (model.pillRect?.insetBy(dx: -2, dy: -2).contains(pointer) ?? false)
        for p in panels where p.ignoresMouseEvents == overPill {
            p.ignoresMouseEvents = !overPill
        }
    }
}

/// Lands a Python point request: fly there, then tell Python ({"event":"landed"}) so its click follows.
@MainActor
func companionPoint(_ manager: CompanionManager, x: Double, y: Double, rect: CGRect?, label: String?) {
    let id = manager.pointRequestID
    CompanionModel.shared.fly(to: CGPoint(x: x, y: y), rect: rect, label: label) {
        // A newer point may have replaced this one mid-flight (it was answered "skipped"): only ack our own.
        if manager.pointRequestID == id { manager.reportLanded() }
    }
}

/// The comet tail behind a flying arrow: one tapered ribbon, widest at the arrow, blue fading into violet and out.
struct CometTail: View {
    let points: [CGPoint]  // local, newest (the tip) first
    let head: Color
    let tail: Color

    var body: some View {
        Canvas { ctx, _ in
            guard points.count >= 3, let first = points.first, let last = points.last else { return }
            let n = points.count
            var left: [CGPoint] = [], right: [CGPoint] = []
            for i in 0..<n {
                let a = points[max(0, i - 1)], b = points[min(n - 1, i + 1)]
                let dx = b.x - a.x, dy = b.y - a.y, len = max(hypot(dx, dy), 0.001)
                let w = 3.4 * (1 - CGFloat(i) / CGFloat(n - 1))
                left.append(CGPoint(x: points[i].x - dy / len * w, y: points[i].y + dx / len * w))
                right.append(CGPoint(x: points[i].x + dy / len * w, y: points[i].y - dx / len * w))
            }
            var ribbon = Path()
            ribbon.addLines(left + right.reversed())
            ribbon.closeSubpath()
            let shade = GraphicsContext.Shading.linearGradient(
                Gradient(stops: [.init(color: head.opacity(0.7), location: 0), .init(color: tail.opacity(0.4), location: 0.45),
                                 .init(color: tail.opacity(0), location: 1)]),
                startPoint: first, endPoint: last)
            var soft = ctx
            soft.addFilter(.blur(radius: 3))
            soft.fill(ribbon, with: shade)
            ctx.fill(ribbon, with: shade)
        }
        .allowsHitTesting(false)
    }
}
