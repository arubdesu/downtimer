import AppKit
import XCTest

@testable import Downtimer

/// The search over the Resolutions window's outline: what a query keeps, the headings it keeps
/// open around a match, the "N of M match" note, and what it must never change - the header's
/// count line, the sidebar's counts, and a selection the search hides.
@MainActor
final class OutlineFilterTests: XCTestCase {
    private struct Item {
        let name: String
        let path: String
        var command = ""
    }

    private func finding(
        _ category: String, title: String, light: String, blocks: Bool = true, items: [Item]
    ) -> String {
        let rows = items.map {
            #"{"name":"\#($0.name)","path":"\#($0.path)","command":"\#($0.command)"}"#
        }
        return """
        {"category":"\(category)","title":"\(title)","detail":"Measured.","count":\(items.count),\
        "command":"","command_note":"","spends_credentials":false,"privileged":false,"tier":1,\
        "light":"\(light)","blocks_light":\(blocks),"actionable":true,"walkthrough":"",\
        "items":[\(rows.joined(separator: ","))]}
        """
    }

    /// Two lights: three command-line tools behind, and two repos with unpushed work.
    private func report() -> ResolutionReport {
        let tools = finding("cli-tools", title: "3 tools behind", light: "thirdparty", items: [
            Item(name: "rg 14.1.0", path: "/opt/tools/bin/rg", command: "autopkg run ripgrep.install"),
            Item(name: "fd 9.0.0", path: "/opt/tools/bin/fd", command: "autopkg run fd.install"),
            Item(name: "jq 1.6", path: "/opt/tools/bin/jq", command: "autopkg run jq.install"),
        ])
        let repos = finding("git-repos", title: "2 repos with unpushed work", light: "git", items: [
            Item(name: "alpha", path: "/r/alpha", command: "git -C /r/alpha push"),
            Item(name: "beta", path: "/r/beta", command: "git -C /r/beta push"),
        ])
        let json = """
        {"schema":2,"generated_utc":"2026-12-17T00:00:00Z","resolutions":[\(tools),\(repos)],\
        "verifications":[],"checked":[]}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    private func tree() -> [OutlineNode] { OutlineNode.tree(from: report().resolutions) }

    /// Every drawn row's title, depth first, indented two spaces a level.
    private func titles(_ rows: [FilteredRow], depth: Int = 0) -> [String] {
        rows.flatMap { row in
            [String(repeating: "  ", count: depth) + row.node.title]
                + titles(row.children, depth: depth + 1)
        }
    }

    private func leafNames(_ rows: [FilteredRow]) -> [String] {
        rows.flatMap { row -> [String] in
            if case .item(let entry, _) = row.node { return [entry.name] }
            return leafNames(row.children)
        }
    }

    // MARK: - The filter

    func testAnEmptyQueryFiltersNothing() {
        XCTAssertNil(OutlineFilter.apply("", to: tree()))
        XCTAssertNil(OutlineFilter.apply("   ", to: tree()), "spaces alone are not a search")
    }

    func testANameMatchKeepsItsParentHeadings() throws {
        let rows = try XCTUnwrap(OutlineFilter.apply("rg 14", to: tree()))
        XCTAssertEqual(titles(rows), [
            "Third-party — 3 to fix",
            "  \u{25A0}  3 tools behind",
            "    rg 14.1.0",
        ])
        XCTAssertEqual(rows.map(\.matchedItself), [false], "the light is kept for its match")
    }

    func testAWherePathMatches() throws {
        // In fd's path and in no row's name or command.
        let rows = try XCTUnwrap(OutlineFilter.apply("tools/bin/fd", to: tree()))
        XCTAssertEqual(leafNames(rows), ["fd 9.0.0"])
    }

    func testACommandMatches() throws {
        let rows = try XCTUnwrap(OutlineFilter.apply("ripgrep", to: tree()))
        XCTAssertEqual(leafNames(rows), ["rg 14.1.0"], "found by its command alone")
    }

    func testMatchingIgnoresCase() throws {
        let lower = try XCTUnwrap(OutlineFilter.apply("alpha", to: tree()))
        let upper = try XCTUnwrap(OutlineFilter.apply("ALPHA", to: tree()))
        XCTAssertEqual(leafNames(lower), ["alpha"])
        XCTAssertEqual(leafNames(upper), leafNames(lower))
    }

    /// A finding heading that matches keeps every item under it, with no count note.
    func testAMatchingHeadingKeepsAllItsChildren() throws {
        let rows = try XCTUnwrap(OutlineFilter.apply("tools behind", to: tree()))
        XCTAssertEqual(leafNames(rows), ["rg 14.1.0", "fd 9.0.0", "jq 1.6"])
        let heading = try XCTUnwrap(rows.first?.children.first)
        XCTAssertTrue(heading.matchedItself)
        XCTAssertNil(heading.matchNote)
    }

    /// A light matches by its name, not by the count line its heading draws.
    func testALightMatchesByItsNameNotItsCountLine() throws {
        let git = try XCTUnwrap(OutlineFilter.apply("git", to: tree()))
        XCTAssertTrue(leafNames(git).contains("alpha"))
        XCTAssertNil(OutlineFilter.apply("to fix", to: tree()).flatMap { $0.first })
    }

    func testAThinnedHeadingSaysHowManyOfItsRowsMatch() throws {
        let rows = try XCTUnwrap(OutlineFilter.apply(".install", to: tree()))
        let heading = try XCTUnwrap(rows.first?.children.first)
        XCTAssertNil(heading.matchNote, "all three tools match, so nothing under it is hidden")
        let one = try XCTUnwrap(OutlineFilter.apply("/bin/jq", to: tree()))
        let thinned = try XCTUnwrap(one.first?.children.first)
        XCTAssertEqual(thinned.matchNote, "1 of 3 match")
        XCTAssertEqual(OutlineFilter.matchNote(matched: 2, of: 101), "2 of 101 match")
    }

    func testNoMatchesIsAnEmptyListAndOneLineSaysSo() {
        XCTAssertEqual(OutlineFilter.apply("zzz-nothing", to: tree())?.count, 0)
        XCTAssertEqual(OutlineFilter.nothingMatches(" zzz "), "Nothing matches “zzz”")
    }

    // MARK: - The window

    private func outline(in view: NSView) -> NSOutlineView? {
        if let found = view as? NSOutlineView { return found }
        for child in view.subviews {
            if let found = outline(in: child) { return found }
        }
        return nil
    }

    private func drawnTitles(_ table: NSOutlineView) -> [String] {
        (0..<table.numberOfRows).compactMap { row in
            (table.view(atColumn: 0, row: row, makeIfNecessary: true) as? NSTextField)?
                .stringValue
        }
    }

    /// The header's count line and the sidebar's counts describe the report, so a search that
    /// hides every failing row changes neither.
    func testTheSearchNeverChangesTheHeaderOrTheSidebar() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        _ = window.contentView(showing: report())
        let header = window.headerText
        let sidebar = String(describing: window.sidebar.sections)
        window.search(for: "zzz-nothing")
        XCTAssertEqual(window.headerText, header)
        XCTAssertEqual(String(describing: window.sidebar.sections), sidebar)
        XCTAssertTrue(header.contains("2 categories"), header)
    }

    func testTheOutlineDrawsOnlyMatchesAndOneLineForNone() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: report())
        let table = try XCTUnwrap(outline(in: content))
        window.search(for: "ripgrep")
        XCTAssertEqual(drawnTitles(table), [
            "Third-party — 3 to fix", "\u{25A0}  3 tools behind — 1 of 3 match", "rg 14.1.0",
        ])
        window.search(for: "zzz")
        XCTAssertEqual(drawnTitles(table), ["Nothing matches “zzz”"])
        window.search(for: "")
        XCTAssertTrue(drawnTitles(table).contains("alpha"), "an empty field draws everything")
    }

    /// The selection stays on a row the search still draws, and clears when it hides it.
    func testASelectionTheSearchHidesClears() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        _ = window.contentView(showing: report())
        let alpha = OutlineRowKey.item(
            category: "git-repos", finding: "2 repos with unpushed work", name: "alpha",
            path: "/r/alpha"
        )
        XCTAssertTrue(window.land(on: alpha))
        window.search(for: "alpha")
        XCTAssertEqual(window.currentKey(), alpha, "a row still drawn stays selected")
        window.search(for: "ripgrep")
        XCTAssertNil(window.currentKey(), "a row the search hides is no longer selected")
    }

    /// A menu landing on a row the search hides clears the search rather than landing nowhere.
    func testLandingOnAHiddenRowClearsTheSearch() {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        _ = window.contentView(showing: report())
        window.search(for: "ripgrep")
        let beta = OutlineRowKey.item(
            category: "git-repos", finding: "2 repos with unpushed work", name: "beta",
            path: "/r/beta"
        )
        XCTAssertTrue(window.land(on: beta))
        XCTAssertEqual(window.searchText, "")
    }

    func testCommandFFocusesAndEscapeClears() {
        XCTAssertEqual(
            ResolutionWindow.searchKey(characters: "f", keyCode: 3, modifiers: .command), .focus
        )
        XCTAssertNil(ResolutionWindow.searchKey(characters: "f", keyCode: 3, modifiers: []))
        XCTAssertNil(
            ResolutionWindow.searchKey(characters: "f", keyCode: 3, modifiers: [.command, .shift])
        )
        XCTAssertEqual(
            ResolutionWindow.searchKey(characters: "\u{1B}", keyCode: 53, modifiers: []), .clear
        )
    }
}
