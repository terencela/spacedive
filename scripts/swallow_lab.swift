// Measures whether a swallowing event tap keeps a Carbon hotkey (RegisterEventHotKey: Electron globalShortcut,
// KeyboardShortcuts, other voice apps) from firing. Posts a synthetic ⌃⌥⇧⌘F19 (a chord nothing uses) and counts.
// Build: swiftc -O scripts/swallow_lab.swift -o /tmp/swallow_lab
// Run:   /tmp/swallow_lab hotkey &   then   /tmp/swallow_lab none; /tmp/swallow_lab session; /tmp/swallow_lab hid
// "HOTKEY fired" after "session" means the session tap cannot stop Carbon hotkeys. Not run yet (it posts keys).
import Carbon
import AppKit
import Foundation
// Lab: does a session (or HID) event tap that swallows a chord keep a Carbon hotkey (RegisterEventHotKey, used by
// Electron globalShortcut, KeyboardShortcuts, other voice apps) from firing? Uses ⌃⌥⇧⌘F19, which nothing on this Mac holds.
setvbuf(stdout, nil, _IONBF, 0)
let F19: CGKeyCode = 80
let mode = CommandLine.arguments[1]
if mode == "hotkey" {
    var types = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))]
    InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in print("HOTKEY fired"); return noErr }, 1, &types, nil, nil)
    var ref: EventHotKeyRef?
    let st = RegisterEventHotKey(UInt32(F19), UInt32(controlKey | optionKey | shiftKey | cmdKey),
                                 EventHotKeyID(signature: 0x4C414221, id: 1), GetApplicationEventTarget(), 0, &ref)
    print("registered", st)
    NSApplication.shared.setActivationPolicy(.prohibited); NSApplication.shared.run()
} else {
    // mode: none | session | hid ; posts at the HID level like a real keyboard
    let flags: CGEventFlags = [.maskControl, .maskAlternate, .maskShift, .maskCommand]
    var seen = 0
    if mode != "none" {
        let mask = CGEventMask(1 << CGEventType.keyDown.rawValue) | CGEventMask(1 << CGEventType.keyUp.rawValue)
        let cb: CGEventTapCallBack = { _, type, ev, refcon in
            if ev.getIntegerValueField(.keyboardEventKeycode) == 80 && ev.getIntegerValueField(.eventSourceUserData) == 4242 {
                refcon!.assumingMemoryBound(to: Int.self).pointee += 1
                return nil  // swallowed
            }
            return Unmanaged.passUnretained(ev)
        }
        let loc: CGEventTapLocation = mode == "hid" ? .cghidEventTap : .cgSessionEventTap
        guard let tap = CGEvent.tapCreate(tap: loc, place: .headInsertEventTap, options: .defaultTap,
                                          eventsOfInterest: mask, callback: cb, userInfo: &seen) else { print("no tap"); exit(1) }
        let src = CFMachPortCreateRunLoopSource(nil, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetCurrent(), src, .commonModes)
        CGEvent.tapEnable(tap: tap, enable: true)
    }
    let s = CGEventSource(stateID: .hidSystemState)
    for down in [true, false] {
        let e = CGEvent(keyboardEventSource: s, virtualKey: F19, keyDown: down)!
        e.flags = flags
        e.setIntegerValueField(.eventSourceUserData, value: 4242)
        e.post(tap: .cghidEventTap)
    }
    CFRunLoopRunInMode(.defaultMode, 1.0, false)
    print("tap=\(mode) swallowed=\(seen)")
}
