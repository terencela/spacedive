// The logbook window: every task the panel kept (recent-tasks.json), searchable, each with its log lines, the reasons
// given for them, and the path it flew across the screen. Again runs it as it was; Rehearse runs it without changing
// anything; Copy puts the log on the clipboard as plain text. Opened from the panel's logbook ("All") and the status
// item's menu.
import AppKit
import SwiftUI

struct LogbookView: View {
    @ObservedObject var store: PanelStore
    @State var query = ""
    @State var picked: String?
    var still = false

    private var shown: [PanelHistoryItem] {
        let q = query.trimmingCharacters(in: .whitespaces)
        return q.isEmpty ? store.recent : store.recent.filter { $0.title.localizedCaseInsensitiveContains(q) }
    }

    private var current: PanelHistoryItem? { shown.first { $0.id == picked } ?? shown.first }

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass").font(.system(size: 11)).foregroundStyle(SD.ink3)
                    if still {
                        Text(query.isEmpty ? "Find a task" : query).font(SD.Font.body).foregroundStyle(query.isEmpty ? SD.ink3 : SD.ink)
                        Spacer(minLength: 0)
                    } else {
                        TextField("", text: $query, prompt: Text("Find a task").foregroundStyle(SD.ink3))
                            .textFieldStyle(.plain).font(SD.Font.body)
                            .accessibilityLabel("Find a task")
                    }
                }
                .padding(.horizontal, 9)
                .sdWell(height: 30)
                ScrollView {
                    VStack(alignment: .leading, spacing: 1) {
                        ForEach(shown) { item in
                            let on = item.id == current?.id
                            Button { picked = item.id } label: {
                                HStack(spacing: 8) {
                                    SDStepGlyph(status: LogbookView.mark(item.status))
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(item.title).font(SD.Font.body).foregroundStyle(SD.ink).lineLimit(1)
                                        Text(item.ended.formatted(.dateTime.weekday(.abbreviated).hour().minute()))
                                            .font(SD.Font.caption).foregroundStyle(SD.ink3)
                                    }
                                    Spacer(minLength: 0)
                                }
                                .padding(.horizontal, 8).frame(height: 40)
                                .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(on ? SD.blueSoft : Color.clear))
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("\(item.title), \(PanelView.word(item.status))")
                            .accessibilityAddTraits(on ? .isSelected : [])
                        }
                        if shown.isEmpty {
                            Text(store.recent.isEmpty ? "Tasks you run show up here." : "No task matches.")
                                .font(SD.Font.callout).foregroundStyle(SD.ink3).padding(8)
                        }
                    }
                }
            }
            .padding(12)
            .frame(width: 250)
            .background(SD.paperSunken)
            Rectangle().fill(SD.hairline).frame(width: 0.5)
            Group {
                if let item = current { detail(item) } else {
                    Text("Nothing in the logbook yet").font(SD.Font.body).foregroundStyle(SD.ink3)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(SD.paper)
        }
        .frame(width: 720, height: 480)
        .background(SD.paper)
    }

    static func mark(_ status: String) -> SDStepStatus {
        switch status {
        case "done", "dry_run": return .done
        case "stopped": return .stopped
        case "unverified": return .waiting
        default: return .failed
        }
    }

    /// The log as plain text: one line per step with its time and reason.
    static func text(_ item: PanelHistoryItem) -> String {
        var lines = ["\(item.title) — \(PanelView.word(item.status)), \(sdDuration(ms: item.seconds * 1000))"]
        if let reply = item.reply { lines.append(reply) }
        for l in item.log ?? [] {
            lines.append("\(sdClock(l.at))  \(l.label)" + (l.why.map { "  (\($0))" } ?? ""))
        }
        return lines.joined(separator: "\n")
    }

    @ViewBuilder private func detail(_ item: PanelHistoryItem) -> some View {
        // Snapshots draw without the scroll view (offscreen windows leave its document blank).
        if still { detailBody(item) } else { ScrollView { detailBody(item) } }
    }

    private func detailBody(_ item: PanelHistoryItem) -> some View {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.title).font(.system(size: 17, weight: .semibold)).foregroundStyle(SD.ink)
                        .fixedSize(horizontal: false, vertical: true)
                    Text("\(PanelView.word(item.status).capitalized), \(sdDuration(ms: item.seconds * 1000)), \(item.steps) step\(item.steps == 1 ? "" : "s"). \(item.ended.formatted(date: .abbreviated, time: .shortened))")
                        .font(SD.Font.callout).foregroundStyle(SD.ink2)
                }
                if let reply = item.reply {
                    Text(reply).font(SD.Font.body).foregroundStyle(SD.ink).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel("Answer: \(reply)")
                }
                if let path = item.path, path.count >= 2 {
                    FlightPath(points: path, tick: store.replayTick, still: still).frame(height: 96)
                }
                VStack(alignment: .leading, spacing: 0) {
                    let lines = item.log ?? []
                    ForEach(Array(lines.enumerated()), id: \.offset) { i, l in
                        HStack(alignment: .top, spacing: 8) {
                            Text(sdClock(l.at)).font(SD.Font.digits).foregroundStyle(SD.ink3).frame(width: 34, alignment: .trailing)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(l.label).font(SD.Font.body).foregroundStyle(SD.ink).fixedSize(horizontal: false, vertical: true)
                                if let why = l.why { Text(why).font(SD.Font.callout).foregroundStyle(SD.ink3) }
                            }
                        }
                        .padding(.vertical, 6)
                        .accessibilityElement(children: .combine)
                        if i < lines.count - 1 { Rectangle().fill(SD.hairline).frame(height: 0.5).padding(.leading, 42) }
                    }
                    if lines.isEmpty {
                        Text("This task was kept before the logbook saved its steps.").font(SD.Font.callout).foregroundStyle(SD.ink3)
                    }
                }
                HStack(spacing: 8) {
                    Button("Again") { store.runAgain(item) }.buttonStyle(SDSecondaryButton())
                    Button("Rehearse") {
                        store.setMode("dry_run")
                        store.run(item.title)
                    }
                    .buttonStyle(SDSecondaryButton())
                    .help("Runs it in Rehearse: marks every spot and changes nothing")
                    if (item.path?.count ?? 0) >= 2 {
                        Button("Replay path") { store.replay() }.buttonStyle(SDSecondaryButton())
                    }
                    Button("Copy log") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(LogbookView.text(item), forType: .string)
                    }
                    .buttonStyle(SDSecondaryButton())
                }
            }
            .padding(.horizontal, 20).padding(.top, 34).padding(.bottom, 20)
    }
}

@MainActor
final class LogbookWindow {
    static let shared = LogbookWindow()
    private var window: NSWindow?

    func show() {
        if let w = window {
            w.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 720, height: 480),
                         styleMask: [.titled, .closable, .miniaturizable, .fullSizeContentView], backing: .buffered, defer: false)
        w.title = "Logbook"
        w.titlebarAppearsTransparent = true
        w.isReleasedWhenClosed = false
        w.contentView = NSHostingView(rootView: LogbookView(store: PanelStore.shared))
        w.center()
        window = w
        w.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}
