// Spacedive Settings: `spacedive-buddy --settings` (menu bar > Settings…, or `spacedive settings`).
// Its own process, so it stays open while the engine restarts. Reads and writes through Python
// (`python -m spacedive.settings …`, which owns the 0600 .env file and the Keychain service "spacedive").
import AppKit
import Combine
import SwiftUI

// MARK: - Model

struct PermissionRow: Identifiable, Equatable {
    let id: String
    let label: String
    let status: String  // ok | missing | later | optional | unknown
    let detail: String
}

enum KeyCheck: Equatable { case idle, checking, ok, invalid, unreachable, missing, saved, failed(String) }

protocol SettingsBackend: AnyObject {
    func load() async -> [String: Any]
    func set(_ name: String, _ value: String) async -> [String: Any]
    func storeKey(_ name: String, _ key: String) async -> [String: Any]
    func validate(_ name: String) async -> String
    func testVoice(_ engine: String) async
    func permissions() async -> [PermissionRow]
    func restart() async
}

@MainActor
final class SettingsModel: ObservableObject {
    @Published var voice = "say"
    @Published var talk = "answers"
    @Published var mouseSpeed = "fast"
    @Published var clickWith = "mouse"
    @Published var mode = "drive"
    @Published var language = "auto"
    @Published var talkKey = "section"
    @Published var talkCombo = "auto"
    @Published var talkComboNote = ""
    @Published var vision = "auto"
    @Published var guide = "ask"
    @Published var takeover = "quick"
    @Published var local = false
    @Published var login = false
    @Published var keyEndings: [String: String] = [:]
    @Published var keyDrafts: [String: String] = [:]
    @Published var keyChecks: [String: KeyCheck] = [:]
    @Published var permissions: [PermissionRow] = []
    @Published var checkingPermissions = false
    @Published var engineRunning = false
    @Published var needsRestart = false
    @Published var recording = false
    @Published var testingVoice = false
    @Published var lastError: String?

    let backend: SettingsBackend
    private var loading = false

    init(backend: SettingsBackend) { self.backend = backend }

    func load() async {
        loading = true
        defer { loading = false }
        let snap = await backend.load()
        let s = snap["settings"] as? [String: String] ?? [:]
        voice = s["voice"] ?? voice
        talk = s["talk"] ?? talk
        mouseSpeed = s["mouse_speed"] ?? mouseSpeed
        clickWith = s["click_with"] ?? clickWith
        mode = s["mode"] ?? mode
        takeover = Choices.takeoverName(s["takeover"] ?? takeover)
        language = s["language"] ?? language
        talkKey = s["talk_key"] ?? talkKey
        talkCombo = s["talk_combo"] ?? talkCombo
        talkComboNote = (snap["notes"] as? [String: String])?["talk_combo"] ?? ""
        vision = s["vision"] ?? vision
        guide = s["guide"] ?? guide
        local = s["local"] == "on"
        login = s["login"] == "on"
        keyEndings = snap["keys"] as? [String: String] ?? [:]
        engineRunning = snap["running"] as? Bool ?? false
    }


    func change(_ name: String, _ value: String) {
        guard !loading else { return }
        Task {
            let r = await backend.set(name, value)
            if let err = r["error"] as? String { lastError = err; return }
            lastError = nil
            if (r["restart"] as? Bool) == true { needsRestart = true }
        }
    }

    func saveKey(_ name: String) {
        let key = (keyDrafts[name] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { return }
        keyChecks[name] = .checking
        Task {
            let r = await backend.storeKey(name, key)
            if let err = r["error"] as? String { keyChecks[name] = .failed(err); return }
            keyEndings[name] = r["ending"] as? String ?? String(key.suffix(4))
            keyDrafts[name] = ""
            if (r["restart"] as? Bool) == true { needsRestart = true }
            check(name)
        }
    }

    func check(_ name: String) {
        keyChecks[name] = .checking
        Task {
            switch await backend.validate(name) {
            case "ok": keyChecks[name] = .ok
            case "invalid": keyChecks[name] = .invalid
            case "missing": keyChecks[name] = .missing
            default: keyChecks[name] = .unreachable
            }
        }
    }

    func refreshPermissions() {
        checkingPermissions = true
        Task {
            permissions = await backend.permissions()
            checkingPermissions = false
        }
    }

    func playSample() {
        testingVoice = true
        Task {
            await backend.testVoice(voice)
            testingVoice = false
        }
    }

    func restartEngine() {
        Task {
            await backend.restart()
            needsRestart = false
        }
    }
}

// MARK: - Python bridge

final class PythonSettingsBackend: SettingsBackend {
    let python: String
    let root: String

    init() {
        let env = ProcessInfo.processInfo.environment
        let exe = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        let guessRoot = exe.deletingLastPathComponent().deletingLastPathComponent().path  // <root>/bin/spacedive-buddy
        root = env["SPACEDIVE_DIR"] ?? guessRoot
        python = env["SPACEDIVE_PY"] ?? "\(root)/.venv/bin/python"
    }

    private func run(_ args: [String], stdin: String? = nil, timeout: Double = 30) async -> (Int32, String) {
        let python = self.python, root = self.root
        return await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: python)
                p.arguments = args
                p.currentDirectoryURL = URL(fileURLWithPath: root)
                var env = ProcessInfo.processInfo.environment
                env["PYTHONPATH"] = root + (env["PYTHONPATH"].map { ":" + $0 } ?? "")
                p.environment = env
                let out = Pipe()
                p.standardOutput = out
                p.standardError = FileHandle.nullDevice
                let input = Pipe()
                p.standardInput = input
                do { try p.run() } catch { cont.resume(returning: (-1, "")); return }
                if let stdin { input.fileHandleForWriting.write((stdin + "\n").data(using: .utf8)!) }
                try? input.fileHandleForWriting.close()
                let killer = DispatchWorkItem { if p.isRunning { p.terminate() } }
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
                let data = out.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                killer.cancel()
                cont.resume(returning: (p.terminationStatus, String(data: data, encoding: .utf8) ?? ""))
            }
        }
    }

    private func json(_ s: String) -> [String: Any] {
        let line = s.split(separator: "\n").last { $0.hasPrefix("{") }.map(String.init) ?? s
        return (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any] ?? [:]
    }

    func load() async -> [String: Any] { json(await run(["-m", "spacedive.settings", "get", "--json"]).1) }
    /// Any `python …` call that answers one JSON line.
    func command(_ args: [String], timeout: Double = 30) async -> [String: Any] { json(await run(args, timeout: timeout).1) }
    func set(_ name: String, _ value: String) async -> [String: Any] { json(await run(["-m", "spacedive.settings", "set", name, value]).1) }
    func storeKey(_ name: String, _ key: String) async -> [String: Any] {
        json(await run(["-m", "spacedive.settings", "key", name], stdin: key).1)
    }
    func validate(_ name: String) async -> String {
        json(await run(["-m", "spacedive.settings", "validate", name]).1)["status"] as? String ?? "unreachable"
    }
    func testVoice(_ engine: String) async { _ = await run(["-m", "spacedive.settings", "test-voice", engine], timeout: 20) }
    func restart() async { _ = await run(["-m", "spacedive.settings", "restart"]) }

    /// `spacedive doctor --json --offline`: permissions belong to Spacedive.app, so the doctor asks the app.
    func permissions() async -> [PermissionRow] {
        let d = json(await run(["-m", "spacedive.doctor", "--json", "--offline"], timeout: 40).1)
        let wanted = ["accessibility", "input_monitoring", "microphone", "speech", "screen_recording"]
        let checks = d["checks"] as? [[String: Any]] ?? []
        return wanted.compactMap { id in
            guard let c = checks.first(where: { $0["id"] as? String == id }) else { return nil }
            return PermissionRow(id: id, label: c["label"] as? String ?? id, status: c["status"] as? String ?? "unknown",
                                 detail: c["detail"] as? String ?? "")
        }
    }
}

// MARK: - Choices (labels the user sees)

enum Choices {
    static let voice: [(String, String)] = [("elevenlabs", "ElevenLabs"), ("kokoro", "Free, on this Mac"), ("say", "macOS Premium voice")]
    static let talk: [(String, String)] = [("answers", "Answers only"), ("all", "Everything"), ("off", "Silent")]
    static let mouseSpeed: [(String, String)] = [("deliberate", "Deliberate"), ("balanced", "Balanced"), ("fast", "Fast")]
    static let clickWith: [(String, String)] = [("mouse", "Real mouse"), ("ax", "Invisible")]
    static let mode: [(String, String)] = PanelStore.pilots.map { ($0.id, $0.title) }  // Hands on, Hands off, Rehearse
    static let takeover: [(String, String)] = [("quick", "Quick"), ("steady", "Steady"), ("never", "Never")]
    /// Names saved by older versions (spacedive/control.py maps them the same way).
    static func takeoverName(_ v: String) -> String { ["strict": "quick", "assistive": "steady", "off": "never"][v] ?? v }
    static let language: [(String, String)] = [("auto", "Automatic"), ("en", "English"), ("de", "Deutsch"),
                                               ("fr", "Français"), ("it", "Italiano"), ("es", "Español")]
    static let talkKey: [(String, String)] = [("section", "§ or ` (left of 1)"), ("right_option", "Right Option"),
                                              ("fn", "Fn"), ("f5", "F5")]
    static let talkCombo: [(String, String)] = [("auto", "Automatic"), ("ctrl_space", "⌃Space"),
                                                ("ctrl_shift_space", "⌃⇧Space"), ("off", "Off")]
    static let vision: [(String, String)] = [("auto", "Automatic"), ("always", "Always"), ("off", "Off")]
    static let guide: [(String, String)] = [("ask", "When I ask"), ("always", "Always"), ("off", "Never")]
    static let panes: [String: String] = [
        "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
        "input_monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
        "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
        "speech": "x-apple.systempreferences:com.apple.preference.security?Privacy_SpeechRecognition",
        "screen_recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    ]
    static let keys: [(String, String, String)] = [
        ("openrouter", "OpenRouter", "Needed. Every model call goes through it."),
        ("elevenlabs", "ElevenLabs", "Optional. The natural voice."),
        ("gemini", "Gemini", "Optional. Live mode: talk while it watches the screen. Free key at aistudio.google.com."),
    ]
}

/// "key:49:1048576" → "⌘Space"
func shortcutLabel(_ value: String) -> String {
    let parts = value.split(separator: ":")
    guard parts.count >= 2, let code = Int(parts[1]) else { return value }
    let flags = parts.count > 2 ? (Int(parts[2]) ?? 0) : 0
    var s = ""
    if flags & 0x40000 != 0 { s += "⌃" }
    if flags & 0x80000 != 0 { s += "⌥" }
    if flags & 0x20000 != 0 { s += "⇧" }
    if flags & 0x100000 != 0 { s += "⌘" }
    let names: [Int: String] = [49: "Space", 36: "Return", 48: "Tab", 53: "Esc", 10: "§", 50: "`", 96: "F5", 97: "F6",
                                98: "F7", 100: "F8", 101: "F9", 109: "F10", 103: "F11", 111: "F12", 105: "F13",
                                107: "F14", 113: "F15", 106: "F16", 64: "F17", 79: "F18", 80: "F19", 61: "Right Option",
                                54: "Right Command", 62: "Right Control", 63: "Fn"]
    return s + (names[code] ?? "Key \(code)")
}

// MARK: - Views

enum SettingsPane: String, CaseIterable, Identifiable {
    case general, voice, screen, keys, permissions
    var id: String { rawValue }
    var title: String {
        switch self {
        case .general: return "General"
        case .voice: return "Voice"
        case .screen: return "Screen and privacy"
        case .keys: return "Keys"
        case .permissions: return "Permissions"
        }
    }
    var symbol: String {
        switch self {
        case .general: return "gearshape"
        case .voice: return "waveform"
        case .screen: return "eye"
        case .keys: return "key"
        case .permissions: return "lock.shield"
        }
    }
    var tint: Color {
        switch self {
        case .general: return .gray
        case .voice: return .pink
        case .screen: return .blue
        case .keys: return .orange
        case .permissions: return .indigo
        }
    }
}

// Plain stacks instead of List/Form: the same grouped look as System Settings, and it also draws offscreen.

struct SettingsView: View {
    @ObservedObject var model: SettingsModel
    @State var pane: SettingsPane = .general

    var body: some View {
        HStack(spacing: 0) {
            sidebar
            Divider()
            VStack(alignment: .leading, spacing: 0) {
                Text(pane.title)
                    .font(.system(size: 20, weight: .semibold))
                    .tracking(-0.2)
                    .foregroundStyle(SD.ink)
                    .padding(.horizontal, 28)
                    .padding(.top, 48)
                    .padding(.bottom, 16)
                scrolling {
                    VStack(alignment: .leading, spacing: 22) {
                        switch pane {
                        case .general: GeneralPane(model: model)
                        case .voice: VoicePane(model: model)
                        case .screen: ScreenPane(model: model)
                        case .keys: KeysPane(model: model)
                        case .permissions: PermissionsPane(model: model)
                        }
                    }
                    .padding(.horizontal, 28)
                    .padding(.bottom, 24)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                if model.needsRestart && model.engineRunning {
                    RestartBar(model: model)
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(SD.paper)
            .animation(SD.Motion.soft, value: model.needsRestart)
        }
        .frame(minWidth: 700, minHeight: 480)
        .background(SD.paper)
        .ignoresSafeArea()
    }

    @ViewBuilder private func scrolling<C: View>(@ViewBuilder _ c: () -> C) -> some View {
        if BubbleRendering.flatMaterial {
            c()
            Spacer(minLength: 0)
        } else {
            ScrollView { c() }
        }
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 2) {
            ForEach(SettingsPane.allCases) { p in
                Button { pane = p } label: {
                    HStack(spacing: 9) {
                        Image(systemName: p.symbol)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(pane == p ? SD.blue : SD.ink2)
                            .frame(width: 18)
                        Text(p.title)
                            .foregroundStyle(SD.ink)
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(pane == p ? SD.blueSoft : Color.clear))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 10)
        .padding(.top, 52)  // under the traffic lights
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .frame(width: 210)
        .background(sidebarBackground)
    }

    @ViewBuilder private var sidebarBackground: some View {
        if BubbleRendering.flatMaterial {
            Color.primary.opacity(0.04)
        } else {
            VisualEffect(material: .sidebar)
        }
    }
}

struct VisualEffect: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = material
        v.blendingMode = .behindWindow
        v.state = .followsWindowActiveState
        return v
    }
    func updateNSView(_ v: NSVisualEffectView, context: Context) {}
}

struct RestartBar: View {
    @ObservedObject var model: SettingsModel
    var body: some View {
        HStack {
            Text("Restart Spacedive to use the new settings.")
                .font(SD.Font.callout).foregroundStyle(SD.ink2)
            Spacer()
            Button("Restart now") { model.restartEngine() }
                .buttonStyle(SDPrimaryButton())
                .keyboardShortcut(.defaultAction)
        }
        .padding(.horizontal, 28)
        .padding(.vertical, 12)
        .overlay(alignment: .top) { Divider() }
    }
}

/// A rounded group of rows, like a section in System Settings.
struct SettingsGroup<Content: View>: View {
    var footer: String? = nil
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            VStack(spacing: 0) { content }
                .background(RoundedRectangle(cornerRadius: SD.Radius.card, style: .continuous).fill(SD.paperSunken))
                .overlay(RoundedRectangle(cornerRadius: SD.Radius.card, style: .continuous)
                    .strokeBorder(SD.hairline, lineWidth: 0.5))
            if let footer {
                Text(footer)
                    .font(SD.Font.callout)
                    .foregroundStyle(SD.ink2)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 10)
            }
        }
    }
}

struct SettingsRow<Control: View>: View {
    let title: String
    var subtitle: String? = nil
    var divider = false
    @ViewBuilder var control: Control

    var body: some View {
        VStack(spacing: 0) {
            if divider { Rectangle().fill(SD.hairline).frame(height: 0.5).padding(.leading, 12) }
            HStack(spacing: 16) {
                VStack(alignment: .leading, spacing: 2) {
                    if !title.isEmpty { Text(title).font(SD.Font.body).foregroundStyle(SD.ink).lineLimit(1).fixedSize() }
                    if let subtitle {
                        Text(subtitle).font(SD.Font.callout).foregroundStyle(SD.ink2)
                    }
                }
                Spacer(minLength: 8)
                control
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .frame(minHeight: 40)
        }
    }
}

private func menu(_ choices: [(String, String)], _ value: Binding<String>) -> some View {
    Picker("", selection: value) {
        ForEach(choices, id: \.0) { c in Text(c.1).tag(c.0) }
    }
    .labelsHidden()
    .fixedSize()
}

private func segmented(_ choices: [(String, String)], _ value: Binding<String>) -> some View {
    SDSegments(choices: choices, value: value)
        .frame(width: CGFloat(choices.count) * 96)
}

extension SettingsModel {
    func binding(_ kp: ReferenceWritableKeyPath<SettingsModel, String>, _ name: String) -> Binding<String> {
        Binding(get: { self[keyPath: kp] }, set: { v in
            self[keyPath: kp] = v
            self.change(name, v)
        })
    }

    func toggle(_ kp: ReferenceWritableKeyPath<SettingsModel, Bool>, _ name: String) -> Binding<Bool> {
        Binding(get: { self[keyPath: kp] }, set: { v in
            self[keyPath: kp] = v
            self.change(name, v ? "on" : "off")
        })
    }
}

struct GeneralPane: View {
    @ObservedObject var model: SettingsModel
    @State private var monitor: Any?
    /// Why the last recorded key was not taken ("" when it was).
    @State private var refused = ""

    var body: some View {
        SettingsGroup(footer: "Hold it and speak. Let go, and Spacedive acts. Automatic is ⌃Space, or ⌃⇧Space where ⌃Space switches your keyboard layout.") {
            SettingsRow(title: "Talk key") {
                HStack(spacing: 8) {
                    Picker("", selection: model.binding(\.talkKey, "talk_key")) {
                        ForEach(Choices.talkKey, id: \.0) { c in Text(c.1).tag(c.0) }
                        if model.talkKey.hasPrefix("key:") {
                            Text(shortcutLabel(model.talkKey)).tag(model.talkKey)
                        }
                    }
                    .labelsHidden()
                    .fixedSize()
                    Button(model.recording ? "Press a key…" : "Record…") { toggleRecording() }.buttonStyle(SDSecondaryButton())
                }
            }
            if !refused.isEmpty {
                Text(refused).font(SD.Font.caption).foregroundStyle(SD.red).frame(maxWidth: .infinity, alignment: .trailing)
                    .padding(.horizontal, 14).padding(.bottom, 6)
            }
            SettingsRow(title: "Also hold", divider: true) {
                VStack(alignment: .trailing, spacing: 4) {
                    menu(Choices.talkCombo, model.binding(\.talkCombo, "talk_combo"))
                    if !model.talkComboNote.isEmpty {
                        Text(model.talkComboNote).font(SD.Font.caption).foregroundStyle(SD.ink2)
                            .multilineTextAlignment(.trailing).frame(maxWidth: 280, alignment: .trailing)
                    }
                }
            }
        }
        SettingsGroup(footer: "Answers only: it speaks answers, failures and questions, and works quietly otherwise.") {
            SettingsRow(title: "Language") { menu(Choices.language, model.binding(\.language, "language")) }
            SettingsRow(title: "How much it talks", divider: true) { segmented(Choices.talk, model.binding(\.talk, "talk")) }
        }
        SettingsGroup(footer: "Hands on moves your pointer and types. Hands off works through the app's own controls while you keep your mouse. Rehearse marks every spot it would touch and changes nothing.") {
            SettingsRow(title: "Mode") { segmented(Choices.mode, model.binding(\.mode, "mode")) }
            SettingsRow(title: "Mouse speed", divider: true) { segmented(Choices.mouseSpeed, model.binding(\.mouseSpeed, "mouse_speed")) }
        }
        SettingsGroup(footer: "Quick: a key, a click or a real grab of the mouse stops the task. Steady: only a click or a long, clear move does, for head pointers, eye trackers and shaky hands. Never: only Esc. Hands off never stops for your own mouse.") {
            SettingsRow(title: "You take over") { segmented(Choices.takeover, model.binding(\.takeover, "takeover")) }
        }
        SettingsGroup(footer: "It marks each control and waits for your click. When I ask: after \"show me\", \"how do I\" or \"teach me\".") {
            SettingsRow(title: "Show me how") { segmented(Choices.guide, model.binding(\.guide, "guide")) }
        }
        SettingsGroup {
            SettingsRow(title: "Start at login") {
                Toggle("", isOn: model.toggle(\.login, "login")).labelsHidden().toggleStyle(SDSwitch())
            }
        }
        .onDisappear { stopRecording() }
    }

    private func toggleRecording() {
        if model.recording { stopRecording(); return }
        refused = ""
        model.recording = true
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .flagsChanged]) { e in
            MainActor.assumeIsolated {
                if e.type == .keyDown && e.keyCode == 53 { stopRecording(); return }  // Esc cancels
                var value: String?
                if e.type == .flagsChanged {
                    if [61, 63].contains(Int(e.keyCode)) { value = e.keyCode == 61 ? "right_option" : "fn" }
                } else {
                    let flags = e.modifierFlags.intersection([.shift, .control, .option, .command])
                    if let why = TalkKeyRule.refusal(keyCode: Int(e.keyCode), flags: flags, typed: e.charactersIgnoringModifiers ?? "") {
                        refused = why
                        stopRecording()
                        return
                    }
                    let mods = flags.rawValue
                    value = Int(e.keyCode) == 96 && mods == 0 ? "f5" : "key:\(e.keyCode)" + (mods != 0 ? ":\(mods)" : "")
                }
                if let value {
                    model.talkKey = value
                    model.change("talk_key", value)
                    stopRecording()
                }
            }
            return nil
        }
    }

    private func stopRecording() {
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
        model.recording = false
    }
}

/// Keys that make a poor talk key: holding them would type, or they belong to macOS and every app.
enum TalkKeyRule {
    /// ⌘ shortcuts every Mac app answers to (quit, close, hide, minimise, switch apps, Spotlight, undo, copy…).
    static let systemCommandKeys: Set<Int> = [12, 13, 4, 46, 48, 49, 6, 8, 9, 7, 0, 1, 35, 3, 45, 31, 17]

    static func refusal(keyCode: Int, flags: NSEvent.ModifierFlags, typed: String) -> String? {
        let plain = flags.subtracting(.shift).isEmpty
        if plain, let c = typed.unicodeScalars.first, CharacterSet.alphanumerics.union(.punctuationCharacters).contains(c),
           keyCode != 10 {  // § (key 10) is a fine talk key on its own
            return "\(typed.uppercased()) types a character. Pick a key with ⌃, ⌥ or ⌘, or an F key."
        }
        if plain && [36, 48, 49, 51, 76, 117].contains(keyCode) {
            return "Return, Tab, Space and Delete are needed for typing. Add ⌃ or ⌥."
        }
        if flags == .command && systemCommandKeys.contains(keyCode) {
            return "⌘\(typed.uppercased()) belongs to macOS and every app. Pick another."
        }
        if flags == [.command, .shift] && keyCode == 49 { return "⇧⌘Space already opens the text field." }
        return nil
    }
}

struct VoicePane: View {
    @ObservedObject var model: SettingsModel
    private let notes = ["elevenlabs": "The most natural voice. Text goes to ElevenLabs.",
                         "kokoro": "Kokoro runs on this Mac. Nothing leaves it.",
                         "say": "A Premium or Enhanced voice from System Settings."]

    var body: some View {
        SettingsGroup(footer: elevenNote) {
            ForEach(Array(Choices.voice.enumerated()), id: \.1.0) { i, c in
                Button {
                    model.voice = c.0
                    model.change("voice", c.0)
                } label: {
                    SettingsRow(title: c.1, subtitle: notes[c.0], divider: i > 0) {
                        Image(systemName: "checkmark")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(SD.blue)
                            .opacity(model.voice == c.0 ? 1 : 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        SettingsGroup {
            SettingsRow(title: "Hear it") {
                Button(model.testingVoice ? "Playing…" : "Play a sample") { model.playSample() }
                    .buttonStyle(SDSecondaryButton())
                    .disabled(model.testingVoice)
            }
        }
    }

    private var elevenNote: String? {
        model.voice == "elevenlabs" && (model.keyEndings["elevenlabs"] ?? "").isEmpty
            ? "ElevenLabs needs a key (Keys). Until then the macOS voice speaks." : nil
    }
}

struct ScreenPane: View {
    @ObservedObject var model: SettingsModel
    var body: some View {
        SettingsGroup(footer: "Automatic reads the front window on this Mac when the app has few controls to go by, like games, calendars and timelines. It needs Screen Recording.") {
            SettingsRow(title: "Look at the screen") { segmented(Choices.vision, model.binding(\.vision, "vision")) }
        }
        SettingsGroup(footer: "Every model runs on this Mac with Ollama. Websites and cloud voices are off.") {
            SettingsRow(title: "Local only") {
                Toggle("", isOn: model.toggle(\.local, "local")).labelsHidden().toggleStyle(SDSwitch())
            }
        }
    }
}


struct KeysPane: View {
    @ObservedObject var model: SettingsModel
    var body: some View {
        ForEach(Choices.keys, id: \.0) { k in
            SettingsGroup(footer: k.2) { KeyRow(model: model, id: k.0, name: k.1) }
        }
    }
}

struct KeyRow: View {
    @ObservedObject var model: SettingsModel
    let id: String
    let name: String

    var body: some View {
        let ending = model.keyEndings[id] ?? ""
        SettingsRow(title: name) { status(ending) }
        Divider().padding(.leading, 12)
        HStack(spacing: 8) {
            SecureField(ending.isEmpty ? "Paste your key" : "Paste a new key", text: Binding(
                get: { model.keyDrafts[id] ?? "" }, set: { model.keyDrafts[id] = $0 }))
                .textFieldStyle(.roundedBorder)
                .labelsHidden()
                .onSubmit { model.saveKey(id) }
            if (model.keyDrafts[id] ?? "").isEmpty {
                Button("Check") { model.check(id) }.buttonStyle(SDSecondaryButton()).disabled(ending.isEmpty)
            } else {
                Button("Save") { model.saveKey(id) }.buttonStyle(SDPrimaryButton()).keyboardShortcut(.defaultAction)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
    }

    @ViewBuilder private func status(_ ending: String) -> some View {
        HStack(spacing: 6) {
            switch model.keyChecks[id] ?? .idle {
            case .checking:
                ProgressView().controlSize(.small)
                Text("Checking")
            case .ok:
                Image(systemName: "checkmark.circle.fill").foregroundStyle(SD.green)
                Text("Works, ends in \(ending)")
            case .invalid:
                Image(systemName: "xmark.circle.fill").foregroundStyle(SD.red)
                Text("\(name) refused it")
            case .unreachable:
                Text("Could not check it now")
            case .failed(let msg):
                Text(msg).foregroundStyle(SD.red).lineLimit(1)
            default:
                Text(ending.isEmpty ? "Not set" : "Saved, ends in \(ending)")
            }
        }
        .font(SD.Font.callout)
        .foregroundStyle(SD.ink2)
    }
}

struct PermissionsPane: View {
    @ObservedObject var model: SettingsModel
    private let why: [String: String] = ["accessibility": "Click and type for you", "input_monitoring": "Hear the talk key",
                                         "microphone": "Hear you", "speech": "Turn speech into text",
                                         "screen_recording": "See canvases, games, timelines and grids"]

    var body: some View {
        SettingsGroup(footer: "macOS gives these to Spacedive.app. Microphone and Speech are asked the first time you talk.") {
            if model.permissions.isEmpty {
                SettingsRow(title: model.checkingPermissions ? "Asking Spacedive…" : "Not checked yet") {
                    if model.checkingPermissions { ProgressView().controlSize(.small) }
                }
            }
            ForEach(Array(model.permissions.enumerated()), id: \.1.id) { i, p in
                SettingsRow(title: p.label.components(separatedBy: " (").first ?? p.label, subtitle: why[p.id], divider: i > 0) {
                    HStack(spacing: 8) {
                        if p.status == "ok" {
                            Image(systemName: "checkmark.circle.fill").foregroundStyle(SD.green)
                            Text("On").font(SD.Font.callout).foregroundStyle(SD.ink2)
                        } else if p.status == "later" {
                            Text("Asked on first use").font(SD.Font.callout).foregroundStyle(SD.ink2)
                        } else if let url = Choices.panes[p.id].flatMap(URL.init(string:)) {
                            Button("Open settings") { NSWorkspace.shared.open(url) }.buttonStyle(SDSmallButton())
                        }
                    }
                }
            }
        }
        HStack {
            Spacer()
            Button(model.checkingPermissions ? "Checking…" : "Check again") { model.refreshPermissions() }
                .buttonStyle(SDSecondaryButton())
                .disabled(model.checkingPermissions)
        }
        .onAppear { if model.permissions.isEmpty && !model.checkingPermissions { model.refreshPermissions() } }
    }
}

// MARK: - Window and the standalone app

@MainActor
final class SettingsWindowController {
    let model: SettingsModel
    private(set) var window: NSWindow?

    init(model: SettingsModel) { self.model = model }

    func makeWindow() -> NSWindow {
        if let window { return window }
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 720, height: 500),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                         backing: .buffered, defer: false)
        w.title = "Spacedive Settings"
        w.isReleasedWhenClosed = false
        w.titlebarAppearsTransparent = true  // the sidebar runs under the traffic lights, like System Settings
        w.titleVisibility = .hidden
        w.contentViewController = NSHostingController(rootView: SettingsView(model: model))
        w.setContentSize(NSSize(width: 720, height: 500))
        w.center()
        w.setFrameAutosaveName("SpacediveSettings")
        window = w
        return w
    }

    func show() {
        let w = makeWindow()
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
        Task { await model.load() }
    }
}

enum SettingsApp {
    static let showNote = Notification.Name("app.spacedive.settings.show")

    /// `spacedive-buddy --settings`: one window; a second start brings the first one forward and exits.
    @MainActor static func run() -> Never {
        let lockPath = NSTemporaryDirectory() + "spacedive-settings.lock"
        let fd = open(lockPath, O_CREAT | O_RDWR, 0o600)
        if fd >= 0 && flock(fd, LOCK_EX | LOCK_NB) != 0 {
            DistributedNotificationCenter.default().postNotificationName(showNote, object: nil, userInfo: nil,
                                                                         deliverImmediately: true)
            exit(0)
        }
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let controller = SettingsWindowController(model: SettingsModel(backend: PythonSettingsBackend()))
        controller.show()
        DistributedNotificationCenter.default().addObserver(forName: showNote, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { controller.show() }
        }
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: controller.window,
                                               queue: .main) { _ in
            DispatchQueue.main.async { NSApp.terminate(nil) }
        }
        app.run()
        exit(0)
    }
}
