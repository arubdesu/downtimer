import XCTest

@testable import Downtimer

/// Builds report rows the way the daemon writes them, so a test can describe the outline before
/// and after a re-check without a window.
private enum Rows {
    static func finding(
        _ category: String, _ title: String, light: String = "thirdparty", blocking: Bool = true,
        key: String? = nil, items: [String] = []
    ) -> Resolution {
        let itemsJSON = items.map {
            "{\"name\":\"\($0)\",\"path\":\"/repos/\($0)\",\"command\":\"\"}"
        }.joined(separator: ",")
        // The key the daemon writes beside the title: what identity reads when it is there.
        let formsJSON = key.map { "\"title_key\":\"\($0)\"," } ?? ""
        let json = """
        {"category":"\(category)","title":"\(title)",\(formsJSON)"detail":"d","count":\(max(items.count, 1)),
         "command":"","command_note":"","spends_credentials":false,"privileged":false,"tier":3,
         "light":"\(light)","blocks_light":\(blocking),"items":[\(itemsJSON)]}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    static func itemKey(_ category: String, _ finding: String, _ name: String) -> OutlineRowKey {
        .item(category: category, finding: finding, name: name, path: "/repos/\(name)")
    }

    static func request(
        _ key: OutlineRowKey?, category: String, path: String = "", title: String = "the row",
        wasConfirmed: Bool = false, before: [String: LightState]? = ["thirdparty": .fail]
    ) -> RecheckRequest {
        RecheckRequest(
            id: 1, category: category, path: path, key: key, title: title,
            wasConfirmed: wasConfirmed, lightsBefore: before
        )
    }

    static func outcome(
        _ verdict: RecheckVerdict, note: String = "measured",
        disagreement: RecheckDisagreement? = nil, lightPassed: Bool? = nil,
        summary: String? = nil
    ) -> RecheckOutcome {
        // A report when either is asked for: the light's verdict, or the person's summary.
        let report = (lightPassed != nil || summary != nil) ? RecheckReport(
            schema: 1, category: "autopkg-recipes", path: "", outcome: verdict, note: note,
            summary: summary, itemsCleared: nil, itemsLeft: nil, openRows: 0,
            light: "thirdparty", lightReasonsOpen: 0, lightPassed: lightPassed,
            checkedUTC: "2026-10-06T14:03:00Z"
        ) : nil
        return RecheckOutcome(
            verdict: verdict, note: note, report: report, disagreement: disagreement
        )
    }
}

/// A5 and A6: the sentence the pane keeps after a click.
final class RecheckLineTests: XCTestCase {
    private func line(
        _ verdict: RecheckVerdict, _ listing: RecheckListing, wasConfirmed: Bool = false,
        disagreement: RecheckDisagreement? = nil
    ) -> RecheckLine {
        RecheckLine.outcome(
            Rows.outcome(verdict, note: "what was measured", disagreement: disagreement),
            listing: listing, wasConfirmed: wasConfirmed, clock: "14:03", subject: nil
        )
    }

    func testTheLineCarriesTheTimeTheVerdictAndTheReason() {
        let open = line(.open, .blocking).text
        XCTAssertEqual(open, "Re-checked 14:03 — still open: what was measured")
        let unknown = line(.unknown, .blocking).text
        XCTAssertEqual(unknown, "Re-checked 14:03 — could not verify: what was measured")
        let cleared = line(.cleared, .absent).text
        XCTAssertEqual(cleared, "Re-checked 14:03 — cleared: what was measured")
    }

    func testClearedIsSaidOnlyWhenTheRowHasGone() {
        XCTAssertEqual(line(.cleared, .absent).tone, .cleared)
        for listing in [RecheckListing.blocking, .optionalOnly, .unreadable] {
            let shown = line(.cleared, listing)
            XCTAssertNotEqual(shown.tone, .cleared, "\(listing)")
            XCTAssertFalse(shown.headline.hasSuffix("— cleared"), "\(listing): \(shown.headline)")
        }
    }

    func testExitZeroWithTheRowStillListedSaysSoInsteadOfCleared() {
        let shown = line(.cleared, .blocking)
        XCTAssertEqual(
            shown.headline,
            "Re-checked 14:03 — re-check reported cleared, but the row is still listed"
        )
        XCTAssertEqual(shown.tone, .unverified)
    }

    func testOptionalRowsLeftStandingAreNamedRatherThanCalledCleared() {
        let shown = line(.cleared, .optionalOnly)
        XCTAssertTrue(shown.headline.contains("still listed as optional"))
        XCTAssertEqual(shown.tone, .optional)
    }

    func testAnOptionalRowStillOpenNeverDrawsTheFailingSquare() {
        let shown = line(.open, .optionalOnly)
        XCTAssertEqual(shown.tone, .optional)
        XCTAssertTrue(shown.headline.hasSuffix("— still listed as optional"), shown.headline)
        XCTAssertFalse(shown.displayed.contains(RecheckTone.open.marker), shown.displayed)
        XCTAssertTrue(shown.displayed.hasPrefix(RecheckTone.optional.marker))
    }

    func testThePersonsSummaryIsShownInPlaceOfTheLogsNote() {
        let shown = RecheckLine.outcome(
            Rows.outcome(
                .open, note: "autopkg-cache: re-derived from live state; still open: 21 lines",
                summary: "3 cleared, 21 left. AutoPkg's cache is now 2.7 GB."
            ),
            listing: .optionalOnly, wasConfirmed: false, clock: "9:26", subject: nil
        )
        XCTAssertEqual(
            shown.text,
            "Re-checked 9:26 — still listed as optional: 3 cleared, 21 left. AutoPkg's cache is "
                + "now 2.7 GB."
        )
        XCTAssertFalse(shown.text.contains("autopkg-cache"))
        // A report from before the summary existed still says what it measured.
        XCTAssertEqual(line(.open, .blocking).note, "what was measured")
    }

    func testStillOpenWithTheRowGoneSaysSo() {
        let shown = line(.open, .absent)
        XCTAssertTrue(shown.headline.contains("no longer listed"))
        XCTAssertEqual(shown.tone, .unverified)
    }

    func testAConfirmedRowThatStaysFineIsNotCalledCleared() {
        let shown = line(.cleared, .absent, wasConfirmed: true)
        XCTAssertTrue(shown.headline.hasSuffix("still fine, nothing to fix"))
    }

    func testCouldNotVerifyNeverUsesSuccessWordingOrStyling() {
        // Every listing, both kinds of row, and every disagreement: none may borrow a word or a
        // mark from the cleared line. The note is the daemon's and is excluded on purpose - it
        // may well say "cleared" about something else, and is quoted as the reason.
        let success = ["cleared", "fixed", "fine", "pass", "resolved", "done"]
        let disagreements: [RecheckDisagreement?] = [
            nil,
            RecheckDisagreement(exitStatus: .cleared, report: .unknown),
            RecheckDisagreement(exitStatus: .open, report: .unknown),
            RecheckDisagreement(exitStatus: .unknown, report: .cleared),
            RecheckDisagreement(exitStatus: .unknown, report: .open),
        ]
        for listing in [RecheckListing.absent, .blocking, .optionalOnly, .unreadable] {
            for wasConfirmed in [false, true] {
                for disagreement in disagreements {
                    let shown = line(
                        .unknown, listing, wasConfirmed: wasConfirmed, disagreement: disagreement
                    )
                    let disagreed = String(describing: disagreement)
                    let context = "\(listing) confirmed=\(wasConfirmed) disagreement=\(disagreed)"
                    XCTAssertEqual(shown.tone, .unverified, context)
                    XCTAssertNotEqual(shown.tone.marker, RecheckTone.cleared.marker, context)
                    XCTAssertNotEqual(shown.tone.color, RecheckTone.cleared.color, context)
                    let headline = shown.headline.lowercased()
                    for word in success {
                        XCTAssertFalse(headline.contains(word), "\(context): \(shown.headline)")
                    }
                }
            }
        }
    }

    func testADisagreementIsShownWithoutRepeatingTheOverruledWord() {
        let shown = line(
            .open, .blocking, disagreement: RecheckDisagreement(exitStatus: .open, report: .cleared)
        )
        XCTAssertTrue(shown.headline.contains("disagreed with its exit status, which wins"))
        XCTAssertFalse(shown.headline.contains("cleared"))
    }

    func testWhenOneSideCouldNotTellNeitherIsSaidToWin() {
        // "Which wins" here would name the exit status's cleared as what was found.
        let shown = line(
            .unknown, .absent,
            disagreement: RecheckDisagreement(exitStatus: .cleared, report: .unknown)
        )
        XCTAssertEqual(
            shown.headline,
            "Re-checked 14:03 — could not verify (the daemon's report disagreed with its exit "
                + "status, and one of them could not tell)"
        )
        XCTAssertFalse(shown.headline.contains("wins"))
    }

    func testEveryToneButCheckingHasAShapeAndNoTwoShareOne() {
        let tones: [RecheckTone] = [.cleared, .open, .optional, .unverified]
        XCTAssertEqual(Set(tones.map(\.marker)).count, tones.count)
        XCTAssertFalse(tones.contains { $0.marker.isEmpty })
    }

    func testTheAccessibilityLabelCarriesTheWordsNotTheGlyph() {
        let shown = line(.open, .blocking)
        XCTAssertTrue(shown.displayed.hasPrefix(RecheckTone.open.marker))
        XCTAssertEqual(shown.accessibilityLabel, "Re-check result: " + shown.text)
        XCTAssertFalse(shown.accessibilityLabel.contains(RecheckTone.open.marker))
        XCTAssertEqual(RecheckLine.checking.accessibilityLabel, "Re-check in progress")
    }
}

/// From the daemon's stdout to the pane's sentence, for the two answers that must never read as
/// cleared even though the row has gone: exit 0 beside a report that did not look, and a
/// re-check stopped at the ceiling.
final class RecheckAnswerToLineTests: XCTestCase {
    private let category = "autopkg-recipes"
    private let path = "/repos/Foo"

    private func report(outcome: String, note: String) -> String {
        """
        {"schema":1,"category":"\(category)","path":"\(path)","outcome":"\(outcome)",\
        "note":"\(note)","open_rows":null,"light":null,"light_reasons_open":null,\
        "light_passed":null,"checked_utc":"2026-10-06T14:03:00Z"}
        """
    }

    /// Settled against an outline the row has left: the listing that alone lets "cleared" out.
    private func line(
        _ output: String, exit: Int32, signaled: Bool = false, stoppedAfter: TimeInterval? = nil
    ) -> RecheckLine {
        let parsed = RecheckParser.parse(
            output: output, exitStatus: exit, signaled: signaled, stoppedAfter: stoppedAfter,
            category: category, path: path
        )
        return RecheckAftermath.settle(
            Rows.request(nil, category: category, path: path), outcome: parsed.outcome,
            tree: OutlineNode.tree(from: []), reportReadable: true, lightsAfter: nil,
            clock: "14:03", requestIconRefresh: {}
        ).line
    }

    func testExitZeroBesideAReportThatDidNotLookIsNeverCleared() {
        let shown = line(
            report(outcome: "unknown", note: "nothing was published, so nothing was verified"),
            exit: 0
        )
        XCTAssertEqual(shown.tone, .unverified)
        XCTAssertEqual(
            shown.text,
            "Re-checked 14:03 — could not verify (the daemon's report disagreed with its exit "
                + "status, and one of them could not tell): nothing was published, so nothing "
                + "was verified"
        )
    }

    func testAReCheckStoppedAtTheCeilingIsNeverCleared() {
        let shown = line(
            report(outcome: "cleared", note: "override removed"), exit: 0, stoppedAfter: 60
        )
        XCTAssertEqual(shown.tone, .unverified)
        XCTAssertEqual(
            shown.text,
            "Re-checked 14:03 — could not verify: no answer within 60s, so it was stopped"
        )
    }
}

/// A3: what is listed, and where the selection lands, once the report is re-read.
final class RecheckSelectionTests: XCTestCase {
    private let behindAfter = Rows.finding(
        "git-repos", "1 repo(s) behind", light: "git", items: ["b"]
    )
    private let unrelated = Rows.finding("cli-tools", "3 CLI tool(s) behind", items: ["x"])

    func testAClearedItemIsAbsentAndTheSelectionFallsToItsOwnFinding() {
        let after = OutlineNode.tree(from: [behindAfter, unrelated])
        let key = Rows.itemKey("git-repos", "2 repo(s) behind", "a")
        let listing = RecheckListing.of(category: "git-repos", path: "/repos/a", in: after)
        XCTAssertEqual(listing, .absent)
        XCTAssertEqual(
            OutlineSelection.restore(key, in: after),
            .finding(category: "git-repos", title: "1 repo(s) behind"),
            "the finding it belonged to, under its new count - not the first row, not cli-tools"
        )
    }

    func testWhenTheWholeFindingClearsNothingIsSelectedRatherThanAnUnrelatedRow() {
        let after = OutlineNode.tree(from: [unrelated])
        let key = Rows.itemKey("git-repos", "2 repo(s) behind", "a")
        XCTAssertNil(OutlineSelection.restore(key, in: after))
    }

    func testASurvivingItemKeepsItsSelectionThoughItsFindingWasRetitled() {
        let after = OutlineNode.tree(from: [behindAfter])
        let key = Rows.itemKey("git-repos", "2 repo(s) behind", "b")
        let retitled = Rows.itemKey("git-repos", "1 repo(s) behind", "b")
        XCTAssertEqual(OutlineSelection.restore(key, in: after), retitled)
    }

    func testAFindingComesBackToItsOwnRetitledFindingRatherThanTheFirstOne() {
        // The other finding belongs to Apple, which draws above Git, so it is the first heading.
        let earlier = Rows.finding("mac-app-store", "1 app behind", light: "apple", items: ["y"])
        let tree = OutlineNode.tree(from: [behindAfter, earlier])
        let key = OutlineRowKey.finding(category: "git-repos", title: "2 repo(s) behind")
        XCTAssertEqual(
            OutlineSelection.restore(key, in: tree),
            .finding(category: "git-repos", title: "1 repo(s) behind")
        )
    }

    func testTheBlockingFindingIsPreferredOverAnEarlierOptionalOne() {
        let optional = Rows.finding("git-repos", "optional", light: "git", blocking: false)
        let blocking = Rows.finding("git-repos", "blocking", light: "git")
        let tree = OutlineNode.tree(from: [optional, blocking])
        let gone = OutlineRowKey.finding(category: "git-repos", title: "gone")
        let expected = OutlineRowKey.finding(category: "git-repos", title: "blocking")
        XCTAssertEqual(OutlineSelection.restore(gone, in: tree), expected)
    }

    func testAConfirmedRowIsFoundInsideItsCollapsedSection() {
        let group = Verification(
            category: "apple-bundled", title: "1 app Apple signs", count: 1, detail: "",
            items: [ResolutionItem(name: "Safari", path: "/Applications/Safari.app", command: "")]
        )
        let tree = OutlineNode.tree(from: [], verifications: [group])
        let key = OutlineRowKey.verifiedItem(
            category: "apple-bundled", name: "Safari", path: "/Applications/Safari.app"
        )
        XCTAssertEqual(OutlineSelection.restore(key, in: tree), key)
        // And the window can tell which collapsed rows to open on the way to it.
        XCTAssertTrue(tree.contains { OutlineSelection.contains(key, under: $0) })
    }

    func testListingCountsOnlyLiveFindingsAndKnowsBlockingFromOptional() {
        let optional = Rows.finding("mac-app-store", "superseded", light: "apple", blocking: false)
        let tree = OutlineNode.tree(from: [optional])
        let store = "mac-app-store"
        XCTAssertEqual(RecheckListing.of(category: store, path: "", in: tree), .optionalOnly)
        XCTAssertEqual(RecheckListing.of(category: store, path: "", in: nil), .unreadable)
        XCTAssertEqual(RecheckListing.of(category: "git-repos", path: "", in: tree), .absent)

        // Item-scoped: only a finding that still lists that path counts.
        let mixed = OutlineNode.tree(from: [optional, behindAfter])
        let stillThere = RecheckListing.of(category: "git-repos", path: "/repos/b", in: mixed)
        XCTAssertEqual(stillThere, .blocking)
        let cleared = RecheckListing.of(category: "git-repos", path: "/repos/a", in: mixed)
        XCTAssertEqual(cleared, .absent)
    }
}

/// A4: a re-check that moved a square repaints the icon in the same pass.
final class RecheckIconRefreshTests: XCTestCase {
    private let tree = OutlineNode.tree(from: [])

    private func settle(
        _ outcome: RecheckOutcome, before: [String: LightState]?, after: [String: LightState]?
    ) -> (aftermath: RecheckAftermath, requests: Int) {
        var requests = 0
        let aftermath = RecheckAftermath.settle(
            Rows.request(nil, category: "autopkg-recipes", before: before),
            outcome: outcome, tree: tree, reportReadable: true, lightsAfter: after, clock: "14:03",
            requestIconRefresh: { requests += 1 }
        )
        return (aftermath, requests)
    }

    func testALightThatNowPassesAsksForTheIconInTheSamePass() {
        let result = settle(
            Rows.outcome(.cleared),
            before: ["thirdparty": .fail, "git": .pass], after: ["thirdparty": .pass, "git": .pass]
        )
        XCTAssertEqual(result.requests, 1)
        XCTAssertTrue(result.aftermath.refreshIcon)
    }

    func testTheReportSayingPassedIsEnoughWhenStatusCannotBeCompared() {
        let result = settle(
            Rows.outcome(.cleared, lightPassed: true), before: ["thirdparty": .fail], after: nil
        )
        XCTAssertEqual(result.requests, 1)
    }

    func testARetiredVerdictIsAsMuchAChangeAsAPass() {
        // A light that never said why it failed is drawn unknown once its last row closes.
        let result = settle(
            Rows.outcome(.cleared), before: ["git": .fail], after: ["git": .unknown]
        )
        XCTAssertEqual(result.requests, 1)
    }

    func testNothingMovedAsksForNothing() {
        let result = settle(
            Rows.outcome(.open, lightPassed: false),
            before: ["thirdparty": .fail], after: ["thirdparty": .fail]
        )
        XCTAssertEqual(result.requests, 0)
        XCTAssertFalse(result.aftermath.refreshIcon)
    }

    func testALightThatAlreadyPassedIsNotRepaintedForNothing() {
        let result = settle(
            Rows.outcome(.cleared, lightPassed: true),
            before: ["thirdparty": .pass], after: ["thirdparty": .pass]
        )
        XCTAssertEqual(result.requests, 0)
    }
}

/// A2: the line's lifetime, and A3's selection kept through `settle`.
final class RecheckPaneLifetimeTests: XCTestCase {
    /// After the re-check: "Foo" cleared out of a finding that listed "Foo" and "Bar".
    private let findingAfter = Rows.finding(
        "autopkg-recipes", "1 recipe(s) unused", items: ["Bar"]
    )

    private var subject: OutlineRowKey {
        Rows.itemKey("autopkg-recipes", "2 recipe(s) unused", "Foo")
    }

    private var fooRequest: RecheckRequest {
        Rows.request(subject, category: "autopkg-recipes", path: "/repos/Foo", title: "Foo")
    }

    private func clearedAftermath(_ request: RecheckRequest) -> RecheckAftermath {
        RecheckAftermath.settle(
            request, outcome: Rows.outcome(.cleared), tree: OutlineNode.tree(from: [findingAfter]),
            reportReadable: true, lightsAfter: ["thirdparty": .fail], clock: "14:03",
            requestIconRefresh: {}
        )
    }

    func testTheLineSurvivesTheReloadThatFollowsAndClearsWhenTheSelectionChanges() {
        let request = fooRequest
        var pane = RecheckPaneState()
        pane.begin(request)
        XCTAssertEqual(pane.line, .checking, "the click answers at once")
        let aftermath = clearedAftermath(request)
        XCTAssertTrue(pane.finish(request, aftermath))
        // The reload put the selection on the surviving finding itself, then AppKit reported it.
        pane.follow(aftermath.selection)
        pane.select(aftermath.selection)
        XCTAssertEqual(pane.line, aftermath.line, "the window's own re-selection is not a change")
        // A second reload from the directory watcher, landing on the same row.
        pane.follow(aftermath.selection)
        XCTAssertEqual(pane.line, aftermath.line)
        pane.select(.finding(category: "cli-tools", title: "something else"))
        XCTAssertNil(pane.line, "the operator chose another row")
    }

    func testAClearedItemNamesItselfOnTheFindingItLeaves() {
        let aftermath = clearedAftermath(fooRequest)
        let parent = OutlineRowKey.finding(category: "autopkg-recipes", title: "1 recipe(s) unused")
        XCTAssertEqual(aftermath.selection, parent)
        // "cleared" on the surviving finding would read as the finding being cleared.
        XCTAssertEqual(aftermath.line.headline, "Re-checked Foo at 14:03 — cleared")
        XCTAssertEqual(aftermath.line.tone, .cleared)
    }

    func testARowStillSelectedIsNotNamedAgain() {
        let survivor = Rows.itemKey("autopkg-recipes", "1 recipe(s) unused", "Bar")
        let request = Rows.request(survivor, category: "autopkg-recipes", path: "/repos/Bar")
        let aftermath = RecheckAftermath.settle(
            request, outcome: Rows.outcome(.open), tree: OutlineNode.tree(from: [findingAfter]),
            reportReadable: true, lightsAfter: nil, clock: "14:03", requestIconRefresh: {}
        )
        XCTAssertEqual(aftermath.selection, survivor)
        XCTAssertEqual(aftermath.line.headline, "Re-checked 14:03 — still open")
    }

    func testARetitledFindingIsNotNamedByItsOldCount() {
        let asked = OutlineRowKey.finding(category: "git-repos", title: "2 repo(s) behind")
        let request = Rows.request(asked, category: "git-repos", title: "2 repo(s) behind")
        let aftermath = RecheckAftermath.settle(
            request, outcome: Rows.outcome(.open),
            tree: OutlineNode.tree(from: [
                Rows.finding("git-repos", "1 repo(s) behind", light: "git", items: ["b"]),
            ]),
            reportReadable: true, lightsAfter: nil, clock: "9:26", requestIconRefresh: {}
        )
        XCTAssertEqual(
            aftermath.selection, .finding(category: "git-repos", title: "1 repo(s) behind")
        )
        XCTAssertEqual(aftermath.line.headline, "Re-checked 9:26 — still open")
    }

    func testAnAnswerArrivingAfterTheOperatorMovedIsNotShownOnTheirRow() {
        let request = Rows.request(subject, category: "autopkg-recipes", path: "/repos/Foo")
        var pane = RecheckPaneState()
        pane.begin(request)
        pane.select(.finding(category: "cli-tools", title: "elsewhere"))
        XCTAssertFalse(pane.finish(request, clearedAftermath(request)))
        XCTAssertNil(pane.line)
    }

    func testANewerClickSupersedesAnOlderOne() {
        var pane = RecheckPaneState()
        let first = Rows.request(subject, category: "autopkg-recipes")
        let second = RecheckRequest(
            id: 2, category: first.category, path: first.path, key: first.key, title: first.title,
            wasConfirmed: false, lightsBefore: nil
        )
        pane.begin(first)
        pane.begin(second)
        XCTAssertFalse(pane.finish(first, clearedAftermath(first)))
        XCTAssertTrue(pane.finish(second, clearedAftermath(second)))
    }

    func testALineWithNothingLeftToSelectStaysUntilARowIsChosen() {
        let request = fooRequest
        let aftermath = RecheckAftermath.settle(
            request, outcome: Rows.outcome(.cleared), tree: OutlineNode.tree(from: []),
            reportReadable: true, lightsAfter: nil, clock: "14:03", requestIconRefresh: {}
        )
        XCTAssertNil(aftermath.selection, "the finding went too; nothing unrelated is selected")
        var pane = RecheckPaneState()
        pane.begin(request)
        pane.finish(request, aftermath)
        pane.follow(nil)
        pane.select(nil)
        XCTAssertEqual(pane.line, aftermath.line, "still nothing selected is not a change")
        pane.select(.finding(category: "cli-tools", title: "next"))
        XCTAssertNil(pane.line)
    }

    func testDismissingDropsAPendingAnswerToo() {
        // A sidebar click or the window closing: the next answer belongs to nobody.
        let request = Rows.request(subject, category: "autopkg-recipes")
        var pane = RecheckPaneState()
        pane.begin(request)
        pane.dismiss()
        XCTAssertFalse(pane.isAttached(request))
    }
}

/// What stays struck through after a reload is decided by what a row is about, not its title.
final class ResolvedHistoryTests: XCTestCase {
    private func tree(_ findings: Resolution...) -> [OutlineNode] {
        OutlineNode.tree(from: findings)
    }

    private func struck(_ before: [OutlineNode], _ after: [OutlineNode]) -> [String] {
        ResolvedHistory.update([], before: before, after: after).map(\.title)
    }

    func testAFindingWhoseCountMovedIsNotStruckThroughOnlyItsClosedItemIs() {
        let before = tree(Rows.finding("git-repos", "3 repo(s) behind", items: ["a", "b", "c"]))
        let after = tree(Rows.finding("git-repos", "2 repo(s) behind", items: ["a", "b"]))
        XCTAssertEqual(struck(before, after), ["c"])
    }

    func testAFindingWhoseCountCrossedOneIsNotStruckThroughOnlyItsClosedItemIs() {
        // "2 repos behind" to "1 repo behind" changes a word, which masking the digits does not
        // absorb; the key is the same at both counts and is what identity reads.
        let key = "git-repos.behind-upstream"
        let before = tree(Rows.finding("git-repos", "2 repos behind", key: key, items: ["a", "b"]))
        let after = tree(Rows.finding("git-repos", "1 repo behind", key: key, items: ["a"]))
        XCTAssertEqual(struck(before, after), ["b"])
    }

    func testAFindingABuildRewordedIsNotStruckThrough() {
        // The daemon was updated between two loads and says the same finding in new words. Read
        // by wording, the old title would be struck through as if it had closed.
        let key = "git-repos.behind-upstream"
        let before = tree(
            Rows.finding("git-repos", "2 repos on the default branch but behind", key: key,
                         items: ["a", "b"])
        )
        let after = tree(
            Rows.finding("git-repos", "2 repos behind their remote's default", key: key,
                         items: ["a", "b"])
        )
        XCTAssertEqual(struck(before, after), [])
    }

    func testAFindingThatClosedIsStruckThroughWithItsItems() {
        let before = tree(
            Rows.finding("git-repos", "1 repo(s) behind", items: ["a"]),
            Rows.finding("git-repos", "1 repo(s) dirty", items: ["b"])
        )
        let after = tree(Rows.finding("git-repos", "1 repo(s) dirty", items: ["b"]))
        XCTAssertEqual(struck(before, after), ["\u{25A0}  1 repo(s) behind", "a"])
    }

    func testAnItemMovedToAnotherFindingOfItsCategoryIsStillListed() {
        let before = tree(
            Rows.finding("git-repos", "1 repo(s) unpushed", items: ["a"]),
            Rows.finding("git-repos", "1 repo(s) off default", items: ["b"])
        )
        let after = tree(Rows.finding("git-repos", "2 repo(s) off default", items: ["a", "b"]))
        XCTAssertEqual(struck(before, after), ["\u{25A0}  1 repo(s) unpushed"])
    }

    func testABlockingFindingEmptiedIntoAnOptionalOneIsStruckThrough() {
        let before = tree(Rows.finding("git-repos", "1 repo(s) behind", items: ["a"]))
        let after = tree(
            Rows.finding("git-repos", "1 repo(s) behind", blocking: false, items: ["a"])
        )
        XCTAssertEqual(struck(before, after), ["\u{25A0}  1 repo(s) behind"])
    }

    func testAStruckRowThatComesBackLeavesTheHistory() {
        let listed = tree(Rows.finding("git-repos", "2 repo(s) behind", items: ["a", "b"]))
        let fewer = tree(Rows.finding("git-repos", "1 repo(s) behind", items: ["a"]))
        let history = ResolvedHistory.update([], before: listed, after: fewer)
        XCTAssertEqual(history.map(\.title), ["b"])
        let back = ResolvedHistory.update(history, before: fewer, after: listed)
        XCTAssertEqual(back, [])
    }
}
