// Screen geometry for marks and pointing, free of AppKit so it can be compiled and checked on its own
// (tests/test_guide.py and tests/test_buddy_panels.py build this file with a small driver).
// Spacedive sends top-left global points (Accessibility / CG space: y grows down from the top of the primary
// display). AppKit uses bottom-left global points (y grows up from the bottom of the primary display).
// Both are in points, never pixels: Retina scale needs no conversion.
import CoreGraphics

/// Top-left global → AppKit global (bottom-left origin of the primary display).
func appKitPoint(topLeft p: CGPoint, primaryHeight: CGFloat) -> CGPoint {
    CGPoint(x: p.x, y: primaryHeight - p.y)
}

/// Top-left global → the top-left local space of one display (`screenFrame` is that display's AppKit frame).
func localPoint(_ p: CGPoint, screenFrame: CGRect, primaryHeight: CGFloat) -> CGPoint {
    let top = primaryHeight - screenFrame.maxY  // that display's top edge in top-left global space
    return CGPoint(x: p.x - screenFrame.minX, y: p.y - top)
}

/// Index of the display (AppKit frames, primary first) that holds a top-left global point; the nearest one when
/// the point is in a gap between displays or just off an edge (a control half off-screen still gets its ring).
func displayIndex(topLeft p: CGPoint, frames: [CGRect], primaryHeight: CGFloat) -> Int {
    guard !frames.isEmpty else { return 0 }
    let q = appKitPoint(topLeft: p, primaryHeight: primaryHeight)
    if let i = frames.firstIndex(where: { $0.contains(q) }) { return i }
    func dist(_ r: CGRect) -> CGFloat {
        let dx = max(r.minX - q.x, 0, q.x - r.maxX)
        let dy = max(r.minY - q.y, 0, q.y - r.maxY)
        return dx * dx + dy * dy
    }
    return frames.indices.min(by: { dist(frames[$0]) < dist(frames[$1]) }) ?? 0
}

/// Whether a top-left global rect touches a display: only those displays draw it.
func rectTouches(_ r: CGRect, screenFrame: CGRect, primaryHeight: CGFloat) -> Bool {
    let o = localPoint(r.origin, screenFrame: screenFrame, primaryHeight: primaryHeight)
    return CGRect(origin: o, size: r.size).intersects(CGRect(origin: .zero, size: screenFrame.size))
}

/// A window frame on whole device pixels (`scale` = backingScaleFactor), so the window server never rounds it during
/// layout. Origin rounds to the nearest pixel; size rounds up (text is never clipped). Bad input gives a finite frame.
func pixelAligned(_ r: CGRect, scale: CGFloat) -> CGRect {
    let s: CGFloat = scale.isFinite && scale >= 1 ? scale : 1
    func fin(_ v: CGFloat) -> CGFloat { v.isFinite ? v : 0 }
    let x = (fin(r.origin.x) * s).rounded() / s
    let y = (fin(r.origin.y) * s).rounded() / s
    let w = max(1, (fin(r.size.width) * s).rounded(.up) / s)
    let h = max(1, (fin(r.size.height) * s).rounded(.up) / s)
    return CGRect(x: x, y: y, width: w, height: h)
}

/// Whether the display layout differs from the one windows were built for (added, removed, moved or reordered).
func screensChanged(_ old: [CGRect], _ new: [CGRect]) -> Bool { old != new }

/// The menu-bar panel's frame (AppKit, bottom-left): never taller than the visible screen minus `margin`, and kept
/// inside it. The top edge stays where it was asked for whenever it fits.
func panelFrame(_ f: CGRect, visible v: CGRect, margin: CGFloat = 48) -> CGRect {
    guard !v.isEmpty, !v.isNull else { return f }
    let h = min(f.height, max(1, v.height - margin))
    let w = min(f.width, v.width)
    let top = min(f.maxY, v.maxY)
    let y = max(top - h, v.minY)
    let x = min(max(f.minX, v.minX), v.maxX - w)
    return CGRect(x: x, y: y, width: w, height: h)
}

/// Where the companion's pill goes (local, top-left space of one screen): centred under the arrow tip `c`; above it
/// when there is no room below; always `margin` inside the screen. It never covers `avoid` (the control the arrow is
/// about to use): then above, else below, else right of it, else left of it.
func pillPlacement(below c: CGPoint, pill: CGSize, screen: CGSize, avoid: CGRect?, gap: CGFloat, margin m: CGFloat = 8) -> CGPoint {
    let w = max(pill.width, 1), h = max(pill.height, 1)
    func clamp(_ p: CGPoint) -> CGPoint {
        CGPoint(x: min(max(p.x, w / 2 + m), max(w / 2 + m, screen.width - w / 2 - m)),
                y: min(max(p.y, h / 2 + m), max(h / 2 + m, screen.height - h / 2 - m)))
    }
    func box(_ p: CGPoint) -> CGRect { CGRect(x: p.x - w / 2, y: p.y - h / 2, width: w, height: h) }
    let below = clamp(CGPoint(x: c.x, y: c.y + gap + h / 2))
    let above = clamp(CGPoint(x: c.x, y: c.y - gap - h / 2 - 6))
    let first = below.y - h / 2 < c.y + gap / 2 ? above : below  // no room below: above
    guard let g = avoid, !g.isNull, !g.isEmpty else { return first }
    for p in [first, first == below ? above : below] where !box(p).intersects(g) { return p }
    let right = clamp(CGPoint(x: g.maxX + 8 + w / 2, y: g.midY))
    return box(right).intersects(g) ? clamp(CGPoint(x: g.minX - 8 - w / 2, y: g.midY)) : right
}
