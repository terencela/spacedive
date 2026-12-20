// spacedive-buddy: Spacedive's companion (the blue arrow by your pointer) as a helper for Spacedive.
// Companion states, countdown pill and circle-select messages: see CompanionBridge.swift.
// Draws windows only (no Accessibility, no Screen Recording needed). Commands, one JSON object per line on stdin:
//   {"cmd":"point","x":640,"y":360,"label":"Teilen","id":"f1"}   top-left global coordinates; with "id" the
//                                                       buddy answers {"event":"landed","id":"f1"} on arrival
//   {"cmd":"state","state":"idle|listening|processing|responding"}
//   {"cmd":"level","value":0.4}                          microphone level while listening
//   {"cmd":"show"}  {"cmd":"hide"}  {"cmd":"clear"}  {"cmd":"quit"}
//   {"cmd":"ring","x":..,"y":..,"w":..,"h":..,"secs":4}  highlight ring around a control
//   {"cmd":"arrow","x1":..,"y1":..,"x2":..,"y2":..,"secs":4}
//   {"cmd":"caption","text":"…","secs":5}               caption above the Dock (empty text hides)
//   {"cmd":"type"}                                       open the pill's text field (also the shortcut, ⌘⇧Space)
//   {"cmd":"marks_clear"}
//   {"cmd":"input","on":true|false}                      Spacedive's own click goes out now: the pill and the bar
//                                                       let clicks through (at most 0.5 s per "on")
// Events back on stdout, one JSON per line: {"event":"stop_job","id":"…"}, {"event":"landed","id":"…"},
// {"event":"typed","text":"…"} (Enter in the field), {"event":"typing","on":true|false} (the field has the keyboard),
// and at start {"event":"hello","caps":[…]} so Spacedive knows this build sends "landed".
// Menu-bar panel and task feed (task_start, step_start, step_done, step_plan, task_end, panel_state): Panel.swift.
// {"cmd":"onboarding","page":"permissions"} shows the first-launch window (Onboarding.swift), optionally on one page;
// `spacedive-buddy --onboarding` asks a running buddy to show it, else shows it itself. While it is open the window sends
// {"event":"permission","id":"input_monitoring","on":true} when a switch turns on (Python restarts once after that).
// Hidden at start: the buddy appears only while Spacedive is active.
// Exits when stdin closes (Spacedive quit).
import AppKit
import Foundation

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
MainActor.assumeIsolated { EditMenu.install() }  // ⌘C / ⌘V in Settings, onboarding and the panel (EditMenu.swift)
if CommandLine.arguments.contains("--settings") { MainActor.assumeIsolated { SettingsApp.run() } }
if CommandLine.arguments.contains("--onboarding") { MainActor.assumeIsolated { OnboardingWindow.runStandalone() } }

// Top-level code runs on the main thread.
nonisolated(unsafe) var visible = false
let (manager, overlays) = MainActor.assumeIsolated { (CompanionManager(), OverlayWindowManager()) }
let marks = MainActor.assumeIsolated { MarksWindows() }
let bubble = MainActor.assumeIsolated { BubbleWindow() }

func num(_ msg: [String: Any], _ k: String) -> Double? { (msg[k] as? NSNumber)?.doubleValue }

@MainActor func handle(_ line: String) {
    guard let data = line.data(using: .utf8),
          let msg = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let cmd = msg["cmd"] as? String else { return }
    switch cmd {
    case "point":
        guard let x = (msg["x"] as? NSNumber)?.doubleValue, let y = (msg["y"] as? NSNumber)?.doubleValue else { return }
        manager.point(topLeftX: x, y: y, label: msg["label"] as? String, id: msg["id"] as? String)
    case "state":
        switch msg["state"] as? String {
        case "listening": manager.voiceState = .listening
        case "processing": manager.voiceState = .processing
        case "responding": manager.voiceState = .responding
        default: manager.voiceState = .idle
        }
    case "level":
        manager.currentAudioPowerLevel = CGFloat((msg["value"] as? NSNumber)?.doubleValue ?? 0)
        bubble.store.setLevel((msg["value"] as? NSNumber)?.doubleValue ?? 0)
    case "listen_start":
        marks.store.yieldToListening()  // one caption on screen: the last answer goes, the live words take its spot
        bubble.store.listenStart()
        OnboardingModel.shared.listenStart()
    case "partial":
        marks.store.yieldToListening()
        bubble.store.partial(msg["text"] as? String ?? "")  // replaces the words in place, never a second line
        OnboardingModel.shared.partial(msg["text"] as? String ?? "")
    case "listen_end":
        bubble.store.listenEnd()
        OnboardingModel.shared.listenEnd()
    case "onboarding":
        OnboardingWindow.shared.show(backend: PythonSettingsBackend(), page: msg["page"] as? String)
    case "working":
        bubble.store.working(msg["text"] as? String ?? "", task: (msg["task"] as? Bool) ?? true)
    case "working_clear":
        bubble.store.workingClear()
    case "done":
        bubble.store.done(msg["text"] as? String ?? "")
    case "error":
        bubble.store.error(msg["text"] as? String ?? "")
    case "dismiss":
        bubble.store.dismiss()
    case "type":
        bubble.beginTyping()
    case "settings":
        emit(["event": "open_settings"])
    case "show":
        if !visible { overlays.showOverlay(onScreens: NSScreen.screens, companionManager: manager); visible = true }
    case "hide":
        if visible { manager.clearDetectedElementLocation(); overlays.fadeOutAndHideOverlay(); visible = false }
        marks.store.clearMarks()  // nothing stays drawn once the task is over (the answer caption runs out on its own)
    case "clear":
        manager.clearDetectedElementLocation()
    case "ring":
        guard let x = num(msg, "x"), let y = num(msg, "y"), let w = num(msg, "w"), let h = num(msg, "h") else { return }
        marks.ensure()
        marks.store.ring(CGRect(x: x, y: y, width: w, height: h), label: msg["label"] as? String, secs: num(msg, "secs") ?? 4)
    case "arrow":
        guard let x1 = num(msg, "x1"), let y1 = num(msg, "y1"), let x2 = num(msg, "x2"), let y2 = num(msg, "y2") else { return }
        marks.ensure()
        marks.store.arrow(from: CGPoint(x: x1, y: y1), to: CGPoint(x: x2, y: y2), label: msg["label"] as? String, secs: num(msg, "secs") ?? 4)
    case "caption":
        marks.ensure()
        let captionText = (msg["text"] as? String) ?? ""
        // While you talk the live words own the spot: an older answer never draws behind or over them.
        if !captionText.isEmpty && bubble.store.phase == .listening { break }
        if !captionText.isEmpty { bubble.store.yieldToCaption() }  // one surface at a time
        marks.store.setCaption(msg["text"] as? String, secs: num(msg, "secs") ?? 5)
    case "marks_clear":
        marks.store.clear()
    case "notice":  // a short result from a panel action ("Saved Spacedive-log-….csv in Downloads")
        marks.ensure()
        marks.store.setCaption(msg["text"] as? String, secs: num(msg, "secs") ?? 4)
    case "input":
        let on = (msg["on"] as? Bool) ?? false
        overlays.syntheticInput(on)
        bubble.syntheticInput(on)
    case "quit":
        NSApp.terminate(nil)
    default:
        break
    }
    companionObserve(cmd, msg, manager: manager)  // the companion's states, countdown pill, circle-select
    panelObserve(cmd, msg)  // the menu-bar panel: the running task's steps, recent tasks, mode
}

// The shortcut that opens the pill's text field (HotKey.swift, SPACEDIVE_TYPE_KEY).
// While a task runs the same shortcut stops it (like Esc and the talk key); otherwise it opens the field.
let typeKey = MainActor.assumeIsolated {
    TypeHotKey.install {
        if CompanionModel.shared.stopVisible || bubble.store.phase == .working { emit(["event": "stop"]) } else { bubble.beginTyping() }
    }
}

// The menu-bar item and its panel live here (Python leaves out its own menu when it sees "panel").
let panelOn = ProcessInfo.processInfo.environment["SPACEDIVE_PANEL"] != "0"
let menuPanel = MainActor.assumeIsolated { () -> MenuBarPanel? in
    PanelStore.shared.typeKey = typeKey ? TypeHotKey.label() : ""
    OnboardingWindow.listenForRequests { PythonSettingsBackend() }
    guard panelOn else { return nil }
    let p = MenuBarPanel()
    p.install()
    return p
}

var caps = ["landed", "level", "typing", "ring_label", "marks_on_hide_clear", "companion", "confirm", "circle", "feed", "onboarding", "notice", "input"]
if panelOn { caps.append("panel") }
emit(["event": "hello", "caps": caps, "type_key": typeKey])

Thread.detachNewThread {
    while let line = readLine() {
        DispatchQueue.main.async { MainActor.assumeIsolated { handle(line) } }
    }
    DispatchQueue.main.async { NSApp.terminate(nil) }
}

app.run()
