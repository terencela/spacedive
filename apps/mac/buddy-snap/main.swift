// Offscreen snapshots of the buddy UI (bubble, working bar, caption, Settings) for review.
// Never orders a window on screen, never activates, no input events. Built by apps/mac/scripts/snap-buddy-ui.sh
// together with apps/mac/buddy/*.swift (minus main.swift).
//   spacedive-buddy-snap <out dir>
import AppKit
import SwiftUI

let outDir = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "docs/round3/ui")
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)  // no Dock icon, no menu bar, cannot become active

func writePNG(_ rep: NSBitmapImageRep, _ name: String) {
    let url = outDir.appendingPathComponent(name)
    try? rep.representation(using: .png, properties: [:])?.write(to: url)
    print("wrote \(url.path)")
}

/// A calm stand-in for a desktop: soft wallpaper gradient and the corner of an app window behind the pill.
struct Backdrop: View {
    var dark: Bool
    var body: some View {
        ZStack(alignment: .topLeading) {
            LinearGradient(colors: dark
                           ? [Color(red: 0.10, green: 0.13, blue: 0.22), Color(red: 0.22, green: 0.16, blue: 0.30)]
                           : [Color(red: 0.80, green: 0.87, blue: 0.97), Color(red: 0.95, green: 0.86, blue: 0.84)],
                           startPoint: .topLeading, endPoint: .bottomTrailing)
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(dark ? Color(white: 0.16) : Color.white)
                .frame(width: 520, height: 160)
                .shadow(color: .black.opacity(0.18), radius: 20, y: 10)
                .overlay(alignment: .topLeading) {
                    VStack(alignment: .leading, spacing: 9) {
                        ForEach(0..<6, id: \.self) { i in
                            RoundedRectangle(cornerRadius: 3)
                                .fill(Color.primary.opacity(0.09))
                                .frame(width: [380, 300, 420, 260, 340, 220][i], height: 8)
                        }
                    }
                    .padding(22)
                }
                .offset(x: 40, y: 10)
        }
    }
}

@MainActor
func renderBubble(_ name: String, dark: Bool, configure: (BubbleStore) -> Void) {
    let store = BubbleStore()
    configure(store)
    let view = ZStack {
        Backdrop(dark: dark)
        BubbleRoot(store: store)
    }
    .frame(width: 760, height: 150)
    .environment(\.colorScheme, dark ? .dark : .light)
    let r = ImageRenderer(content: view)
    r.scale = 2
    guard let cg = r.cgImage else { print("render failed: \(name)"); return }
    writePNG(NSBitmapImageRep(cgImage: cg), name)
}

/// Never moved onto a screen by AppKit, never key or main.
final class HiddenWindow: NSWindow {
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class PreviewBackend: SettingsBackend {
    func load() async -> [String: Any] {
        ["settings": ["voice": "elevenlabs", "talk": "answers", "language": "auto", "talk_key": "section",
                      "vision": "auto", "local": "off", "login": "on"],
         "keys": ["openrouter": "9f3a", "elevenlabs": "c21e", "gemini": ""], "running": true]
    }
    func set(_ name: String, _ value: String) async -> [String: Any] { ["ok": true] }
    func storeKey(_ name: String, _ key: String) async -> [String: Any] { ["ok": true] }
    func validate(_ name: String) async -> String { "ok" }
    func testVoice(_ engine: String) async {}
    func permissions() async -> [PermissionRow] { [] }
    func restart() async {}
    func habits(_ args: [String]) async -> [String: Any] {
        ["ok": true, "order": ["Mail", "Numbers"],
         "apps": ["Mail": ["End with Kind regards, Anna", "Answer in German"], "Numbers": ["Dates as 31.12.2026"]]]
    }
}

@MainActor
func renderSettings(_ name: String, dark: Bool, pane: SettingsPane, configure: (SettingsModel) -> Void = { _ in }) async {
    let model = SettingsModel(backend: PreviewBackend())
    await model.load()
    configure(model)
    let size = NSSize(width: 720, height: 500)
    let w = HiddenWindow(contentRect: NSRect(origin: .zero, size: size),
                     styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                     backing: .buffered, defer: false)
    w.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
    w.title = "Spacedive Settings"
    w.titlebarAppearsTransparent = true
    w.titleVisibility = .hidden
    let host = NSHostingView(rootView: SettingsView(model: model, pane: pane)
        .environment(\.colorScheme, dark ? .dark : .light))
    host.appearance = w.appearance
    host.frame = NSRect(origin: .zero, size: size)
    w.contentView = host
    // The window is never ordered in: the view draws itself into a bitmap (cacheDisplay).
    host.layoutSubtreeIfNeeded()
    for _ in 0..<6 { RunLoop.current.run(until: Date().addingTimeInterval(0.1)) }
    host.layoutSubtreeIfNeeded()
    guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return }
    host.cacheDisplay(in: host.bounds, to: rep)
    writePNG(rep, name)
}

// State machine checks (no window): the phases Python drives.
MainActor.assumeIsolated {
    var failures: [String] = []
    func expect(_ ok: Bool, _ what: String) { if !ok { failures.append(what) } }
    let s = BubbleStore()
    s.done("")
    expect(s.phase == .hidden, "done while hidden shows nothing")
    s.listenStart(); s.partial("open notes")
    expect(s.phase == .listening && s.transcript == "open notes", "listening shows the transcript")
    s.working("Opening Notes", task: true)
    expect(s.phase == .listening, "a task started mid-sentence keeps the bubble")
    s.listenEnd()
    expect(s.phase == .working && s.status == "Opening Notes", "release shows the pending task")
    s.working("", task: false)
    expect(s.status == "Opening Notes", "an empty update keeps the line")
    s.done("")
    expect(s.phase == .done && s.message == s.doneWord, "done shows the check mark")
    s.error("Nope.")
    expect(s.phase == .error && s.message == "Nope.", "error shows its message")
    s.dismiss()
    expect(s.phase == .hidden, "dismiss hides")
    s.working("Moving the crit", task: true)
    var stopped = false
    s.onStop = { stopped = true }
    s.stopTapped()
    expect(stopped && s.phase == .stopped, "× stops and says so")
    s.listenStart(); s.yieldToCaption()
    expect(s.phase == .listening, "a caption never hides the listening bubble")
    s.dismiss(); s.working("x", task: true); s.yieldToCaption()
    expect(s.phase == .hidden, "a caption replaces the working bar")
    expect(workingClock(75) == "0h 01m" && workingClock(3725) == "1h 02m", "timer format")
    expect(shortcutLabel("key:49:1048576") == "⌘Space", "shortcut label")
    // Typing: the field opens from nothing or over a running task, Enter sends, Esc goes back.
    let t = BubbleStore()
    var sent: [String] = []
    t.onTyped = { sent.append($0) }
    t.beginTyping()
    expect(t.phase == .typing && !t.typingOverTask, "the shortcut opens the field when nothing shows")
    t.draft = "  open notes "
    t.submitTyped()
    expect(sent == ["open notes"] && t.phase == .working && t.status == "open notes", "Enter sends and shows the bar")
    t.working("Opening notes", task: true)
    t.beginTyping()
    expect(t.phase == .typing && t.typingOverTask, "a click on the working bar opens the field over the task")
    t.working("Clicking New note", task: true)
    expect(t.phase == .typing && t.status == "Clicking New note", "steps update the bar behind the field")
    t.done("")
    expect(t.phase == .typing, "the task ending never closes the field")
    t.draft = "no, the second one"
    t.cancelTyping()
    expect(t.phase == .hidden && t.draft.isEmpty && sent.count == 1, "Esc closes without sending (task ended: away)")
    t.working("Opening notes", task: true); t.beginTyping(); t.cancelTyping()
    expect(t.phase == .working, "Esc over a running task goes back to its bar")
    t.beginTyping(); t.draft = "stop, open Safari instead"; t.submitTyped()
    expect(sent.last == "stop, open Safari instead" && t.phase == .working, "a correction is sent, the bar stays")
    t.beginTyping(); t.draft = "   "; t.submitTyped()
    expect(t.phase == .working && sent.count == 2, "an empty Enter sends nothing")
    t.beginTyping(); t.listenStart()
    expect(t.phase == .listening && t.draft.isEmpty, "the talk key wins over the field")
    t.beginTyping()
    expect(t.phase == .listening, "no field while the talk key is held")
    // Notch geometry (MacBook Pro 14": 1512 × 982 points, menu bar 32 high, camera 185 wide).
    expect(NotchGeometry.reservedTopInset(frameMaxY: 982, visibleMaxY: 950, safeTop: 32, auxiliaryMinYs: [950, 950]) == 32,
           "notch inset from the top areas")
    expect(NotchGeometry.reservedTopInset(frameMaxY: 1080, visibleMaxY: 1055, safeTop: 0, auxiliaryMinYs: []) == nil,
           "no notch on a plain screen")
    expect(NotchGeometry.notchWidth(leftMaxX: 663.5, rightMinX: 848.5) == 185 && NotchGeometry.notchWidth(leftMaxX: 10, rightMinX: 5) == nil,
           "notch width is the gap between the top areas")
    let o = NotchGeometry.origin(for: NSSize(width: 760, height: 150), frame: NSRect(x: 0, y: 0, width: 1512, height: 982),
                                 visible: NSRect(x: 80, y: 0, width: 1432, height: 950))
    expect(o.x == 376 && o.y == 834, "centred on the display (not the visible frame), top just above the edge")
    expect(LevelMeter.height(level: 0, index: 3) == 4 && LevelMeter.height(level: 1, index: 0) == 14
           && LevelMeter.height(level: 0.2, index: 1) == 8, "level meter heights")
    expect(TypeHotKey.parse("cmd+shift+space") != nil && TypeHotKey.parse("off") == nil
           && TypeHotKey.parse("space") == nil && TypeHotKey.parse("option+space") != nil, "type key parse")
    if failures.isEmpty { print("bubble checks ok") } else { print("FAILED: \(failures)"); exit(1) }
}

BubbleRendering.flatMaterial = true
BubbleRendering.frozenTime = 1.3

MainActor.assumeIsolated {
    for dark in [false, true] {
        let sfx = dark ? "-dark" : ""
        renderBubble("bubble-listening\(sfx).png", dark: dark) { s in
            s.listenStart(); s.partial("Could you push the design review to Friday"); s.setLevel(0.62)
        }
        renderBubble("bubble-listening-quiet\(sfx).png", dark: dark) { s in s.listenStart() }
        renderBubble("bubble-listening-long\(sfx).png", dark: dark) { s in
            s.listenStart()
            s.partial("Draft a new email to Andrew, make the subject Skydive and tell him the reel looks great and we ship on Friday")
            s.setLevel(0.3)
        }
        renderBubble("working\(sfx).png", dark: dark) { s in s.working("Moving the crit to tomorrow", task: true) }
        renderBubble("working-timer\(sfx).png", dark: dark) { s in
            BubbleClock.previewElapsed = 75
            s.working("Modeling a prop plane", task: true)
        }
        renderBubble("done\(sfx).png", dark: dark) { s in s.working("x", task: true); s.done("") }
        renderBubble("typing\(sfx).png", dark: dark) { s in s.beginTyping() }
        renderBubble("typing-text\(sfx).png", dark: dark) { s in s.beginTyping(); s.draft = "Draft a new email to Andrew" }
        renderBubble("typing-over-task\(sfx).png", dark: dark) { s in
            s.working("Drafting a new email", task: true); s.beginTyping(); s.draft = "make the subject Launch notes"
        }
        // A MacBook with a camera notch: the pill wraps it, content starts below it.
        let macbook = NotchMetrics(band: 32, notchWidth: 185)
        renderBubble("notch-listening\(sfx).png", dark: dark) { s in
            s.notch = macbook; s.listenStart(); s.partial("Could you push the design review to Friday"); s.setLevel(0.62)
        }
        renderBubble("notch-working\(sfx).png", dark: dark) { s in s.notch = macbook; s.working("Moving the crit to tomorrow", task: true) }
        renderBubble("notch-typing\(sfx).png", dark: dark) { s in s.notch = macbook; s.beginTyping() }
        renderBubble("notch-done\(sfx).png", dark: dark) { s in s.notch = macbook; s.working("x", task: true); s.done("") }
        renderBubble("error\(sfx).png", dark: dark) { s in s.error("I couldn’t find the Send button.") }
    }
}

// Caption: rendered on its own (it lives in the marks overlay, not the bubble window).
MainActor.assumeIsolated {
    for dark in [false, true] {
        let view = ZStack {
            Backdrop(dark: dark)
            VStack { Spacer(); CaptionPill(text: "Your crit is now tomorrow at 10:00 with Alex.").padding(.bottom, 26) }
        }
        .frame(width: 760, height: 150)
        .environment(\.colorScheme, dark ? .dark : .light)
        let r = ImageRenderer(content: view)
        r.scale = 2
        if let cg = r.cgImage { writePNG(NSBitmapImageRep(cgImage: cg), "caption\(dark ? "-dark" : "").png") }
    }
}

Task { @MainActor in
    for dark in [false, true] {
        let sfx = dark ? "-dark" : ""
        await renderSettings("settings-general\(sfx).png", dark: dark, pane: .general) { $0.needsRestart = true }
        await renderSettings("settings-talk-clash\(sfx).png", dark: dark, pane: .general) { m in
            m.talkKey = "key:49:524288"
            m.talkNotes = ["talk_key": TalkNote(label: "⌥Space", line: "Grok also uses ⌥Space. Pick another key or change it in Grok.",
                                                fixValue: "section", fixLabel: "§")]
        }
        await renderSettings("settings-voice\(sfx).png", dark: dark, pane: .voice)
        await renderSettings("settings-keys\(sfx).png", dark: dark, pane: .keys) { m in
            m.keyChecks["openrouter"] = .ok
        }
        await renderSettings("settings-permissions\(sfx).png", dark: dark, pane: .permissions) { m in
            m.permissions = [
                PermissionRow(id: "accessibility", label: "Accessibility (click and type for you)", status: "ok", detail: ""),
                PermissionRow(id: "input_monitoring", label: "Input Monitoring (the talk key)", status: "ok", detail: ""),
                PermissionRow(id: "microphone", label: "Microphone", status: "ok", detail: ""),
                PermissionRow(id: "speech", label: "Speech Recognition", status: "optional", detail: "not asked"),
                PermissionRow(id: "screen_recording", label: "Screen Recording (vision)", status: "missing", detail: ""),
            ]
        }
        await renderSettings("settings-screen\(sfx).png", dark: dark, pane: .screen) {
            $0.habits = [AppHabits(app: "Mail", lines: ["End with Kind regards, Anna", "Answer in German"]),
                         AppHabits(app: "Numbers", lines: ["Dates as 31.12.2026"])]
        }
    }
    exit(0)
}
app.run()
