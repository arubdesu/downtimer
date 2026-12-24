import AppKit
import Combine
import SwiftUI
import XCTest

@testable import Downtimer

/// The Resolution window's category column, asserted through its model: `SidebarView` only says
/// how this reads. The verdict arithmetic itself is `SidebarTests`'; this is what the column
/// does with it.
@MainActor
final class SidebarModelTests: XCTestCase {
    private var chosen: [(category: SidebarCategory, summary: String)] = []

    override func setUp() {
        super.setUp()
        chosen = []
    }

    private func model() -> SidebarModel {
        SidebarModel { [weak self] category, verdict in
            self?.chosen.append((category, verdict.summary))
        }
    }

    private func resolution(
        category: SidebarCategory, blocking: Bool, count: Int, actionable: Bool = true
    ) throws -> Resolution {
        let json = """
        {"category":"\(category.rawValue)","title":"t","detail":"d","count":\(count),
         "command":"","command_note":"","spends_credentials":false,"privileged":false,
         "tier":3,"light":"\(category.light)","blocks_light":\(blocking),"items":[],
         "actionable":\(actionable)}
        """
        return try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    /// The pill for `category` in `model`, which every category has.
    private func pill(_ category: SidebarCategory, in model: SidebarModel) -> SidebarPill? {
        model.sections.flatMap(\.rows).first { $0.category == category }
    }

    func testEveryCategoryHasOnePillUnderItsLightInTheMenusOrder() {
        let model = model()
        model.show(
            resolutions: [], verifications: [], checked: [], palette: .accessible,
            showsEmoji: false
        )
        XCTAssertEqual(
            model.sections.map(\.light), StatusStore.lightOrder + [SidebarCategory.prerequisite]
        )
        XCTAssertEqual(
            model.sections.map(\.label), ["Apple", "Git", "Third-party", "Requirements"]
        )
        // Within a section, declaration order: the enum is the one place the order is written.
        // A manager's category with no rows is not drawn at all.
        let always = SidebarCategory.allCases.filter { !$0.appearsOnlyWithRows }
        for section in model.sections {
            XCTAssertEqual(
                section.rows.map(\.category),
                always.filter { $0.light == section.light },
                section.light
            )
        }
        XCTAssertEqual(model.sections.flatMap(\.rows).count, always.count)
    }

    /// carafe, Workbrew and Brewfile, and the four build caches, are drawn only while one has a
    /// finding or a confirmation, each on its own: rows in one do not bring in another.
    func testEachManagersCategoryAppearsOnlyWithRows() throws {
        let managers: [SidebarCategory] = [.carafe, .workbrew, .brewfile]
        let caches: [SidebarCategory] = [.bazelCache, .goCache, .pipCache, .npmCache]
        XCTAssertEqual(SidebarCategory.allCases.filter(\.appearsOnlyWithRows), managers + caches)
        let goRow = SidebarModel.sections(
            resolutions: [try resolution(category: .goCache, blocking: false, count: 1)],
            verifications: []
        ).flatMap(\.rows).map(\.category)
        XCTAssertTrue(goRow.contains(.goCache))
        XCTAssertFalse(goRow.contains(.bazelCache))
        let empty = SidebarModel.sections(resolutions: [], verifications: [])
        for category in managers {
            XCTAssertFalse(
                empty.flatMap(\.rows).contains { $0.category == category }, category.rawValue
            )
        }
        let withRow = SidebarModel.sections(
            resolutions: [try resolution(category: .workbrew, blocking: false, count: 2)],
            verifications: []
        ).flatMap(\.rows).map(\.category)
        XCTAssertTrue(withRow.contains(.workbrew))
        XCTAssertFalse(withRow.contains(.carafe))
        XCTAssertFalse(withRow.contains(.brewfile))
        let confirmed = try JSONDecoder().decode(Verification.self, from: Data("""
            {"category":"brewfile","title":"t","count":1,"detail":"d","items":[]}
            """.utf8))
        let withConfirmation = SidebarModel.sections(resolutions: [], verifications: [confirmed])
            .flatMap(\.rows).map(\.category)
        XCTAssertTrue(withConfirmation.contains(.brewfile))
        // IT-managed keeps its place either way, as every other category does.
        XCTAssertTrue(empty.flatMap(\.rows).contains { $0.category == .munkiManaged })
    }

    func testThePillSaysOnlyWhatIsWorkAndCountsItInWords() throws {
        let model = model()
        model.show(
            resolutions: [
                try resolution(category: .gitRepos, blocking: true, count: 2),
                try resolution(category: .gitRepos, blocking: false, count: 5),
                try resolution(category: .macAppStore, blocking: false, count: 3),
                // Reported, with nothing anybody can do about it now: not optional work, and
                // not "nothing to do" either, which is how examined-and-clean reads.
                try resolution(
                    category: .appleBundled, blocking: false, count: 4, actionable: false
                ),
            ],
            verifications: [], checked: ["terraform"], palette: .accessible, showsEmoji: false
        )
        let lines = [SidebarCategory.gitRepos, .macAppStore, .appleBundled, .terraform, .precommit]
            .compactMap { pill($0, in: model) }
            .map { model.summaryLine(for: $0) }
        XCTAssertEqual(
            lines, ["2 to fix", "3 optional", "4 waiting", "nothing to do", "not checked"]
        )
    }

    func testTheOutlineShapeFollowsTheVerdictAndOnlyBlockingIsBold() throws {
        let model = model()
        model.show(
            resolutions: [
                try resolution(category: .gitRepos, blocking: true, count: 1),
                try resolution(category: .macAppStore, blocking: false, count: 1),
            ],
            verifications: [], checked: [], palette: .monochrome, showsEmoji: false
        )
        let blocking = try XCTUnwrap(pill(.gitRepos, in: model))
        let optional = try XCTUnwrap(pill(.macAppStore, in: model))
        let unexamined = try XCTUnwrap(pill(.terraform, in: model))
        XCTAssertEqual(blocking.verdict.outline, .solid)
        XCTAssertEqual(optional.verdict.outline, .dashed)
        XCTAssertEqual(unexamined.verdict.outline, .none)
        XCTAssertTrue(blocking.verdict.isEmphasized)
        XCTAssertFalse(optional.verdict.isEmphasized)
        XCTAssertTrue(unexamined.isUnexamined)
        XCTAssertFalse(blocking.isUnexamined)
        // The palette reaches the pill, so Differentiate without color takes the hue away.
        XCTAssertEqual(model.palette, .monochrome)
        XCTAssertEqual(
            blocking.verdict.stroke(palette: model.palette), SidebarVerdict.workHue(.monochrome)
        )
    }

    func testTheEmojiFollowsTheSettingAndNeverReplacesTheWords() throws {
        let model = model()
        let rows = [try resolution(category: .cliTools, blocking: true, count: 3)]
        model.show(
            resolutions: rows, verifications: [], checked: [], palette: .accessible,
            showsEmoji: true
        )
        let shown = try XCTUnwrap(pill(.cliTools, in: model))
        XCTAssertEqual(
            model.summaryLine(for: shown), SidebarVerdict.blocking(3).emoji + " 3 to fix"
        )
        model.show(
            resolutions: rows, verifications: [], checked: [], palette: .accessible,
            showsEmoji: false
        )
        XCTAssertEqual(model.summaryLine(for: shown), "3 to fix")
    }

    func testVoiceOverHearsTheSectionTheCategoryAndTheVerdict() throws {
        let model = model()
        model.show(
            resolutions: [try resolution(category: .cliTools, blocking: true, count: 3)],
            verifications: [], checked: [], palette: .accessible, showsEmoji: true
        )
        let shown = try XCTUnwrap(pill(.cliTools, in: model))
        XCTAssertEqual(shown.accessibilityLabel, "Third-party, CLI tools, 3 to fix")
        XCTAssertEqual(shown.toolTip, "CLI tools: 3 to fix")
        XCTAssertFalse(shown.accessibilityLabel.contains(SidebarVerdict.blocking(3).emoji))
    }

    func testAClickHandsBackTheCategoryWithTheVerdictItsPillShows() throws {
        let model = model()
        model.show(
            resolutions: [try resolution(category: .gitRepos, blocking: false, count: 2)],
            verifications: [], checked: [], palette: .accessible, showsEmoji: false
        )
        // An empty category is still clickable: its explanation is what the click is for.
        for category in [SidebarCategory.gitRepos, .terraform] {
            model.select(try XCTUnwrap(pill(category, in: model)))
        }
        XCTAssertEqual(chosen.map(\.category), [.gitRepos, .terraform])
        XCTAssertEqual(chosen.map(\.summary), ["2 optional", "not checked"])
    }

    func testANewReportRepaintsThePills() throws {
        let model = model()
        model.show(
            resolutions: [try resolution(category: .gitRepos, blocking: true, count: 1)],
            verifications: [], checked: [], palette: .accessible, showsEmoji: false
        )
        model.show(
            resolutions: [], verifications: [], checked: ["git-repos"], palette: .accessible,
            showsEmoji: false
        )
        let pill = try XCTUnwrap(pill(.gitRepos, in: model))
        XCTAssertEqual(model.summaryLine(for: pill), "nothing to do")
    }
    /// The window's half: the column shows the report the window adopted, and only a rebuild
    /// changes it, so a refresh of unchanged bytes publishes nothing for SwiftUI to redraw.
    func testTheWindowRepaintsTheColumnOnlyWhenTheReportChanges() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-sidebar-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let reportURL = directory.appendingPathComponent("resolutions.json")
        func write(blocking: Bool) throws {
            let json = """
            {"schema":1,"generated_utc":"2026-11-24T00:00:00Z","checked":["git-repos"],
             "resolutions":[{"category":"git-repos","title":"t","detail":"","count":1,
             "command":"","command_note":"","spends_credentials":false,"privileged":false,
             "tier":1,"light":"git","blocks_light":\(blocking),"items":[]}]}
            """
            try Data(json.utf8).write(to: reportURL)
        }
        // Emoji off, so the summary compared is the words alone - and the setting reaches it.
        var settings = AppConfig()
        settings.sidebarEmoji = false
        let window = ResolutionWindow(
            config: { settings }, reportURL: reportURL, isShowing: { true },
            preferences: LayoutPreferences()
        )
        _ = window.contentView(showing: LayoutFixtures.resolutionReport())
        let gitRepos = { try XCTUnwrap(self.pill(.gitRepos, in: window.sidebar)) }
        XCTAssertEqual(window.sidebar.summaryLine(for: try gitRepos()), "3 to fix")
        var published = 0
        let watch = window.sidebar.objectWillChange.sink { published += 1 }
        defer { watch.cancel() }
        try write(blocking: false)
        window.refreshIfVisible()
        XCTAssertEqual(window.sidebar.summaryLine(for: try gitRepos()), "1 optional")
        let afterChange = published
        XCTAssertGreaterThan(afterChange, 0)
        window.refreshIfVisible()
        try write(blocking: false)
        window.refreshIfVisible()
        XCTAssertEqual(published, afterChange, "unchanged bytes repainted the column")
    }
    /// The column scrolls inside the window, so its document view must be as tall as its pills:
    /// a shorter one leaves the last rows where no scroll can reach them.
    func testTheScrolledColumnIsAsTallAsEveryPill() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: LayoutFixtures.resolutionReport())
        content.frame = NSRect(
            x: 0, y: 0, width: ResolutionWindowMetrics.minimumContentWidth, height: 420
        )
        content.layoutSubtreeIfNeeded()
        // The one scroll view whose document is the SwiftUI column.
        let scroll = try XCTUnwrap(content.subviews.compactMap { $0 as? NSScrollView }
            .first { $0.documentView is NSHostingView<SidebarView> })
        let column = try XCTUnwrap(scroll.documentView)
        let rows = NSHostingController(rootView: SidebarView(model: window.sidebar).content)
            .sizeThatFits(in: CGSize(
                width: ResolutionWindowMetrics.sidebarWidth, height: CGFloat.infinity
            ))
        XCTAssertEqual(scroll.frame.width, ResolutionWindowMetrics.sidebarWidth)
        XCTAssertLessThan(scroll.frame.height, rows.height, "the fixture must need to scroll")
        XCTAssertEqual(column.frame.height, rows.height, accuracy: 0.5)
    }
    /// The dash is the verdict's color-free signal, so it is checked where it is drawn: along
    /// the pill's top edge a solid outline is continuous and a dashed one has gaps.
    func testTheDashedOutlineIsDrawnWithGaps() throws {
        func inkedFraction(_ outline: SidebarOutline, stroke: NSColor? = .black) throws -> Double {
            let pill = SidebarPillBackground(fill: .clear, stroke: stroke, outline: outline)
                .frame(width: ResolutionWindowMetrics.sidebarWidth, height: 38)
            let renderer = ImageRenderer(content: pill)
            renderer.scale = 1
            let image = try XCTUnwrap(renderer.cgImage)
            let bitmap = NSBitmapImageRep(cgImage: image)
            // The middle of the 1.5pt stroke on the top edge, clear of the rounded corners.
            let corner = Int(SidebarPillBackground.radius) + 2
            let columns = corner..<(bitmap.pixelsWide - corner)
            let inked = columns.filter { column in
                (bitmap.colorAt(x: column, y: 1)?.alphaComponent ?? 0) > 0.3
            }
            return Double(inked.count) / Double(columns.count)
        }
        XCTAssertGreaterThan(try inkedFraction(.solid), 0.95)
        let dashed = try inkedFraction(.dashed)
        XCTAssertLessThan(dashed, 0.8, "a dashed outline drew \(dashed) of its edge")
        XCTAssertGreaterThan(dashed, 0.3)
        // `SidebarVerdict.stroke` is nil for every unoutlined verdict, and nil draws nothing.
        XCTAssertEqual(try inkedFraction(.none, stroke: SidebarVerdict.clean.stroke()), 0)
    }

    func testALightSwitchedOffHasNoSectionLabelAndNoRows() throws {
        let data = SideQuestFixtures.reportData([
            SideQuestFixtures.finding("git-repos", blocks: true, items: [.init(name: "a", path: "/r/a")]),
            SideQuestFixtures.finding("mac-app-store", blocks: true, items: [.init(name: "P", path: "/P.app")]),
        ])
        let report = try XCTUnwrap(ResolutionReport.decode(data)).withoutLights(["git"])
        XCTAssertEqual(report.resolutions.map(\.category), ["mac-app-store"])
        let model = model()
        model.show(
            resolutions: report.resolutions, verifications: report.verifications,
            checked: report.checked, palette: .accessible, showsEmoji: false, lightsOff: ["git"]
        )
        XCTAssertEqual(
            model.sections.map(\.light), ["apple", "thirdparty", SidebarCategory.prerequisite]
        )
        XCTAssertNil(pill(.gitRepos, in: model))
    }

    // MARK: - The fold, one per light

    private func show(_ model: SidebarModel, _ resolutions: [Resolution], checked: [String] = []) {
        model.show(
            resolutions: resolutions, verifications: [], checked: checked, palette: .accessible,
            showsEmoji: false
        )
    }

    /// The drawn section for `light`, which every light that is on has while anything in it is
    /// drawn.
    private func section(_ light: String, in model: SidebarModel) throws -> SidebarSection {
        try XCTUnwrap(model.visibleSections.first { $0.light == light }, light)
    }

    /// Every category behind any fold line, as drawn.
    private func folded(_ model: SidebarModel) -> [SidebarCategory] {
        model.visibleSections.flatMap(\.folded).map(\.category)
    }

    /// No drawn section holds a category of another light, above its fold line or behind it:
    /// the fold is part of its light's section, never a group of its own, and there is no
    /// section that is not a light's (or *Requirements*).
    func testNoSectionGroupsCategoriesFromMoreThanOneLight() throws {
        let model = model()
        model.hidesOptional = false
        show(model, [
            try resolution(category: .autopkgCache, blocking: false, count: 24),
            try resolution(category: .referenceClones, blocking: false, count: 2),
            try resolution(category: .macAppStore, blocking: true, count: 1),
        ], checked: ["apple-bundled"])
        let groups = StatusStore.lightOrder + [SidebarCategory.prerequisite]
        for section in model.visibleSections {
            XCTAssertTrue(groups.contains(section.light), "\(section.light) is not a light")
            for pill in section.rows + section.folded {
                XCTAssertEqual(pill.category.light, section.light, pill.category.rawValue)
            }
        }
        XCTAssertEqual(model.visibleSections.map(\.light), groups)
    }

    /// Each quiet category sits behind its own light's fold line and nowhere else; every other
    /// category stays above the fold lines, and no category is drawn twice or dropped. The set
    /// is exactly the `canBlockALight` false categories, which `test_classification` holds equal
    /// to the daemon's derived `QUIET_CATEGORIES`.
    func testAQuietCategorySitsInItsOwnLightsFold() throws {
        let model = model()
        show(model, [
            try resolution(category: .autopkgCache, blocking: false, count: 24),
            try resolution(category: .referenceClones, blocking: false, count: 2),
        ], checked: ["apple-bundled"])
        // The quiet categories drawn without rows: the build caches appear only with them.
        let quiet = SidebarCategory.allCases.filter { !$0.canBlockALight && !$0.appearsOnlyWithRows }
        XCTAssertFalse(quiet.isEmpty)
        for light in Set(quiet.map(\.light)) {
            XCTAssertEqual(
                try section(light, in: model).folded.map(\.category),
                quiet.filter { $0.light == light }, light
            )
        }
        XCTAssertEqual(Set(folded(model)), Set(quiet))
        let above = model.visibleSections.flatMap(\.rows).map(\.category)
        // A manager's category with no rows is not drawn, folded or not.
        let drawn = SidebarCategory.allCases.filter { !$0.appearsOnlyWithRows }
        XCTAssertEqual(Set(above), Set(drawn).subtracting(quiet))
        XCTAssertEqual(above.count + folded(model).count, drawn.count)
        // Each fold line counts only its own light's categories, the way they count themselves.
        XCTAssertEqual(SidebarModel.foldSummary(try section("git", in: model).folded), "2 optional")
        XCTAssertEqual(
            SidebarModel.foldSummary(try section("thirdparty", in: model).folded), "24 optional"
        )
    }

    /// A light whose categories can all block, *Requirements* here, has no fold line.
    func testALightWithNoQuietCategoryHasNoFoldLine() throws {
        let model = model()
        show(model, [])
        XCTAssertTrue(try section(SidebarCategory.prerequisite, in: model).folded.isEmpty)
    }

    /// A quiet category drawn blocking anyway stays above its light's fold line: the fold never
    /// hides ■.
    func testAQuietCategoryDrawnBlockingStaysUnderItsLight() throws {
        let model = model()
        show(model, [try resolution(category: .autopkgCache, blocking: true, count: 1)])
        XCTAssertFalse(folded(model).contains(.autopkgCache))
        let thirdParty = try section("thirdparty", in: model)
        XCTAssertTrue(thirdParty.rows.contains { $0.category == .autopkgCache })
        XCTAssertFalse(model.foldIsOpen("thirdparty"), "something blocks, so it arrives closed")
    }

    func testTheFoldsArriveOpenWhenNothingBlocks() throws {
        let model = model()
        show(model, [try resolution(category: .gitRepos, blocking: false, count: 3)])
        for light in StatusStore.lightOrder {
            XCTAssertTrue(model.foldIsOpen(light), light)
        }
    }

    /// Something blocking in one light closes every light's fold as it arrives, so a quiet
    /// category never arrives open between the work.
    func testTheFoldsArriveClosedWhenAnythingBlocks() throws {
        let model = model()
        show(model, [
            try resolution(category: .gitRepos, blocking: false, count: 3),
            try resolution(category: .macAppStore, blocking: true, count: 1),
        ])
        for light in StatusStore.lightOrder {
            XCTAssertFalse(model.foldIsOpen(light), light)
        }
    }

    /// Decided once per sitting: a reload that changes what blocks moves nothing, the person's
    /// click holds across reloads, and the next sitting decides again from its own report.
    func testTheClickWinsUntilTheNextArrival() throws {
        let model = model()
        let blocking = [try resolution(category: .macAppStore, blocking: true, count: 1)]
        let clear = [try resolution(category: .macAppStore, blocking: false, count: 1)]
        show(model, blocking)
        XCTAssertFalse(model.foldIsOpen("git"))
        show(model, clear)
        XCTAssertFalse(model.foldIsOpen("git"), "a reload opened the fold under the reader")
        model.toggleFold("git")
        XCTAssertTrue(model.foldIsOpen("git"))
        show(model, blocking)
        XCTAssertTrue(model.foldIsOpen("git"), "a reload undid the click")
        model.awaitArrival()
        show(model, blocking)
        XCTAssertFalse(model.foldIsOpen("git"), "the next sitting kept the last one's click")
        model.awaitArrival()
        show(model, clear)
        XCTAssertTrue(model.foldIsOpen("git"))
    }

    /// A click opens or closes its own light's fold and no other.
    func testAClickMovesOnlyItsOwnLightsFold() throws {
        let model = model()
        show(model, [try resolution(category: .macAppStore, blocking: true, count: 1)])
        model.toggleFold("thirdparty")
        XCTAssertTrue(model.foldIsOpen("thirdparty"))
        XCTAssertFalse(model.foldIsOpen("apple"), "one light's click opened another's fold")
        XCTAssertFalse(model.foldIsOpen("git"), "one light's click opened another's fold")
        model.toggleFold("thirdparty")
        XCTAssertFalse(model.foldIsOpen("thirdparty"))
    }

    /// *Hide Complete* takes a fold's unoutlined categories as it takes anyone's, except one
    /// that was not checked, and *Hide Optional* removes every fold line once everything in the
    /// folds was checked, since nothing behind a fold line blocks.
    func testTheTitleBarHidesInsideTheFoldAsItDoesAboveIt() throws {
        let model = model()
        model.hidesOptional = false
        let cache = [try resolution(category: .autopkgCache, blocking: false, count: 24)]
        show(model, cache, checked: SidebarCategory.allCases.map(\.rawValue))
        model.hidesQuiet = true
        XCTAssertEqual(folded(model), [.autopkgCache])
        XCTAssertEqual(
            SidebarModel.foldSummary(try section("thirdparty", in: model).folded), "24 optional"
        )
        // A light whose quiet categories *Hide Complete* took has no fold line left.
        XCTAssertNil(model.visibleSections.first { $0.light == "apple" && !$0.folded.isEmpty })
        // A folded category nobody could check stays under both, with its verdict.
        let unchecked = SidebarCategory.allCases.map(\.rawValue)
            .filter { $0 != SidebarCategory.referenceClones.rawValue }
        model.hidesOptional = true
        show(model, cache, checked: unchecked)
        XCTAssertEqual(folded(model), [.referenceClones])
        XCTAssertEqual(
            SidebarModel.foldSummary(try section("git", in: model).folded), "not checked"
        )
        // What the folds hold is unchanged; only what is drawn moved. A build cache with no rows
        // is in no fold, as it is in no section.
        let quiet = SidebarCategory.allCases.filter { !$0.canBlockALight && !$0.appearsOnlyWithRows }
        XCTAssertEqual(model.foldRows.count, quiet.count)
    }

    /// *Hide Optional* removes every light's fold line and the categories behind it, with each
    /// quiet category's own verdict optional or fine, as the daemon writes them on a checked Mac.
    func testHideOptionalRemovesTheFoldLines() throws {
        let model = model()
        model.hidesOptional = false
        let quiet = try SidebarCategory.allCases.filter { !$0.canBlockALight }.map {
            try resolution(category: $0, blocking: false, count: 2)
        }
        show(model, quiet, checked: SidebarCategory.allCases.map(\.rawValue))
        XCTAssertEqual(Set(model.visibleSections.filter { !$0.folded.isEmpty }.map(\.light)),
                       ["apple", "git", "thirdparty"])
        model.hidesQuiet = true
        model.hidesOptional = true
        XCTAssertEqual(folded(model), [], "a fold line survived Hide Optional")
        // *Show All* brings them back and leaves each fold where it was.
        model.toggleFold("apple")
        model.hidesQuiet = false
        model.hidesOptional = false
        let everyQuiet = SidebarCategory.allCases.filter { !$0.canBlockALight }
        XCTAssertEqual(Set(folded(model)), Set(everyQuiet))
        // Nothing blocks, so the folds arrived open, and the click closed Apple's alone.
        XCTAssertFalse(model.foldIsOpen("apple"))
        XCTAssertTrue(model.foldIsOpen("git"))
    }

    func testALandingOnAFoldedCategoryOpensItsLightsFold() throws {
        let model = model()
        show(model, [try resolution(category: .macAppStore, blocking: true, count: 1)])
        XCTAssertFalse(model.foldIsOpen("thirdparty"))
        XCTAssertFalse(model.revealFolded("mac-app-store"))
        XCTAssertFalse(model.foldIsOpen("apple"), "a category above the fold line opened it")
        XCTAssertTrue(model.revealFolded("autopkg-cache"))
        XCTAssertTrue(model.foldIsOpen("thirdparty"))
        XCTAssertFalse(model.foldIsOpen("git"), "the landing opened another light's fold")
    }

    func testVoiceOverHearsEachFoldAsAHeaderWithItsLightCountsAndState() throws {
        let model = model()
        show(model, [
            try resolution(category: .macAppStore, blocking: true, count: 1),
            try resolution(category: .autopkgCache, blocking: false, count: 2),
        ])
        let thirdParty = try section("thirdparty", in: model)
        XCTAssertEqual(
            model.foldAccessibilityLabel(thirdParty),
            "Third-party, \(SidebarModel.foldLabel(count: 4)), 2 optional, collapsed"
        )
    }

    // MARK: - Switches, one per light (T48)

    /// A switch that is off leaves its light's section label, marked hidden, with no category
    /// and no fold line, whatever the title bar hides; the other lights and *Requirements* are
    /// untouched, and the verdicts and the folds' arrival still count every light.
    func testASwitchOffHidesItsLightsCategoriesAndFoldAndKeepsItsLabel() throws {
        let model = model()
        model.hidesOptional = false
        show(model, [
            try resolution(category: .macAppStore, blocking: true, count: 1),
            try resolution(category: .autopkgCache, blocking: false, count: 2),
        ])
        XCTAssertFalse(try section("thirdparty", in: model).folded.isEmpty)
        model.hiddenLights = ["thirdparty", "apple"]
        for light in ["thirdparty", "apple"] {
            let hidden = try section(light, in: model)
            XCTAssertTrue(hidden.isHidden, light)
            XCTAssertTrue(hidden.rows.isEmpty && hidden.folded.isEmpty, light)
            XCTAssertTrue(SidebarModel.sectionTitle(hidden).hasSuffix(" · hidden"))
        }
        XCTAssertFalse(try section("git", in: model).isHidden)
        XCTAssertFalse(try section("git", in: model).rows.isEmpty)
        XCTAssertFalse(try section(SidebarCategory.prerequisite, in: model).rows.isEmpty)
        // *Hide Complete* drops a quiet section, never a hidden one: its switch is the way back.
        model.hidesQuiet = true
        XCTAssertTrue(try section("thirdparty", in: model).isHidden)
        // `sections` keeps every category, so the blocking App Store pill still decides.
        XCTAssertNotNil(pill(.macAppStore, in: model))
        XCTAssertFalse(SidebarModel.foldArrivesOpen(model.sections))
        model.hiddenLights = []
        XCTAssertFalse(try section("apple", in: model).isHidden)
    }

    /// Each light's label has a switch and *Requirements*' has none; the Git switch exists
    /// only while the Git light is on, because its section does. A click goes to the window.
    func testEachLightHasASwitchAndRequirementsAndAGitLightOffHaveNone() {
        let model = model()
        var clicks: [String] = []
        model.switchLight = { light, shown in clicks.append("\(light) \(shown)") }
        model.show(
            resolutions: [], verifications: [], checked: [], palette: .accessible,
            showsEmoji: false
        )
        XCTAssertEqual(
            model.visibleSections.filter(\.hasSwitch).map(\.light), StatusStore.lightOrder
        )
        XCTAssertEqual(model.requirementSections.map(\.light), [SidebarCategory.prerequisite])
        model.setShown("apple", false)
        XCTAssertEqual(clicks, ["apple false"])
        model.show(
            resolutions: [], verifications: [], checked: [], palette: .accessible,
            showsEmoji: false, lightsOff: ["git"]
        )
        XCTAssertEqual(model.lightSections.map(\.light), ["apple", "thirdparty"])
    }
}
