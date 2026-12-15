// Third-party code under the MIT License. Copyright notice and license: THIRD-PARTY-NOTICES.md.
//
// Circle-select: while the talk key is held, draw a loop around something with the pointer; on release
// Spacedive gets that region as context ({"event":"circle",…}). Sample, resample every 4 pt, light
// moving-average smooth; the loop closes when the head comes back within 36 pt after 140 pt of path; the region
// is the padded bounding box. The pointer is read on the overlay's display frame, so circle-select needs no
// Accessibility or Input Monitoring permission and never swallows clicks; only a closed loop counts, so moving
// the mouse while talking never sends a stray region.
import CoreGraphics
import SwiftUI

struct CircleSelect: Equatable {
    static let sampleMinDistance: CGFloat = 3
    static let resampleSpacing: CGFloat = 4
    static let smoothRadius = 2
    static let minimumPointCount = 8
    static let closeLoopDistance: CGFloat = 36
    static let closeLoopMinPathLength: CGFloat = 140
    static let minimumSide: CGFloat = 24
    static let padding: CGFloat = 18
    /// A long hold with a wandering pointer: keep only the newest samples.
    static let maxPoints = 1200

    struct Region: Equatable {
        var rect: CGRect  // global top-left points, padded, clipped to its screen
        var points: Int
        var length: CGFloat
    }

    private(set) var points: [CGPoint] = []
    /// Set once the stroke closed into a loop; the trail freezes there.
    private(set) var closedAt: Int?

    var isClosed: Bool { closedAt != nil }

    mutating func append(_ p: CGPoint) {
        guard closedAt == nil else { return }
        if let last = points.last, hypot(p.x - last.x, p.y - last.y) < Self.sampleMinDistance { return }
        points.append(p)
        if points.count > Self.maxPoints { points.removeFirst(points.count - Self.maxPoints) }
        // Only the recent part of the path can close a loop (a loop drawn after some wandering still counts).
        if Self.closesLoop(Array(points.suffix(400))) { closedAt = points.count }
    }

    /// The smoothed stroke for drawing.
    var smoothed: [CGPoint] { Self.normalized(points) }

    /// The region when the stroke is a closed loop, else nil.
    func seal(screens: [CGRect]) -> Region? {
        let path = Self.normalized(Array(points.suffix(400)))
        guard isClosed || Self.closesLoop(path) else { return nil }
        let loop = Self.loopPart(of: path)
        guard loop.count >= Self.minimumPointCount, var b = Self.bounds(loop) else { return nil }
        if b.width < Self.minimumSide { b = b.insetBy(dx: -(Self.minimumSide - b.width) / 2, dy: 0) }
        if b.height < Self.minimumSide { b = b.insetBy(dx: 0, dy: -(Self.minimumSide - b.height) / 2) }
        b = b.insetBy(dx: -Self.padding, dy: -Self.padding)
        let centre = CGPoint(x: b.midX, y: b.midY)
        if let screen = screens.first(where: { $0.contains(centre) }) ?? screens.first {
            b = b.intersection(screen)
        }
        guard b.width >= Self.minimumSide, b.height >= Self.minimumSide else { return nil }
        return Region(rect: b.integral, points: loop.count, length: Self.length(loop))
    }

    // MARK: Geometry

    static func closesLoop(_ raw: [CGPoint]) -> Bool {
        let pts = raw.count > 2 ? normalized(raw) : raw
        guard pts.count >= minimumPointCount, let last = pts.last else { return false }
        // Walk back from the head: the loop closes when the head returns near a point at least 140 pt of path ago.
        var walked: CGFloat = 0
        var i = pts.count - 1
        while i > 0 {
            walked += hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y)
            i -= 1
            if walked >= closeLoopMinPathLength, hypot(last.x - pts[i].x, last.y - pts[i].y) <= closeLoopDistance {
                return true
            }
        }
        return false
    }

    /// The part of the path that forms the loop (from where the head came back to, to the head).
    static func loopPart(of pts: [CGPoint]) -> [CGPoint] {
        guard let last = pts.last, pts.count >= minimumPointCount else { return pts }
        var walked: CGFloat = 0
        var best = 0
        var i = pts.count - 1
        while i > 0 {
            walked += hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y)
            i -= 1
            if walked >= closeLoopMinPathLength, hypot(last.x - pts[i].x, last.y - pts[i].y) <= closeLoopDistance {
                best = i
            }
        }
        return Array(pts[best...])
    }

    static func length(_ pts: [CGPoint]) -> CGFloat {
        guard pts.count >= 2 else { return 0 }
        var total: CGFloat = 0
        for i in 1..<pts.count {
            let dx: CGFloat = pts[i].x - pts[i - 1].x
            let dy: CGFloat = pts[i].y - pts[i - 1].y
            total += hypot(dx, dy)
        }
        return total
    }

    static func bounds(_ pts: [CGPoint]) -> CGRect? {
        guard let minX = pts.map(\.x).min(), let maxX = pts.map(\.x).max(),
              let minY = pts.map(\.y).min(), let maxY = pts.map(\.y).max() else { return nil }
        return CGRect(x: minX, y: minY, width: maxX - minX, height: maxY - minY)
    }

    /// Even spacing, then a light weighted moving average (end points stay put).
    static func normalized(_ raw: [CGPoint]) -> [CGPoint] {
        guard raw.count >= 2 else { return raw }
        return smooth(resample(raw, spacing: resampleSpacing), radius: smoothRadius)
    }

    static func resample(_ pts: [CGPoint], spacing: CGFloat) -> [CGPoint] {
        guard pts.count >= 2, spacing > 0 else { return pts }
        var out: [CGPoint] = [pts[0]]
        var carry: CGFloat = 0  // path walked since the last emitted point
        for i in 1..<pts.count {
            var a = pts[i - 1]
            let b = pts[i]
            var seg = hypot(b.x - a.x, b.y - a.y)
            while carry + seg >= spacing, seg > 0 {
                let t = (spacing - carry) / seg
                let p = CGPoint(x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t)
                out.append(p)
                a = p
                seg = hypot(b.x - a.x, b.y - a.y)
                carry = 0
            }
            carry += seg
        }
        if let last = pts.last, out.last != last { out.append(last) }
        return out
    }

    static func smooth(_ pts: [CGPoint], radius: Int) -> [CGPoint] {
        guard pts.count > 2, radius > 0 else { return pts }
        return pts.indices.map { i in
            if i == 0 || i == pts.count - 1 { return pts[i] }
            var sx: CGFloat = 0, sy: CGFloat = 0, sw: CGFloat = 0
            for j in max(0, i - radius)...min(pts.count - 1, i + radius) {
                let w = CGFloat(radius + 1 - abs(j - i))
                sx += pts[j].x * w
                sy += pts[j].y * w
                sw += w
            }
            return CGPoint(x: sx / sw, y: sy / sw)
        }
    }
}

// MARK: - Drawing

/// The live stroke: a comet tail, oldest part faint and thin, head bright and thicker, with a dot at the head.
/// Drawn in one Canvas pass.
struct CircleTrailView: View {
    let points: [CGPoint]  // local to this screen
    let color: Color
    var closed = false

    var body: some View {
        Canvas { ctx, _ in
            guard points.count >= 2 else { return }
            let n = points.count
            let band = 3
            var start = 0
            while start < n - 1 {
                let end = min(n - 1, start + band)
                let k = Double(start + end) / 2 / Double(n - 1)
                var p = Path()
                p.move(to: points[start])
                for i in (start + 1)...end { p.addLine(to: points[i]) }
                let opacity = closed ? 0.9 : 0.08 + (0.95 - 0.08) * k
                let width = closed ? 3.2 : 2.2 + (5.0 - 2.2) * CGFloat(k)
                ctx.stroke(p, with: .color(color.opacity(opacity)),
                           style: StrokeStyle(lineWidth: width, lineCap: .round, lineJoin: .round))
                start = end
            }
            if !closed, let head = points.last {
                ctx.fill(Path(ellipseIn: CGRect(x: head.x - 4, y: head.y - 4, width: 8, height: 8)), with: .color(color.opacity(0.95)))
            }
        }
        .shadow(color: color.opacity(0.45), radius: 4)
        .allowsHitTesting(false)
    }
}

/// The sealed region: a soft tinted rounded rectangle with a glowing outline.
struct CircleRegionView: View {
    let rect: CGRect  // local to this screen
    let color: Color

    var body: some View {
        RoundedRectangle(cornerRadius: 10, style: .continuous)
            .fill(color.opacity(0.06))
            .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(color.opacity(0.92), lineWidth: 2.4))
            .shadow(color: color.opacity(0.55), radius: 8)
            .frame(width: max(1, rect.width), height: max(1, rect.height))
            .position(x: rect.midX, y: rect.midY)
            .allowsHitTesting(false)
            .transition(.opacity.combined(with: .scale(scale: 0.98)))
    }
}
