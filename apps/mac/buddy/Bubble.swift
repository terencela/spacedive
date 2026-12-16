// Spacedive's listening bubble and working bar: one black notch hanging from the top edge of the active screen,
// wrapped around the camera on a MacBook (Notch.swift has the geometry and the shape).
//
//   listen_start → partial / level …  glowing orb (audio-reactive, breathes without a level) + live transcript +
//                                     level meter
//   listen_end → working(text)        the same pill morphs into a status bar: what it does now, shimmer, × stop,
//                                     "Working 0h 01m" after 10 s
//   done / error / dismiss            check mark (brief), short red-tinted message, or just away
//   type (or the shortcut, or a click on the working bar)
//                                     a text field in the same pill: Enter sends {"event":"typed","text":…} (a new
//                                     command, or a correction while a task runs), Esc or a click elsewhere closes it.
//                                     It takes the keyboard only then; {"event":"typing","on":…} tells Python.
//
// Answers are not shown here: they arrive as the caption (Marks.swift), which uses the same surface (PillSurface).
// Driven by JSON lines from spacedive/pointer/buddy.py; the × emits {"event":"stop"} on stdout.
import AppKit
import Combine
import SwiftUI

enum BubblePhase: Equatable {
    case hidden, listening, working, done, error, stopped, typing
}

@MainActor
final class BubbleStore: ObservableObject {
    @Published private(set) var phase: BubblePhase = .hidden
    @Published var transcript = ""
    @Published var status = ""
    @Published var message = ""
    @Published var level: CGFloat = 0
    /// The screen it shows on: the camera area to wrap (Notch.swift).
    @Published var notch: NotchMetrics = .none
    @Published var hasLevel = false
    @Published var startedAt = Date()
    /// Window hook: called on every phase change (show, hide, click-through).
    var onPhase: ((BubblePhase) -> Void)?
    var onStop: (() -> Void)?
    /// Enter in the text field.
    var onTyped: ((String) -> Void)?
    @Published var draft = ""
    /// Where the field goes back to: the working bar of a task still running, or away.
    @Published private(set) var typingOverTask = false

    private var pendingStatus: String?
    private var pendingIsTask = false
    private var later: DispatchWorkItem?

    private func set(_ p: BubblePhase) {
        if phase == p { return }
        phase = p
        onPhase?(p)
    }

    private func after(_ secs: Double, _ body: @escaping @MainActor () -> Void) {
        later?.cancel()
        let w = DispatchWorkItem { MainActor.assumeIsolated { body() } }
        later = w
        DispatchQueue.main.asyncAfter(deadline: .now() + secs, execute: w)
    }

    private func cancelLater() { later?.cancel(); later = nil }

    // MARK: messages from Python

    func listenStart() {
        // Talking while the field is open: voice wins, the field closes (what was typed stays unsent).
        if phase == .typing { draft = ""; typingOverTask = false }
        cancelLater()
        transcript = ""
        level = 0
        hasLevel = false
        pendingStatus = nil
        pendingIsTask = false
        set(.listening)
    }

    func partial(_ text: String) {
        if phase != .listening { listenStart() }
        transcript = text
    }

    func setLevel(_ v: Double) {
        guard phase == .listening else { return }
        hasLevel = true
        level = CGFloat(max(0, min(1, v)))
    }

    func listenEnd() {
        guard phase == .listening else { return }
        if let s = pendingStatus {
            let task = pendingIsTask
            pendingStatus = nil
            pendingIsTask = false
            showWorking(s, task: task)
            return
        }
        // Python sends working within milliseconds; if nothing follows, leave quietly.
        hasLevel = false
        level = 0
        after(0.7) { [weak self] in
            guard let self, self.phase == .listening else { return }
            self.set(.hidden)
        }
    }

    /// task=false: released but nothing started yet (it may never), so it leaves by itself after 15 s.
    func working(_ text: String, task: Bool) {
        if phase == .typing {  // the field stays; the bar behind it shows this when the field closes
            if !text.isEmpty { status = text }
            if task { typingOverTask = true }
            return
        }
        if phase == .listening {  // a task started mid-sentence: keep listening, show it on release
            pendingStatus = text.isEmpty ? pendingStatus : text
            pendingIsTask = pendingIsTask || task
            return
        }
        showWorking(text, task: task)
    }

    private func showWorking(_ text: String, task: Bool) {
        cancelLater()
        if phase != .working { startedAt = Date() }
        status = text.isEmpty ? (status.isEmpty || phase != .working ? defaultStatus : status) : text
        set(.working)
        if !task {
            after(15) { [weak self] in self?.dismiss() }
        }
    }

    func workingClear() {
        pendingStatus = nil
        pendingIsTask = false
    }

    func done(_ text: String) {
        if phase == .typing { typingOverTask = false; return }  // never close a field the user is typing in
        guard phase == .working || phase == .listening else { return }
        cancelLater()
        message = text.isEmpty ? doneWord : text
        set(.done)
        after(1.1) { [weak self] in self?.dismiss() }
    }

    func error(_ text: String) {
        if phase == .typing { typingOverTask = false; return }
        cancelLater()
        message = text.isEmpty ? errorWord : text
        set(.error)
        after(readingSeconds(message)) { [weak self] in self?.dismiss() }
    }

    func dismiss() {
        if phase == .typing { typingOverTask = false; return }
        cancelLater()
        set(.hidden)
    }

    // MARK: typing

    /// Shortcut, menu bar item or a click on the working bar. Not while the talk key is held.
    func beginTyping() {
        guard phase != .typing, phase != .listening else { return }
        cancelLater()
        typingOverTask = phase == .working
        draft = ""
        set(.typing)
    }

    func submitTyped() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { cancelTyping(); return }
        draft = ""
        onTyped?(text)
        // Python answers within milliseconds with the bar's real line (begin / redirected); until then, the text.
        let overTask = typingOverTask
        typingOverTask = false
        status = text
        if !overTask { startedAt = Date() }
        set(.working)
        if !overTask { after(15) { [weak self] in self?.dismiss() } }
    }

    func cancelTyping() {
        guard phase == .typing else { return }
        draft = ""
        let back: BubblePhase = typingOverTask ? .working : .hidden
        typingOverTask = false
        set(back)
    }

    /// The caption (an answer) takes the same spot: the bar steps aside at once.
    func yieldToCaption() {
        if phase == .working || phase == .done { dismiss() }
    }

    func stopTapped() {
        guard phase == .working else { return }
        onStop?()
        cancelLater()
        message = stoppedWord
        set(.stopped)
        after(1.0) { [weak self] in self?.dismiss() }
    }

    // Snapshot/test hook: jump straight to a phase.
    func preview(_ p: BubblePhase) { set(p) }

    var german: Bool { Locale.preferredLanguages.first?.hasPrefix("de") ?? false }
    var defaultStatus: String { german ? "Einen Moment" : "One moment" }
    var doneWord: String { german ? "Erledigt" : "Done" }
    var errorWord: String { german ? "Das hat nicht geklappt" : "That didn’t work" }
    var stoppedWord: String { german ? "Gestoppt" : "Stopped" }
    var listeningWord: String { german ? "Ich höre zu" : "Listening" }
    var workingWord: String { german ? "Arbeitet" : "Working" }
    var typePrompt: String {
        typingOverTask ? (german ? "Ändern oder ergänzen" : "Change or add to the task")
                       : (german ? "Was soll ich tun?" : "What should I do?")
    }
}

// MARK: - Surface shared with the caption

/// One material for every Spacedive surface on screen: Liquid Glass on macOS 26, a HUD-like material before.
struct PillSurface<S: InsettableShape>: ViewModifier {
    let shape: S
    var tint: Color? = nil
    @Environment(\.colorScheme) private var scheme

    func body(content: Content) -> some View {
        content
            .background {
                ZStack {
                    if #available(macOS 26.0, *), !BubbleRendering.flatMaterial {
                        Color.clear.glassEffect(.regular, in: shape)
                    } else {
                        shape.fill(.regularMaterial)
                    }
                    if let tint { shape.fill(tint) }
                    shape.strokeBorder(Color.white.opacity(scheme == .dark ? 0.12 : 0.5), lineWidth: 0.5)
                }
                .shadow(color: .black.opacity(scheme == .dark ? 0.35 : 0.14), radius: 18, y: 8)
                .shadow(color: .black.opacity(0.08), radius: 2, y: 1)
            }
    }
}

extension View {
    func pillSurface<S: InsettableShape>(_ shape: S, tint: Color? = nil) -> some View {
        modifier(PillSurface(shape: shape, tint: tint))
    }
}

enum BubbleRendering {
    /// Offscreen snapshots: ImageRenderer cannot draw Liquid Glass, so the harness uses the material.
    nonisolated(unsafe) static var flatMaterial = false
    /// Snapshots draw one still frame at this time offset (orb rotation/breathing).
    nonisolated(unsafe) static var frozenTime: Double? = nil
}

// MARK: - Orb

struct OrbView: View {
    var level: CGFloat
    var hasLevel: Bool
    var size: CGFloat
    var busy: Bool

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// Space blue into violet and back (Design.swift); no off-brand pink.
    private static let colors: [Color] = [SD.sky, SD.blue, SD.blueDeep, SD.violet, SD.sky]

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60, paused: reduceMotion && !busy)) { ctx in
            let t = BubbleRendering.frozenTime ?? ctx.date.timeIntervalSinceReferenceDate
            let breath = 0.5 + 0.5 * sin(t * 2 * .pi / 3.4)
            let energy = hasLevel ? level : (busy ? 0.25 : CGFloat(breath) * 0.35)
            let spin = Angle.degrees((t * (busy ? 160 : 36)).truncatingRemainder(dividingBy: 360))
            ZStack {
                // Glow: the same colours, blurred, grows with the voice.
                Circle()
                    .fill(AngularGradient(colors: Self.colors, center: .center, angle: spin))
                    .frame(width: size, height: size)
                    .scaleEffect(1.05 + energy * 0.55)
                    .blur(radius: size * 0.32)
                    .opacity(0.35 + Double(energy) * 0.45)
                Circle()
                    .fill(AngularGradient(colors: Self.colors, center: .center, angle: spin))
                    .overlay {
                        // A soft inner light so it reads as a sphere, not a flat disc.
                        Circle().fill(RadialGradient(colors: [.white.opacity(0.75), .white.opacity(0)],
                                                     center: UnitPoint(x: 0.34, y: 0.28),
                                                     startRadius: 0, endRadius: size * 0.55))
                    }
                    .overlay {
                        Circle().strokeBorder(Color.white.opacity(0.35), lineWidth: 0.5)
                    }
                    .frame(width: size, height: size)
                    .scaleEffect(1 + energy * 0.12)
            }
            .animation(.spring(response: 0.16, dampingFraction: 0.9), value: level)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

// MARK: - Shimmer for the working line

private struct Shimmer: ViewModifier {
    var active: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func body(content: Content) -> some View {
        if !active || reduceMotion {
            content
        } else {
            content.overlay {
                TimelineView(.animation(minimumInterval: 1.0 / 30)) { ctx in
                    let t = BubbleRendering.frozenTime ?? ctx.date.timeIntervalSinceReferenceDate
                    let x = CGFloat((t / 1.8).truncatingRemainder(dividingBy: 1)) * 2.4 - 0.7
                    LinearGradient(stops: [.init(color: .white.opacity(0), location: 0),
                                           .init(color: .white.opacity(0.55), location: 0.5),
                                           .init(color: .white.opacity(0), location: 1)],
                                   startPoint: UnitPoint(x: x - 0.25, y: 0.5), endPoint: UnitPoint(x: x + 0.25, y: 0.5))
                        .blendMode(.plusLighter)
                }
                .mask(content)
                .allowsHitTesting(false)
            }
        }
    }
}

// MARK: - The pill

struct StopButton: View {
    var action: () -> Void
    @State private var hover = false

    var body: some View {
        Button(action: action) {
            Image(systemName: "xmark")
                .font(.system(size: 10, weight: .bold))
                .foregroundStyle(.secondary)
                .frame(width: 24, height: 24)
                .background(Circle().fill(Color.primary.opacity(hover ? 0.14 : 0.08)))
                .contentShape(Circle())
        }
        .buttonStyle(PressScale())
        .onHover { hover = $0 }
        .help("Stop")
        .accessibilityLabel("Stop")
    }
}

struct PressScale: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? 0.9 : 1)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

func workingClock(_ secs: Int) -> String {
    String(format: "%dh %02dm", secs / 3600, (secs % 3600) / 60)
}

/// The pill: a black notch hanging from the top edge (around the camera on a MacBook). One row under the camera:
/// listening (orb, live transcript, level meter), working (dots, what it does now, timer, ×), the text field,
/// done / error / stopped.
struct BubblePill: View {
    @ObservedObject var store: BubbleStore
    @Namespace private var ns

    static let top: CGFloat = 13     // flare into the screen edge
    static let bottom: CGFloat = 20  // round lower corners
    static let rowHeight: CGFloat = 38

    var body: some View {
        VStack(spacing: 0) {
            Color.clear.frame(width: 1, height: store.notch.band)  // the camera sits here; content starts below it
            HStack(spacing: 10) {
                leading
                    .frame(width: 22, height: 22)
                content
                trailing
            }
            .padding(.leading, Self.top + 10)
            .padding(.trailing, Self.top + (store.phase == .working ? 6 : 14))
            .padding(.top, store.notch.band > 0 ? 0 : 4)  // no camera: a little air under the screen edge
            .padding(.bottom, store.phase == .typing ? 8 : 2)
            .frame(minHeight: Self.rowHeight)
        }
        .frame(minWidth: minWidth)
        .background {
            ZStack {
                NotchShape(topCornerRadius: Self.top, bottomCornerRadius: Self.bottom).fill(Color.black)
                if store.phase == .error {
                    NotchShape(topCornerRadius: Self.top, bottomCornerRadius: Self.bottom).fill(SD.red.opacity(0.22))
                }
            }
            .shadow(color: .black.opacity(0.28), radius: 14, y: 6)
        }
        .environment(\.colorScheme, .dark)  // white on black, whatever the system look
        .animation(.spring(response: 0.32, dampingFraction: 1), value: store.transcript)
        .animation(.spring(response: 0.42, dampingFraction: 0.86), value: store.phase)
    }

    /// Always wider than the camera, so pill and notch read as one shape.
    private var minWidth: CGFloat {
        let camera = store.notch.hasNotch ? store.notch.notchWidth + 2 * Self.top + 64 : 0
        return max(camera, store.phase == .typing ? 520 : 0)  // the field opens wide, like a search box
    }

    @ViewBuilder private var leading: some View {
        switch store.phase {
        case .listening, .hidden:
            OrbView(level: store.level, hasLevel: store.hasLevel, size: 20, busy: false)
                .matchedGeometryEffect(id: "orb", in: ns)
        case .typing:
            OrbView(level: 0, hasLevel: false, size: 16, busy: false)
                .matchedGeometryEffect(id: "orb", in: ns)
        case .working:
            WorkingDots()
                .transition(.opacity)
        case .done:
            Image(systemName: "checkmark.circle.fill")
                .font(.system(size: 19, weight: .medium))
                .symbolRenderingMode(.palette)
                .foregroundStyle(.white, SD.green)
                .transition(.scale(scale: 0.6).combined(with: .opacity))
        case .error:
            Image(systemName: "exclamationmark.circle.fill")
                .font(.system(size: 19, weight: .medium))
                .symbolRenderingMode(.palette)
                .foregroundStyle(.white, SD.red)
                .transition(.scale(scale: 0.6).combined(with: .opacity))
        case .stopped:
            Image(systemName: "stop.circle.fill")
                .font(.system(size: 19, weight: .medium))
                .foregroundStyle(.secondary)
                .transition(.scale(scale: 0.6).combined(with: .opacity))
        }
    }

    @ViewBuilder private var content: some View {
        switch store.phase {
        case .listening, .hidden:
            Group {
                if store.transcript.isEmpty {
                    Text(store.listeningWord).foregroundStyle(.secondary)
                } else {
                    Text(store.transcript).foregroundStyle(.primary)
                }
            }
            .font(SD.Font.pill)
            .lineLimit(1)
            .truncationMode(.head)  // the newest words stay visible
            .transition(.opacity)
        case .working:
            Text(store.status)
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(.primary)
                .lineLimit(1)
                .truncationMode(.tail)
                .modifier(Shimmer(active: true))
                .contentShape(Rectangle())
                .onTapGesture { store.beginTyping() }  // click the bar to type a correction
                .help(store.typePrompt)
                .transition(.opacity)
        case .typing:
            TypeField(store: store)
                .transition(.opacity)
        case .done, .error, .stopped:
            Text(store.message)
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(.primary)
                .lineLimit(1)
                .truncationMode(.tail)
                .transition(.opacity)
        }
    }

    @ViewBuilder private var trailing: some View {
        switch store.phase {
        case .listening:
            LevelMeter(level: store.level, active: store.hasLevel)
                .transition(.opacity)
        case .working:
            TimelineView(.periodic(from: store.startedAt, by: 1)) { ctx in
                let elapsed = BubbleRendering.frozenTime != nil ? BubbleClock.previewElapsed : ctx.date.timeIntervalSince(store.startedAt)
                let secs = Int(elapsed.rounded(.down))
                HStack(spacing: 10) {
                    if secs >= 10 {
                        Text("\(store.workingWord) \(workingClock(secs))")
                            .font(.system(size: 12).monospacedDigit())
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .fixedSize()
                            .transition(.opacity)
                    }
                    StopButton { store.stopTapped() }
                }
            }
            .transition(.scale(scale: 0.8).combined(with: .opacity))
        default:
            EmptyView()
        }
    }
}

/// The text field under the notch: a quiet rounded well, a send arrow that lights up once there is text.
/// Enter sends, Esc closes; focused when it appears.
struct TypeField: View {
    @ObservedObject var store: BubbleStore
    @FocusState private var focused: Bool

    private var empty: Bool { store.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    var body: some View {
        HStack(spacing: 8) {
            if BubbleRendering.frozenTime != nil {
                // Snapshots: ImageRenderer cannot draw a text field, so draw what it would show.
                Text(store.draft.isEmpty ? store.typePrompt : store.draft)
                    .foregroundStyle(store.draft.isEmpty ? .secondary : .primary)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                TextField("", text: $store.draft, prompt: Text(store.typePrompt).foregroundStyle(.secondary))
                    .textFieldStyle(.plain)
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    .focused($focused)
                    .onSubmit { store.submitTyped() }
                    .onExitCommand { store.cancelTyping() }  // Esc
                    .onAppear { DispatchQueue.main.async { focused = true } }
                    .accessibilityLabel(store.typePrompt)
            }
            Button { store.submitTyped() } label: {
                Image(systemName: "arrow.up.circle.fill")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(empty ? Color.white.opacity(0.25) : Color.white)
            }
            .buttonStyle(PressScale())
            .disabled(empty)
            .help(store.german ? "Senden" : "Send")
            .accessibilityLabel(store.german ? "Senden" : "Send")
        }
        .font(.system(size: 14, weight: .medium))
        .padding(.leading, 12)
        .padding(.trailing, 6)
        .padding(.vertical, 6)
        .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Color.white.opacity(0.10), lineWidth: 1))
        .frame(maxWidth: .infinity)
    }
}

enum BubbleClock {
    /// Snapshots: elapsed seconds shown by the working timer.
    nonisolated(unsafe) static var previewElapsed: Double = 0
}

/// The pill inside its (larger, transparent) window: flush with the top edge, growing out of it and back.
struct BubbleRoot: View {
    @ObservedObject var store: BubbleStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var onPillFrame: ((CGRect) -> Void)? = nil

    var body: some View {
        VStack(spacing: 0) {
            if store.phase != .hidden {
                BubblePill(store: store)
                    .background(GeometryReader { g in
                        Color.clear.preference(key: PillFrameKey.self, value: g.frame(in: .global))
                    })
                    .frame(maxWidth: 600)  // the pill hugs its text up to this width; longer text truncates
                    .transition(reduceMotion ? .opacity : .asymmetric(
                        insertion: .scale(scale: 0.5, anchor: .top).combined(with: .opacity),
                        removal: .scale(scale: 0.7, anchor: .top).combined(with: .opacity)))
            }
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onPreferenceChange(PillFrameKey.self) { r in
            MainActor.assumeIsolated { onPillFrame?(r) }
        }
        .animation(store.phase == .hidden ? .easeIn(duration: 0.16) : .spring(response: 0.38, dampingFraction: 0.78),
                   value: store.phase == .hidden)
    }
}

struct PillFrameKey: PreferenceKey {
    static let defaultValue: CGRect = .zero
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) { value = nextValue() }
}

// MARK: - Window

/// A borderless, non-activating panel flush with the top edge of the screen with the pointer, centred on it (under
/// the camera on a MacBook). Clicks pass through everywhere except the pill while it shows the bar or the field.
@MainActor
final class BubbleWindow {
    let store = BubbleStore()
    private var panel: KeyPanel?
    private var pillFrame: CGRect = .zero  // in the window's SwiftUI space (top-left)
    private var mouseTimer: Timer?
    private var hideTimer: Timer?
    static let size = NSSize(width: 760, height: 150)

    init() {
        store.onPhase = { [weak self] p in self?.phaseChanged(p) }
        store.onStop = { emit(["event": "stop"]) }
        store.onTyped = { emit(["event": "typed", "text": $0]) }
        // A display plugged in or out while the bar shows: move it to the screen it belongs on now.
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil,
                                               queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.screensDidChange() }
        }
    }

    /// Our own click is about to go out: the bar lets clicks through right now, so it reaches the app below.
    func syntheticInput(_ on: Bool) {
        if on { panel?.ignoresMouseEvents = true }
    }

    private func screensDidChange() {
        guard let panel, panel.isVisible else { return }
        guard let s = activeScreen() else { panel.orderOut(nil); return }
        store.notch = NotchGeometry.metrics(for: s)
        panel.setFrameOrigin(Self.origin(on: s))
    }

    /// Top-centre of a screen, on whole pixels.
    private static func origin(on s: NSScreen) -> NSPoint {
        let o = NotchGeometry.origin(for: size, frame: s.frame, visible: s.visibleFrame)
        return pixelAligned(CGRect(origin: o, size: size), scale: s.backingScaleFactor).origin
    }

    /// Shortcut / menu bar: open the field (also when nothing is showing).
    func beginTyping() { store.beginTyping() }

    private func makePanel() -> KeyPanel {
        let p = KeyPanel(contentRect: NSRect(origin: .zero, size: Self.size),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.level = .statusBar  // above the menu bar, like the notch it extends
        p.ignoresMouseEvents = true
        p.isReleasedWhenClosed = false
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = true
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        p.hideFromCapture()
        // A click in another window takes the keyboard back: the field closes, nothing is sent.
        NotificationCenter.default.addObserver(forName: NSWindow.didResignKeyNotification, object: p, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.store.cancelTyping() }
        }
        let host = PanelHosting.make(BubbleRoot(store: store) { [weak self] r in self?.pillFrame = r })
        host.frame = NSRect(origin: .zero, size: Self.size)
        p.contentView = host
        return p
    }

    private func activeScreen() -> NSScreen? {
        let m = NSEvent.mouseLocation
        return NSScreen.screens.first { $0.frame.contains(m) } ?? NSScreen.main ?? NSScreen.screens.first
    }

    private func phaseChanged(_ p: BubblePhase) {
        if p != .typing { releaseKeyboard() }
        if p == .hidden {
            stopMouseWatch()
            hideTimer?.invalidate()
            hideTimer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: false) { [weak self] _ in
                MainActor.assumeIsolated {
                    if self?.store.phase == .hidden { self?.panel?.orderOut(nil) }
                }
            }
            return
        }
        hideTimer?.invalidate()
        if panel == nil { panel = makePanel() }
        guard let panel else { return }
        if !panel.isVisible, let s = activeScreen() {
            store.notch = NotchGeometry.metrics(for: s)  // read once per appearance: displays come and go
            panel.setFrameOrigin(Self.origin(on: s))
        }
        panel.orderFrontRegardless()
        if p == .typing {
            takeKeyboard(panel)
        } else if p == .working {
            startMouseWatch()
        } else {
            stopMouseWatch()
        }
    }

    /// Only now, after a click or the shortcut: the panel becomes key without activating Spacedive, so the app in
    /// front stays the app in front (the agent keeps working there).
    private func takeKeyboard(_ panel: KeyPanel) {
        startMouseWatch()  // only the pill takes clicks; a click elsewhere reaches that app and closes the field
        panel.allowsKey = true
        panel.makeKey()
        emit(["event": "typing", "on": true])
    }

    /// Never keep the keyboard after the field closes; it goes back to the app in front.
    private func releaseKeyboard() {
        guard let panel, panel.allowsKey else { return }
        panel.allowsKey = false
        if panel.isKeyWindow {
            panel.resignKey()
            panel.orderOut(nil)  // hand key status back to the front app's window
            if store.phase != .hidden { panel.orderFrontRegardless() }
        }
        emit(["event": "typing", "on": false])
    }

    // Only the pill takes clicks (for the ×, the bar, the field), and only while it shows the working bar or the field.
    private func startMouseWatch() {
        guard mouseTimer == nil else { return }
        mouseTimer = Timer.scheduledTimer(withTimeInterval: 1.0 / 20, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.updateClickThrough() }
        }
    }

    private func stopMouseWatch() {
        mouseTimer?.invalidate()
        mouseTimer = nil
        panel?.ignoresMouseEvents = true
    }

    private func updateClickThrough() {
        guard let panel else { return }
        let m = NSEvent.mouseLocation
        let f = panel.frame
        // SwiftUI frame is top-left in the window; convert to screen (bottom-left).
        let pill = NSRect(x: f.minX + pillFrame.minX, y: f.maxY - pillFrame.maxY, width: pillFrame.width, height: pillFrame.height)
        panel.ignoresMouseEvents = SyntheticInput.active || !pill.insetBy(dx: -4, dy: -4).contains(m)
    }
}


/// Never key by itself (clicks on the × or the bar do not take the keyboard); key only while the field is open.
final class KeyPanel: NSPanel {
    var allowsKey = false
    override var canBecomeKey: Bool { allowsKey }
    override var canBecomeMain: Bool { false }
}

// MARK: - Caption (answers)

/// The answer, where the bubble was: same surface, same type, up to three lines.
struct CaptionPill: View {
    let text: String
    var body: some View {
        Text(text)
            .font(.system(size: 15, weight: .medium))
            .foregroundStyle(.primary)
            .multilineTextAlignment(.center)
            .lineLimit(3)
            .lineSpacing(2)
            .padding(.horizontal, 20)
            .padding(.vertical, 13)
            .frame(minHeight: 48)
            .pillSurface(RoundedRectangle(cornerRadius: 24, style: .continuous))
            .frame(maxWidth: 640)
    }
}
