import AppKit
import SwiftUI

/// The Settings window's tabs. The raw value is the tab item's identifier.
enum SettingsTab: String {
    /// What is installed, what adding the rest unlocks, and *Advanced*. Where the window opens.
    case setup
    /// The daemon's preflight verdicts and the tool paths.
    case dependencies
    case repositories
    /// Every package a team manages, with *Check*, *Mine* and *Snooze* per package.
    case managedPackages
    /// Every setting a person may change, by light, with its key and where its value came from.
    case allSettings
}

/// The Settings window: what the daemon is enforcing, and where its tools are.
///
/// It used to be read-only, on the reasoning that `defaults write` is the one writer with
/// correct managed-layer semantics and text fields here would invite a second source of truth.
/// The first half of that is right and is why this writes through `UserDefaults.standard` - the
/// app's bundle identifier *is* the preference domain, so this is the same store `defaults`
/// edits and CFPreferences still merges any managed layer when the daemon reads it. The second
/// half was wrong: there is no second source of truth, only one surface that refused to touch
/// it, which left pointing at a different osquery or git as a terminal errand.
///
/// Every tab is SwiftUI hosted in this AppKit window, each over a model that documents what it
/// does: `DependenciesModel` says why only `tool_paths` is editable there.
///
/// The Setup tab opens first. It shows the app's own probe of the tools (`ToolProbe`) and, under
/// *Advanced*, collapsed by default, writes `GitLightEnabled` and `GitRoots`; `SetupModel` owns
/// both.
///
/// The Repositories tab writes two more keys, `GitIgnoreRepos` and `GitOverrideRepoHelpers`,
/// through the same domain and with the same managed-layer rule; `RepositoriesModel` owns them.
/// `GitUpstreamSkipRepos` is read
/// there and never written: it is set from the command line.
///
/// The Managed Packages tab writes `ManagedPackagesUnchecked`, `ManagedPackagesMine` and
/// `ManagedPackagesSnoozed` the same way; `ManagedPackagesModel` owns them.
///
/// The All Settings tab lists every setting in `SettingsCatalog`, by light, and writes the ones
/// with a field; `AllSettingsModel` owns them.
@MainActor
final class SettingsWindow: NSObject, NSWindowDelegate, NSTabViewDelegate {
    private var window: NSWindow?
    private var tabView: NSTabView?
    /// The Dependencies tab: SwiftUI in a hosting view, over a model that outlives the window.
    private let dependencies: DependenciesModel
    private let repositories: RepositoriesModel
    private let setup: SetupModel
    private let allSettings: AllSettingsModel
    private let managedPackages: ManagedPackagesModel
    /// Puts the activation policy back once nothing is on screen. Injected so a test can see the
    /// close reach it without a running application.
    private let endWindowedSession: @MainActor () -> Void
    private var repositoriesView: NSView?
    /// Wide enough that Repositories shows every column at its ideal width without scrolling.
    static let contentSize = NSSize(width: 940, height: 620)
    /// Small enough for a 1280x800 display with the Dock and menu bar taking their share. The
    /// height is what Repositories needs with a repo selected, inside the tab view's border and
    /// strip (`tabContentSize`): `RepositoriesView.tableFloor` of table above the detail's
    /// heading, local work, two commands and the removal note, under the intro and the *YOLO*
    /// header control with its warning, 524pt of tab in all.
    static let minimumContentSize = NSSize(width: 620, height: 592)

    init(
        dependencies: DependenciesModel? = nil,
        repositories: RepositoriesModel? = nil,
        setup: SetupModel? = nil,
        allSettings: AllSettingsModel? = nil,
        managedPackages: ManagedPackagesModel? = nil,
        endWindowedSession: @escaping @MainActor () -> Void = {
            MainMenu.endWindowedSessionIfLastWindow()
        }
    ) {
        // Built here rather than as default arguments, which are not evaluated on the main actor.
        self.dependencies = dependencies ?? DependenciesModel()
        self.repositories = repositories ?? RepositoriesModel()
        self.setup = setup ?? SetupModel()
        self.allSettings = allSettings ?? AllSettingsModel()
        self.managedPackages = managedPackages ?? ManagedPackagesModel()
        self.endWindowedSession = endWindowedSession
        super.init()
    }

    /// The default size, clipped to whatever screen this is actually opening on.
    ///
    /// 760x580 is comfortable on a large display and taller than the content area of a 12-inch
    /// MacBook, where a window that opens bigger than the screen cannot be resized back by
    /// dragging an edge nobody can reach.
    private static func startingSize() -> NSSize {
        guard let visible = NSScreen.main?.visibleFrame else { return contentSize }
        return NSSize(
            width: min(contentSize.width, visible.width - 40),
            height: min(contentSize.height, visible.height - 40)
        )
    }
    /// Opens the window, on `tab` when one is named and on whichever was showing when not.
    /// `selecting` is a repo path for the Repositories tab; nil there means the whole list.
    func show(tab: SettingsTab? = nil, selecting path: String? = nil, expandingAdvanced: Bool = false) {
        // Locked again and reread on every open, so a reopened window is not still unlocked
        // from the last session and either open shows the latest dependencies.json.
        dependencies.beginSession()
        setup.reload()
        allSettings.reload()
        // The status menu's *Advanced…*: Setup with its collapsed section opened.
        if expandingAdvanced { setup.advancedExpanded = true }
        if let existing = window {
            land(on: tab, selecting: path)
            existing.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let created = NSWindow(
            contentRect: NSRect(origin: .zero, size: Self.startingSize()),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        created.title = localized("Settings")
        // A floor, so the window cannot be dragged narrower than its own columns, and no
        // ceiling: capping a resizable window fights the person resizing it. What made
        // expansion read as broken was the content not using the width, which is fixed where
        // the fields and the long detail lines are laid out rather than here.
        created.contentMinSize = Self.minimumContentSize
        created.delegate = self
        created.isReleasedWhenClosed = false
        created.center()
        created.contentView = buildTabs()
        window = created
        land(on: tab ?? .setup, selecting: path)
        // Never a path field: the Dependencies tab opens locked, and a locked path is text.
        created.initialFirstResponder = selectedTab == .repositories
            ? repositoriesFirstResponder : nil
        created.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func windowWillClose(_ notification: Notification) {
        // Keep the instance so reopening is instant. Every opener promotes the app to `.regular`
        // for the menu bar, and the launchd hand-off waits while it is, so the policy goes back
        // once nothing is on screen. Deferred, because this window is still visible here.
        let endWindowedSession = endWindowedSession
        DispatchQueue.main.async { endWindowedSession() }
    }

    /// Called by the app's directory watcher, the same one that refreshes the Resolution window.
    /// Only the Repositories tab follows the daemon's writes: the Dependencies tab has fields
    /// somebody may be typing into, and it is rebuilt when it is asked for instead.
    func refreshIfVisible() {
        guard window?.isVisible == true else { return }
        // A tool installed in Terminal since the tab appeared: the Setup tab probes again, as
        // the status menu does on every open.
        if selectedTab == .setup { setup.reload() }
        guard selectedTab == .repositories else { return }
        repositories.reloadIfChanged()
    }

    /// Back from Terminal after an install: the Setup tab probes again when the window becomes
    /// key, so its rows match the status menu's.
    func windowDidBecomeKey(_ notification: Notification) {
        if selectedTab == .setup { setup.reload() }
    }

    /// What should take the keyboard when the Repositories tab opens: the table, so arrow keys
    /// move through repos rather than landing in a command. SwiftUI's `Table` is an
    /// `NSTableView` on macOS, found in the hosting view because SwiftUI names no handle to it.
    private var repositoriesFirstResponder: NSView? {
        repositoriesView.flatMap(Self.firstTable(in:))
    }

    static func firstTable(in view: NSView) -> NSTableView? {
        if let table = view as? NSTableView { return table }
        // Depth first, so the first table in drawing order wins.
        return view.subviews.lazy.compactMap(firstTable(in:)).first
    }

    // MARK: - Tabs

    var selectedTab: SettingsTab? {
        (tabView?.selectedTabViewItem?.identifier as? String).flatMap(SettingsTab.init(rawValue:))
    }

    /// The inset between the window's content and the tab view, on every side.
    private static let tabInset: CGFloat = 10

    /// The area a tab's view actually gets inside a window of `contentSize`: the window less
    /// `tabInset`, less the tab view's own border and tab strip. Measured from a real
    /// `NSTabView` rather than assumed, because the strip's height is the system's to choose,
    /// and a layout test holding a tab at the whole window's size overstates it by about 66pt.
    static func tabContentSize(for contentSize: NSSize) -> NSSize {
        let tabs = NSTabView(frame: NSRect(
            x: 0, y: 0,
            width: contentSize.width - 2 * tabInset, height: contentSize.height - 2 * tabInset
        ))
        tabs.addTabViewItem(NSTabViewItem(identifier: "measure"))
        return tabs.contentRect.size
    }

    private func buildTabs() -> NSView {
        let tabs = NSTabView()
        tabs.delegate = self
        let setupItem = NSTabViewItem(identifier: SettingsTab.setup.rawValue)
        setupItem.label = "Setup"
        setupItem.view = Self.hostingView(for: setup)
        let dependenciesItem = NSTabViewItem(identifier: SettingsTab.dependencies.rawValue)
        dependenciesItem.label = "Dependencies"
        dependenciesItem.view = Self.hostingView(for: self.dependencies)
        let repositoriesItem = NSTabViewItem(identifier: SettingsTab.repositories.rawValue)
        repositoriesItem.label = "Repositories"
        let repositoriesHost = Self.hostingView(for: repositories)
        repositoriesView = repositoriesHost
        repositoriesItem.view = repositoriesHost
        tabs.addTabViewItem(setupItem)
        tabs.addTabViewItem(dependenciesItem)
        tabs.addTabViewItem(repositoriesItem)
        let managedItem = NSTabViewItem(identifier: SettingsTab.managedPackages.rawValue)
        managedItem.label = "Managed Packages"
        managedItem.view = Self.hostingView(for: managedPackages)
        tabs.addTabViewItem(managedItem)
        let allSettingsItem = NSTabViewItem(identifier: SettingsTab.allSettings.rawValue)
        allSettingsItem.label = "All Settings"
        allSettingsItem.view = Self.hostingView(for: allSettings)
        tabs.addTabViewItem(allSettingsItem)
        tabView = tabs

        let container = NSView()
        tabs.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(tabs)
        NSLayoutConstraint.activate([
            tabs.topAnchor.constraint(equalTo: container.topAnchor, constant: Self.tabInset),
            tabs.leadingAnchor.constraint(
                equalTo: container.leadingAnchor, constant: Self.tabInset
            ),
            tabs.trailingAnchor.constraint(
                equalTo: container.trailingAnchor, constant: -Self.tabInset
            ),
            tabs.bottomAnchor.constraint(
                equalTo: container.bottomAnchor, constant: -Self.tabInset
            ),
        ])
        return container
    }

    /// Selects `tab`, or leaves the current one, and puts the Repositories tab on `path`.
    private func land(on tab: SettingsTab?, selecting path: String?) {
        if let tab {
            tabView?.selectTabViewItem(withIdentifier: tab.rawValue)
        }
        guard selectedTab == .repositories else {
            repositories.reloadIfChanged()
            return
        }
        if tab == .repositories {
            repositories.show(path.map { .repo($0) } ?? .list)
            window?.makeFirstResponder(repositoriesFirstResponder)
        } else {
            repositories.reloadIfChanged()
        }
    }

    func tabView(_ tabView: NSTabView, didSelect tabViewItem: NSTabViewItem?) {
        if selectedTab == .repositories {
            repositories.reloadIfChanged()
        } else if selectedTab == .setup {
            // A tool installed or a path saved since the window opened shows on returning here.
            setup.reload()
        } else if selectedTab == .managedPackages {
            // The last third-party check's list, and any choice written since the window opened.
            managedPackages.reload()
        } else if selectedTab == .allSettings {
            // A value another tab or defaults wrote since shows on arriving here.
            allSettings.reload()
        }
    }

    /// The Dependencies tab's view for `model`, as the window and the layout check build it.
    ///
    /// Minimum size only. By default a hosting view also publishes SwiftUI's ideal size as its
    /// intrinsic size, and the ideal width of a paragraph is the paragraph on one line - the
    /// window-widening a plain AppKit label caused. With the scroll view at the root the default
    /// measured no wider, so this guards the next root that does not scroll.
    static func hostingView(for model: DependenciesModel) -> NSView {
        let host = NSHostingView(rootView: DependenciesView(model: model))
        host.sizingOptions = [.minSize]
        return host
    }

    /// The Setup tab's view for `model`, as the window and the layout check build it. Minimum
    /// size only, for the Dependencies tab's reason: the root scrolls, and a published ideal
    /// width would be each paragraph on one line.
    static func hostingView(for model: SetupModel) -> NSView {
        let host = NSHostingView(rootView: SetupView(model: model))
        host.sizingOptions = [.minSize]
        return host
    }

    /// The All Settings tab's view for `model`, as the window and the layout check build it.
    /// Minimum size only, for the Setup tab's reason.
    static func hostingView(for model: AllSettingsModel) -> NSView {
        let host = NSHostingView(rootView: AllSettingsView(model: model))
        host.sizingOptions = [.minSize]
        return host
    }

    /// The Managed Packages tab's view for `model`, as the window and the layout check build it.
    /// No published size, for the Repositories tab's reason: a table of wrapping text above it.
    static func hostingView(for model: ManagedPackagesModel) -> NSView {
        let host = NSHostingView(rootView: ManagedPackagesView(model: model))
        host.sizingOptions = []
        return host
    }

    /// The Repositories tab's view for `model`, as the window and the layout check build it.
    ///
    /// No published size at all, unlike the Dependencies tab. SwiftUI computes the minimum per
    /// axis from a zero proposal, so the minimum height of a tab of wrapping text is its height
    /// at 239pt wide, far taller than at the 620pt the window cannot go below, and a required
    /// constraint of that size would hold the window taller than `contentMinSize`. That minimum
    /// is what keeps this tab readable, and `LayoutTests` measures the tab against it.
    static func hostingView(for model: RepositoriesModel) -> NSView {
        let host = NSHostingView(rootView: RepositoriesView(model: model))
        host.sizingOptions = []
        return host
    }
}
