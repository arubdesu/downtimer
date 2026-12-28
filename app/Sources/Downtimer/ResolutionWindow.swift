import AppKit
import SwiftUI

/// The Resolution window: gaps that can be closed now, with the command that closes each.
///
/// A real NSTableView rather than a stack of labels, because the row count varies with how much
/// has drifted and the columns are worth sorting by eye. Selecting a row reveals its detail and
/// its command; nothing here executes a command — a URL can be opened, which is navigation rather than execution —, so a command that spends a credential or wants
/// sudo is copied deliberately by a human. The one thing launched is an unused app on its own
/// row, through Launch Services, because opening it is that row's remedy rather than a command.
@MainActor
final class ResolutionWindow: NSObject, NSWindowDelegate, NSOutlineViewDataSource,
    NSOutlineViewDelegate
{
    /// Posted when a row's destination is the Settings window. `AppDelegate` owns that window,
    /// so this asks rather than reaching across and opening a second instance.
    static let openSettingsRequest = Notification.Name("downtimer.openSettingsRequest")
    /// Posted when a git row's destination is the Settings window's Repositories tab. Includes
    /// `RepositoriesLink.userInfo`: a repo path to select, or nothing for the whole list.
    static let openRepositoriesRequest = Notification.Name("downtimer.openRepositoriesRequest")
    /// Posted by *Side Quests…* in the header. `AppDelegate` owns the Side Quests window, as it
    /// owns Settings, so there is one instance whichever surface opened it.
    static let openSideQuestsRequest = Notification.Name("downtimer.openSideQuestsRequest")

    private var window: NSWindow?
    private var tableView: NSOutlineView?
    private var tree: [OutlineNode] = [] {
        didSet { filteredCache = nil }
    }
    /// The search field over the outline, and what it holds. Not saved: closing the window
    /// clears it, so the outline always opens whole.
    private var searchField: NSSearchField?
    private(set) var searchText = "" {
        didSet { filteredCache = nil }
    }
    /// `OutlineFilter.apply` over the drawn rows, kept until the rows or the query change: the
    /// data source asks for children far more often than either does.
    private var filteredCache: [FilteredRow]?
    /// The line above the outline, rewritten on every rebuild so it describes the report drawn.
    private var headerField: NSTextField?
    /// The file is there and did not decode. Not the same as no file: no check has run yet is
    /// news, a report nobody can read is a fault, and neither may leave old rows on screen.
    private var reportUnreadable = false
    private var detailField: NSTextView?
    private var detailScroll: DetailScrollView?
    /// The pane's account of the selection, shown from its first line: a finding's summary, or a
    /// category's or the snoozes' whole account. The scroll view is told, so its height follows
    /// the text and its fade the overflow.
    private var detailText: String {
        get { detailField?.string ?? "" }
        set {
            detailField?.string = newValue
            detailField?.scroll(.zero)
            detailScroll?.textChanged()
        }
    }
    /// *More*, under the detail: opens the rest of a finding's measured detail and its command
    /// note directly under itself. Collapsed to no height on a row with nothing more.
    private var moreButton: NSButton?
    private var moreCollapsed: NSLayoutConstraint?
    /// The rest of the account *More* opens, in its own scrolling text under the disclosure, so it
    /// opens downward from the label clicked and pushes the command and buttons down. It was the
    /// tail of the summary's own text view, which sits above *More*, so the opened text appeared
    /// above the disclosure that opened it. Zero height, with no gap, while closed.
    private var moreField: NSTextView?
    private var moreScroll: DetailScrollView?
    private var moreTextCollapsed: NSLayoutConstraint?
    private var moreGap: NSLayoutConstraint?
    private var moreText: String {
        get { moreField?.string ?? "" }
        set {
            moreField?.string = newValue
            moreField?.scroll(.zero)
            moreScroll?.textChanged()
        }
    }
    /// Whether *More* is open. Kept across selections while the window is open, as a light's
    /// fold keeps its click: a person who opened it once is reading at that depth.
    private(set) var moreExpanded = false
    /// What the pane shows for the selection, the same model the Side Quests panel draws.
    private var paneContent: PaneContent?
    /// The (i) beside the detail, opening the row's walkthrough from the bundled tasks document.
    private var walkthroughButton: NSButton?
    /// Read once from the bundle; nil in a build that does not include it, which disables (i).
    private lazy var walkthroughDocument: String? = Walkthrough.bundledDocument()
    private var walkthroughPopover: NSPopover?
    /// Snoozes the selected finding or item, under the (i). Its writer is this window's.
    private var snoozeControl: SnoozeControl?
    private var runningSnooze: Process?
    /// Why the last snooze was not recorded, shown in the outcome line until the selection moves.
    private var snoozeMessage: String?
    private var commandField: NSTextField?
    private var openButton: NSButton?
    /// *Copy Batch Command*, in the open button's place on a finding whose items have fast-forward
    /// pulls. A finding of several has no path to reveal, so the two never show at once.
    private var batchButton: NSButton?
    /// The URL the highlighted row can open, when it has one. Stored rather than re-parsed so the
    /// button and the click agree about what they are opening.
    private var openableURL: URL?
    /// A path to show in Finder when the row has a location but no URL.
    private var revealTarget: String?
    /// What the open button does with `revealTarget`: Terminal for a checkout, a launch for an
    /// unused app, a copied remove command for a CLI tool that has one, Finder otherwise - see
    /// `PathRowButton`. Decided once per selection so the title and the click agree about which
    /// kind it is.
    private var revealKind = PathRowButton.Kind.location
    /// *Open App* beside *Copy Remove Command* on an unused app's row, and the bundle it launches
    /// (`PathRowButton.launchBeside`). Hidden, and nil, on every other row.
    private var launchButton: NSButton?
    private var launchTarget: String?
    /// Flips the open button's title, and reveals the title bar's Expert switch, while Option is held. Installed while the window is open
    /// and removed when it closes, so no keystroke elsewhere in the app reaches it.
    private var modifierMonitor: Any?
    /// ⌘F and Esc for the search over the outline (`SearchKey`), installed and removed with
    /// `modifierMonitor` and on the same terms.
    private var searchKeyMonitor: Any?
    /// Set when the described category's answer lives in the Settings window rather than in a
    /// row. `dependencies` is the one: it has no findings to select on a working machine, so a
    /// click used to reveal nothing and read as a dead control.
    private var opensSettings = false
    /// A second destination button rather than another mode of `openButton`. A `git-repos` item
    /// already has a use for that one - *Open in Terminal* on the checkout, *Reveal in Finder*
    /// with Option - and taking it over would have changed what every repo row offers.
    private var repositoriesButton: NSButton?
    private var repositoriesLink: RepositoriesLink?
    /// What the trailing button does on a row that is not a git row: an app's *Copy Full
    /// Removal*, or *Verify Folder* on a removal collapsed to its package's folder. The git rows'
    /// *Repositories…* keeps the slot first; the three never meet on one row.
    private var secondaryAction: SecondaryAction?
    /// Set by *Verify Folder* for the one re-check it starts.
    private var verifyFolderNext = false
    private var noteField: NSTextField?
    /// *Or remove it:* and the remove note, then the item's remove command in a scrolling well,
    /// under the command, for a row the daemon composed a removal for (`OutlineNode.removal`).
    /// Both collapse to no height otherwise, through `removalCollapsed` and the two gaps, so a
    /// row without one keeps the pane it always had.
    private var removalLabel: NSTextField?
    private var removalWell: TextWell?
    private var removalCollapsed: [NSLayoutConstraint] = []
    private var removalGaps: [NSLayoutConstraint] = []
    /// The re-check's answer, kept in the pane until the operator selects something else.
    private var outcomeField: NSTextField?
    private var copyButton: NSButton?
    private var recheckButton: NSButton?
    private var runningRecheck: Process?
    private var recheckPane = RecheckPaneState()
    private var recheckCount = 0
    /// Set while a reload puts the selection back itself. Those selection changes are the
    /// window's, not the operator's, and must not clear the outcome line they are restoring.
    private var restoringSelection = false
    /// Repaints the menubar icon from status.json. Set by `AppDelegate`, which owns the icon; a
    /// re-check that moved a square calls it in the same pass instead of waiting for the poll.
    var requestIconRefresh: (() -> Void)?
    /// Rows that were on screen before the last refresh and are not in the report now. Kept so
    /// they can be struck through in place rather than disappearing under the cursor, and
    /// cleared when the window closes so they never accumulate across sessions.
    private var resolvedRows: [ResolvedHistory.Entry] = [] {
        didSet { filteredCache = nil }
    }
    private var resolutions: [Resolution] = []
    private var verifications: [Verification] = []
    /// The report's dimmed headings, drawn unless the title bar hides what is complete.
    private var notCompared: [NotCompared] = []
    private var checkedCategories: [String] = []
    /// Categories a setting switched off, by preference key, so the column tells them apart from
    /// categories that could not be checked.
    private var checksOff: [String: String] = [:]
    /// The lights switched off when the report was last taken; the column draws no heading for
    /// them. Read from `config` with each report, so a switch moved shows at the next reload.
    private var lightsOff: Set<String> = []
    private var snoozeError = ""
    /// Every recorded snooze as the report states it, which the *Snoozed* group is built from.
    private var snoozes: [SnoozeRecord] = []
    /// The category column's state. `SidebarView` draws it; a click comes back through
    /// `jump(to:_:)`, which is the only path from the column into the outline.
    private(set) lazy var sidebar = SidebarModel { [weak self] category, verdict in
        self?.jump(to: category, verdict)
    }
    private var generatedUTC = ""
    /// The palette and emoji settings, read on every sidebar rebuild. Injected so a layout test
    /// builds the window from fixtures rather than from the host's preference domain.
    private let config: () -> AppConfig
    /// The operator's ranking table, read once: it marks expert rows (`ExpertKnowledge`) and
    /// orders each light's rows (`OutlineOrder`). Nil in a build without it, as under `swift test`.
    private let loadRanking: () -> ResolutionRanking?
    private lazy var ranking: ResolutionRanking? = loadRanking()

    /// `resolutions.json`, and whether the window is on screen; both injected so a test can
    /// drive a refresh without the support directory or a window on anyone's screen.
    private let reportURL: URL
    private let isShowing: (() -> Bool)?
    /// Reads `reportURL`; injected so a test can count how often the report is read.
    private let read: (URL) -> Data?
    /// The report's size, modification date and file number, or nil when it cannot be stat'd;
    /// injected so a test can hold it still while the bytes change, or the other way round.
    private let stat: (URL) -> ReportStamp?
    /// How many times the outline was rebuilt, which is what a refresh test counts.
    private(set) var rebuildCount = 0
    /// The title bar's *Hide* and Expert choices, read from and written to `preferences`.
    let display: ResolutionDisplay
    /// Whether an update is staged. The trailing title-bar slot exists only while it is.
    let stagedUpdate: StagedUpdate
    /// Set by the app delegate once the updater exists, which is after this window is.
    var restartToUpdate: () -> Void
    /// The one-time hand-over of a root-owned copy, set by the app delegate with the restart.
    var handOverForUpdates: () -> Void = {}
    /// *Check for Updates*, the Option-revealed button in the same slot, set with the restart.
    var checkForUpdates: () -> Void = {}
    private var updateSlot: UpdateSlot?

    init(
        config: @escaping () -> AppConfig = AppConfig.load,
        reportURL: URL = ResolutionReport.url,
        isShowing: (() -> Bool)? = nil,
        read: @escaping (URL) -> Data? = { try? Data(contentsOf: $0) },
        stat: @escaping (URL) -> ReportStamp? = ReportStamp.init(of:),
        preferences: PreferenceStore = AppIdentity.preferences,
        stagedUpdate: StagedUpdate? = nil,
        restartToUpdate: @escaping () -> Void = {},
        ranking: @escaping () -> ResolutionRanking? = { ResolutionRanking.bundled() }
    ) {
        self.config = config
        self.loadRanking = ranking
        self.reportURL = reportURL
        self.isShowing = isShowing
        self.read = read
        self.stat = stat
        self.display = ResolutionDisplay(preferences: preferences)
        self.stagedUpdate = stagedUpdate ?? StagedUpdate()
        self.restartToUpdate = restartToUpdate
        super.init()
        sidebar.hidesQuiet = display.hidesAnything
        sidebar.hidesOptional = display.hidesOptional
        sidebar.hiddenLights = display.hiddenLights
        sidebar.switchesAreManaged = display.lightsAreManaged
        sidebar.switchLight = { [weak self] light, shown in
            self?.display.setLight(light, shown: shown)
        }
        sidebar.chooseSnoozed = { [weak self] in self?.describeSnoozed() }
        display.changed = { [weak self] in self?.displayChanged() }
    }

    // Wide enough for the three columns *plus* the category column: 830pt of columns, 132pt of
    // sidebar, and the insets between them. The old 860 was sized for the columns alone, so
    // adding the sidebar clipped the table and pushed the button row off the trailing edge.
    private static let contentSize = NSSize(
        width: ResolutionWindowMetrics.defaultContentWidth, height: 580
    )
    // `Caution` used to sit here and was empty on most rows. `Where` is the column somebody
    // actually needs: the path, repo or owner they have to go and look at. The command gets the
    // remaining width because copying it is the point of the window.
    private static let columns: [(id: String, title: String, width: CGFloat)] = [
        ("title", "Needs fixing", ResolutionWindowMetrics.columnWidths[0]),
        ("path", "Where", ResolutionWindowMetrics.columnWidths[1]),
        ("command", "Command to copy", ResolutionWindowMetrics.columnWidths[2]),
    ]
    /// The bytes of `resolutions.json` the outline was last built from. Nil before the first
    /// build and when the file could not be read, which a later read can then differ from.
    private var drawnReport: Data?
    /// The stamp `reportURL` had just before `drawnReport` was read by a refresh, or nil when
    /// anything else last read it. Only a match lets a refresh skip the read.
    private var drawnStamp: ReportStamp?


    /// Coming on screen rather than forward: the folds' state is decided again from the next
    /// report, and a visit's reveal of optional work gives way to the saved *Hide Optional*.
    func arrive() {
        sidebar.awaitArrival()
        display.arrive()
    }

    /// Brings the window up on `target`, the finding a menu row named, or where it was when the
    /// row named nothing or its finding has left the report.
    func show(selecting target: OutlineRowKey? = nil) {
        // Coming on screen rather than forward: whether the folds arrive open is decided again
        // from the report about to be read, and a click from the last sitting does not carry.
        if window?.isVisible != true {
            arrive()
        }
        if let existing = window {
            // The rows as well as the model. Refreshing only the model left the outline showing
            // rows from the last time it was open while its data source answered for new ones.
            let current = currentKey()
            rebuild(from: read(reportURL))
            settleReopened(on: target, previous: current)
            renderPane()
            existing.makeKeyAndOrderFront(nil)
            MainMenu.beginWindowedSession()
            watchModifierKeys()
            return
        }
        reloadData(from: read(reportURL))
        let created = NSWindow(
            contentRect: NSRect(origin: .zero, size: Self.contentSize),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        created.title = localized("Downtimer — Resolutions")
        created.delegate = self
        created.isReleasedWhenClosed = false
        created.center()
        // A hard ceiling as well as wrapping: nothing inside should ever be able to make this
        // window unusable, and a constraint is easier to reason about than every label's
        // intrinsic size.
        // The table scrolls horizontally, so it may be narrower than its columns. The button row
        // may not: a control nobody can reach is worse than a column nobody can read.
        created.contentMinSize = NSSize(
            width: ResolutionWindowMetrics.minimumContentWidth, height: 420
        )
        created.contentView = buildContentView()
        // Leading: *Hide* and the Option-revealed Expert switch. Trailing: nothing at all until
        // an update is staged or the hand-over is offered - `UpdateSlot` adds it then and
        // removes it after.
        created.addTitlebarAccessoryViewController(
            ResolutionTitlebar.leadingAccessory(display: display)
        )
        updateSlot = UpdateSlot(
            offer: stagedUpdate, host: created, action: { [weak self] in self?.restartToUpdate() },
            handover: { [weak self] in self?.handOverForUpdates() },
            check: { [weak self] in self?.checkForUpdates() }
        )
        window = created
        created.makeKeyAndOrderFront(nil)
        MainMenu.beginWindowedSession()
        watchModifierKeys()
        if !land(on: target) {
            selectFirstRow()
        }
    }

    /// Selects the row `target` names, as though the operator had clicked it, or does nothing
    /// and returns false when the report no longer contains it.
    ///
    /// Resolved through `OutlineSelection.restore`, so a finding whose count moved since the menu
    /// was drawn - which renames it - still lands in its category, on the blocking finding when
    /// there is one. An operator's choice rather than a reload's, so the outcome line of a
    /// re-check on another row goes.
    @discardableResult
    func land(on target: OutlineRowKey?) -> Bool {
        // A menu row naming optional work while *Hide Optional* is on: the person asked for that
        // row, so the window shows optional work for this visit, rather than landing nowhere.
        // The saved choice is not written, and comes back at the next arrival.
        if OutlineSelection.restore(target, in: tree) == nil, let target, display.hidesOptional,
           resolutions.contains(where: { $0.category == target.category && Self.isOptionalWork($0) })
        {
            display.showOptionalForThisVisit()
        }
        // A menu row naming a finding under a light whose switch is off: the person asked for
        // that row, so the light's switch goes back on, saved, rather than landing nowhere.
        if OutlineSelection.restore(target, in: tree) == nil, let target,
           let light = resolutions.first(where: {
               $0.category == target.category && display.hiddenLights.contains($0.light)
           })?.light
        {
            display.setLight(light, shown: true)
        }
        guard let table = tableView, let found = OutlineSelection.restore(target, in: tree)
        else {
            return false
        }
        // A menu row the search is hiding: the person asked for that row, so the search clears,
        // as a light's switch goes back on above, rather than landing nowhere.
        if let filtered = OutlineFilter.apply(searchText, to: rootRows),
           !OutlineFilter.contains(found, in: filtered)
        {
            search(for: "")
        }
        expandWorkSections(table)
        // A category in a light's fold opens that fold, so the row selected below sits under
        // a category the column shows rather than behind a closed line.
        sidebar.revealFolded(found.category)
        recheckPane.select(found)
        applySelection(found, toTop: true)
        renderPane()
        // The pane's height follows the row it describes (*More*, the remove command), so the
        // outline is scrolled again once the pane is filled: scrolled before, a row low in a
        // repo or app heading ended under the pane that grew below it.
        if table.selectedRow >= 0 {
            table.enclosingScrollView?.superview?.layoutSubtreeIfNeeded()
            ResolutionWindow.scrollCategoryToTop(of: table.selectedRow, in: table)
        }
        return currentKey() == found
    }

    /// The pane as a finished re-check of the selected row leaves it, through the same state and
    /// render a real answer takes, for the layout tests: the outcome line's room is only ever
    /// contested once a line is in it, and running the daemon to get one is not a test.
    func showRecheckOutcome(_ line: RecheckLine) {
        let request = RecheckRequest(
            id: -1, category: "", path: "", key: currentKey(), title: "", wasConfirmed: false,
            lightsBefore: nil
        )
        recheckPane.begin(request)
        recheckPane.finish(
            request, RecheckAftermath(selection: currentKey(), line: line, refreshIcon: false)
        )
        renderPane()
    }

    /// Where a window already open lands when it is brought up again: on `target`, else back on
    /// `previous`, else on the first row as a fresh open does. Restoring nothing would leave a
    /// window the operator asked for with no row selected and an empty pane.
    func settleReopened(on target: OutlineRowKey?, previous: OutlineRowKey?) {
        guard !land(on: target) else { return }
        let restored = OutlineSelection.restore(previous, in: tree)
        // Cleared first, so an index kept across the reload is never what stays selected.
        applySelection(restored)
        if restored == nil {
            selectFirstRow()
        }
    }

    /// Takes `data`, the bytes of `reportURL` the caller read, as the window's report. False
    /// when there is none to read or it does not decode: every row of the last report is dropped
    /// then, because rows left on screen would present a report nobody can read as current, and
    /// a Re-check on one would ask about a row the file may no longer contain.
    @discardableResult
    private func reloadData(from data: Data?) -> Bool {
        drawnReport = data
        // Whoever read `data` did not record what it was stamped with; the next refresh reads.
        drawnStamp = nil
        guard let data, let report = ResolutionReport.decode(data) else {
            reportUnreadable = FileManager.default.fileExists(atPath: reportURL.path)
            resolutions = []
            verifications = []
            notCompared = []
            checkedCategories = []
            checksOff = [:]
            snoozes = []
            tree = []
            generatedUTC = ""
            populateSidebar()
            return false
        }
        reportUnreadable = false
        adopt(report)
        return true
    }

    /// Takes `report` as the window's data, without reading the support directory.
    private func adopt(_ unfiltered: ResolutionReport) {
        // Without the work of a light switched off, so the outline, the header's count and the
        // column agree, whether or not the daemon has published since the switch moved.
        lightsOff = config().lightsOff
        let report = unfiltered.withoutLights(lightsOff)
        resolutions = report.resolutions
        verifications = report.verifications
        notCompared = report.notCompared
        checkedCategories = report.checked
        checksOff = report.checksOff
        snoozeError = report.snoozeError
        snoozes = report.snoozes
        tree = displayedTree()
        generatedUTC = report.generatedUTC
        display.expertHelp = ExpertKnowledge.switchHelp(
            beyond: ExpertKnowledge.beyondTable(resolutions, ranking: ranking)
        )
        // Verdicts move with the data, so the column is rebuilt rather than styled once.
        populateSidebar()
    }

    /// The outline as the title bar's choices draw it: findings `ExpertKnowledge` hides while
    /// Expert is off are left out, and *Hide Optional* drops findings no light waits on. The sidebar's
    /// verdicts leave out what Expert hides (`ExpertKnowledge.shown`) and count everything else, so a
    /// category never counts a row the outline cannot show. `describeCategory` says what Expert
    /// is keeping out of view.
    private func displayedTree() -> [OutlineNode] {
        let expert = display.expert
        let hidesOptional = display.hidesOptional
        let ranking = ranking
        // A filter: Expert's hidden findings, and under *Hide Optional* every finding that is
        // work no light waits on. A waiting finding is not work, so it stays, under *Checked*.
        let shown = resolutions.filter {
            !ExpertKnowledge.hiddenFromMainWindow($0, expert: expert, ranking: ranking)
                && !(hidesOptional && Self.isOptionalWork($0))
        }
        // The dimmed headings go with *Hide Complete* and come back with *Show All*: what was
        // not compared is not work, and the sidebar's verdict line still counts it.
        let tree = OutlineNode.tree(
            from: shown, verifications: verifications, ranking: ranking,
            tracked: OutlineNode.trackedCount(resolutions, verifications),
            notCompared: display.hidesAnything ? [] : notCompared
        )
        return Self.withoutHiddenLights(tree, display.hiddenLights)
    }

    /// `tree` without the light headings whose switch is off (T48). *Snoozed* and *Checked*
    /// stay whole: they have no switch, and what was put off must stay in view.
    nonisolated static func withoutHiddenLights(
        _ tree: [OutlineNode], _ hidden: Set<String>
    ) -> [OutlineNode] {
        guard !hidden.isEmpty else { return tree }
        return tree.filter { node in
            guard case .light(let key, _, _, _) = node else { return true }
            return !hidden.contains(key)
        }
    }

    /// The header's note while a switch is off: "(showing Apple only)", the lights still shown
    /// named in the menu's order, or "(showing no light)" with every switch off. Empty while
    /// every light that is on is shown. The counts before it stay those of every light.
    nonisolated static func filterNote(hidden: Set<String>, lightsOff: Set<String>) -> String {
        let lights = StatusStore.lightOrder.filter { !lightsOff.contains($0) }
        guard lights.contains(where: hidden.contains) else { return "" }
        let shown = lights.filter { !hidden.contains($0) }.map(LightLabels.title(for:))
        guard let last = shown.last else { return "(showing no light)" }
        let names = shown.count == 1
            ? last : shown.dropLast().joined(separator: ", ") + " and " + last
        return "(showing \(names) only)"
    }

    /// Work no light waits on: what *Hide Optional* takes out and the Side Quests window lists.
    nonisolated static func isOptionalWork(_ finding: Resolution) -> Bool {
        !finding.blocksLight && finding.actionable
    }

    /// Findings Expert is keeping out of the main window, in `category` or in all of them.
    private func expertHidden(in category: String? = nil) -> Int {
        resolutions.filter {
            (category == nil || $0.category == category)
                && ExpertKnowledge.hiddenFromMainWindow($0, expert: display.expert, ranking: ranking)
        }.count
    }

    /// Optional work *Hide Optional* is keeping out of the outline, counted as findings.
    private func optionalHidden() -> Int {
        guard display.hidesOptional else { return 0 }
        return resolutions.filter {
            Self.isOptionalWork($0) && !$0.snoozed
                && !ExpertKnowledge.hiddenFromMainWindow($0, expert: display.expert, ranking: ranking)
        }.count
    }

    /// A title-bar choice changed: redraw the column and the outline from the report already
    /// read. Not through `rebuild`, whose struck-through bookkeeping would draw every row the
    /// choice hid as a thing just fixed.
    private func displayChanged() {
        sidebar.hidesQuiet = display.hidesAnything
        sidebar.hidesOptional = display.hidesOptional
        sidebar.hiddenLights = display.hiddenLights
        // The Expert switch moves what the column counts, so its verdicts are recomputed. The
        // same report, so the folds keep how they arrived.
        populateSidebar(arrives: false)
        let current = currentKey()
        tree = displayedTree()
        headerField?.stringValue = headerText
        guard let table = tableView else { return }
        restoringSelection = true
        table.reloadData()
        expandWorkSections(table)
        restoringSelection = false
        applySelection(OutlineSelection.restore(current, in: tree))
        if currentKey() == nil {
            selectFirstRow()
        }
        renderPane()
    }

    /// The search field's text, typed or cleared: the outline draws only what matches
    /// (`OutlineFilter`), the selection stays on its row while that row is drawn and clears when
    /// the search hides it, and nothing is selected in its place. The header line and the sidebar
    /// are left alone, because they count the report and not what is drawn. Internal for the
    /// tests, which search without a field editor.
    func search(for text: String) {
        if searchField?.stringValue != text {
            searchField?.stringValue = text
        }
        guard text != searchText else { return }
        let current = currentKey()
        searchText = text
        guard let table = tableView else { return }
        restoringSelection = true
        table.reloadData()
        expandWorkSections(table)
        restoringSelection = false
        applySelection(current)
        renderPane()
    }

    @objc private func searchChanged(_ sender: NSSearchField) {
        search(for: sender.stringValue)
    }

    /// The window's content built from `report`, through the same builder `show()` uses. For the
    /// layout check, which must not read the live support directory.
    func contentView(showing report: ResolutionReport) -> NSView {
        adopt(report)
        return buildContentView()
    }

    /// Every row a click can select, in the order the outline draws them. For the layout check,
    /// which selects each in turn through `land(on:)`.
    var selectableRows: [OutlineRowKey] { OutlineSelection.flatten(tree).map(\.key) }

    // MARK: - Layout

    private func buildContentView() -> NSView {
        let container = NSView(frame: NSRect(origin: .zero, size: Self.contentSize))

        let header = wrappingLabel(headerText, color: .secondaryLabelColor)
        header.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(header)
        headerField = header

        // In the header row rather than the button row: the button row acts on the selected
        // finding and is at its four-button budget, and this opens a different view of the work.
        let sideQuests = NSButton(
            title: localized("Side Quests…"), target: self, action: #selector(openSideQuests)
        )
        sideQuests.toolTip = localized("Spin a wheel for one thing no light waits on")
        sideQuests.setContentHuggingPriority(.required, for: .horizontal)
        sideQuests.setContentCompressionResistancePriority(.required, for: .horizontal)
        sideQuests.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(sideQuests)

        // Over the outline's column headers, the width of the outline: it filters the outline
        // and nothing else, so it sits with it rather than with the header line or the column.
        let search = NSSearchField()
        // Small: every point it takes comes out of the outline's rows at the window's minimum.
        search.controlSize = .small
        search.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
        search.placeholderString = localized("Filter by name, where or command")
        search.setAccessibilityLabel(localized("Filter the outline"))
        search.sendsSearchStringImmediately = true
        search.sendsWholeSearchString = false
        search.target = self
        search.action = #selector(searchChanged(_:))
        search.stringValue = searchText
        search.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(search)
        searchField = search

        let table = NSOutlineView()
        table.dataSource = self
        table.delegate = self
        table.usesAlternatingRowBackgroundColors = true
        // Derived from the body font so a larger accessibility text size does not clip rows.
        table.rowHeight = Typography.rowHeight
        table.style = .inset
        table.allowsMultipleSelection = false
        table.indentationPerLevel = 14
        // Without this AppKit shrinks the columns to fit the clip view, so a long path is
        // truncated and the horizontal scroller has nothing to scroll. Letting the total column
        // width stand means overflow becomes scrollable rather than invisible.
        table.columnAutoresizingStyle = .noColumnAutoresizing
        for column in Self.columns {
            let tableColumn = NSTableColumn(identifier: NSUserInterfaceItemIdentifier(column.id))
            tableColumn.title = column.title
            tableColumn.width = column.width
            // Without a maximum a long command sets the column's intrinsic width, which drags
            // the whole window wider than the screen. The scroll view handles overflow instead.
            tableColumn.maxWidth = 900
            tableColumn.minWidth = 80
            table.addTableColumn(tableColumn)
        }
        table.outlineTableColumn = table.tableColumns.first
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        // Horizontal scrolling rather than an ever-widening window: a long command is common and
        // must not be able to push the window past the display.
        scroll.hasHorizontalScroller = true
        scroll.autohidesScrollers = true
        scroll.borderType = .bezelBorder
        scroll.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(scroll)
        tableView = table

        // A text view, not a wrapping label in a scroll view: a label measures its height at
        // the width it was last given, so when the scroller appeared and took 15pt the label
        // kept the shorter height and its last line was cut off with nothing left to scroll
        // to. The text system lays out at the clip view's current width every time, so the
        // whole account is always there to scroll through.
        let detailScroll = DetailScrollView()
        let detail = Self.detailTextView(in: detailScroll)
        detail.setAccessibilityLabel(localized("About this finding"))
        detailField = detail
        container.addSubview(detailScroll)
        self.detailScroll = detailScroll
        // Asks for its text's height below the remove command's well (`belowStayPut`, further
        // down), so of the two it gives way first, and both before the table's floor; and never
        // gives back height its share holds, so a short account keeps the pane it had.
        detailScroll.setContentCompressionResistancePriority(
            NSLayoutConstraint.Priority(NSLayoutConstraint.Priority.windowSizeStayPut.rawValue - 20),
            for: .vertical
        )
        detailScroll.setContentHuggingPriority(NSLayoutConstraint.Priority(1), for: .vertical)
        // Added after the scroll view so it draws over its bottom edge.
        container.addSubview(detailScroll.overflowCue)

        // A disclosure under the summary: the summary stays where it was, and the rest of the
        // account opens below the disclosure, in `moreScroll`, pushing the command down.
        let more = NSButton(
            title: localized("More"), target: self, action: #selector(toggleMore)
        )
        more.isBordered = false
        more.imagePosition = .imageLeading
        more.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
        more.contentTintColor = .secondaryLabelColor
        more.setButtonType(.momentaryChange)
        more.isHidden = true
        more.setContentHuggingPriority(.required, for: .horizontal)
        more.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(more)
        moreButton = more

        // What *More* opens, directly under it. Hugs its text, and gives way before the summary
        // above it when the pane is squeezed (`windowSizeStayPut` - 25 against the summary's
        // - 20), scrolling with the same fade.
        let moreScroll = DetailScrollView()
        let moreField = Self.detailTextView(in: moreScroll)
        moreField.setAccessibilityLabel(localized("More about this finding"))
        self.moreField = moreField
        moreScroll.setContentCompressionResistancePriority(
            NSLayoutConstraint.Priority(NSLayoutConstraint.Priority.windowSizeStayPut.rawValue - 25),
            for: .vertical
        )
        moreScroll.setContentHuggingPriority(.defaultHigh, for: .vertical)
        moreScroll.isHidden = true
        container.addSubview(moreScroll)
        container.addSubview(moreScroll.overflowCue)
        self.moreScroll = moreScroll

        // Beside the description it explains, rather than in the button row: it is about the
        // row being read, and the row of buttons is about acting on it.
        let walkthrough = NSButton(
            image: NSImage(
                systemSymbolName: "info.circle",
                accessibilityDescription: localized("How to do this")
            ) ?? NSImage(),
            target: self, action: #selector(showWalkthrough(_:))
        )
        walkthrough.isBordered = false
        walkthrough.toolTip = localized("How to do this, step by step")
        walkthrough.setAccessibilityLabel(localized("How to do this"))
        walkthrough.isEnabled = false
        // Required, not the default 250: a scroll view has no intrinsic width, so the span it
        // shares with the button would otherwise have no owner, and the solver could stretch the
        // button across the pane with the (i) drawn in its middle. At its own width it leaves
        // the detail the rest.
        walkthrough.setContentHuggingPriority(.required, for: .horizontal)
        walkthrough.setContentCompressionResistancePriority(.required, for: .horizontal)
        walkthrough.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(walkthrough)
        walkthroughButton = walkthrough

        // Under the (i), for the same reason: it is about the row being read. Kept out of the
        // button row, whose four buttons are what the minimum width is measured against.
        let snooze = SnoozeControl()
        snooze.onChoice = { [weak self] target, choice in self?.runSnooze(target, choice) }
        snooze.setContentHuggingPriority(.required, for: .horizontal)
        snooze.setContentCompressionResistancePriority(.required, for: .horizontal)
        snooze.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(snooze)
        snoozeControl = snooze

        // Selectable so the command can be dragged out as well as copied by button.
        let command = wrappingLabel("", monospaced: true)
        // At spaces, not at any character: character wrapping split `greg` / `neagle-recipes`
        // across two lines, which reads as two arguments. A single argument longer than a line,
        // such as a long path, still breaks inside itself.
        command.lineBreakMode = .byWordWrapping
        command.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(command)
        commandField = command

        // Secondary and italic: the alternative is there, and it is usually not the remedy.
        // The italic is the field's own font, not an attributed string's, so the field editor a
        // selection brings up draws it in the same face.
        let removalLabel = wrappingLabel("", color: .secondaryLabelColor)
        removalLabel.font = NSFontManager.shared.convert(
            Typography.body, toHaveTrait: .italicFontMask
        )
        removalLabel.maximumNumberOfLines = 2
        removalLabel.lineBreakMode = .byWordWrapping
        removalLabel.cell?.truncatesLastVisibleLine = true
        removalLabel.isHidden = true
        removalLabel.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(removalLabel)
        self.removalLabel = removalLabel
        // A well, not a label: a receipt that lists hundreds of files makes a remove command of
        // hundreds of paths, which as wrapped text pushed the outcome line and the buttons out
        // of the pane. Text only - copying it whole is the open button's job.
        let removal = TextWell(
            maximumLines: 4, font: Typography.mono, color: .secondaryLabelColor
        )
        removal.setAccessibilityLabel(localized("Remove command"))
        removal.isHidden = true
        // Hugs its text, and is the first thing in the pane to give height back: it scrolls
        // down to one line before the table's floor, the outcome line or the buttons give way.
        // Below `windowSizeStayPut`, so it scrolls rather than growing a window at its minimum.
        removal.setContentHuggingPriority(.required, for: .vertical)
        let belowStayPut = NSLayoutConstraint.Priority.windowSizeStayPut.rawValue - 10
        removal.setContentCompressionResistancePriority(
            NSLayoutConstraint.Priority(belowStayPut), for: .vertical
        )
        removal.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(removal)
        removalWell = removal

        let note = wrappingLabel("", color: .secondaryLabelColor)
        note.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(note)
        noteField = note

        // Directly above the button that produced it, and always holding its line even when
        // empty: a field that collapsed while empty would shrink the detail pane the moment an
        // answer arrived, moving the text somebody was reading.
        let outcome = wrappingLabel("", color: .secondaryLabelColor)
        // Up to four lines, the last ending in an ellipsis (`wrappingLabel`), and the tooltip
        // has it whole. Required: the answer to the click is what the operator is reading for,
        // so the table and the remove command give way before it does.
        outcome.setContentCompressionResistancePriority(.required, for: .vertical)
        outcome.translatesAutoresizingMaskIntoConstraints = false
        outcome.setAccessibilityElement(false)
        container.addSubview(outcome)
        outcomeField = outcome

        let copy = NSButton(
            title: CopyCommandButton.plainTitle, target: self, action: #selector(copyCommand)
        )
        copy.isEnabled = false
        copy.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(copy)
        copyButton = copy

        // Only ever appears for a URL, never for a shell command. Opening a link is navigation,
        // not execution, and keeping the two apart is what preserves the rule this window is
        // built on: it runs nothing. Some findings have no runnable command at all — an App
        // Store app bundle's members never appear on the Updates page, so a link to that app's
        // own page is the entire remedy, and asking someone to paste a URL into a terminal to
        // reach it is absurd.
        let open = NSButton(
            title: localized("Open Link"), target: self, action: #selector(openCommandURL)
        )
        open.isHidden = true
        open.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(open)
        openButton = open

        // Beside the remove button on an unused app's row only: launching it is how a kept app
        // clears, so the remove command did not take that click away.
        let launch = NSButton(
            title: PathRowButton.openAppTitle, target: self, action: #selector(launchSelectedApp)
        )
        launch.isHidden = true
        launch.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(launch)
        launchButton = launch
        // Copies the daemon's line for the batch tool, which a person pastes into Terminal. It
        // runs nothing, like every button here: the batch tool is the one program that changes
        // the disk, and only the person starts it. In the open button's slot rather than a fifth
        // button: the row has no room at the minimum width, and a finding has no path to reveal.
        let batch = NSButton(
            title: BatchCommandButton.title, target: self, action: #selector(copyBatchCommand)
        )
        batch.isHidden = true
        batch.toolTip = BatchCommandButton.toolTip
        batch.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(batch)
        batchButton = batch

        // Re-check asks the daemon whether the highlighted finding is actually still there.
        // There is no companion "reload" button: the app's directory watcher already sees every
        // write the daemon makes, so a button asking somebody to fetch findings the app has
        // would be asking them to do its job.
        let recheck = NSButton(
            title: localized("Re-check This"), target: self, action: #selector(recheckSelected)
        )
        recheck.isEnabled = false
        recheck.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(recheck)
        recheckButton = recheck

        // Navigation to the Settings window's Repositories tab, for git-repos rows only. Pinned
        // to the trailing edge rather than chained after `open`, because `open` is hidden on
        // most rows and a hidden view still holds its place: chained, this would sit beyond an
        // invisible gap the width of "Reveal in Finder".
        let repositories = NSButton(
            title: localized("Repositories…"), target: self,
            action: #selector(openRepositoriesTab)
        )
        repositories.isHidden = true
        repositories.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(repositories)
        repositoriesButton = repositories

        let sidebar = buildSidebar()
        container.addSubview(sidebar)

        let inset: CGFloat = 16
        // The vertical chain has to be *determinate*, and these three are what make it so.
        // With only `>=` constraints between the header and the buttons, two heights were free
        // — the table's and the detail pane's — and the solver is entitled to satisfy that any
        // way it likes. It did: the window came up with the frames the views were built with,
        // and the first thing to invalidate layout (the Re-check button changing its own title
        // to "Checking…") re-solved it to both minimums, collapsing the table and jumping the
        // button row a quarter of the window upwards with dead space left underneath.
        //
        // So the row is pinned to the bottom, the detail pane takes a proportional share, and
        // the table absorbs whatever is left. The priorities are the order things give way in
        // when the window is squeezed: the detail share first, then the detail's text height
        // (`DetailScrollView`, which grows the pane past its share when *More* opens), then the
        // remove command's well, then the table's floor, never the button row.
        // The floor is the outline's, search field included: the field is the outline's top
        // edge, so it takes its height from the rows' share rather than from the detail pane's,
        // and a window at its minimum fits as it did without it.
        let outlineArea = NSLayoutGuide()
        container.addLayoutGuide(outlineArea)
        NSLayoutConstraint.activate([
            outlineArea.topAnchor.constraint(equalTo: search.topAnchor),
            outlineArea.bottomAnchor.constraint(equalTo: scroll.bottomAnchor),
            outlineArea.leadingAnchor.constraint(equalTo: scroll.leadingAnchor),
            outlineArea.trailingAnchor.constraint(equalTo: scroll.trailingAnchor),
        ])
        let tableFloor = outlineArea.heightAnchor.constraint(
            greaterThanOrEqualTo: container.heightAnchor, multiplier: 0.38
        )
        tableFloor.priority = .defaultHigh
        let detailShare = detailScroll.heightAnchor.constraint(
            equalTo: container.heightAnchor, multiplier: 0.22
        )
        detailShare.priority = .defaultLow
        // Required, so an empty label's one-line intrinsic height and the well's floor give way.
        let removalCollapsed = [
            removalLabel.heightAnchor.constraint(equalToConstant: 0),
            removal.heightAnchor.constraint(equalToConstant: 0),
        ]
        self.removalCollapsed = removalCollapsed
        let removalGaps = [
            removalLabel.topAnchor.constraint(equalTo: command.bottomAnchor),
            removal.topAnchor.constraint(equalTo: removalLabel.bottomAnchor),
        ]
        self.removalGaps = removalGaps
        // One line of the command at least, below required so a collapsed well is zero.
        let removalFloor = removal.heightAnchor.constraint(
            greaterThanOrEqualToConstant: removal.height(showingLines: 1)
        )
        removalFloor.priority = NSLayoutConstraint.Priority(999)
        NSLayoutConstraint.activate(removalCollapsed + removalGaps)
        // Zero height while there is nothing more, so a row without it keeps its pane.
        let moreCollapsed = more.heightAnchor.constraint(equalToConstant: 0)
        moreCollapsed.isActive = true
        self.moreCollapsed = moreCollapsed
        // Required zero while closed; open, one line at least, below required, as the remove
        // command's well holds one.
        let moreTextCollapsed = moreScroll.heightAnchor.constraint(equalToConstant: 0)
        moreTextCollapsed.isActive = true
        self.moreTextCollapsed = moreTextCollapsed
        let moreTextFloor = moreScroll.heightAnchor.constraint(
            greaterThanOrEqualToConstant: ceil(Typography.body.boundingRectForFont.height)
        )
        moreTextFloor.priority = NSLayoutConstraint.Priority(999)
        let moreGap = moreScroll.topAnchor.constraint(equalTo: more.bottomAnchor, constant: 0)
        self.moreGap = moreGap
        NSLayoutConstraint.activate([
            // Slim, fixed width, full height: it is navigation, not content, so it must not
            // compete for the room the findings need.
            sidebar.topAnchor.constraint(equalTo: container.topAnchor, constant: inset),
            sidebar.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: inset),
            // Equality now that it scrolls: the column fills the window's height and scrolls
            // inside it, rather than holding the window open to its own.
            sidebar.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -inset),
            sidebar.widthAnchor.constraint(equalToConstant: ResolutionWindowMetrics.sidebarWidth),

            header.topAnchor.constraint(equalTo: container.topAnchor, constant: inset),
            header.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            header.trailingAnchor.constraint(equalTo: sideQuests.leadingAnchor, constant: -10),
            sideQuests.firstBaselineAnchor.constraint(equalTo: header.firstBaselineAnchor),
            sideQuests.trailingAnchor.constraint(
                equalTo: container.trailingAnchor, constant: -inset
            ),

            search.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 8),
            search.topAnchor.constraint(
                greaterThanOrEqualTo: sideQuests.bottomAnchor, constant: 8
            ),
            search.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            search.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -inset),
            scroll.topAnchor.constraint(equalTo: search.bottomAnchor, constant: 4),
            scroll.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            scroll.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -inset),
            tableFloor,

            detailScroll.topAnchor.constraint(equalTo: scroll.bottomAnchor, constant: 12),
            detailScroll.leadingAnchor.constraint(
                equalTo: sidebar.trailingAnchor, constant: 14
            ),
            detailScroll.trailingAnchor.constraint(
                equalTo: walkthrough.leadingAnchor, constant: -8
            ),
            walkthrough.topAnchor.constraint(equalTo: detailScroll.topAnchor),
            walkthrough.trailingAnchor.constraint(
                equalTo: container.trailingAnchor, constant: -inset
            ),
            snooze.topAnchor.constraint(equalTo: walkthrough.bottomAnchor, constant: 8),
            snooze.centerXAnchor.constraint(equalTo: walkthrough.centerXAnchor),
            snooze.leadingAnchor.constraint(
                greaterThanOrEqualTo: detailScroll.trailingAnchor, constant: 4
            ),
            // A floor as well as a share: three lines of prose is the least worth scrolling.
            detailScroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 54),
            detailShare,
            detailScroll.overflowCue.leadingAnchor.constraint(
                equalTo: detailScroll.leadingAnchor
            ),
            detailScroll.overflowCue.trailingAnchor.constraint(
                equalTo: detailScroll.trailingAnchor
            ),
            detailScroll.overflowCue.bottomAnchor.constraint(equalTo: detailScroll.bottomAnchor),
            detailScroll.overflowCue.heightAnchor.constraint(
                equalToConstant: OverflowFade.height
            ),

            more.topAnchor.constraint(equalTo: detailScroll.bottomAnchor, constant: 4),
            more.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 12),
            moreGap,
            moreTextFloor,
            moreScroll.leadingAnchor.constraint(equalTo: detailScroll.leadingAnchor),
            moreScroll.trailingAnchor.constraint(equalTo: detailScroll.trailingAnchor),
            moreScroll.overflowCue.leadingAnchor.constraint(equalTo: moreScroll.leadingAnchor),
            moreScroll.overflowCue.trailingAnchor.constraint(equalTo: moreScroll.trailingAnchor),
            moreScroll.overflowCue.bottomAnchor.constraint(equalTo: moreScroll.bottomAnchor),
            moreScroll.overflowCue.heightAnchor.constraint(equalToConstant: OverflowFade.height),
            command.topAnchor.constraint(equalTo: moreScroll.bottomAnchor, constant: 6),
            command.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            command.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -inset),

            removalLabel.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            removalLabel.trailingAnchor.constraint(
                equalTo: container.trailingAnchor, constant: -inset
            ),
            removalFloor,
            removal.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            removal.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -inset),

            note.topAnchor.constraint(equalTo: removal.bottomAnchor, constant: 6),
            note.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            note.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -inset),

            outcome.topAnchor.constraint(equalTo: note.bottomAnchor, constant: 6),
            outcome.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            outcome.trailingAnchor.constraint(
                equalTo: container.trailingAnchor, constant: -inset
            ),

            copy.topAnchor.constraint(equalTo: outcome.bottomAnchor, constant: 12),
            copy.leadingAnchor.constraint(equalTo: sidebar.trailingAnchor, constant: 14),
            // Equality, not `<=`: the buttons live at the bottom of the window and stay there
            // through a reload, a longer command wrapping to four lines, and a title change.
            copy.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -inset),
            recheck.centerYAnchor.constraint(equalTo: copy.centerYAnchor),
            recheck.leadingAnchor.constraint(equalTo: copy.trailingAnchor, constant: 10),
            open.centerYAnchor.constraint(equalTo: copy.centerYAnchor),
            // Chained, never pinned to a shared anchor: two buttons on one anchor draw on top
            // of each other, which was survivable at the old width and unreachable once the
            // sidebar took 162pt off the row.
            open.leadingAnchor.constraint(equalTo: recheck.trailingAnchor, constant: 10),
            // The row must stay inside the window. Without this the last button can sit past the
            // trailing edge with nothing pushing back, which is how it became unclickable. The
            // Repositories button is the trailing edge now, so `open` stops short of it - hidden
            // or not, which is the four-button budget `ResolutionWindowGeometryTests` checks.
            launch.centerYAnchor.constraint(equalTo: copy.centerYAnchor),
            launch.leadingAnchor.constraint(equalTo: open.trailingAnchor, constant: 10),
            launch.trailingAnchor.constraint(
                lessThanOrEqualTo: repositories.leadingAnchor, constant: -10
            ),
            batch.centerYAnchor.constraint(equalTo: copy.centerYAnchor),
            batch.leadingAnchor.constraint(equalTo: recheck.trailingAnchor, constant: 10),
            batch.trailingAnchor.constraint(
                lessThanOrEqualTo: repositories.leadingAnchor, constant: -10
            ),
            repositories.centerYAnchor.constraint(equalTo: copy.centerYAnchor),
            repositories.trailingAnchor.constraint(
                equalTo: container.trailingAnchor, constant: -inset
            ),
        ])
        return container
    }

    /// The header line. Counts every light whatever the switches show, then names the lights
    /// shown while a switch is off, so a filter never hides that another light is failing.
    /// Internal for the tests.
    var headerText: String {
        let filter = Self.filterNote(hidden: display.hiddenLights, lightsOff: lightsOff)
        return workHeader + snoozeHeader + (filter.isEmpty ? "" : " " + filter)
    }

    /// What the header adds about snoozes: how many findings are set aside, or that none could
    /// be, because a snooze file that will not read snoozes nothing.
    private var snoozeHeader: String {
        if !snoozeError.isEmpty {
            return " Snoozes could not be read, so nothing is snoozed: \(snoozeError)"
        }
        let snoozed = resolutions.filter(\.snoozed).count
        return snoozed == 0 ? "" : " \(snoozed) snoozed, listed under Snoozed."
    }

    private var workHeader: String {
        if reportUnreadable {
            return "resolutions.json could not be read, so nothing is listed: the rows it listed "
                + "are not shown as current. This window reads it again when the daemon next "
                + "writes it."
        }
        if resolutions.isEmpty {
            return "Nothing to close, or no check has run yet. Choose "
                + "\(AppDelegate.runAllChecksMenuLabel) from the Downtimer menubar icon."
        }
        var scanned = "Scanned \(AppDelegate.relativeAge(from: generatedUTC))."
        // The count leaves out what Expert hides, as the sidebar and the menu do, so this says
        // they are there: unknown is not zero, and neither is out of view.
        let hidden = expertHidden()
        if hidden > 0 {
            scanned += " " + localized("""
                \(hidden) findings needing expert knowledge are hidden; hold Option for the \
                Expert switch.
                """)
        }
        // Optional work is the Side Quests window's, and *Show All* brings it back here: the
        // header says it is out of view, so an outline of blocking rows never reads as all.
        let optional = optionalHidden()
        if optional > 0 {
            scanned += " " + localized("""
                \(optional) optional findings are in Side Quests, and Show All lists them here.
                """)
        }
        // Categories with work Expert leaves in view, as the menu title and the sidebar count them.
        let work = ResolutionReport.workCategories(
            in: ExpertKnowledge.shown(resolutions, expert: display.expert, ranking: ranking)
        ).count
        guard work > 0 else {
            // With only expert work, nothing listed is waiting either; the sentence above says
            // where the work is.
            return (hidden > 0
                ? "Nothing to close now among what is shown. "
                : "Nothing to close now: what is listed is waiting, with nothing to do yet. ")
                + scanned
        }
        return localized("\(work) categories with something to close.")
            + " " + scanned
    }

    /// The category column: `SidebarView` in a hosting view, scrolled by AppKit.
    private func buildSidebar() -> NSView {
        let host = NSHostingView(rootView: SidebarView(model: sidebar))
        // The document view's height has to be the column's ideal height, about 1,000pt, or the
        // last categories are past anything a scroll reaches: with no sizing option it is 0, and with
        // `.minSize` it is SwiftUI's minimum, which falls 64pt short.
        host.sizingOptions = [.intrinsicContentSize]
        host.translatesAutoresizingMaskIntoConstraints = false
        // Scrolled, because that height is taller than a laptop's built-in display.
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        // Overlay, whatever the system setting: a legacy scroller takes 15pt from a column whose
        // rows are exactly its width, and would clip every category's trailing edge with a mouse
        // attached.
        scroll.scrollerStyle = .overlay
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = host
        NSLayoutConstraint.activate([
            host.leadingAnchor.constraint(equalTo: scroll.contentView.leadingAnchor),
            host.topAnchor.constraint(equalTo: scroll.contentView.topAnchor),
            host.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
        ])
        return scroll
    }

    /// Redraws the column with the palette and emoji settings as they are now, for Settings →
    /// All Settings, whose look fields take effect at once. Nothing is reread from disk.
    func restyle() {
        guard window != nil else { return }
        populateSidebar()
    }

    /// Hands the report to the column. Called from `adopt`, so only a report that was read
    /// again - a rebuild - moves a verdict.
    private func populateSidebar(arrives: Bool = true) {
        let settings = config()
        sidebar.show(
            // What Expert leaves in view: a category drawn as *1 optional* over a row nobody
            // can see sent the click to its *Checked* group under an orange border.
            resolutions: ExpertKnowledge.shown(
                resolutions, expert: display.expert, ranking: ranking
            ),
            verifications: verifications, checked: checkedCategories,
            notCompared: notCompared,
            palette: StatusIndicatorImage.effectivePalette(settings.indicatorPalette),
            showsEmoji: settings.sidebarEmoji, lightsOff: lightsOff, checksOff: checksOff,
            snoozes: snoozes, arrives: arrives
        )
    }

    /// A sidebar click: explain the category, then reveal where it lands in the outline.
    /// Internal rather than private for the tests, which click the same category twice.
    func jump(to category: SidebarCategory, _ verdict: SidebarVerdict) {
        // Always explain, whether or not there is somewhere to go. The explanation is what the
        // click is for when the category is empty, and useful context when it is not.
        describeCategory(category, verdict)
        guard let table = tableView, let target = SidebarModel.target(for: category, in: tree),
              let key = OutlineRowKey(target)
        else {
            return
        }
        // By key and through `reveal`, which opens whatever collapsed row contains the target: a
        // light the operator collapsed, or the confirmed section. Matching the drawn rows by
        // title found nothing under a collapsed parent, and an item name can repeat elsewhere.
        let selectedBefore = table.selectedRow
        guard reveal(key, in: table) else { return }
        // A confirmed group is opened too, so its items are what the click shows.
        table.expandItem(table.item(atRow: table.selectedRow))
        // Selecting the row already selected posts no selection change, so the pane would keep
        // the category's description - "selected below" - with the row's buttons hidden.
        if table.selectedRow == selectedBefore {
            recheckPane.select(currentKey())
            snoozeMessage = nil
            renderPane()
        }
    }

    /// Opens every light and selects the first real row, so the window never comes up as a
    /// wall of collapsed headers with nothing to read.
    private func selectFirstRow() {
        guard let table = tableView, !tree.isEmpty else { return }
        expandWorkSections(table)
        for row in 0..<table.numberOfRows where table.delegate?.outlineView?(
            table, shouldSelectItem: table.item(atRow: row) as Any
        ) ?? false {
            table.selectRowIndexes(IndexSet(integer: row), byExtendingSelection: false)
            return
        }
    }

    /// Expand the work, leave the confirmed section closed. Expanding everything would bury
    /// four findings under a hundred rows of things that are already fine.
    private func expandWorkSections(_ table: NSOutlineView) {
        var row = 0
        while row < table.numberOfRows {
            let entry = table.item(atRow: row)
            // A heading drawn only for a match beneath it opens, *Checked* included, so the
            // search's matches are on screen rather than behind a closed line.
            let leadsToMatch = (entry as? Box)?.row?.matchedItself == false
            if table.isExpandable(entry), leadsToMatch || node(entry)?.staysCollapsed != true {
                table.expandItem(entry)
            }
            row += 1
        }
    }

    // MARK: - Table data

    // MARK: - Outline data

    /// Top level plus any struck-through rows, which sit at the end rather than at their old
    /// index: re-inserting them mid-list would shift everything below them a second time,
    /// which is the shuffling this exists to avoid.
    private var rootRows: [OutlineNode] { tree + resolvedRows.map(\.node) }

    /// The top level as drawn: every root row with an empty search field, else what
    /// `OutlineFilter` kept, else the one line saying nothing matched.
    private var drawnRoot: [Box] {
        guard OutlineFilter.isActive(searchText) else { return rootRows.map { Box($0) } }
        let filtered = filteredCache ?? OutlineFilter.apply(searchText, to: rootRows) ?? []
        filteredCache = filtered
        guard !filtered.isEmpty else {
            return [Box(message: OutlineFilter.nothingMatches(searchText))]
        }
        return filtered.map { Box($0.node, row: $0) }
    }

    /// What is drawn under `item`: the search's children where it filtered, else the row's own.
    private func drawnChildren(of item: Any?) -> [Box] {
        guard let box = item as? Box else { return drawnRoot }
        if let row = box.row { return row.children.map { Box($0.node, row: $0) } }
        return box.node?.children.map { Box($0) } ?? []
    }

    func outlineView(_ outlineView: NSOutlineView, numberOfChildrenOfItem item: Any?) -> Int {
        drawnChildren(of: item).count
    }

    func outlineView(_ outlineView: NSOutlineView, child index: Int, ofItem item: Any?) -> Any {
        drawnChildren(of: item)[index]
    }

    func outlineView(_ outlineView: NSOutlineView, isItemExpandable item: Any) -> Bool {
        guard let box = item as? Box else { return false }
        if let row = box.row { return !row.children.isEmpty }
        return box.node?.isExpandable ?? false
    }

    func outlineView(
        _ outlineView: NSOutlineView, viewFor tableColumn: NSTableColumn?, item: Any
    ) -> NSView? {
        guard let columnID = tableColumn?.identifier.rawValue else { return nil }
        if let message = (item as? Box)?.message {
            // The search's "Nothing matches" line, in the title column, run across the row.
            return columnID == "title" ? label(message, color: .secondaryLabelColor) : nil
        }
        guard let entry = node(item) else { return nil }
        if case .resolved = entry {
            // Struck through and dimmed: the row is history, kept only so the thing somebody
            // just fixed does not vanish from under them without acknowledgment.
            let shown = columnID == "title" ? entry.title : (columnID == "path" ? entry.path : "")
            if shown.isEmpty { return nil }
            let field = label(shown, monospaced: columnID == "path", color: .tertiaryLabelColor)
            field.attributedStringValue = NSAttributedString(
                string: shown,
                attributes: [
                    .strikethroughStyle: NSUnderlineStyle.single.rawValue,
                    .foregroundColor: NSColor.tertiaryLabelColor,
                    .font: field.font as Any,
                ]
            )
            return field
        }
        switch columnID {
        case "title":
            // A light row cannot be selected, so the git light has its Repositories button
            // in the row itself rather than in the pane below.
            if case .light = entry, RepositoriesLink.link(for: entry) == .list {
                return titleWithRepositoriesButton(entry.title)
            }
            // Optional work is dimmed as well as marked, so the eye can skip it at a glance
            // without having to read either the glyph or the qualifier.
            // Snoozed rows too: nothing is asked of anyone about them until the snooze ends.
            // What was not compared is dimmed the same way: not work at all. Secondary rather
            // than tertiary, which draws no ink against a selected row's highlight.
            let optional = entry.blocksLight == false || entry.isSnoozed || entry.isNotCompared
            // A heading the search thinned says how many of its rows matched, so the rows it
            // no longer draws are never read as gone.
            let note = (item as? Box)?.row?.matchNote.map { " — " + $0 } ?? ""
            return label(entry.title + note, color: optional ? .secondaryLabelColor : .labelColor)
        case "path":
            // No view where the row has nothing to say, rather than an empty label: the absence
            // is what lets `SpanningRowView` run the title through the space instead.
            if entry.path.isEmpty { return nil }
            return label(entry.path, monospaced: true, color: .secondaryLabelColor)
        default:
            if entry.command.isEmpty { return nil }
            return label(
                CommandCredential.displayed(entry.command), monospaced: true, color: .labelColor
            )
        }
    }

    /// The git light's title with a small *Repositories…* button after it. The title still
    /// truncates first, so a narrow column loses words rather than the button.
    private func titleWithRepositoriesButton(_ title: String) -> NSView {
        let button = NSButton(
            title: localized("Repositories…"), target: self,
            action: #selector(openRepositoriesList)
        )
        button.bezelStyle = .inline
        button.controlSize = .small
        button.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
        button.toolTip = localized("Open Settings on the Repositories tab")
        button.setAccessibilityLabel(localized("Open the Repositories tab in Settings"))
        button.setContentCompressionResistancePriority(.required, for: .horizontal)
        button.setContentHuggingPriority(.required, for: .horizontal)
        let row = NSStackView(views: [label(title), button])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 8
        // A cell view is framed by the table, like the plain labels the other rows return.
        row.translatesAutoresizingMaskIntoConstraints = true
        return row
    }

    /// Every row gets the spanning row view, since which rows benefit is decided by which cells
    /// exist rather than by anything the row has to be told. Reused through `makeView` like a
    /// cell view, and marked dirty because a recycled row may have been a wider one a moment ago.
    func outlineView(_ outlineView: NSOutlineView, rowViewForItem item: Any) -> NSTableRowView? {
        let identifier = NSUserInterfaceItemIdentifier("resolutionRow")
        let existing = outlineView.makeView(withIdentifier: identifier, owner: self)
        let row = existing as? SpanningRowView ?? SpanningRowView()
        row.identifier = identifier
        row.needsLayout = true
        return row
    }

    /// A row whose title cell grows into whatever columns the row left empty — the whole width
    /// for a light, as far as the command for a finding with a caution and
    /// no one-liner, and not at all for an item that fills all three.
    ///
    /// `NSOutlineView`'s own full-width row is `isGroupItem`, which is not usable here: it takes
    /// the group background and stops being selectable, and a finding row has to stay selectable
    /// because selecting it is what fills the detail pane. So the column layout stands and the
    /// title is stretched afterwards — `super.layout()` has already placed it at the right
    /// indentation, past the disclosure triangle, which is exactly where the text should start.
    private final class SpanningRowView: NSTableRowView {
        /// Breathing room before whatever the title stops short of.
        private static let gap: CGFloat = 8

        override func layout() {
            super.layout()
            guard let title = view(atColumn: 0) as? NSView else { return }
            // The disclosure triangle sits to the *left* of the title, so only subviews further
            // right are cells the title must stop short of. Nothing to the right means the row
            // is a header in all but name and the title takes what is left.
            let toTheRight = subviews.filter { $0 !== title && $0.frame.minX > title.frame.minX }
            let stopAt = toTheRight.map(\.frame.minX).min() ?? bounds.maxX
            let available = stopAt - title.frame.minX - Self.gap
            // Never narrower than the cell AppKit gave the column, which is the floor. Measured
            // against that floor rather than the title's current width, because a row laid out
            // while the table was wider must give the width back when it narrows: kept, the
            // title ran past its row once the window's minimum grew to 1000pt.
            var floor = title.frame.width
            if let table = superview as? NSTableView {
                let index = table.row(for: self)
                if index >= 0 { floor = table.frameOfCell(atColumn: 0, row: index).width }
            }
            let width = max(floor, available)
            guard width != title.frame.width else { return }
            title.setFrameSize(NSSize(width: width, height: title.frame.height))
        }
    }

    /// Lights and findings are structure, not data; only leaf rows are worth selecting.
    func outlineView(_ outlineView: NSOutlineView, shouldSelectItem item: Any) -> Bool {
        guard let entry = node(item) else { return false }
        if case .light = entry { return false }
        // A repo or app heading is structure, as a light is: its rows are what to act on.
        if case .thing = entry { return false }
        // A resolved row has nothing left to act on, so selecting it could only offer buttons
        // that would then have to explain themselves. Not selectable is the honest state.
        if case .resolved = entry { return false }
        return true
    }

    /// Puts a category's meaning and its verdict's reasoning into the detail pane.
    ///
    /// Selecting a row in the outline overwrites this, which is the right precedence: a concrete
    /// finding says more than a description of the category it belongs to.
    private func describeCategory(_ category: SidebarCategory, _ verdict: SidebarVerdict) {
        // A sidebar click is the operator moving on, as much as selecting a row is.
        recheckPane.dismiss()
        renderOutcomeLine()
        paneContent = nil
        detailText = category.explanation
        showMore(nil)
        noteField?.stringValue = verdict.reasonNoActionIsNeeded
        // The verdict line counts what was not compared, so the click says where those are.
        if let rollup = notCompared.first(where: { $0.category == category.rawValue }) {
            noteField?.stringValue += " " + (display.hidesAnything
                ? localized("""
                    \(rollup.count) not compared are listed under a dimmed heading after this \
                    category's findings; Show All brings it back.
                    """)
                : localized("""
                    \(rollup.count) not compared are listed under the dimmed heading after this \
                    category's findings.
                    """))
        }
        // A *Requirements* finding sits under the heading of the light the daemon filed it
        // under, so a switch can take it out of the outline while its category stays drawn.
        let underHidden = Set(resolutions.filter {
            $0.category == category.rawValue && display.hiddenLights.contains($0.light)
        }.map(\.light))
        for light in StatusStore.lightOrder where underHidden.contains(light) {
            let name = LightLabels.title(for: light)
            noteField?.stringValue += " Findings here are listed under the \(name) heading, "
                + "which the \(name) switch hides; turn it on to see them."
        }
        // The category leaves out what Expert hides, so the click says it is there and how to
        // see it.
        let hidden = expertHidden(in: category.rawValue)
        if hidden > 0 {
            noteField?.stringValue += " " + localized("""
                \(hidden) findings here need expert knowledge and are hidden while Expert is \
                off; hold Option for the switch.
                """)
        }
        // Dependencies is the one category whose full answer is a different window: tools
        // with a version floor, a signature pin and an editable path each, which is the Settings
        // table. Every other category either selects a row or has nothing to show. Git repos is
        // the other category with a Settings destination: the whole list, since a category click
        // names no repo. Selecting its target row below re-decides this per row.
        clearPaneActions(
            opensSettings: category == .dependencies,
            repositories: category == .gitRepos ? .list : nil
        )
    }

    /// The pane's command and buttons as a description leaves them: nothing to copy, re-check,
    /// open or launch, except Settings or Repositories where the description has one.
    private func clearPaneActions(opensSettings: Bool, repositories: RepositoriesLink?) {
        commandField?.stringValue = ""
        showRemovalHint(nil)
        copyButton?.isEnabled = false
        copyButton?.title = CopyCommandButton.plainTitle
        walkthroughButton?.isEnabled = false
        recheckButton?.isHidden = true
        self.opensSettings = opensSettings
        openableURL = nil
        revealTarget = nil
        revealKind = .location
        launchTarget = nil
        launchButton?.isHidden = true
        openButton?.isHidden = !opensSettings
        openButton?.title = localized("Open Settings…")
        batchButton?.isHidden = true
        openButton?.toolTip = nil
        showRepositoriesAffordance(repositories)
    }

    /// The *Snoozed* group's click (T47): the pane says, in local time, when each snooze ends and
    /// what happens then, and the outline scrolls to its *Snoozed* heading without selecting a
    /// row, which would replace the account with one finding's.
    func describeSnoozed() {
        recheckPane.dismiss()
        renderOutcomeLine()
        paneContent = nil
        detailText = Self.snoozedAccount(sidebar.snoozed, resolutions: resolutions)
        showMore(nil)
        noteField?.stringValue = """
            A snooze is your decision, not a measurement: what it covers fails nothing and is \
            counted as work nowhere until it ends. Cancel one from Snooze on its row under \
            Snoozed.
            """
        clearPaneActions(opensSettings: false, repositories: nil)
        guard let table = tableView else { return }
        for row in 0..<table.numberOfRows {
            guard case .light(let key, _, _, _)? = node(table.item(atRow: row)),
                  key == OutlineNode.snoozedKey
            else { continue }
            table.expandItem(table.item(atRow: row))
            ResolutionWindow.scrollCategoryToTop(of: row, in: table)
            return
        }
    }

    /// The pane's account of every snooze in `group`: when it ends, on this Mac's clock, and
    /// what happens then. "Software Update: ends Sat, Nov 21, 9:00 AM; then it fails the Apple
    /// light again."
    nonisolated static func snoozedAccount(
        _ group: SnoozedGroup?, resolutions: [Resolution], now: Date = Date()
    ) -> String {
        guard let group else { return "Nothing is snoozed." }
        let lines = group.entries.map { entry -> String in
            let record = entry.record
            let finding = resolutions.first {
                $0.category == record.category && $0.title == record.title
            }
            let then = finding?.blocksLight == true
                ? "then it fails the \(LightLabels.title(for: record.light)) light again"
                : "then it is listed as work again"
            guard let until = entry.until else {
                return "\(entry.subject): ends when anything about it changes; \(then)."
            }
            return "\(entry.subject): ends \(SnoozeWording.end(until, now: now)); \(then)."
        }
        return lines.joined(separator: "\n")
    }

    /// Shows the Repositories button when `link` names somewhere to go, and hides it otherwise.
    private func showSecondaryAction(_ action: SecondaryAction?) {
        secondaryAction = action
        guard let action else { return }
        repositoriesButton?.isHidden = false
        repositoriesButton?.title = action.title
        repositoriesButton?.toolTip = action.toolTip
    }

    private func showRepositoriesAffordance(_ link: RepositoriesLink?) {
        repositoriesLink = link
        secondaryAction = nil
        repositoriesButton?.title = localized("Repositories…")
        repositoriesButton?.isHidden = link == nil
        switch link {
        case .repo:
            repositoriesButton?.toolTip = localized("""
                Open Settings on the Repositories tab with this repo selected: whether to ask \
                its upstream, and what is local to it.
                """)
        case .list:
            repositoriesButton?.toolTip = localized("""
                Open Settings on the Repositories tab: every repo the git check walked, and \
                whether to ask each one's upstream.
                """)
        case .none:
            repositoriesButton?.toolTip = nil
        }
    }

    private func node(_ item: Any?) -> OutlineNode? { (item as? Box)?.node }

    /// NSOutlineView identifies rows by object identity, so the enum needs a reference wrapper.
    /// `row` is set while the search filters, and says which children are drawn; `message` is
    /// the "Nothing matches" line, which is no row of the report and has no node.
    private final class Box: NSObject {
        let node: OutlineNode?
        let row: FilteredRow?
        let message: String?
        init(_ node: OutlineNode, row: FilteredRow? = nil) {
            self.node = node
            self.row = row
            self.message = nil
        }
        init(message: String) {
            self.node = nil
            self.row = nil
            self.message = message
        }
    }

    func outlineViewSelectionDidChange(_ notification: Notification) {
        // A reload selects rows on its way to restoring one and renders once it has; reacting
        // to each step would clear the outcome line that reload exists to keep.
        guard !restoringSelection else { return }
        recheckPane.select(currentKey())
        snoozeMessage = nil
        renderPane()
    }

    /// Fills the detail pane, the buttons and the outcome line from the current selection.
    ///
    /// Called after every reload as well as on every selection change. A reload that ends on
    /// the row already selected need not post a selection change, and the button "Checking…"
    /// disabled must come back whether one arrives or not.
    private func renderPane() {
        defer { renderOutcomeLine() }
        guard let entry = selectedNode() else {
            paneContent = nil
            detailText = ""
            showMore(nil)
            commandField?.stringValue = ""
            showRemovalHint(nil)
            noteField?.stringValue = ""
            copyButton?.isEnabled = false
            copyButton?.title = CopyCommandButton.plainTitle
            walkthroughButton?.isEnabled = false
            snoozeControl?.snoozeTarget = nil
            showOpenAffordance(for: "")
            batchButton?.isHidden = true
            showRepositoriesAffordance(nil)
            recheckButton?.isEnabled = false
            recheckButton?.toolTip = recheckUnavailableReason()
            return
        }
        // The same model the Side Quests panel draws, so a finding reads alike in both.
        let content = PaneContent.of(entry, outlineShowsParent: true)
        paneContent = content
        detailText = content.summary
        showMore(content)
        commandField?.stringValue = content.commandLine
        showRemovalHint(content.secondStep)
        noteField?.stringValue = content.note
        copyButton?.isEnabled = !content.command.isEmpty
        copyButton?.title = content.copyTitle
        snoozeControl?.snoozeTarget = runningSnooze == nil ? SnoozeTarget.of(entry) : nil
        let walkthrough = content.walkthroughText(in: walkthroughDocument)
        walkthroughButton?.isEnabled = walkthrough != nil
        // A disabled (i) has to say why, or it reads as broken. An empty key is a report written
        // before rows had walkthroughs - the build installed on 2026-11-04 met a report from
        // the minute before it - and the next check of any light rewrites it.
        walkthroughButton?.toolTip = walkthrough != nil
            ? "How to do this, step by step"
            : entry.isNotCompared
                ? "Nothing here was compared, so there are no steps; the pane says what each "
                    + "reason means and its one remedy."
                : Walkthrough.unavailableReason(
                    key: entry.walkthroughKey, documentLoaded: walkthroughDocument != nil
                )
        showOpenAffordance(for: entry.command)
        batchButton?.isHidden = BatchCommandButton.command(for: entry).isEmpty
            || openButton?.isHidden == false
        showRepositoriesAffordance(RepositoriesLink.link(for: entry))
        if repositoriesLink == nil { showSecondaryAction(SecondaryAction.of(entry)) }
        if let check = entry.removeCheck, let hint = content.secondStep, entry.removal != nil {
            removalLabel?.setAccessibilityLabel(
                RemoveCheckWords.accessibleLabel(hint.label, check: check)
            )
        } else {
            removalLabel?.setAccessibilityLabel(nil)
        }
        // Unhidden here because describeCategory hides it: a sidebar click answers "what does
        // this mean" with no row selected, and the button must come back when one is.
        recheckButton?.isHidden = false
        // Enabled only when a re-check would actually do something. Left enabled on a row that
        // names no category, the click lands in a guard and the button answers with silence,
        // which reads as the feature being broken rather than as not applying here.
        let category = selectedCategory()
        recheckButton?.isEnabled = runningRecheck == nil && category != nil
        recheckButton?.toolTip = category == nil ? recheckUnavailableReason() : nil
    }

    /// Shows *More* for `content` when it has more to say, titled for whether it is open, with
    /// the rest of the account under it while open; or hides both and gives their height back.
    private func showMore(_ content: PaneContent?) {
        let has = !(content?.more.isEmpty ?? true)
        moreButton?.isHidden = !has
        moreCollapsed?.isActive = !has
        let open = has && moreExpanded
        moreText = open ? content?.more ?? "" : ""
        moreScroll?.isHidden = !open
        moreTextCollapsed?.isActive = !open
        moreGap?.constant = open ? 2 : 0
        moreButton?.title = moreExpanded ? localized("Less") : localized("More")
        moreButton?.image = NSImage(
            systemSymbolName: moreExpanded ? "chevron.down" : "chevron.right",
            accessibilityDescription: nil
        )
        moreButton?.setAccessibilityLabel(
            moreExpanded ? localized("Show less of this finding") : localized("Show more of this finding")
        )
    }

    /// *More* or *Less*: the rest of the detail opens or closes under the disclosure.
    @objc func toggleMore() {
        moreExpanded.toggle()
        showMore(paneContent)
    }

    /// The text the pane's detail shows now, the summary and what *More* opened, for the tests.
    var paneDetailText: String {
        moreText.isEmpty ? detailText : detailText + "\n\n" + moreText
    }

    /// The detail's visible height from the summary's top to the bottom of what *More* opened,
    /// and whether either part's overflow fade is drawn, for the tests.
    var paneDetailHeight: CGFloat {
        guard let detail = detailScroll, let more = moreScroll else { return 0 }
        return max(detail.frame.maxY, more.frame.maxY) - min(detail.frame.minY, more.frame.minY)
    }
    var paneDetailShowsOverflowCue: Bool {
        [detailScroll, moreScroll].contains { !($0?.overflowCue.isHiddenOrHasHiddenAncestor ?? true) }
    }

    /// The *More* disclosure's frame and the frame of what it opened, in the pane's coordinates,
    /// and whether those are flipped, for the layout tests.
    var paneMoreFrames: (disclosure: NSRect, opened: NSRect, command: NSRect, flipped: Bool)? {
        guard let more = moreButton, let text = moreScroll, let command = commandField,
            let pane = more.superview
        else { return nil }
        return (more.frame, text.frame, command.frame, pane.isFlipped)
    }

    /// A non-editable, selectable text view filling `scroll`, in the pane's body face, whose
    /// height the scroll view measures (`DetailScrollView`). The summary and what *More* opens
    /// are each one.
    private static func detailTextView(in scroll: DetailScrollView) -> NSTextView {
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.translatesAutoresizingMaskIntoConstraints = false
        let text = NSTextView(frame: NSRect(origin: .zero, size: scroll.contentSize))
        text.isEditable = false
        text.isSelectable = true
        text.isRichText = false
        text.drawsBackground = false
        text.font = Typography.body
        text.textColor = .labelColor
        text.textContainerInset = .zero
        text.isVerticallyResizable = true
        text.isHorizontallyResizable = false
        text.autoresizingMask = [.width]
        text.minSize = .zero
        text.maxSize = NSSize(
            width: CGFloat.greatestFiniteMagnitude, height: .greatestFiniteMagnitude
        )
        text.textContainer?.widthTracksTextView = true
        text.textContainer?.containerSize = NSSize(
            width: scroll.contentSize.width, height: .greatestFiniteMagnitude
        )
        scroll.documentView = text
        return text
    }

    /// The command line under a finding heading. Its own command, or its only item's; with
    /// several items that each carry one, saying "no single command" would read as nothing to
    /// run, so it points at them instead.
    nonisolated static func headingCommandLine(_ resolution: Resolution, _ command: String) -> String {
        if !command.isEmpty { return "$ " + CommandCredential.displayed(command) }
        let withCommands = resolution.items.filter { !$0.command.isEmpty }.count
        return withCommands > 1
            ? localized("Each of the \(withCommands) items below has its own command.")
            : localized("No single command fixes this one.")
    }

    /// The alternative to the row's command, de-emphasized: the label, *Or remove it:* and what
    /// the removal does, and the remove command for the well. Nil when the row has no removal,
    /// which is every row but a tool's item and a finding of one such item.
    nonisolated static func removalHint(
        for removal: (command: String, note: String)?
    ) -> (label: String, command: String)? {
        guard let removal, !removal.command.isEmpty else { return nil }
        let label = localized("Or remove it:")
        return (
            label: removal.note.isEmpty ? label : label + " " + removal.note,
            command: "$ " + OutlineNode.singleLine(removal.command)
        )
    }

    /// The step after a refused override's review command: the lead, and its
    /// `update-trust-info` for the well. Nil when the row has none, which is every row but a
    /// refused override's item and a finding of one. It follows the review rather than replacing
    /// it, so the pane reads in the order the two are run.
    nonisolated static func retrustHint(for command: String?) -> (label: String, command: String)? {
        guard let command, !command.isEmpty else { return nil }
        return (
            label: localized("After reading what changed, trust it again:"),
            command: "$ " + OutlineNode.singleLine(command)
        )
    }

    /// Fills the label and the well, or empties and collapses both. The well is named for the
    /// step it holds, a removal or a re-trust.
    private func showRemovalHint(_ hint: PaneContent.SecondStep?) {
        removalLabel?.stringValue = hint?.label ?? ""
        removalWell?.string = hint?.command ?? ""
        removalWell?.setAccessibilityLabel(
            hint?.kind == .retrust ? localized("Trust command") : localized("Remove command")
        )
        removalLabel?.isHidden = hint == nil
        removalWell?.isHidden = hint == nil
        // A bezeled scroll view will not be framed shorter than its bezel, so a collapsed one
        // would keep 2pt; without a border it takes the zero the constraint asks for.
        removalWell?.borderType = hint == nil ? .noBorder : .bezelBorder
        removalCollapsed.forEach { $0.isActive = hint == nil }
        // The label sits a gap under the command and the well close under its label.
        for (gap, open) in zip(removalGaps, [CGFloat(6), 3]) {
            gap.constant = hint == nil ? 0 : open
        }
    }

    /// Selectable text in a popover: read it, copy a step from it. Nothing in it runs. Its
    /// *Open in Help* link opens the same walkthrough's page in Help Viewer (`HelpBook`).
    @objc private func showWalkthrough(_ sender: NSButton) {
        guard let content = paneContent, let text = content.walkthroughText(in: walkthroughDocument)
        else { return }
        walkthroughPopover?.close()
        let view = HelpBook.popoverContent(
            text: Walkthrough.attributed(text), key: content.walkthroughKey
        )
        let controller = NSViewController()
        controller.view = view
        let popover = NSPopover()
        popover.contentViewController = controller
        popover.contentSize = view.frame.size
        popover.behavior = .transient
        popover.show(relativeTo: sender.bounds, of: sender, preferredEdge: .maxY)
        walkthroughPopover = popover
    }

    private func renderOutcomeLine() {
        guard let field = outcomeField else { return }
        guard let line = recheckPane.line else {
            field.stringValue = snoozeMessage ?? ""
            field.textColor = .secondaryLabelColor
            field.toolTip = snoozeMessage
            if let snoozeMessage {
                field.setAccessibilityElement(true)
                field.setAccessibilityLabel(snoozeMessage)
                return
            }
            // An empty line is not an element; VoiceOver should not stop on blank space.
            field.setAccessibilityElement(false)
            return
        }
        field.stringValue = line.displayed
        field.textColor = line.tone.color
        // The field wraps at four lines; the tooltip shows a long note in full.
        field.toolTip = line.text
        field.setAccessibilityElement(true)
        field.setAccessibilityLabel(line.accessibilityLabel)
    }

    private func selectedNode() -> OutlineNode? {
        guard let table = tableView, table.selectedRow >= 0 else { return nil }
        // An item under its repo or app is that item for everything the pane and its buttons do.
        let selected = node(table.item(atRow: table.selectedRow))
        return selected?.asItem ?? selected
    }

    func currentKey() -> OutlineRowKey? {
        selectedNode().flatMap { OutlineRowKey($0) }
    }

    // MARK: - Actions

    /// A command is openable only when it is a URL we recognize. A shell command never is,
    /// however convenient that would be — see the note where the button is created.
    private func showOpenAffordance(for command: String) {
        opensSettings = false
        openableURL = Self.openableURL(from: command)
        // A row with a location but no URL still has somewhere to go: the enclosing folder in
        // Finder, or for a checkout a Terminal window in it. That is the common case for a repo
        // or an app, where the useful next action is to look at the thing rather than run it.
        // A receipt plist gets no button at all - see `PathRowButton.target(path:)`.
        revealTarget = openableURL == nil
            ? PathRowButton.target(path: selectedNode()?.revealPath) : nil
        // A checkout opens in Terminal and an unused app launches instead - see `PathRowButton`.
        // Asked here, on selection, rather than per flagsChanged: it is two stats, and the answer
        // does not move with a key.
        let category = selectedCategory()
        let removal = selectedNode()?.removal
        let retrust = selectedNode()?.retrust
        revealKind = revealTarget.map {
            PathRowButton.kind(category: category, path: $0, removal: removal, retrust: retrust)
        } ?? .location
        launchTarget = revealTarget.flatMap {
            PathRowButton.launchBeside(category: category, path: $0, kind: revealKind)
        }
        launchButton?.isHidden = launchTarget == nil
        openButton?.isHidden = openableURL == nil && revealTarget == nil
        openButton?.toolTip = nil
        if let url = openableURL {
            openButton?.title = Self.openTitle(for: url)
        } else {
            renderRevealTitle(optionHeld: optionHeldInThisWindow())
        }
    }

    /// The open button's title for a URL: where the click lands, named for the app it opens.
    static func openTitle(for url: URL) -> String {
        switch url.scheme?.lowercased() {
        case "macappstore":
            return "Open in App Store"
        case Self.settingsScheme:
            // The pane, when it is the one every Apple update row opens; any other pane is
            // still System Settings, and naming the wrong pane would be a promise it breaks.
            return url.absoluteString.hasSuffix(":" + Self.softwareUpdatePane)
                ? "Open Software Update" : "Open System Settings"
        default:
            return "Open Link"
        }
    }

    /// The scheme System Settings registers, and the Software Update extension's identifier.
    static let settingsScheme = "x-apple.systempreferences"
    static let softwareUpdatePane = "com.apple.Software-Update-Settings.extension"

    /// The open button's title and help tag for a row with a path, or nothing when the button
    /// currently means something else. One title in place of another rather than a fifth button:
    /// the row has no room at the minimum width, and the two actions never apply at once.
    private func renderRevealTitle(optionHeld: Bool) {
        guard !opensSettings, openableURL == nil, revealTarget != nil else { return }
        openButton?.title = PathRowButton.title(kind: revealKind, optionHeld: optionHeld)
        openButton?.toolTip = PathRowButton.toolTip(kind: revealKind)
    }

    /// Option as held right now, counted only while this window is key: a title that flipped for
    /// a key pressed in another app would describe a click nobody can make from here.
    private func optionHeldInThisWindow() -> Bool {
        window?.isKeyWindow == true && Self.optionHeld(NSEvent.modifierFlags)
    }

    nonisolated static func optionHeld(_ flags: NSEvent.ModifierFlags) -> Bool {
        flags.intersection(.deviceIndependentFlagsMask).contains(.option)
    }

    /// A local monitor, so it sees only events this app is dispatching, and it answers only while
    /// this window is key. The event is passed on untouched: this watches, it never consumes.
    private func watchModifierKeys() {
        if searchKeyMonitor == nil {
            searchKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) {
                [weak self] event in
                let key = Self.searchKey(
                    characters: event.charactersIgnoringModifiers, keyCode: event.keyCode,
                    modifiers: event.modifierFlags
                )
                guard let key else { return event }
                // Local monitors run on the main thread, inside the event dispatch.
                let used = MainActor.assumeIsolated { self?.handleSearchKey(key) == true }
                return used ? nil : event
            }
        }
        guard modifierMonitor == nil else { return }
        modifierMonitor = NSEvent.addLocalMonitorForEvents(matching: .flagsChanged) {
            [weak self] event in
            let optionHeld = Self.optionHeld(event.modifierFlags)
            // Local monitors run on the main thread, inside the event dispatch.
            MainActor.assumeIsolated {
                guard let self, self.window?.isKeyWindow == true else { return }
                self.renderRevealTitle(optionHeld: optionHeld)
                // The same key reveals the title bar's Expert switch and *Check for Updates*,
                // on the same terms.
                self.setOptionHeld(optionHeld)
            }
            return event
        }
    }

    /// What a key does to the search over the outline: ⌘F focuses it, Esc clears it.
    enum SearchKey: Equatable {
        case focus
        case clear
    }

    /// The search key `characters`, `keyCode` and `modifiers` are, or nil for every other key.
    nonisolated static func searchKey(
        characters: String?, keyCode: UInt16, modifiers: NSEvent.ModifierFlags
    ) -> SearchKey? {
        let held = modifiers.intersection([.command, .option, .control, .shift])
        if held == .command, characters?.lowercased() == "f" { return .focus }
        // 53 is Escape on every layout; its character is not a printable one to compare.
        if held.isEmpty, keyCode == 53 { return .clear }
        return nil
    }

    /// Acts on `key` while this window is key, and says whether the key was used. Esc in the
    /// field is the field's own (it clears and sends its action); here it clears from anywhere
    /// else in the window, and only while there is something to clear, so Esc keeps its other
    /// meanings with an empty field.
    private func handleSearchKey(_ key: SearchKey) -> Bool {
        guard let window, window.isKeyWindow, let field = searchField else { return false }
        switch key {
        case .focus:
            window.makeFirstResponder(field)
            field.selectText(nil)
            return true
        case .clear:
            let editing = (window.firstResponder as? NSText)?.delegate === field
            guard !editing, !searchText.isEmpty else { return false }
            search(for: "")
            return true
        }
    }

    static func openableURL(from command: String) -> URL? {
        let trimmed = command.trimmingCharacters(in: .whitespacesAndNewlines)
        // Whole-string match: a URL buried in a longer command line means the rest of that line
        // is doing something too, and opening only the URL would be a different action.
        //
        // `open <url>` is the one exception, and it is here because the row has two audiences.
        // A bare URL is what this button needs and does nothing when pasted into a terminal;
        // `open` before it is what makes the copied line work there. The exception stays exact
        // — the literal word `open`, one argument, and that argument a URL whose scheme is on
        // the list — so `open -a 'App Store' …` and anything with a second argument still get
        // no button, which is the rule this method exists to enforce.
        let candidate = openArgument(in: trimmed) ?? trimmed
        guard let url = URL(string: candidate), let scheme = url.scheme?.lowercased() else {
            return nil
        }
        // System Settings is on the list because opening one of its panes is navigation, as a
        // store page is: the click shows the operator where to act, and acts on nothing.
        return ["macappstore", settingsScheme, "https", "http"].contains(scheme) ? url : nil
    }

    /// The single argument of a bare `open <thing>`, or nil for anything else at all.
    private static func openArgument(in command: String) -> String? {
        let parts = command.split(separator: " ", omittingEmptySubsequences: true)
        guard parts.count == 2, parts[0] == "open" else { return nil }
        return String(parts[1])
    }

    @objc private func openCommandURL() {
        if opensSettings {
            NotificationCenter.default.post(name: ResolutionWindow.openSettingsRequest, object: nil)
            return
        }
        if let url = openableURL {
            NSWorkspace.shared.open(url)
            return
        }
        guard let target = revealTarget else { return }
        // The keys as they are at the click, not as the title last heard them.
        let action = PathRowButton.action(
            path: target, kind: revealKind, optionHeld: Self.optionHeld(NSEvent.modifierFlags)
        )
        switch action {
        case .revealInFinder(let path):
            Self.revealInFinder(path)
        case .copyRemoveCommand(let command), .copyTrustCommand(let command):
            // Copied, never run: the operator pastes it, as with every other command here.
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(command, forType: .string)
            openButton?.title = localized("Copied")
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
                guard let self else { return }
                self.renderRevealTitle(optionHeld: self.optionHeldInThisWindow())
            }
        case .openInTerminal(let path):
            RepoRowButton.openInTerminal(
                path,
                locate: { TerminalChoice.resolve().url },
                open: Self.openFolder,
                reveal: Self.revealInFinder,
                log: { FileHandle.standardError.write(Data("Downtimer: open: \($0)\n".utf8)) }
            )
        case .openApplication(let path):
            PathRowButton.openApplication(
                path,
                open: Self.launchApplication,
                reveal: Self.revealInFinder,
                log: { FileHandle.standardError.write(Data("Downtimer: open: \($0)\n".utf8)) }
            )
        }
    }

    /// *Open App* beside *Copy Remove Command*: the same launch the main button makes on an
    /// unused app's row without a remove command, falling back to Finder the same way.
    @objc private func launchSelectedApp() {
        guard let target = launchTarget else { return }
        PathRowButton.openApplication(
            target,
            open: Self.launchApplication,
            reveal: Self.revealInFinder,
            log: { FileHandle.standardError.write(Data("Downtimer: open: \($0)\n".utf8)) }
        )
    }

    /// Selects the item inside its parent folder rather than opening it, which is what "reveal"
    /// means and, for an app bundle, avoids launching the thing being audited. Only an unused
    /// app's row launches one, on *Open App*, because there the launch is the remedy.
    private static func revealInFinder(_ path: String) {
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    /// Launches the app through Launch Services, activated, as a double-click in Finder would -
    /// which is what munki's usage monitor hears and Spotlight dates. Not measured from this
    /// button: whether a launch it makes reaches both the same way a Dock launch does is inferred
    /// from how they record every other launch, and the first click with *Re-check This* after
    /// it is the measurement. A running app counts as in use either way.
    private static func launchApplication(
        _ application: URL, finished: @escaping @MainActor (Error?) -> Void
    ) {
        NSWorkspace.shared.openApplication(
            at: application, configuration: NSWorkspace.OpenConfiguration()
        ) { _, error in
            // Launch Services calls back on a queue of its own; the fallback touches NSWorkspace.
            Task { @MainActor in finished(error) }
        }
    }

    /// Hands the terminal `TerminalChoice` picked the folder through Launch Services as a document
    /// to open, and it is expected to open a new window there with nothing typed into it. Whether a
    /// given terminal does is unmeasured until somebody clicks the button with it chosen.
    ///
    /// Never AppleScript: `tell application "Terminal" to do script` is an Apple Event this app
    /// would send itself, which raises an Automation (TCC) prompt this app must never cause.
    /// Launch Services delivering the open is expected not to prompt - but that is inferred, not
    /// measured: nobody has yet clicked this from downtimer on a Mac whose TCC database has never
    /// seen it, and that click is release testing's measurement.
    private static func openFolder(
        _ folder: URL, with terminal: URL, finished: @escaping @MainActor (Error?) -> Void
    ) {
        NSWorkspace.shared.open(
            [folder], withApplicationAt: terminal, configuration: NSWorkspace.OpenConfiguration()
        ) { _, error in
            // Launch Services calls back on a queue of its own; the fallback touches NSWorkspace.
            Task { @MainActor in finished(error) }
        }
    }

    @objc private func openSideQuests() {
        NotificationCenter.default.post(name: Self.openSideQuestsRequest, object: nil)
    }

    @objc private func openRepositoriesTab() {
        switch secondaryAction {
        case .fullRemoval(let command, _):
            // Copied, never run, as every command here.
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(command, forType: .string)
            repositoriesButton?.title = localized("Copied")
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
                self?.repositoriesButton?.title = self?.secondaryAction?.title ?? ""
            }
            return
        case .verifyFolder:
            verifyFolderNext = true
            recheckSelected()
            return
        case nil:
            break
        }
        guard let link = repositoriesLink else { return }
        Self.requestRepositories(link)
    }

    @objc private func openRepositoriesList() {
        Self.requestRepositories(.list)
    }

    /// Asks `AppDelegate`, which owns the Settings window, to open it on the Repositories tab -
    /// the same arrangement as `openSettingsRequest`, so there is never a second instance.
    private static func requestRepositories(_ link: RepositoriesLink) {
        NotificationCenter.default.post(
            name: openRepositoriesRequest, object: nil, userInfo: link.userInfo
        )
    }

    /// Where *Copy Command* reads a credential its command's placeholder stands for.
    static var mirrorCredentials: MirrorCredentialStore = KeychainMirrorCredential()

    @objc private func copyCommand() {
        guard let shown = selectedNode()?.command, !shown.isEmpty else { return }
        let command: String
        let withCredential: Bool
        switch CommandCredential.filled(shown, from: Self.mirrorCredentials) {
        case .command(let filled):
            (command, withCredential) = (filled, false)
        case .withCredential(let filled):
            (command, withCredential) = (filled, true)
        case .refused(let notice):
            // Never the command without its credential: it would not reach the mirror.
            copyButton?.title = localized("Not Copied")
            if let window {
                let alert = NSAlert()
                alert.messageText = localized("Command not copied")
                alert.informativeText = notice
                alert.beginSheetModal(for: window)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.4) { [weak self] in
                let entry = self?.selectedNode()
                self?.copyButton?.title = CopyCommandButton.title(
                    command: entry?.command ?? "", removal: entry?.removal,
                    label: entry?.commandLabel
                )
            }
            return
        }
        CopiedCommand.write(command, withCredential: withCredential, to: NSPasteboard.general)
        copyButton?.title = localized("Copied")
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
            let entry = self?.selectedNode()
            self?.copyButton?.title = CopyCommandButton.title(
                command: entry?.command ?? "", removal: entry?.removal, label: entry?.commandLabel
            )
        }
    }

    /// Copies the selected finding's batch line, the same way *Copy Command* copies a command.
    @objc private func copyBatchCommand() {
        guard let entry = selectedNode() else { return }
        let command = BatchCommandButton.command(for: entry)
        guard !command.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(command, forType: .string)
        batchButton?.title = localized("Copied")
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
            self?.batchButton?.title = BatchCommandButton.title
        }
    }

    /// Re-derives one category from live state, then reloads. Not "re-run the light that
    /// produced this row": light 3 spends minutes on `autopkg run --check` to answer a question
    /// that for most categories is a `stat`, so the daemon has a narrow path for exactly this.
    ///
    /// Every click ends in an outcome line, including the clicks that never reach the daemon: a
    /// missing script or interpreter used to fall through a guard and leave the button saying
    /// nothing, which reads as the feature being broken. A daemon that never answers is stopped
    /// at `RecheckRunner.ceiling`, so it ends in one too.
    @objc private func recheckSelected() {
        guard runningRecheck == nil, let category = selectedCategory() else { return }
        let selected = selectedNode()
        // A highlighted item row means "answer for this one". Sending only the category would
        // make the button act on thirty repos while one is selected, which is not what the
        // highlight says it will do.
        let itemPath = selectedItemPath()
        recheckCount += 1
        let request = RecheckRequest(
            id: recheckCount,
            category: category,
            path: itemPath ?? "",
            key: currentKey(),
            title: Self.subjectName(selected) ?? category,
            wasConfirmed: selected?.isConfirmed == true,
            lightsBefore: Self.lightStates()
        )
        recheckPane.begin(request)
        guard let daemon = DaemonLocator.resolveResolutions() else {
            let searched = StatusStore.supportDirectory.path
            finishRecheck(
                request,
                .couldNotRun("resolutions.py is in neither the app bundle nor \(searched)")
            )
            return
        }
        guard let python = DaemonLocator.resolvePython() else {
            finishRecheck(request, .couldNotRun("\(DaemonLocator.pythonPath()) is missing"))
            return
        }
        let arguments = RecheckRunner.arguments(
            daemon: daemon, category: category, path: itemPath, verifyFolder: verifyFolderNext
        )
        verifyFolderNext = false
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        do {
            // `[weak self]`: the process can outlive the window, and the answer is worth nothing
            // to a window that has gone.
            runningRecheck = try RecheckRunner.start(
                executable: python, arguments: arguments, environment: environment
            ) { [weak self] run in
                Task { @MainActor in
                    guard let self else { return }
                    let parsed = RecheckParser.parse(
                        output: run.output, exitStatus: run.exitStatus, signaled: run.signaled,
                        stoppedAfter: run.stoppedAfter, category: request.category,
                        path: request.path
                    )
                    Self.log(parsed, run: run, request: request)
                    self.finishRecheck(request, parsed.outcome)
                }
            }
        } catch {
            let reason = "the re-check would not start: " + error.localizedDescription
            finishRecheck(request, .couldNotRun(reason))
            return
        }
        recheckButton?.title = localized("Checking…")
        renderPane()
    }

    /// Records or cancels a snooze through `daemon/snoozes.py`, which writes snoozes.json with
    /// the daemon's atomic writer and applies it to both documents under the state lock, then
    /// re-reads the report and repaints the icon, since a snooze can pass a light.
    private func runSnooze(_ target: SnoozeTarget, _ choice: SnoozeChoice) {
        guard runningSnooze == nil else { return }
        guard let script = DaemonLocator.resolveSnoozes() else {
            finishSnooze("snoozes.py is in neither the app bundle nor "
                + StatusStore.supportDirectory.path)
            return
        }
        guard let python = DaemonLocator.resolvePython() else {
            finishSnooze("\(DaemonLocator.pythonPath()) is missing")
            return
        }
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        let arguments = SnoozeRunner.arguments(script: script, target: target, choice: choice)
        do {
            runningSnooze = try RecheckRunner.start(
                executable: python, arguments: arguments, environment: environment
            ) { [weak self] run in
                Task { @MainActor in
                    if !run.output.isEmpty {
                        FileHandle.standardOutput.write(Data(run.output.utf8))
                    }
                    self?.finishSnooze(SnoozeRunner.failure(exitStatus: run.exitStatus))
                }
            }
        } catch {
            finishSnooze("the snooze would not start: " + error.localizedDescription)
            return
        }
        renderPane()
    }

    private func finishSnooze(_ failure: String?) {
        runningSnooze = nil
        let current = currentKey()
        _ = rebuild(from: read(reportURL))
        // The finding moves between its light and the Snoozed section; the key follows it.
        applySelection(OutlineSelection.restore(current, in: tree))
        snoozeMessage = failure
        requestIconRefresh?()
        renderPane()
    }

    /// Re-reads the report, decides what the pane says, and repaints the icon if a square moved,
    /// all in one pass on the main actor.
    ///
    /// The line and the selection are applied only while the operator is still on the row the
    /// click came from. If they moved on while it ran, the report is still re-read and the icon
    /// still repainted - both are true whoever is looking - but their selection stays theirs.
    private func finishRecheck(_ request: RecheckRequest, _ outcome: RecheckOutcome) {
        runningRecheck = nil
        recheckButton?.title = localized("Re-check This")
        // Where the operator is now, captured before the rows change underneath it.
        let current = currentKey()
        let readable = rebuild(from: read(reportURL))
        let clock = Self.clock(outcome.report?.checkedUTC)
        let lightsAfter = Self.lightStates()
        let aftermath = RecheckAftermath.settle(
            request, outcome: outcome, tree: tree, reportReadable: readable,
            lightsAfter: lightsAfter, clock: clock,
            requestIconRefresh: { requestIconRefresh?() }
        )
        let scope = Self.scope(of: request)
        let summary = "Downtimer: recheck \(scope): \(outcome.verdict.rawValue); "
            + aftermath.line.text + "\n"
        FileHandle.standardError.write(Data(summary.utf8))
        let landed = recheckPane.finish(request, aftermath)
            ? aftermath.selection : OutlineSelection.restore(current, in: tree)
        // A row that went away leaves the selection on its finding, which the plain scroll
        // stops at the bottom edge with every row under it out of view. Somewhere new is a
        // landing, so it lands the way a menu landing does; the same row keeps its place.
        applySelection(landed, toTop: Self.recheckLandsElsewhere(landed, from: current))
        renderPane()
    }

    /// Whether a re-check's selection is on a different row than the one the operator was on.
    nonisolated static func recheckLandsElsewhere(
        _ landed: OutlineRowKey?, from current: OutlineRowKey?
    ) -> Bool {
        landed != nil && landed != current
    }

    /// The daemon's own log lines go to stdout, where they went before stdout was captured; what
    /// the app noticed about the answer goes to stderr beside its other diagnostics.
    private static func log(_ parsed: RecheckParse, run: RecheckRun, request: RecheckRequest) {
        if !parsed.logLines.isEmpty {
            let forwarded = parsed.logLines.joined(separator: "\n") + "\n"
            FileHandle.standardOutput.write(Data(forwarded.utf8))
        }
        var notes = parsed.diagnostics
        if !run.drained {
            notes.append(
                "stdout was still open \(Int(RecheckRunner.drainGrace))s after exit; "
                    + "read what had arrived"
            )
        }
        let scope = scope(of: request)
        for note in notes {
            FileHandle.standardError.write(Data("Downtimer: recheck \(scope): \(note)\n".utf8))
        }
    }

    private static func scope(of request: RecheckRequest) -> String {
        request.path.isEmpty ? request.category : request.category + " " + request.path
    }

    /// When the daemon says it measured, in the operator's own clock format; when the answer
    /// arrived if the daemon gave no parseable stamp.
    private static func clock(_ checkedUTC: String?) -> String {
        let measured = checkedUTC.flatMap { ISO8601DateFormatter().date(from: $0) }
        let formatter = DateFormatter()
        formatter.dateStyle = .none
        formatter.timeStyle = .short
        return formatter.string(from: measured ?? Date())
    }

    /// What each square would draw, by light key, or nil when status.json cannot be read.
    private static func lightStates() -> [String: LightState]? {
        guard case .success(let status) = StatusStore.load() else { return nil }
        // Keyed by light rather than by position, the same rule the icon follows.
        let pairs = status.lights.map { ($0.key, $0.state) }
        return Dictionary(pairs, uniquingKeysWith: { first, _ in first })
    }

    /// The row's own name, without the ■ the outline draws before a finding.
    private static func subjectName(_ node: OutlineNode?) -> String? {
        switch node {
        case .finding(let resolution):
            return resolution.displayTitle
        case .item(let entry, _), .verifiedItem(let entry, _):
            return entry.name
        case .verified(let group):
            return group.title
        default:
            return nil
        }
    }

    /// Called by the app's directory watcher whenever the daemon rewrites its artifacts.
    ///
    /// There is no *Reload File* button, and there should not be one: the watcher already sees
    /// every atomic rename the daemon makes, so a button asking somebody to fetch findings the
    /// app already has is asking them to do the app's job. Selection and scroll position both
    /// survive, which is what makes an unprompted refresh acceptable rather than startling.
    func refreshIfVisible() {
        guard isShowing?() ?? (window?.isVisible == true) else { return }
        // The poll and the directory watcher both land here, and almost every call finds the
        // report as it was. Rebuilding then redraws every row for nothing: the scroller flashes
        // as though something moved, and AppKit kept each rebuild's row views, which over days
        // of an open window reached 31,000 of them and 4 GB.
        //
        // The 60s poll would otherwise read the whole file every minute to find it unchanged, so
        // the stamp is checked first and a match skips the read. A mismatch proves nothing - an
        // atomic replace with the same bytes moves the stamp - so the bytes stay the authority.
        // Taken *before* the read: a write landing between the two then pairs an old stamp with
        // new bytes, which the next poll reads again, rather than a new stamp with old bytes,
        // which every later poll would skip.
        //
        // A light switched on or off since the last draw redraws the same bytes, since what the
        // report lists depends on it: Settings writes the switch and nothing rewrites the report.
        let switched = config().lightsOff != lightsOff
        let stamp = stat(reportURL)
        if let stamp, stamp == drawnStamp, !switched { return }
        let data = read(reportURL)
        // A failed read describes nothing the stamp could stand for - a permission flipped back,
        // a read racing a replace - so it is not remembered, and the next poll reads again.
        let readStamp = data == nil ? nil : stamp
        guard data != drawnReport || switched else {
            drawnStamp = readStamp
            return
        }
        // Captured before the model changes underneath it.
        let current = currentKey()
        // The bytes just compared, not a second read: a write landing between two reads would
        // draw one report and remember another as drawn.
        rebuild(from: data)
        drawnStamp = readStamp
        applySelection(OutlineSelection.restore(current, in: tree))
        renderPane()
    }

    /// Redraws the rows from `data`, keeping the struck-through history. False when the report
    /// could not be read.
    ///
    /// The outline's rows rather than the window's content view: rebuilding the hierarchy re-ran
    /// every constraint, which visibly moved the button row and discarded scroll position and
    /// expansion state on every single re-check. The selection is left for `applySelection`,
    /// which every caller follows with: an index kept across the reload points at whatever row
    /// now sits there, which would hand a cleared row's selection to an unrelated one.
    @discardableResult
    private func rebuild(from data: Data?) -> Bool {
        rebuildCount += 1
        let before = tree
        let readable = reloadData(from: data)
        // Only a report that was read can say a row went. An unreadable one empties the tree,
        // and striking every row through would draw a fault as a list of things fixed; the rows
        // already struck through go too, since "not in the report now" is unknown.
        if readable {
            resolvedRows = ResolvedHistory.update(resolvedRows, before: before, after: tree)
        } else {
            resolvedRows = []
        }
        headerField?.stringValue = headerText
        guard let table = tableView else { return readable }
        restoringSelection = true
        defer { restoringSelection = false }
        table.reloadData()
        expandWorkSections(table)
        return readable
    }

    /// Selects `target`, opening whatever it sits inside, or selects nothing at all.
    ///
    /// `toTop` is for a row the operator asked for from the menu: its category goes to the top of
    /// the outline so the rows under it are on screen, where `scrollRowToVisible` stops the moment
    /// the header itself shows and leaves it on the bottom edge with nothing below it in view.
    /// A reload keeps the plain scroll, so a re-check does not jump the outline.
    private func applySelection(_ target: OutlineRowKey?, toTop: Bool = false) {
        guard let table = tableView else { return }
        restoringSelection = true
        defer { restoringSelection = false }
        let revealed = target.map { reveal($0, in: table) } ?? false
        if revealed, toTop {
            ResolutionWindow.scrollCategoryToTop(of: table.selectedRow, in: table)
        }
        if !revealed {
            table.deselectAll(nil)
        }
        // The line follows the window's own selection, so only the operator choosing a
        // different row afterwards counts as moving away from it.
        recheckPane.follow(currentKey())
    }

    /// Walks the drawn rows, expanding any collapsed row that contains `key`, and selects it.
    ///
    /// Expanding as it goes is what makes a confirmed row reachable: that section is collapsed
    /// after every reload, so a re-checked verification is not on screen to be selected until
    /// the rows above it are opened.
    private func reveal(_ key: OutlineRowKey, in table: NSOutlineView) -> Bool {
        var row = 0
        while row < table.numberOfRows {
            let item = table.item(atRow: row)
            if let entry = node(item) {
                if OutlineRowKey(entry) == key {
                    table.selectRowIndexes(IndexSet(integer: row), byExtendingSelection: false)
                    table.scrollRowToVisible(row)
                    return true
                }
                if table.isExpandable(item), !table.isItemExpanded(item),
                   OutlineSelection.contains(key, under: entry) {
                    table.expandItem(item)
                }
            }
            row += 1
        }
        return false
    }

    /// Scrolls so the category `row` belongs to - the row itself when it has children, else its
    /// parent - sits at the top of the visible rows, as far as the scroll range allows, then
    /// puts `row` itself at the top when the category is taller than the window.
    ///
    /// At the top, not at the bottom edge where `scrollRowToVisible` leaves it: a repo or app
    /// heading can hold dozens of rows, and a row left on the last visible line goes out of view
    /// the moment the pane under the outline takes a few points more.
    ///
    /// The clip view's top inset is the column header's height: a bounds origin of the row's top
    /// alone would tuck the category under the header.
    static func scrollCategoryToTop(of row: Int, in table: NSOutlineView) {
        guard row >= 0, let clip = table.enclosingScrollView?.contentView else { return }
        let item = table.item(atRow: row)
        let parentRow = table.row(forItem: table.parent(forItem: item))
        let categoryRow = table.isExpandable(item) || parentRow < 0 ? row : parentRow
        var bounds = clip.bounds
        let visibleHeight = clip.bounds.height - clip.contentInsets.top
        let fits = table.rect(ofRow: row).maxY - table.rect(ofRow: categoryRow).minY
            <= visibleHeight
        bounds.origin.y = table.rect(ofRow: fits ? categoryRow : row).minY
            - clip.contentInsets.top
        let constrained = clip.constrainBoundsRect(bounds)
        clip.scroll(to: constrained.origin)
        table.enclosingScrollView?.reflectScrolledClipView(clip)
        table.scrollRowToVisible(row)
    }

    /// The category of whatever is selected, whichever level it sits at — an item re-checks the
    /// finding it belongs to, which is the only thing that can actually be re-derived.
    /// The one category a re-check would re-derive, or nil when the row spans several.
    ///
    /// A light groups categories and the confirmed section groups verifications, so neither
    /// names a single thing to re-derive. Everything else does, including the verified rows —
    /// re-checking something the last pass called fine is exactly how you confirm it still is.
    private func selectedCategory() -> String? {
        switch selectedNode() {
        case .finding(let resolution):
            return resolution.category
        case .item(_, let parent):
            return parent.category
        case .verified(let verification):
            return verification.category
        case .verifiedItem(_, let parent):
            return parent.category
        default:
            return nil
        }
    }

    /// The path of the highlighted row when it names one specific thing, or nil when the row
    /// stands for a whole finding. Only item rows narrow a re-check; a finding header means the
    /// whole finding, which is what the highlight shows.
    private func selectedItemPath() -> String? {
        switch selectedNode() {
        case .item(let entry, _) where !entry.path.isEmpty:
            return entry.path
        case .verifiedItem(let entry, _) where !entry.path.isEmpty:
            return entry.path
        default:
            return nil
        }
    }

    /// Why the button is off, for the rows where no single category applies.
    private func recheckUnavailableReason() -> String {
        if reportUnreadable {
            return "resolutions.json could not be read, so there is no row to re-check."
        }
        switch selectedNode() {
        case .notCompared, .notComparedGroup, .notComparedItem:
            return "Nothing here was compared, so there is no finding to re-check. Its light's "
                + "next run compares again."
        case .light(_, let label, _, _):
            return "\(label) covers several categories. Select one of its findings to re-check."
        case .confirmed:
            return "This groups everything confirmed. Select one of the areas inside it."
        case .none:
            return "Select a row to re-check it."
        default:
            return "Nothing here can be re-derived on its own."
        }
    }

    /// Option may have gone down or up while another window had the keys, and no flagsChanged
    /// reached this one, so the title is read again on the way back in.
    func windowDidBecomeKey(_ notification: Notification) {
        renderRevealTitle(optionHeld: optionHeldInThisWindow())
        setOptionHeld(optionHeldInThisWindow())
    }

    /// Option as the title bar's two Option-revealed controls see it: the Expert switch and
    /// *Check for Updates*.
    private func setOptionHeld(_ held: Bool) {
        display.optionHeld = held
        stagedUpdate.optionHeld = held
    }

    /// Back to the default once the keys go elsewhere: the monitor stops answering, so a title
    /// left flipped would stay flipped after Option was released in another window.
    func windowDidResignKey(_ notification: Notification) {
        renderRevealTitle(optionHeld: false)
        setOptionHeld(false)
    }

    func windowWillClose(_ notification: Notification) {
        // History for this sitting only. Keeping strikethroughs until the next time the window
        // opens would show somebody a list of things they fixed days ago. The outcome line is
        // the same kind of history, and a pending answer then lands on nobody's selection.
        resolvedRows = []
        recheckPane.dismiss()
        setOptionHeld(false)
        if let monitor = modifierMonitor {
            NSEvent.removeMonitor(monitor)
            modifierMonitor = nil
        }
        if let monitor = searchKeyMonitor {
            NSEvent.removeMonitor(monitor)
            searchKeyMonitor = nil
        }
        // The search is for this sitting too: the window opens on the whole outline.
        searchText = ""
        searchField?.stringValue = ""
        // Dropping rows changes what the data source answers, so the outline is told at once
        // rather than left with a row count that no longer exists.
        tableView?.reloadData()
        // Keep the instance so reopening is instant; only key state is dropped. The activation
        // policy goes back to accessory once nothing is on screen, so the Dock icon does not
        // outlive the window that justified it.
        DispatchQueue.main.async { MainMenu.endWindowedSessionIfLastWindow() }
    }

    private func label(
        _ text: String,
        monospaced: Bool = false,
        color: NSColor = .labelColor
    ) -> NSTextField {
        let field = NSTextField(labelWithString: text)
        field.font = monospaced ? Typography.mono : Typography.body
        field.textColor = color
        // Single line inside a cell: a wrapping cell in an outline view reports an unbounded
        // intrinsic width, which is what used to drag the window past the edge of the display.
        field.lineBreakMode = .byTruncatingTail
        field.maximumNumberOfLines = 1
        field.cell?.truncatesLastVisibleLine = true
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return field
    }

    /// A wrapping label for the panel under the table, where prose belongs.
    ///
    /// The horizontal compression resistance is the load-bearing line. An `NSTextField` with
    /// `maximumNumberOfLines = 0` and no bound reports its whole string as its intrinsic width,
    /// so one long command in the detail pane made the window wider than the screen with no way
    /// to scroll back. Lowering the priority lets the constraints win and the text wrap instead.
    private func wrappingLabel(
        _ text: String,
        monospaced: Bool = false,
        color: NSColor = .labelColor
    ) -> NSTextField {
        let field = WidthTrackingLabel(wrappingLabelWithString: text)
        field.font = monospaced ? Typography.mono : Typography.body
        field.textColor = color
        field.isSelectable = true
        // Word wrapping with the fourth line truncated. A truncating break mode is a one-line
        // mode whatever `maximumNumberOfLines` says, so the header, the note and the re-check
        // outcome, which kept this function's old default, each drew one cut-off line.
        field.maximumNumberOfLines = 4
        field.lineBreakMode = .byWordWrapping
        field.cell?.truncatesLastVisibleLine = true
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        field.setContentHuggingPriority(.defaultLow, for: .horizontal)
        return field
    }
}

/// What a refresh compares before reading `resolutions.json`. The file number is in it because
/// the daemon writes by atomic replace, which gives every write a new inode even when the size
/// and the modification time's resolution would not tell two writes apart. The status-change
/// time is in it because a chmod decides whether the file can be read at all and moves none of
/// the other three; `FileManager` names no attribute for it, which is why this calls `stat`.
struct ReportStamp: Equatable {
    let size: Int
    let modified: Date
    let fileNumber: Int
    let statusChanged: Date

    init(size: Int, modified: Date, fileNumber: Int, statusChanged: Date = .distantPast) {
        self.size = size
        self.modified = modified
        self.fileNumber = fileNumber
        self.statusChanged = statusChanged
    }

    /// Nil when the file cannot be stat'd: an unknown stamp never matches.
    init?(of url: URL) {
        var info = stat()
        guard stat(url.path, &info) == 0 else { return nil }
        func date(_ time: timespec) -> Date {
            let seconds = TimeInterval(time.tv_sec) + TimeInterval(time.tv_nsec) / 1e9
            return Date(timeIntervalSince1970: seconds)
        }
        self.init(
            size: Int(info.st_size), modified: date(info.st_mtimespec),
            fileNumber: Int(info.st_ino), statusChanged: date(info.st_ctimespec)
        )
    }
}

/// The pane's copy button's title, decided in one place. Beside *Copy Remove Command(s)* a bare
/// *Copy Command* does not say which of the two it copies, and on a row with a removal the main
/// command is the update, so it says so. Every other row keeps *Copy Command*, because their
/// commands are all kinds of things - a pull, a link, a `pkgutil --forget` - not updates. A
/// cooling update's command installs a release before its cooldown ends, so its button says
/// *install early*, the label the daemon gives it.
enum CopyCommandButton {
    static let plainTitle = localized("Copy Command")
    static let updateTitle = localized("Copy Update Command")
    static let installEarlyTitle = localized("Copy Install Early")
    /// The daemon's `command_label` for a cooling update's item (`release_holds`).
    static let installEarlyLabel = "install early"

    static func title(
        command: String, removal: (command: String, note: String)?, label: String? = nil
    ) -> String {
        if !command.isEmpty, label == installEarlyLabel { return installEarlyTitle }
        // Any other label - an unused app's `open app` - says the command is not an update.
        if let label, !label.isEmpty { return plainTitle }
        guard !command.isEmpty, let removal, !removal.command.isEmpty else { return plainTitle }
        return updateTitle
    }
}

/// The trailing button's job on a row that is not a git row.
enum SecondaryAction: Equatable {
    case fullRemoval(command: String, note: String)
    case verifyFolder(verified: Bool)

    static func of(_ node: OutlineNode) -> SecondaryAction? {
        if let full = node.fullRemoval { return .fullRemoval(command: full.command, note: full.note) }
        if let check = node.removeCheck, node.removal != nil {
            return .verifyFolder(verified: check.state == RemoveCheck.verified)
        }
        return nil
    }

    var title: String {
        switch self {
        case .fullRemoval: return localized("Copy Full Removal")
        case .verifyFolder(let verified):
            return verified ? localized("Verify Again") : localized("Verify Folder")
        }
    }

    var toolTip: String {
        switch self {
        case .fullRemoval(_, let note):
            return note.isEmpty ? localized("Also removes caches, preferences and data folders") : note
        case .verifyFolder:
            return localized("""
                Check once that every file in the folder is the package's own, no other package \
                lists anything in it, and it is not a search-path, protected or symlinked folder.
                """)
        }
    }
}

/// How the removal line reads to VoiceOver when a folder check marks it: the check's words
/// without the mark, then the rest of the note.
enum RemoveCheckWords {
    static func accessibleLabel(_ label: String, check: RemoveCheck) -> String {
        let marked = (check.symbol.isEmpty ? "" : check.symbol + " ") + check.text
        let rest = label.replacingOccurrences(of: marked, with: "")
            .trimmingCharacters(in: .whitespaces)
        let lead = localized("Or remove it:")
        let tail = rest.hasPrefix(lead)
            ? String(rest.dropFirst(lead.count)).trimmingCharacters(in: .whitespaces) : rest
        return [lead, check.accessible, tail].filter { !$0.isEmpty }.joined(separator: " ")
    }
}

/// *Copy Batch Command*: its words, and which rows have a line to copy.
enum BatchCommandButton {
    static let title = localized("Copy Batch Command")
    static let toolTip = localized("""
        Copy one line for Terminal that re-checks these repos and runs each one's \
        git pull --ff-only, one host at a time. Nothing runs until you paste it.
        """)

    /// A finding's batch line, or "" for every other row: an item's own command is already its
    /// one pull, and the outline selects one row at a time.
    static func command(for node: OutlineNode) -> String {
        if case .finding(let resolution) = node { return resolution.batchCommand }
        return ""
    }
}
