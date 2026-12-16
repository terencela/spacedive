// Third-party code under the MIT License. Copyright notice and license: THIRD-PARTY-NOTICES.md.
//
// The companion: Spacedive's blue pointer arrow next to your pointer. One model for every screen, stepped once per
// display frame by OverlayWindowManager. Positions are global top-left points (the space Python's "point"
// uses, like Accessibility frames).
//
// States (CompanionState): idle follows your pointer; listening rings follow your voice; thinking shimmers;
// working flies with a comet tail; waiting holds a countdown pill; paused is muted and still (a small amber
// accent); error turns soft red and shakes once; done lands with a green burst. Messages: see CompanionBridge.swift.
import AppKit
import Combine
import QuartzCore
import SwiftUI

// MARK: - Tokens

enum CompanionTheme {
    /// Light/dark colour from two hex values.
    static func dynamic(_ light: UInt32, _ dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil) { app in
            let isDark = app.bestMatch(from: [.darkAqua, .vibrantDark, .accessibilityHighContrastDarkAqua]) != nil
            return NSColor(companionHex: isDark ? dark : light)
        })
    }

    /// The same colours as every other Spacedive surface (Design.swift).
    enum Palette {
        static let blue = SD.blue, blueHi = SD.blueHi, blueDeep = SD.blueDeep, violet = SD.violet, sky = SD.sky
        static let muted = SD.muted, mutedDeep = SD.mutedDeep
        /// A tiny accent only (the pause bars), never a body colour.
        static let amber = SD.amber
        static let red = SD.red, redDeep = SD.redDeep, green = SD.green
        static let ink = SD.ink, ink2 = SD.ink2, hairline = SD.hairline
        static let surface = SD.paper, materialTint = SD.materialTint
    }

    enum Typography {
        static let label = SD.Font.label
        static let callout = SD.Font.callout
        /// The countdown number: proportional system font with tabular digits (no monospace face).
        static let count = SD.Font.digitsStrong
    }

    enum Motion {
        static var reduce: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
        static var snappy: Animation { SD.Motion.snappy }
        static let fast = 0.18, slow = 0.40
    }

    enum Body {
        /// The spark is drawn in a 28 pt box; its point (the hotspot) is at (3, 3), its body centred near (16, 16).
        static let size: CGFloat = 28
        static let tipToCenter = CGSize(width: 13, height: 13)
        /// Where the tip rests relative to your pointer while following.
        static let restOffset = CGSize(width: 24, height: 20)
        static let breathPeriod: Double = 3.6
        static let trailSamples = 12
        static let trailStep: Double = 0.022
        static let maxTilt: Double = 40
        static let pillGap: CGFloat = 22
        static func arcLift(_ d: CGFloat) -> CGFloat { min(d * 0.22, 110) }
        /// SPACEDIVE_MOUSE_SPEED (Settings > General) picks the range, as the real mouse does: fast 0.12–0.22 s
        /// (default), balanced 0.25–0.5 s, deliberate 0.6–1.4 s (show-and-tell).
        static func flightDuration(_ d: CGFloat) -> Double {
            let speed = (ProcessInfo.processInfo.environment["SPACEDIVE_MOUSE_SPEED"] ?? "fast").lowercased()
            let (perPx, lo, hi): (Double, Double, Double) =
                speed == "deliberate" ? (800, 0.6, 1.4) : speed == "fast" ? (6000, 0.12, 0.22) : (2400, 0.25, 0.5)
            return min(max(Double(d) / perPx, lo), hi)
        }
    }

    static var increaseContrast: Bool { NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast }
    static var reduceTransparency: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency }
    /// Offscreen snapshots cannot draw materials: they set this so pills use the solid surface.
    nonisolated(unsafe) static var solidSurfaces = false
}

extension NSColor {
    convenience init(companionHex hex: UInt32, alpha: CGFloat = 1) {
        self.init(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
                  blue: CGFloat(hex & 0xFF) / 255, alpha: alpha)
    }
}

// MARK: - State

/// How long a short message should stay to be read: about 2.6 words a second plus a second, 3 to 6 s.
func readingSeconds(_ text: String) -> Double {
    let words = Double(text.split(whereSeparator: { $0.isWhitespace }).count)
    return min(6, max(3, 1 + words / 2.6))
}

/// What the companion is doing. Raw values are the names Python sends ({"cmd":"companion","state":"paused"}).
enum CompanionState: String, CaseIterable {
    case rest = "idle", hearing = "listening", reading = "thinking", acting = "working", asking = "waiting",
         yielded = "paused", stuck = "error", landed = "done"

    var word: String {
        switch self {
        case .rest: return ""
        case .hearing: return "I'm listening"
        case .reading: return "Reading the screen"
        case .acting: return "On it"
        case .asking: return "Your call"
        case .yielded: return "You have the controls"
        case .stuck: return "Stuck"
        case .landed: return "Landed"
        }
    }

    /// Paused/waiting (muted) and error (soft red) swap the body colour; the rest stay blue.
    var isBlue: Bool { !(self == .asking || self == .yielded || self == .stuck) }

    /// The arrow stays where it is (no pointer following) in these states.
    var holdsStill: Bool { self == .acting || self == .asking || self == .yielded }

    /// These clear themselves back to idle (seconds), so the overlay may fade only after they were seen.
    var linger: Double? {
        switch self {
        case .landed: return 1.4
        case .stuck: return 2.6
        case .yielded: return 2.4
        default: return nil
        }
    }

    var gradient: [Color] {
        let p = CompanionTheme.Palette.self
        switch self {
        case .asking, .yielded: return [p.muted.opacity(0.9), p.muted, p.mutedDeep]
        case .stuck: return [p.red.opacity(0.85), p.red, p.redDeep]
        default: return [p.blueHi, p.blue, p.violet]
        }
    }
}

// MARK: - Flight

/// One flight from S to T: a quadratic Bézier that always arcs up the screen, eased in and out, the arrow tilting
/// toward travel and swelling 12 % at the apex. Pure math (global top-left points, Y down).
struct CompanionFlight: Equatable {
    var start: CGPoint
    var control: CGPoint
    var end: CGPoint
    var duration: Double
    var startTime: Double

    static func plan(from s: CGPoint, to t: CGPoint, at time: Double) -> CompanionFlight {
        let dx = t.x - s.x, dy = t.y - s.y
        let d = max(0.001, hypot(dx, dy))
        let mid = CGPoint(x: (s.x + t.x) / 2, y: (s.y + t.y) / 2)
        // Of the two normals of S→T, take the one pointing up the screen, so the arc never dips.
        var n = CGPoint(x: -dy / d, y: dx / d)
        if n.y > 0 || (n.y == 0 && n.x > 0) { n = CGPoint(x: -n.x, y: -n.y) }
        let lift = CompanionTheme.Body.arcLift(d)
        return CompanionFlight(start: s, control: CGPoint(x: mid.x + n.x * lift, y: mid.y + n.y * lift), end: t,
                               duration: CompanionTheme.Body.flightDuration(d), startTime: time)
    }

    static func easeInOutCubic(_ u: Double) -> Double { u < 0.5 ? 4 * u * u * u : 1 - pow(-2 * u + 2, 3) / 2 }

    func progress(at time: Double) -> Double { min(max((time - startTime) / duration, 0), 1) }
    func finished(at time: Double) -> Bool { time >= startTime + duration }

    func point(_ e: Double) -> CGPoint {
        let a = (1 - e) * (1 - e), b = 2 * (1 - e) * e, c = e * e
        return CGPoint(x: a * start.x + b * control.x + c * end.x, y: a * start.y + b * control.y + c * end.y)
    }

    func tangent(_ e: Double) -> CGPoint {
        CGPoint(x: 2 * (1 - e) * (control.x - start.x) + 2 * e * (end.x - control.x),
                y: 2 * (1 - e) * (control.y - start.y) + 2 * e * (end.y - control.y))
    }

    /// Position, tilt (degrees) and scale at `time`. The arrow's tip faces up-left at rest.
    func pose(at time: Double) -> (point: CGPoint, tilt: Double, scale: Double) {
        let u = progress(at: time)
        let e = Self.easeInOutCubic(u)
        let tan = tangent(e)
        var angle = atan2(tan.y, tan.x) * 180 / .pi + 123  // the tip rests along -123 degrees
        while angle > 180 { angle -= 360 }
        while angle < -180 { angle += 360 }
        let w = sin(.pi * u)
        let maxTilt = CompanionTheme.Body.maxTilt
        return (point(e), max(-maxTilt, min(maxTilt, angle * w)), 1 + 0.12 * w)
    }

    /// The dotted trail behind the arrow: (point, diameter, opacity), newest first.
    func trail(at time: Double) -> [(CGPoint, CGFloat, Double)] {
        guard !finished(at: time) else { return [] }
        var out: [(CGPoint, CGFloat, Double)] = []
        let n = CompanionTheme.Body.trailSamples
        for i in 1...n {
            let t = time - Double(i) * CompanionTheme.Body.trailStep
            guard t > startTime else { break }
            let k = Double(i - 1) / Double(n - 1)
            out.append((point(Self.easeInOutCubic(progress(at: t))), CGFloat(6.5 * (1 - k) + 1.2), 0.5 * (1 - k) * (1 - k)))  // dots shrink and fade faster towards the tail
        }
        return out
    }
}

// MARK: - Model

@MainActor
final class CompanionModel: ObservableObject {
    static let shared = CompanionModel()

    struct Pose: Equatable {
        var tip: CGPoint = .zero
        var tilt: Double = 0
        var scale: Double = 1
        var breath: Double = 0  // 0...1
        var trail: [TrailDot] = []
        var shake: CGFloat = 0
        var time: Double = 0
    }

    struct TrailDot: Equatable, Identifiable {
        var id: Int
        var point: CGPoint
        var size: CGFloat
        var alpha: Double
    }

    /// The countdown pill. Hovering it stops the clock (the time hovered is added back).
    struct Confirm: Equatable {
        var id: String
        var summary: String
        var total: Double
        var start: Double
        var pausedFor: Double = 0
        var hoverStart: Double?
        /// What will go out, exactly: "app", "to", "subject", "text" (spacedive/broker → Buddy.confirm "detail").
        var detail: [String: String] = [:]
        /// The detail as labelled rows, in reading order.
        var detailRows: [(String, String)] {
            [("app", "In"), ("to", "To"), ("subject", "Subject"), ("text", "Text")].compactMap { key, label in
                detail[key].flatMap { $0.isEmpty ? nil : (label, $0) }
            }
        }
        /// Hovering holds the clock at most this long in all (Python's own wait gives up after the same time).
        static let maxHold = 120.0
        func remaining(at time: Double) -> Double {
            let paused = min(Self.maxHold, pausedFor + (hoverStart.map { time - $0 } ?? 0))
            return max(0, total - (time - start - paused))
        }
    }

    /// A control the arrow is about to use: a soft pulsing outline around it until `until`.
    struct Glow: Equatable {
        var rect: CGRect
        var until: Double
    }

    @Published private(set) var state: CompanionState = .rest
    /// A task runs: "Stop (§)" sits by the companion (Python sends {"cmd":"stop_control","on":…}).
    @Published var stopVisible = false
    @Published private(set) var labelText = ""
    @Published private(set) var pose = Pose()
    @Published private(set) var confirm: Confirm?
    @Published private(set) var micLevel: Double = 0
    @Published private(set) var burstStart: Double?
    @Published private(set) var ripple: (point: CGPoint, time: Double)?
    @Published private(set) var glow: Glow?
    @Published private(set) var circle: CircleSelect?
    /// After a circle ends, its sealed region stays drawn briefly.
    @Published private(set) var circleShown: (rect: CGRect, until: Double)?
    /// A Guide point's words ("Click: Send"), shown in the pill while the arrow holds there outside a task.
    @Published private(set) var pointNote: (text: String, until: Double)?

    /// Global frame of the visible pill (for click routing), set by the view.
    var pillRect: CGRect?
    /// Events back to Python (stdout in the real buddy; a recorder in snapshots).
    var emitter: ([String: Any]) -> Void = { _ in }

    private var flight: CompanionFlight?
    private var landing: [(Double, () -> Void)] = []
    private var velocity = CGPoint.zero
    private var lastAdvance: Double = 0
    private var lastStateChange: Double = 0
    private var errorStart: Double?
    private var stateReset: Double?
    private var rawLevel: Double = 0
    private var levelAt: Double = 0
    private var holdUntil: Double?
    /// Last time Python said anything about the state or its label: "reading" with no word for long goes back to rest.
    private var lastTouch: Double = 0
    /// Reading the screen with no news for this long (and no task running) is a leftover: back to rest.
    static let staleReading = 20.0

    init() {
        pose.tip = Self.restPoint(for: Self.pointer)
    }

    static var now: Double { CACurrentMediaTime() }

    /// The mouse in global top-left points (NSEvent.mouseLocation is bottom-left of the primary screen).
    static var pointer: CGPoint {
        let m = NSEvent.mouseLocation
        let h = NSScreen.screens.first?.frame.height ?? 0
        return CGPoint(x: m.x, y: h - m.y)
    }

    static func restPoint(for p: CGPoint) -> CGPoint {
        CGPoint(x: p.x + CompanionTheme.Body.restOffset.width, y: p.y + CompanionTheme.Body.restOffset.height)
    }

    // MARK: Commands

    /// Change state. While a countdown is up, other states are ignored until it is answered or withdrawn:
    /// Python is blocked on that answer, and a stray label update must never answer it.
    func set(_ s: CompanionState, text: String? = nil) {
        if confirm != nil && s != .asking { return }
        let changed = s != state
        state = s
        labelText = text ?? s.word
        if changed {
            lastStateChange = Self.now
            CompanionAnnouncer.shared.announce(labelText.isEmpty ? "Spacedive is idle" : "Spacedive: \(labelText)")
        }
        lastTouch = Self.now
        errorStart = s == .stuck ? Self.now : nil
        if s == .landed { burstStart = Self.now }
        // An error stays long enough to be read: longer words, longer stay (3 to 6 s).
        stateReset = s == .stuck ? Self.now + readingSeconds(labelText) : s.linger.map { Self.now + $0 }
        if s == .rest { holdUntil = nil }
    }

    /// Only the label (e.g. the step Spacedive is on), state unchanged.
    func setLabel(_ text: String) {
        guard confirm == nil, !text.isEmpty, text != labelText else { return }
        lastTouch = Self.now
        labelText = text
    }

    func setMicLevel(_ level: Double) {
        rawLevel = min(1, max(0, level))
        levelAt = Self.now
    }

    func requestConfirm(id: String, summary: String, seconds: Double, detail: [String: String] = [:]) {
        confirm = nil
        set(.asking)
        confirm = Confirm(id: id, summary: summary, total: max(1, seconds), start: Self.now, detail: detail)
        CompanionAnnouncer.shared.announce("Spacedive wants to \(summary.lowercased()) in \(Int(seconds)) seconds", high: true)
    }

    /// The user pressed Now (true), Cancel or let it run out (false).
    func answerConfirm(_ approved: Bool) {
        guard let c = confirm else { return }
        confirm = nil
        emitter(["event": "confirm", "id": c.id, "approved": approved])
        set(approved ? .acting : .rest)
    }

    /// Python decided another way (talk key = yes, its own timeout): the pill goes without answering.
    func withdrawConfirm(id: String?) {
        guard let c = confirm, id == nil || id == c.id else { return }
        confirm = nil
        set(.acting)
    }

    func hoverConfirm(_ inside: Bool) {
        guard var c = confirm else { return }
        let t = Self.now
        if inside, c.hoverStart == nil {
            c.hoverStart = t
            emitter(["event": "confirm_hold", "id": c.id, "hold": true])
        }
        if !inside, let h = c.hoverStart {
            c.pausedFor += t - h
            c.hoverStart = nil
            emitter(["event": "confirm_hold", "id": c.id, "hold": false])
        }
        confirm = c
    }

    /// Fly the tip to a global point. `rect` (the control) gets the pulsing outline; `hold` keeps the arrow
    /// there that long after landing when no task holds it (Guide points). `then` runs on landing.
    func fly(to target: CGPoint, rect: CGRect? = nil, label: String? = nil, hold: Double = 3.5,
             then: (() -> Void)? = nil) {
        let t = Self.now
        holdUntil = nil
        let d = hypot(target.x - pose.tip.x, target.y - pose.tip.y)
        let duration: Double
        if snapsInstantly(d) {
            pose.tip = target
            flight = nil
            duration = 0
            if let then { landing.append((t, then)) }
            land(at: target, time: t)
        } else {
            let f = CompanionFlight.plan(from: pose.tip, to: target, at: t)
            flight = f
            duration = f.duration
            if let then { landing.append((f.startTime + f.duration, then)) }
        }
        holdUntil = t + duration + hold
        if let rect { glow = Glow(rect: rect, until: t + duration + max(1.2, hold)) }
        if let label, !label.isEmpty {
            if state == .acting || state == .reading {
                set(.acting, text: String(label.prefix(32)))
            } else {
                pointNote = (String(label.prefix(40)), t + duration + hold)
            }
        }
        velocity = .zero
    }

    private func snapsInstantly(_ d: CGFloat) -> Bool { CompanionTheme.Motion.reduce || d < 4 }

    private func land(at p: CGPoint, time: Double) {
        if !CompanionTheme.Motion.reduce { ripple = (p, time) }
    }

    /// Stop holding still (e.g. Python cleared its point): the arrow springs back to your pointer.
    func release() {
        holdUntil = nil
        glow = nil
        pointNote = nil
    }

    // Circle-select (CircleSelect.swift): sample the pointer while the talk key is held.
    func circleStart() {
        circle = CircleSelect()
        circleShown = nil
    }

    /// Ends sampling. Returns the sealed region (global top-left) when the pointer drew a closed loop.
    func circleEnd(screens: [CGRect]) -> CircleSelect.Region? {
        guard let c = circle else { return nil }
        circle = nil
        let region = c.seal(screens: screens)
        if let region { circleShown = (region.rect, Self.now + 1.6) }
        return region
    }

    // MARK: Frame step

    func advance(pointer: CGPoint, now t: Double) {
        let dt = lastAdvance == 0 ? 1.0 / 60 : min(0.05, max(0.001, t - lastAdvance))
        lastAdvance = t
        var p = pose
        p.time = t
        // Voice level: 40 ms attack, 180 ms release; a level Python stopped sending falls back after 0.25 s.
        if rawLevel > 0, t - levelAt > 0.25 { rawLevel = 0 }
        let tau = rawLevel > micLevel ? 0.04 : 0.18
        let lv = micLevel + (rawLevel - micLevel) * (1 - exp(-dt / tau))
        if abs(lv - micLevel) > 0.002 || (lv < 0.002 && micLevel != 0) { micLevel = lv < 0.002 ? 0 : lv }

        if let f = flight {
            let pz = f.pose(at: t)
            p.tip = pz.point
            p.tilt = pz.tilt
            p.scale = pz.scale
            p.trail = f.trail(at: t).enumerated().map {
                TrailDot(id: $0.offset, point: $0.element.0, size: $0.element.1, alpha: $0.element.2)
            }
            if f.finished(at: t) {
                flight = nil
                p.tip = f.end
                p.trail = []
                p.tilt = 0
                p.scale = 1
                land(at: f.end, time: t)
            }
        } else if !state.holdsStill && !(holdUntil.map { t < $0 } ?? false) {
            // Spring toward the pointer (k 120, damping ratio 0.72): a light lag with a hint of overshoot.
            let target = Self.restPoint(for: pointer)
            let k = 120.0, damp = 2 * sqrt(k) * 0.72
            let ax = k * (target.x - p.tip.x) - damp * velocity.x
            let ay = k * (target.y - p.tip.y) - damp * velocity.y
            velocity = CGPoint(x: velocity.x + ax * dt, y: velocity.y + ay * dt)
            p.tip = CGPoint(x: p.tip.x + velocity.x * dt, y: p.tip.y + velocity.y * dt)
            // Far away (another screen, a long pause): jump instead of crossing the desktop.
            if hypot(target.x - p.tip.x, target.y - p.tip.y) > 2400 { p.tip = target; velocity = .zero }
            p.trail = []
        }
        if !landing.isEmpty {
            let due = landing.filter { $0.0 <= t }
            landing.removeAll { $0.0 <= t }
            due.forEach { $0.1() }
        }
        // Breathing 2 s after the last state change (not while flying, not with Reduce Motion, not paused: still).
        if !CompanionTheme.Motion.reduce, flight == nil, state != .yielded, t - lastStateChange > 2 {
            p.breath = (1 - cos(2 * .pi * (t - lastStateChange - 2) / CompanionTheme.Body.breathPeriod)) / 2
        } else {
            p.breath = 0
        }
        // Error: one shake, 3 cycles, 6 pt, 0.4 s, dying out.
        if let e = errorStart, t - e < 0.4, !CompanionTheme.Motion.reduce {
            p.shake = 6 * sin((t - e) / 0.4 * 3 * 2 * .pi) * (1 - (t - e) / 0.4)
        } else {
            p.shake = 0
        }
        if let r = stateReset, t > r { stateReset = nil; set(.rest, text: "") }
        if state == .reading, confirm == nil, !stopVisible, t - lastTouch > Self.staleReading { set(.rest, text: "") }
        if let c = confirm, c.remaining(at: t) <= 0 { answerConfirm(false) }  // running out means no
        if let h = holdUntil, t >= h { holdUntil = nil; velocity = .zero }
        if let r = ripple, t - r.time > 0.6 { ripple = nil }
        if let b = burstStart, t - b > 0.7 { burstStart = nil }
        if let g = glow, t > g.until { glow = nil }
        if let s = circleShown, t > s.until { circleShown = nil }
        if let n = pointNote, t > n.until { pointNote = nil }
        if circle != nil { circle?.append(pointer) }
        pose = p
    }

    /// How long the overlay should stay up after Python hid it, so done/error/paused are seen.
    var lingerLeft: Double {
        guard let r = stateReset else { return 0 }
        return max(0, r - Self.now)
    }

    // MARK: Snapshots

    /// Puts the model into a still frame for offscreen renders (no clock, no pointer).
    /// Snapshots: what the question shows will go out.
    var snapDetail: [String: String] = [:]

    func stage(_ s: CompanionState, label: String? = nil, tip: CGPoint, time: Double, level: Double = 0,
               trailFrom: CGPoint? = nil, confirm c: (String, Double, Double)? = nil, breath: Double = 0,
               shake: CGFloat = 0, burst: Double? = nil, glowRect: CGRect? = nil, circlePoints: [CGPoint]? = nil,
               circleRect: CGRect? = nil) {
        confirm = nil
        state = s
        labelText = label ?? s.word
        micLevel = level
        var p = Pose(tip: tip, time: time)
        p.breath = breath
        p.shake = shake
        if let from = trailFrom {
            var f = CompanionFlight.plan(from: from, to: tip, at: 0)
            f.duration = 0.8
            let at = 0.5
            let pz = f.pose(at: at)
            p.tip = pz.point
            p.tilt = pz.tilt
            p.scale = pz.scale
            p.trail = f.trail(at: at).enumerated().map {
                TrailDot(id: $0.offset, point: $0.element.0, size: $0.element.1, alpha: $0.element.2)
            }
        }
        pose = p
        burstStart = burst.map { time - $0 }
        glow = glowRect.map { Glow(rect: $0, until: .infinity) }
        if let c { confirm = Confirm(id: "snap", summary: c.0, total: c.1, start: time - (c.1 - c.2), detail: snapDetail) }
        if let pts = circlePoints {
            var cs = CircleSelect()
            pts.forEach { cs.append($0) }
            circle = cs
        } else {
            circle = nil
        }
        circleShown = circleRect.map { ($0, .infinity) }
    }
}

/// VoiceOver announcements, at most one per 1.5 s (high priority skips the wait).
@MainActor
final class CompanionAnnouncer {
    static let shared = CompanionAnnouncer()
    private var last: Double = 0
    func announce(_ text: String, high: Bool = false) {
        let t = CACurrentMediaTime()
        guard high || t - last > 1.5 else { return }
        last = t
        let priority: NSAccessibilityPriorityLevel = high ? .high : .medium
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: priority.rawValue])
    }
}
