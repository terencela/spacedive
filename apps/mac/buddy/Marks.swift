// Spacedive's own additions to the buddy: on-screen marks (rings, arrows) and captions.
// Own click-through windows, separate from the cursor overlay, so marks stay while the buddy flies.
// All coordinates arrive top-left global (Accessibility/CG space), like "point".
import AppKit
import Combine
import SwiftUI

struct Mark: Identifiable {
    enum Kind { case ring(CGRect), arrow(CGPoint, CGPoint) }
    let id = UUID()
    let kind: Kind
    let label: String?
    let until: Date
}

@MainActor
final class MarksStore: ObservableObject {
    @Published var marks: [Mark] = []
    @Published var caption: String?
    private var captionUntil = Date.distantPast
    private var timer: Timer?

    init() {
        timer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.expire() }
        }
    }

    func ring(_ r: CGRect, label: String?, secs: Double) {
        marks.append(Mark(kind: .ring(r), label: label, until: Date().addingTimeInterval(secs)))
    }

    func arrow(from a: CGPoint, to b: CGPoint, label: String?, secs: Double) {
        marks.append(Mark(kind: .arrow(a, b), label: label, until: Date().addingTimeInterval(secs)))
    }

    func setCaption(_ text: String?, secs: Double) {
        caption = (text?.isEmpty ?? true) ? nil : text
        captionUntil = Date().addingTimeInterval(secs)
    }

    func clear() { marks.removeAll(); caption = nil }

    /// You talk again: the answer caption leaves at once, so the listening bubble is the only text at the top
    /// (both use the same spot; two would stack, one covering the other).
    func yieldToListening() {
        if caption != nil { caption = nil; captionUntil = .distantPast }
    }

    /// Rings and arrows only: the buddy leaving (task over, "hide") takes them along; the answer caption stays.
    func clearMarks() { marks.removeAll() }

    private func expire() {
        let now = Date()
        if marks.contains(where: { $0.until <= now }) { marks.removeAll { $0.until <= now } }
        if caption != nil && captionUntil <= now { caption = nil }
    }
}

/// Top-left global → this screen's SwiftUI space (also top-left).
func localPoint(_ p: CGPoint, on screen: NSScreen) -> CGPoint {
    localPoint(p, screenFrame: screen.frame, primaryHeight: NSScreen.screens.first?.frame.height ?? screen.frame.height)
}

struct MarksView: View {
    @ObservedObject var store: MarksStore
    let screen: NSScreen
    private let blue = DS.Colors.overlayCursorBlue

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.clear
            ForEach(store.marks) { m in
                switch m.kind {
                case .ring(let r):
                    let o = localPoint(r.origin, on: screen)
                    RingView(color: blue)
                        .frame(width: r.width + 12, height: r.height + 12)
                        .position(x: o.x + r.width / 2, y: o.y + r.height / 2)
                        .transition(.opacity)
                    if let label = m.label, !label.isEmpty {
                        RingLabel(text: label)
                            .position(x: min(max(o.x + r.width / 2, 120), screen.frame.width - 120),
                                      y: o.y + r.height + 26 > screen.frame.height - 30 ? o.y - 22 : o.y + r.height + 26)
                            .transition(.opacity)
                    }
                case .arrow(let a, let b):
                    ArrowShape(from: localPoint(a, on: screen), to: localPoint(b, on: screen))
                        .stroke(blue, style: StrokeStyle(lineWidth: 3, lineCap: .round, lineJoin: .round))
                        .shadow(color: blue.opacity(0.35), radius: 6)
                        .transition(.opacity)
                }
            }
            if let text = store.caption, isMainScreen {
                VStack {
                    CaptionPill(text: text)  // same surface and spot as the listening bubble (Bubble.swift): top centre
                        .padding(.top, screen.frame.maxY - screen.visibleFrame.maxY + 10)
                    Spacer()
                }
                .frame(maxWidth: .infinity)
                .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.2), value: store.marks.map(\.id))
        .animation(.easeOut(duration: 0.15), value: store.caption)
    }

    private var isMainScreen: Bool { screen == (NSScreen.main ?? NSScreen.screens.first) }
}

/// The step's few words next to its ring (the caption at the top says the same; this is where the eye is).
private struct RingLabel: View {
    let text: String
    var body: some View {
        Text(text)
            .font(.system(size: 13, weight: .medium))
            .foregroundStyle(.white)
            .lineLimit(1)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: SD.Radius.button, style: .continuous).fill(Color.black.opacity(0.78)))
            .fixedSize()
    }
}

private struct RingView: View {
    let color: Color
    @State private var settled = false
    var body: some View {
        RoundedRectangle(cornerRadius: 10, style: .continuous)
            .stroke(color, lineWidth: 3)
            .shadow(color: color.opacity(0.45), radius: 8)
            .scaleEffect(settled ? 1 : 1.12)
            .opacity(settled ? 1 : 0)
            .onAppear { withAnimation(.spring(response: 0.35, dampingFraction: 0.75)) { settled = true } }
    }
}

struct ArrowShape: Shape {
    let from: CGPoint
    let to: CGPoint
    func path(in _: CGRect) -> Path {
        var p = Path()
        p.move(to: from)
        p.addLine(to: to)
        let angle = atan2(to.y - from.y, to.x - from.x)
        let head: CGFloat = 16
        for side in [-1.0, 1.0] {
            let a = angle + .pi + side * .pi / 7
            p.move(to: to)
            p.addLine(to: CGPoint(x: to.x + head * cos(a), y: to.y + head * sin(a)))
        }
        return p
    }
}

@MainActor
final class MarksWindows {
    private var windows: [OverlayWindow] = []
    private var frames: [CGRect] = []
    private var observer: NSObjectProtocol?
    let store = MarksStore()

    /// One click-through window per display. Rebuilt when displays are added, removed or rearranged: windows made
    /// for the old layout would draw rings on the wrong display, or not at all on a new one.
    func ensure() {
        if observer == nil {
            observer = NotificationCenter.default.addObserver(
                forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
            ) { [weak self] _ in MainActor.assumeIsolated { self?.rebuildIfNeeded() } }
        }
        rebuildIfNeeded()
    }

    private func rebuildIfNeeded() {
        let now = NSScreen.screens.map(\.frame)
        if !windows.isEmpty && now == frames { return }
        for w in windows { w.orderOut(nil); w.contentView = nil }
        windows.removeAll()
        frames = now
        for screen in NSScreen.screens {
            let w = OverlayWindow(screen: screen)
            let host = PanelHosting.make(MarksView(store: store, screen: screen))
            host.frame = NSRect(origin: .zero, size: screen.frame.size)  // window-local, not the global frame
            w.contentView = host
            w.orderFrontRegardless()
            windows.append(w)
        }
    }
}


/// One JSON event to Python on stdout.
func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: data, encoding: .utf8) else { return }
    print(s)
    fflush(stdout)
}
