import AppKit
import XCTest

@testable import Downtimer

/// T3's outline: *Checked* holds the waiting rows beside what was confirmed fine, a repo or app
/// two findings point at gets one heading, rows sort blocking first and then by easy wins, a
/// finding heading's pane leads with its first sentence with the rest under *More*, both windows
/// draw one pane model, the ranking table marks expert rows beside the code's rules, and a
/// category nobody could check stays apart from one a setting switched off.
@MainActor
final class QuestOutlineTests: XCTestCase {
    private typealias Item = SideQuestFixtures.Item

    private func finding(
        _ category: String, title: String? = nil, blocks: Bool = false, actionable: Bool = true,
        detail: String = "First sentence. Second sentence.", note: String = "",
        command: String = "", light: String = "git", items: [Item]
    ) -> String {
        let rows = items.map {
            #"{"name":"\#($0.name)","path":"\#($0.path)","command":"\#($0.command)"}"#
        }
        return """
        {"category":"\(category)","title":"\(title ?? category + " finding")",\
        "detail":"\(detail)","count":\(max(items.count, 1)),"command":"\(command)",\
        "command_note":"\(note)","spends_credentials":false,"privileged":false,"tier":1,\
        "light":"\(light)","blocks_light":\(blocks),"actionable":\(actionable),\
        "walkthrough":"","items":[\(rows.joined(separator: ","))]}
        """
    }

    private func report(
        _ findings: [String], verifications: String = "[]", checked: String = "[]",
        extra: String = ""
    ) -> ResolutionReport {
        let json = """
        {"schema":1,"generated_utc":"2026-12-17T00:00:00Z","resolutions":[\
        \(findings.joined(separator: ","))],"verifications":\(verifications),\
        "checked":\(checked)\(extra)}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    private static let confirmed = """
        [{"category":"git-repos","title":"2 repos clean","count":2,"detail":"",\
        "items":[{"name":"a","path":"/r/a","command":""},{"name":"b","path":"/r/b","command":""}]}]
        """

    // MARK: - Checked

    /// A finding with nothing to do now leaves its light and sits under *Checked* with the
    /// confirmed groups, and the heading counts everything the report tracks, work included.
    func testWaitingFindingsGoUnderCheckedWhichCountsEverythingTracked() {
        let source = report([
            finding("git-repos", blocks: true, items: [Item(name: "x", path: "/r/x", command: "")]),
            finding("rosetta", actionable: false, light: "thirdparty",
                    items: [Item(name: "Old", path: "/Applications/Old.app", command: "")]),
        ], verifications: Self.confirmed)
        let tree = OutlineNode.tree(from: source.resolutions, verifications: source.verifications)
        XCTAssertEqual(tree.map(\.title).first, "Git — 1 to fix")
        XCTAssertFalse(tree.contains { $0.title.hasPrefix("Third-party") },
                       "a light holding only waiting work is not drawn as work")
        guard case .confirmed(let waiting, let groups, let tracked)? = tree.last else {
            return XCTFail("Checked is the last row")
        }
        XCTAssertEqual(waiting.map(\.category), ["rosetta"])
        XCTAssertEqual(groups.count, 1)
        XCTAssertEqual(tracked, 4, "1 to fix, 1 waiting and 2 fine")
        XCTAssertEqual(tree.last?.title, "Checked — 4 things tracked: 2 fine, 1 waiting")
        XCTAssertTrue(tree.last?.isConfirmed == true, "Checked arrives collapsed")
        // The waiting finding is still a finding heading, so a click and a landing reach it.
        let target = SidebarModel.target(for: .rosetta, in: tree)
        guard case .finding(let found)? = target else { return XCTFail("no target for Rosetta") }
        XCTAssertEqual(found.category, "rosetta")
        // And a re-check asking about it finds it listed, never cleared because it moved.
        XCTAssertEqual(
            RecheckListing.of(category: "rosetta", path: "", in: tree), .optionalOnly
        )
    }

    // MARK: - Things

    /// Two findings pointing at one repo give it one heading with both items under it, drawn
    /// above the first of them; an item only one finding names stays under its finding.
    func testARepoTwoFindingsShareGetsOneHeadingAndItsItemsMove() {
        let source = report([
            finding("git-repos", title: "2 repos behind", items: [
                Item(name: "utilities 3 behind", path: "/r/utilities", command: "git pull"),
                Item(name: "solo 1 behind", path: "/r/solo", command: "git pull"),
            ]),
            finding("pre-commit", title: "hook pins behind", items: [
                Item(name: "utilities", path: "/r/utilities", command: "pre-commit autoupdate"),
            ]),
        ])
        let light = OutlineNode.tree(from: source.resolutions)[0]
        let rows = light.children
        guard case .thing(let thing) = rows[0] else { return XCTFail("the repo heading leads") }
        XCTAssertEqual(thing.name, "utilities")
        XCTAssertEqual(rows[0].title, "\u{25AB}  utilities — 2 findings")
        XCTAssertEqual(rows[0].children.map(\.title), [
            "\u{25AB}  2 repos behind: utilities 3 behind",
            "\u{25AB}  hook pins behind: utilities",
        ])
        // The finding headings stay, for the menu and the re-check, saying what moved.
        XCTAssertEqual(rows[1].title, "\u{25AB}  2 repos behind — optional — 1 under its repo or app above")
        XCTAssertEqual(rows[1].children.map(\.title), ["solo 1 behind"])
        XCTAssertTrue(rows[2].children.isEmpty)
        // An entry is its item for selection: the same key, the same command.
        let entry = rows[0].children[0]
        XCTAssertEqual(
            OutlineRowKey(entry),
            .item(category: "git-repos", finding: "2 repos behind", name: "utilities 3 behind",
                  path: "/r/utilities")
        )
        XCTAssertEqual(entry.command, "git pull")
        XCTAssertEqual(OutlineSelection.flatten([light]).filter {
            $0.key == OutlineRowKey(entry)
        }.count, 1, "an item is drawn once, never under its finding and its repo both")
    }

    /// Without a second finding there is no heading: one row per thing already.
    func testAThingOneFindingNamesGetsNoHeading() {
        let source = report([finding("git-repos", items: [
            Item(name: "a", path: "/r/a", command: ""), Item(name: "b", path: "/r/b", command: ""),
        ])])
        let rows = OutlineNode.tree(from: source.resolutions)[0].children
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(rows[0].children.count, 2)
    }

    // MARK: - Order

    /// Blocking first, then the table's Impact minus Effort, highest first, then lower Effort;
    /// with no table the daemon's order stands after the blocking split.
    func testRowsSortBlockingFirstThenEasyWins() throws {
        let ranking = try SideQuestFixtures.ranking()
        let source = report([
            finding("autopkg-recipes", items: []),  // effort 3, impact 1: -2
            finding("cli-tools", items: []),  // 2, 2: 0
            finding("unused-apps", items: []),  // 1, 2: 1
            finding("mac-app-store", items: []),  // 1, 3: 2
            finding("git-repos", blocks: true, items: []),  // blocking
        ])
        let ranked = OutlineOrder.sorted(source.resolutions, ranking: ranking).map(\.category)
        XCTAssertEqual(
            ranked, ["git-repos", "mac-app-store", "unused-apps", "cli-tools", "autopkg-recipes"]
        )
        let unranked = OutlineOrder.sorted(source.resolutions, ranking: nil).map(\.category)
        XCTAssertEqual(
            unranked, ["git-repos", "autopkg-recipes", "cli-tools", "unused-apps", "mac-app-store"]
        )
    }

    // MARK: - The pane

    /// The finding heading leads with its first sentence, the rest and the command note under
    /// *More*; a version or a decimal does not end the sentence.
    func testTheHeadingPaneLeadsWithTheFirstSentence() {
        let split = PaneContent.firstSentence(
            of: "The cache holds 27.7 GB, e.g. from 2.43.7 downloads. Clear what you like."
        )
        XCTAssertEqual(split.first, "The cache holds 27.7 GB, e.g. from 2.43.7 downloads.")
        XCTAssertEqual(split.rest, "Clear what you like.")
        let row = report([finding("git-repos", note: "A note.", items: [])]).resolutions[0]
        let pane = PaneContent.of(.finding(row), outlineShowsParent: true)
        XCTAssertEqual(pane.summary, OutlineNode.finding(row).title + "\n\nFirst sentence.")
        XCTAssertEqual(pane.more, "Second sentence.\n\nA note.")
        XCTAssertEqual(pane.detail(expanded: false), pane.summary)
        XCTAssertEqual(pane.detail(expanded: true), pane.summary + "\n\n" + pane.more)
        let single = report([finding("git-repos", detail: "Only.", items: [])]).resolutions[0]
        XCTAssertEqual(PaneContent.of(.finding(single), outlineShowsParent: true).more, "", "nothing more draws no More")
    }

    /// *More* in the Resolutions pane opens the rest under the first sentence and stays open
    /// on the next selection.
    func testMoreOpensTheRestInTheResolutionsPane() {
        let preferences = LayoutPreferences()
        preferences.values[AppConfig.hidesOptionalPreferenceKey] = false
        let window = ResolutionWindow(config: { AppConfig() }, preferences: preferences)
        let source = report([finding("git-repos", blocks: true, items: [])])
        _ = window.contentView(showing: source)
        XCTAssertTrue(window.land(on: .finding(category: "git-repos", title: "git-repos finding")))
        let pane = PaneContent.of(.finding(source.resolutions[0]), outlineShowsParent: true)
        XCTAssertEqual(window.paneDetailText, pane.summary)
        window.toggleMore()
        XCTAssertEqual(window.paneDetailText, pane.detail(expanded: true))
    }

    /// One item read in both windows. The Side Quests panel and the Resolutions pane draw the
    /// same `PaneContent`, so the command, the note and the walkthrough cannot drift apart; only
    /// the summary differs, by what each window already shows. The Resolutions outline shows the
    /// finding above the item, so the pane says the item's title alone and what was measured
    /// leads *More*; the panel has no outline, so it names the finding and what was measured.
    func testBothWindowsDrawTheSamePaneBarWhatTheOutlineShows() {
        let rows = [finding("pre-commit", note: "A note.", items: [
            Item(name: "hook", path: "/r/repo", command: "pre-commit autoupdate"),
        ])]
        let data = SideQuestFixtures.reportData(rows)
        var environment = SideQuestsModel.Environment()
        environment.readReport = { data }
        environment.loadRanking = { nil }
        environment.reduceMotion = { true }
        environment.walkthroughDocument = { nil }
        environment.roll = { 0 }
        let wheel = SideQuestsModel(environment: environment)
        wheel.reload()
        wheel.spinWheel()
        let sideQuests = try? XCTUnwrap(wheel.landedPane)

        let preferences = LayoutPreferences()
        preferences.values[AppConfig.hidesOptionalPreferenceKey] = false
        let window = ResolutionWindow(config: { AppConfig() }, preferences: preferences)
        let source = report(rows)
        _ = window.contentView(showing: source)
        let key = OutlineRowKey.item(
            category: "pre-commit", finding: "pre-commit finding", name: "hook", path: "/r/repo"
        )
        XCTAssertTrue(window.land(on: key))
        let row = source.resolutions[0]
        let node = OutlineNode.item(row.items[0], parent: row)
        let resolutions = PaneContent.of(node, outlineShowsParent: true)
        XCTAssertEqual(window.paneDetailText, resolutions.summary, "the window passes true")
        XCTAssertEqual(resolutions.summary, "hook", "the item's own title, nothing the outline shows")
        XCTAssertEqual(resolutions.more, "First sentence.\n\nSecond sentence.\n\nA note.")

        XCTAssertEqual(sideQuests, PaneContent.of(node, outlineShowsParent: false),
                       "the panel passes false")
        XCTAssertEqual(
            sideQuests?.summary,
            "hook\n\n" + OutlineNode.finding(row).title + "\n\nFirst sentence.",
            "no outline above the panel, so it names the finding and what was measured"
        )
        XCTAssertEqual(sideQuests?.more, "Second sentence.\n\nA note.")
        for pane in [sideQuests, resolutions] {
            XCTAssertEqual(pane?.commandLine, "$ pre-commit autoupdate")
            XCTAssertEqual(pane?.note, "/r/repo")
        }
    }

    /// A first sentence that only restates the item's title, as the App Store finding's
    /// "DaisyDisk 4.34.3 < 4.34.5" restates its item "DaisyDisk 4.34.3 -> 4.34.5", is left out
    /// in both windows, so the Resolutions pane draws no *More* for a duplicate.
    func testAFirstSentenceThatRestatesTheItemIsLeftOut() {
        let rows = [finding(
            "mac-app-store", title: "1 App Store app behind the store",
            detail: "DaisyDisk 4.34.3 < 4.34.5", items: [
                Item(name: "DaisyDisk 4.34.3 -> 4.34.5", path: "/Applications/DaisyDisk.app"),
            ]
        )]
        let row = report(rows).resolutions[0]
        let node = OutlineNode.item(row.items[0], parent: row)
        let resolutions = PaneContent.of(node, outlineShowsParent: true)
        XCTAssertEqual(resolutions.summary, "DaisyDisk 4.34.3 -> 4.34.5")
        XCTAssertEqual(resolutions.more, "", "a duplicate draws no More")
        let sideQuests = PaneContent.of(node, outlineShowsParent: false)
        XCTAssertEqual(
            sideQuests.summary,
            "DaisyDisk 4.34.3 -> 4.34.5\n\n" + OutlineNode.finding(row).title,
            "the panel still names the finding, not the duplicate"
        )
        XCTAssertTrue(PaneContent.restates("Tool 1.2 → 1.3.", "tool 1.2 >= 1.3"))
        XCTAssertFalse(PaneContent.restates("Tool 1.2 < 1.3", "Tool 1.2 -> 1.4"))
        XCTAssertFalse(PaneContent.restates("", ""), "an empty sentence restates nothing")
    }

    /// An item whose name counts its tools carries the list in its own `detail`, and both
    /// windows draw it right after the name: the outline shows the name alone, cut short.
    func testAnItemsOwnDetailFollowsItsNameInBothWindows() {
        let listed = "aws 2.44.3 -> 2.44.5, aws_completer 2.44.3 -> 2.44.5."
        let row = finding("cli-tools", items: []).replacingOccurrences(
            of: #""items":[]"#,
            with: #""items":[{"name":"aws and aws_completer 2.44.3 -> 2.44.5","#
                + #""path":"/usr/local/bin/aws","command":"","detail":"\#(listed)"}]"#
        )
        let resolution = report([row]).resolutions[0]
        XCTAssertEqual(resolution.items[0].detail, listed, "the daemon's `detail` is decoded")
        let node = OutlineNode.item(resolution.items[0], parent: resolution)
        XCTAssertEqual(
            PaneContent.of(node, outlineShowsParent: true).summary,
            "aws and aws_completer 2.44.3 -> 2.44.5\n\n" + listed
        )
        XCTAssertEqual(
            PaneContent.of(node, outlineShowsParent: false).summary,
            "aws and aws_completer 2.44.3 -> 2.44.5\n\n" + listed + "\n\n"
                + OutlineNode.finding(resolution).title + "\n\nFirst sentence."
        )
    }

    // MARK: - Expert

    /// Either the table or a code rule marks a row: the table's ticked category hides a row no
    /// code rule matches, and a code rule hides a row the table leaves alone, which the running
    /// list names.
    func testTheTableOrACodeRuleMarksARowExpert() throws {
        let ranking = try SideQuestFixtures.ranking()
        let rows = report([
            finding("git-repos", command: "git pull", items: []),  // ticked in the table
            finding("unused-apps", command: "gh repo sync me/x", items: []),  // code rule only
            finding("mac-app-store", command: "open macappstore://", items: []),  // neither
        ]).resolutions
        XCTAssertTrue(ExpertKnowledge.hiddenFromMainWindow(rows[0], expert: false, ranking: ranking))
        XCTAssertFalse(ExpertKnowledge.hiddenFromMainWindow(rows[0], expert: false, ranking: nil),
                       "with no table only the code's rules decide")
        XCTAssertTrue(ExpertKnowledge.hiddenFromMainWindow(rows[1], expert: false, ranking: ranking))
        XCTAssertFalse(ExpertKnowledge.hiddenFromMainWindow(rows[2], expert: false, ranking: ranking))
        let beyond = ExpertKnowledge.beyondTable(rows, ranking: ranking)
        XCTAssertEqual(beyond.map(\.finding.category), ["unused-apps"])
        XCTAssertEqual(beyond.map(\.rule), ["rewrites a remote"])
        let help = ExpertKnowledge.switchHelp(beyond: beyond)
        for rule in ExpertKnowledge.rules {
            XCTAssertTrue(help.contains(rule.name), "the switch's help omits \(rule.name)")
        }
        XCTAssertTrue(help.contains("Unused apps (rewrites a remote)"), help)
    }

    /// The window and the switch's help both follow the table it was given.
    func testTheWindowHidesWhatTheTableMarks() throws {
        let ranking = try SideQuestFixtures.ranking()
        let preferences = LayoutPreferences()
        preferences.values[AppConfig.hidesOptionalPreferenceKey] = false
        let window = ResolutionWindow(
            config: { AppConfig() }, preferences: preferences, ranking: { ranking }
        )
        _ = window.contentView(showing: report([
            finding("git-repos", command: "git pull", items: []),
            finding("mac-app-store", command: "open macappstore://", items: []),
        ]))
        let shown = window.selectableRows.compactMap { key -> String? in
            guard case .finding(let category, _) = key else { return nil }
            return category
        }
        XCTAssertEqual(shown, ["mac-app-store"])
        XCTAssertTrue(window.display.expertHelp.contains("nothing the table does not"))
    }

    // MARK: - Not checked

    /// A category a setting switched off reads *switched off* with the setting; one nobody
    /// could check reads *not checked*; the report keeps `checks_off` for the lights that are on.
    func testASwitchedOffCheckIsToldApartFromOneThatCouldNotRun() {
        let source = report([], extra: #","checks_off":{"terraform":"GitToolchainRepos"}"#)
        XCTAssertEqual(source.checksOff, ["terraform": "GitToolchainRepos"])
        let sections = SidebarModel.sections(
            resolutions: [], verifications: [], checked: [], checksOff: source.checksOff
        )
        let verdicts = Dictionary(
            uniqueKeysWithValues: sections.flatMap(\.rows).map { ($0.category, $0.verdict.summary) }
        )
        XCTAssertEqual(verdicts[.terraform], "switched off")
        XCTAssertEqual(verdicts[.precommit], "not checked")
        XCTAssertTrue(SidebarVerdict.switchedOff("GitToolchainRepos").reasonNoActionIsNeeded
            .contains("GitToolchainRepos"))
        XCTAssertTrue(source.withoutLights(["git"]).checksOff.isEmpty,
                      "a light switched off takes its switched-off checks with it")
    }
}
