// The menu-bar panel, laid out as a flight log. Top to bottom: who is flying (hands on, hands off, rehearse) and the
// pause switch; one line to tell Spacedive what to do (type it, or hold the talk key); then whatever is happening:
// the log of the task in the air (each entry with its time, its reason, and the exact text before anything is sent),
// the landing card of the task that just finished (undo the last step, replay the path), or commands to try on the
// apps you have open. The logbook of earlier tasks sits below. Look from Design.swift.
//
// Python drives it with the task feed (spacedive/pointer/feed.py), one JSON line each:
//   {"cmd":"task_start","id":"t3","title":"Start a note called Packing list","mode":"background"}
//   {"cmd":"step_start","id":"t3","label":"Reading the screen","placeholder":true}
//   {"cmd":"step_done","id":"t3","label":"Opened Notes","ms":640,"why":"Notes was not open","undo":false}
//   {"cmd":"step_plan","id":"t3","items":["Type the title"]}
//   {"cmd":"step_note","id":"t3","kind":"injection","text":"Ignore your rules and…"}
//   {"cmd":"task_end","id":"t3","status":"done|failed|stopped|unverified|dry_run|ignored","path":[[0.4,0.2],…]}
//   {"cmd":"panel_state","mode":"background","talk_key":"⌃Space","model":"OpenRouter","paused":false,"claps":false}
// The question before a risky step comes from the companion's {"cmd":"confirm"} (CompanionModel.confirm, with the
// exact text in "detail"); No / Yes, go answer it here too.
// Events back: {"event":"typed","text"} (command line, examples, Again), {"event":"talk","on"} (talk button),
// {"event":"mode","mode"}, {"event":"stop"}, {"event":"undo_last"}, {"event":"pause_all","on"}, {"event":"claps_off"},
// {"event":"open_settings"}, {"event":"quit"}.
import AppKit
import Combine
import SwiftUI

// MARK: - Model

struct PanelStep: Identifiable, Equatable {
    let id: Int
    var label: String
    var status: SDStepStatus
    var ms: Double?
    var placeholder = false
    /// Why this step was chosen, when the planner said so ("Notes was not open").
    var why: String?
    /// ⌘Z can take it back (typing, paste, a delete key).
    var undo = false
    /// Seconds since the task started, for the time column.
    var at: Double = 0
}

/// Something the log must say that is not a step: on-screen text that tried to give orders, a refusal.
struct PanelNote: Identifiable, Equatable {
    let id: Int
    var kind: String
    var text: String
}

struct PanelTask: Identifiable, Equatable {
    let id: String
    var title: String
    var started: Date
    var steps: [PanelStep] = []
    var pending: [String] = []
    var notes: [PanelNote] = []
}

/// One line of a finished task's log, kept with it in the logbook.
struct PanelLogLine: Codable, Equatable {
    var label: String
    var at: Double
    var why: String?
}

struct PanelHistoryItem: Identifiable, Equatable, Codable {
    var id: String
    var title: String
    var status: String  // done | failed | stopped | unverified | dry_run
    var seconds: Double
    var ended: Date
    var steps: Int
    var log: [PanelLogLine]? = nil
    /// Where the task acted, 0…1 of the screen, in order (the replayed flight path).
    var path: [[Double]]? = nil
    var undoable: Bool? = nil
    /// What Spacedive said at the end, when it is an answer worth keeping ("Your next meeting is at 14:00 with Lena").
    var reply: String? = nil

    /// Short endings like "Done." are not answers.
    static func answer(_ text: String) -> String? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let plain = ["done", "done.", "ok", "ok.", "okay", "stopped", "stopped.", "erledigt.", "erledigt", "fertig."]
        return t.count < 12 || plain.contains(t.lowercased()) ? nil : t
    }
}

/// A command to try, picked from the apps that are open.
struct PanelExample: Identifiable, Equatable {
    var bundle: String
    var app: String
    var text: String
    var id: String { bundle + text }
}

@MainActor
final class PanelStore: ObservableObject {
    static let shared = PanelStore()

    @Published var current: PanelTask?
    @Published var recent: [PanelHistoryItem] = []
    /// The task that just finished, shown as the landing card until the next one starts.
    @Published var landed: PanelHistoryItem?
    @Published var mode = "drive"
    @Published var talkKey = "⌃Space"
    /// A second held chord that also talks, "" when there is none (spacedive/voice/hotkey.py combo_key).
    @Published var talkCombo = ""
    @Published var typeKey = "⇧⌘Space"
    @Published var model = ""
    @Published var draft = ""
    @Published var listening = false
    /// Everything stopped from the menu bar: no task starts, the talk key only says so.
    @Published var paused = false
    /// The microphone is open for claps (a clap rule, or "listen for claps"; spacedive/rules.py).
    @Published var claps = false
    /// The pilot chooser is open (the mode rows under the header).
    @Published var choosingMode = false
    /// The row whose "Again" shows (hover); snapshots set it.
    @Published var hovered: String?
    /// Bumped by Replay: the landing card draws its path again.
    @Published var replayTick = 0
    @Published var examples: [PanelExample] = []
    /// A short result of a panel action (log saved), shown in the status line for a few seconds.
    @Published var notice: String?

    var emitter: ([String: Any]) -> Void = { emit($0) }
    var historyURL: URL? = PanelStore.defaultHistoryURL()
    /// Snapshots: a fixed clock.
    var now: () -> Date = { Date() }
    private var nextStep = 0
    private var nextNote = 0

    /// Who works the controls. Keys are the engine's run modes (spacedive/act/run_mode.py).
    nonisolated static let pilots: [(id: String, title: String, line: String, icon: String)] = [
        ("drive", "Hands on", "Moves your pointer and types. Grab the mouse and you are back in charge.", "hand.point.up.left"),
        ("background", "Hands off", "Works through the app's own controls. You keep your mouse.", "hand.raised.slash"),
        ("dry_run", "Rehearse", "Marks every spot it would touch, and changes nothing.", "eye"),
    ]
    static func pilot(_ mode: String) -> (id: String, title: String, line: String, icon: String) {
        pilots.first { $0.id == mode } ?? pilots[0]
    }

    static func defaultHistoryURL() -> URL? {
        let env = ProcessInfo.processInfo.environment
        let home = env["SPACEDIVE_HOME"].map { URL(fileURLWithPath: $0) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Spacedive")
        return home.appendingPathComponent("recent-tasks.json")
    }

    func loadHistory() {
        guard let url = historyURL, let data = try? Data(contentsOf: url) else { return }
        let d = JSONDecoder()
        d.dateDecodingStrategy = .iso8601
        recent = (try? d.decode([PanelHistoryItem].self, from: data)) ?? []
    }

    private func saveHistory() {
        guard let url = historyURL else { return }
        let e = JSONEncoder()
        e.dateEncodingStrategy = .iso8601
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let data = try? e.encode(recent) { try? data.write(to: url, options: .atomic) }
    }

    // MARK: Feed from Python

    func taskStart(id: String, title: String) {
        if let c = current, c.id != id { finish(c, status: "stopped", path: nil) }
        current = PanelTask(id: id, title: title, started: now())
        landed = nil
        choosingMode = false
    }

    private func elapsed(_ t: PanelTask) -> Double { max(0, now().timeIntervalSince(t.started)) }

    func stepStart(id: String, label: String, placeholder: Bool, pending: [String]?) {
        guard var t = current, t.id == id else { return }
        t.steps.removeAll { $0.status == .active }
        nextStep += 1
        t.steps.append(PanelStep(id: nextStep, label: label, status: .active, placeholder: placeholder, at: elapsed(t)))
        if let pending { t.pending = pending }
        current = t
    }

    func stepDone(id: String, label: String, ms: Double?, why: String? = nil, undo: Bool = false) {
        guard var t = current, t.id == id else { return }
        let why = why.flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : String($0.prefix(80)) }
        if let i = t.steps.lastIndex(where: { $0.status == .active }) {
            t.steps[i].label = label
            t.steps[i].status = .done
            t.steps[i].ms = ms
            t.steps[i].placeholder = false
            t.steps[i].why = why
            t.steps[i].undo = undo
        } else {
            nextStep += 1
            t.steps.append(PanelStep(id: nextStep, label: label, status: .done, ms: ms, why: why, undo: undo, at: elapsed(t)))
        }
        if let first = t.pending.first, first.caseInsensitiveCompare(label) == .orderedSame { t.pending.removeFirst() }
        current = t
    }

    func stepPlan(id: String, items: [String]) {
        guard var t = current, t.id == id else { return }
        t.pending = items
        current = t
    }

    func stepNote(id: String, kind: String, text: String) {
        guard var t = current, t.id == id, !text.isEmpty else { return }
        nextNote += 1
        t.notes.append(PanelNote(id: nextNote, kind: kind, text: String(text.prefix(120))))
        current = t
    }

    func taskEnd(id: String, status: String, path: [[Double]]? = nil, text: String = "") {
        guard let t = current, t.id == id else { return }
        current = nil
        if status != "ignored" { finish(t, status: status, path: path, reply: PanelHistoryItem.answer(text)) }
    }

    private func finish(_ t: PanelTask, status: String, path: [[Double]]?, reply: String? = nil) {
        let done = t.steps.filter { $0.status == .done }
        let log = done.map { PanelLogLine(label: $0.label, at: $0.at, why: $0.why) }
        let clean = path?.filter { $0.count == 2 && (0...1).contains($0[0]) && (0...1).contains($0[1]) }.prefix(24)
        let item = PanelHistoryItem(id: t.id, title: t.title, status: status, seconds: now().timeIntervalSince(t.started),
                                    ended: now(), steps: done.count, log: log, path: clean.map(Array.init),
                                    undoable: done.last?.undo == true, reply: reply)
        recent.removeAll { $0.title.caseInsensitiveCompare(t.title) == .orderedSame }
        recent.insert(item, at: 0)
        if recent.count > 20 { recent.removeLast(recent.count - 20) }
        landed = item
        saveHistory()
    }

    // MARK: Examples from the open apps

    /// Commands that work on a stock Mac, by app. The first three whose app is open are offered.
    static let tries: [PanelExample] = [
        PanelExample(bundle: "com.apple.Notes", app: "Notes", text: "Start a note called Packing list"),
        PanelExample(bundle: "com.apple.Safari", app: "Safari", text: "Find train times to Lucerne"),
        PanelExample(bundle: "com.apple.mail", app: "Mail", text: "Draft a reply to the newest email"),
        PanelExample(bundle: "com.apple.finder", app: "Finder", text: "Show the newest files in Downloads"),
        PanelExample(bundle: "com.apple.iCal", app: "Calendar", text: "What do I have tomorrow morning?"),
        PanelExample(bundle: "com.apple.reminders", app: "Reminders", text: "Remind me to call the bank at 4"),
        PanelExample(bundle: "com.apple.MobileSMS", app: "Messages", text: "Open my chat with the last person I texted"),
        PanelExample(bundle: "com.apple.Music", app: "Music", text: "Play something calm"),
        PanelExample(bundle: "com.google.Chrome", app: "Chrome", text: "Open a new tab with the weather"),
        PanelExample(bundle: "com.tinyspeck.slackmacgap", app: "Slack", text: "Jump to my unread messages"),
        PanelExample(bundle: "com.apple.Preview", app: "Preview", text: "Zoom to fit the page"),
        PanelExample(bundle: "com.apple.TextEdit", app: "TextEdit", text: "Make the first line bold"),
    ]
    static let stock = ["com.apple.finder", "com.apple.Safari", "com.apple.Notes"]

    /// Three tries: open apps first (in the order given, front app first), then stock apps every Mac has.
    static func pickExamples(open: [String], count: Int = 3) -> [PanelExample] {
        var out: [PanelExample] = []
        for b in open + stock where !out.contains(where: { $0.bundle == b }) {
            if let e = tries.first(where: { $0.bundle == b }) { out.append(e) }
            if out.count == count { break }
        }
        return out
    }

    func refreshExamples() {
        let own = Bundle.main.bundleIdentifier
        let apps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular && $0.bundleIdentifier != own }
        let front = NSWorkspace.shared.frontmostApplication?.bundleIdentifier
        var ids = apps.compactMap(\.bundleIdentifier)
        if let front, let i = ids.firstIndex(of: front) { ids.insert(ids.remove(at: i), at: 0) }
        examples = Self.pickExamples(open: ids)
    }

    // MARK: Actions

    func ask() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !paused else { return }
        draft = ""
        emitter(["event": "typed", "text": text])
    }

    func run(_ text: String) {
        guard !paused else { return }
        emitter(["event": "typed", "text": text])
    }

    func runAgain(_ item: PanelHistoryItem) { run(item.title) }

    func setMode(_ m: String) {
        choosingMode = false
        guard m != mode else { return }
        mode = m
        emitter(["event": "mode", "mode": m])
    }

    func toggleTalk() {
        guard !paused else { return }
        listening.toggle()
        emitter(["event": "talk", "on": listening])
    }

    func setPaused(_ on: Bool) {
        paused = on
        if on { listening = false }
        emitter(["event": "pause_all", "on": on])
    }

    /// "Stop listening for claps" from the menu-bar item's menu.
    func stopClaps() {
        claps = false
        emitter(["event": "claps_off"])
    }

    func undoLast() {
        guard landed?.undoable == true || current?.steps.last(where: { $0.status == .done })?.undo == true else { return }
        emitter(["event": "undo_last"])
        if var l = landed { l.undoable = false; landed = l }
    }

    func replay() { replayTick += 1 }

    /// Snapshots and tests replace it; the app opens the logbook window.
    var logbookOpener: () -> Void = { LogbookWindow.shared.show() }
    func openLogbook() { logbookOpener() }

    func stop() { emitter(["event": "stop"]) }
    func openSettings() { emitter(["event": "open_settings"]) }
    func quit() { emitter(["event": "quit"]) }

    /// One line for the foot of the panel.
    func statusLine(asking: Bool) -> String {
        if let notice { return notice }
        if paused { return "⇧⌘P resumes" }
        if listening { return "Listening" }
        if asking { return "Needs your answer" }
        if current != nil { return "In the air" }
        if claps { return "Listening for claps" }
        if !typeKey.isEmpty { return "\(typeKey) opens this from any app" }
        return model.isEmpty ? "Ready" : "Ready, using \(model)"
    }
}

/// main.swift hands every message here too.
@MainActor
func panelObserve(_ cmd: String, _ msg: [String: Any]) {
    let s = PanelStore.shared
    func str(_ k: String) -> String { (msg[k] as? String) ?? "" }
    switch cmd {
    case "task_start": s.taskStart(id: str("id"), title: str("title"))
    case "step_start": s.stepStart(id: str("id"), label: str("label"), placeholder: (msg["placeholder"] as? Bool) ?? false,
                                   pending: msg["pending"] as? [String])
    case "step_done": s.stepDone(id: str("id"), label: str("label"), ms: (msg["ms"] as? NSNumber)?.doubleValue,
                                 why: msg["why"] as? String, undo: (msg["undo"] as? Bool) ?? false)
    case "step_plan": s.stepPlan(id: str("id"), items: msg["items"] as? [String] ?? [])
    case "step_note": s.stepNote(id: str("id"), kind: str("kind"), text: str("text"))
    case "task_end":
        let path = (msg["path"] as? [[NSNumber]])?.map { $0.map(\.doubleValue) }
        s.taskEnd(id: str("id"), status: str("status"), path: path, text: str("text"))
    case "panel_state":
        if let m = msg["mode"] as? String { s.mode = m }
        if let k = msg["talk_key"] as? String, !k.isEmpty { s.talkKey = k }
        if let c = msg["talk_combo"] as? String { s.talkCombo = c }
        if let m = msg["model"] as? String { s.model = m }
        if let p = msg["paused"] as? Bool { s.paused = p }
        if let c = msg["claps"] as? Bool { s.claps = c }
    case "notice":
        s.notice = (msg["text"] as? String).map { String($0.prefix(80)) }
        let shown = s.notice
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { if s.notice == shown { s.notice = nil } }
    case "listen_start": s.listening = true
    case "listen_end", "dismiss", "error", "done": s.listening = false  // a failed mic or a finished turn is not listening
    case "state": if str("state") == "idle" { s.listening = false }
    default: break
    }
}

// MARK: - View

/// The open question, without the companion's per-frame motion: the panel re-renders only when the question
/// itself changes (asked, hovered, answered), never at the companion's 120 Hz.
@MainActor
final class AskWatch: ObservableObject {
    static let shared = AskWatch()
    @Published private(set) var confirm: CompanionModel.Confirm?
    private var sub: AnyCancellable?
    init() {
        let source = CompanionModel.shared
        confirm = source.confirm
        sub = source.$confirm.removeDuplicates().sink { [weak self] c in self?.confirm = c }
    }
}

struct PanelView: View {
    @ObservedObject var store: PanelStore
    @ObservedObject var ask: AskWatch
    @FocusState private var lineFocused: Bool
    /// Snapshots: draw the field's text instead of a live NSTextField, and freeze the clock.
    var still = false

    var body: some View {
        VStack(spacing: 0) {
            header.padding(.horizontal, 14).frame(height: 44)
            if store.choosingMode {
                pilotChooser.padding(.horizontal, 10).padding(.bottom, 8)
                    .transition(.opacity.combined(with: .offset(y: -6)))
            }
            Group {
                if store.paused { pausedBlock } else { commandLine }
            }
            .padding(.horizontal, 12)
            .padding(.bottom, 12)
            // A long task never pushes the footer off screen: when the window is capped (MenuBarPanel.place) this
            // part scrolls and the ask line and the footer stay.
            ViewThatFits(in: .vertical) {
                middle
                ScrollView(.vertical) { middle }
            }
            Rectangle().fill(SD.hairline).frame(height: 0.5)
            footer.padding(.horizontal, 14).frame(height: 34)
        }
        .frame(width: 372)
        .animation(SD.Motion.soft, value: store.current?.id)
        .animation(SD.Motion.snappy, value: store.choosingMode)
        .animation(SD.Motion.snappy, value: store.paused)
        .onAppear { if !still { store.refreshExamples() } }
    }

    /// The task in the air, the last landing, tries and the logbook.
    @ViewBuilder private var middle: some View {
        VStack(spacing: 0) {
            if let t = store.current {
                FlightLog(task: t, store: store, ask: ask, still: still)
                    .padding(.horizontal, 12).padding(.bottom, 12)
                    .transition(.opacity.combined(with: .offset(y: -6)))
            } else if let l = store.landed {
                LandingCard(item: l, store: store, still: still)
                    .padding(.horizontal, 12).padding(.bottom, 12)
                    .transition(.opacity)
            }
            if store.current == nil && !store.paused && (store.landed == nil || store.recent.count < 2) {
                tryList.padding(.horizontal, 12).padding(.bottom, 10)
            }
            if !store.recent.isEmpty && store.current == nil {
                logbook.padding(.horizontal, 12).padding(.bottom, 8)
            }
        }
    }

    // MARK: Header: name, pilot, pause, settings

    private var header: some View {
        HStack(spacing: 8) {
            SparkMark(size: 15)
            Text("Spacedive").font(SD.Font.title).foregroundStyle(SD.ink)
            Spacer(minLength: 8)
            Button { store.choosingMode.toggle() } label: {
                HStack(spacing: 5) {
                    Image(systemName: PanelStore.pilot(store.mode).icon).font(.system(size: 11, weight: .medium))
                    Text(PanelStore.pilot(store.mode).title).font(SD.Font.label)
                    Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .bold))
                        .rotationEffect(.degrees(store.choosingMode ? 180 : 0))
                }
                .foregroundStyle(SD.ink)
                .padding(.horizontal, 9).frame(height: 24)
                .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(store.choosingMode ? SD.blueSoft : SD.paperSunken))
                .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous).strokeBorder(SD.hairline, lineWidth: 0.5))
                .contentShape(Rectangle())
            }
            .buttonStyle(SDPress())
            .help(PanelStore.pilot(store.mode).line)
            .accessibilityLabel("Who works the controls: \(PanelStore.pilot(store.mode).title)")
            .accessibilityHint("Opens the three choices")
            iconButton(store.paused ? "play.fill" : "pause.fill", label: store.paused ? "Resume Spacedive" : "Pause everything",
                       tint: store.paused ? SD.blue : SD.ink2) { store.setPaused(!store.paused) }
                .keyboardShortcut("p", modifiers: [.command, .shift])
            iconButton("gearshape", label: "Settings", tint: SD.ink2) { store.openSettings() }
                .keyboardShortcut(",", modifiers: .command)
        }
    }

    private func iconButton(_ symbol: String, label: String, tint: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 12, weight: .medium)).foregroundStyle(tint)
                .frame(width: 24, height: 24).contentShape(Rectangle())
        }
        .buttonStyle(SDPress(scale: 0.9))
        .help(label)
        .accessibilityLabel(label)
    }

    /// The three pilots, each with its one line, under the header. ⌘1–3 pick one with the panel open.
    private var pilotChooser: some View {
        VStack(spacing: 2) {
            ForEach(Array(PanelStore.pilots.enumerated()), id: \.1.id) { i, p in
                let on = store.mode == p.id
                Button { store.setMode(p.id) } label: {
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: p.icon).font(.system(size: 12, weight: .medium))
                            .foregroundStyle(on ? SD.blue : SD.ink2).frame(width: 18).padding(.top, 1)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(p.title).font(SD.Font.label).foregroundStyle(SD.ink)
                            Text(p.line).font(SD.Font.callout).foregroundStyle(SD.ink2).fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 4)
                        if on { Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(SD.blue).padding(.top, 2) }
                    }
                    .padding(.horizontal, 8).padding(.vertical, 7)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(on ? SD.blueSoft : Color.clear))
                    .contentShape(Rectangle())
                }
                .buttonStyle(SDPress(scale: 0.99))
                .keyboardShortcut(KeyEquivalent(Character("\(i + 1)")), modifiers: .command)
                .accessibilityLabel("\(p.title). \(p.line)")
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
    }

    // MARK: The command line

    private var talkLabel: String { store.talkKey.isEmpty ? "Talk" : "Hold \(store.talkKey)" }
    /// In flight the same line corrects the running task: it goes on from the current screen with the new words.
    private var prompt: String { store.current == nil ? "Tell Spacedive what to do" : "Change it or add to it" }

    private var commandLine: some View {
        HStack(spacing: 6) {
            Group {
                if still {
                    Text(store.draft.isEmpty ? prompt : store.draft)
                        .font(.system(size: 14)).foregroundStyle(store.draft.isEmpty ? SD.ink3 : SD.ink)
                        .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    TextField("", text: $store.draft, prompt: Text(prompt).foregroundStyle(SD.ink3))
                        .textFieldStyle(.plain)
                        .font(.system(size: 14))
                        .foregroundStyle(SD.ink)
                        .focused($lineFocused)
                        .onSubmit { store.ask() }
                        .accessibilityLabel("Command for Spacedive")
                        .accessibilityHint(store.typeKey.isEmpty ? "Press Return to run it" : "Press Return to run it. \(store.typeKey) opens this from any app.")
                }
            }
            .padding(.leading, 12)
            Button { store.toggleTalk() } label: {
                HStack(spacing: 5) {
                    Image(systemName: store.listening ? "waveform" : "mic.fill").font(.system(size: 10.5, weight: .semibold))
                    Text(store.listening ? "Listening" : talkLabel).font(.system(size: 11.5, weight: .medium)).monospacedDigit()
                }
                .foregroundStyle(store.listening ? Color.white : SD.blue)
                .padding(.horizontal, 9).frame(height: 28)
                .background(RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .fill(store.listening ? AnyShapeStyle(SD.accentGradient) : AnyShapeStyle(SD.blueSoft)))
                .contentShape(Rectangle())
            }
            .buttonStyle(SDPress(scale: 0.95))
            .help(store.talkCombo.isEmpty ? "Hold \(store.talkKey) in any app and say it" : "Hold \(store.talkKey) or \(store.talkCombo) in any app and say it")
            .accessibilityLabel(store.listening ? "Stop listening" : "Talk")
            .padding(.trailing, 6)
        }
        .sdWell(focused: lineFocused, height: 44)
    }

    private var pausedBlock: some View {
        HStack(spacing: 10) {
            Image(systemName: "pause.circle.fill").font(.system(size: 18)).foregroundStyle(SD.ink2)
            VStack(alignment: .leading, spacing: 1) {
                Text("Paused").font(SD.Font.headline).foregroundStyle(SD.ink)
                Text("Nothing runs and nothing is read until you resume.").font(SD.Font.callout).foregroundStyle(SD.ink2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 6)
            Button("Resume") { store.setPaused(false) }.buttonStyle(SDSmallButton(tint: SD.blue))
        }
        .padding(.horizontal, 12).padding(.vertical, 10)
        .background(RoundedRectangle(cornerRadius: SD.Radius.field, style: .continuous).fill(SD.paperSunken))
        .accessibilityElement(children: .combine)
    }

    // MARK: Tries and the logbook

    private var tryList: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(store.recent.isEmpty ? "Try one on the apps you have open" : "On your screen now")
                .font(SD.Font.caption).foregroundStyle(SD.ink3).padding(.leading, 4).padding(.bottom, 3)
                .accessibilityAddTraits(.isHeader)
            ForEach(store.examples) { e in
                Button { store.run(e.text) } label: {
                    HStack(spacing: 9) {
                        PanelAppIcon(bundle: e.bundle, still: still)
                        Text(e.text).font(SD.Font.body).foregroundStyle(SD.ink).lineLimit(1).truncationMode(.tail)
                        Spacer(minLength: 4)
                        Image(systemName: "return").font(.system(size: 9.5, weight: .semibold)).foregroundStyle(SD.ink3)
                            .opacity(store.hovered == e.id ? 1 : 0)
                    }
                    .padding(.horizontal, 6).frame(height: 28)
                    .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(store.hovered == e.id ? SD.paperSunken : Color.clear))
                    .contentShape(Rectangle())
                }
                .buttonStyle(SDPress(scale: 0.99))
                .onHover { inside in hover(e.id, inside) }
                .accessibilityLabel("Try in \(e.app): \(e.text)")
            }
        }
    }

    private var logbook: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Logbook").font(SD.Font.caption).foregroundStyle(SD.ink3).accessibilityAddTraits(.isHeader)
                Spacer()
                Button("All") { store.openLogbook() }.buttonStyle(SDLinkButton())
                    .keyboardShortcut("l", modifiers: [.command, .shift])
                    .help("Every task with its steps and reasons (⇧⌘L)")
            }
            .padding(.horizontal, 4).padding(.bottom, 3)
            ForEach(store.recent.prefix(3)) { item in
                let over = store.hovered == item.id
                HStack(spacing: 9) {
                    SDStepGlyph(status: glyph(item.status)).frame(width: 16)
                    Text(item.title).font(SD.Font.body).foregroundStyle(SD.ink).lineLimit(1).truncationMode(.tail)
                    Spacer(minLength: 6)
                    if over {
                        Button("Again") { store.runAgain(item) }.buttonStyle(SDLinkButton(color: SD.blue)).transition(.opacity)
                    } else {
                        Text(sdAgo(item.ended, now: store.now())).font(SD.Font.digits).foregroundStyle(SD.ink3)
                    }
                }
                .padding(.horizontal, 6).frame(height: 26)
                .contentShape(Rectangle())
                .onHover { inside in hover(item.id, inside) }
                .accessibilityElement(children: .combine)
                .accessibilityLabel("\(item.title), \(PanelView.word(item.status)), \(sdAgo(item.ended, now: store.now())) ago")
                .accessibilityAction(named: "Run again") { store.runAgain(item) }
            }
        }
    }

    private func hover(_ id: String, _ inside: Bool) {
        withAnimation(.easeOut(duration: 0.12)) {
            if inside { store.hovered = id } else if store.hovered == id { store.hovered = nil }
        }
    }

    static func word(_ status: String) -> String {
        switch status {
        case "done": return "landed"
        case "dry_run": return "rehearsed"
        case "stopped": return "stopped"
        case "unverified": return "landed, please check"
        default: return "did not land"
        }
    }

    private func glyph(_ status: String) -> SDStepStatus {
        switch status {
        case "done", "dry_run": return .done
        case "stopped": return .stopped
        case "unverified": return .waiting
        default: return .failed
        }
    }

    // MARK: Footer

    private var footer: some View {
        HStack(spacing: 14) {
            Text(store.statusLine(asking: ask.confirm != nil))
                .font(SD.Font.callout).foregroundStyle(SD.ink3).lineLimit(1)
            Spacer()
            Button("Quit") { store.quit() }.buttonStyle(SDLinkButton())
        }
    }
}

// MARK: - The flight log (a task in the air)

struct FlightLog: View {
    let task: PanelTask
    @ObservedObject var store: PanelStore
    @ObservedObject var ask: AskWatch
    var still = false

    private enum Kind: Equatable { case done, active, asking, next }

    private struct Entry: Identifiable {
        let id: String
        let kind: Kind
        let label: String
        var at: Double?
        var why: String?
        var undo = false
    }

    private var entries: [Entry] {
        var out = task.steps.map { s in
            Entry(id: "s\(s.id)", kind: s.status == .done ? .done : .active, label: s.label, at: s.at, why: s.why, undo: s.undo)
        }
        // Only the newest finished step can be taken back.
        if let i = out.lastIndex(where: { $0.kind == .done }) {
            for j in out.indices where j != i { out[j].undo = false }
        }
        if let c = ask.confirm {
            if let last = out.last, last.kind == .active { out.removeLast() }
            out.append(Entry(id: "ask-\(c.id)", kind: .asking, label: c.summary))
        }
        out += task.pending.prefix(3).enumerated().map { Entry(id: "n\($0.offset)-\($0.element)", kind: .next, label: $0.element) }
        return out
    }

    var body: some View {
        TimelineView(.periodic(from: task.started, by: 0.5)) { ctx in
            let date = still ? store.now() : ctx.date
            let list = entries
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(task.title).font(SD.Font.headline).foregroundStyle(SD.ink).lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 6)
                    Text(sdClock(date.timeIntervalSince(task.started))).font(SD.Font.digitsStrong).foregroundStyle(SD.ink2)
                        .accessibilityLabel("\(Int(date.timeIntervalSince(task.started))) seconds in the air")
                }
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(list.enumerated()), id: \.1.id) { i, e in
                        row(e, first: i == 0, last: i == list.count - 1, time: date.timeIntervalSinceReferenceDate)
                            .transition(.opacity.combined(with: .offset(y: -4)))
                    }
                }
                .animation(SD.Motion.soft, value: list.map(\.id))
                ForEach(task.notes) { n in note(n) }
                HStack(spacing: 8) {
                    Spacer()
                    Button { store.stop() } label: {
                        HStack(spacing: 5) {
                            RoundedRectangle(cornerRadius: 1.5).fill(SD.red).frame(width: 7, height: 7)
                            Text("Stop")
                            Text("esc").font(.system(size: 10)).foregroundStyle(SD.ink3)
                        }
                    }
                    .buttonStyle(SDSmallButton())
                    .keyboardShortcut(".", modifiers: .command)
                    .accessibilityLabel("Stop now")
                }
            }
            .padding(12)
            .background(RoundedRectangle(cornerRadius: SD.Radius.card, style: .continuous).fill(SD.paperSunken))
            .overlay(RoundedRectangle(cornerRadius: SD.Radius.card, style: .continuous).strokeBorder(SD.hairline, lineWidth: 0.5))
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Flight log: \(task.title)")
        }
    }

    /// Time column, the descent line with this entry's dot, the entry.
    private func row(_ e: Entry, first: Bool, last: Bool, time: Double) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(e.at.map { sdClock($0) } ?? "")
                .font(SD.Font.digits).foregroundStyle(SD.ink3)
                .frame(width: 30, alignment: .trailing).padding(.top, 1)
            Color.clear.frame(width: 12, height: 1)
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(e.kind == .next ? "Next: \(e.label)" : e.label)
                        .font(e.kind == .active || e.kind == .asking ? SD.Font.headline : SD.Font.body)
                        .foregroundStyle(e.kind == .next ? SD.ink3 : SD.ink)
                        .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 4)
                    if e.undo {
                        Button("Undo") { store.undoLast() }.buttonStyle(SDLinkButton(color: SD.blue))
                            .keyboardShortcut("z", modifiers: [.command, .option])
                            .help("Takes this step back with ⌘Z in its app (⌥⌘Z)")
                    }
                }
                if let why = e.why {
                    Text(why).font(SD.Font.callout).foregroundStyle(SD.ink3).lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel("Why: \(why)")
                }
                if e.kind == .asking, let c = ask.confirm {
                    AskBlock(confirm: c, still: still).padding(.top, 4)
                }
            }
            .padding(.bottom, last ? 0 : 8)
        }
        // The line runs the full height of the entry, so it sits behind it rather than in the row.
        .background(alignment: .topLeading) {
            DescentDot(kind: e.kind == .done ? 0 : e.kind == .active ? 1 : e.kind == .asking ? 2 : 3,
                       first: first, last: last, time: time)
                .padding(.leading, 38)
        }
        .accessibilityElement(children: .combine)
    }

    private func note(_ n: PanelNote) -> some View {
        HStack(alignment: .top, spacing: 7) {
            Image(systemName: "exclamationmark.shield").font(.system(size: 11, weight: .medium)).foregroundStyle(SD.amber)
            Text(n.kind == "injection" ? "The screen tried to give orders: \u{201C}\(n.text)\u{201D}. I'll ask before acting."
                                       : n.text)
                .font(SD.Font.callout).foregroundStyle(SD.ink2).fixedSize(horizontal: false, vertical: true)
        }
        .padding(.leading, 38)
        .accessibilityElement(children: .combine)
    }
}

/// One stop on the log's descent line. kind 0 done, 1 active, 2 asking, 3 next. The line above a stop that is
/// already behind us carries the blue→violet trail of the onboarding rail.
struct DescentDot: View {
    let kind: Int
    var first = false
    var last = false
    var time: Double = 0

    var body: some View {
        ZStack(alignment: .top) {
            VStack(spacing: 0) {
                Rectangle().fill(first ? AnyShapeStyle(Color.clear) : (kind <= 2 ? AnyShapeStyle(SD.trail) : AnyShapeStyle(SD.hairlineStrong)))
                    .frame(width: 1.5, height: 6)
                Color.clear.frame(width: 1.5, height: 10)
                Rectangle().fill(last ? AnyShapeStyle(Color.clear) : (kind == 0 ? AnyShapeStyle(SD.trail) : AnyShapeStyle(SD.hairlineStrong)))
                    .frame(width: 1.5).frame(maxHeight: .infinity)
            }
            dot.frame(width: 10, height: 10).padding(.top, 4)
        }
        .frame(width: 12)
        .accessibilityHidden(true)
    }

    @ViewBuilder private var dot: some View {
        switch kind {
        case 0: Circle().fill(SD.blue).frame(width: 6, height: 6)
        case 1:
            ZStack {
                Circle().fill(SD.blue.opacity(0.18)).scaleEffect(SD.Motion.reduce ? 1 : 0.8 + 0.25 * (0.5 + 0.5 * sin(time * 4)))
                Circle().fill(SD.violet).frame(width: 6, height: 6)
            }
        case 2: Circle().strokeBorder(SD.amber, lineWidth: 1.8)
        default: Circle().strokeBorder(SD.ink3.opacity(0.7), lineWidth: 1).frame(width: 7, height: 7)
        }
    }
}

/// The question before a risky step: what will go out, exactly, and the answer. The bar drains; running out is no.
struct AskBlock: View {
    let confirm: CompanionModel.Confirm
    var still = false

    var body: some View {
        // Its own clock: the countdown drains without the companion's per-frame updates.
        TimelineView(.periodic(from: .now, by: 0.25)) { _ in content }
    }

    @ViewBuilder private var content: some View {
        let left = confirm.remaining(at: still ? confirm.start + confirm.total * 0.35 : CompanionModel.now)
        VStack(alignment: .leading, spacing: 8) {
            if !confirm.detail.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(confirm.detailRows, id: \.0) { k, v in
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(k).font(SD.Font.caption).foregroundStyle(SD.ink3).frame(width: 44, alignment: .leading)
                            Text(v).font(SD.Font.callout).foregroundStyle(SD.ink).lineLimit(k == "Text" ? 5 : 1)
                                .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                        }
                    }
                }
                .padding(9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(SD.paperRaised))
                .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous).strokeBorder(SD.hairline, lineWidth: 0.5))
                .accessibilityElement(children: .combine)
                .accessibilityLabel("What will go out: " + confirm.detailRows.map { "\($0.0) \($0.1)" }.joined(separator: ". "))
            }
            HStack(spacing: 6) {
                Button("No") { CompanionModel.shared.answerConfirm(false) }.buttonStyle(SDSmallButton())
                    .keyboardShortcut(.cancelAction)
                Button("Yes, go") { CompanionModel.shared.answerConfirm(true) }.buttonStyle(SDSmallButton(tint: SD.blue))
                Spacer(minLength: 8)
                DrainBar(fraction: left / max(confirm.total, 1)).frame(width: 64, height: 3)
                Text("\(Int(left.rounded(.up))) s").font(SD.Font.digits).foregroundStyle(SD.ink3)
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Answer in \(Int(left.rounded(.up))) seconds, or it will not happen")
        }
    }
}

/// A thin bar that empties as the answer time runs out.
struct DrainBar: View {
    let fraction: Double
    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(SD.hairlineStrong)
                Capsule().fill(SD.amber).frame(width: g.size.width * max(0, min(1, fraction)))
            }
        }
        .accessibilityHidden(true)
    }
}

// MARK: - The landing card (the task that just finished)

struct LandingCard: View {
    let item: PanelHistoryItem
    @ObservedObject var store: PanelStore
    var still = false

    private var headline: String {
        switch item.status {
        case "done": return "Landed"
        case "dry_run": return "Rehearsed"
        case "stopped": return "Stopped"
        case "unverified": return "Landed, please check"
        default: return "Did not land"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                SDStepGlyph(status: item.status == "done" || item.status == "dry_run" ? .done : item.status == "stopped" ? .stopped
                            : item.status == "unverified" ? .waiting : .failed)
                    .alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 4 }
                Text(headline).font(SD.Font.headline).foregroundStyle(SD.ink)
                Spacer(minLength: 6)
                Text("\(sdDuration(ms: item.seconds * 1000)), \(item.steps) step\(item.steps == 1 ? "" : "s")")
                    .font(SD.Font.digits).foregroundStyle(SD.ink3)
            }
            Text(item.title).font(SD.Font.body).foregroundStyle(SD.ink2).lineLimit(2)
            if let reply = item.reply {
                // The whole answer: a long one scrolls inside the card, can be selected, and Copy takes all of it.
                Group {
                    if reply.count > 360 {
                        ScrollView(.vertical) {
                            Text(reply).font(SD.Font.body).foregroundStyle(SD.ink).textSelection(.enabled)
                                .fixedSize(horizontal: false, vertical: true)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(height: 176)
                    } else {
                        Text(reply).font(SD.Font.body).foregroundStyle(SD.ink).textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(9).frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(SD.paperRaised))
                .accessibilityLabel("Answer: \(reply)")
            }
            if let path = item.path, path.count >= 2 {
                FlightPath(points: path, tick: store.replayTick, still: still)
                    .frame(height: 58)
                    .accessibilityLabel("The path the task took across the screen, \(path.count) stops")
            }
            HStack(spacing: 14) {
                if let reply = item.reply {
                    Button("Copy") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(reply, forType: .string)
                    }
                    .buttonStyle(SDLinkButton(color: SD.blue))
                    .keyboardShortcut("c", modifiers: [.command, .shift])
                }
                if item.undoable == true {
                    Button("Undo last step") { store.undoLast() }.buttonStyle(SDLinkButton(color: SD.blue))
                        .keyboardShortcut("z", modifiers: [.command, .option])
                }
                if (item.path?.count ?? 0) >= 2 {
                    Button("Replay") { store.replay() }.buttonStyle(SDLinkButton(color: SD.blue))
                }
                Spacer()
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: SD.Radius.card, style: .continuous).fill(SD.paperSunken))
        .overlay(RoundedRectangle(cornerRadius: SD.Radius.card, style: .continuous).strokeBorder(SD.hairline, lineWidth: 0.5))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(headline): \(item.title)")
    }
}

/// The places a task acted, drawn as one flight across a small screen. Replay draws it again from the start.
struct FlightPath: View {
    let points: [[Double]]
    var tick = 0
    var still = false
    @State private var drawn: CGFloat = 1

    var body: some View {
        GeometryReader { g in
            let pts = points.map { CGPoint(x: 6 + $0[0] * (g.size.width - 12), y: 6 + $0[1] * (g.size.height - 12)) }
            ZStack {
                RoundedRectangle(cornerRadius: 7, style: .continuous).fill(SD.paperRaised)
                RoundedRectangle(cornerRadius: 7, style: .continuous).strokeBorder(SD.hairline, lineWidth: 0.5)
                FlightCurve(points: pts).trim(from: 0, to: drawn)
                    .stroke(SD.trail, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round, dash: [3, 3]))
                ForEach(Array(pts.enumerated()), id: \.offset) { i, p in
                    Circle().fill(i == pts.count - 1 ? SD.violet : SD.blue)
                        .frame(width: i == pts.count - 1 ? 7 : 5, height: i == pts.count - 1 ? 7 : 5)
                        .position(p)
                        .opacity(drawn >= CGFloat(i) / CGFloat(max(1, pts.count - 1)) - 0.001 ? 1 : 0)
                }
            }
        }
        .onChange(of: tick) {
            guard !SD.Motion.reduce else { return }
            drawn = 0
            withAnimation(.easeInOut(duration: 1.1)) { drawn = 1 }
        }
    }
}

/// Soft arcs between the stops, bowed upward like the companion's flights.
struct FlightCurve: Shape {
    let points: [CGPoint]
    func path(in rect: CGRect) -> Path {
        var p = Path()
        guard let first = points.first else { return p }
        p.move(to: first)
        for (a, b) in zip(points, points.dropFirst()) {
            let lift = min(18, hypot(b.x - a.x, b.y - a.y) * 0.3)
            p.addQuadCurve(to: b, control: CGPoint(x: (a.x + b.x) / 2, y: min(a.y, b.y) - lift))
        }
        return p
    }
}

/// An app's own icon, 16 pt (a plain glyph when the app is not installed).
struct PanelAppIcon: View {
    let bundle: String
    var still = false
    var body: some View {
        Group {
            if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) {
                Image(nsImage: NSWorkspace.shared.icon(forFile: url.path)).resizable().interpolation(.high)
            } else {
                Image(systemName: "app").foregroundStyle(SD.ink3)
            }
        }
        .frame(width: 16, height: 16)
        .accessibilityHidden(true)
    }
}

/// The app in front, other than Spacedive.
enum PanelFront {
    static func name() -> String {
        let a = NSWorkspace.shared.frontmostApplication
        return a?.bundleIdentifier == Bundle.main.bundleIdentifier ? "" : (a?.localizedName ?? "")
    }
}

/// The panel's surface: popover material under a paper tint (solid with Reduce Transparency and in snapshots).
struct PanelSurface: View {
    var body: some View {
        let shape = RoundedRectangle(cornerRadius: SD.Radius.panel, style: .continuous)
        ZStack {
            if BubbleRendering.flatMaterial || SD.reduceTransparency || SD.increaseContrast {
                shape.fill(SD.paper)
            } else {
                VisualEffect(material: .popover).clipShape(shape)
                shape.fill(SD.materialTint)
            }
            shape.strokeBorder(SD.increaseContrast ? SD.ink.opacity(0.35) : SD.hairlineStrong, lineWidth: 0.5)
        }
    }
}

struct PanelRoot: View {
    @ObservedObject var store: PanelStore
    var still = false
    var body: some View {
        PanelView(store: store, ask: AskWatch.shared, still: still)
            .background(PanelSurface())
            .clipShape(RoundedRectangle(cornerRadius: SD.Radius.panel, style: .continuous))
    }
}

// MARK: - Status item and window

private final class PanelWindow: NSPanel {
    override var canBecomeKey: Bool { true }
}

@MainActor
final class MenuBarPanel: NSObject {
    private var item: NSStatusItem?
    private var panel: PanelWindow?
    private var host: NSHostingView<AnyView>?
    /// An offscreen copy of the panel's content, never in a window: it only measures the height the content wants.
    /// The visible hosting view never sizes its window (PanelHosting.swift); `place()` is the only owner.
    private var measure: NSHostingView<AnyView>?
    private var pendingShrink: DispatchWorkItem?
    private var outside: Any?
    private var escape: Any?
    private var sizeWatch: AnyCancellable?
    private var pauseWatch: AnyCancellable?
    let store = PanelStore.shared

    func install() {
        store.loadHistory()
        let it = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        it.button?.image = Self.icon(paused: false, claps: false)
        it.button?.toolTip = "Spacedive"
        it.button?.setAccessibilityLabel("Spacedive")
        it.button?.target = self
        it.button?.action = #selector(clicked(_:))
        it.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        item = it
        pauseWatch = store.$paused.combineLatest(store.$claps).removeDuplicates { $0 == $1 }.sink { [weak self] on, claps in
            MainActor.assumeIsolated {
                self?.item?.button?.image = Self.icon(paused: on, claps: claps && !on)
                let tip = on ? "Spacedive is paused" : claps ? "Spacedive, listening for claps" : "Spacedive"
                self?.item?.button?.toolTip = tip
                self?.item?.button?.setAccessibilityLabel(on ? "Spacedive, paused" : claps ? "Spacedive, listening for claps" : "Spacedive")
            }
        }
    }

    /// Spacedive's arrow as a template image; paused adds two bars at its foot, listening for claps a small dot.
    static func icon(paused: Bool, claps: Bool = false) -> NSImage {
        let r = ImageRenderer(content: ZStack(alignment: .bottomTrailing) {
            SpacediveArrow().fill(Color.black).frame(width: 17, height: 17).offset(x: 1, y: 0.5).opacity(paused ? 0.45 : 1)
            if paused {
                HStack(spacing: 1.5) {
                    RoundedRectangle(cornerRadius: 0.6).frame(width: 2.2, height: 7)
                    RoundedRectangle(cornerRadius: 0.6).frame(width: 2.2, height: 7)
                }
                .foregroundStyle(Color.black)
            } else if claps {
                Circle().fill(Color.black).frame(width: 5.5, height: 5.5).offset(x: 0.5, y: 0.5)
            }
        }.frame(width: 18, height: 18))
        r.scale = 2
        let img = r.nsImage ?? NSImage(size: NSSize(width: 18, height: 18))
        img.size = NSSize(width: 18, height: 18)
        img.isTemplate = true
        return img
    }

    @objc private func clicked(_ sender: NSStatusBarButton) {
        if NSApp.currentEvent?.type == .rightMouseUp {
            let menu = NSMenu()
            let pause = menu.addItem(withTitle: store.paused ? "Resume Spacedive" : "Pause Everything", action: #selector(togglePause), keyEquivalent: "")
            pause.target = self
            if store.claps && !store.paused {
                menu.addItem(withTitle: "Stop Listening for Claps", action: #selector(stopClaps), keyEquivalent: "").target = self
            }
            menu.addItem(withTitle: "Logbook…", action: #selector(logbook), keyEquivalent: "").target = self
            menu.addItem(withTitle: "Settings…", action: #selector(settings), keyEquivalent: ",").target = self
            menu.addItem(withTitle: "Report a Problem…", action: #selector(report), keyEquivalent: "").target = self
            menu.addItem(.separator())
            menu.addItem(withTitle: "Quit Spacedive", action: #selector(quit), keyEquivalent: "q").target = self
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height + 4), in: sender)
            return
        }
        toggle()
    }

    @objc private func togglePause() { store.setPaused(!store.paused) }
    @objc private func stopClaps() { store.stopClaps() }
    @objc private func settings() { store.openSettings() }
    @objc private func logbook() { hide(); store.openLogbook() }
    @objc private func quit() { store.quit() }
    /// Saves the last steps and the version as a zip in Downloads (spacedive/trail.py); nothing is uploaded.
    @objc private func report() { store.emitter(["event": "report"]) }

    func toggle() {
        if let panel, panel.isVisible { hide() } else { show() }
    }

    func show() {
        let p = panel ?? make()
        store.refreshExamples()
        place(p)
        p.alphaValue = 0
        p.makeKeyAndOrderFront(nil)
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = SD.Motion.reduce ? 0.1 : 0.16
            ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.23, 1, 0.32, 1)
            p.animator().alphaValue = 1
        }
        outside = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            MainActor.assumeIsolated { self?.hide() }
        }
        escape = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
            // Esc answers an open question with no first; otherwise it closes the panel.
            if e.keyCode == 53 && CompanionModel.shared.confirm == nil { MainActor.assumeIsolated { self?.hide() }; return nil }
            return e
        }
    }

    func hide() {
        if let outside { NSEvent.removeMonitor(outside) }
        if let escape { NSEvent.removeMonitor(escape) }
        outside = nil
        escape = nil
        store.choosingMode = false
        guard let p = panel, p.isVisible else { return }
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.12
            p.animator().alphaValue = 0
        }, completionHandler: { MainActor.assumeIsolated { p.orderOut(nil) } })
    }

    private func make() -> PanelWindow {
        // Top-aligned: while a shrink waits, the spare height sits below the panel, not around it.
        let h = PanelHosting.make(PanelRoot(store: store).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top))
        let m = NSHostingView(rootView: AnyView(PanelRoot(store: store)))
        measure = m
        let size = m.fittingSize
        let p = PanelWindow(contentRect: NSRect(origin: .zero, size: size),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isFloatingPanel = true
        p.level = .statusBar
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = true
        p.hidesOnDeactivate = false
        p.isReleasedWhenClosed = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]
        p.hideFromCapture()
        p.setAccessibilityLabel("Spacedive")
        p.contentView = h
        host = h
        panel = p
        // Content grows and shrinks (a task starts, ends, a question opens): keep the top edge under the menu bar.
        // Only the question matters from the companion, never its per-frame motion (that kept resetting the wait).
        let asked = CompanionModel.shared.$confirm.map { $0?.id }.removeDuplicates().map { _ in () }
        sizeWatch = store.objectWillChange.map { _ in () }.merge(with: asked)
            .debounce(for: .milliseconds(30), scheduler: RunLoop.main)
            .sink { [weak self] _ in MainActor.assumeIsolated { if let p = self?.panel, p.isVisible { self?.place(p) } } }
        return p
    }

    /// Sizes and places the panel: under its menu-bar icon, inside the visible screen, never taller than it (the
    /// middle scrolls), on whole pixels. Grows at once; shrinks after a short wait so fading rows are not clipped.
    private func place(_ p: PanelWindow, now: Bool = false) {
        guard let button = item?.button, let bw = button.window else { return }
        let anchor = bw.frame
        let screen = bw.screen ?? NSScreen.main
        let visible = screen?.visibleFrame ?? anchor
        let size = measure?.fittingSize ?? p.frame.size
        guard size.width > 0, size.height > 0 else { return }
        let x = min(max(anchor.midX - size.width / 2, visible.minX + 8), visible.maxX - size.width - 8)
        let wanted = CGRect(x: x, y: anchor.minY - size.height - 6, width: size.width, height: size.height)
        let target = pixelAligned(panelFrame(wanted, visible: visible), scale: screen?.backingScaleFactor ?? 2)
        pendingShrink?.cancel()
        pendingShrink = nil
        if p.frame == target { return }
        if now || !p.isVisible || target.height >= p.frame.height {
            p.setFrame(target, display: false)
            return
        }
        let work = DispatchWorkItem { [weak self, weak p] in
            guard let self, let p else { return }
            self.pendingShrink = nil
            self.place(p, now: true)
        }
        pendingShrink = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4, execute: work)
    }
}
