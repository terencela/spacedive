// The shortcut that opens the pill's text field. A Carbon hot key: no Accessibility or Input Monitoring needed, no
// prompt, and only this one combination is taken (every other key still reaches the app in front).
//
// SPACEDIVE_TYPE_KEY: cmd+shift+space (default) | option+space | ctrl+option+space | off, or any
// "mod+mod+key" with key = space or a letter. Option-Space is not the default: it types a non-breaking space on
// most layouts and is the ChatGPT and Claude desktop shortcut. Command-Shift-Space is not taken by macOS.
import AppKit
import Carbon.HIToolbox

@MainActor
enum TypeHotKey {
    private static var ref: EventHotKeyRef?
    private static var action: (() -> Void)?

    nonisolated static let defaultSpec = "cmd+shift+space"

    /// "cmd+shift+space" → (keyCode, Carbon modifiers), nil for "off" or something it cannot read.
    nonisolated static func parse(_ spec: String) -> (UInt32, UInt32)? {
        let parts = spec.lowercased().replacingOccurrences(of: " ", with: "").split(separator: "+").map(String.init)
        guard let key = parts.last, !parts.isEmpty, spec.lowercased() != "off" else { return nil }
        var mods: UInt32 = 0
        for m in parts.dropLast() {
            switch m {
            case "cmd", "command", "⌘": mods |= UInt32(cmdKey)
            case "shift", "⇧": mods |= UInt32(shiftKey)
            case "option", "opt", "alt", "⌥": mods |= UInt32(optionKey)
            case "ctrl", "control", "⌃": mods |= UInt32(controlKey)
            default: return nil
            }
        }
        guard mods != 0 else { return nil }  // a bare key would take that key from every app
        let letters: [String: Int] = [
            "a": kVK_ANSI_A, "b": kVK_ANSI_B, "c": kVK_ANSI_C, "d": kVK_ANSI_D, "e": kVK_ANSI_E, "f": kVK_ANSI_F,
            "g": kVK_ANSI_G, "h": kVK_ANSI_H, "i": kVK_ANSI_I, "j": kVK_ANSI_J, "k": kVK_ANSI_K, "l": kVK_ANSI_L,
            "m": kVK_ANSI_M, "n": kVK_ANSI_N, "o": kVK_ANSI_O, "p": kVK_ANSI_P, "q": kVK_ANSI_Q, "r": kVK_ANSI_R,
            "s": kVK_ANSI_S, "t": kVK_ANSI_T, "u": kVK_ANSI_U, "v": kVK_ANSI_V, "w": kVK_ANSI_W, "x": kVK_ANSI_X,
            "y": kVK_ANSI_Y, "z": kVK_ANSI_Z, "space": kVK_Space, "return": kVK_Return,
        ]
        guard let code = letters[key] else { return nil }
        return (UInt32(code), mods)
    }

    /// "cmd+shift+space" → "⌘⇧Space" (symbols in Apple's order), "" when off or unreadable.
    nonisolated static func label(_ spec: String = ProcessInfo.processInfo.environment["SPACEDIVE_TYPE_KEY"] ?? defaultSpec) -> String {
        guard let (code, mods) = parse(spec) else { return "" }
        var s = ""
        if mods & UInt32(controlKey) != 0 { s += "⌃" }
        if mods & UInt32(optionKey) != 0 { s += "⌥" }
        if mods & UInt32(shiftKey) != 0 { s += "⇧" }
        if mods & UInt32(cmdKey) != 0 { s += "⌘" }
        switch Int(code) {
        case kVK_Space: return s + "Space"
        case kVK_Return: return s + "Return"
        default: return s + (spec.split(separator: "+").last.map { String($0).uppercased() } ?? "")
        }
    }

    /// Registers the shortcut. False when it is off, unreadable, or another app already has it.
    @discardableResult
    static func install(_ run: @escaping () -> Void) -> Bool {
        let spec = ProcessInfo.processInfo.environment["SPACEDIVE_TYPE_KEY"] ?? defaultSpec
        guard ref == nil, let (code, mods) = parse(spec) else { return false }
        action = run
        var type = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in
            DispatchQueue.main.async { MainActor.assumeIsolated { TypeHotKey.action?() } }
            return noErr
        }, 1, &type, nil, nil)
        let id = EventHotKeyID(signature: OSType(0x5344_5459), id: 1)  // 'SDTY'
        var out: EventHotKeyRef?
        let status = RegisterEventHotKey(code, mods, id, GetApplicationEventTarget(), 0, &out)
        guard status == noErr, let out else { return false }
        ref = out
        return true
    }
}
