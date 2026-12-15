// Where Spacedive's pill lives: hanging from the top edge of the screen, wrapped around the camera notch on a
// MacBook, a notch-shaped black blob on any other screen. Geometry and shape only; the pill is in Bubble.swift.
import AppKit
import SwiftUI

/// What the pill needs to know about the screen it is on.
struct NotchMetrics: Equatable {
    /// Height of the camera area the pill wraps (0 without a notch): content sits below it.
    var band: CGFloat = 0
    /// Width of the physical notch (0 without one): the pill is always wider, so it reads as one blob with it.
    var notchWidth: CGFloat = 0

    static let none = NotchMetrics()
    var hasNotch: Bool { notchWidth > 0 && band > 0 }
}

enum NotchGeometry {
    /// The pill reaches this far above the top edge, so no seam shows between the screen edge and the blob.
    static let topOverlap: CGFloat = 2
    static let edgePadding: CGFloat = 12

    /// Height the notch takes from the top of the screen, or nil when there is none. Pure, so it is checked offline.
    static func reservedTopInset(frameMaxY: CGFloat, visibleMaxY: CGFloat, safeTop: CGFloat,
                                 auxiliaryMinYs: [CGFloat]) -> CGFloat? {
        let auxiliary = auxiliaryMinYs.map { max(0, frameMaxY - $0) }.max() ?? 0
        let menuBar = max(0, frameMaxY - visibleMaxY)
        let inset = max(safeTop, auxiliary)
        if inset > menuBar + 2 { return inset }
        if auxiliary > 0 { return auxiliary }
        return safeTop > 30 ? safeTop : nil
    }

    /// The gap between the menu bar areas left and right of the camera.
    static func notchWidth(leftMaxX: CGFloat?, rightMinX: CGFloat?) -> CGFloat? {
        guard let l = leftMaxX, let r = rightMinX, r - l > 0 else { return nil }
        return r - l
    }

    static func looksBuiltIn(_ screen: NSScreen) -> Bool {
        if let id = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber,
           CGDisplayIsBuiltin(CGDirectDisplayID(id.uint32Value)) != 0 { return true }
        let name = screen.localizedName.lowercased()
        return name.contains("built-in") || name.contains("liquid retina") || name.contains("macbook")
    }

    static func metrics(for screen: NSScreen) -> NotchMetrics {
        // External screens can briefly report split top areas while the menu bar settles: only a built-in
        // display gets a notch.
        guard looksBuiltIn(screen) else { return .none }
        let areas = [screen.auxiliaryTopLeftArea, screen.auxiliaryTopRightArea].compactMap { $0 }.filter { !$0.isEmpty }
        guard let inset = reservedTopInset(frameMaxY: screen.frame.maxY, visibleMaxY: screen.visibleFrame.maxY,
                                           safeTop: screen.safeAreaInsets.top, auxiliaryMinYs: areas.map(\.minY)),
              let width = notchWidth(leftMaxX: screen.auxiliaryTopLeftArea?.maxX,
                                     rightMinX: screen.auxiliaryTopRightArea?.minX)
        else { return .none }
        return NotchMetrics(band: inset, notchWidth: width)
    }

    /// Window origin: centred on the physical display (a side Dock cannot push it off-centre), top edge just above
    /// the screen; clamped inside the screen only when it would not fit.
    static func origin(for size: NSSize, frame: NSRect, visible: NSRect) -> NSPoint {
        let usable = visible.isEmpty ? frame : visible
        var x = frame.midX - size.width / 2
        if size.width + edgePadding * 2 > usable.width {
            x = min(max(x, usable.minX + edgePadding), usable.maxX - size.width - edgePadding)
        }
        return NSPoint(x: x, y: frame.maxY - size.height + topOverlap)
    }
}

/// A notch: the top corners flare out into the screen edge, the bottom corners are round. Both radii animate, so
/// the blob can grow out of the camera and shrink back into it.
struct NotchShape: InsettableShape {
    var topCornerRadius: CGFloat = 13
    var bottomCornerRadius: CGFloat = 20
    var inset: CGFloat = 0

    var animatableData: AnimatablePair<CGFloat, CGFloat> {
        get { AnimatablePair(topCornerRadius, bottomCornerRadius) }
        set { topCornerRadius = newValue.first; bottomCornerRadius = newValue.second }
    }

    func path(in rect: CGRect) -> Path {
        let r = rect.insetBy(dx: inset, dy: inset)
        let t = min(topCornerRadius, r.width / 4)
        let b = min(bottomCornerRadius, (r.width - 2 * t) / 2, r.height - t)
        var p = Path()
        p.move(to: CGPoint(x: r.minX, y: r.minY))
        p.addQuadCurve(to: CGPoint(x: r.minX + t, y: r.minY + t), control: CGPoint(x: r.minX + t, y: r.minY))
        p.addLine(to: CGPoint(x: r.minX + t, y: r.maxY - b))
        p.addQuadCurve(to: CGPoint(x: r.minX + t + b, y: r.maxY), control: CGPoint(x: r.minX + t, y: r.maxY))
        p.addLine(to: CGPoint(x: r.maxX - t - b, y: r.maxY))
        p.addQuadCurve(to: CGPoint(x: r.maxX - t, y: r.maxY - b), control: CGPoint(x: r.maxX - t, y: r.maxY))
        p.addLine(to: CGPoint(x: r.maxX - t, y: r.minY + t))
        p.addQuadCurve(to: CGPoint(x: r.maxX, y: r.minY), control: CGPoint(x: r.maxX - t, y: r.minY))
        p.closeSubpath()
        return p
    }

    func inset(by amount: CGFloat) -> NotchShape {
        var s = self
        s.inset += amount
        return s
    }
}

/// Live level while listening: four bars that grow with the voice, the outer ones most.
struct LevelMeter: View {
    var level: CGFloat
    var active: Bool = true

    var body: some View {
        HStack(alignment: .center, spacing: 2.5) {
            ForEach(0..<4, id: \.self) { i in
                Capsule()
                    .fill(Color.white.opacity(active ? 0.55 + Double(i) * 0.1 : 0.35))
                    .frame(width: 3, height: Self.height(level: level, index: i))
            }
        }
        .frame(height: 16)
        .animation(.spring(response: 0.14, dampingFraction: 0.82), value: level)
        .accessibilityHidden(true)
    }

    /// Never flat (4 pt), never past 14 pt; louder voice lifts the later bars more.
    static func height(level: CGFloat, index: Int) -> CGFloat {
        max(4, min(14, 4 + max(0, min(1, level)) * CGFloat(index + 1) * 10))
    }
}

/// Working: three small lit dots, the middle one brightest, breathing one after the other.
struct WorkingDots: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: reduceMotion)) { ctx in
            let t = BubbleRendering.frozenTime ?? ctx.date.timeIntervalSinceReferenceDate
            HStack(spacing: 3) {
                ForEach(0..<3, id: \.self) { i in
                    let phase = reduceMotion ? 1 : 0.5 + 0.5 * sin(t * 2 * .pi / 1.2 - Double(i) * 0.7)
                    Circle()
                        .fill(RadialGradient(colors: [.white.opacity(0.98), Color(red: 0.42, green: 0.62, blue: 1).opacity(i == 1 ? 1 : 0.86)],
                                             center: .topLeading, startRadius: 0, endRadius: 5))
                        .frame(width: 5, height: 5)
                        .opacity(0.45 + 0.55 * phase)
                }
            }
        }
        .frame(width: 24, height: 12)
        .accessibilityHidden(true)
    }
}
