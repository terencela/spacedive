// First-launch onboarding as a descent: Skydive jumps from 4,000 m, Spacedive from 39,000. A slim altitude rail on
// the left (Welcome 39,000 m → Ready on the ground) with one blue→violet marker that springs down a stop per page;
// the page itself sits on a navy→ink night sky, and only the last page shows the curve of the earth.
// Pages: welcome, the permissions (live; Screen Recording optional; moves on by itself), the model (a key already in
// the Keychain or a configured provider is used as is, with a Change link; otherwise what already works on this Mac
// comes first and is preselected: a ChatGPT plan Codex is signed in to, a saved key, a local model on disk, from
// spacedive/accounts.py), what stays and what goes out, a talk-key practice run that opens the Notes app (checked live from
// the transcript), ready → onboarded.
// Every page change is saved (spacedive/setup.py save_progress), so a window closed half way opens again where it was.
// The on-device speech model comes in while the window is open (SpeechFetch.swift), without holding any page.
//
// Permissions are read in this process (the buddy runs inside Spacedive.app's process tree, so macOS answers for
// the app): AXIsProcessTrusted, CGPreflightListenEventAccess, CGPreflightScreenCaptureAccess and
// AVCaptureDevice.authorizationStatus. None of them ever shows a prompt; "Turn on" only opens the right pane of System Settings.
import AppKit
import AVFoundation
import Combine
import SwiftUI

// MARK: - Permissions

enum PermissionKind: String, CaseIterable, Identifiable {
    case accessibility, inputMonitoring = "input_monitoring", screen = "screen_recording", microphone
    var id: String { rawValue }
    var title: String {
        switch self {
        case .accessibility: return "Accessibility"
        case .inputMonitoring: return "Input Monitoring"
        case .screen: return "Screen Recording"
        case .microphone: return "Microphone"
        }
    }
    var why: String {
        switch self {
        case .accessibility: return "Click and type for you"
        case .inputMonitoring: return "Notice when you hold the talk key"
        case .screen: return "See apps that have few controls to read"
        case .microphone: return "Hear what you ask"
        }
    }
    var symbol: String {
        switch self {
        case .accessibility: return "cursorarrow.click.2"
        case .inputMonitoring: return "keyboard"
        case .screen: return "macwindow"
        case .microphone: return "mic"
        }
    }
    /// Screen Recording only helps vision on apps with few controls: optional, never counted as "still off".
    var required: Bool { self != .screen }
    static var requiredCases: [PermissionKind] { allCases.filter(\.required) }
    var pane: String {
        switch self {
        case .accessibility: return "Privacy_Accessibility"
        case .inputMonitoring: return "Privacy_ListenEvent"
        case .screen: return "Privacy_ScreenCapture"
        case .microphone: return "Privacy_Microphone"
        }
    }
}

enum PermissionProbe {
    /// Read-only checks. Never prompts.
    static func granted(_ k: PermissionKind) -> Bool {
        switch k {
        case .accessibility: return AXIsProcessTrusted()
        case .inputMonitoring: return CGPreflightListenEventAccess()
        case .screen: return CGPreflightScreenCaptureAccess()
        case .microphone: return AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        }
    }

    static func openPane(_ k: PermissionKind) {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(k.pane)") {
            NSWorkspace.shared.open(url)
        }
    }
}

// MARK: - Backend (Python owns the Keychain and the settings file)

protocol OnboardingBackend: AnyObject {
    func storeKey(_ name: String, _ key: String) async -> [String: Any]
    func set(_ name: String, _ value: String) async -> [String: Any]
    /// [{"id":"chatgpt","status":"ok|missing|off","fix":…}, …] from spacedive.brain.providers.describe
    func zeroKey() async -> [[String: Any]]
    /// `spacedive.settings get --json`: {"settings": {"provider": …}, "keys": {"openrouter": "9f3a", "gemini": "", …}}
    func snapshot() async -> [String: Any]
    func markOnboarded() async
    /// `spacedive.accounts --json`: {"routes": [{"id","title","detail","ready","fix"}, …], "pick": "chatgpt"}
    func accounts() async -> [String: Any]
    /// The furthest page reached (`spacedive.setup progress PAGE`).
    func saveProgress(_ page: String) async
    /// Where Python runs, for the speech model fetch (nil: no fetch).
    var pythonRoot: (python: String, root: String)? { get }
    /// macOS's own request for one switch, made by the app's Python (`spacedive.setup request ID`), so Spacedive is listed.
    func requestPermission(_ id: String) async
}

/// Backends that only stand in (snapshots, checks) find nothing, save nothing and fetch nothing.
extension OnboardingBackend {
    func accounts() async -> [String: Any] { [:] }
    func saveProgress(_ page: String) async {}
    var pythonRoot: (python: String, root: String)? { nil }
    func requestPermission(_ id: String) async {}
}

extension PythonSettingsBackend: OnboardingBackend {
    func zeroKey() async -> [[String: Any]] {
        (await command(["-m", "spacedive.settings", "providers", "--json"], timeout: 20))["providers"] as? [[String: Any]] ?? []
    }
    func snapshot() async -> [String: Any] { await load() }
    func markOnboarded() async { _ = await command(["-m", "spacedive.settings", "onboarded"]) }
    func accounts() async -> [String: Any] { await command(["-m", "spacedive.accounts", "--json"], timeout: 20) }
    func saveProgress(_ page: String) async { _ = await command(["-m", "spacedive.setup", "progress", page], timeout: 10) }
    var pythonRoot: (python: String, root: String)? { (python, root) }
    func requestPermission(_ id: String) async { _ = await command(["-m", "spacedive.setup", "request", id], timeout: 70) }
}

// MARK: - Model

@MainActor
final class OnboardingModel: ObservableObject {
    static let shared = OnboardingModel()

    enum Step: Int, CaseIterable, Identifiable {
        case welcome, permissions, model, privacy, talk, done
        var id: Int { rawValue }
        /// The name saved as progress and sent as `page` (spacedive/setup.py PAGES).
        var key: String { String(describing: self) }
        init?(key: String) {
            guard let s = Self.allCases.first(where: { $0.key == key }) else { return nil }
            self = s
        }
        /// The word on the rail.
        var title: String {
            switch self {
            case .welcome: return "Welcome"
            case .permissions: return "Permissions"
            case .model: return "Model"
            case .privacy: return "Privacy"
            case .talk: return "Practice"
            case .done: return "Ready"
            }
        }
        /// Where the descent is: 39,000 m at the top, the ground at Ready.
        var altitude: String {
            switch self {
            case .welcome: return "39,000 m"
            case .permissions: return "30,000 m"
            case .model: return "20,000 m"
            case .privacy: return "10,000 m"
            case .talk: return "4,000 m"
            case .done: return "Ground"
            }
        }
    }

    /// A model that already works (a key in the Keychain or a configured provider): used as is unless you change it.
    struct Existing: Equatable {
        let id: String      // openrouter | gemini | chatgpt
        let title: String   // "Using your OpenRouter key"
        let detail: String
    }

    @Published var step: Step = .welcome
    /// Which way the last move went (the page slides with the descent, and back up when you go back).
    @Published var forward = true
    @Published var granted: [PermissionKind: Bool] = [:]
    @Published var brain = "openrouter"  // openrouter | chatgpt | demo | local
    @Published var keyDraft = ""
    @Published var keyEnding = ""
    @Published var keyNote: String?
    @Published var savingKey = false
    /// A key was saved or a model chosen here: the running engine restarts once at the end to use it.
    private var modelChanged = false
    /// The model choice could not be written (the helper gave no "ok"): said under Continue, the page stays.
    @Published var saveNote: String?
    nonisolated static let saveFailed = "Could not save. See spacedive log"
    @Published var chatgpt: (ok: Bool, fix: String)?
    /// The model choices in the order spacedive/accounts.py found them: what already works on this Mac first.
    @Published var order: [String] = OnboardingModel.defaultOrder
    /// Per choice: what spacedive/accounts.py found (the row's detail; ready = works now, nothing to set up).
    @Published var found: [String: (detail: String, ready: Bool)] = [:]
    /// The person picked a choice themselves: what is found later never moves the selection.
    private var picked = false
    let speech = SpeechFetch()
    @Published var existing: Existing?
    /// "Change" pressed on the existing model: the choice list is back.
    @Published var changingModel = false
    @Published var talkKey = "§"
    @Published var talkCombo = ""  // "⌃Space" when the held chord is on
    /// "§ or ⌃Space" for the headings.
    var talkKeys: String { talkCombo.isEmpty ? talkKey : talkCombo }  // one key to show: ⌃Space
    @Published var listening = false
    @Published var heard = ""
    @Published var practiceOK = false
    /// Who else uses the talk keys, and the free key one click away (spacedive/voice/clashes.py via `spacedive.settings get`).
    @Published var talkNotes: [String: TalkNote] = [:]
    /// "Change" pressed: the next key or held modifier becomes the talk key.
    @Published var recordingKey = false
    @Published var keyRefused = ""
    private var keyMonitor: Any?

    var backend: OnboardingBackend?
    var onFinish: () -> Void = {}
    var probe: (PermissionKind) -> Bool = PermissionProbe.granted
    private var timer: Timer?
    private var advancing = false

    /// The switches Spacedive needs (Screen Recording is optional and never holds the page).
    var allGranted: Bool { PermissionKind.requiredCases.allSatisfy { granted[$0] == true } }
    /// Called once per switch that turns on while the window is open (main.swift sends it to Python).
    var onGranted: (PermissionKind) -> Void = { k in emit(["event": "permission", "id": k.rawValue, "on": true]) }
    private var polled = false

    nonisolated static let defaultOrder = ["openrouter", "chatgpt", "local"]

    func start() {
        poll()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
        Task { [weak self] in
            guard let self, let b = self.backend else { return }
            self.adopt(await b.snapshot())
        }
        Task { [weak self] in
            guard let self, let b = self.backend else { return }
            self.adoptAccounts(await b.accounts())
        }
        if let pr = backend?.pythonRoot { speech.start(python: pr.python, root: pr.root) }
    }

    /// What spacedive/accounts.py found: the choices in its order (Demo stays last on the page), the ChatGPT row's state
    /// from the same check (no second probe), and its pick preselected unless the person already chose.
    func adoptAccounts(_ json: [String: Any]) {
        let routes = json["routes"] as? [[String: Any]] ?? []
        guard !routes.isEmpty else { return }
        var seen: [String] = [], facts: [String: (detail: String, ready: Bool)] = [:]
        for r in routes {
            guard let id = r["id"] as? String, Self.defaultOrder.contains(id) else { continue }
            seen.append(id)
            facts[id] = (r["detail"] as? String ?? "", r["ready"] as? Bool ?? false)
            if id == "chatgpt" {
                let ok = r["ready"] as? Bool ?? false
                chatgpt = (ok, ok ? "" : Self.sentence(r["detail"] as? String, r["fix"] as? String))
            }
        }
        order = Self.merged(seen)
        found = facts
        if !picked && !keepsExisting, let p = json["pick"] as? String, order.contains(p) { brain = p }
    }

    /// The found order, then any choice it left out in the page's own order.
    nonisolated static func merged(_ seen: [String]) -> [String] {
        var out: [String] = []
        for id in seen + defaultOrder where !out.contains(id) && defaultOrder.contains(id) { out.append(id) }
        return out
    }

    /// "What is true. What to do." from a row's detail and fix (spacedive/brain/providers.SIGN_IN_WORDS).
    nonisolated static func sentence(_ detail: String?, _ fix: String?) -> String {
        let parts = [detail, fix].compactMap { $0?.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        return parts.isEmpty ? "Spacedive couldn't check Codex just now. Settings › Model checks it again." : parts.joined(separator: ". ")
    }

    /// Reads what is already set up (keys by their last four, the provider setting) into the model page.
    func adopt(_ snap: [String: Any]) {
        takeTalk(snap["talk"])
        keyEnding = (snap["keys"] as? [String: String])?["openrouter"] ?? ""
        existing = Self.existingModel(snap)
        if let e = existing, ["openrouter", "chatgpt"].contains(e.id) { brain = e.id }
    }

    /// The talk keys as the snapshot names them: the labels in the headings follow a key changed here.
    func takeTalk(_ any: Any?) {
        let notes = TalkNote.all(any)
        guard !notes.isEmpty else { return }
        talkNotes = notes
        if let k = notes["talk_key"]?.label, !k.isEmpty { talkKey = k }
        talkCombo = notes["talk_combo"]?.label ?? ""
    }

    /// Save a talk key setting; the running engine listens on it within a second (no restart).
    func setTalk(_ name: String, _ value: String) {
        guard let backend else { return }
        Task {
            _ = await backend.set(name, value)
            takeTalk(await backend.snapshot()["talk"])
        }
    }

    func setTalkKey(_ value: String, chordOff: Bool) {
        guard let backend else { return }
        Task {
            _ = await backend.set("talk_key", value)
            if chordOff { _ = await backend.set("talk_combo", "off") }
            takeTalk(await backend.snapshot()["talk"])
        }
    }

    func startRecordingKey() {
        if recordingKey { stopRecordingKey(); return }
        keyRefused = ""
        recordingKey = true
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .flagsChanged]) { [weak self] e in
            MainActor.assumeIsolated {
                guard let self else { return }
                switch TalkKeyRecording.result(e) {
                case .wait: return
                case .cancel: self.stopRecordingKey()
                case .refused(let why):
                    self.keyRefused = why
                    self.stopRecordingKey()
                case .value(let v):
                    self.stopRecordingKey()
                    // The page shows one key: the recorded one replaces it, so the chord (⌃Space) steps aside.
                    self.setTalkKey(v, chordOff: !self.talkCombo.isEmpty)
                }
            }
            return nil
        }
    }

    func stopRecordingKey() {
        if let m = keyMonitor { NSEvent.removeMonitor(m) }
        keyMonitor = nil
        recordingKey = false
    }

    /// The talk key the practice shows: the clash line of the key in the heading.
    var shownNote: (setting: String, note: TalkNote)? {
        for name in talkCombo.isEmpty ? ["talk_key"] : ["talk_combo", "talk_key"] {
            if let n = talkNotes[name], !n.line.isEmpty { return (name, n) }
        }
        return nil
    }

    func useFix(_ setting: String) {
        guard let v = talkNotes[setting]?.fixValue else { return }
        setTalk(setting, v)
    }

    /// The model Spacedive would use right now without asking, or nil when it still needs one.
    /// A provider you picked wins over a key that merely sits in the Keychain (spacedive/brain/providers.py does the same).
    nonisolated static func existingModel(_ snap: [String: Any]) -> Existing? {
        let keys = snap["keys"] as? [String: String] ?? [:]
        let provider = (snap["settings"] as? [String: Any])?["provider"] as? String ?? "auto"
        let openrouter = keys["openrouter"] ?? "", gemini = keys["gemini"] ?? ""
        let gem = Existing(id: "gemini", title: "Using your Gemini key", detail: "Saved in your Keychain, ends in \(gemini).")
        if provider == "chatgpt" {
            return Existing(id: "chatgpt", title: "Using ChatGPT through Codex", detail: "Your ChatGPT sign-in in the Codex CLI, as set in Settings.")
        }
        if provider == "gemini" && !gemini.isEmpty { return gem }
        if !openrouter.isEmpty {
            return Existing(id: "openrouter", title: "Using your OpenRouter key", detail: "Saved in your Keychain, ends in \(openrouter).")
        }
        if !gemini.isEmpty { return gem }
        return nil
    }

    /// "Turn on": macOS is asked first (through the app's Python, so Spacedive appears in the Privacy list), then the
    /// pane opens. Without a backend: the pane only.
    func turnOn(_ k: PermissionKind) {
        guard let backend else { PermissionProbe.openPane(k); return }
        Task {
            await backend.requestPermission(k.rawValue)
            PermissionProbe.openPane(k)
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        polled = false
        speech.stop()
    }

    /// Opens on a named page: "permissions" after setup found a switch off or after its own restart, or the first
    /// page not finished yet (spacedive/setup.py resume_page). No page: where the window already is.
    func open(page: String?) {
        if let page, let s = Step(key: page) { go(s) }
    }

    func poll() {
        let before = allGranted
        let was = granted
        for k in PermissionKind.allCases { granted[k] = probe(k) }
        // Only real flips (off → on) after the first read: Python restarts once after Input Monitoring.
        if polled {
            for k in PermissionKind.allCases where granted[k] == true && was[k] != true { onGranted(k) }
        }
        polled = true
        // The permission page goes on by itself once the last switch is on.
        if step == .permissions && allGranted && !before && !advancing {
            advancing = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.9) { [weak self] in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.advancing = false
                    if self.step == .permissions { self.next() }
                }
            }
        }
    }

    func go(_ s: Step) {
        guard s != step else { return }
        forward = s.rawValue > step.rawValue
        step = s
        if let b = backend {
            let key = s.key
            Task { await b.saveProgress(key) }  // the furthest page reached; Python keeps the furthest
        }
    }

    func next() {
        if let n = Step(rawValue: step.rawValue + 1) { go(n) }
    }

    func back() {
        if let p = Step(rawValue: step.rawValue - 1) { go(p) }
    }

    func choose(_ b: String) {
        picked = true
        brain = b
        keyNote = nil
        saveNote = nil
        if b == "chatgpt" && chatgpt == nil {
            Task { [weak self] in
                guard let self, let backend = self.backend else { return }
                let rows = await backend.zeroKey()
                let row = rows.first { $0["id"] as? String == "chatgpt" }
                let ok = row?["status"] as? String == "ok"
                self.chatgpt = (ok, ok ? "" : Self.sentence(row?["detail"] as? String, row?["fix"] as? String))
            }
        }
    }

    /// "Change" on the model that is already set up: back to the list, starting from what is in use.
    func changeModel() {
        changingModel = true
        choose(existing?.id == "chatgpt" ? "chatgpt" : "openrouter")
    }

    /// The existing model is kept as it is (nothing is written) unless "Change" was pressed.
    var keepsExisting: Bool { existing != nil && !changingModel }

    func saveKey() {
        let key = keyDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty, let backend else { return }
        savingKey = true
        Task { [weak self] in
            let r = await backend.storeKey("openrouter", key)
            guard let self else { return }
            self.savingKey = false
            if let err = r["error"] as? String { self.keyNote = err; return }
            guard (r["ok"] as? Bool) == true else { self.keyNote = Self.saveFailed; return }
            self.keyEnding = r["ending"] as? String ?? String(key.suffix(4))
            self.keyDraft = ""
            self.keyNote = nil
            self.modelChanged = true
        }
    }

    /// Applies the brain choice, then goes on. A model that already works is left exactly as it is.
    func confirmBrain() {
        if keepsExisting { next(); return }
        let b = brain
        guard let backend else { next(); return }
        Task { [weak self] in
            let r: [String: Any]
            switch b {
            case "chatgpt": r = await backend.set("provider", "chatgpt")
            case "demo": r = await backend.set("mode", "dry_run")
            case "local": r = await backend.set("local", "on")
            default: r = await backend.set("provider", "auto")
            }
            guard let self else { return }
            guard (r["ok"] as? Bool) == true else { self.saveNote = r["error"] as? String ?? Self.saveFailed; return }
            if b == "demo" { PanelStore.shared.mode = "dry_run" }
            self.saveNote = nil
            self.modelChanged = true
            self.next()
        }
    }

    var canContinueBrain: Bool {
        if keepsExisting { return true }
        switch brain {
        case "openrouter": return !keyEnding.isEmpty
        case "chatgpt": return chatgpt?.ok == true
        default: return true
        }
    }

    // Live practice, fed by the same stream as the notch pill (main.swift).
    func listenStart() {
        listening = true
        if !practiceOK { heard = "" }
    }

    func partial(_ text: String) {
        guard step == .talk, !practiceOK else { return }
        heard = text
        if Self.matchesPractice(text) {
            practiceOK = true
            listening = false
        }
    }

    func listenEnd() { listening = false }

    nonisolated static func matchesPractice(_ text: String) -> Bool {
        let t = text.lowercased().folding(options: .diacriticInsensitive, locale: nil)
            .components(separatedBy: CharacterSet.letters.inverted).filter { !$0.isEmpty }.joined(separator: " ")
        return t.contains("open notes") || t.contains("offne notizen") || t.contains("open the notes")
            || t.contains("open my notes") || t.contains("notes app")
    }

    func finish() {
        stop()
        Task { [weak self] in
            await self?.backend?.markOnboarded()
            // The engine read its model at start: it restarts once to use what was chosen here (spacedive/setup.py).
            if self?.modelChanged == true { emit(["event": "model_changed"]) }
            self?.onFinish()
        }
    }
}

// MARK: - The altitude rail

/// A hairline from 39,000 m down to the ground with a stop per page. The stretch already descended carries a faint
/// blue→violet trail; the marker springs (critically damped) to the current stop. Passed stops take you back up.
struct DescentRail: View {
    let step: OnboardingModel.Step
    var go: (OnboardingModel.Step) -> Void = { _ in }

    static let width: CGFloat = 184
    static let lineX: CGFloat = 38
    static let top: CGFloat = 86
    /// The ground stop sits level with the footer button (window height − bottom padding − half a button).
    static let bottomInset: CGFloat = 49

    static func y(_ i: Int, height: CGFloat) -> CGFloat {
        top + (height - top - bottomInset) * CGFloat(i) / CGFloat(OnboardingModel.Step.allCases.count - 1)
    }

    var body: some View {
        GeometryReader { g in
            let h = g.size.height, x = Self.lineX
            let cur = step.rawValue
            let y0 = Self.y(0, height: h), yc = Self.y(cur, height: h), yEnd = Self.y(5, height: h)
            ZStack(alignment: .topLeading) {
                Rectangle().fill(SD.Descent.rail)
                    .frame(width: 1, height: yEnd - y0)
                    .position(x: x, y: (y0 + yEnd) / 2)
                Rectangle().fill(SD.Descent.trail)
                    .frame(width: 1.5, height: max(0.01, yc - y0))
                    .position(x: x, y: (y0 + yc) / 2)
                    .animation(SD.Motion.reduce ? nil : SD.Motion.soft, value: cur)
                ForEach(OnboardingModel.Step.allCases) { s in
                    stopMark(s, passed: s.rawValue < cur).position(x: x, y: Self.y(s.rawValue, height: h))
                }
                marker
                    .position(x: x, y: yc)
                    .animation(SD.Motion.reduce ? nil : SD.Motion.soft, value: cur)
                ForEach(OnboardingModel.Step.allCases) { s in
                    label(s, cur: cur)
                        .position(x: x + 20 + 60, y: Self.y(s.rawValue, height: h) + 7)
                }
            }
        }
        .frame(width: Self.width)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Setup progress")
    }

    @ViewBuilder private func stopMark(_ s: OnboardingModel.Step, passed: Bool) -> some View {
        if s == .done {
            // The ground: a short level line instead of a dot.
            Capsule().fill(passed ? SD.Descent.tickPassed : SD.Descent.tick).frame(width: 13, height: 1.5)
        } else {
            Circle().fill(passed ? SD.Descent.tickPassed : SD.Descent.tick).frame(width: 4.5, height: 4.5)
        }
    }

    private var marker: some View {
        ZStack {
            Circle().fill(SD.Descent.markerLow.opacity(0.22)).frame(width: 22, height: 22).blur(radius: 4)
            Circle().fill(SD.Descent.marker).frame(width: 10, height: 10)
            Circle().strokeBorder(.white.opacity(0.85), lineWidth: 1.25).frame(width: 10, height: 10)
        }
        .shadow(color: SD.Descent.markerLow.opacity(0.6), radius: 6)
        .accessibilityHidden(true)
    }

    private func label(_ s: OnboardingModel.Step, cur: Int) -> some View {
        let here = s.rawValue == cur, passed = s.rawValue < cur
        return Button { go(s) } label: {
            VStack(alignment: .leading, spacing: 2) {
                Text(s.title)
                    .font(.system(size: 13, weight: here ? .semibold : .regular))
                    .foregroundStyle(.white.opacity(here ? 0.96 : passed ? 0.62 : 0.40))
                Text(s.altitude)
                    .font(SD.Font.altitude)
                    .foregroundStyle(.white.opacity(here ? 0.50 : 0.26))
            }
            .frame(width: 120, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!passed || step == .done)
        .animation(.easeOut(duration: SD.Motion.fast), value: cur)
        .accessibilityLabel("\(s.title), \(s.altitude)")
        .accessibilityAddTraits(here ? .isSelected : [])
    }
}

// MARK: - The ground

/// The curve of the earth under the last page: a dark planet whose rim catches violet and blue light.
struct Horizon: View {
    var body: some View {
        GeometryReader { g in
            let w = g.size.width, h = g.size.height
            // Sized so the rim is off the window before it reaches the rail labels, and crests about level with Ground.
            let d: CGFloat = 1500, cx = w * 0.6
            let crest = h - 62
            ZStack {
                // Air above the rim: an elliptical glow that fades to nothing at its own edge.
                Ellipse()
                    .fill(EllipticalGradient(colors: [SD.Descent.horizon.opacity(0.34), SD.Descent.horizonBlue.opacity(0.12), .clear],
                                             center: .center, startRadiusFraction: 0, endRadiusFraction: 0.5))
                    .frame(width: w * 1.1, height: 200)
                    .position(x: cx, y: crest + 6)
                    .blur(radius: 10)
                Circle()
                    .fill(LinearGradient(colors: [Color(nsColor: NSColor(companionHex: 0x0B1030)), SD.Descent.planet],
                                         startPoint: .top, endPoint: UnitPoint(x: 0.5, y: 0.06)))
                    .frame(width: d, height: d)
                    .position(x: cx, y: crest + d / 2)
                Circle()
                    .stroke(LinearGradient(colors: [SD.Descent.horizon.opacity(0.9), SD.Descent.horizonBlue.opacity(0.0)],
                                           startPoint: .top, endPoint: UnitPoint(x: 0.5, y: 0.07)), lineWidth: 5)
                    .frame(width: d, height: d)
                    .position(x: cx, y: crest + d / 2)
                    .blur(radius: 6)
                Circle()
                    .stroke(LinearGradient(colors: [Color.white.opacity(0.7), SD.Descent.horizon.opacity(0.55), SD.Descent.horizonBlue.opacity(0)],
                                           startPoint: .top, endPoint: UnitPoint(x: 0.5, y: 0.05)), lineWidth: 1)
                    .frame(width: d, height: d)
                    .position(x: cx, y: crest + d / 2)
            }
            .frame(width: w, height: h)
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

// MARK: - The arrow

/// The app icon's pointer (apps/mac/app/icon/icon-1024.png): a crisp, sharp white arrow, traced from the icon.
/// Onboarding draws its own so it never borrows the companion's shape.
struct DescentArrowShape: Shape {
    func path(in r: CGRect) -> Path {
        // Tip, right wing, notch, tail, in the icon's 310 x 390 box.
        func p(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: r.minX + x * r.width, y: r.minY + y * r.height) }
        var path = Path()
        path.move(to: p(0, 0))
        path.addLine(to: p(1, 0.59))
        path.addLine(to: p(0.532, 0.654))
        path.addLine(to: p(0.29, 1))
        path.closeSubpath()
        return path
    }
}

/// The arrow with a short blue→violet comet streak trailing behind it.
struct DescentArrow: View {
    var size: CGFloat = 16
    var body: some View {
        ZStack(alignment: .topLeading) {
            // The streak runs back from the arrow's body, away from the tip, and fades out.
            Capsule()
                .fill(LinearGradient(colors: [SD.Descent.markerHi.opacity(0.95), SD.Descent.markerLow.opacity(0.55), SD.Descent.markerLow.opacity(0)],
                                     startPoint: .leading, endPoint: .trailing))
                .frame(width: size * 1.05, height: max(1.5, size * 0.16))
                .rotationEffect(.degrees(51), anchor: .leading)
                .offset(x: size * 0.42, y: size * 0.52)
            DescentArrowShape()
                .fill(.white)
                .frame(width: size * 0.62, height: size * 0.78)
                .shadow(color: SD.Descent.markerLow.opacity(0.5), radius: size * 0.12)
        }
        .frame(width: size * 1.3, height: size * 1.3, alignment: .topLeading)
        .accessibilityHidden(true)
    }
}

// MARK: - View

struct OnboardingView: View {
    @ObservedObject var model: OnboardingModel
    /// Snapshots: no live text fields.
    var still = false

    static let size = CGSize(width: 700, height: 520)

    var body: some View {
        ZStack(alignment: .topLeading) {
            SD.Descent.sky
            if model.step == .done {
                Horizon().transition(.opacity)
            }
            HStack(alignment: .top, spacing: 0) {
                DescentRail(step: model.step) { model.go($0) }
                VStack(alignment: .leading, spacing: 0) {
                    page
                        .id(model.step)
                        .transition(pageTransition)
                    Spacer(minLength: 0)
                    footer
                        .id("footer-\(model.step.rawValue)")
                        .transition(.opacity)
                }
                .padding(.top, 70)
                .padding(.trailing, 48)
                .padding(.bottom, 34)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .frame(width: Self.size.width, height: Self.size.height)
        .environment(\.colorScheme, .dark)
        .ignoresSafeArea()
        .animation(SD.Motion.reduce ? .easeOut(duration: 0.2) : SD.Motion.soft, value: model.step)
    }

    /// Descending: the next page rises in from below and the last one leaves upward (mirrored going back).
    /// Reduce motion: a plain cross-fade.
    private var pageTransition: AnyTransition {
        if SD.Motion.reduce { return .opacity }
        let d: CGFloat = model.forward ? 1 : -1
        return .asymmetric(insertion: .opacity.combined(with: .offset(y: 14 * d)),
                           removal: .opacity.combined(with: .offset(y: -8 * d)))
    }

    private func heading(_ title: String, _ body: String? = nil) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title).font(SD.Font.hero).tracking(-0.5).foregroundStyle(.white)
                .fixedSize(horizontal: false, vertical: true)
            if let body {
                Text(body).font(.system(size: 13.5)).foregroundStyle(.white.opacity(0.62)).lineSpacing(2.5)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: 420, alignment: .leading)
            }
        }
        .padding(.bottom, 26)
    }

    @ViewBuilder private var page: some View {
        VStack(alignment: .leading, spacing: 0) {
            switch model.step {
            case .welcome: welcome
            case .permissions: permissions
            case .model: brain
            case .privacy: privacy
            case .talk: talk
            case .done: done
            }
        }
    }

    // MARK: Footer (one place for the main button on every page)

    @ViewBuilder private var footer: some View {
        HStack(spacing: 12) {
            switch model.step {
            case .welcome:
                Button("Get started") { model.next() }.buttonStyle(SDPrimaryButton())
                note("About two minutes")
            case .permissions:
                if model.allGranted {
                    Button("Continue") { model.next() }.buttonStyle(SDPrimaryButton())
                    note("All set")
                } else {
                    Button("Continue without them") { model.next() }.buttonStyle(SDQuietButton())
                    let left = PermissionKind.requiredCases.filter { model.granted[$0] != true }.count
                    note("\(left) still off. This page moves on by itself.")
                }
            case .model:
                Button("Continue") { model.confirmBrain() }.buttonStyle(SDPrimaryButton()).disabled(!model.canContinueBrain)
                if let n = model.saveNote { Text(n).font(SD.Font.callout).foregroundStyle(SD.red) }
                if !model.canContinueBrain {
                    Button("Try the demo instead") { model.choose("demo") }.buttonStyle(SDLinkButton(color: .white.opacity(0.62)))
                }
            case .privacy:
                Button("Continue") { model.next() }.buttonStyle(SDPrimaryButton())
                note("Local mode keeps all of it on this Mac.")
            case .talk:
                if model.practiceOK {
                    Button("Continue") { model.next() }.buttonStyle(SDPrimaryButton())
                } else {
                    Button("Skip") { model.next() }.buttonStyle(SDQuietButton())
                }
            case .done:
                EmptyView()
            }
            Spacer(minLength: 0)
            if model.step != .welcome && model.step != .done {
                Button("Back") { model.back() }.buttonStyle(SDLinkButton(color: .white.opacity(0.45)))
            }
        }
    }

    private func note(_ text: String) -> some View {
        Text(text).font(SD.Font.callout).foregroundStyle(.white.opacity(0.45))
    }

    /// One grouped list on the night sky: rows split by hairlines, no card per row.
    private func group<C: View>(@ViewBuilder _ rows: () -> C) -> some View {
        VStack(spacing: 0) { rows() }
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(SD.Descent.surface))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(SD.Descent.surfaceLine, lineWidth: 0.5))
    }

    private var divider: some View {
        Rectangle().fill(SD.Descent.surfaceLine).frame(height: 0.5).padding(.leading, 46)
    }

    // MARK: Pages

    private var welcome: some View {
        VStack(alignment: .leading, spacing: 0) {
            heading("Say it, and your Mac does it.",
                    "Spacedive clicks, types and opens things for you while you watch. Setting it up is a short descent.")
            VStack(alignment: .leading, spacing: 14) {
                welcomeLine(key: true, "and say what you want.")
                welcomeLine(arrow: true, "The spark by your pointer shows each step.")
                welcomeLine(symbol: "hand.raised", "Move the mouse and you are back in control.")
            }
        }
    }

    /// One line of the welcome: an icon in a fixed column, then the words. The talk line puts the key itself in the
    /// sentence ("Hold [⌃Space] and say what you want."), sized to its text so a chord is never cut.
    private func welcomeLine(key: Bool = false, arrow: Bool = false, symbol: String = "", _ text: String) -> some View {
        HStack(spacing: 12) {
            Group {
                if key {
                    Image(systemName: "mic").font(.system(size: 13, weight: .regular)).foregroundStyle(.white.opacity(0.7))
                } else if arrow {
                    DescentArrow(size: 15).offset(x: 3, y: -1)
                } else {
                    Image(systemName: symbol).font(.system(size: 13, weight: .regular)).foregroundStyle(.white.opacity(0.7))
                }
            }
            .frame(width: 24)
            if key {
                HStack(spacing: 6) {
                    Text("Hold").font(.system(size: 13)).foregroundStyle(.white.opacity(0.82))
                    Text(model.talkKeys).font(.system(size: 11.5, weight: .medium)).foregroundStyle(.white.opacity(0.88))
                        .padding(.horizontal, 7).frame(minWidth: 22).frame(height: 20)
                        .background(RoundedRectangle(cornerRadius: 5, style: .continuous).fill(.white.opacity(0.08)))
                        .overlay(RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(.white.opacity(0.18), lineWidth: 0.5))
                        .fixedSize()
                    Text(text).font(.system(size: 13)).foregroundStyle(.white.opacity(0.82))
                }
                .accessibilityElement(children: .combine)
            } else {
                Text(text).font(.system(size: 13)).foregroundStyle(.white.opacity(0.82))
            }
        }
    }

    private var permissions: some View {
        VStack(alignment: .leading, spacing: 0) {
            heading("Three switches in System Settings",
                    "macOS wants you to turn these on yourself. Each row checks itself the moment a switch is on.")
            group {
                ForEach(Array(PermissionKind.allCases.enumerated()), id: \.1.id) { i, k in
                    if i > 0 { divider }
                    permissionRow(k)
                }
            }
        }
    }

    private func permissionRow(_ k: PermissionKind) -> some View {
        let on = model.granted[k] == true
        return HStack(spacing: 12) {
            Image(systemName: k.symbol).font(.system(size: 13, weight: .regular))
                .foregroundStyle(on ? SD.Descent.markerHi : .white.opacity(0.62)).frame(width: 22)
            VStack(alignment: .leading, spacing: 2) {
                Text(k.title).font(SD.Font.headline).foregroundStyle(.white.opacity(0.94))
                Text(k.required ? k.why : "\(k.why). Optional").font(SD.Font.callout).foregroundStyle(.white.opacity(0.5))
            }
            Spacer()
            if on {
                HStack(spacing: 5) {
                    Image(systemName: "checkmark").font(.system(size: 10.5, weight: .semibold)).foregroundStyle(SD.Descent.markerHi)
                    Text("On").font(SD.Font.callout).foregroundStyle(.white.opacity(0.62))
                }
                .transition(.opacity.combined(with: .scale(scale: 0.94)))
            } else {
                Button("Turn on") { model.turnOn(k) }.buttonStyle(SDQuietButton(height: 24))
                    .transition(.opacity)
            }
        }
        .padding(.horizontal, 12)
        .frame(height: 54)
        .animation(SD.Motion.snappy, value: on)
        .accessibilityElement(children: .combine)
        .accessibilityValue(on ? "on" : "off")
    }

    private struct Choice { let id, title, detail: String }
    private static let base: [String: Choice] = [
        "openrouter": Choice(id: "openrouter", title: "OpenRouter key", detail: "Any model, pay per use"),
        "chatgpt": Choice(id: "chatgpt", title: "ChatGPT via Codex", detail: "Your ChatGPT sign-in, no key"),
        "local": Choice(id: "local", title: "Local", detail: "Every model runs on this Mac"),
    ]
    private static let demo = Choice(id: "demo", title: "Demo", detail: "Shows where it would click")
    /// What already works comes first (its detail says what was found); Demo always closes the list.
    private var choices: [Choice] {
        model.order.compactMap { id in
            Self.base[id].map { c in
                guard let f = model.found[id], f.ready, !f.detail.isEmpty else { return c }
                return Choice(id: c.id, title: c.title, detail: f.detail)
            }
        } + [Self.demo]
    }

    private var brain: some View {
        VStack(alignment: .leading, spacing: 0) {
            if model.keepsExisting, let e = model.existing {
                heading("Your model is ready", "Spacedive found it on this Mac. You can change it here or later in Settings.")
                existingRow(e)
            } else {
                heading("Choose what does the thinking", "You can change this later in Settings.")
                group {
                    ForEach(Array(choices.enumerated()), id: \.1.id) { i, c in
                        if i > 0 { divider }
                        choiceRow(c)
                    }
                }
            }
        }
        .animation(SD.Motion.snappy, value: model.changingModel)
    }

    private func existingRow(_ e: OnboardingModel.Existing) -> some View {
        group {
            HStack(spacing: 12) {
                Image(systemName: e.id == "chatgpt" ? "person.crop.circle" : "key")
                    .font(.system(size: 13)).foregroundStyle(SD.Descent.markerHi).frame(width: 22)
                VStack(alignment: .leading, spacing: 2) {
                    Text(e.title).font(SD.Font.headline).foregroundStyle(.white.opacity(0.94))
                    Text(e.detail).font(SD.Font.callout).foregroundStyle(.white.opacity(0.5))
                }
                Spacer()
                Button("Change") { model.changeModel() }.buttonStyle(SDLinkButton(color: SD.Descent.markerHi))
            }
            .padding(.horizontal, 12)
            .frame(height: 58)
        }
    }

    private func choiceRow(_ c: Choice) -> some View {
        let on = model.brain == c.id
        return VStack(alignment: .leading, spacing: 0) {
            Button { model.choose(c.id) } label: {
                HStack(spacing: 12) {
                    ZStack {
                        Circle().strokeBorder(.white.opacity(on ? 0 : 0.3), lineWidth: 1)
                        if on {
                            Circle().fill(SD.Descent.marker)
                            Circle().fill(.white).frame(width: 5, height: 5)
                        }
                    }
                    .frame(width: 15, height: 15)
                    .frame(width: 22)
                    Text(c.title).font(SD.Font.headline).foregroundStyle(.white.opacity(on ? 0.96 : 0.82))
                    Text(c.detail).font(SD.Font.callout).foregroundStyle(.white.opacity(0.45)).lineLimit(1)
                    Spacer(minLength: 0)
                }
                .frame(height: 42)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(on ? .isSelected : [])
            if on && c.id == "openrouter" { keyRow.padding(.leading, 34).padding(.bottom, 12) }
            if on && c.id == "chatgpt" { chatgptRow.padding(.leading, 34).padding(.bottom, 12) }
        }
        .padding(.horizontal, 12)
        .animation(SD.Motion.snappy, value: on)
    }

    @ViewBuilder private var keyRow: some View {
        if !model.keyEnding.isEmpty && model.keyDraft.isEmpty {
            HStack(spacing: 6) {
                Image(systemName: "checkmark").font(.system(size: 10.5, weight: .semibold)).foregroundStyle(SD.Descent.markerHi)
                Text("Saved in your Keychain, ends in \(model.keyEnding)").font(SD.Font.callout).foregroundStyle(.white.opacity(0.62))
                Spacer()
                Button("Replace") { model.keyEnding = "" }.buttonStyle(SDLinkButton(color: SD.Descent.markerHi))
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Group {
                        if still {
                            Text(model.keyDraft.isEmpty ? "Paste your OpenRouter key" : String(repeating: "•", count: 18))
                                .foregroundStyle(.white.opacity(model.keyDraft.isEmpty ? 0.35 : 0.9))
                                .frame(maxWidth: .infinity, alignment: .leading)
                        } else {
                            SecureField("", text: $model.keyDraft, prompt: Text("Paste your OpenRouter key").foregroundStyle(.white.opacity(0.35)))
                                .textFieldStyle(.plain)
                                .onSubmit { model.saveKey() }
                        }
                    }
                    .font(SD.Font.body)
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: SD.Radius.field, style: .continuous).fill(.black.opacity(0.28)))
                    .overlay(RoundedRectangle(cornerRadius: SD.Radius.field, style: .continuous).strokeBorder(.white.opacity(0.12), lineWidth: 0.5))
                    Button(model.savingKey ? "Saving" : "Save") { model.saveKey() }.buttonStyle(SDQuietButton())
                        .disabled(model.keyDraft.isEmpty || model.savingKey)
                }
                Text(model.keyNote ?? "It goes into your Keychain. Get one at openrouter.ai/keys.").font(SD.Font.caption)
                    .foregroundStyle(model.keyNote == nil ? .white.opacity(0.4) : SD.red)
            }
        }
    }

    @ViewBuilder private var chatgptRow: some View {
        HStack(alignment: .top, spacing: 6) {
            if let s = model.chatgpt {
                Image(systemName: s.ok ? "checkmark" : "info.circle").font(.system(size: s.ok ? 10.5 : 12, weight: s.ok ? .semibold : .regular))
                    .foregroundStyle(s.ok ? SD.Descent.markerHi : .white.opacity(0.5))
                Text(s.ok ? "\(model.found["chatgpt"]?.detail ?? "Signed in to ChatGPT"). Spacedive will think with it." : s.fix).font(SD.Font.callout).foregroundStyle(.white.opacity(0.62))
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            } else {
                ProgressView().controlSize(.mini)
                Text("Looking for the Codex CLI").font(SD.Font.callout).foregroundStyle(.white.opacity(0.62))
            }
        }
    }

    private var privacy: some View {
        VStack(alignment: .leading, spacing: 0) {
            heading("What stays here, what goes out", "A step sends only what it needs, and only to the model you picked.")
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 8) {
                    privacyRow("waveform", "Your voice, only while you hold", "Audio is recorded only while you hold the talk key, then turned into text by your model provider.")
                    SpeechFetchLine(fetch: model.speech).padding(.leading, 34)
                }
                privacyRow("text.viewfinder", "The words on screen go to your model", "Button and field names from the front window, with what you asked.")
                privacyRow("photo", "A picture only when needed", "Of the front window, when an app has few controls to read. Off in Settings.")
                privacyRow("key", "Keys stay in your Keychain", "Each key is sent only to its own service.")
            }
        }
    }

    private func privacyRow(_ symbol: String, _ title: String, _ detail: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Image(systemName: symbol).font(.system(size: 13)).foregroundStyle(.white.opacity(0.62)).frame(width: 22)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(SD.Font.headline).foregroundStyle(.white.opacity(0.94))
                Text(detail).font(SD.Font.callout).foregroundStyle(.white.opacity(0.5)).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var talk: some View {
        VStack(alignment: .leading, spacing: 0) {
            heading("Hold \(model.talkKeys) and say \u{201C}open Notes\u{201D}",
                    "Let go when you are done, and Spacedive opens Notes. Press \(PanelStore.shared.typeKey) to type instead.")
            HStack(spacing: 14) {
                SDKeycap(text: model.talkKeys, lit: model.listening, large: true)
                VStack(alignment: .leading, spacing: 3) {
                    if model.practiceOK {
                        HStack(spacing: 6) {
                            Image(systemName: "checkmark").font(.system(size: 11, weight: .semibold)).foregroundStyle(SD.Descent.markerHi)
                            Text("Heard you. Notes is opening.").font(SD.Font.headline).foregroundStyle(.white.opacity(0.94))
                        }
                        Text("\u{201C}\(model.heard)\u{201D}").font(SD.Font.callout).foregroundStyle(.white.opacity(0.55)).lineLimit(1)
                    } else if model.listening {
                        Text("Listening").font(SD.Font.headline).foregroundStyle(SD.Descent.markerHi)
                        Text(model.heard.isEmpty ? "Say \u{201C}open Notes\u{201D}" : "\u{201C}\(model.heard)\u{201D}")
                            .font(SD.Font.callout).foregroundStyle(.white.opacity(0.62)).lineLimit(1).truncationMode(.head)
                    } else {
                        Text("Waiting for the key").font(SD.Font.headline).foregroundStyle(.white.opacity(0.94))
                        Text(model.heard.isEmpty ? "Hold it while you speak." : "Heard \u{201C}\(model.heard)\u{201D}. Try once more.")
                            .font(SD.Font.callout).foregroundStyle(.white.opacity(0.55)).lineLimit(1)
                    }
                }
                .animation(SD.Motion.snappy, value: model.listening)
                Spacer(minLength: 0)
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(model.practiceOK ? SD.Descent.surfaceOn : SD.Descent.surface))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(model.practiceOK || model.listening ? SD.Descent.markerHi.opacity(0.45) : SD.Descent.surfaceLine,
                              lineWidth: model.practiceOK || model.listening ? 1 : 0.5))
            .animation(SD.Motion.snappy, value: model.practiceOK)
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Button(model.recordingKey ? "Press a key…" : "Change key") { model.startRecordingKey() }
                    .buttonStyle(.link).font(SD.Font.callout)
                if !model.keyRefused.isEmpty {
                    Text(model.keyRefused).font(SD.Font.caption).foregroundStyle(.white.opacity(0.62))
                        .fixedSize(horizontal: false, vertical: true)
                } else if let shown = model.shownNote {
                    TalkClashLine(note: shown.note, light: false) { model.useFix(shown.setting) }
                }
                Spacer(minLength: 0)
            }
            .padding(.top, 10)
        }
        .onDisappear { model.stopRecordingKey() }
    }

    private var done: some View {
        VStack(alignment: .leading, spacing: 0) {
            heading("You are set.",
                    "Hold \(model.talkKeys) to talk or press \(PanelStore.shared.typeKey) to type, from any app. The arrow in the menu bar shows what is running and what you asked before.")
            Button("Start using Spacedive") { model.finish() }.buttonStyle(SDPrimaryButton())
            SpeechFetchLine(fetch: model.speech, whileFetching: true).padding(.top, 14)
        }
    }
}

// MARK: - Window

@MainActor
final class OnboardingWindow {
    static let shared = OnboardingWindow()
    private var window: NSWindow?
    let model = OnboardingModel.shared

    func show(backend: OnboardingBackend?, page: String? = nil, onClose: @escaping () -> Void = {}) {
        model.backend = backend
        model.open(page: page)
        model.talkKey = PanelStore.shared.talkKey
        model.talkCombo = PanelStore.shared.talkCombo
        let w = window ?? make()
        model.onFinish = { [weak self] in
            self?.window?.close()
            onClose()
        }
        model.start()
        w.center()
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
    }

    private func make() -> NSWindow {
        let size = OnboardingView.size
        let w = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                         styleMask: [.titled, .closable, .fullSizeContentView], backing: .buffered, defer: false)
        w.title = "Welcome to Spacedive"
        w.titlebarAppearsTransparent = true
        w.titleVisibility = .hidden
        w.isMovableByWindowBackground = true
        w.isReleasedWhenClosed = false
        // Always night sky: dark traffic lights, and no white flash before SwiftUI draws.
        w.appearance = NSAppearance(named: .darkAqua)
        w.backgroundColor = NSColor(companionHex: 0x0D1534)
        w.contentView = NSHostingView(rootView: OnboardingView(model: model).ignoresSafeArea())
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: w, queue: .main) { _ in
            MainActor.assumeIsolated { OnboardingModel.shared.stop() }
        }
        window = w
        return w
    }

    static let showNote = Notification.Name("app.spacedive.onboarding.show")
    static let ackNote = Notification.Name("app.spacedive.onboarding.ack")

    /// The running buddy shows onboarding when `spacedive-buddy --onboarding` asks (so the practice hears the engine).
    static func listenForRequests(backend: @escaping () -> OnboardingBackend?) {
        DistributedNotificationCenter.default().addObserver(forName: showNote, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated {
                DistributedNotificationCenter.default().postNotificationName(ackNote, object: nil, userInfo: nil, deliverImmediately: true)
                OnboardingWindow.shared.show(backend: backend())
            }
        }
    }

    /// `spacedive-buddy --onboarding` (spacedive onboarding): ask a running Spacedive to show it; else show it here.
    @MainActor static func runStandalone() -> Never {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        var acked = false
        let token = DistributedNotificationCenter.default().addObserver(forName: ackNote, object: nil, queue: .main) { _ in acked = true }
        DistributedNotificationCenter.default().postNotificationName(showNote, object: nil, userInfo: nil, deliverImmediately: true)
        let until = Date().addingTimeInterval(0.6)
        while !acked && Date() < until { RunLoop.current.run(until: Date().addingTimeInterval(0.05)) }
        DistributedNotificationCenter.default().removeObserver(token)
        if acked { exit(0) }
        OnboardingWindow.shared.show(backend: PythonSettingsBackend()) { NSApp.terminate(nil) }
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: nil, queue: .main) { _ in
            DispatchQueue.main.async { NSApp.terminate(nil) }
        }
        app.run()
        exit(0)
    }
}
