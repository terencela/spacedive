// The on-device speech model, fetched while the onboarding window is open (spacedive/speech_model.py does the work).
// It starts by itself when the window opens, never holds a page, and goes on from where it stopped next time: closing
// the window ends the fetch and keeps what came in. The privacy page and the last page show one quiet line about it.
import Foundation
import SwiftUI

@MainActor
final class SpeechFetch: ObservableObject {
    enum Phase: Equatable {
        case idle               // not asked yet
        case fetching(Double)   // 0...1
        case ready
        case paused(Double)     // stopped part way; picks up next time
        case failed
        case off                // SPACEDIVE_SPEECH_MODEL=off, or a model file Spacedive holds no checksum for
    }

    @Published private(set) var phase: Phase = .idle
    @Published private(set) var totalBytes = 0
    private var process: Process?

    /// One line of `python -m spacedive.speech_model install --lines` → the phase. Pure, so the mapping is tested.
    nonisolated static func phase(for line: [String: Any]) -> Phase? {
        guard let state = line["state"] as? String else { return nil }
        let done = (line["done"] as? NSNumber)?.doubleValue ?? 0
        let total = max((line["total"] as? NSNumber)?.doubleValue ?? 0, 1)
        let part = min(max(done / total, 0), 1)
        switch state {
        case "ready": return .ready
        case "downloading": return .fetching(part)
        case "partial", "missing": return .paused(part)
        case "busy": return .fetching(part)  // another Spacedive is fetching it; this one only shows it
        case "failed": return .failed
        case "off", "unknown": return .off
        default: return nil
        }
    }

    /// Starts the fetch once per window. Ready or already running: nothing.
    func start(python: String, root: String) {
        switch phase {
        case .fetching, .ready, .off: return
        default: break
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-m", "spacedive.speech_model", "install", "--lines"]
        p.currentDirectoryURL = URL(fileURLWithPath: root)
        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = root + (env["PYTHONPATH"].map { ":" + $0 } ?? "")
        p.environment = env
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        let lines = LineSplitter()
        out.fileHandleForReading.readabilityHandler = { [weak self] h in
            let chunk = h.availableData
            if chunk.isEmpty { h.readabilityHandler = nil; return }
            for line in lines.feed(chunk) {
                Task { @MainActor in
                    guard let obj = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] else { return }
                    self?.take(obj)
                }
            }
        }
        p.terminationHandler = { [weak self] _ in
            Task { @MainActor in self?.ended() }
        }
        do {
            try p.run()
            process = p
            phase = .fetching(0)
        } catch {
            phase = .off
        }
    }

    /// The window closed: stop fetching. The part on disk stays; the next start goes on from it.
    func stop() {
        guard let p = process, p.isRunning else { return }
        p.terminate()
    }

    /// One status line (also how the snapshots show a fetch in progress).
    func take(_ line: [String: Any]) {
        if let total = (line["total"] as? NSNumber)?.intValue, total > 0 { totalBytes = total }
        if let next = Self.phase(for: line) { phase = next }
    }

    private func ended() {
        process = nil
        if case .fetching(let part) = phase { phase = .paused(part) }  // stopped without a last line
    }

    /// The words for the line under "Your voice stays here". nil = nothing to say (not started).
    var line: String? {
        let size = totalBytes > 0 ? " of \(totalBytes / 1_000_000) MB" : ""
        switch phase {
        case .idle, .off: return nil
        case .fetching(let p): return "Speech model for this Mac: \(Int((p * 100).rounded())) %\(size)"
        case .ready: return "Speech model for this Mac: ready"
        case .paused(let p): return "Speech model for this Mac: stopped at \(Int((p * 100).rounded())) %, it carries on next time"
        case .failed: return "Speech model for this Mac: the download was damaged, it starts over next time"
        }
    }

    var fraction: Double? {
        if case .fetching(let p) = phase { return p }
        return nil
    }
}

/// Bytes from a pipe → whole lines. The pipe's handler runs one chunk at a time; the lock keeps that true anyway.
final class LineSplitter: @unchecked Sendable {
    private var buffer = Data()
    private let lock = NSLock()

    func feed(_ chunk: Data) -> [Data] {
        lock.lock()
        defer { lock.unlock() }
        buffer.append(chunk)
        var out: [Data] = []
        while let nl = buffer.firstIndex(of: 0x0A) {
            out.append(buffer.subdata(in: buffer.startIndex..<nl))
            buffer.removeSubrange(buffer.startIndex...nl)
        }
        return out
    }
}

/// One quiet line with a hairline of progress under it while the model comes in.
struct SpeechFetchLine: View {
    @ObservedObject var fetch: SpeechFetch
    /// Only while it is still coming in (the last page: a finished model needs no word there).
    var whileFetching = false

    var body: some View {
        if let text = fetch.line, !whileFetching || fetch.fraction != nil {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    if fetch.phase == .ready {
                        Image(systemName: "checkmark").font(.system(size: 10, weight: .semibold)).foregroundStyle(SD.Descent.markerHi)
                    }
                    Text(text).font(SD.Font.callout).foregroundStyle(.white.opacity(0.5)).monospacedDigit()
                        .contentTransition(.numericText())
                }
                if let f = fetch.fraction {
                    GeometryReader { g in
                        ZStack(alignment: .leading) {
                            Capsule().fill(.white.opacity(0.08))
                            Capsule().fill(SD.Descent.marker.opacity(0.85)).frame(width: max(2, g.size.width * f))
                        }
                    }
                    .frame(width: 180, height: 2)
                    .animation(SD.Motion.reduce ? nil : .easeOut(duration: 0.4), value: f)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityLabel(text)
            .transition(.opacity)
        }
    }
}
