import XCTest

@testable import Downtimer

/// New-since-last-look, tested as set arithmetic. Nothing here touches the real support
/// directory: the store's format is a contract with nobody but this file, and every judgment
/// worth pinning — what identifies a finding, what a disappearance means, what a broken store
/// falls back to — is a pure function of a set and a list.
final class SeenFindingsTests: XCTestCase {
    /// Decoded rather than constructed, so the fixtures exercise the same `CodingKeys` the
    /// daemon's output goes through. Titles include their interpolated count on purpose.
    private func resolution(
        category: String,
        light: String,
        title: String = "t",
        titleKey: String? = nil,
        items: [ResolutionItem] = []
    ) throws -> Resolution {
        let itemsJSON = items.map {
            "{\"name\":\"\($0.name)\",\"path\":\"\($0.path)\",\"command\":\"\($0.command)\"}"
        }.joined(separator: ",")
        let formsJSON = titleKey.map { "\"title_key\":\"\($0)\"," } ?? ""
        let json = """
        {"category":"\(category)","title":"\(title)",\(formsJSON)"detail":"d","count":\(items.count),
         "command":"","command_note":"n","spends_credentials":false,"privileged":false,
         "tier":3,"light":"\(light)","items":[\(itemsJSON)]}
        """
        return try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    private func item(_ name: String, _ path: String = "") -> ResolutionItem {
        ResolutionItem(name: name, path: path, command: "")
    }

    // MARK: - First run

    func testWithNoStoreEverythingIsNewExactlyOnce() throws {
        let findings = [
            try resolution(category: "git-repos", light: "git", items: [item("alpha", "/a")]),
            try resolution(category: "unused-apps", light: "thirdparty", items: [item("Xcode")]),
        ]
        let firstRun = SeenFindings.newFindings(in: findings, seen: SeenFindings.decode(nil))
        XCTAssertEqual(firstRun.count, 2, "a machine with no store has never shown anything")

        // Reading one light marks that light and leaves the other alone: the whole reason "seen"
        // is recorded per submenu is that opening git's list says nothing about third-party's.
        let afterGit = SeenFindings.snapshot(afterShowing: "git", findings: findings, seen: [])
        let stillNew = SeenFindings.newFindings(in: findings, seen: afterGit)
        XCTAssertEqual(stillNew.map { $0.category }, ["unused-apps"])
    }

    func testNewFindingsKeepTheReportsCheapestFirstOrder() throws {
        let findings = [
            try resolution(category: "dependencies", light: "apple", items: [item("one")]),
            try resolution(category: "mac-app-store", light: "apple", items: [item("two")]),
            try resolution(category: "git-repos", light: "git", items: [item("three")]),
        ]
        let seen = SeenFindings.fingerprints(of: findings[1])
        let new = SeenFindings.newFindings(in: findings, seen: Set(seen))
        XCTAssertEqual(
            new.map { $0.category }, ["dependencies", "git-repos"], "filtered, not sorted"
        )
    }

    // MARK: - Identity

    func testACountChangeInTheTitleDoesNotResurrectAFinding() throws {
        let three = try resolution(
            category: "unused-apps",
            light: "thirdparty",
            title: "3 app(s) unused long enough to be worth removing",
            items: [item("Alpha", "/A"), item("Beta", "/B"), item("Gamma", "/G")]
        )
        let seen = SeenFindings.snapshot(afterShowing: "thirdparty", findings: [three], seen: [])

        // One removed. The title is now "2 app(s) …" and both survivors were already shown, so
        // nothing here is news — a title-keyed identity would have called this a new problem.
        let two = try resolution(
            category: "unused-apps",
            light: "thirdparty",
            title: "2 app(s) unused long enough to be worth removing",
            items: [item("Alpha", "/A"), item("Beta", "/B")]
        )
        XCTAssertFalse(SeenFindings.isNew(two, seen: seen))

        // A fourth arrives. The row is news because one of its items is, which is the granularity
        // that matters: the new app is the thing to look at, not the row it came in.
        let four = try resolution(
            category: "unused-apps",
            light: "thirdparty",
            title: "4 app(s) unused long enough to be worth removing",
            items: [
                item("Alpha", "/A"), item("Beta", "/B"), item("Gamma", "/G"), item("Delta", "/D"),
            ]
        )
        XCTAssertTrue(SeenFindings.isNew(four, seen: seen))
    }

    func testTwoFindingsSharingACategoryAreToldApart() throws {
        // resolutions.py emits two item-less rows under `autopkg-repos`, two under `terraform`
        // and two under `pre-commit`. Keying on the category alone would mark both read the
        // moment either was shown.
        let missing = try resolution(
            category: "autopkg-repos",
            light: "thirdparty",
            title: "2 recipe repo(s) in the search path no longer exist"
        )
        let needsRepo = try resolution(
            category: "autopkg-repos",
            light: "thirdparty",
            title: "5 app(s) need a recipe repo added first"
        )
        XCTAssertNotEqual(
            SeenFindings.fingerprints(of: missing), SeenFindings.fingerprints(of: needsRepo)
        )
        let seen = SeenFindings.snapshot(
            afterShowing: "thirdparty", findings: [missing], seen: []
        )
        XCTAssertFalse(SeenFindings.isNew(missing, seen: seen))
        XCTAssertTrue(SeenFindings.isNew(needsRepo, seen: seen), "never shown, so still news")
    }

    func testAnItemLessFindingSurvivesItsOwnCountChanging() throws {
        let behind = try resolution(
            category: "autopkg-repos", light: "thirdparty", title: "3 recipe repo(s) in the search path no longer exist"
        )
        let seen = SeenFindings.snapshot(afterShowing: "thirdparty", findings: [behind], seen: [])
        let worse = try resolution(
            category: "autopkg-repos", light: "thirdparty", title: "7 recipe repo(s) in the search path no longer exist"
        )
        // An aggregate row cannot name its offenders, so a count-keyed identity would fire on
        // improvement as loudly as on regression. Shape, not count.
        XCTAssertFalse(SeenFindings.isNew(worse, seen: seen))
        XCTAssertEqual(SeenFindings.shape(of: "3 of 12 repos"), "# of # repos")
    }

    func testAnItemLessFindingSurvivesItsCountCrossingOne() throws {
        // "1 recipe repo" and "2 recipe repos" differ by a word as well as a digit, so the
        // masked title alone renames the finding; the key is the same at both counts.
        let key = "autopkg-repos.missing"
        let one = try resolution(
            category: "autopkg-repos", light: "thirdparty", title: "1 recipe repo missing", titleKey: key
        )
        let seen = SeenFindings.snapshot(afterShowing: "thirdparty", findings: [one], seen: [])
        let two = try resolution(
            category: "autopkg-repos", light: "thirdparty", title: "2 recipe repos missing", titleKey: key
        )
        XCTAssertNotEqual(SeenFindings.shape(of: one.title), SeenFindings.shape(of: two.title))
        XCTAssertFalse(SeenFindings.isNew(two, seen: seen))
    }

    func testAnItemLessFindingABuildRewordedIsNotNew() throws {
        // A build that rewords a title has not opened a new finding: the key is what is seen.
        let key = "autopkg-repos.needs-repo"
        let before = try resolution(
            category: "autopkg-repos", light: "thirdparty", title: "Apps need a recipe repo", titleKey: key
        )
        let seen = SeenFindings.snapshot(afterShowing: "thirdparty", findings: [before], seen: [])
        let after = try resolution(
            category: "autopkg-repos", light: "thirdparty", title: "Apps are waiting on a recipe repo", titleKey: key
        )
        XCTAssertFalse(SeenFindings.isNew(after, seen: seen))
    }

    func testPreCommitAndTerraformFindingsAreNeverAnnouncedAsNew() throws {
        // Opted into per repository and never failing a light: listed, never announced.
        let pin = try resolution(
            category: "terraform", light: "git", items: [item("infra: aws 6.1 -> 6.75", "/r")]
        )
        let hook = try resolution(
            category: "pre-commit", light: "git", items: [item("ruff in r", "/r/.venv/bin/ruff")]
        )
        let repo = try resolution(category: "git-repos", light: "git", items: [item("r", "/r")])
        XCTAssertEqual(
            SeenFindings.newFindings(in: [pin, hook, repo], seen: []).map(\.category),
            ["git-repos"], "a new pin or hook-tool row must not count as new"
        )
    }

    func testItemsWithTheSameNameInDifferentPlacesAreDifferentFindings() throws {
        let inDocuments = try resolution(
            category: "git-repos", light: "git", items: [item("example-repo", "/Users/x/Documents/example-repo")]
        )
        let elsewhere = try resolution(
            category: "git-repos", light: "git", items: [item("example-repo", "/Users/x/src/example-repo")]
        )
        let seen = SeenFindings.snapshot(afterShowing: "git", findings: [inDocuments], seen: [])
        XCTAssertTrue(SeenFindings.isNew(elsewhere, seen: seen), "a second checkout is its own row")
    }

    // MARK: - Disappearance

    func testAFindingThatVanishesAndReturnsIsNewAgain() throws {
        let dirty = try resolution(
            category: "git-repos", light: "git", items: [item("example-tool", "/repos/example-tool")]
        )
        var seen = SeenFindings.snapshot(afterShowing: "git", findings: [dirty], seen: [])
        XCTAssertFalse(SeenFindings.isNew(dirty, seen: seen))

        // Committed and pushed: the row leaves the report, and the next look prunes it.
        seen = SeenFindings.snapshot(afterShowing: "git", findings: [], seen: seen)
        XCTAssertTrue(seen.isEmpty, "the store is a snapshot, not a ledger of everything ever seen")

        // Dirtied again. This is a regression, and a cumulative store would have hidden it.
        XCTAssertTrue(SeenFindings.isNew(dirty, seen: seen))
    }

    func testPruningIsGlobalWhileMarkingIsPerLight() throws {
        let gitRow = try resolution(
            category: "git-repos", light: "git", items: [item("alpha", "/a")]
        )
        let appleRow = try resolution(
            category: "mac-app-store", light: "apple", items: [item("Pages")]
        )
        var seen = SeenFindings.snapshot(
            afterShowing: "git", findings: [gitRow, appleRow], seen: []
        )
        seen = SeenFindings.snapshot(
            afterShowing: "apple", findings: [gitRow, appleRow], seen: seen
        )
        XCTAssertFalse(SeenFindings.isNew(gitRow, seen: seen), "reading apple must not unsee git")
        XCTAssertFalse(SeenFindings.isNew(appleRow, seen: seen))

        // git's row goes away while only apple is being looked at. Its fingerprint has to go too,
        // or its eventual return would arrive silently.
        seen = SeenFindings.snapshot(afterShowing: "apple", findings: [appleRow], seen: seen)
        XCTAssertTrue(SeenFindings.isNew(gitRow, seen: seen))
        XCTAssertFalse(SeenFindings.isNew(appleRow, seen: seen))
    }

    // MARK: - Degenerate inputs

    func testAnEmptyReportClearsTheStoreAndHasNothingNew() {
        XCTAssertEqual(SeenFindings.newFindings(in: [], seen: []).count, 0)
        let standing: Set<String> = ["git\tgit-repos\talpha\t/a"]
        XCTAssertEqual(SeenFindings.newFindings(in: [], seen: standing).count, 0)
        let pruned = SeenFindings.snapshot(afterShowing: "git", findings: [], seen: standing)
        XCTAssertTrue(pruned.isEmpty, "nothing standing means nothing to remember")
    }

    func testAStoreThatWillNotLoadReadsAsNothingSeen() throws {
        // Absent, truncated mid-write, and a file some other version wrote. All three have to
        // fall the same way: showing a standing finding once too often is recoverable, and
        // treating a damaged store as "all seen" would hide a real finding instead.
        XCTAssertTrue(SeenFindings.decode(nil).isEmpty)
        XCTAssertTrue(SeenFindings.decode(Data("{\"schema\":1,\"see".utf8)).isEmpty)
        XCTAssertTrue(SeenFindings.decode(Data("[]".utf8)).isEmpty)
        XCTAssertTrue(SeenFindings.decode(Data(#"{"schema":1}"#.utf8)).isEmpty)

        let finding = try resolution(
            category: "git-repos", light: "git", items: [item("alpha", "/a")]
        )
        XCTAssertTrue(
            SeenFindings.isNew(finding, seen: SeenFindings.decode(nil)),
            "an unreadable store must not silence a finding"
        )
    }

    func testTheStoreRoundTripsThroughItsOwnFormat() throws {
        let seen: Set<String> = ["git\tgit-repos\talpha\t/a", "apple\tmac-app-store\tPages\t"]
        let stored = SeenFindings.Stored(
            schema: SeenFindings.schema, recordedUTC: "2026-09-03T00:00:00Z", seen: seen.sorted()
        )
        let data = try JSONEncoder().encode(stored)
        XCTAssertEqual(SeenFindings.decode(data), seen)
        // snake_case on the way out, matching every other file in the support directory.
        let root = try XCTUnwrap(
            try JSONSerialization.jsonObject(with: data) as? [String: Any]
        )
        XCTAssertNotNil(root["recorded_utc"])
    }
}
