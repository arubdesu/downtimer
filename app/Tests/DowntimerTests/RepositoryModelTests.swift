import XCTest

@testable import Downtimer

/// Builds git-repos.json the way the daemon writes it, so each test reads as the contract.
private enum Repos {
    static let home = "/Users/me"

    static func record(_ fields: String) -> GitRepoRecord {
        // A fixture that does not decode is a broken test, not a case to handle.
        try! JSONDecoder().decode(GitRepoRecord.self, from: Data("{\(fields)}".utf8))
    }

    static func report(
        _ records: [String], parked: [String]? = nil, generated: String = "2026-10-07T12:00:00Z"
    ) -> GitRepoReport {
        let body = records.map { "{\($0)}" }.joined(separator: ",")
        // Absent unless given, as an older daemon writes it.
        let parkedKey = parked.map { list in
            ",\"parked\":[" + list.map { "{\($0)}" }.joined(separator: ",") + "]"
        } ?? ""
        let json = "{\"schema\":2,\"generated_utc\":\"\(generated)\",\"repos\":[\(body)]"
            + parkedKey + "}"
        guard case .loaded(let report) = GitRepoReport.decode(Data(json.utf8)) else {
            fatalError("fixture did not load: \(json)")
        }
        return report
    }

    static func rows(
        _ records: [String], parked: [String]? = nil, ignoreList: [String] = [],
        skipList: [String] = [], managed: Bool = false
    ) -> [RepositoryRow] {
        RepositoryRow.rows(
            from: report(records, parked: parked), ignoreList: ignoreList, skipList: skipList,
            managed: managed, home: home,
            now: ISO8601DateFormatter().date(from: "2026-10-07T12:00:00Z")!
        )
    }

    static let full = """
        "name":"downtimer","path":"/Users/me/Documents/GitHub/downtimer","branch":"main",
        "is_recipe_repo":false,"remediation_class":"upstream_declined",
        "upstream_state":"declined","upstream_age_hours":null,
        "upstream_skip_reason":"declined_by_operator","upstream_skip_detail":"your choice",
        "local_work":"stash","local_work_detail":["2 stash entries","last stashed 3d ago"],
        "status_command":"git -C '/Users/me/Documents/GitHub/downtimer' status",
        "removal_command":"rm -rf -- '/Users/me/Documents/GitHub/downtimer'"
        """
}

/// Decoding, including every record an older daemon could have written.
final class GitRepoDecodingTests: XCTestCase {
    func testAFullRecordDecodesEveryField() {
        let record = Repos.record(Repos.full)
        XCTAssertEqual(record.name, "downtimer")
        XCTAssertEqual(record.path, "/Users/me/Documents/GitHub/downtimer")
        XCTAssertEqual(record.branch, "main")
        XCTAssertEqual(record.isRecipeRepo, false)
        XCTAssertEqual(record.remediationClass, "upstream_declined")
        XCTAssertEqual(record.upstreamState, "declined")
        XCTAssertNil(record.upstreamAgeHours, "null is a number nobody measured")
        XCTAssertEqual(record.upstreamSkipReason, "declined_by_operator")
        XCTAssertEqual(record.upstreamSkipDetail, "your choice")
        XCTAssertEqual(record.localWork, "stash")
        XCTAssertEqual(record.localWorkDetail, ["2 stash entries", "last stashed 3d ago"])
        XCTAssertEqual(record.statusCommand, "git -C '/Users/me/Documents/GitHub/downtimer' status")
        XCTAssertEqual(record.removalCommand, "rm -rf -- '/Users/me/Documents/GitHub/downtimer'")
    }

    func testARecordFromBeforeTheNewFieldsReadsAsUnknownRatherThanNone() {
        // The installed daemon may predate local_work. Absent must never become "none": that is
        // the value that invites deleting a checkout.
        let rows = Repos.rows([
            "\"name\":\"old\",\"path\":\"/Users/me/src/old\",\"branch\":\"main\","
                + "\"remediation_class\":\"clean\"",
        ])
        XCTAssertEqual(rows.first?.localWork, "unknown")
        XCTAssertEqual(rows.first?.upstream, "unknown")
        XCTAssertEqual(rows.first?.state, "clean")
        let detail = RepositoryDetail(rows[0], home: Repos.home)
        XCTAssertNil(detail.statusCommand, "no command to show means no button to press")
        XCTAssertNil(detail.removalCommand)
    }

    func testAFieldOfTheWrongTypeReadsAsAbsentRatherThanFailingTheTable() {
        let record = Repos.record(
            "\"name\":\"odd\",\"path\":\"/x/odd\",\"local_work\":3,\"local_work_detail\":\"x\""
        )
        XCTAssertEqual(record.name, "odd", "one bad field does not cost the others")
        XCTAssertNil(record.localWork)
        XCTAssertEqual(RepositoryWording.localWork(record.localWork), "unknown")
        XCTAssertNil(record.localWorkDetail)
    }

    func testAnEmptyLocalWorkIsUnknownToo() {
        XCTAssertEqual(RepositoryWording.localWork(""), "unknown")
        XCTAssertEqual(RepositoryWording.localWork("none"), "none")
    }

    func testAnUnknownClassIsShownAsWrittenRatherThanDropped() {
        let rows = Repos.rows([
            "\"name\":\"n\",\"path\":\"/x/n\",\"remediation_class\":\"brand_new\"",
        ])
        XCTAssertEqual(rows.count, 1, "the row is kept")
        XCTAssertEqual(rows.first?.state, "brand_new")
    }

    /// Schema 1 records were written by a build whose saved `removal_command` could lose work
    /// in a submodule or a retired git dir, so they are refused rather than offered to copy.
    func testOnlySchemaTwoIsRead() {
        let three = GitRepoReport.decode(Data("{\"schema\":3,\"repos\":[]}".utf8))
        XCTAssertEqual(three, .unsupportedSchema(3))
        let none = GitRepoReport.decode(Data("{\"repos\":[]}".utf8))
        XCTAssertEqual(none, .unsupportedSchema(nil))
        let older = "{\"schema\":1,\"repos\":[{\"name\":\"n\",\"path\":\"/x/n\","
            + "\"removal_command\":\"rm -rf /x/n\"}]}"
        XCTAssertEqual(GitRepoReport.decode(Data(older.utf8)), .unsupportedSchema(1))
        let two = GitRepoReport.decode(Data("{\"schema\":2,\"repos\":[]}".utf8))
        guard case .loaded(let report) = two else { return XCTFail("schema 2 must load") }
        XCTAssertEqual(report.repos, [])
    }

    func testEveryWayOfNotHavingATableSaysSoInOneLine() {
        let cases: [GitRepoLoad] = [
            .missing, .unsupportedSchema(2), .unsupportedSchema(nil),
            GitRepoReport.decode(Data("{ not json".utf8)),
            GitRepoReport.decode(Data("{\"schema\":2}".utf8)),
        ]
        for load in cases {
            guard let message = load.message else { return XCTFail("\(load) has no message") }
            XCTAssertFalse(message.contains("\n"), "one line: \(message)")
            XCTAssertTrue(message.contains("git-repos.json"), message)
        }
        XCTAssertNil(GitRepoLoad.loaded(Repos.report([])).message, "a table needs no message")
    }

    func testAFileThatIsNotThereIsMissingRatherThanUnreadable() {
        let nowhere = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("downtimer-absent-\(UUID().uuidString).json")
        XCTAssertEqual(GitRepoReport.load(from: nowhere), .missing)
    }
}

/// A preference domain that lives in memory and nowhere else.
///
/// Not `UserDefaults(suiteName:)`: emptying one with `removePersistentDomain` in tearDown still
/// leaves its plist in `~/Library/Preferences`, so every run of this file left eleven behind.
private final class MemoryPreferences: PreferenceStore {
    var values: [String: Any] = [:]
    var forced: Set<String> = []

    func object(forKey defaultName: String) -> Any? { values[defaultName] }
    func set(_ value: Any?, forKey defaultName: String) { values[defaultName] = value }
    func removeObject(forKey defaultName: String) { values.removeValue(forKey: defaultName) }
    func objectIsForced(forKey key: String) -> Bool { forced.contains(key) }
}

/// `GitIgnoreRepos`, which the *Check* box writes, against an in-memory store.
final class RepoIgnoreListTests: XCTestCase {
    private var defaults = MemoryPreferences()
    private var directory = ""
    private let key = RepoIgnoreList.preferenceKey

    override func setUp() {
        defaults = MemoryPreferences()
        directory = NSTemporaryDirectory() + "downtimer-ignore-" + UUID().uuidString
        try? FileManager.default.createDirectory(
            atPath: directory, withIntermediateDirectories: true
        )
    }

    override func tearDown() {
        try? FileManager.default.removeItem(atPath: directory)
    }

    func testUntickingAppendsThePathExactlyAsTheRecordSpellsIt() {
        let outcome = RepoIgnoreList.set(checking: false, for: "/Users/me/src/repo/", in: defaults)
        XCTAssertEqual(outcome, .stored(["/Users/me/src/repo/"]))
        XCTAssertEqual(defaults.values[key] as? [String], ["/Users/me/src/repo/"])
    }

    func testUntickingTheSamePlaceTwiceStoresItOnce() {
        RepoIgnoreList.set(checking: false, for: "/Users/me/src/repo", in: defaults)
        RepoIgnoreList.set(checking: false, for: "/Users/me/src/repo/", in: defaults)
        XCTAssertEqual(defaults.values[key] as? [String], ["/Users/me/src/repo"])
    }

    func testAPathEntryParksOneRepoAndNotItsNamesakeInAnotherRoot() {
        // Why the tab writes paths: two checkouts sharing a folder name park one at a time.
        let list = ["/Users/me/one/project"]
        XCTAssertTrue(RepoIgnoreList.parks("/Users/me/one/project", in: list))
        XCTAssertFalse(RepoIgnoreList.parks("/Users/me/two/project", in: list))
    }

    func testATildePathEntryIsExpandedBeforeItIsCompared() {
        let name = "downtimer-ignore-\(UUID().uuidString)"
        let list = ["~/\(name)/"]
        XCTAssertTrue(RepoIgnoreList.parks(NSHomeDirectory() + "/" + name, in: list))
        XCTAssertFalse(RepoIgnoreList.parks("/opt/" + name, in: list))
    }

    func testANameEntryParksEveryRepoOfThatNameIgnoringCase() {
        // How the setting was written before the tab could write it, and still honored.
        let list = ["Project"]
        XCTAssertTrue(RepoIgnoreList.parks("/Users/me/one/project", in: list))
        XCTAssertTrue(RepoIgnoreList.parks("/Users/me/two/PROJECT/", in: list))
        XCTAssertFalse(RepoIgnoreList.parks("/Users/me/one/projects", in: list))
        XCTAssertFalse(RepoIgnoreList.parks("", in: list), "no path, nothing parked")
    }

    func testTickingRemovesEveryEntryThatNamesTheRepo() {
        // A name entry and a hand-written tilde path beside the record's spelling: leaving
        // either would draw a ticked box over a repo the light still skips.
        let name = "downtimer-ignore-\(UUID().uuidString)"
        let absolute = NSHomeDirectory() + "/" + name
        defaults.set(["~/\(name)/", name.uppercased(), absolute, "/opt/elsewhere", "other"],
                     forKey: key)
        let outcome = RepoIgnoreList.set(checking: true, for: absolute, in: defaults)
        XCTAssertEqual(outcome, .stored(["/opt/elsewhere", "other"]))
    }

    func testTheLastEntryRemovedRemovesTheKeyRatherThanWritingAnEmptyList() {
        RepoIgnoreList.set(checking: false, for: "/Users/me/src/repo", in: defaults)
        let outcome = RepoIgnoreList.set(checking: true, for: "/Users/me/src/repo", in: defaults)
        XCTAssertEqual(outcome, .removed)
        XCTAssertNil(defaults.values[key], "an empty array is still a value")
    }

    func testASymlinkedSpellingIsTheSameRepo() throws {
        let real = directory + "/real"
        try FileManager.default.createDirectory(
            atPath: real + "/repo", withIntermediateDirectories: true
        )
        try FileManager.default.createSymbolicLink(
            atPath: directory + "/link", withDestinationPath: real
        )
        RepoIgnoreList.set(checking: false, for: directory + "/link/repo", in: defaults)
        let stored = RepoIgnoreList.entries(in: defaults)
        XCTAssertEqual(stored, [directory + "/link/repo"], "stored as spelled, not resolved")
        XCTAssertTrue(RepoIgnoreList.parks(real + "/repo", in: stored))
        let outcome = RepoIgnoreList.set(checking: true, for: real + "/repo/", in: defaults)
        XCTAssertEqual(outcome, .removed)
    }

    func testARecordWithNoPathWritesNothing() {
        XCTAssertEqual(RepoIgnoreList.set(checking: false, for: "", in: defaults), .refusedNoPath)
        XCTAssertNil(defaults.values[key])
    }

    func testAManagedListIsNeverWritten() {
        // A profile's value resolves first, so a write would succeed and change nothing.
        defaults.values[key] = ["/Users/me/src/one"]
        defaults.forced = [key]
        let outcome = RepoIgnoreList.set(checking: true, for: "/Users/me/src/one", in: defaults)
        XCTAssertEqual(outcome, .refusedManaged)
        XCTAssertEqual(defaults.values[key] as? [String], ["/Users/me/src/one"])
        XCTAssertTrue(RepoIgnoreList.isManaged(in: defaults))
    }

    func testItReadsTheListAsTheDaemonDoes() {
        // `parked_matcher` takes a bare string as one entry and drops blanks and non-strings.
        defaults.set("project", forKey: key)
        XCTAssertEqual(RepoIgnoreList.entries(in: defaults), ["project"])
        defaults.set(["", "  ", "/Users/me/src/two", 7], forKey: key)
        XCTAssertEqual(RepoIgnoreList.entries(in: defaults), ["/Users/me/src/two"])
    }

    func testTheTabNeverWritesTheUpstreamSkipList() {
        defaults.set(["/Users/me/src/one"], forKey: UpstreamSkipList.preferenceKey)
        RepoIgnoreList.set(checking: false, for: "/Users/me/src/one", in: defaults)
        RepoIgnoreList.set(checking: true, for: "/Users/me/src/one", in: defaults)
        XCTAssertEqual(
            defaults.values[UpstreamSkipList.preferenceKey] as? [String], ["/Users/me/src/one"]
        )
    }
}

/// `GitUpstreamSkipRepos`, read-only here: set from the command line, shown in the table.
final class UpstreamSkipListTests: XCTestCase {
    private let key = UpstreamSkipList.preferenceKey

    func testNormalizingExpandsTheTildeAndDropsTheTrailingSlash() {
        let normalized = UpstreamSkipList.normalized("~/downtimer-nowhere/")
        XCTAssertFalse(normalized.contains("~"), normalized)
        XCTAssertFalse(normalized.hasSuffix("/"), normalized)
        XCTAssertTrue(normalized.hasSuffix("/downtimer-nowhere"), normalized)
        XCTAssertEqual(UpstreamSkipList.normalized("/"), "/", "the root is not trimmed to nothing")
    }

    func testItReadsTheListAsTheDaemonDoes() {
        // `upstream_skip_repos` takes a bare string as one path and drops blank entries; reading
        // either differently would show a repo asked that the daemon is skipping.
        let defaults = MemoryPreferences()
        defaults.set("/Users/me/src/one", forKey: key)
        XCTAssertEqual(UpstreamSkipList.entries(in: defaults), ["/Users/me/src/one"])
        defaults.set(["", "  ", "/Users/me/src/two", 7], forKey: key)
        XCTAssertEqual(UpstreamSkipList.entries(in: defaults), ["/Users/me/src/two"])
        XCTAssertEqual(UpstreamSkipList.normalized(""), "", "not the working directory")
    }
}

/// `GitOverrideRepoHelpers`, which the *Unsafe* box and its header control write: the
/// exceptions, so an empty list is every repo unsafe.
final class HelperOverrideListTests: XCTestCase {
    private var defaults = MemoryPreferences()
    private let key = HelperOverrideList.preferenceKey
    private let one = "/Users/me/src/one"
    private let two = "/Users/me/src/two"

    override func setUp() {
        defaults = MemoryPreferences()
    }

    func testTheKeyIsTheOneTheDaemonMaps() {
        // dtconfig.PREFERENCE_KEY_MAP maps this name onto git.override_repo_helpers.
        XCTAssertEqual(key, "GitOverrideRepoHelpers")
        XCTAssertEqual(HelperOverrideList.configKey, "override_repo_helpers")
    }

    func testUntickingAppendsThePathAndTickingRemovesIt() {
        XCTAssertEqual(
            HelperOverrideList.set(unsafe: false, for: [one], in: defaults), .stored([one])
        )
        XCTAssertEqual(
            HelperOverrideList.set(unsafe: false, for: [one + "/"], in: defaults), .stored([one]),
            "a second spelling of one repo is not a second entry"
        )
        XCTAssertEqual(HelperOverrideList.set(unsafe: true, for: [one], in: defaults), .removed)
        XCTAssertNil(defaults.values[key], "every repo unsafe again leaves no key behind")
    }

    func testEveryRepoAtOnceIsOneWrite() {
        final class Counting: PreferenceStore {
            var values: [String: Any] = [:]
            var writes = 0
            func object(forKey defaultName: String) -> Any? { values[defaultName] }
            func set(_ value: Any?, forKey defaultName: String) {
                writes += 1
                values[defaultName] = value
            }
            func removeObject(forKey defaultName: String) {
                writes += 1
                values.removeValue(forKey: defaultName)
            }
            func objectIsForced(forKey key: String) -> Bool { false }
        }
        let store = Counting()
        HelperOverrideList.set(unsafe: false, for: [one, "", two], in: store)
        XCTAssertEqual(store.values[key] as? [String], [one, two], "the empty path is skipped")
        XCTAssertEqual(store.writes, 1)
        HelperOverrideList.set(unsafe: true, for: [one, two], in: store)
        XCTAssertNil(store.values[key])
        XCTAssertEqual(store.writes, 2)
    }

    func testAnEntryForARepoNotClickedSurvivesTickingEveryRepo() {
        defaults.values[key] = ["/Users/me/elsewhere", one]
        HelperOverrideList.set(unsafe: true, for: [one, two], in: defaults)
        XCTAssertEqual(defaults.values[key] as? [String], ["/Users/me/elsewhere"])
    }

    func testAManagedListIsNeverWrittenAndNoPathIsRefused() {
        XCTAssertEqual(HelperOverrideList.set(unsafe: false, for: [""], in: defaults),
                       .refusedNoPath)
        defaults.values[key] = [one]
        defaults.forced = [key]
        XCTAssertEqual(HelperOverrideList.set(unsafe: true, for: [one], in: defaults),
                       .refusedManaged)
        XCTAssertEqual(defaults.values[key] as? [String], [one])
        XCTAssertTrue(HelperOverrideList.isManaged(in: defaults))
        XCTAssertFalse(RepoIgnoreList.isManaged(in: defaults), "each key is managed on its own")
    }

    func testConfigJSONsListIsCarriedAndAnUnreadableOneRefuses() {
        let config = ConfigFile.Load.loaded(["git": ["override_repo_helpers": [one]]])
        XCTAssertEqual(
            HelperOverrideList.set(unsafe: false, for: [two], in: defaults, config: config),
            .stored([one, two])
        )
        let fresh = MemoryPreferences()
        XCTAssertEqual(
            HelperOverrideList.set(unsafe: false, for: [two], in: fresh, config: .unreadable),
            .refusedConfigUnreadable
        )
        XCTAssertNil(fresh.values[key])
    }
}

/// Rows built from both lists and both halves of the artifact.
final class RepositoryRowTests: XCTestCase {
    private let records = [
        "\"name\":\"one\",\"path\":\"/Users/me/src/one\",\"remediation_class\":\"dirty_tree\","
            + "\"upstream_state\":\"asked\",\"upstream_age_hours\":3,"
            + "\"local_work\":\"uncommitted changes\"",
        "\"name\":\"two\",\"path\":\"/Users/me/src/two\",\"remediation_class\":\"clean\"",
        "\"name\":\"nameless\"",
    ]

    func testAParkedRepoReadsUntickedAndAManagedListLocksEveryBox() {
        let rows = Repos.rows(records, ignoreList: ["/Users/me/src/one/"])
        XCTAssertEqual(rows.map(\.checked), [false, true, true])
        XCTAssertEqual(rows.map(\.canToggle), [true, true, false], "no path, nothing to name")
        let locked = Repos.rows(records, managed: true)
        XCTAssertEqual(locked.map(\.canToggle), [false, false, false])
    }

    func testUntickedSinceTheLastCheckSaysWhenItTakesEffect() {
        // The artifact measured it; the box only changes the next check.
        let rows = Repos.rows(records, ignoreList: ["one"])
        XCTAssertEqual(rows[0].state, "parked from the next git check")
        XCTAssertEqual(rows[0].upstream, "asked 3h ago", "what was measured is still shown")
        XCTAssertEqual(rows[1].state, "clean")
    }

    func testAParkedRecordClaimsNothingMeasured() {
        let rows = Repos.rows(
            records, parked: ["\"name\":\"three\",\"path\":\"/Users/me/src/three\""],
            ignoreList: ["/Users/me/src/three"]
        )
        let parked = try? XCTUnwrap(rows.last)
        XCTAssertEqual(parked?.name, "three")
        XCTAssertEqual(parked?.parkedInReport, true)
        XCTAssertEqual(parked?.checked, false)
        XCTAssertEqual(parked?.state, "parked")
        XCTAssertEqual(parked?.upstream, "not inspected")
        XCTAssertEqual(parked?.localWork, "unknown", "unknown, never none")
        let detail = parked.map { RepositoryDetail($0, home: Repos.home) }
        XCTAssertEqual(detail?.removalCommand, nil, "nothing this app composes")
        XCTAssertTrue(detail?.heading.contains("parked, not inspected") ?? false)
    }

    func testAParkedRecordTickedAgainSaysItWaitsForTheNextCheck() {
        let rows = Repos.rows(
            [], parked: ["\"name\":\"three\",\"path\":\"/Users/me/src/three\""]
        )
        XCTAssertEqual(rows.map(\.state), ["parked until the next git check"])
        XCTAssertEqual(rows.map(\.checked), [true])
    }

    func testTheUpstreamSkipIsShownReadOnlyAndNamesItsKey() {
        let rows = Repos.rows(records, skipList: ["/Users/me/src/one"])
        XCTAssertEqual(rows[0].upstreamSkipped, true)
        XCTAssertEqual(rows[0].checked, true, "skipping the remote is not parking the repo")
        XCTAssertEqual(
            rows[0].upstream, "remote not asked (GitUpstreamSkipRepos), from the next git check"
        )
    }

    func testAnOlderArtifactWithNoParkedKeyStillLoads() {
        XCTAssertEqual(Repos.report(records).parked, [])
    }
}

/// The State, Upstream, Location and Local work cells.
final class RepositoryWordingTests: XCTestCase {
    private let now = ISO8601DateFormatter().date(from: "2026-10-07T12:00:00Z")!

    private func upstream(
        _ fields: String, skipped: Bool = false, generated: String = "2026-10-07T12:00:00Z"
    ) -> String {
        RepositoryWording.upstream(
            Repos.record(fields), skipped: skipped, generatedUTC: generated, now: now
        )
    }

    func testAskedSaysHowLongAgo() {
        let wording = upstream("\"upstream_state\":\"asked\",\"upstream_age_hours\":3")
        XCTAssertEqual(wording, "asked 3h ago")
    }

    func testTheArtifactsOwnAgeIsAddedToTheAskAge() {
        // Asked an hour before a file written two hours ago is asked three hours ago.
        let wording = upstream(
            "\"upstream_state\":\"asked\",\"upstream_age_hours\":1",
            generated: "2026-10-07T10:00:00Z"
        )
        XCTAssertEqual(wording, "asked 3h ago")
    }

    func testAskedWithNoAgeDoesNotInventOne() {
        let wording = upstream("\"upstream_state\":\"asked\",\"upstream_age_hours\":null")
        XCTAssertEqual(wording, "asked")
    }

    func testNotAskedCarriesTheDaemonsReason() {
        XCTAssertEqual(
            upstream("\"upstream_state\":\"not_asked\",\"upstream_skip_detail\":\"no remote\""),
            "not asked: no remote"
        )
        XCTAssertEqual(
            upstream(
                "\"upstream_state\":\"stale\",\"upstream_skip_detail\":\"GitAskUpstream is off\""
            ),
            "not asked: GitAskUpstream is off"
        )
        XCTAssertEqual(
            upstream("\"upstream_state\":\"not_asked\",\"upstream_skip_reason\":\"ask_failed\""),
            "not asked: ask_failed", "the key when there is no prose"
        )
        XCTAssertEqual(
            upstream("\"upstream_state\":\"not_asked\""), "not asked: no reason recorded"
        )
    }

    func testDeclinedNamesTheKeyThatSetIt() {
        XCTAssertEqual(
            upstream("\"upstream_state\":\"declined\"", skipped: true),
            "remote not asked (GitUpstreamSkipRepos)"
        )
    }

    func testSkippedSinceTheLastCheckSaysWhenItTakesEffect() {
        // The artifact still says asked; the preference only changes the next check.
        XCTAssertEqual(
            upstream("\"upstream_state\":\"asked\",\"upstream_age_hours\":3", skipped: true),
            "remote not asked (GitUpstreamSkipRepos), from the next git check"
        )
        XCTAssertEqual(
            upstream("\"name\":\"old\"", skipped: true),
            "remote not asked (GitUpstreamSkipRepos), from the next git check"
        )
    }

    func testRemovedFromTheSkipListSinceTheLastCheckSaysItWasStillDeclined() {
        XCTAssertEqual(
            upstream("\"upstream_state\":\"declined\"", skipped: false),
            "remote not asked (GitUpstreamSkipRepos) until the next git check"
        )
    }

    func testAbsentIsUnknownAndAnUnknownStateIsShownRaw() {
        XCTAssertEqual(upstream("\"name\":\"old\""), "unknown")
        XCTAssertEqual(upstream("\"upstream_state\":\"pondering\""), "pondering")
    }

    func testEveryKnownClassHasPlainWords() {
        let expected: [String: String] = [
            "clean": "clean",
            "unpushed_commits": "unpushed commits",
            "dirty_tree": "uncommitted changes",
            "pushed_topic_branch": "off default, nothing unpushed",
            "unmeasured_topic_branch": "off default, unmeasured",
            "behind_upstream": "behind upstream",
            "fork_behind_project": "behind its upstream project",
            "upstream_unknown": "upstream not asked",
            "upstream_declined": "upstream not asked, by choice",
            "autopkg_recipe_repo": "recipe repo drifted",
            "other": "other",
        ]
        for (raw, words) in expected {
            XCTAssertEqual(RepositoryWording.state(raw), words, raw)
        }
        XCTAssertEqual(RepositoryWording.state(nil), "unknown")
        XCTAssertEqual(RepositoryWording.state(""), "unknown")
    }

    func testLocationIsTheParentWithHomeAbbreviated() {
        let home = Repos.home
        XCTAssertEqual(
            RepositoryWording.location(of: "/Users/me/Documents/GitHub/repo", home: home),
            "~/Documents/GitHub"
        )
        XCTAssertEqual(RepositoryWording.location(of: "/Users/me/repo/", home: home), "~")
        XCTAssertEqual(RepositoryWording.location(of: "/opt/src/repo", home: home), "/opt/src")
        // A prefix is not a parent: /Users/meow is not inside /Users/me.
        XCTAssertEqual(
            RepositoryWording.location(of: "/Users/meow/repo", home: home), "/Users/meow"
        )
        XCTAssertEqual(RepositoryWording.location(of: "", home: home), "")
    }
}

/// Header clicks.
final class RepositorySortTests: XCTestCase {
    private var rows: [RepositoryRow] = []

    override func setUp() {
        rows = Repos.rows(
            [
                "\"name\":\"bravo\",\"path\":\"/Users/me/b/bravo\","
                    + "\"remediation_class\":\"dirty_tree\","
                    + "\"upstream_state\":\"asked\",\"upstream_age_hours\":2,"
                    + "\"local_work\":\"uncommitted changes\"",
                "\"name\":\"Alpha\",\"path\":\"/opt/alpha\",\"remediation_class\":\"clean\","
                    + "\"upstream_state\":\"asked\",\"upstream_age_hours\":0.1,"
                    + "\"local_work\":\"none\"",
                "\"name\":\"charlie\",\"path\":\"/Users/me/a/charlie\","
                    + "\"remediation_class\":\"unpushed_commits\",\"upstream_state\":\"not_asked\","
                    + "\"local_work\":\"unpushed commits\"",
                "\"name\":\"delta\",\"path\":\"/Users/me/c/delta\",\"upstream_state\":\"asked\","
                    + "\"upstream_age_hours\":5",
            ],
            ignoreList: ["/Users/me/c/delta"], skipList: ["/Users/me/c/delta"]
        )
    }

    private func names(_ column: RepositoryColumn, ascending: Bool = true) -> [String] {
        RepositorySort.sorted(rows, by: column, ascending: ascending).map(\.name)
    }

    func testByNameIgnoresCase() {
        XCTAssertEqual(names(.name), ["Alpha", "bravo", "charlie", "delta"])
        XCTAssertEqual(names(.name, ascending: false), ["delta", "charlie", "bravo", "Alpha"])
    }

    func testByUnsafePutsTheOverriddenFirst() {
        let overridden = RepositoryRow.rows(
            from: Repos.report([
                "\"name\":\"bravo\",\"path\":\"/Users/me/b/bravo\"",
                "\"name\":\"Alpha\",\"path\":\"/opt/alpha\"",
                "\"name\":\"charlie\",\"path\":\"/Users/me/a/charlie\"",
            ]),
            ignoreList: [], skipList: [], managed: false, home: Repos.home, now: Date(),
            overrideList: ["/Users/me/a/charlie/"]
        )
        let sorted = RepositorySort.sorted(overridden, by: .unsafe, ascending: true)
        XCTAssertEqual(sorted.map(\.name), ["charlie", "Alpha", "bravo"])
        XCTAssertEqual(sorted.map(\.unsafe), [false, true, true])
        XCTAssertEqual(
            RepositorySort.sorted(overridden, by: .unsafe, ascending: false).map(\.name),
            ["Alpha", "bravo", "charlie"]
        )
    }

    func testByCheckPutsTheParkedFirst() {
        XCTAssertEqual(names(.check), ["delta", "Alpha", "bravo", "charlie"])
        XCTAssertEqual(names(.check, ascending: false), ["Alpha", "bravo", "charlie", "delta"])
    }

    func testByLocation() {
        // "/opt" sorts before "~": the strings as drawn, compared as Finder would.
        XCTAssertEqual(names(.location), ["Alpha", "charlie", "bravo", "delta"])
    }

    func testByState() {
        // delta reads "parked from the next git check", between "clean" and "uncommitted".
        XCTAssertEqual(names(.state), ["Alpha", "delta", "bravo", "charlie"])
    }

    func testByUpstreamIsByMeaningNotByText() {
        // As text "asked 6m ago" would sort after "asked 2h ago". Asked and freshest first, then
        // not asked, then the ones GitUpstreamSkipRepos names.
        XCTAssertEqual(names(.upstream), ["Alpha", "bravo", "charlie", "delta"])
        XCTAssertEqual(names(.upstream, ascending: false), ["delta", "charlie", "bravo", "Alpha"])
    }

    func testByLocalWorkFollowsTheDaemonsPrecedence() {
        // none, then unknown (nothing found, a read failed), then uncommitted, stash, unpushed:
        // what deleting would lose, least first, in the order `local_work_summary` decides it.
        XCTAssertEqual(names(.localWork), ["Alpha", "delta", "bravo", "charlie"])
        let ranked = Repos.rows([
            "\"name\":\"a\",\"path\":\"/a\",\"local_work\":\"unpushed commits\"",
            "\"name\":\"b\",\"path\":\"/b\",\"local_work\":\"stash\"",
            "\"name\":\"c\",\"path\":\"/c\",\"local_work\":\"something new\"",
            "\"name\":\"d\",\"path\":\"/d\",\"local_work\":\"uncommitted changes\"",
        ])
        let order = RepositorySort.sorted(ranked, by: .localWork, ascending: true).map(\.localWork)
        XCTAssertEqual(order, ["uncommitted changes", "stash", "unpushed commits", "something new"])
    }

    func testTiesKeepTheirOrderWhicheverWayTheHeaderPoints() {
        let twins = Repos.rows([
            "\"name\":\"same\",\"path\":\"/z/same\",\"remediation_class\":\"clean\"",
            "\"name\":\"same\",\"path\":\"/a/same\",\"remediation_class\":\"clean\"",
        ])
        let up = RepositorySort.sorted(twins, by: .state, ascending: true).map(\.path)
        let down = RepositorySort.sorted(twins, by: .state, ascending: false).map(\.path)
        XCTAssertEqual(up, ["/a/same", "/z/same"])
        XCTAssertEqual(down, up)
    }
}

/// Getting from the Resolution window to the right row.
final class RepositoriesNavigationTests: XCTestCase {
    private let rows = Repos.rows([
        "\"name\":\"one\",\"path\":\"/Users/me/src/one\"",
        "\"name\":\"two\",\"path\":\"/Users/me/src/two\"",
    ])

    private func resolution(_ category: String, light: String = "git", path: String) -> Resolution {
        let json = """
        {"category":"\(category)","title":"t","detail":"d","count":1,"command":"",
         "command_note":"","spends_credentials":false,"privileged":false,"tier":3,
         "light":"\(light)","blocks_light":true,
         "items":[{"name":"two","path":"\(path)","command":""}]}
        """
        return try! JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    func testAPathSelectsItsRowWhateverItsTrailingSlash() {
        XCTAssertEqual(RepositoriesLink.repo("/Users/me/src/two").row(in: rows), 1)
        XCTAssertEqual(RepositoriesLink.repo("/Users/me/src/two/").row(in: rows), 1)
    }

    func testAPathTheLastCheckDidNotRecordSelectsNothing() {
        // Never the nearest match: the selection is what the removal command is about.
        XCTAssertNil(RepositoriesLink.repo("/Users/me/src/three").row(in: rows))
        XCTAssertNil(RepositoriesLink.repo("/Users/me/src/tw").row(in: rows))
    }

    func testTheWholeListSelectsNothing() {
        XCTAssertNil(RepositoriesLink.list.row(in: rows))
    }

    func testAGitReposItemLinksToItsRepoAndItsFindingToTheList() {
        let finding = OutlineNode.finding(resolution("git-repos", path: "/Users/me/src/two"))
        XCTAssertEqual(RepositoriesLink.link(for: finding), .list)
        let children = finding.children
        XCTAssertEqual(RepositoriesLink.link(for: children[0]), .repo("/Users/me/src/two"))
    }

    func testTheGitLightLinksToTheListAndNoOtherLightDoes() {
        let row = resolution("git-repos", path: "/x")
        let git = OutlineNode.light(key: "git", label: "Git", findings: [row])
        XCTAssertEqual(RepositoriesLink.link(for: git), .list)
        XCTAssertNil(RepositoriesLink.link(for: .light(key: "apple", label: "Apple", findings: [])))
    }

    func testOtherGitCategoriesKeepTheirPaneAsItWas() {
        let duplicate = OutlineNode.finding(resolution("duplicate-recipe-repos", path: "/x"))
        XCTAssertNil(RepositoriesLink.link(for: duplicate))
        XCTAssertNil(RepositoriesLink.link(for: duplicate.children[0]))
        XCTAssertNil(RepositoriesLink.link(for: nil))
    }

    func testAConfirmedCleanRepoLinksToItsRowToo() throws {
        let json = """
        {"category":"git-repos","title":"t","count":1,"detail":"d",
         "items":[{"name":"one","path":"/Users/me/src/one","command":""}]}
        """
        let group = try JSONDecoder().decode(Verification.self, from: Data(json.utf8))
        XCTAssertEqual(RepositoriesLink.link(for: .verified(group)), .list)
        let child = OutlineNode.verified(group).children[0]
        XCTAssertEqual(RepositoriesLink.link(for: child), .repo("/Users/me/src/one"))
    }

    func testTheNotificationCarriesThePathAndNothingForTheList() {
        let link = RepositoriesLink.repo("/Users/me/src/two")
        XCTAssertEqual(RepositoriesLink(userInfo: link.userInfo), link)
        XCTAssertNil(RepositoriesLink.list.userInfo)
        XCTAssertEqual(RepositoriesLink(userInfo: nil), .list)
        XCTAssertEqual(RepositoriesLink(userInfo: ["path": ""]), .list)
    }
}

/// The two commands under the table, which are the daemon's and nobody else's.
final class RepositoryCommandTests: XCTestCase {
    private func detail(_ fields: String) -> RepositoryDetail {
        let row = Repos.rows(["\"name\":\"r\",\"path\":\"/Users/me/r\"," + fields])[0]
        return RepositoryDetail(row, home: Repos.home)
    }

    func testCommandsArePassedThroughVerbatim() {
        // Quotes, a substitution kept inert by them, and doubled spaces: every character is the
        // daemon's quoting, and any edit here would be a second quoting rule.
        let status = "git -C '/Users/me/it'\\\\''s repo' status  --short"
        let removal = "rm -rf -- '/Users/me/$(touch x)' "
        let shown = detail("\"status_command\":\"\(status)\",\"removal_command\":\"\(removal)\"")
        XCTAssertEqual(shown.statusCommand, "git -C '/Users/me/it'\\''s repo' status  --short")
        XCTAssertEqual(shown.removalCommand, "rm -rf -- '/Users/me/$(touch x)' ")
    }

    func testAnAbsentOrEmptyCommandHidesItsButton() {
        let neither = detail("\"local_work\":\"none\"")
        XCTAssertNil(neither.statusCommand)
        XCTAssertNil(neither.removalCommand)
        let empty = detail(
            "\"status_command\":\"\",\"removal_command\":\"rm -rf -- '/Users/me/r'\""
        )
        XCTAssertNil(empty.statusCommand, "an empty string is no command")
        XCTAssertEqual(empty.removalCommand, "rm -rf -- '/Users/me/r'")
    }

    func testTheStatusRowIsTitledWithTheDaemonsLabel() {
        let shown = detail(
            "\"status_command\":\"git -C '/Users/me/r' stash list\","
                + "\"status_label\":\"See the stash\""
        )
        XCTAssertEqual(shown.statusLabel, "See the stash")
        XCTAssertEqual(shown.statusCommand, "git -C '/Users/me/r' stash list")
    }

    func testAnOlderDaemonsCommandIsTitledStatus() {
        // No `status_label` at all, or one of the wrong type or empty: the command still has a
        // row, under the one title true of every command the daemon could have sent.
        for label in ["", ",\"status_label\":\"\"", ",\"status_label\":7"] {
            let shown = detail("\"status_command\":\"git -C '/Users/me/r' status\"" + label)
            XCTAssertEqual(shown.statusLabel, "Status", "with \(label.isEmpty ? "none" : label)")
            XCTAssertEqual(shown.statusCommand, "git -C '/Users/me/r' status")
        }
    }

    func testNoStatusCommandMeansNoStatusRowWhateverTheLabel() {
        // What the daemon writes for `local_work: none`, and what an older one omits entirely.
        let none = detail(
            "\"local_work\":\"none\",\"status_command\":\"\",\"status_label\":\"\""
        )
        XCTAssertNil(none.statusLabel, "the pane hides the row when there is no title")
        XCTAssertNil(none.statusCommand)
        let labelled = detail("\"status_command\":\"\",\"status_label\":\"See the stash\"")
        XCTAssertNil(labelled.statusLabel, "a title over no command names a look nobody can take")
        XCTAssertNil(detail("\"local_work\":\"stash\"").statusLabel)
    }

    func testEveryLabelTheDaemonSendsIsShownVerbatim() {
        // The daemon's table, by `local_work`: the label is never chosen here.
        let contract: [(String, String, String)] = [
            ("unpushed commits", "See the commits no remote has",
             "git -C '/Users/me/r' log --oneline --branches HEAD --not --remotes"),
            ("stash", "See the stash", "git -C '/Users/me/r' stash list"),
            ("uncommitted changes", "See the uncommitted changes",
             "git -C '/Users/me/r' status --short"),
            ("unknown", "Look by hand", "git -C '/Users/me/r' status --short --branch"),
        ]
        for (work, label, command) in contract {
            let shown = detail(
                "\"local_work\":\"\(work)\",\"status_label\":\"\(label)\","
                    + "\"status_command\":\"\(command)\""
            )
            XCTAssertEqual(shown.statusLabel, label, work)
            XCTAssertEqual(shown.statusCommand, command, work)
        }
    }

    func testTheDetailListsLocalWorkThenEachLine() {
        let shown = detail(
            "\"branch\":\"main\",\"local_work\":\"stash\",\"local_work_detail\":[\"a\",\"b\"]"
        )
        XCTAssertEqual(shown.lines, ["Local work: stash", "a", "b"])
        XCTAssertEqual(shown.heading, "r on main  ·  ~/r")
        XCTAssertEqual(detail("\"branch\":\"main\"").lines, ["Local work: unknown"])
    }
}

/// Where the Repositories tab can be opened from, with the menu built from injected targets.
@MainActor
final class RepositoriesMenuTests: XCTestCase {
    /// A property, because `NSMenuItem.target` is weak.
    private let target = NSObject()

    func testTheAppMenuOffersRepositoriesRightAfterSettings() {
        let items = MainMenu.applicationMenuItem(settingsTarget: target, quitTarget: target)
            .submenu?.items ?? []
        let titles = items.map(\.title)
        guard let settings = titles.firstIndex(of: "Settings…") else {
            return XCTFail("\(titles)")
        }
        XCTAssertEqual(titles[settings + 1], "Repositories…")
        let repositories = items[settings + 1]
        XCTAssertEqual(repositories.action, #selector(AppDelegate.openRepositories))
        XCTAssertNotNil(repositories.target, "an untargeted item is a grayed-out item")
        XCTAssertEqual(repositories.keyEquivalent, "", "⌘, belongs to Settings alone")
    }

    /// One *Settings* row whose submenu names each place in the window; *Repositories…* only
    /// while the Git light is on, since with it off the tab can never show anything.
    func testTheStatusMenuNestsEachSettingsPlaceAndRepositoriesOnlyWithGit() throws {
        for gitEnabled in [false, true] {
            let items = AppDelegate.settingsMenuItems(target: target, gitEnabled: gitEnabled)
            XCTAssertEqual(items.map(\.title), ["Settings"])
            let places = try XCTUnwrap(items.first?.submenu).items
            var expected = ["Setup…", "Advanced…", "Dependencies…"]
            var actions = [
                #selector(AppDelegate.openSetup), #selector(AppDelegate.openAdvanced),
                #selector(AppDelegate.openDependencies),
            ]
            if gitEnabled {
                expected.append("Repositories…")
                actions.append(#selector(AppDelegate.openRepositories))
            }
            XCTAssertEqual(places.map(\.title), expected, "git \(gitEnabled)")
            XCTAssertEqual(places.map(\.action), actions)
            XCTAssertTrue(places.allSatisfy { $0.target === target })
        }
        XCTAssertFalse(AppDelegate.repositoriesListed(gitEnabled: false))
    }
}


/// The Resolution window's open button on a row with a path. The disk is a dictionary here, so no
/// test needs a real checkout - and one test below proves the real probe answers the same way.
@MainActor
final class RepoRowButtonTests: XCTestCase {
    private let repo = "/Users/me/GitHub/downtimer"

    private func isRepository(_ path: String, _ disk: [String: RepoRowButton.Entry]) -> Bool {
        RepoRowButton.isRepository(path) { disk[$0] ?? .missing }
    }

    func testAGitDirectoryIsARepo() {
        XCTAssertTrue(isRepository(repo, [repo: .directory, repo + "/.git": .directory]))
    }

    func testAGitFileIsARepoBecauseWorktreesAndSubmodulesHaveOne() {
        XCTAssertTrue(isRepository(repo, [repo: .directory, repo + "/.git": .file]))
    }

    func testAPlainDirectoryAnAppAndAMissingPathAreNot() {
        XCTAssertFalse(isRepository(repo, [repo: .directory]), "a folder with no .git")
        let app = "/Applications/Claude.app"
        XCTAssertFalse(isRepository(app, [app: .directory, app + "/Contents": .directory]))
        XCTAssertFalse(isRepository(repo, [:]), "gone since the check ran")
        XCTAssertFalse(isRepository("", ["": .directory, ".git": .directory]))
    }

    func testAFileIsNotARepoEvenBesideAGitEntry() {
        // A `.git` under a path that is itself a file cannot exist, but a probe answering for
        // the joined string must not be enough on its own.
        XCTAssertFalse(isRepository(repo, [repo: .file, repo + "/.git": .file]))
    }

    func testTheRealProbeAgreesOnATemporaryTree() throws {
        let root = NSTemporaryDirectory() + "downtimer-reveal-" + UUID().uuidString
        defer { try? FileManager.default.removeItem(atPath: root) }
        let files = FileManager.default
        for name in ["clone/.git", "plain", "Thing.app/Contents"] {
            try files.createDirectory(
                atPath: root + "/" + name, withIntermediateDirectories: true
            )
        }
        try files.createDirectory(atPath: root + "/worktree", withIntermediateDirectories: true)
        let pointer = URL(fileURLWithPath: root + "/worktree/.git")
        try Data("gitdir: /elsewhere\n".utf8).write(to: pointer)
        XCTAssertTrue(RepoRowButton.isRepository(root + "/clone"))
        XCTAssertTrue(RepoRowButton.isRepository(root + "/worktree"))
        XCTAssertFalse(RepoRowButton.isRepository(root + "/plain"))
        XCTAssertFalse(RepoRowButton.isRepository(root + "/Thing.app"))
        XCTAssertFalse(RepoRowButton.isRepository(root + "/missing"))
    }

    func testTheTitleForEveryCombination() {
        let title = PathRowButton.title(kind:optionHeld:)
        XCTAssertEqual(title(.repository, false), "Open in Terminal")
        XCTAssertEqual(title(.repository, true), "Reveal in Finder")
        XCTAssertEqual(title(.application, false), "Open App")
        XCTAssertEqual(title(.application, true), "Reveal in Finder")
        XCTAssertEqual(title(.location, false), "Reveal in Finder")
        XCTAssertEqual(
            title(.location, true), "Reveal in Finder",
            "Option means nothing on a row with only one thing to do"
        )
        XCTAssertNotNil(PathRowButton.toolTip(kind: .repository))
        XCTAssertNotNil(PathRowButton.toolTip(kind: .application))
        XCTAssertNil(PathRowButton.toolTip(kind: .location))
    }

    func testTheActionMatchesTheTitleForEveryCombination() {
        let kinds: [PathRowButton.Kind] = [.repository, .application, .location]
        for kind in kinds {
            for option in [true, false] {
                let action = PathRowButton.action(path: repo, kind: kind, optionHeld: option)
                let expected: PathRowButton.Action
                switch PathRowButton.title(kind: kind, optionHeld: option) {
                case RepoRowButton.openTitle: expected = .openInTerminal(repo)
                case PathRowButton.openAppTitle: expected = .openApplication(repo)
                default: expected = .revealInFinder(repo)
                }
                XCTAssertEqual(action, expected, "\(kind), option \(option)")
            }
        }
    }

    func testOptionCountsWithOtherModifiersAndNothingElseDoes() {
        XCTAssertTrue(ResolutionWindow.optionHeld([.option]))
        XCTAssertTrue(ResolutionWindow.optionHeld([.option, .shift, .capsLock]))
        XCTAssertFalse(ResolutionWindow.optionHeld([]))
        XCTAssertFalse(ResolutionWindow.optionHeld([.command, .control]))
    }

    /// What the opener did, recorded instead of done.
    private final class Calls {
        var opened: [(URL, URL)] = []
        var revealed: [String] = []
        var logged: [String] = []
    }

    private func open(locate: URL?, error: Error?) -> Calls {
        let calls = Calls()
        RepoRowButton.openInTerminal(
            repo,
            locate: { locate },
            open: { folder, application, finished in
                calls.opened.append((folder, application))
                finished(error)
            },
            reveal: { calls.revealed.append($0) },
            log: { calls.logged.append($0) }
        )
        return calls
    }

    func testNoTerminalRevealsInsteadAndSaysWhy() {
        let calls = open(locate: nil, error: nil)
        XCTAssertTrue(calls.opened.isEmpty, "nothing to open with")
        XCTAssertEqual(calls.revealed, [repo])
        XCTAssertEqual(calls.logged.count, 1)
        XCTAssertTrue(calls.logged[0].contains("com.apple.Terminal"), calls.logged[0])
    }

    func testAFailedOpenRevealsInsteadAndSaysWhy() {
        let terminal = URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app")
        let failure = NSError(
            domain: NSCocoaErrorDomain, code: NSFileReadNoSuchFileError,
            userInfo: [NSLocalizedDescriptionKey: "it went away"]
        )
        let calls = open(locate: terminal, error: failure)
        XCTAssertEqual(calls.opened.count, 1)
        XCTAssertEqual(calls.revealed, [repo])
        XCTAssertTrue(calls.logged.first?.contains("it went away") == true, "\(calls.logged)")
    }

    func testASuccessfulOpenHandsTerminalTheFolderAndNothingElse() {
        let terminal = URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app")
        let calls = open(locate: terminal, error: nil)
        XCTAssertEqual(calls.opened.count, 1)
        XCTAssertEqual(calls.opened.first?.0, URL(fileURLWithPath: repo, isDirectory: true))
        XCTAssertEqual(calls.opened.first?.1, terminal)
        XCTAssertTrue(calls.revealed.isEmpty, "Finder only when Terminal could not")
        XCTAssertTrue(calls.logged.isEmpty)
    }
}

/// Which rows get *Open App*. The disk is a dictionary here, as in `RepoRowButtonTests`.
@MainActor
final class PathRowButtonTests: XCTestCase {
    private let app = "/Applications/Mactracker.app"
    private let repo = "/Users/me/GitHub/downtimer"

    private func kind(
        _ category: String?, _ path: String, _ disk: [String: RepoRowButton.Entry]
    ) -> PathRowButton.Kind {
        PathRowButton.kind(category: category, path: path) { disk[$0] ?? .missing }
    }

    private func kind(
        _ category: String?, _ path: String, removal: (command: String, note: String)?
    ) -> PathRowButton.Kind {
        PathRowButton.kind(category: category, path: path, removal: removal) { _ in .file }
    }

    func testAnUnusedAppOnDiskIsTheOneRowThatLaunches() {
        XCTAssertEqual(kind("unused-apps", app, [app: .directory]), .application)
    }

    func testAnUnusedAppWithARemoveCommandKeepsOpenAppBesideIt() {
        let removal = (command: "mv /Applications/Mactracker.app ~/.Trash/", note: "")
        let kind = PathRowButton.kind(category: "unused-apps", path: app, removal: removal) { _ in
            .directory
        }
        XCTAssertEqual(PathRowButton.title(kind: kind, optionHeld: false), "Copy Remove Command")
        let beside = { (category: String?, entry: RepoRowButton.Entry) in
            PathRowButton.launchBeside(category: category, path: self.app, kind: kind) { _ in
                entry
            }
        }
        XCTAssertEqual(beside("unused-apps", .directory), app)
        XCTAssertNil(beside("unused-apps", .missing), "gone since the check ran")
        XCTAssertNil(beside("rosetta", .directory), "a Rosetta row is not cleared by a launch")
        XCTAssertNil(beside(nil, .directory))
        // Without a remove command the main button is already *Open App*: no second one.
        XCTAssertNil(
            PathRowButton.launchBeside(category: "unused-apps", path: app, kind: .application) {
                _ in .directory
            }
        )
    }

    func testTheSameBundleUnderAnyOtherCategoryIsOnlyRevealed() {
        // Looking at an App Store or munki row must never launch the thing being audited.
        for category in ["mac-app-store", "munki-managed", "apple-bundled", "autopkg-recipes", nil] {
            XCTAssertEqual(
                kind(category, app, [app: .directory]), .location, String(describing: category)
            )
        }
    }

    func testAnUnusedAppThatIsGoneOrIsNotABundleIsOnlyRevealed() {
        XCTAssertEqual(kind("unused-apps", app, [:]), .location, "removed since the check ran")
        XCTAssertEqual(kind("unused-apps", app, [app: .file]), .location)
        let notABundle = "/Applications/Utilities"
        XCTAssertEqual(kind("unused-apps", notABundle, [notABundle: .directory]), .location)
    }

    func testAReceiptPlistGetsNoButtonUnderEitherSpelling() {
        // A receipt is the record of an install; revealing it read as a suggestion to delete it.
        for receipt in [
            "/private/var/db/receipts/com.twocanoes.pkg.DFU-Blaster.plist",
            "/var/db/receipts/com.googlecode.munki.python.plist",
            "/Library/Receipts/io.macadmins.Outset.plist",
        ] {
            XCTAssertNil(PathRowButton.target(path: receipt), receipt)
        }
        XCTAssertNil(PathRowButton.target(path: nil))
    }

    func testEveryOtherPathKeepsItsButton() {
        for path in [app, repo, "/private/var/db/receiptsextra/x.plist", "/Library/Receipts"] {
            XCTAssertEqual(PathRowButton.target(path: path), path)
        }
    }

    private let packer = "/usr/local/bin/packer"
    private let removeOne = "sudo rm /usr/local/bin/packer"
    private let removeTwo =
        "sudo rm /usr/local/bin/packer && sudo pkgutil --forget com.hashicorp.Packer"

    /// One `cli-tools` item as resolutions.json carries it, the removal fields only when given.
    private func cliItem(_ extra: String) throws -> OutlineNode {
        let json = """
        {"category":"cli-tools","title":"t","detail":"d","count":1,"command":"",
         "command_note":"","spends_credentials":false,"privileged":false,"tier":3,
         "light":"thirdparty","blocks_light":false,
         "items":[{"name":"packer 1.15.0 -> 1.16.3","path":"\(packer)","command":""\(extra)}]}
        """
        let row = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
        return OutlineNode.item(row.items[0], parent: row)
    }

    func testARemoveCommandIsTheDefaultAndOptionRevealsInstead() throws {
        let node = try cliItem(
            ",\"remove_command\":\"\(removeTwo)\",\"remove_note\":\"lists only this file\""
        )
        let kind = kind("cli-tools", packer, removal: node.removal)
        XCTAssertEqual(kind, .removableTool(command: removeTwo, note: "lists only this file"))
        XCTAssertEqual(PathRowButton.title(kind: kind, optionHeld: false), "Copy Remove Commands")
        XCTAssertEqual(PathRowButton.title(kind: kind, optionHeld: true), "Reveal in Finder")
        XCTAssertEqual(
            PathRowButton.action(path: packer, kind: kind, optionHeld: false),
            .copyRemoveCommand(removeTwo)
        )
        XCTAssertEqual(
            PathRowButton.action(path: packer, kind: kind, optionHeld: true),
            .revealInFinder(packer)
        )
        XCTAssertEqual(
            PathRowButton.toolTip(kind: kind),
            "lists only this file Hold Option to reveal in Finder instead."
        )
        let single = PathRowButton.Kind.removableTool(command: removeOne, note: "")
        XCTAssertEqual(PathRowButton.title(kind: single, optionHeld: false), "Copy Remove Command")
    }

    func testAnItemWithoutARemoveCommandKeepsRevealAndNoSwap() throws {
        // Absent (an older daemon, or another category's item) and empty (looked, found none).
        for extra in ["", ",\"remove_command\":\"\",\"remove_note\":\"munki enforces it\""] {
            let node = try cliItem(extra)
            XCTAssertNil(node.removal, extra)
            let kind = kind("cli-tools", packer, removal: node.removal)
            XCTAssertEqual(kind, .location, extra)
            for option in [false, true] {
                XCTAssertEqual(PathRowButton.title(kind: kind, optionHeld: option), "Reveal in Finder")
                XCTAssertEqual(
                    PathRowButton.action(path: packer, kind: kind, optionHeld: option),
                    .revealInFinder(packer)
                )
            }
            XCTAssertNil(PathRowButton.toolTip(kind: kind), "no second action to point at")
        }
    }

    func testACheckoutStillOpensInTerminalWhateverItsCategory() {
        let disk: [String: RepoRowButton.Entry] = [repo: .directory, repo + "/.git": .directory]
        XCTAssertEqual(kind("git-repos", repo, disk), .repository)
        XCTAssertEqual(kind("duplicate-recipe-repos", repo, disk), .repository)
    }

    /// What the launcher did, recorded instead of done: nothing here may launch an app.
    private final class Calls {
        var launched: [URL] = []
        var revealed: [String] = []
        var logged: [String] = []
    }

    private func launch(error: Error?) -> Calls {
        let calls = Calls()
        PathRowButton.openApplication(
            app,
            open: { application, finished in
                calls.launched.append(application)
                finished(error)
            },
            reveal: { calls.revealed.append($0) },
            log: { calls.logged.append($0) }
        )
        return calls
    }

    func testALaunchHandsLaunchServicesTheBundleAndNothingElse() {
        let calls = launch(error: nil)
        XCTAssertEqual(calls.launched, [URL(fileURLWithPath: app, isDirectory: true)])
        XCTAssertTrue(calls.revealed.isEmpty, "Finder only when the launch failed")
        XCTAssertTrue(calls.logged.isEmpty)
    }

    func testAFailedLaunchRevealsTheAppInsteadAndSaysWhy() {
        let failure = NSError(
            domain: NSCocoaErrorDomain, code: NSFileReadNoSuchFileError,
            userInfo: [NSLocalizedDescriptionKey: "it went away"]
        )
        let calls = launch(error: failure)
        XCTAssertEqual(calls.revealed, [app])
        XCTAssertTrue(calls.logged.first?.contains("it went away") == true, "\(calls.logged)")
    }
}

final class ParkRecheckTests: XCTestCase {
    private func report(_ findings: [(category: String, path: String)]) -> ResolutionReport {
        // Each finding as the daemon writes it, with one item at its path.
        let entries = findings.map { finding in
            """
            {"category":"\(finding.category)","title":"1 thing","detail":"","count":1,
             "command":"","command_note":"","spends_credentials":false,"privileged":false,
             "tier":1,"light":"git","blocks_light":true,
             "items":[{"name":"x","path":"\(finding.path)","command":""}]}
            """
        }
        let json = """
        {"schema":2,"generated_utc":"2026-11-20T00:00:00Z","resolutions":[\(entries
            .joined(separator: ","))]}
        """
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    func testOnlyTheParkableCategoriesListingTheRepoAreAsked() {
        let parked = "/Users/me/src/project"
        let found = ParkRecheck.categories(holding: parked + "/", in: report([
            ("reference-clones", parked),
            ("git-repos", parked),
            ("git-repos", "/Users/me/src/other"),
            ("unused-apps", parked),
        ]))
        XCTAssertEqual(found, ["git-repos", "reference-clones"])
    }

    func testNoReportAsksNothing() {
        XCTAssertEqual(ParkRecheck.categories(holding: "/a", in: nil), [])
    }

    func testOnlyAnAnswerOtherThanClearedIsNamed() {
        let cleared = RecheckOutcome(verdict: .cleared, note: "ok", report: nil, disagreement: nil)
        let unknown = RecheckOutcome.couldNotRun("no lock")
        XCTAssertEqual(
            ParkRecheck.summary(name: "project", results: [("git-repos", cleared)]),
            "Parked project: re-checked git-repos, and no finding lists it now."
        )
        XCTAssertEqual(
            ParkRecheck.summary(
                name: "project", results: [("git-repos", cleared), ("reference-clones", unknown)]
            ),
            "Parked project, but reference-clones could not tell (no lock)."
        )
    }
}
