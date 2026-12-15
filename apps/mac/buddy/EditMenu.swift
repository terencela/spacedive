// A main menu that is never drawn (the buddy is an accessory app, so it has no menu bar), only there so the
// standard key equivalents reach text fields: ⌘X ⌘C ⌘V ⌘A ⌘Z ⇧⌘Z in Settings (Keys), onboarding (the key field)
// and the panel's ask field. Without a main menu AppKit has nothing that maps ⌘V to paste:, and a pasted key fails.
import AppKit

enum EditMenu {
    /// The items as (title, action, key, extra modifiers). Tests read this list from the source.
    static let items: [(String, Selector, String, NSEvent.ModifierFlags)] = [
        ("Undo", Selector(("undo:")), "z", []),
        ("Redo", Selector(("redo:")), "z", [.shift]),
        ("Cut", #selector(NSText.cut(_:)), "x", []),
        ("Copy", #selector(NSText.copy(_:)), "c", []),
        ("Paste", #selector(NSText.paste(_:)), "v", []),
        ("Paste and Match Style", #selector(NSTextView.pasteAsPlainText(_:)), "v", [.option, .shift]),
        ("Delete", #selector(NSText.delete(_:)), "", []),
        ("Select All", #selector(NSText.selectAll(_:)), "a", []),
    ]

    @MainActor static func install() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "Spacedive")
        appMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        appItem.submenu = appMenu
        main.addItem(appItem)

        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        for (i, (title, action, key, extra)) in items.enumerated() {
            if i == 2 || i == 7 { edit.addItem(.separator()) }
            let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
            item.keyEquivalentModifierMask = key.isEmpty ? [] : extra.union(.command)
            edit.addItem(item)
        }
        editItem.submenu = edit
        main.addItem(editItem)
        NSApp.mainMenu = main
    }
}
