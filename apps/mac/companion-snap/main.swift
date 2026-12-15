// Offscreen stills of the companion, one PNG per state, for review. Never orders a window on screen, never
// activates, no input events. Built by apps/mac/scripts/snap-companion.sh with apps/mac/buddy/*.swift (minus
// main.swift).   jev-companion-snap <out dir>
import AppKit
import SwiftUI

let outDir = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "docs/companion")
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

let W: CGFloat = 560, H: CGFloat = 260
/// The fake app's Send button (scene coordinates).
let sendButton = CGRect(x: 356, y: 150, width: 74, height: 28)

/// A calm desktop: wallpaper gradient and a mail window with a Send button.
struct Desk: View {
    var body: some View {
        ZStack(alignment: .topLeading) {
            LinearGradient(colors: [Color(red: 0.80, green: 0.87, blue: 0.97), Color(red: 0.95, green: 0.86, blue: 0.84)],
                           startPoint: .topLeading, endPoint: .bottomTrailing)
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.white)
                .frame(width: 440, height: 190)
                .shadow(color: .black.opacity(0.16), radius: 18, y: 8)
                .overlay(alignment: .topLeading) {
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(0..<5, id: \.self) { i in
                            RoundedRectangle(cornerRadius: 3).fill(Color.black.opacity(0.08))
                                .frame(width: [300, 240, 330, 200, 260][i], height: 8)
                        }
                    }
                    .padding(22)
                }
                .offset(x: 20, y: 20)
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(Color(red: 0.16, green: 0.47, blue: 0.98))
                .overlay(Text("Send").font(.system(size: 13, weight: .semibold)).foregroundStyle(.white))
                .frame(width: sendButton.width, height: sendButton.height)
                .position(x: sendButton.midX, y: sendButton.midY)
        }
        .frame(width: W, height: H)
    }
}

/// The system arrow where the real pointer is (so the arrow's offset reads right).
struct Arrow: View {
    let at: CGPoint
    var body: some View {
        Image(nsImage: NSCursor.arrow.image)
            .position(x: at.x + NSCursor.arrow.image.size.width / 2 - NSCursor.arrow.hotSpot.x,
                      y: at.y + NSCursor.arrow.image.size.height / 2 - NSCursor.arrow.hotSpot.y)
    }
}

@MainActor
func render(_ name: String, pointer: CGPoint?, _ stage: (CompanionModel) -> Void) {
    let model = CompanionModel()
    stage(model)
    let view = ZStack(alignment: .topLeading) {
        Desk()
        if let pointer { Arrow(at: pointer) }
        CompanionScreenView(model: model, origin: .zero, size: CGSize(width: W, height: H))
    }
    .frame(width: W, height: H)
    .environment(\.colorScheme, .light)
    var image: CGImage?
    NSAppearance(named: .aqua)!.performAsCurrentDrawingAppearance {
        let r = ImageRenderer(content: view)
        r.scale = 2
        image = r.cgImage
    }
    guard let cg = image else { print("render failed: \(name)"); return }
    let url = outDir.appendingPathComponent(name)
    try? NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])?.write(to: url)
    print("wrote \(url.path)")
}

MainActor.assumeIsolated {
    NSApp.appearance = NSAppearance(named: .aqua)
    CompanionTheme.solidSurfaces = true  // ImageRenderer cannot draw materials
    let p = CGPoint(x: 150, y: 96)
    let rest = CompanionModel.restPoint(for: p)
    let send = CGPoint(x: sendButton.midX, y: sendButton.midY)

    render("1-idle.png", pointer: p) { $0.stage(.rest, label: "", tip: rest, time: 0) }
    render("2-listening.png", pointer: p) { $0.stage(.hearing, tip: rest, time: 0.3, level: 0.55) }
    render("3-thinking.png", pointer: p) { $0.stage(.reading, tip: rest, time: 0.5) }
    render("4-working.png", pointer: CGPoint(x: 90, y: 70)) {
        $0.stage(.acting, label: "Pressing Send", tip: send, time: 0.5, trailFrom: CGPoint(x: 110, y: 90),
                 glowRect: sendButton)
    }
    render("5-waiting-countdown.png", pointer: CGPoint(x: 90, y: 70)) {
        $0.snapDetail = ["to": "Lena Brunner", "text": "Thursday at 10 works for me. See you at the entrance."]
        $0.stage(.asking, tip: send, time: 7, confirm: ("Send to Lena", 10, 3))
    }
    render("6-paused.png", pointer: p) { $0.stage(.yielded, label: "You have the controls", tip: rest, time: 0) }
    render("7-error.png", pointer: p) { $0.stage(.stuck, label: "Stuck: no Send button here", tip: rest, time: 0.1, shake: 4) }
    render("8-done.png", pointer: p) { $0.stage(.landed, label: "Landed", tip: rest, time: 0.2, burst: 0.22) }
    // Circle-select: a hand-drawn loop around the Send button, sealed into a region.
    var loop: [CGPoint] = []
    for i in 0...64 {
        let a = Double(i) / 60 * 2 * .pi - 0.4
        let wobble = 1 + 0.06 * sin(a * 3)
        loop.append(CGPoint(x: send.x + cos(a) * 62 * wobble, y: send.y + sin(a) * 30 * wobble))
    }
    var cs = CircleSelect()
    loop.forEach { cs.append($0) }
    let region = cs.seal(screens: [CGRect(x: 0, y: 0, width: W, height: H)])
    let head = loop.last!
    render("9-circle-select.png", pointer: head) {
        $0.stage(.hearing, tip: CompanionModel.restPoint(for: head), time: 0.3, level: 0.35,
                 circlePoints: loop, circleRect: region?.rect)
    }
}
