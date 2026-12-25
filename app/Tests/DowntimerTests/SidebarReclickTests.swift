import AppKit
import XCTest
@testable import Downtimer

/// A sidebar click on the category whose target row is already selected. `selectRowIndexes`
/// posts no selection change then, so the pane kept the category's description with the row's
/// buttons hidden until another row was clicked. Built offscreen through `contentView(showing:)`,
/// as `RemovalHintTests` is.
@MainActor
final class SidebarReclickTests: XCTestCase {
    private static let title = "1 command-line tool behind upstream, with a recipe that installs"
    private static let command = "autopkg run local.install.AWSCLI"

    private static func report() -> ResolutionReport {
        let json = """
        {"schema":2,"generated_utc":"2026-12-15T00:00:00Z","checked":[],"verifications":[],
         "resolutions":[
          {"category":"cli-tools","title":"\(title)","detail":"","count":1,"command":"",
           "command_note":"","spends_credentials":false,"privileged":false,"tier":2,
           "light":"thirdparty","blocks_light":true,
           "items":[{"name":"aws 2.43.7 -> 2.44.0","path":"/usr/local/bin/aws",
                     "command":"\(command)"}]}]}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    /// Every visible label's and text view's text, depth first.
    private func shownTexts(in root: NSView) -> [String] {
        guard !root.isHidden else { return [] }
        let own = (root as? NSTextField)?.stringValue ?? (root as? NSTextView)?.string
        return [own].compactMap { $0 } + root.subviews.flatMap { shownTexts(in: $0) }
    }

    /// Every visible button's title, depth first.
    private func shownButtons(in root: NSView) -> [String] {
        guard !root.isHidden else { return [] }
        let own = (root as? NSButton).map { [$0.title] } ?? []
        return own + root.subviews.flatMap { shownButtons(in: $0) }
    }

    func testClickingTheSamePillTwiceStillShowsTheSelectedRow() {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        for click in 1...2 {
            window.jump(to: .cliTools, .blocking(1))
            let shown = shownTexts(in: content)
            XCTAssertTrue(shown.contains("$ " + Self.command), "click \(click): \(shown)")
            XCTAssertFalse(
                shown.contains { $0.contains("selected below") }, "click \(click): \(shown)"
            )
            XCTAssertTrue(
                shownButtons(in: content).contains("Re-check This"),
                "click \(click): \(shownButtons(in: content))"
            )
        }
    }
}

/// Where a re-check leaves the outline scrolled: a row that went away leaves the selection on
/// its finding, which lands like a menu landing rather than on the bottom edge.
final class RecheckLandingTests: XCTestCase {
    private let item = OutlineRowKey.item(
        category: "autopkg-cache", finding: "31 lines", name: "GitHubDesktop Cache: 4.5 GB",
        path: "/cache/local.install.GitHubDesktop"
    )
    private let finding = OutlineRowKey.finding(category: "autopkg-cache", title: "31 lines")

    func testARowThatWentAwayLandsItsFindingAtTheTop() {
        XCTAssertTrue(ResolutionWindow.recheckLandsElsewhere(finding, from: item))
    }

    func testTheSameRowKeepsItsPlace() {
        XCTAssertFalse(ResolutionWindow.recheckLandsElsewhere(item, from: item))
    }

    func testNothingSelectedScrollsNothing() {
        XCTAssertFalse(ResolutionWindow.recheckLandsElsewhere(nil, from: item))
    }
}
