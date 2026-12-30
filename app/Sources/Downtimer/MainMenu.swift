import AppKit

/// The menu bar this app did not have.
///
/// `LSUIElement` is set, which is right for a menubar app: no Dock icon, no menu bar, no window
/// on launch. The cost is that an accessory app showing a window shows it *without a menu bar*,
/// and macOS routes the standard shortcuts through menu items — so with no menu there was no
/// Cmd-W to close the window, no Cmd-C in the selectable command field, and no Edit menu at all.
/// The Resolution window's whole job is handing over a command to copy, so a missing Edit menu
/// was not cosmetic.
///
/// Two things fix it together, and neither works alone:
///
///  1. A real `NSMainMenu`, built once. AppKit synthesizes nothing; an app with no menu has no
///     key equivalents.
///  2. `setActivationPolicy(.regular)` while a window is open, because an `.accessory` app is
///     not allowed to own the menu bar however good its menu is. The policy is put back on the
///     last window close, so the Dock icon appears only while there is a window to go with it.
@MainActor
enum MainMenu {
    /// Installs the menu bar. Idempotent: called on every window show, builds once.
    static func install() {
        guard NSApp.mainMenu == nil else { return }
        let main = NSMenu()
        main.addItem(applicationMenuItem(settingsTarget: NSApp.delegate, quitTarget: NSApp))
        main.addItem(editMenuItem())
        main.addItem(windowMenuItem())
        let help = helpMenuItem(helpTarget: NSApp, reportTarget: IssueReporter.shared)
        main.addItem(help)
        NSApp.helpMenu = help.submenu
        NSApp.mainMenu = main
    }

    /// When a window was last shown, which `WindowUse` counts as using it.
    private(set) static var lastWindowShown = Date.distantPast

    /// Call when a window becomes visible: the app needs a Dock presence to own a menu bar.
    static func beginWindowedSession() {
        lastWindowShown = Date()
        install()
        if NSApp.activationPolicy() != .regular {
            NSApp.setActivationPolicy(.regular)
        }
        NSApp.activate(ignoringOtherApps: true)
    }

    /// Call after a window closes. Reverts to accessory once nothing is left on screen, so the
    /// app goes back to being just a menubar icon.
    static func endWindowedSessionIfLastWindow() {
        let visible = NSApp.windows.contains { $0.isVisible && !($0 is NSPanel) }
        guard !visible else { return }
        NSApp.setActivationPolicy(.accessory)
    }

    // MARK: - Menus

    /// The application menu. Its title is ignored by AppKit, which uses the bundle name.
    ///
    /// Targets are passed in rather than read from `NSApp` so the structure can be built and
    /// asserted on without a running application: touching `NSApp` from a test process hangs it.
    static func applicationMenuItem(
        settingsTarget: AnyObject?, quitTarget: AnyObject?
    ) -> NSMenuItem {
        let item = NSMenuItem()
        let menu = NSMenu()
        // The delegate's panel, not NSApplication's bare one: that one shows no build fingerprint.
        let about = menu.addItem(
            withTitle: localized("About Downtimer"), action: #selector(AppDelegate.showAbout),
            keyEquivalent: ""
        )
        about.target = settingsTarget
        // Here as well as in the title bar while Option is held, so it is found where macOS apps
        // put it. Both open one window and share one look (`AppDelegate.checkForUpdates`).
        let check = menu.addItem(
            withTitle: localized("Check for Updates…"),
            action: #selector(AppDelegate.checkForUpdates), keyEquivalent: ""
        )
        check.target = settingsTarget
        menu.addItem(.separator())
        // `Settings…` and ⌘, because that is where macOS has put them since Ventura, and where
        // anybody looks first. The status item's own copy of this row cannot substitute: a
        // status-item menu registers no key equivalents, so ⌘, was declared there and bound to
        // nothing. This is the item that gives the shortcut somewhere to live.
        let settings = menu.addItem(
            withTitle: localized("Settings…"), action: #selector(AppDelegate.openSettings),
            keyEquivalent: ","
        )
        settings.target = settingsTarget
        // Beside Settings… because it is that window, on its other tab. No shortcut: ⌘, is the
        // convention for Settings and nothing comparable exists for one of its tabs.
        let repositories = menu.addItem(
            withTitle: localized("Repositories…"),
            action: #selector(AppDelegate.openRepositories),
            keyEquivalent: ""
        )
        repositories.target = settingsTarget
        menu.addItem(.separator())
        menu.addItem(
            withTitle: localized("Hide Downtimer"), action: #selector(NSApplication.hide(_:)),
            keyEquivalent: "h"
        )
        menu.addItem(.separator())
        let quit = menu.addItem(
            withTitle: localized("Quit Downtimer"), action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )
        quit.target = quitTarget
        item.submenu = menu
        return item
    }

    /// Edit, purely so the standard editing key equivalents exist. The responder chain does the
    /// work; these items only give the shortcuts somewhere to be declared.
    private static func editMenuItem() -> NSMenuItem {
        let item = NSMenuItem()
        let menu = NSMenu(title: localized("Edit"))
        menu.addItem(
            withTitle: localized("Cut"), action: #selector(NSText.cut(_:)), keyEquivalent: "x"
        )
        menu.addItem(
            withTitle: localized("Copy"), action: #selector(NSText.copy(_:)), keyEquivalent: "c"
        )
        menu.addItem(
            withTitle: localized("Paste"), action: #selector(NSText.paste(_:)), keyEquivalent: "v"
        )
        menu.addItem(.separator())
        menu.addItem(
            withTitle: localized("Select All"), action: #selector(NSText.selectAll(_:)),
            keyEquivalent: "a"
        )
        item.submenu = menu
        return item
    }

    private static func windowMenuItem() -> NSMenuItem {
        let item = NSMenuItem()
        let menu = NSMenu(title: localized("Window"))
        menu.addItem(
            withTitle: localized("Close"), action: #selector(NSWindow.performClose(_:)),
            keyEquivalent: "w"
        )
        menu.addItem(
            withTitle: localized("Minimize"), action: #selector(NSWindow.performMiniaturize(_:)),
            keyEquivalent: "m"
        )
        item.submenu = menu
        NSApp.windowsMenu = menu
        return item
    }

    /// Help: the Help book, then *Report an Issue…*, which opens GitHub's bug report form in the
    /// browser with the version and macOS filled in (`IssueReport`), for the person to read and
    /// submit. Targets are injected, as for the application menu, so a test reads the structure
    /// without `NSApp`.
    static func helpMenuItem(helpTarget: AnyObject?, reportTarget: AnyObject?) -> NSMenuItem {
        let item = NSMenuItem()
        let menu = NSMenu(title: localized("Help"))
        let book = menu.addItem(
            withTitle: localized("Downtimer Help"), action: #selector(NSApplication.showHelp(_:)),
            keyEquivalent: "?"
        )
        book.target = helpTarget
        menu.addItem(.separator())
        let report = menu.addItem(
            withTitle: localized("Report an Issue…"),
            action: #selector(IssueReporter.reportIssue(_:)), keyEquivalent: ""
        )
        report.target = reportTarget
        item.submenu = menu
        return item
    }
}
