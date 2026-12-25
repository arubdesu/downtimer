import AppKit

/// What the Settings → Repositories tab does, kept out of the view so it can be asserted.
///
/// Three decisions are made in this tab, and it is shaped by them rather than by the artifact.
/// The first is whether the git light should look at a repo at all, which is *Check*: unticked
/// parks it in `GitIgnoreRepos`, for a checkout left dormant on purpose - parked on a feature
/// branch while somebody else owns the fix - that must not fail the light. The second is whether
/// a repo's own git config may supply the login helper that runs when downtimer asks its remote,
/// which is *Unsafe*: ticked by default, which is git's own behavior, and unticked names the repo
/// in `GitOverrideRepoHelpers`, so only the operator's global and system helpers run for it. The
/// third is whether a checkout is worth keeping on disk at all, which is what *Local work* and
/// the two commands under the table are for: look first, then delete if you choose to. The fourth
/// is whether downtimer checks a repo's pre-commit hooks and Terraform providers at all, which is
/// *Tools*: unticked for every repo by default, and ticked names it in `GitToolchainRepos`. Those
/// findings never fail a light, ticked or not.
///
/// Above the table, the *Pre-commit* and *Terraform* switches narrow it to the repos whose record
/// names that topic: none on shows every repo, either or both on shows each repo with any topic
/// switched on. They are not saved: the tab opens on every repo, as it opens sorted by name.
///
/// `GitUpstreamSkipRepos`, which stops downtimer asking a repo's remote while still inspecting
/// it, is shown and never written here: it is set from the command line, so the one box per row
/// has one meaning.
///
/// Neither command is ever run from here. Both are built and quoted by the daemon, shown as
/// they arrive and copied to the pasteboard, which is the rule every window in this app follows:
/// nothing destructive is run for anybody, and `rm -rf` is as destructive as anything offered.
@MainActor
final class RepositoriesModel: ObservableObject {
    /// Everything the tab reaches outside itself, so a test builds it from fixtures and never
    /// reads the support directory or the preference domain.
    struct Environment {
        var defaults: PreferenceStore = UserDefaults.standard
        var home: String = FileManager.default.homeDirectoryForCurrentUser.path
        /// `git-repos.json`.
        var reportURL: URL = GitRepoReport.url
        /// `config.json`, the layer the preference domain outranks.
        var configURL: URL = AppConfig.configURL
        /// The last published findings, read when a repo is parked to see which of them list it.
        var findings: () -> ResolutionReport? = ResolutionReport.load
        var now: () -> Date = Date.init
        /// `resolutions.py` and the interpreter that runs it, or nil when either is missing.
        var locateDaemon: () -> (daemon: String, python: String)? = {
            guard let daemon = DaemonLocator.resolveResolutions(),
                  let python = DaemonLocator.resolvePython()
            else { return nil }
            return (daemon, python)
        }
        /// Starts one re-check process and calls back once, off the main actor, when it ends.
        var startRecheck: (
            _ executable: String, _ arguments: [String], _ environment: [String: String],
            _ completion: @escaping @Sendable (RecheckRun) -> Void
        ) throws -> Void = { executable, arguments, environment, completion in
            try RecheckRunner.start(
                executable: executable, arguments: arguments, environment: environment,
                completion: completion
            )
        }
        var log: (String) -> Void = { FileHandle.standardError.write(Data(($0 + "\n").utf8)) }
        /// A click on a location: Finder, selecting the checkout.
        var revealInFinder: (String) -> Void = { path in
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
        }
        /// An Option-click on a location: a window of the terminal `TerminalChoice` picks, in the
        /// checkout, through Launch Services as the Resolutions window's *Open in Terminal* does,
        /// falling back to Finder.
        var openInTerminal: (String) -> Void = { path in
            Task { @MainActor in
                RepoRowButton.openInTerminal(
                    path,
                    locate: { TerminalChoice.resolve().url },
                    open: { folder, terminal, finished in
                        NSWorkspace.shared.open(
                            [folder], withApplicationAt: terminal,
                            configuration: NSWorkspace.OpenConfiguration()
                        ) { _, error in Task { @MainActor in finished(error) } }
                    },
                    reveal: { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: $0)]) },
                    log: { FileHandle.standardError.write(Data("Downtimer: open: \($0)\n".utf8)) }
                )
            }
        }
        var copyToPasteboard: (String) -> Void = { command in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(command, forType: .string)
        }
    }

    /// Which of the two commands a *Copy* button copies.
    enum Command: Equatable {
        case status
        case removal
    }

    /// The rows in table order, each with the identity the table selects by.
    @Published private(set) var listings: [RepositoryListing] = []
    @Published private(set) var load: GitRepoLoad = .missing
    @Published private(set) var managed = false
    /// Whether a profile owns `GitOverrideRepoHelpers`, which it can do apart from the ignore list.
    @Published private(set) var helpersManaged = false
    /// Whether the daemon's essentials table, read from `dependencies.json`, lists
    /// `GitOverrideRepoHelpers`, so the daemon reads no *YOLO* edit. The table this daemon
    /// ships leaves the key open, so a person can always untick a repo, and this is false.
    /// It follows the manifest rather than a constant so the column can never draw a choice
    /// the daemon would discard. A profile's value wins, so this is false while
    /// `helpersManaged` is true.
    @Published private(set) var helpersFixed = false
    /// Whether a profile owns `GitToolchainRepos`.
    @Published private(set) var toolchainManaged = false
    /// The topic switches that are on. Empty shows every repo.
    @Published private(set) var topics: Set<RepoTopic> = []
    /// The table's selection. Set by the table only when the operator moves it; a reload puts it
    /// back itself through `restoreSelection`, which does not clear the navigation note.
    @Published private(set) var selectedID: RepositoryListing.ID?
    /// The header the rows are sorted by. Only the first comparator is read.
    @Published private(set) var sortOrder = [RepositoryComparator(column: .name)]
    /// Said when a request named a repo the last git check did not record, until the operator
    /// selects something.
    @Published private(set) var navigationNote: String?
    /// What the last park's re-check established, shown in the notice until the next one.
    @Published private(set) var parkNote: String?
    /// The button showing *Copied*, for a moment after it was clicked.
    @Published private(set) var copied: Command?
    /// The row the table should scroll to, with a counter so asking twice for one row still
    /// changes the value the view watches.
    @Published private(set) var scrollTarget: ScrollRequest?

    struct ScrollRequest: Equatable {
        let id: RepositoryListing.ID
        let request: Int
    }

    private let environment: Environment
    /// What the last reload was built from. The directory watcher fires on every write the
    /// daemon makes - progress files included - and a table rebuilt on each of those would be
    /// redrawing itself under the cursor for nothing.
    private var fingerprint: Fingerprint?
    /// Repos parked and waiting for their re-check, oldest first. One runs at a time, because
    /// each takes the daemon's state lock and two at once would only make one measure again.
    private var parkQueue: [String] = []
    private(set) var parkRunning = false
    private var scrollRequests = 0
    /// Bumped on every copy, so the reset of an earlier click cannot cut a later one short.
    private var copyGeneration = 0
    /// Every row the last reload built, sorted, before the topic switches narrow it: what the
    /// YOLO header control writes and what the notice counts.
    private(set) var allRows: [RepositoryRow] = []

    /// The ignore list as the daemon resolves it, and where that came from.
    private(set) var ignoreLayer = LayeredList(entries: [], configEntries: [], source: .configJSON)
    /// The override list as the daemon resolves it, and where that came from.
    private(set) var overrideLayer = LayeredList(
        entries: [], configEntries: [], source: .configJSON
    )
    /// The *Tools* list as the daemon resolves it, and where that came from.
    private(set) var toolchainLayer = LayeredList(
        entries: [], configEntries: [], source: .configJSON
    )

    private struct Fingerprint: Equatable {
        let data: Data?
        /// `submodule-walks.json`, which a Re-check changes without touching git-repos.json.
        let walks: Data?
        let ignoreList: LayeredList
        let skipList: LayeredList
        let overrideList: LayeredList
        let toolchainList: LayeredList
        let toolchainManaged: Bool
        let managed: Bool
        let helpersManaged: Bool
        let helpersFixed: Bool
    }

    /// How long a *Copy* button reads *Copied*.
    static let copiedInterval: TimeInterval = 1.2

    init(environment: Environment = Environment()) {
        self.environment = environment
    }

    var home: String { environment.home }

    var sortColumn: RepositoryColumn { sortOrder.first?.column ?? .name }
    var sortAscending: Bool { (sortOrder.first?.order ?? .forward) == .forward }

    var selectedRow: RepositoryRow? {
        guard let selectedID else { return nil }
        return listings.first { $0.id == selectedID }?.row
    }

    var detail: RepositoryDetail? {
        selectedRow.map { RepositoryDetail($0, home: environment.home) }
    }

    // MARK: - Reloading

    /// Re-reads only if the artifact or the preference moved since the last look.
    func reloadIfChanged() {
        reload(force: false)
    }

    /// Opens on `link`: one repo selected, or the whole list with nothing selected.
    func show(_ link: RepositoriesLink) {
        reload(force: true)
        navigationNote = nil
        // A repo asked for by name is shown even when a topic switch hides it: the switches go
        // off rather than the request landing on nothing.
        if link.row(in: listings.map(\.row)) == nil, link.row(in: allRows) != nil {
            topics = []
            relist(keeping: nil)
        }
        let rows = listings.map(\.row)
        if let index = link.row(in: rows) {
            selectedID = listings[index].id
            requestScroll(to: listings[index].id)
        } else {
            selectedID = nil
            if let first = listings.first {
                requestScroll(to: first.id)
            }
            if case .repo(let path) = link {
                navigationNote = RepositoryWording.abbreviated(path, home: environment.home)
                    + " is not in the last git check's list, so nothing is selected."
            }
        }
        copied = nil
    }

    private func reload(force: Bool) {
        let data = try? Data(contentsOf: environment.reportURL)
        let walks = try? Data(contentsOf: environment.reportURL.deletingLastPathComponent()
            .appendingPathComponent(SubmoduleWalkVeto.filename))
        // Both lists layered over config.json, as the daemon reads them: the domain alone would
        // draw a box ticked over a repo config.json parks.
        let config = ConfigFile.load(from: environment.configURL)
        let ignoreList = RepoIgnoreList.resolved(in: environment.defaults, config: config)
        let skipList = UpstreamSkipList.resolved(in: environment.defaults, config: config)
        let overrideList = HelperOverrideList.resolved(in: environment.defaults, config: config)
        let toolchainList = ToolchainRepoList.resolved(in: environment.defaults, config: config)
        let isToolchainManaged = ToolchainRepoList.isManaged(in: environment.defaults)
        let isManaged = RepoIgnoreList.isManaged(in: environment.defaults)
        let isHelpersManaged = HelperOverrideList.isManaged(in: environment.defaults)
        // dependencies.json beside git-repos.json says which keys Essentials fixes.
        let manifestURL = environment.reportURL.deletingLastPathComponent()
            .appendingPathComponent("dependencies.json")
        let isHelpersFixed = EssentialsModel.fixes(
            HelperOverrideList.preferenceKey, defaults: environment.defaults,
            keys: DependencyManifest.load(from: manifestURL).manifest?.essentialsKeys,
            configURL: environment.configURL
        )
        let current = Fingerprint(
            data: data, walks: walks, ignoreList: ignoreList, skipList: skipList, overrideList: overrideList,
            toolchainList: toolchainList, toolchainManaged: isToolchainManaged, managed: isManaged, helpersManaged: isHelpersManaged, helpersFixed: isHelpersFixed
        )
        guard force || current != fingerprint else { return }
        fingerprint = current
        managed = isManaged
        helpersManaged = isHelpersManaged
        helpersFixed = isHelpersFixed
        toolchainManaged = isToolchainManaged
        ignoreLayer = ignoreList
        overrideLayer = overrideList
        toolchainLayer = toolchainList
        // No data is either no file or an unreadable one, and only `load` tells those apart.
        load = data.map(GitRepoReport.decode) ?? GitRepoReport.load(from: environment.reportURL)
        if case .loaded(let report) = load {
            load = .loaded(
                SubmoduleWalkVeto.applied(to: report, vetoes: SubmoduleWalkVeto.vetoes(from: walks))
            )
        }
        rebuildRows(
            ignoreList: ignoreList.entries, skipList: skipList.entries,
            overrideList: overrideList.entries, toolchainList: toolchainList.entries
        )
    }

    /// Rebuilds every row and puts the selection back by path. An index or an identity kept
    /// across the reload would point at whichever repo now sits there, and this tab is the one
    /// handing over `rm -rf`.
    private func rebuildRows(
        ignoreList: [String], skipList: [String], overrideList: [String], toolchainList: [String]
    ) {
        let selected = selectedRow.map { RepositoriesLink.repo($0.path) }
        var rows: [RepositoryRow] = []
        if case .loaded(let report) = load {
            // Under Essentials the rows show the value the daemon reads, an empty list.
            rows = RepositoryRow.rows(
                from: report, ignoreList: ignoreList, skipList: skipList, managed: managed,
                home: environment.home, now: environment.now(),
                overrideList: helpersFixed ? [] : overrideList,
                helpersManaged: helpersManaged || helpersFixed,
                toolchainList: toolchainList, toolchainManaged: toolchainManaged
            )
        }
        allRows = RepositorySort.sorted(rows, by: sortColumn, ascending: sortAscending)
        relist(keeping: selected)
    }

    /// The listings from `allRows` through the topic switches, the selection put back by path,
    /// or cleared when the switches hide the selected repo: a selection on a row nobody can see
    /// would leave its `rm -rf` under the table with no row above it.
    private func relist(keeping selected: RepositoriesLink?) {
        listings = RepositoryListing.identified(RepoTopic.filtered(allRows, showing: topics))
        restoreSelection(selected)
    }

    private func restoreSelection(_ selected: RepositoriesLink?) {
        let index = selected?.row(in: listings.map(\.row))
        selectedID = index.map { listings[$0].id }
    }

    private func requestScroll(to id: RepositoryListing.ID) {
        scrollRequests += 1
        scrollTarget = ScrollRequest(id: id, request: scrollRequests)
    }

    // MARK: - What the table reports

    /// The operator moved the selection. Anything else that sets it goes through
    /// `restoreSelection`, so the note a navigation left stays until somebody acts.
    func select(_ id: RepositoryListing.ID?) {
        guard id != selectedID else { return }
        selectedID = id
        navigationNote = nil
        copied = nil
    }

    /// A header was clicked. Re-sorts with the selection kept by path and scrolled to.
    func sort(by order: [RepositoryComparator]) {
        guard !order.isEmpty, order != sortOrder else { return }
        sortOrder = order
        let selected = selectedRow.map { RepositoriesLink.repo($0.path) }
        allRows = RepositorySort.sorted(allRows, by: sortColumn, ascending: sortAscending)
        relist(keeping: selected)
        if let selectedID {
            requestScroll(to: selectedID)
        }
    }

    /// A topic switch was flipped. Narrows the table at once; reads and writes nothing.
    func setTopic(_ topic: RepoTopic, on: Bool) {
        guard on != topics.contains(topic) else { return }
        if on { topics.insert(topic) } else { topics.remove(topic) }
        let selected = selectedRow.map { RepositoriesLink.repo($0.path) }
        relist(keeping: selected)
        copied = nil
    }

    /// The line under the switches while any is on: how many rows they leave, and, when some
    /// record predates `topics`, that those rows cannot match either switch.
    var topicNote: String? {
        guard !topics.isEmpty else { return nil }
        // The topics switched on, in the switches' order.
        let names = RepoTopic.allCases.filter(topics.contains).map(\.title)
        var note = "Showing \(listings.count) of \(allRows.count) repositories: those with "
            + names.joined(separator: " or ") + "."
        let unrecorded = allRows.filter { $0.record.topics == nil }.count
        if unrecorded > 0 {
            note += " \(unrecorded) recorded no topics, so neither switch can show them until "
                + "the next git check."
        }
        return note
    }

    // MARK: - The notice line

    /// The intro: what the table is, how old, and what *Check* does.
    var intro: String {
        var intro = "One row per repository the last git check walked"
        if case .loaded(let report) = load, let stamp = report.generatedUTC {
            intro += " (\(AppDelegate.relativeAge(from: stamp)))"
        }
        return intro + ". " + Self.checkExplanation
    }

    /// The intro's second sentence and the Check column's tooltip: what unticking does, and the
    /// one thing it is not.
    static let checkExplanation = "Unticking Check parks a repo: the git light skips it entirely "
        + "and it never fails the light, for a checkout left on a branch on purpose. To keep "
        + "inspecting a repo but stop asking its remote, name it in "
        + "\(UpstreamSkipList.preferenceKey) from the command line; the Upstream column shows it."

    /// The *Unsafe* column's tooltip, and the header control's: what each state runs, in plain
    /// words, and what unticking costs a repo that needs its own helper.
    static let unsafeExplanation = "Ticked, YOLO lets the repo's own login helper run when "
        + "downtimer asks its remote: a credential helper or askPass its own git config names, as "
        + "git itself would. Unticked, downtimer uses only your global and system helpers for it, "
        + "so a repo that relies on a helper of its own reads \"not asked\", with git's log-in "
        + "error, rather than level. Unticked also keeps the repo off the check's shared SSH "
        + "login: each of its SSH asks signs in on its own, one at a time per host."

    /// The line under *YOLO mode for every repository*: what ticking it risks, in a sentence a
    /// person who has never configured a credential helper can act on.
    static let yoloWarning = "YOLO mode runs whatever login helper a repository's own git "
        + "config names, as you, each time downtimer checks its remote. That is code from the "
        + "repository, so untick it for any repository you did not create or do not trust, such "
        + "as one unpacked from a zip or copied from another computer."

    /// The notice line, and the header control's tooltip, while an essentials table that lists
    /// `GitOverrideRepoHelpers` fixes the column. The shipped table does not list it.
    static let yoloFixedNote = "Essentials settings fix the YOLO column: every repository's own "
        + "login helper runs, as git would run it. Turn Essentials off in Settings → Setup → "
        + "Advanced to choose per repository."

    /// Git's own statement that a repository's config and hooks can run arbitrary commands.
    static let yoloSecurityURL = URL(string: "https://git-scm.com/docs/git#_security")!

    /// The *Tools* column's tooltip: what ticking does, and the one thing it never does.
    static let toolchainExplanation = "Ticked, downtimer checks this repository's pre-commit "
        + "hooks and Terraform providers and lists what it knows how to update. They never fail "
        + "the light. Rows appear after the next git check."

    /// The *Tools* box's tooltip for `row`.
    func toolchainHelp(for row: RepositoryRow) -> String {
        if toolchainManaged { return "Set by a managed profile" }
        if row.path.isEmpty { return "This record has no path, so it cannot be named in the list" }
        return Self.toolchainExplanation
    }

    /// One *Tools* box was clicked. Writes `GitToolchainRepos` and rebuilds every row from it.
    /// Nothing is re-checked: the rows follow at the next git check, and none of them blocks.
    func setToolchain(_ checked: Bool, for path: String) {
        let config = ConfigFile.load(from: environment.configURL)
        let before = ToolchainRepoList.resolved(in: environment.defaults, config: config)
        let outcome = ToolchainRepoList.set(
            checked: checked, for: path, in: environment.defaults, config: config
        )
        let verb = checked ? "checking tools of" : "not checking tools of"
        var line: String
        switch outcome {
        case .stored(let list):
            line = "\(verb) \(path); \(list.count) ticked"
            if before.source == .configJSON, !before.configEntries.isEmpty {
                line += ", \(before.configEntries.count) copied from config.json"
            }
        case .removed:
            let fromConfig = before.configEntries.count
            line = "\(verb) \(path); "
                + (fromConfig == 0 ? "none ticked" : "\(fromConfig) ticked by config.json")
                + ", key removed"
        case .refusedManaged:
            line = "refused for \(path): the key is managed"
        case .refusedNoPath:
            line = "refused: the record has no path"
        case .refusedConfigUnreadable:
            line = "refused for \(path): config.json could not be read"
        }
        environment.log("Downtimer: \(ToolchainRepoList.preferenceKey): \(line)")
        // Forced even when refused, so a box the click flipped is put back to the truth.
        reload(force: true)
    }

    /// A location click: Finder, or with Option held, Terminal in the checkout.
    func openLocation(_ path: String, inTerminal: Bool) {
        guard !path.isEmpty else { return }
        if inTerminal { environment.openInTerminal(path) } else { environment.revealInFinder(path) }
    }

    /// The *Unsafe* box's tooltip for `row`.
    func unsafeHelp(for row: RepositoryRow) -> String {
        if helpersManaged { return "Set by a managed profile" }
        if helpersFixed { return EssentialsModel.fixedNote }
        if row.path.isEmpty { return "This record has no path, so it cannot be named in the list" }
        return Self.unsafeExplanation
    }

    /// The header control's state: true when every nameable row is *Unsafe*, false when none is,
    /// nil for a mix, which the control draws as a dash.
    var allUnsafe: Bool? {
        // The rows a write can name, hidden or not: a record without a path is in neither list.
        let nameable = allRows.filter { !$0.path.isEmpty }
        if nameable.allSatisfy(\.unsafe) { return true }
        if nameable.allSatisfy({ !$0.unsafe }) { return false }
        return nil
    }

    /// Whether the header control can write: not under a profile, and not with no row to name.
    var canToggleAllUnsafe: Bool {
        !helpersManaged && !helpersFixed && allRows.contains { !$0.path.isEmpty }
    }

    /// The load message, the managed notes, the navigation note and the park note, one a line.
    var noticeLines: [String] {
        var lines: [String] = []
        if let message = load.message {
            lines.append(message)
        }
        if managed, load.message == nil {
            lines.append(
                "Which repos are checked is set by a managed profile "
                    + "(\(RepoIgnoreList.preferenceKey)), so it cannot be changed here."
            )
        }
        if helpersManaged, load.message == nil {
            lines.append(
                "Which repos are unsafe is set by a managed profile "
                    + "(\(HelperOverrideList.preferenceKey)), so it cannot be changed here."
            )
        }
        if helpersFixed, load.message == nil {
            lines.append(Self.yoloFixedNote)
        }
        if toolchainManaged, load.message == nil {
            lines.append(
                "Which repos have their tools checked is set by a managed profile "
                    + "(\(ToolchainRepoList.preferenceKey)), so it cannot be changed here."
            )
        }
        switch ignoreLayer.source {
        case .configUnreadable:
            lines.append(
                "config.json could not be read, so which repos it parks is unknown and Check "
                    + "and Unsafe write nothing until it reads."
            )
        case .domain where !ignoreLayer.configEntries.isEmpty:
            lines.append(
                "\(RepoIgnoreList.preferenceKey) replaces config.json's git.ignore_repos, so "
                    + "editing config.json changes nothing here."
            )
        default:
            break
        }
        if toolchainLayer.source == .domain, !toolchainLayer.configEntries.isEmpty {
            lines.append(
                "\(ToolchainRepoList.preferenceKey) replaces config.json's "
                    + "git.\(ToolchainRepoList.configKey), so editing config.json changes "
                    + "nothing here."
            )
        }
        if overrideLayer.source == .domain, !overrideLayer.configEntries.isEmpty {
            lines.append(
                "\(HelperOverrideList.preferenceKey) replaces config.json's "
                    + "git.\(HelperOverrideList.configKey), so editing config.json changes "
                    + "nothing here."
            )
        }
        if let topicNote {
            lines.append(topicNote)
        }
        if let navigationNote {
            lines.append(navigationNote)
        }
        if let parkNote {
            lines.append(parkNote)
        }
        return lines
    }

    /// The *Check* box's tooltip for `row`.
    func checkHelp(for row: RepositoryRow) -> String {
        if managed { return "Set by a managed profile" }
        if row.path.isEmpty { return "This record has no path, so it cannot be named in the list" }
        return Self.checkExplanation
    }

    // MARK: - Actions

    /// Writes the preference, then rebuilds every row from it rather than patching the one that
    /// was clicked: a name entry parks every repo of that name, so ticking one can tick others,
    /// and the State column's pending wording depends on the list as written.
    func setChecking(_ checking: Bool, for path: String) {
        let config = ConfigFile.load(from: environment.configURL)
        let before = RepoIgnoreList.resolved(in: environment.defaults, config: config)
        let outcome = RepoIgnoreList.set(
            checking: checking, for: path, in: environment.defaults, config: config
        )
        var line: String
        switch outcome {
        case .stored(let list):
            line = "\(checking ? "checking" : "parking") \(path); \(list.count) parked"
            if before.source == .configJSON, !before.configEntries.isEmpty {
                line += ", \(before.configEntries.count) copied from config.json"
            }
            if !checking {
                parkQueue.append(path)
            }
        case .removed:
            let fromConfig = before.configEntries.count
            line = "\(checking ? "checking" : "parking") \(path); "
                + (fromConfig == 0 ? "none parked" : "\(fromConfig) parked by config.json")
                + ", key removed"
            if !checking {
                parkQueue.append(path)
            }
        case .refusedManaged:
            line = "refused for \(path): the key is managed"
        case .refusedNoPath:
            line = "refused: the record has no path"
        case .refusedConfigUnreadable:
            line = "refused for \(path): config.json could not be read"
        }
        environment.log("Downtimer: \(RepoIgnoreList.preferenceKey): \(line)")
        // Forced even when refused, so a box the click flipped is put back to the truth.
        reload(force: true)
        recheckNextParked()
    }

    /// One *Unsafe* box was clicked.
    func setUnsafe(_ unsafe: Bool, for path: String) {
        writeUnsafe(unsafe, paths: [path], naming: path)
    }

    /// The header control was clicked: every row with a path, in one write, so the list changes
    /// once rather than once per repo. Every repository, as its title says, including any the
    /// topic switches hide.
    func setAllUnsafe(_ unsafe: Bool) {
        // The paths a write can name, in table order.
        let paths = allRows.map(\.path).filter { !$0.isEmpty }
        writeUnsafe(unsafe, paths: paths, naming: "\(paths.count) repo\(paths.count == 1 ? "" : "s")")
    }

    /// Writes `GitOverrideRepoHelpers` and rebuilds every row from it. Nothing is re-checked: the
    /// setting changes how the next ask is made, and no published finding depends on it.
    private func writeUnsafe(_ unsafe: Bool, paths: [String], naming subject: String) {
        guard !helpersFixed else {
            // The daemon reads Essentials' empty list, so a write would change nothing it does.
            environment.log(
                "Downtimer: \(HelperOverrideList.preferenceKey): refused for \(subject): "
                    + "Essentials settings fix it"
            )
            reload(force: true)
            return
        }
        let config = ConfigFile.load(from: environment.configURL)
        let before = HelperOverrideList.resolved(in: environment.defaults, config: config)
        let outcome = HelperOverrideList.set(
            unsafe: unsafe, for: paths, in: environment.defaults, config: config
        )
        let verb = unsafe ? "unsafe" : "overriding helpers"
        var line: String
        switch outcome {
        case .stored(let list):
            line = "\(verb) for \(subject); \(list.count) overridden"
            if before.source == .configJSON, !before.configEntries.isEmpty {
                line += ", \(before.configEntries.count) copied from config.json"
            }
        case .removed:
            let fromConfig = before.configEntries.count
            line = "\(verb) for \(subject); "
                + (fromConfig == 0 ? "none overridden" : "\(fromConfig) overridden by config.json")
                + ", key removed"
        case .refusedManaged:
            line = "refused for \(subject): the key is managed"
        case .refusedNoPath:
            line = "refused: no record with a path"
        case .refusedConfigUnreadable:
            line = "refused for \(subject): config.json could not be read"
        }
        environment.log("Downtimer: \(HelperOverrideList.preferenceKey): \(line)")
        // Forced even when refused, so a box the click flipped is put back to the truth.
        reload(force: true)
    }

    /// Re-checks the oldest parked repo's findings, one category at a time, then the next repo.
    /// Ticking *Check* again runs nothing: nothing the last light published can be cleared by
    /// checking more, and the repo's findings come back with the next git check.
    private func recheckNextParked() {
        guard !parkRunning, !parkQueue.isEmpty else { return }
        let path = parkQueue.removeFirst()
        let name = (path as NSString).lastPathComponent
        let categories = ParkRecheck.categories(holding: path, in: environment.findings())
        guard !categories.isEmpty else {
            parkNote = "Parked \(name): no finding listed it, so there was nothing to re-check."
            recheckNextParked()
            return
        }
        guard let located = environment.locateDaemon() else {
            parkNote = "Parked \(name), but resolutions.py or its Python is missing, so its "
                + "findings stay until the next git check."
            return
        }
        parkNote = "Parked \(name): re-checking " + categories.joined(separator: ", ") + "…"
        parkRunning = true
        runParkRecheck(
            path: path, name: name, remaining: categories, results: [],
            daemon: located.daemon, python: located.python
        )
    }

    private func runParkRecheck(
        path: String, name: String, remaining: [String],
        results: [(category: String, outcome: RecheckOutcome)], daemon: String, python: String
    ) {
        guard let category = remaining.first else {
            finishPark(name: name, results: results)
            return
        }
        let arguments = RecheckRunner.arguments(daemon: daemon, category: category, path: path)
        var processEnvironment = ProcessInfo.processInfo.environment
        processEnvironment["PYTHONDONTWRITEBYTECODE"] = "1"
        let rest = Array(remaining.dropFirst())
        do {
            // `[weak self]`: the process can outlive the Settings window.
            try environment.startRecheck(python, arguments, processEnvironment) { [weak self] run in
                Task { @MainActor in
                    guard let self else { return }
                    let parsed = RecheckParser.parse(
                        output: run.output, exitStatus: run.exitStatus, signaled: run.signaled,
                        stoppedAfter: run.stoppedAfter, category: category, path: path
                    )
                    let verdict = parsed.outcome.verdict.rawValue
                    self.environment.log(
                        "Downtimer: park recheck \(category) \(path): \(verdict) - "
                            + parsed.outcome.note
                    )
                    self.runParkRecheck(
                        path: path, name: name, remaining: rest,
                        results: results + [(category, parsed.outcome)],
                        daemon: daemon, python: python
                    )
                }
            }
        } catch {
            let outcome = RecheckOutcome.couldNotRun(
                "the re-check would not start: " + error.localizedDescription
            )
            finishPark(name: name, results: results + [(category, outcome)])
        }
    }

    private func finishPark(name: String, results: [(category: String, outcome: RecheckOutcome)]) {
        parkRunning = false
        parkNote = ParkRecheck.summary(name: name, results: results)
        recheckNextParked()
    }

    /// Copies from the record, not from what is drawn: the record is what the daemon quoted.
    func copy(_ command: Command) {
        guard let detail else { return }
        let text = command == .status ? detail.statusCommand : detail.removalCommand
        guard let text else { return }
        environment.copyToPasteboard(text)
        copied = command
        copyGeneration += 1
        let generation = copyGeneration
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.copiedInterval) { [weak self] in
            guard let self, self.copyGeneration == generation else { return }
            self.copied = nil
        }
    }
}

/// One table row and the identity the table selects it by: its path, or its path and position
/// when the path is empty or repeated. Selection is put back by path across a reload, never by
/// this identity alone.
struct RepositoryListing: Identifiable, Equatable {
    let id: String
    let row: RepositoryRow

    static func identified(_ rows: [RepositoryRow]) -> [RepositoryListing] {
        var seen = Set<String>()
        // `enumerated` for the position a repeated or empty path needs to stay unique.
        return rows.enumerated().map { index, row in
            let unique = !row.path.isEmpty && seen.insert(row.path).inserted
            return RepositoryListing(id: unique ? row.path : "\(index)#\(row.path)", row: row)
        }
    }
}

/// A header's sort, as SwiftUI's `Table` hands it back. The model sorts with `RepositorySort`,
/// so ties keep the same order whichever way the header points; this comparator is what the
/// table records which header was clicked and which way with.
struct RepositoryComparator: SortComparator {
    let column: RepositoryColumn
    var order: SortOrder = .forward

    func compare(_ lhs: RepositoryListing, _ rhs: RepositoryListing) -> ComparisonResult {
        let ascending = RepositorySort.compare(lhs.row, rhs.row, by: column)
        guard order == .reverse else { return ascending }
        switch ascending {
        case .orderedAscending: return .orderedDescending
        case .orderedDescending: return .orderedAscending
        case .orderedSame: return .orderedSame
        }
    }
}
