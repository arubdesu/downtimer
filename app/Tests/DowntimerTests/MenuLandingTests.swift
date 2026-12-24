import AppKit
import XCTest
@testable import Downtimer

/// A menu row that names a finding opens the Resolutions window on that finding.
///
/// The report is ordered cheapest-first with no regard for blocking, so the first selectable row
/// is often another category's optional work. The rows come from `findingMenuItems` with an
/// injected target and the window is built offscreen through `contentView(showing:)`: `show()`
/// orders a window front and activates the app, and reaching `NSApp` from a test hangs it.
@MainActor
final class MenuLandingTests: XCTestCase {
    /// `NSMenuItem.target` is weak, so the target has to outlive the helper that sets it.
    private let target = NSObject()
    nonisolated private static let appStoreTitle = "2 App Store app(s) behind the store"
    private static let appStoreCommand = "open macappstore://showUpdatesPage"
    private static let optionalCommand = "echo optional-cli-work"

    /// Tier 1 optional work first, the blocking App Store finding second, as `cheapest_first`
    /// orders them.
    private static func report(
        appStoreTitle: String = appStoreTitle, extra: String = ""
    ) -> ResolutionReport {
        let json = """
        {"schema":1,"generated_utc":"2026-11-24T00:00:00Z","checked":[],"verifications":[],
         "resolutions":[
          {"category":"cli-tools","title":"1 CLI tool(s) could be newer","detail":"","count":1,
           "command":"\(optionalCommand)","command_note":"","spends_credentials":false,
           "privileged":false,"tier":1,"light":"thirdparty","blocks_light":false,
           "items":[{"name":"tool","path":"/usr/local/bin/tool","command":""}]},
          {"category":"mac-app-store","title":"\(appStoreTitle)","detail":"","count":2,
           "command":"\(appStoreCommand)","command_note":"","spends_credentials":false,
           "privileged":false,"tier":2,"light":"thirdparty","blocks_light":true,
           "items":[{"name":"Pages","path":"/Applications/Pages.app","command":""},
                    {"name":"Keynote","path":"/Applications/Keynote.app","command":""}]}\(extra)]}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    private func menuItems(_ report: ResolutionReport) -> [NSMenuItem] {
        AppDelegate.findingMenuItems(report.resolutions, seen: [], target: target)
    }

    private func row(titled title: String, in items: [NSMenuItem]) throws -> NSMenuItem {
        // Past the ■ a blocking finding's row starts with.
        try XCTUnwrap(items.first {
            $0.attributedTitle?.string.replacingOccurrences(of: "\u{25A0}  ", with: "")
                .hasPrefix(title) == true
        })
    }

    private func texts(in root: NSView) -> [String] {
        // Depth first over the whole hierarchy: every label's and text view's string.
        let own = (root as? NSTextField)?.stringValue ?? (root as? NSTextView)?.string
        return [own].compactMap { $0 } + root.subviews.flatMap { texts(in: $0) }
    }

    func testAFindingRowOpensTheWindowOnThatFinding() throws {
        let report = Self.report()
        let clicked = try row(titled: Self.appStoreTitle, in: menuItems(report))
        XCTAssertEqual(clicked.action, #selector(AppDelegate.openResolutions(_:)))
        XCTAssertNotNil(clicked.target, "an untargeted item is a grayed-out item")
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: report)
        XCTAssertTrue(window.land(on: clicked.representedObject as? OutlineRowKey))
        XCTAssertEqual(
            window.currentKey(),
            .finding(category: "mac-app-store", title: Self.appStoreTitle),
            "the window opened on a row the menu did not name"
        )
        let shown = texts(in: content).joined(separator: " | ")
        XCTAssertTrue(shown.contains(Self.appStoreCommand), shown)
        XCTAssertFalse(shown.contains(Self.optionalCommand), "the pane shows another row's command")
    }

    /// A menu row naming a finding in a folded category opens its light's fold and selects the
    /// finding, though the folds arrived closed because something else blocks.
    func testALandingOnAFoldedCategoryOpensTheFoldAndSelectsIt() throws {
        let cacheTitle = "24 lines clear AutoPkg's cache, 22.4 GB over its 2.0 GB threshold"
        let report = Self.report(extra: """
            ,{"category":"autopkg-cache","title":"\(cacheTitle)","detail":"","count":24,
              "command":"","command_note":"","spends_credentials":false,"privileged":false,
              "tier":2,"light":"thirdparty","blocks_light":false,"items":[]}
            """)
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        _ = window.contentView(showing: report)
        XCTAssertFalse(window.sidebar.foldIsOpen("thirdparty"), "the App Store finding blocks")
        let key = OutlineRowKey.finding(category: "autopkg-cache", title: cacheTitle)
        XCTAssertTrue(window.land(on: key))
        XCTAssertTrue(window.sidebar.foldIsOpen("thirdparty"), "landed behind a closed fold")
        XCTAssertFalse(window.sidebar.foldIsOpen("apple"), "another light's fold opened")
        XCTAssertEqual(window.currentKey(), key)
        let thirdParty = window.sidebar.visibleSections.first { $0.light == "thirdparty" }
        XCTAssertTrue(thirdParty?.folded.contains { $0.category == .autopkgCache } == true)
    }

    /// A count that moved since the menu was drawn renames the finding; it is still the same
    /// category's work, and the window lands there rather than on the first row.
    func testARenamedFindingStillLandsInItsCategory() throws {
        let clicked = try row(titled: Self.appStoreTitle, in: menuItems(Self.report()))
        let renamed = "1 App Store app(s) behind the store"
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        _ = window.contentView(showing: Self.report(appStoreTitle: renamed))
        XCTAssertTrue(window.land(on: clicked.representedObject as? OutlineRowKey))
        XCTAssertEqual(window.currentKey(), .finding(category: "mac-app-store", title: renamed))
    }

    /// Gone from the report: nothing is selected for it, and `show()` falls back to the window's
    /// own choice.
    func testAFindingNoLongerReportedLandsNowhere() {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        _ = window.contentView(showing: Self.report())
        XCTAssertFalse(window.land(on: .finding(category: "git-repos", title: "gone")))
        XCTAssertFalse(window.land(on: nil), "the bare entry names nothing")
    }

    /// The bare *Resolutions…* entry on a window already open, whose row has since cleared:
    /// it comes up on the first row, as a fresh open does, not with nothing selected. The first
    /// row is the blocking finding, though the daemon lists the optional one first: blocking
    /// rows lead each light, with optional work shown or not.
    func testReopeningWithTheOldRowGoneSelectsTheFirstRow() {
        for hidesOptional in [true, false] {
            let preferences = LayoutPreferences()
            preferences.values[AppConfig.hidesOptionalPreferenceKey] = hidesOptional
            let window = ResolutionWindow(config: { AppConfig() }, preferences: preferences)
            _ = window.contentView(showing: Self.report())
            window.settleReopened(on: nil, previous: .finding(category: "git-repos", title: "gone"))
            XCTAssertEqual(
                window.currentKey(),
                .finding(category: "mac-app-store", title: Self.appStoreTitle),
                "a reopened window whose row cleared came up elsewhere, hidesOptional \(hidesOptional)"
            )
        }
    }

    /// A menu landing on optional work under *Hide Optional* shows it for that visit and leaves
    /// the saved choice alone. The next arrival hides it again, and the title-bar button's click
    /// is still saved, including the one that ends a visit's reveal.
    func testALandingRevealsOptionalWorkForThatVisitOnly() throws {
        let preferences = LayoutPreferences()
        preferences.values[AppConfig.hidesOptionalPreferenceKey] = true
        let window = ResolutionWindow(config: { AppConfig() }, preferences: preferences)
        _ = window.contentView(showing: Self.report())
        let optional = OutlineRowKey.finding(
            category: "cli-tools", title: "1 CLI tool(s) could be newer"
        )
        XCTAssertTrue(window.display.hidesOptional, "optional work starts hidden")

        XCTAssertTrue(window.land(on: optional), "the landing found the optional row")
        XCTAssertEqual(window.currentKey(), optional)
        XCTAssertEqual(
            preferences.values[AppConfig.hidesOptionalPreferenceKey] as? Bool, true,
            "the landing wrote over the saved Hide Optional"
        )

        window.arrive()
        XCTAssertTrue(
            window.display.hidesOptional, "the next arrival did not restore the saved choice"
        )
        XCTAssertNotEqual(window.currentKey(), optional, "the optional row is still drawn")

        window.display.toggleHide()
        XCTAssertEqual(
            preferences.values[AppConfig.hidesOptionalPreferenceKey] as? Bool, false,
            "Show All was not saved"
        )

        window.display.optionHeld = true
        window.display.toggleHide()
        window.display.optionHeld = false
        XCTAssertTrue(window.land(on: optional))
        window.display.toggleHide()
        XCTAssertEqual(
            preferences.values[AppConfig.hidesOptionalPreferenceKey] as? Bool, false,
            "the click that ended a visit's reveal was not saved"
        )
        window.arrive()
        XCTAssertFalse(window.display.hidesOptional, "a saved click was undone at arrival")
    }

    /// The old row survived: a reopen keeps it rather than jumping to the first row.
    func testReopeningKeepsASurvivingRow() {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        _ = window.contentView(showing: Self.report())
        let kept = OutlineRowKey.finding(category: "mac-app-store", title: Self.appStoreTitle)
        window.settleReopened(on: nil, previous: kept)
        XCTAssertEqual(window.currentKey(), kept)
    }

    /// A sidebar click lands on its category's row even when the operator collapsed the light
    /// containing it: the parent is opened on the way, as a menu landing opens it.
    func testASidebarClickUnderACollapsedLightSelectsItsRow() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        let table = try XCTUnwrap(outline(in: content))
        table.expandItem(nil, expandChildren: true)
        table.collapseItem(nil, collapseChildren: true)
        let pill = try XCTUnwrap(
            window.sidebar.sections.flatMap(\.rows).first { $0.category == .macAppStore }
        )
        window.sidebar.select(pill)
        XCTAssertEqual(
            window.currentKey(),
            .finding(category: "mac-app-store", title: Self.appStoreTitle),
            "the click selected nothing under a collapsed light"
        )
    }

    /// The menu title, the window's header and the sidebar count one thing: categories with
    /// something to do now. A finding the daemon marks not actionable - an App Store update
    /// Apple is not offering yet - is listed and counted nowhere.
    func testWaitingFindingsAreNotCountedAsWork() throws {
        let json = """
        {"schema":1,"generated_utc":"2026-11-24T00:00:00Z","checked":["mac-app-store"],
         "verifications":[],"resolutions":[
          {"category":"mac-app-store","title":"1 App Store app(s) not offered yet","detail":"",
           "count":1,"command":"","command_note":"","spends_credentials":false,
           "privileged":false,"tier":2,"light":"thirdparty","blocks_light":false,
           "actionable":false,
           "items":[{"name":"Pages","path":"/Applications/Pages.app","command":""}]}]}
        """
        let report = try XCTUnwrap(ResolutionReport.decode(Data(json.utf8)))
        XCTAssertEqual(
            AppDelegate.resolutionsTitle(findings: report.resolutions, seen: []), "Resolutions…"
        )
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let shown = texts(in: window.contentView(showing: report)).joined(separator: " | ")
        XCTAssertTrue(shown.contains("Nothing to close now"), shown)
        let pill = try XCTUnwrap(
            window.sidebar.sections.flatMap(\.rows).first { $0.category == .macAppStore }
        )
        // Not work, and not examined-and-clean either: it says it is waiting.
        guard case .waiting(1) = pill.verdict else {
            return XCTFail("the sidebar reads waiting as \(pill.verdict)")
        }
        XCTAssertEqual(pill.verdict.summary, "1 waiting")
    }

    /// Two findings in one category are one category of work, in the title and the header.
    func testTheCountsNameCategoriesNotFindings() throws {
        let report = Self.report(extra: """
        ,{"category":"cli-tools","title":"1 CLI tool(s) unsigned","detail":"","count":1,
         "command":"","command_note":"","spends_credentials":false,"privileged":false,"tier":1,
         "light":"thirdparty","blocks_light":false,"items":[]}
        """)
        let findings = report.resolutions
        XCTAssertEqual(findings.count, 3)
        XCTAssertEqual(
            AppDelegate.resolutionsTitle(findings: findings, seen: []), "Resolutions… (2, 2 new)"
        )
        let seenAll = Set(findings.flatMap { SeenFindings.fingerprints(of: $0) })
        XCTAssertEqual(
            AppDelegate.resolutionsTitle(findings: findings, seen: seenAll), "Resolutions… (2)"
        )
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let shown = texts(in: window.contentView(showing: report)).joined(separator: " | ")
        XCTAssertTrue(shown.contains("2 categories with something to close"), shown)
    }

    private func outline(in root: NSView) -> NSOutlineView? {
        if let found = root as? NSOutlineView { return found }
        // Depth first; the window has one outline.
        return root.subviews.lazy.compactMap { self.outline(in: $0) }.first
    }

    /// The finding that fails the light comes first, bold, marked ■ as the outline marks it, and
    /// named to VoiceOver as failing it; it is never dimmed, seen or not. Optional findings keep
    /// the report's order after it, and the seen ones are still dimmed.
    func testTheBlockingFindingLeadsAndIsMarked() throws {
        let findings = Self.report().resolutions
        let seenAll = Set(findings.flatMap { SeenFindings.fingerprints(of: $0) })
        for seen in [Set<String>(), seenAll] {
            let rows = AppDelegate.findingMenuItems(findings, seen: seen, target: target)
                .filter { $0.representedObject is OutlineRowKey && !$0.isSeparatorItem }
            let titles = rows.map { $0.attributedTitle?.string ?? "" }
            XCTAssertTrue(titles[0].hasPrefix("\u{25A0}  " + Self.appStoreTitle), "\(titles)")
            XCTAssertTrue(titles[1].hasPrefix("1 CLI tool(s) could be newer"), "\(titles)")
            let blocking = try XCTUnwrap(rows.first?.attributedTitle)
            let font = try XCTUnwrap(blocking.attribute(.font, at: 0, effectiveRange: nil) as? NSFont)
            XCTAssertTrue(font.fontDescriptor.symbolicTraits.contains(.bold), "not bold: \(font)")
            let ink = blocking.attribute(.foregroundColor, at: 0, effectiveRange: nil) as? NSColor
            XCTAssertEqual(ink, NSColor.labelColor, "a blocking finding was dimmed")
            XCTAssertTrue(
                rows[0].accessibilityLabel()?.contains("fails this light") == true,
                "VoiceOver is told nothing: \(rows[0].accessibilityLabel() ?? "nil")"
            )
            let optional = try XCTUnwrap(rows[1].attributedTitle)
            let optionalFont = optional.attribute(.font, at: 0, effectiveRange: nil) as? NSFont
            XCTAssertFalse(optionalFont?.fontDescriptor.symbolicTraits.contains(.bold) ?? true)
            XCTAssertFalse(rows[1].accessibilityLabel()?.contains("fails this light") ?? false)
            let optionalInk = optional.attribute(.foregroundColor, at: 0, effectiveRange: nil)
            XCTAssertEqual(
                optionalInk as? NSColor,
                seen.isEmpty ? NSColor.labelColor : NSColor.secondaryLabelColor,
                "seen-findings dimming changed"
            )
            XCTAssertEqual(titles[1].hasSuffix(" — new"), seen.isEmpty)
        }
    }

    private static func light(summary: String, failures: String) -> Light {
        let json = """
        {"key":"thirdparty","label":"Third-party","passed":false,"summary":"\(summary)",
         "details":[],"failures":[\(failures)]}
        """
        return try! JSONDecoder().decode(Light.self, from: Data(json.utf8))
    }

    private static let behind = "2 CLI tool(s) behind upstream with a command that closes it: go, gofmt"

    /// One reason is the summary word for word, so the submenu does not say it twice.
    func testASingleReasonIsNotRepeatedUnderTheSummary() {
        let light = Self.light(
            summary: Self.behind + " ",
            failures: """
            {"reason":"cli_behind","text":"\(Self.behind)","category":"cli-tools","count":2}
            """
        )
        XCTAssertEqual(AppDelegate.failureLines(for: light), [])
    }

    /// Several reasons are joined into the summary, and each still gets its own line; a reason
    /// nothing in the window closes keeps its line even alone, for the note it adds.
    func testSeveralReasonsAndAnUnclosableOneKeepTheirLines() {
        let other = "1 app(s) unsigned"
        let several = Self.light(
            summary: Self.behind + "; " + other,
            failures: """
            {"reason":"cli_behind","text":"\(Self.behind)","category":"cli-tools","count":2},
            {"reason":"unsigned","text":"\(other)","category":"","count":1}
            """
        )
        XCTAssertEqual(
            AppDelegate.failureLines(for: several),
            ["  " + Self.behind, "  " + other + "  — no finding closes this"]
        )
        let alone = Self.light(
            summary: other,
            failures: """
            {"reason":"unsigned","text":"\(other)","category":"","count":1}
            """
        )
        XCTAssertEqual(
            AppDelegate.failureLines(for: alone), ["  " + other + "  — no finding closes this"]
        )
    }

    /// The light's own *Open in Resolutions…* opens on that light's blocking finding.
    func testOpenInResolutionsCarriesTheBlockingFinding() throws {
        let items = menuItems(Self.report())
        let open = try row(titled: "Open in Resolutions…", in: items)
        XCTAssertEqual(
            open.representedObject as? OutlineRowKey,
            .finding(category: "mac-app-store", title: Self.appStoreTitle)
        )
        XCTAssertEqual(open.action, #selector(AppDelegate.openResolutions(_:)))
    }
}
