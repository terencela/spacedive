// SwiftUI inside Spacedive's frameless windows: the menu-bar panel, the companion, the marks and the notch bar.
// Our own code decides how big these windows are (place() or a fixed size). The SwiftUI side only draws: it never
// grows or shrinks the window and pays no attention to the notch or menu-bar insets. On macOS 26, letting SwiftUI
// resize a window that sits over the menu bar re-runs layout inside layout, and the app is closed by AppKit.
// Drawing edge to edge also keeps the full-screen overlays aligned with the display's real top.
// Titled windows (Settings, onboarding, Logbook, Jobs) keep the normal hosting.
import AppKit
import SwiftUI

@MainActor
enum PanelHosting {
    static func make<V: View>(_ content: V) -> NSHostingView<AnyView> {
        let h = NSHostingView(rootView: AnyView(content.ignoresSafeArea()))
        if #available(macOS 13.0, *) { h.sizingOptions = [] }
        if #available(macOS 13.3, *) { h.safeAreaRegions = [] }
        h.autoresizingMask = [.width, .height]
        return h
    }
}
