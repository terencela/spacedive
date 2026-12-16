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

enum KeyCheck: Equatable { case idle, checking, ok, invalid, unreachable, missing, noCredits, keyLimit, saved, failed(String) }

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
    /// Per talk key ("talk_key", "talk_combo"): who else uses it and the one-click free key (spacedive/voice/clashes.py).
    @Published var talkNotes: [String: TalkNote] = [:]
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
        talkNotes = TalkNote.all(snap["talk"])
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
            // The running engine picks up a new talk key by itself (spacedive/voice/hotkey.py reload_if_changed).
            if (r["restart"] as? Bool) == true && !TalkNote.settings.contains(name) { needsRestart = true }
            if TalkNote.settings.contains(name) { await load() }  // who else uses the new key
        }
    }

    /// The one-click switch offered under a clashing talk key.
    func useFix(_ setting: String) {
        guard let v = talkNotes[setting]?.fixValue else { return }
        if setting == "talk_key" { talkKey = v } else { talkCombo = v }
        change(setting, v)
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
            case "no_credits": keyChecks[name] = .noCredits
            case "key_limit": keyChecks[name] = .keyLimit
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
                                107: "F14", 113: "F15", 106: "F16", 64: "F17", 79: "F18", 80: "F19", 61: "Right ⌥",
                                54: "Right ⌘", 62: "Right ⌃", 63: "fn", 122: "F1", 120: "F2", 99: "F3", 118: "F4",
                                90: "F20", 0: "A", 11: "B", 8: "C", 2: "D", 14: "E", 3: "F", 5: "G", 4: "H", 34: "I",
                                38: "J", 40: "K", 37: "L", 46: "M", 45: "N", 31: "O", 35: "P", 12: "Q", 15: "R",
                                1: "S", 17: "T", 32: "U", 9: "V", 13: "W", 7: "X", 16: "Y", 6: "Z", 18: "1", 19: "2",
                                20: "3", 21: "4", 23: "5", 22: "6", 26: "7", 28: "8", 25: "9", 29: "0"]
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
        SettingsGroup(footer: "Hold it and speak. Let go, and Spacedive acts. Automatic is ⌃Space, or ⌃⇧Space where macOS or another app already uses ⌃Space.") {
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
                    Button(model.recording ? "Press a key…" : "Change") { toggleRecording() }.buttonStyle(SDSecondaryButton())
                }
            }
            if !refused.isEmpty {
                Text(refused).font(SD.Font.caption).foregroundStyle(SD.red).frame(maxWidth: .infinity, alignment: .trailing)
                    .padding(.horizontal, 14).padding(.bottom, 6)
            } else if let note = model.talkNotes["talk_key"], !note.line.isEmpty {
                TalkClashLine(note: note) { model.useFix("talk_key") }
                    .padding(.horizontal, 14).padding(.bottom, 6)
            }
            SettingsRow(title: "Also hold", divider: true) {
                VStack(alignment: .trailing, spacing: 4) {
                    menu(Choices.talkCombo, model.binding(\.talkCombo, "talk_combo"))
                    if let note = model.talkNotes["talk_combo"], !note.line.isEmpty {
                        TalkClashLine(note: note) { model.useFix("talk_combo") }
                    } else if !model.talkComboNote.isEmpty {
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
                switch TalkKeyRecording.result(e) {
                case .wait: return
                case .cancel: stopRecording()
                case .refused(let why):
                    refused = why
                    stopRecording()
                case .value(let value):
                    model.talkKey = value
                    model.change("talk_key", value)
                    stopRecording()
                }
            }
            return nil  // swallowed: recording a key must not type it into the window
        }
    }

    private func stopRecording() {
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
        model.recording = false
    }
}

/// Who else answers to one talk key, from `spacedive.settings get --json` › "talk" (spacedive/voice/hotkey.py talk_notes).
struct TalkNote: Equatable {
    var label: String
    var line: String
    var fixValue: String?
    var fixLabel: String?

    static let settings: Set<String> = ["talk_key", "talk_combo"]

    static func all(_ any: Any?) -> [String: TalkNote] {
        var out: [String: TalkNote] = [:]
        for (name, raw) in any as? [String: Any] ?? [:] {
            guard let d = raw as? [String: Any] else { continue }
            let fix = d["fix"] as? [String: Any]
            out[name] = TalkNote(label: d["label"] as? String ?? "", line: d["line"] as? String ?? "",
                                 fixValue: fix?["value"] as? String, fixLabel: fix?["label"] as? String)
        }
        return out
    }
}

/// One plain line under a clashing talk key, and the one-click switch to a free key.
struct TalkClashLine: View {
    let note: TalkNote
    var light = true
    let fix: () -> Void

    var body: some View {
        VStack(alignment: light ? .trailing : .leading, spacing: 4) {
            Text(note.line).font(SD.Font.caption).foregroundStyle(light ? SD.ink2 : Color.white.opacity(0.62))
                .multilineTextAlignment(light ? .trailing : .leading).fixedSize(horizontal: false, vertical: true)
            if let label = note.fixLabel {
                Button(note.fixValue == "off" ? "Turn it off" : "Use \(label)", action: fix)
                    .buttonStyle(.link).font(SD.Font.caption)
            }
        }
        .frame(maxWidth: light ? .infinity : nil, alignment: light ? .trailing : .leading)
    }
}

/// Recording a talk key: any key with ⌃, ⌥ or ⌘, an F key, the key left of 1, or a modifier held on its own
/// (right ⌥, right ⌘, right ⌃, fn). Esc cancels. Shared by Settings and onboarding.
enum TalkKeyRecording {
    enum Result: Equatable { case wait, cancel, refused(String), value(String) }
    /// Modifier keys that can be held on their own, and the setting each saves.
    static let heldKeys: [Int: String] = [61: "right_option", 63: "fn", 54: "key:54", 62: "key:62"]

    static func result(_ e: NSEvent) -> Result {
        if e.type == .flagsChanged {
            let code = Int(e.keyCode)
            // Only the key going down counts (its flag is set); left ⌘/⌃/⌥/⇧ wait for the rest of the chord.
            guard let value = heldKeys[code], isDown(code, e.modifierFlags) else { return .wait }
            return .value(value)
        }
        guard e.type == .keyDown else { return .wait }
        if e.keyCode == 53 && e.modifierFlags.intersection([.shift, .control, .option, .command]).isEmpty { return .cancel }
        return result(keyCode: Int(e.keyCode), flags: e.modifierFlags.intersection([.shift, .control, .option, .command]),
                      typed: e.charactersIgnoringModifiers ?? "")
    }

    static func result(keyCode: Int, flags: NSEvent.ModifierFlags, typed: String) -> Result {
        if let why = TalkKeyRule.refusal(keyCode: keyCode, flags: flags, typed: typed) { return .refused(why) }
        let mods = flags.rawValue
        return .value(keyCode == 96 && mods == 0 ? "f5" : "key:\(keyCode)" + (mods != 0 ? ":\(mods)" : ""))
    }

    static func isDown(_ code: Int, _ flags: NSEvent.ModifierFlags) -> Bool {
        switch code {
        case 61: return flags.contains(.option)
        case 54: return flags.contains(.command)
        case 62: return flags.contains(.control)
        case 63: return flags.contains(.function)
        default: return false
        }
    }
}

/// Keys that make a poor talk key: holding them would type, or they belong to macOS and every app.
enum TalkKeyRule {
    /// F1–F20 (key codes on Apple keyboards): fine on their own.
    static let functionKeys: Set<Int> = [122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106,
                                         64, 79, 80, 90]
    /// The key left of 1 (§ on ISO, ` on ANSI; ISO boards also send 50): our own talk key, fine on its own.
    static let sectionKeys: Set<Int> = [10, 50]
    static let escape = 53

    /// Shortcuts macOS (or every app) already answers to, US key codes: holding one would also do this.
    static let taken: [(key: Int, mods: NSEvent.ModifierFlags, what: String)] = [
        (49, [.command], "opens Spotlight"), (49, [.option, .command], "searches in Finder"),
        (49, [.control, .command], "opens Emoji & Symbols"), (49, [.shift, .command], "opens the text field"),
        (48, [.command], "switches apps"), (48, [.shift, .command], "switches apps"), (50, [.command], "switches windows"),
        (12, [.command], "quits the app"), (12, [.shift, .command], "logs out"), (12, [.control, .command], "locks the screen"),
        (53, [.option, .command], "opens Force Quit"), (13, [.command], "closes the window"), (4, [.command], "hides the app"),
        (4, [.option, .command], "hides the other apps"), (46, [.command], "minimises the window"),
        (43, [.command], "opens the app's settings"), (3, [.control, .command], "turns on full screen"),
        (8, [.command], "copies"), (9, [.command], "pastes"), (7, [.command], "cuts"), (6, [.command], "undoes"),
        (6, [.shift, .command], "redoes"), (0, [.command], "selects all"), (1, [.command], "saves"), (35, [.command], "prints"),
        (45, [.command], "makes a new window"), (31, [.command], "opens a file"), (3, [.command], "finds"),
        (17, [.command], "opens a new tab"), (20, [.shift, .command], "takes a screenshot"),
        (21, [.shift, .command], "takes a screenshot"), (23, [.shift, .command], "opens the screenshot tools"),
        (20, [.control, .shift, .command], "copies a screenshot"), (21, [.control, .shift, .command], "copies a screenshot"),
        (44, [.shift, .command], "opens Help"), (126, [.control], "opens Mission Control"),
        (125, [.control], "shows the app's windows"), (123, [.control], "switches Spaces"), (124, [.control], "switches Spaces"),
    ]

    static func refusal(keyCode: Int, flags: NSEvent.ModifierFlags, typed: String) -> String? {
        if keyCode == escape { return "Esc stays the stop key. Pick another." }
        let plain = flags.subtracting(.shift).isEmpty
        if plain && !sectionKeys.contains(keyCode) && !functionKeys.contains(keyCode) {
            if [36, 48, 49, 51, 76, 117].contains(keyCode) {
                return "Return, Tab, Space and Delete are needed for typing. Add ⌃ or ⌥."
            }
            let name = typed.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            return (name.isEmpty || name.unicodeScalars.contains { $0.value >= 0xF700 } ? "That key" : name)
                + " is needed on its own. Pick a key with ⌃, ⌥ or ⌘, or an F key."
        }
        if let hit = taken.first(where: { $0.key == keyCode && $0.mods == flags }) {
            return "That shortcut \(hit.what) on every Mac. Pick another."
        }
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
            case .noCredits:
                Image(systemName: "exclamationmark.circle.fill").foregroundStyle(SD.red)
                Text("No credits left. Add some on openrouter.ai")
            case .keyLimit:
                Image(systemName: "exclamationmark.circle.fill").foregroundStyle(SD.red)
                Text("This key reached its spending limit")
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
                                         "microphone": "Hear you", "speech": "Your words live while you hold the key",
                                         "screen_recording": "See canvases, games, timelines and grids"]

    var body: some View {
        SettingsGroup(footer: "macOS gives these to Spacedive.app. Microphone is asked the first time you talk.") {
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
                        } else if p.id == "speech" && !p.detail.hasPrefix("denied") {
                            Text("Optional").font(SD.Font.callout).foregroundStyle(SD.ink2)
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
