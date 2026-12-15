// Screen geometry for marks and pointing, free of AppKit so it can be compiled and checked on its own
// (tests/test_pointer_fixes.py builds this file with a small driver).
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
