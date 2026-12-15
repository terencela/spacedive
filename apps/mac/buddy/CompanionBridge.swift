// CompanionBridge: Python's JSON lines → the companion's states. main.swift calls companionObserve for every
// message after its own handling, so the bubble, marks and the companion all hear the same stream.
//
// Derived from messages Python already sends:
//   listen_start → listening · level → rings · listen_end / state processing → thinking
//   working {text, task} → working with that label (task false: thinking) · point → flies (working while a task
//   runs) · done → done · error → error · dismiss / state idle → idle (done, error, paused linger first)
// New messages:
//   {"cmd":"companion","state":"paused","text":"You took over"}   any state by name
//   {"cmd":"confirm","id":"c1","summary":"Send to Anna","secs":10,"detail":{"to","subject","text"}}  the question; answer as
//       {"event":"confirm","id":"c1","approved":true|false}; hovering sends {"event":"confirm_hold","id","hold"}
//   {"cmd":"confirm_end","id":"c1"}   Python decided another way (talk key, its own timeout): pill goes
//   {"cmd":"circle_start"} / {"cmd":"circle_end"}   circle-select while the talk key is held; on end:
//       {"event":"circle","x","y","w","h","points","length"} (global top-left points) or {"event":"circle","none":true}
import AppKit

@MainActor
private var companionEmitterInstalled = false

@MainActor
func companionObserve(_ cmd: String, _ msg: [String: Any], manager: CompanionManager) {
    let m = CompanionModel.shared
    if !companionEmitterInstalled {
        m.emitter = { emit($0) }
        companionEmitterInstalled = true
    }
    func str(_ k: String) -> String { (msg[k] as? String) ?? "" }
    func num(_ k: String) -> Double? { (msg[k] as? NSNumber)?.doubleValue }
    let lingering = m.state.linger != nil

    switch cmd {
    case "point":
        guard let x = num("x"), let y = num("y") else { return }
        var rect: CGRect?
        if let r = msg["rect"] as? [NSNumber], r.count == 4 {
            rect = CGRect(x: r[0].doubleValue, y: r[1].doubleValue, width: r[2].doubleValue, height: r[3].doubleValue)
        }
        companionPoint(manager, x: x, y: y, rect: rect, label: msg["label"] as? String)
    case "clear":
        m.release()
    case "listen_start":
        m.set(.hearing)
    case "level":
        m.setMicLevel(num("value") ?? 0)
    case "listen_end":
        if m.state == .hearing { m.set(.reading) }
    case "state":
        switch str("state") {
        case "listening": if m.state != .hearing { m.set(.hearing) }
        case "processing": if m.state == .rest || m.state == .hearing { m.set(.reading) }
        case "idle": if !lingering && m.state != .rest { m.set(.rest, text: "") }
        default: break
        }
    case "working":
        let text = str("text")
        if (msg["task"] as? Bool) ?? true {
            m.set(.acting, text: text.isEmpty ? nil : String(text.prefix(32)))
        } else if m.state != .acting {
            m.set(.reading)
        }
    case "working_clear":
        if m.state == .acting || m.state == .reading { m.set(.hearing) }
    case "done":
        if m.state != .yielded { m.set(.landed, text: str("text").isEmpty ? nil : String(str("text").prefix(32))) }
    case "error":
        m.set(.stuck, text: str("text").isEmpty ? nil : String(str("text").prefix(40)))
    case "dismiss":
        if !lingering { m.set(.rest, text: "") }
    case "companion":
        guard let s = CompanionState(rawValue: str("state")) else { return }
        m.set(s, text: str("text").isEmpty ? nil : String(str("text").prefix(40)))
    case "confirm":
        let detail = (msg["detail"] as? [String: Any] ?? [:]).compactMapValues { v -> String? in
            (v as? String).map { String($0.prefix(400)) }
        }
        m.requestConfirm(id: str("id"), summary: String(str("summary").prefix(48)), seconds: num("secs") ?? 10, detail: detail)
    case "confirm_end":
        m.withdrawConfirm(id: msg["id"] as? String)
    case "stop_control":
        m.stopVisible = (msg["on"] as? Bool) ?? false
    case "circle_start":
        m.circleStart()
    case "circle_end":
        let screens = NSScreen.screens.map { s -> CGRect in
            let h = NSScreen.screens.first?.frame.height ?? 0
            return CGRect(x: s.frame.minX, y: h - s.frame.maxY, width: s.frame.width, height: s.frame.height)
        }
        if let r = m.circleEnd(screens: screens) {
            emit(["event": "circle", "x": r.rect.minX, "y": r.rect.minY, "w": r.rect.width, "h": r.rect.height,
                  "points": r.points, "length": Int(r.length.rounded())])
        } else {
            emit(["event": "circle", "none": true])
        }
    default:
        break
    }
}
