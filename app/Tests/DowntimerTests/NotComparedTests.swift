import AppKit
import XCTest

@testable import Downtimer

/// T4's dimmed finding heading: what a check could not compare, after its category's findings, with
/// no ■ or ▫ and nothing to copy, its rows grouped by reason. The sidebar's verdict line counts it,
/// *Hide Complete* hides it and *Show All* brings it back. And T5's *Open in Help* link, which maps
/// a walkthrough key to its Help page.
@MainActor
final class NotComparedTests: XCTestCase {
    nonisolated private static let finding = """
        {"category":"cli-tools","title":"3 command-line tools behind upstream",\
        "detail":"Behind. More.","count":3,"command":"","command_note":"",\
        "spends_credentials":false,"privileged":false,"tier":2,"light":"thirdparty",\
        "blocks_light":true,"actionable":true,"walkthrough":"","items":[\
        {"name":"a","path":"/bin/a","command":""},{"name":"b","path":"/bin/b","command":""},\
        {"name":"c","path":"/bin/c","command":""}]}
        """

    nonisolated private static let rollup = """
        [{"category":"cli-tools","light":"thirdparty","title":"3 CLI tools not compared",\
        "count":3,"detail":"1 of 6 CLI tools were compared. 2 of Apple's own are excluded.",\
        "compared":1,"out_of_scope":0,"groups":[\
        {"reason":"no_recipe","label":"No recipe this Mac can run","meaning":"No recipe.",\
        "remedy":"Write one.","excluded":false,"count":2,"items":[\
        {"name":"ruff","path":"/Users/x/.local/bin/ruff","command":""},\
        {"name":"amp","path":"/Users/x/.amp/bin/amp","command":""}]},\
        {"reason":"version_unreadable","label":"Version unreadable without running it",\
        "meaning":"Unread.","remedy":"Turn on the AutopkgCliExecuteVersionFlag setting.",\
        "excluded":false,"count":1,"items":[{"name":"gpg — newest 2.5","path":"/bin/gpg",\
        "command":""}]},\
        {"reason":"apple","label":"Apple's own copies","meaning":"macOS ships these.",\
        "remedy":"","excluded":true,"count":2,"items":[\
        {"name":"jq","path":"/usr/bin/jq","command":""},\
        {"name":"ggrep","path":"/usr/local/bin/ggrep","command":""}]}]}]
        """

    private func report(findings: [String] = [finding], rollup: String? = rollup) -> ResolutionReport {
        let extra = rollup.map { #","not_compared":\#($0)"# } ?? ""
        let json = """
        {"schema":1,"generated_utc":"2026-12-17T00:00:00Z","resolutions":[\
        \(findings.joined(separator: ","))],"verifications":[],"checked":["cli-tools"]\(extra)}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return ResolutionReport.decode(Data(json.utf8))!
    }

    private func heading(in tree: [OutlineNode]) -> OutlineNode? {
        tree.flatMap(\.children).first { if case .notCompared = $0 { true } else { false } }
    }

    // MARK: - The report

    func testTheReportDecodesTheRollupAndAnOlderReportHasNone() {
        XCTAssertEqual(report().notCompared.map(\.count), [3])
        XCTAssertEqual(report(rollup: nil).notCompared.count, 0)
        // Survives the window's light filter for a light that is on, and goes with one off.
        XCTAssertEqual(report().withoutLights(["git"]).notCompared.count, 1)
        XCTAssertEqual(report().withoutLights(["thirdparty"]).notCompared.count, 0)
    }

    // MARK: - The outline

    func testTheHeadingFollowsTheFindingsWithNoMarkerAndNothingToCopy() throws {
        let source = report()
        let tree = OutlineNode.tree(from: source.resolutions, notCompared: source.notCompared)
        let light = try XCTUnwrap(tree.first)
        let titles = light.children.map(\.title)
        XCTAssertEqual(titles.count, 2)
        XCTAssertTrue(titles[0].hasPrefix("\u{25A0}"), "the real finding first")
        XCTAssertEqual(titles[1], "3 CLI tools not compared")
        let node = try XCTUnwrap(heading(in: tree))
        XCTAssertFalse(node.title.contains("\u{25A0}") || node.title.contains("\u{25AB}"))
        XCTAssertEqual(node.command, "")
        XCTAssertNil(node.blocksLight, "not work, so neither blocking nor optional")
        XCTAssertTrue(node.isNotCompared)
        // The light's heading counts work only: the dimmed heading adds nothing to it.
        XCTAssertEqual(light.title, "Third-party — 3 to fix")
    }

    func testItsRowsAreGroupedByReasonEachCountExpandingToTheNames() throws {
        let source = report()
        let node = try XCTUnwrap(heading(in: OutlineNode.tree(
            from: source.resolutions, notCompared: source.notCompared
        )))
        XCTAssertEqual(node.children.map(\.title), [
            "No recipe this Mac can run: 2",
            "Version unreadable without running it: 1",
            "Apple's own copies: 2 — excluded, not a gap",
        ])
        XCTAssertEqual(node.children[0].children.map(\.title), ["ruff", "amp"])
        XCTAssertEqual(node.children[0].children[0].path, "/Users/x/.local/bin/ruff")
        XCTAssertTrue(node.children.allSatisfy(\.staysCollapsed), "a reason opens on a click")
        XCTAssertFalse(node.staysCollapsed, "the heading opens to its reasons")
        XCTAssertTrue(node.children.flatMap(\.children).allSatisfy { $0.command.isEmpty })
    }

    func testALightWithOnlyADimmedHeadingIsStillDrawn() {
        let source = report(findings: [])
        let tree = OutlineNode.tree(from: source.resolutions, notCompared: source.notCompared)
        XCTAssertEqual(tree.count, 1)
        XCTAssertNotNil(heading(in: tree))
    }

    func testTheHeadingIsNeverStruckThroughAndItsRowsRestore() throws {
        let source = report()
        let tree = OutlineNode.tree(from: source.resolutions, notCompared: source.notCompared)
        let node = try XCTUnwrap(heading(in: tree))
        XCTAssertNil(ResolvedHistory.identity(of: node))
        XCTAssertEqual(
            ResolvedHistory.update([], before: tree, after: OutlineNode.tree(from: source.resolutions)),
            [], "hiding the heading is not fixing it"
        )
        let item = try XCTUnwrap(OutlineRowKey(node.children[0].children[1]))
        XCTAssertEqual(OutlineSelection.restore(item, in: tree), item)
        // A tool that left its reason lands on the reason, then on the heading.
        let gone = OutlineRowKey.notCompared(
            category: "cli-tools", reason: "no_recipe", name: "gone", path: "/gone"
        )
        XCTAssertEqual(OutlineSelection.restore(gone, in: tree), OutlineRowKey(node.children[0]))
    }

    // MARK: - The pane

    func testThePaneSaysWhatEachReasonMeansAndItsOneRemedyWithNothingToCopy() throws {
        let source = report()
        let node = try XCTUnwrap(heading(in: OutlineNode.tree(
            from: source.resolutions, notCompared: source.notCompared
        )))
        let headingPane = PaneContent.of(node, outlineShowsParent: true)
        XCTAssertTrue(headingPane.summary.hasPrefix("3 CLI tools not compared"))
        XCTAssertTrue(headingPane.more.contains("Turn on the AutopkgCliExecuteVersionFlag setting."))
        XCTAssertEqual(headingPane.command, "")
        XCTAssertEqual(headingPane.commandLine, PaneContent.notComparedCommandLine)
        XCTAssertEqual(headingPane.walkthroughKey, "")
        let unreadable = PaneContent.of(node.children[1], outlineShowsParent: true)
        XCTAssertTrue(unreadable.summary.contains("Unread."))
        XCTAssertTrue(unreadable.summary.contains("AutopkgCliExecuteVersionFlag"))
        let apple = PaneContent.of(node.children[2], outlineShowsParent: true)
        XCTAssertTrue(apple.summary.contains(PaneContent.nothingToDo), "no remedy says so")
        let tool = PaneContent.of(node.children[0].children[0], outlineShowsParent: true)
        XCTAssertEqual(tool.revealPath, "/Users/x/.local/bin/ruff")
        XCTAssertEqual(tool.command, "")
    }

    // MARK: - The sidebar

    func testTheVerdictLineCountsWhatWasNotComparedBesideTheVerdict() throws {
        let source = report()
        let sections = SidebarModel.sections(
            resolutions: source.resolutions, verifications: [], checked: source.checked,
            notCompared: source.notCompared
        )
        let pill = try XCTUnwrap(sections.flatMap(\.rows).first { $0.category == .cliTools })
        XCTAssertEqual(pill.summary, "3 to fix · 3 not compared")
        XCTAssertEqual(pill.verdict.summary, "3 to fix", "the verdict itself is unchanged")
        XCTAssertTrue(pill.toolTip.hasSuffix("3 to fix · 3 not compared"))
        let without = SidebarModel.sections(
            resolutions: source.resolutions, verifications: [], checked: source.checked
        ).flatMap(\.rows).first { $0.category == .cliTools }
        XCTAssertEqual(without?.summary, "3 to fix")
    }

    func testACategoryWithOnlyADimmedHeadingLandsOnIt() {
        let source = report(findings: [])
        let tree = OutlineNode.tree(from: source.resolutions, notCompared: source.notCompared)
        guard case .notCompared = SidebarModel.target(for: .cliTools, in: tree) else {
            return XCTFail("a click on the category reaches nothing")
        }
    }

    // MARK: - Hide Complete and Show All

    func testHideCompleteHidesTheHeadingAndShowAllBringsItBack() {
        let preferences = LayoutPreferences()
        preferences.values[AppConfig.hidesOptionalPreferenceKey] = false
        let window = ResolutionWindow(config: { AppConfig() }, preferences: preferences)
        _ = window.contentView(showing: report())
        func listed() -> Bool {
            window.selectableRows.contains { if case .notCompared = $0 { true } else { false } }
        }
        XCTAssertTrue(listed(), "drawn while nothing is hidden")
        window.display.toggleHide()
        XCTAssertTrue(window.display.hidesQuiet)
        XCTAssertFalse(listed(), "Hide Complete hides it")
        window.display.toggleHide()
        XCTAssertTrue(listed(), "Show All brings it back")
    }

    // MARK: - Open in Help

    func testAWalkthroughKeyIsItsHelpAnchorOnItsOwnPage() {
        XCTAssertEqual(HelpBook.anchor(forWalkthrough: "refresh-recipe-repos"), "refresh-recipe-repos")
        XCTAssertEqual(
            HelpBook.page(forWalkthrough: "refresh-recipe-repos"),
            "walkthroughs/refresh-recipe-repos.html#refresh-recipe-repos"
        )
        // Keys the generator refuses to write a page for have no link.
        for refused in ["", "-lead", "Upper", "has space", "dot.dot", "../up"] {
            XCTAssertNil(HelpBook.anchor(forWalkthrough: refused), refused)
        }
    }

    func testThePopoverLinkOpensThatWalkthroughInTheBook() throws {
        var opened: [(String, String)] = []
        let view = HelpBook.popoverContent(
            text: NSAttributedString(string: "1. Run it."), key: "refresh-recipe-repos",
            open: { opened.append(($0, $1)) }
        )
        let button = try XCTUnwrap(
            view.subviews.compactMap { $0 as? NSButton }.first { $0.title == HelpBook.openTitle }
        )
        button.performClick(nil)
        XCTAssertEqual(opened.map(\.0), ["refresh-recipe-repos"])
        XCTAssertEqual(opened.map(\.1), [HelpBook.bookName])
        let none = HelpBook.popoverContent(
            text: NSAttributedString(string: "x"), key: "", open: { _, _ in XCTFail("opened") }
        )
        XCTAssertFalse(none.subviews.contains { $0 is NSButton }, "no page, no link")
    }
}
