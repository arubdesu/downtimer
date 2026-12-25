import AppKit
import XCTest
@testable import Downtimer

/// A refused override's second step: under its `verify-trust-info` command, the line *After
/// reading what changed, trust it again:*, its `update-trust-info` in the well, and *Copy Trust
/// Command* in the open button's place, with *Copy Command* still copying the review. The review
/// stays first, so the pane reads in the order the two are run. Built offscreen through
/// `contentView(showing:)` and `land(on:)`, as `RemovalHintTests` is.
@MainActor
final class RetrustStepTests: XCTestCase {
    private static let title = "1 override autopkg refuses to run until it is trusted again"
    private static let override = "/Users/x/Library/AutoPkg/RecipeOverrides/AppleGit.install.recipe"
    private static let verify = "autopkg verify-trust-info -vv local.install.AppleGit"
    private static let retrust = "autopkg update-trust-info local.install.AppleGit"

    private static func report(retrust: String? = "autopkg update-trust-info local.install.AppleGit") -> ResolutionReport {
        let extra = retrust.map { #","retrust_command":"\#($0)""# } ?? ""
        let json = """
        {"schema":2,"generated_utc":"2026-12-22T00:00:00Z","checked":[],"verifications":[],
         "resolutions":[
          {"category":"autopkg-overrides","title":"\(title)","detail":"","count":1,
           "command":"","command_note":"","spends_credentials":false,"privileged":false,
           "tier":2,"light":"thirdparty","blocks_light":true,"walkthrough":"retrust-override",
           "items":[{"name":"AppleGit.install","path":"\(override)",
                     "command":"\(verify)"\(extra)}]}]}
        """
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    /// Every visible label's and text view's text, depth first, in view order.
    private func shownTexts(in root: NSView) -> [String] {
        guard !root.isHidden else { return [] }
        let own = (root as? NSTextField)?.stringValue ?? (root as? NSTextView)?.string
        return [own].compactMap { $0 } + root.subviews.flatMap { shownTexts(in: $0) }
    }

    private func button(_ selector: String, in content: NSView) -> NSButton? {
        LayoutTests.descendants(of: content).compactMap { $0 as? NSButton }
            .first { $0.action == NSSelectorFromString(selector) && !$0.isHidden }
    }

    func testTheRetrustFollowsTheReviewWithItsOwnButton() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        content.setFrameSize(NSSize(width: ResolutionWindowMetrics.minimumContentWidth, height: 700))
        XCTAssertTrue(window.land(on: .finding(category: "autopkg-overrides", title: Self.title)))
        content.layoutSubtreeIfNeeded()
        let shown = shownTexts(in: content)
        XCTAssertTrue(shown.contains("$ " + Self.verify), "\(shown)")
        XCTAssertTrue(shown.contains("After reading what changed, trust it again:"), "\(shown)")
        XCTAssertTrue(shown.contains("$ " + Self.retrust), "\(shown)")
        XCTAssertEqual(button("copyCommand", in: content)?.title, "Copy Command")
        XCTAssertEqual(button("openCommandURL", in: content)?.title, "Copy Trust Command")

        // Top to bottom: the review command, the lead, the re-trust command.
        let views = LayoutTests.descendants(of: content)
        func frame(_ text: String) throws -> NSRect {
            let view = try XCTUnwrap(views.first {
                !$0.isHiddenOrHasHiddenAncestor
                    && ((($0 as? NSTextField)?.stringValue ?? ($0 as? NSTextView)?.string) == text)
            }, text)
            return view.convert(view.bounds, to: content)
        }
        let order = try [
            frame("$ " + Self.verify), frame("After reading what changed, trust it again:"),
            frame("$ " + Self.retrust),
        ].map { content.isFlipped ? $0.minY : -$0.maxY }
        XCTAssertEqual(order, order.sorted(), "the review first, then the lead, then the re-trust")
    }

    func testTheButtonCopiesTheRetrustAndOptionStillReveals() throws {
        let node = OutlineNode.finding(Self.report().resolutions[0])
        XCTAssertEqual(node.retrust, Self.retrust)
        XCTAssertNil(node.removal)
        let kind = PathRowButton.kind(
            category: "autopkg-overrides", path: Self.override, removal: node.removal,
            retrust: node.retrust
        ) { _ in .file }
        XCTAssertEqual(kind, .retrust(command: Self.retrust))
        XCTAssertEqual(PathRowButton.title(kind: kind, optionHeld: false), "Copy Trust Command")
        XCTAssertEqual(PathRowButton.title(kind: kind, optionHeld: true), "Reveal in Finder")
        XCTAssertEqual(
            PathRowButton.action(path: Self.override, kind: kind, optionHeld: false),
            .copyTrustCommand(Self.retrust)
        )
        XCTAssertEqual(
            PathRowButton.action(path: Self.override, kind: kind, optionHeld: true),
            .revealInFinder(Self.override)
        )
        XCTAssertEqual(
            PaneContent.of(node, outlineShowsParent: true).copyTitle, CopyCommandButton.plainTitle,
            "the review's button is not named for an update"
        )
    }

    func testWithoutARetrustCommandThereIsNoSecondStep() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report(retrust: nil))
        XCTAssertTrue(window.land(on: .finding(category: "autopkg-overrides", title: Self.title)))
        let shown = shownTexts(in: content)
        XCTAssertFalse(shown.contains { $0.contains("trust it again") }, "\(shown)")
        XCTAssertEqual(button("openCommandURL", in: content)?.title, "Reveal in Finder")
        XCTAssertNil(ResolutionWindow.retrustHint(for: ""))
    }
}
