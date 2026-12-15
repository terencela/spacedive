// FrameClock: one tick per display refresh for the buddy's motion (120 Hz on ProMotion, 60 Hz elsewhere).
// macOS 14+: NSScreen.displayLink (a CADisplayLink tied to that screen). Older macOS: a Timer at the screen's
// maximumFramesPerSecond. Both run in the .common run-loop modes, so the buddy keeps moving while a menu is
// open or a window is being dragged (event tracking mode), where a default-mode Timer stops.
import AppKit
import QuartzCore

@MainActor
final class FrameClock: NSObject {
    private let tick: (CFTimeInterval) -> Void
    private var link: AnyObject?  // CADisplayLink on macOS 14+ (typed loosely so the file builds for older targets)
    private var timer: Timer?

    /// `tick` gets the time the frame will be shown (CACurrentMediaTime clock).
    init(screen: NSScreen?, tick: @escaping (CFTimeInterval) -> Void) {
        self.tick = tick
        super.init()
        let maxFPS = max(screen?.maximumFramesPerSecond ?? 60, 60)
        if #available(macOS 14.0, *), let screen {
            let l = screen.displayLink(target: self, selector: #selector(step(_:)))
            let fps = Float(maxFPS)
            l.preferredFrameRateRange = CAFrameRateRange(minimum: min(60, fps), maximum: fps, preferred: fps)
            l.add(to: .main, forMode: .common)
            link = l
        } else {
            let t = Timer(timeInterval: 1.0 / Double(maxFPS), repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.tick(CACurrentMediaTime()) }
            }
            t.tolerance = 0
            RunLoop.main.add(t, forMode: .common)
            timer = t
        }
    }

    @available(macOS 14.0, *)
    @objc private func step(_ l: CADisplayLink) {
        tick(l.targetTimestamp)
    }

    /// Must be called when the view goes away: the display link holds on to its target.
    func invalidate() {
        if #available(macOS 14.0, *) { (link as? CADisplayLink)?.invalidate() }
        link = nil
        timer?.invalidate()
        timer = nil
    }
}
