import XCTest

@testable import Downtimer

/// Settings → Repositories, asserted through its model: the view only says how this reads.
@MainActor
final class RepositoriesModelTests: XCTestCase {
    private var directory: URL!
    private var reportURL: URL!
    private var configURL: URL!
    private var defaults = LayoutPreferences()
    private var logged: [String] = []
    private var copiedText: [String] = []
    /// Each re-check the model started, with the completion that finishes it.
    private var started: [(arguments: [String], finish: @Sendable (RecheckRun) -> Void)] = []
    private var now = ISO8601DateFormatter().date(from: "2026-11-20T00:00:00Z")!
    private var findings: ResolutionReport?

    override func setUp() {
        super.setUp()
        directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-repositories-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        reportURL = directory.appendingPathComponent("git-repos.json")
        configURL = directory.appendingPathComponent("config.json")
        defaults = LayoutPreferences()
        logged = []
        copiedText = []
        started = []
        findings = nil
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: directory)
        super.tearDown()
    }

    private func write(_ records: [String]) {
        let body = records.map { "{\($0)}" }.joined(separator: ",")
        let json = "{\"schema\":2,\"generated_utc\":\"2026-11-20T00:00:00Z\",\"repos\":[\(body)]}"
        try? Data(json.utf8).write(to: reportURL)
    }

    private static func record(
        _ name: String, local: String = "none", hours: Double = 1
    ) -> String {
        "\"name\":\"\(name)\",\"path\":\"/Users/me/src/\(name)\",\"upstream_state\":\"asked\","
            + "\"upstream_age_hours\":\(hours),\"local_work\":\"\(local)\","
            + "\"remediation_class\":\"clean\",\"removal_command\":\"rm -rf /Users/me/src/\(name)\""
    }

    private func path(_ name: String) -> String { "/Users/me/src/" + name }

    private func model(defaults store: PreferenceStore? = nil, daemon: Bool = true)
        -> RepositoriesModel {
        RepositoriesModel(environment: RepositoriesModel.Environment(
            defaults: store ?? defaults, home: "/Users/me", reportURL: reportURL,
            configURL: configURL,
            findings: { [unowned self] in self.findings },
            now: { [unowned self] in self.now },
            locateDaemon: { daemon ? ("/fixture/resolutions.py", "/fixture/python3") : nil },
            startRecheck: { [unowned self] _, arguments, _, finish in
                self.started.append((arguments, finish))
            },
            log: { [unowned self] in self.logged.append($0) },
            copyToPasteboard: { [unowned self] in self.copiedText.append($0) }
        ))
    }

    private func names(_ model: RepositoriesModel) -> [String] {
        model.listings.map(\.row.name)
    }

    /// A finished re-check reaches the model through a main-actor task; this waits for it.
    private func settle(until done: () -> Bool) async {
        for _ in 0..<200 where !done() {
            await Task.yield()
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
    }

    private func findingsListing(_ paths: [(category: String, path: String)]) -> ResolutionReport {
        let entries = paths.map { finding in
            """
            {"category":"\(finding.category)","title":"1 thing","detail":"","count":1,
             "command":"","command_note":"","spends_credentials":false,"privileged":false,
             "tier":1,"light":"git","blocks_light":true,
             "items":[{"name":"x","path":"\(finding.path)","command":""}]}
            """
        }
        let json = "{\"schema\":2,\"generated_utc\":\"2026-11-20T00:00:00Z\",\"resolutions\":["
            + entries.joined(separator: ",") + "]}"
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    // MARK: - Topic switches

    /// A record with `topics` as the daemon writes them.
    private static func record(_ name: String, topics: [String]) -> String {
        record(name) + ",\"topics\":[" + topics.map { "\"\($0)\"" }.joined(separator: ",") + "]"
    }

    func testTheTopicSwitchesNarrowTheTableAndBothOnShowEither() {
        write([Self.record("hooks", topics: ["pre-commit"]),
               Self.record("infra", topics: ["terraform"]),
               Self.record("both", topics: ["pre-commit", "terraform"]),
               Self.record("plain", topics: [])])
        let model = model()
        model.show(.list)
        XCTAssertEqual(names(model), ["both", "hooks", "infra", "plain"], "none on: every repo")
        XCTAssertNil(model.topicNote)
        model.setTopic(.preCommit, on: true)
        XCTAssertEqual(names(model), ["both", "hooks"])
        model.setTopic(.terraform, on: true)
        XCTAssertEqual(names(model), ["both", "hooks", "infra"], "both on: either file")
        XCTAssertEqual(
            model.topicNote,
            "Showing 3 of 4 repositories: those with Pre-commit or Terraform."
        )
        model.setTopic(.preCommit, on: false)
        XCTAssertEqual(names(model), ["both", "infra"])
        model.setTopic(.terraform, on: false)
        XCTAssertEqual(names(model), ["both", "hooks", "infra", "plain"])
    }

    func testASwitchThatHidesTheSelectionClearsItAndARecordWithoutTopicsIsSaid() {
        write([Self.record("hooks", topics: ["pre-commit"]), Self.record("old")])
        let model = model()
        model.show(.repo(path("old")))
        XCTAssertEqual(model.selectedRow?.name, "old")
        model.setTopic(.preCommit, on: true)
        XCTAssertEqual(names(model), ["hooks"])
        XCTAssertNil(model.selectedRow, "no command under the table for a row nobody can see")
        XCTAssertTrue(model.topicNote?.contains("1 recorded no topics") ?? false)
        // Asked for by name, a hidden repo turns the switches off rather than landing nowhere.
        model.show(.repo(path("old")))
        XCTAssertEqual(model.selectedRow?.name, "old")
        XCTAssertTrue(model.topics.isEmpty)
    }

    func testYoloForEveryRepositoryWritesTheRowsASwitchHides() {
        write([Self.record("hooks", topics: ["pre-commit"]), Self.record("plain", topics: [])])
        let model = model()
        model.show(.list)
        model.setTopic(.preCommit, on: true)
        model.setAllUnsafe(false)
        XCTAssertEqual(
            Set(PreferenceList.entries(HelperOverrideList.preferenceKey, in: defaults)),
            [path("hooks"), path("plain")]
        )
    }

    // MARK: - Tools column

    func testToolsIsOffForEveryRepoAndATickWritesThePath() {
        write([Self.record("alpha"), Self.record("beta")])
        let model = model()
        model.show(.list)
        XCTAssertEqual(model.listings.map(\.row.toolchain), [false, false])
        model.setToolchain(true, for: path("beta"))
        XCTAssertEqual(
            PreferenceList.entries(ToolchainRepoList.preferenceKey, in: defaults), [path("beta")]
        )
        XCTAssertEqual(model.listings.map(\.row.toolchain), [false, true])
        model.setToolchain(true, for: path("beta"))
        XCTAssertEqual(
            PreferenceList.entries(ToolchainRepoList.preferenceKey, in: defaults), [path("beta")],
            "ticking twice names it once"
        )
        model.setToolchain(false, for: path("beta"))
        XCTAssertNil(defaults.object(forKey: ToolchainRepoList.preferenceKey), "back to the default")
        XCTAssertEqual(model.listings.map(\.row.toolchain), [false, false])
    }

    func testAManagedToolsListIsReadOnly() {
        write([Self.record("alpha")])
        defaults.set([path("alpha")], forKey: ToolchainRepoList.preferenceKey)
        defaults.forced.insert(ToolchainRepoList.preferenceKey)
        let model = model()
        model.show(.list)
        XCTAssertEqual(model.listings.first?.row.toolchain, true)
        XCTAssertEqual(model.listings.first?.row.canToggleToolchain, false)
        XCTAssertTrue(model.noticeLines.contains { $0.contains(ToolchainRepoList.preferenceKey) })
    }

    // MARK: - Sorting

    func testRowsOpenSortedByNameAndAHeaderReSortsThem() {
        write([Self.record("beta", hours: 5), Self.record("alpha", hours: 9),
               Self.record("gamma", hours: 0.1)])
        let model = model()
        model.show(.list)
        XCTAssertEqual(names(model), ["alpha", "beta", "gamma"])
        model.sort(by: [RepositoryComparator(column: .upstream)])
        XCTAssertEqual(names(model), ["gamma", "beta", "alpha"], "freshest ask first, by meaning")
        model.sort(by: [RepositoryComparator(column: .upstream, order: .reverse)])
        XCTAssertEqual(names(model), ["alpha", "beta", "gamma"])
    }

    func testTheComparatorTheTableHoldsAgreesWithTheModelsSort() {
        write([Self.record("beta", local: "unpushed commits"), Self.record("alpha")])
        let model = model()
        model.show(.list)
        let comparator = RepositoryComparator(column: .localWork)
        let sorted = model.listings.sorted(using: comparator).map(\.row.name)
        model.sort(by: [comparator])
        XCTAssertEqual(sorted, names(model))
    }

    /// `work in submodules` is something deleting the checkout loses, known, not a value the
    /// app cannot rank: it sorts after uncommitted changes and before a stash.
    func testWorkInSubmodulesSortsAsKnownWork() {
        write([Self.record("alpha", local: "stash"), Self.record("beta", local: "work in submodules"),
               Self.record("gamma", local: "uncommitted changes"),
               Self.record("aardvark", local: "a value from a newer daemon")])
        let model = model()
        model.show(.list)
        model.sort(by: [RepositoryComparator(column: .localWork)])
        XCTAssertEqual(names(model), ["gamma", "beta", "alpha", "aardvark"])
    }

    // MARK: - Selection

    func testSelectionFollowsThePathAcrossAReloadThatMovesItsRow() {
        write([Self.record("beta"), Self.record("gamma")])
        let model = model()
        model.show(.repo(path("gamma")))
        XCTAssertEqual(model.selectedRow?.name, "gamma")
        // A new repo sorts in front, so the selected one moves down a row.
        write([Self.record("alpha"), Self.record("beta"), Self.record("gamma")])
        model.reloadIfChanged()
        XCTAssertEqual(model.selectedRow?.name, "gamma", "kept by path, never by index")
        model.sort(by: [RepositoryComparator(column: .name, order: .reverse)])
        XCTAssertEqual(model.selectedRow?.name, "gamma")
        XCTAssertEqual(model.scrollTarget?.id, path("gamma"), "a re-sort scrolls to the selection")
    }

    func testASelectedRepoThatLeavesTheReportSelectsNothing() {
        write([Self.record("beta"), Self.record("gamma")])
        let model = model()
        model.show(.repo(path("gamma")))
        write([Self.record("beta")])
        model.reloadIfChanged()
        XCTAssertNil(model.selectedRow, "not the repo that now sits in its place")
        XCTAssertNil(model.detail)
    }

    func testARepoNotInTheReportSelectsNothingAndSaysSoUntilTheOperatorMoves() {
        write([Self.record("beta")])
        let model = model()
        model.show(.repo("/Users/me/elsewhere/gone"))
        XCTAssertNil(model.selectedID)
        XCTAssertEqual(
            model.noticeLines,
            ["~/elsewhere/gone is not in the last git check's list, so nothing is selected."]
        )
        write([Self.record("alpha"), Self.record("beta")])
        model.reloadIfChanged()
        XCTAssertEqual(model.listings.count, 2, "the reload rebuilt")
        XCTAssertEqual(model.noticeLines.count, 1, "a reload is not the operator moving")
        model.select(path("beta"))
        XCTAssertEqual(model.noticeLines, [])
        model.show(.list)
        XCTAssertNil(model.selectedID, "the whole list selects nothing")
        XCTAssertEqual(model.scrollTarget?.id, path("alpha"), "and scrolls to the top")
    }

    func testEveryWayOfNotHavingATableIsOneNoticeLine() {
        let model = model()
        model.show(.list)
        XCTAssertEqual(model.noticeLines, [GitRepoLoad.missing.message!])
        XCTAssertTrue(model.listings.isEmpty)
    }

    // MARK: - Check

    func testUntickingWritesThePreferenceLogsAndRebuilds() {
        write([Self.record("beta")])
        let model = model(daemon: false)
        model.show(.list)
        model.setChecking(false, for: path("beta"))
        XCTAssertEqual(defaults.values[RepoIgnoreList.preferenceKey] as? [String], [path("beta")])
        XCTAssertEqual(
            logged.first, "Downtimer: GitIgnoreRepos: parking /Users/me/src/beta; 1 parked"
        )
        XCTAssertEqual(model.listings.first?.row.checked, false)
        XCTAssertEqual(model.listings.first?.row.state, RepositoryWording.state(
            Repos.parkedRecord, parkedInReport: false, checked: false
        ))
        model.setChecking(true, for: path("beta"))
        XCTAssertNil(defaults.values[RepoIgnoreList.preferenceKey], "the emptied list is removed")
        XCTAssertEqual(
            logged.last,
            "Downtimer: GitIgnoreRepos: checking /Users/me/src/beta; none parked, key removed"
        )
        XCTAssertEqual(model.listings.first?.row.checked, true)
    }

    // MARK: - config.json's layer

    private func writeConfig(_ json: String) {
        try? Data(json.utf8).write(to: configURL)
    }

    func testARepoConfigJSONParksShowsParkedWhileTheDomainSaysNothing() {
        write([Self.record("beta"), Self.record("gamma")])
        writeConfig("{\"git\":{\"ignore_repos\":[\"\(path("beta"))\"],"
            + "\"upstream_skip_repos\":\"\(path("gamma"))\"}}")
        let model = model(daemon: false)
        model.show(.list)
        let rows = Dictionary(uniqueKeysWithValues: model.listings.map { ($0.row.name, $0.row) })
        XCTAssertEqual(rows["beta"]?.checked, false, "dtconfig parks it from config.json")
        XCTAssertEqual(rows["gamma"]?.upstreamSkipped, true, "and skips its remote")
    }

    func testTheFirstParkCarriesConfigJSONsEntriesIntoTheDomain() {
        // The domain key replaces config.json's list whole, so a write of only the new entry
        // would unpark everything config.json named.
        write([Self.record("beta"), Self.record("gamma")])
        writeConfig("{\"git\":{\"ignore_repos\":[\"\(path("beta"))\"]}}")
        let model = model(daemon: false)
        model.show(.list)
        model.setChecking(false, for: path("gamma"))
        XCTAssertEqual(
            defaults.values[RepoIgnoreList.preferenceKey] as? [String], [path("beta"), path("gamma")]
        )
        XCTAssertEqual(model.listings.map(\.row.checked), [false, false])
        XCTAssertTrue(model.noticeLines.contains { $0.contains("replaces config.json") })
        // Ticking gamma again leaves exactly config.json's list, so the key goes and config.json
        // speaks again.
        model.setChecking(true, for: path("gamma"))
        XCTAssertNil(defaults.values[RepoIgnoreList.preferenceKey])
        XCTAssertEqual(model.listings.map(\.row.checked), [false, true])
    }

    func testTickingTheLastConfigJSONEntryWritesAnEmptyListRatherThanRemovingTheKey() {
        write([Self.record("beta")])
        writeConfig("{\"git\":{\"ignore_repos\":\"beta\"}}")
        let model = model(daemon: false)
        model.show(.list)
        XCTAssertEqual(model.listings[0].row.checked, false, "a bare string is one name entry")
        model.setChecking(true, for: path("beta"))
        XCTAssertEqual(defaults.values[RepoIgnoreList.preferenceKey] as? [String], [],
                       "removed, the key would let config.json park it again")
        XCTAssertEqual(model.listings[0].row.checked, true)
    }

    func testAnUnreadableConfigJSONRefusesAWriteTheDomainWouldNotOutrank() {
        write([Self.record("beta")])
        writeConfig("{not json")
        let model = model(daemon: false)
        model.show(.list)
        XCTAssertTrue(model.noticeLines.contains { $0.hasPrefix("config.json could not be read") })
        model.setChecking(false, for: path("beta"))
        XCTAssertNil(defaults.values[RepoIgnoreList.preferenceKey], "nothing written")
        XCTAssertEqual(model.listings[0].row.checked, true, "the box is put back")
        defaults.values[RepoIgnoreList.preferenceKey] = [path("beta")]
        model.setChecking(true, for: path("beta"))
        // With the key set, config.json decides nothing, so the write goes ahead - and it stays
        // in the domain: removing the key would hand the list to the unreadable config.json.
        XCTAssertEqual(defaults.values[RepoIgnoreList.preferenceKey] as? [String], [])
    }

    func testEmptyingTheDomainListOverAnUnreadableConfigStoresTheEmptyList() {
        let store = LayoutPreferences()
        store.values[RepoIgnoreList.preferenceKey] = ["/Users/me/src/beta"]
        let written = RepoIgnoreList.set(
            checking: true, for: "/Users/me/src/beta", in: store, config: .unreadable
        )
        XCTAssertEqual(written, .stored([]))
        XCTAssertEqual(store.values[RepoIgnoreList.preferenceKey] as? [String], [])
        // A config.json that was read and lists nothing still gets the key back out.
        store.values[RepoIgnoreList.preferenceKey] = ["/Users/me/src/beta"]
        let readable = RepoIgnoreList.set(
            checking: true, for: "/Users/me/src/beta", in: store, config: .loaded([:])
        )
        XCTAssertEqual(readable, .removed)
        XCTAssertNil(store.values[RepoIgnoreList.preferenceKey])
    }

    func testAManagedListRefusesTheClickAndSaysWhy() {
        final class Forced: PreferenceStore {
            var writes = 0
            func object(forKey defaultName: String) -> Any? { nil }
            func set(_ value: Any?, forKey defaultName: String) { writes += 1 }
            func removeObject(forKey defaultName: String) { writes += 1 }
            func objectIsForced(forKey key: String) -> Bool { key == RepoIgnoreList.preferenceKey }
        }
        write([Self.record("beta")])
        let store = Forced()
        let model = model(defaults: store)
        model.show(.list)
        let row = model.listings[0].row
        XCTAssertFalse(row.canToggle)
        XCTAssertEqual(model.checkHelp(for: row), "Set by a managed profile")
        XCTAssertTrue(
            model.noticeLines.contains { $0.contains("managed profile (GitIgnoreRepos)") }
        )
        model.setChecking(false, for: row.path)
        XCTAssertEqual(store.writes, 0)
        XCTAssertEqual(
            logged,
            ["Downtimer: GitIgnoreRepos: refused for /Users/me/src/beta: the key is managed"]
        )
        XCTAssertEqual(model.listings[0].row.checked, true, "the box is put back to the truth")
        XCTAssertTrue(started.isEmpty)
    }

    // MARK: - Location

    /// A click shows the checkout in Finder; an Option-click opens Terminal in it; a record
    /// without a path does neither.
    func testALocationClickRevealsAndAnOptionClickOpensTerminal() {
        var revealed: [String] = []
        var opened: [String] = []
        var environment = RepositoriesModel.Environment(
            defaults: defaults, home: "/Users/me", reportURL: reportURL, configURL: configURL
        )
        environment.revealInFinder = { revealed.append($0) }
        environment.openInTerminal = { opened.append($0) }
        let model = RepositoriesModel(environment: environment)
        model.openLocation("/Users/me/src/beta", inTerminal: false)
        model.openLocation("/Users/me/src/gamma", inTerminal: true)
        model.openLocation("", inTerminal: true)
        XCTAssertEqual(revealed, ["/Users/me/src/beta"])
        XCTAssertEqual(opened, ["/Users/me/src/gamma"])
    }

    /// YOLO's warning names the risk and links Git's own statement of it.
    func testTheYoloWarningLinksGitsSecurityNote() {
        XCTAssertEqual(RepositoriesModel.yoloSecurityURL.absoluteString, "https://git-scm.com/docs/git#_security")
        XCTAssertTrue(RepositoriesModel.yoloWarning.contains("do not trust"))
        XCTAssertEqual(RepositoryColumn.unsafe.title, "YOLO")
    }

    // MARK: - Unsafe

    func testEveryRepoIsUnsafeUntilUntickedAndUntickingWritesOnlyTheException() {
        write([Self.record("beta"), Self.record("gamma")])
        let model = model(daemon: false)
        model.show(.list)
        XCTAssertEqual(model.listings.map(\.row.unsafe), [true, true], "today's behavior")
        XCTAssertEqual(model.allUnsafe, true)
        model.setUnsafe(false, for: path("gamma"))
        XCTAssertEqual(
            defaults.values[HelperOverrideList.preferenceKey] as? [String], [path("gamma")]
        )
        XCTAssertEqual(
            logged.last,
            "Downtimer: GitOverrideRepoHelpers: overriding helpers for /Users/me/src/gamma; "
                + "1 overridden"
        )
        XCTAssertEqual(model.listings.map(\.row.unsafe), [true, false])
        XCTAssertEqual(model.listings.map(\.row.checked), [true, true], "Check is untouched")
        XCTAssertNil(model.allUnsafe, "a mix draws the header control as mixed")
        XCTAssertTrue(started.isEmpty, "nothing is re-checked")
        model.setUnsafe(true, for: path("gamma"))
        XCTAssertNil(defaults.values[HelperOverrideList.preferenceKey])
        XCTAssertEqual(model.allUnsafe, true)
    }

    /// Essentials leaves `GitOverrideRepoHelpers` open, so under the shipped key set the
    /// column keeps the operator's list and takes clicks.
    func testEssentialsLeavesTheYoloColumnOpen() throws {
        write([Self.record("beta"), Self.record("gamma")])
        defaults.values[HelperOverrideList.preferenceKey] = [path("gamma")]
        let quoted = LayoutFixtures.essentialsKeys.map { "\"\($0)\"" }.joined(separator: ",")
        let encoded = """
            {"schema":1,"generated_utc":"2026-11-20T00:00:00Z","preferences_domain":"d",
             "preferences_backend":"b","essentials_values":4,"essentials_keys":[\(quoted)],
             "tools":[]}
            """
        try Data(encoded.utf8).write(to: directory.appendingPathComponent("dependencies.json"))
        let model = model(daemon: false)
        model.show(.list)
        XCTAssertFalse(model.helpersFixed)
        XCTAssertEqual(model.listings.map(\.row.unsafe), [true, false])
        XCTAssertEqual(model.listings.map(\.row.canToggleUnsafe), [true, true])
        XCTAssertFalse(model.noticeLines.contains(RepositoriesModel.yoloFixedNote))
        model.setUnsafe(true, for: path("gamma"))
        XCTAssertNil(defaults.values[HelperOverrideList.preferenceKey], "the edit is written")
    }

    /// The mechanism, not the shipped key set: a table that lists `GitOverrideRepoHelpers`
    /// fixes the column, every repo ticked, no click, and says why. A profile forcing the key
    /// still wins over Essentials.
    func testAnEssentialsTableListingTheHelpersKeyFixesTheYoloColumn() throws {
        write([Self.record("beta"), Self.record("gamma")])
        defaults.values[HelperOverrideList.preferenceKey] = [path("gamma")]
        let manifest = LayoutFixtures.manifest(essentialsKeys: LayoutFixtures.essentialsKeys)
        let encoded = """
            {"schema":1,"generated_utc":"\(manifest.generatedUTC)","preferences_domain":"d",
             "preferences_backend":"b","essentials_values":4,
             "essentials_keys":["AutopkgCacheDir","GitOverrideRepoHelpers"],"tools":[]}
            """
        try Data(encoded.utf8).write(to: directory.appendingPathComponent("dependencies.json"))
        let model = model(daemon: false)
        model.show(.list)
        XCTAssertTrue(model.helpersFixed)
        XCTAssertEqual(model.listings.map(\.row.unsafe), [true, true], "the daemon reads none")
        XCTAssertEqual(model.listings.map(\.row.canToggleUnsafe), [false, false])
        XCTAssertFalse(model.canToggleAllUnsafe)
        XCTAssertTrue(model.noticeLines.contains(RepositoriesModel.yoloFixedNote), "\(model.noticeLines)")
        XCTAssertEqual(model.unsafeHelp(for: model.listings[0].row), EssentialsModel.fixedNote)
        model.setAllUnsafe(false)
        XCTAssertEqual(
            defaults.values[HelperOverrideList.preferenceKey] as? [String], [path("gamma")],
            "nothing written"
        )
        XCTAssertEqual(
            logged.last,
            "Downtimer: GitOverrideRepoHelpers: refused for 2 repos: Essentials settings fix it"
        )

        defaults.values[EssentialsModel.preferenceKey] = false
        let off = self.model(daemon: false)
        off.show(.list)
        XCTAssertFalse(off.helpersFixed, "off honors the list")
        XCTAssertEqual(off.listings.map(\.row.unsafe), [true, false])
    }

    func testTheHeaderControlWritesTheWholeListInOneChange() {
        write([Self.record("beta"), Self.record("gamma")])
        let model = model(daemon: false)
        model.show(.list)
        model.setAllUnsafe(false)
        XCTAssertEqual(
            defaults.values[HelperOverrideList.preferenceKey] as? [String],
            [path("beta"), path("gamma")]
        )
        XCTAssertEqual(logged.count, 1, "one write, one log line")
        XCTAssertEqual(
            logged.last,
            "Downtimer: GitOverrideRepoHelpers: overriding helpers for 2 repos; 2 overridden"
        )
        XCTAssertEqual(model.allUnsafe, false)
        model.setAllUnsafe(true)
        XCTAssertNil(defaults.values[HelperOverrideList.preferenceKey])
        XCTAssertEqual(model.listings.map(\.row.unsafe), [true, true])
    }

    func testTheUnsafeColumnSaysWhatEachStateRuns() {
        write([Self.record("beta")])
        let model = model(daemon: false)
        model.show(.list)
        let help = model.unsafeHelp(for: model.listings[0].row)
        XCTAssertEqual(help, RepositoriesModel.unsafeExplanation)
        XCTAssertTrue(help.contains("own login helper run"), help)
        XCTAssertTrue(help.contains("only your global and system helpers"), help)
        XCTAssertTrue(help.contains("\"not asked\""), help)
    }

    func testAManagedOverrideListRefusesBothControlsAndSaysWhy() {
        final class Forced: PreferenceStore {
            var writes = 0
            func object(forKey defaultName: String) -> Any? { nil }
            func set(_ value: Any?, forKey defaultName: String) { writes += 1 }
            func removeObject(forKey defaultName: String) { writes += 1 }
            func objectIsForced(forKey key: String) -> Bool {
                key == HelperOverrideList.preferenceKey
            }
        }
        write([Self.record("beta")])
        let store = Forced()
        let model = model(defaults: store, daemon: false)
        model.show(.list)
        let row = model.listings[0].row
        XCTAssertFalse(row.canToggleUnsafe)
        XCTAssertTrue(row.canToggle, "Check has its own key and stays writable")
        XCTAssertFalse(model.canToggleAllUnsafe)
        XCTAssertEqual(model.unsafeHelp(for: row), "Set by a managed profile")
        XCTAssertTrue(
            model.noticeLines.contains { $0.contains("managed profile (GitOverrideRepoHelpers)") }
        )
        model.setUnsafe(false, for: row.path)
        model.setAllUnsafe(false)
        XCTAssertEqual(store.writes, 0)
        XCTAssertEqual(logged, [
            "Downtimer: GitOverrideRepoHelpers: refused for /Users/me/src/beta: the key is managed",
            "Downtimer: GitOverrideRepoHelpers: refused for 1 repo: the key is managed",
        ])
        XCTAssertEqual(model.listings[0].row.unsafe, true, "the box is put back to the truth")
    }

    func testConfigJSONsOverrideListShowsAndTheDomainSaysItReplacesIt() {
        write([Self.record("beta"), Self.record("gamma")])
        writeConfig("{\"git\":{\"override_repo_helpers\":[\"\(path("beta"))\"]}}")
        let model = model(daemon: false)
        model.show(.list)
        XCTAssertEqual(model.listings.map(\.row.unsafe), [false, true])
        model.setUnsafe(false, for: path("gamma"))
        XCTAssertEqual(
            defaults.values[HelperOverrideList.preferenceKey] as? [String],
            [path("beta"), path("gamma")]
        )
        XCTAssertTrue(
            model.noticeLines.contains { $0.contains("replaces config.json's git.override") }
        )
    }

    // MARK: - The park re-check

    func testParkingReChecksEachListingCategoryOneProcessAtATime() async {
        write([Self.record("beta"), Self.record("gamma")])
        findings = findingsListing([
            ("git-repos", path("beta")), ("reference-clones", path("beta")),
            ("git-repos", path("gamma")),
        ])
        let model = model()
        model.show(.list)
        model.setChecking(false, for: path("beta"))
        model.setChecking(false, for: path("gamma"))
        XCTAssertEqual(started.count, 1, "the second park waits for the first")
        XCTAssertEqual(started[0].arguments, [
            "/fixture/resolutions.py", "--recheck", "git-repos", "--path", path("beta"),
            "--outcome-json",
        ])
        XCTAssertEqual(
            model.noticeLines.last, "Parked beta: re-checking git-repos, reference-clones…"
        )
        let clear = RecheckRun(output: "", exitStatus: 0, signaled: false, drained: true,
                               stoppedAfter: nil)
        started[0].finish(clear)
        await settle { started.count == 2 }
        XCTAssertEqual(started[1].arguments[2], "reference-clones")
        started[1].finish(RecheckRun(output: "", exitStatus: 2, signaled: false, drained: true,
                                     stoppedAfter: nil))
        await settle { started.count == 3 }
        XCTAssertEqual(started[2].arguments[4], path("gamma"), "then the next parked repo")
        XCTAssertTrue(model.parkRunning)
        XCTAssertTrue(logged.contains {
            $0.hasPrefix("Downtimer: park recheck git-repos /Users/me/src/beta: cleared - ")
        })
        started[2].finish(clear)
        await settle { !model.parkRunning }
        XCTAssertEqual(
            model.noticeLines.last,
            "Parked gamma: re-checked git-repos, and no finding lists it now."
        )
    }

    func testAParkNoFindingListsAndAMissingDaemonAreBothSaid() {
        write([Self.record("beta")])
        let quiet = model()
        quiet.show(.list)
        quiet.setChecking(false, for: path("beta"))
        XCTAssertEqual(quiet.noticeLines.last,
                       "Parked beta: no finding listed it, so there was nothing to re-check.")
        defaults = LayoutPreferences()
        findings = findingsListing([("git-repos", path("beta"))])
        let missing = model(daemon: false)
        missing.show(.list)
        missing.setChecking(false, for: path("beta"))
        let said = missing.noticeLines.last ?? ""
        XCTAssertTrue(said.hasPrefix("Parked beta, but resolutions.py"), said)
        XCTAssertTrue(started.isEmpty)
    }

    func testTickingAgainRunsNothing() {
        write([Self.record("beta")])
        defaults.values[RepoIgnoreList.preferenceKey] = [path("beta")]
        findings = findingsListing([("git-repos", path("beta"))])
        let model = model()
        model.show(.list)
        model.setChecking(true, for: path("beta"))
        XCTAssertTrue(started.isEmpty)
    }

    // MARK: - Reloading and copying

    func testAReloadWithNothingChangedRebuildsNothing() {
        write([Self.record("beta", hours: 1)])
        let model = model()
        model.show(.list)
        let before = model.listings[0].row.upstream
        now = now.addingTimeInterval(7_200)
        model.reloadIfChanged()
        XCTAssertEqual(model.listings[0].row.upstream, before, "same bytes, same lists: skipped")
        defaults.values[UpstreamSkipList.preferenceKey] = ["/Users/me/src/other"]
        model.reloadIfChanged()
        XCTAssertNotEqual(model.listings[0].row.upstream, before, "the skip list moved")
    }

    func testCopyTakesTheRecordsCommandAndSaysCopied() {
        write([Self.record("beta")])
        let model = model()
        model.show(.repo(path("beta")))
        XCTAssertNil(model.detail?.statusCommand, "no status command means no status row")
        model.copy(.status)
        XCTAssertTrue(copiedText.isEmpty)
        model.copy(.removal)
        XCTAssertEqual(copiedText, ["rm -rf /Users/me/src/beta"])
        XCTAssertEqual(model.copied, .removal)
        model.select(nil)
        XCTAssertNil(model.copied, "a new selection shows Copy again")
    }

    private func writeWalks(_ walks: String) {
        let json = "{\"schema\":1,\"walks\":{\(walks)}}"
        try? Data(json.utf8).write(to: directory.appendingPathComponent("submodule-walks.json"))
    }

    /// A reference-clones Re-check found work after the light's clean walk, and git-repos.json,
    /// which a Re-check does not rewrite, still held `rm -rf` for the whole checkout.
    func testARecheckWalkThatFoundWorkWithholdsRemoveFromDisk() {
        let walked = ",\"submodule_walked_utc\":\"2026-11-19T23:00:00Z\""
        write([Self.record("beta") + walked, Self.record("gamma") + walked])
        writeWalks(
            "\"/Users/me/src/beta\":{\"walked_utc\":\"2026-11-19T23:30:00Z\","
                + "\"submodule_local_work\":[\"vendor (untracked files)\"]},"
                + "\"/Users/me/src/gamma\":{\"walked_utc\":\"2026-11-19T22:00:00Z\","
                + "\"submodule_local_work\":[\"vendor (untracked files)\"]}"
        )
        let model = model()
        model.show(.repo(path("beta")))
        XCTAssertNil(model.detail?.removalCommand)
        XCTAssertTrue(
            model.detail?.lines.contains { $0.contains("vendor (untracked files)") } ?? false,
            "\(model.detail?.lines ?? [])"
        )
        model.copy(.removal)
        XCTAssertTrue(copiedText.isEmpty)
        // A walk older than the light's own was read again by the light, which found nothing.
        model.show(.repo(path("gamma")))
        XCTAssertEqual(model.detail?.removalCommand, "rm -rf /Users/me/src/gamma")
    }

    func testAVetoSavedAfterTheTabOpenedIsReadOnTheNextReload() {
        write([Self.record("beta") + ",\"submodule_walked_utc\":\"2026-11-19T23:00:00Z\""])
        let model = model()
        model.show(.repo(path("beta")))
        XCTAssertNotNil(model.detail?.removalCommand)
        writeWalks(
            "\"/Users/me/src/beta\":{\"walked_utc\":\"2026-11-19T23:00:00Z\","
                + "\"submodule_local_work\":null}"
        )
        model.reloadIfChanged()
        XCTAssertNil(model.detail?.removalCommand, "same second, unread: withheld")
    }
}

private enum Repos {
    static let parkedRecord: GitRepoRecord = try! JSONDecoder().decode(
        GitRepoRecord.self, from: Data("{\"remediation_class\":\"clean\"}".utf8)
    )
}
