import AppKit
import XCTest

@testable import Downtimer

/// The Resolutions window's title bar: *Hide*, the Expert switch and the update slot, asserted
/// through the predicates and the window's own data source, never through `NSApp` or a window.
@MainActor
final class TitlebarTests: XCTestCase {
    private func row(
        _ category: SidebarCategory, title: String = "t", blocking: Bool, command: String = "",
        itemCommand: String = "", actionable: Bool = true
    ) -> String {
        let items = itemCommand.isEmpty ? "[]"
            : #"[{"name":"one","path":"/tmp/one","command":"\#(itemCommand)"}]"#
        return """
        {"category":"\(category.rawValue)","title":"\(title)","detail":"d","count":1,
         "command":"\(command)","command_note":"","spends_credentials":false,
         "privileged":false,"tier":2,"light":"\(category.light)","blocks_light":\(blocking),
         "items":\(items),"actionable":\(actionable)}
        """
    }

    private func resolution(
        _ category: SidebarCategory, title: String = "t", blocking: Bool, command: String = "",
        itemCommand: String = "", actionable: Bool = true
    ) throws -> Resolution {
        let json = row(
            category, title: title, blocking: blocking, command: command,
            itemCommand: itemCommand, actionable: actionable
        )
        return try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    // MARK: - Expert

    /// The commands the daemon writes today, by the criterion each meets.
    func testTheExpertCriteriaMatchTheCommandsTheDaemonHandsOver() {
        let expert = [
            "sudo rm '/Library/LaunchDaemons/com.example.orphan.plist'",
            "sudo /usr/sbin/installer -pkg '/tmp/Tool.pkg' -target /",
            "cd /tmp && sudo /usr/sbin/installer -pkg x.pkg -target /",
            "autopkg make-override outset.install",
            "/usr/libexec/PlistBuddy -c 'Set :Input:ARCH arm64' '/o/X.recipe' && autopkg run -v X",
            "/usr/libexec/PlistBuddy -c 'Add :Input:SPARKLE_FEED_URL string https://e/x' '/o/Y'",
            "gh repo sync me/thing && git -C /src/thing pull --ff-only",
            "rm -rf '/Users/me/src/old-clone'",
            "git -C /src/wt worktree remove /src/wt",
        ]
        for command in expert {
            XCTAssertTrue(ExpertKnowledge.requires(command: command), command)
        }
        let plain = [
            "git -C /src/thing pull --ff-only",
            "autopkg run -v local.install.Go",
            "open macappstore://showUpdatesPage",
            "/usr/libexec/PlistBuddy -c 'Print :Input' '/o/X.recipe'",
            "ls '/Users/pseudo sudoer/rm -rfx'",
            "autopkg repo-update all",
            "",
        ]
        for command in plain {
            XCTAssertFalse(ExpertKnowledge.requires(command: command), command)
        }
    }

    func testAnItemsCommandMakesItsFindingExpert() throws {
        let row = try resolution(
            .autopkgOverrides, blocking: false, itemCommand: "autopkg make-override X.install"
        )
        XCTAssertTrue(ExpertKnowledge.requires(row))
        let plain = try resolution(.gitRepos, blocking: false, itemCommand: "git pull --ff-only")
        XCTAssertFalse(ExpertKnowledge.requires(plain))
    }

    /// The binding exception: a finding that blocks a light stays in the main window whatever
    /// the switch says, because hiding it leaves a failing square with nothing naming why.
    func testABlockingFindingIsNeverHiddenByTheExpertSwitch() throws {
        let blocking = try resolution(.rosetta, blocking: true, command: "sudo rm /x")
        XCTAssertFalse(ExpertKnowledge.hiddenFromMainWindow(blocking, expert: false))
        XCTAssertFalse(ExpertKnowledge.hiddenFromMainWindow(blocking, expert: true))
        let optional = try resolution(.rosetta, blocking: false, command: "sudo rm /x")
        XCTAssertTrue(ExpertKnowledge.hiddenFromMainWindow(optional, expert: false))
        XCTAssertFalse(ExpertKnowledge.hiddenFromMainWindow(optional, expert: true))
        let plain = try resolution(.gitRepos, blocking: false, command: "git pull --ff-only")
        XCTAssertFalse(ExpertKnowledge.hiddenFromMainWindow(plain, expert: false))
    }

    // MARK: - Hide

    /// Outlined pills stay; every verdict drawn without an outline goes, except *not checked*,
    /// which is unknown rather than nothing to do. A check a setting switched off goes.
    func testHideTakesEveryUnoutlinedVerdictAndLeavesTheOutlinedOnes() {
        let expected: [(SidebarVerdict, Bool)] = [
            (.blocking(2), false), (.optional(3), false), (.waiting(4), true),
            (.confirmed(5), true), (.clean, true), (.notChecked, false),
            (.switchedOff("GitToolchainRepos"), true),
        ]
        for (verdict, hidden) in expected {
            XCTAssertEqual(SidebarModel.hiddenWhenQuiet(verdict), hidden, verdict.summary)
        }
    }

    func testHideDropsQuietPillsAndTheSectionLabelsLeftWithNone() throws {
        let model = SidebarModel { _, _ in }
        model.hidesOptional = false
        let report = [
            try resolution(.gitRepos, blocking: true),
            try resolution(.rosetta, blocking: false),
            try resolution(.macAppStore, blocking: false, actionable: false),
        ]
        // Every category examined, so nothing reads as not checked.
        model.show(
            resolutions: report, verifications: [],
            checked: SidebarCategory.allCases.map(\.rawValue), palette: .accessible,
            showsEmoji: false
        )
        XCTAssertEqual(model.visibleSections.map(\.light), model.sections.map(\.light))
        model.hidesQuiet = true
        let shown = model.visibleSections.flatMap(\.rows).map(\.category)
        XCTAssertEqual(shown, [.gitRepos, .rosetta])
        // Apple's only finding is waiting, and Requirements has nothing: both section labels go.
        XCTAssertEqual(model.visibleSections.map(\.light), ["git", "thirdparty"])
        // Every verdict is still computed from the whole report, less the categories that
        // appear only with rows, which this report has none of.
        XCTAssertEqual(
            model.sections.flatMap(\.rows).count,
            SidebarCategory.allCases.filter { !$0.appearsOnlyWithRows }.count
        )
    }

    // MARK: - The window

    private func report(_ rows: [String]) throws -> ResolutionReport {
        let json = #"{"schema":2,"generated_utc":"2026-12-12T00:00:00Z","resolutions":["#
            + rows.joined(separator: ",") + #"],"verifications":[],"checked":"#
            + checkedEverything + "}"
        return try JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    /// Every category examined, so none stays in the column as not checked.
    private let checkedEverything = "[" + SidebarCategory.allCases.map { "\"\($0.rawValue)\"" }
        .joined(separator: ",") + "]"

    private func window(_ preferences: LayoutPreferences) -> ResolutionWindow {
        ResolutionWindow(config: { AppConfig() }, preferences: preferences)
    }

    /// A window that lists optional work, as after *Show All*.
    private func showingAll() -> ResolutionWindow {
        let preferences = LayoutPreferences()
        preferences.values[AppConfig.hidesOptionalPreferenceKey] = false
        return window(preferences)
    }

    private func findings(_ window: ResolutionWindow) -> [String] {
        window.selectableRows.compactMap {
            guard case .finding(_, let title) = $0 else { return nil }
            return title
        }
    }

    func testTheWindowHidesExpertFindingsUnlessTheyBlockOrExpertIsOn() throws {
        let rows = [
            row(.rosetta, title: "blocking sudo", blocking: true, command: "sudo rm /x"),
            row(.rosetta, title: "optional sudo", blocking: false, command: "sudo rm /y"),
            row(.gitRepos, title: "plain", blocking: false, command: "git pull"),
        ]
        let shown = showingAll()
        _ = shown.contentView(showing: try report(rows))
        XCTAssertEqual(findings(shown), ["plain", "blocking sudo"])
        shown.display.expert = true
        XCTAssertEqual(Set(findings(shown)), ["plain", "blocking sudo", "optional sudo"])
        // Toggling redraws from the report already read; nothing it hid becomes history.
        shown.display.expert = false
        let roots = shown.outlineView(NSOutlineView(), numberOfChildrenOfItem: nil)
        XCTAssertEqual(roots, 2, "two lights and no struck-through rows")
    }

    /// What the category column draws for `category`: its verdict's words.
    private func verdict(_ category: SidebarCategory, in window: ResolutionWindow) -> String? {
        window.sidebar.sections.flatMap(\.rows).first { $0.category == category }?.verdict.summary
    }

    /// The clean-Mac report of 2026-12-28: AutoPkg's own `make-override` is the only *CLI tools*
    /// row, and Expert hides it. The category reads as nothing to do rather than *1 optional*
    /// with no row to show, and Expert on counts it again.
    func testTheColumnLeavesOutWhatTheExpertSwitchHides() throws {
        let rows = [
            row(.cliTools, title: "1 command-line tool AutoPkg could keep current",
                blocking: false, itemCommand: "autopkg make-override AutoPkg-Release.install"),
        ]
        let shown = showingAll()
        _ = shown.contentView(showing: try report(rows))
        XCTAssertEqual(verdict(.cliTools, in: shown), SidebarVerdict.clean.summary)
        shown.display.expert = true
        XCTAssertEqual(verdict(.cliTools, in: shown), SidebarVerdict.optional(1).summary)
        shown.display.expert = false
        XCTAssertEqual(verdict(.cliTools, in: shown), SidebarVerdict.clean.summary)
        // A blocking expert row is never hidden, so it is never left out of the count.
        let blocking = showingAll()
        _ = blocking.contentView(showing: try report([
            row(.rosetta, title: "blocking sudo", blocking: true, command: "sudo rm /x"),
        ]))
        XCTAssertEqual(verdict(.rosetta, in: blocking), SidebarVerdict.blocking(1).summary)
    }

    /// The owner's rule of 2026-12-28: Expert may show more optional work, as long as every count
    /// agrees with the sidebar and optional work never gets the solid outline, the bold or the
    /// ■ that mean a light is blocked. The window header and the status menu count what the
    /// sidebar counts, Expert off and on.
    func testEveryCountFollowsTheExpertSwitchAndOptionalWorkStaysDashed() throws {
        let rows = [
            row(.cliTools, title: "1 command-line tool AutoPkg could keep current",
                blocking: false, itemCommand: "autopkg make-override AutoPkg-Release.install"),
        ]
        let findings = try report(rows).resolutions
        let shown = showingAll()
        _ = shown.contentView(showing: try report(rows))
        // Expert off: no category, no header count and no menu count.
        XCTAssertFalse(shown.headerText.contains("with something to close"), shown.headerText)
        XCTAssertTrue(shown.headerText.contains("expert knowledge"), shown.headerText)
        XCTAssertEqual(
            AppDelegate.resolutionsTitle(
                findings: ExpertKnowledge.shown(findings, expert: false), seen: []
            ),
            "Resolutions…"
        )
        // Expert on: all three count the row, and it is optional work everywhere it is drawn.
        shown.display.expert = true
        XCTAssertTrue(shown.headerText.contains("with something to close"), shown.headerText)
        let visible = ExpertKnowledge.shown(findings, expert: true)
        // Counted, and new: a row Expert hid was never on screen to be seen.
        XCTAssertEqual(
            AppDelegate.resolutionsTitle(findings: visible, seen: []), "Resolutions… (1, 1 new)"
        )
        let pill = try XCTUnwrap(
            shown.sidebar.sections.flatMap(\.rows).first { $0.category == .cliTools }
        )
        XCTAssertEqual(pill.verdict.summary, SidebarVerdict.optional(1).summary)
        XCTAssertEqual(pill.verdict.outline, .dashed, "optional work drawn as a blocked light")
        XCTAssertFalse(pill.verdict.isEmphasized)
        let menuRow = try XCTUnwrap(
            AppDelegate.findingMenuItems(visible, seen: [], target: nil)
                .first { $0.representedObject is OutlineRowKey }
        )
        let title = try XCTUnwrap(menuRow.attributedTitle)
        XCTAssertFalse(title.string.contains("\u{25A0}"), title.string)
        let font = title.attribute(.font, at: 0, effectiveRange: nil) as? NSFont
        XCTAssertFalse(font?.fontDescriptor.symbolicTraits.contains(.bold) ?? true)
    }

    func testHideKeepsEveryFindingAndCommand() throws {
        let rows = [
            row(.gitRepos, title: "a", blocking: true, command: "git pull"),
            row(.rosetta, title: "b", blocking: false, itemCommand: "arch -arm64 x"),
        ]
        let shown = showingAll()
        _ = shown.contentView(showing: try report(rows))
        let before = findings(shown)
        XCTAssertEqual(before.count, 2)
        shown.display.hidesQuiet = true
        XCTAssertEqual(findings(shown), before)
        XCTAssertTrue(shown.selectableRows.contains {
            if case .item = $0 { return true } else { return false }
        })
        XCTAssertTrue(shown.sidebar.hidesQuiet, "the column follows the same choice")
    }

    // MARK: - Persistence

    func testBothChoicesPersistInThePreferenceDomain() {
        let preferences = LayoutPreferences()
        let first = ResolutionDisplay(preferences: preferences)
        XCTAssertFalse(first.hidesQuiet)
        XCTAssertFalse(first.expert)
        first.hidesQuiet = true
        first.expert = true
        XCTAssertEqual(preferences.values[AppConfig.hidesQuietPreferenceKey] as? Bool, true)
        XCTAssertEqual(preferences.values[AppConfig.expertPreferenceKey] as? Bool, true)
        // A new window, as after a relaunch, reads them back.
        let reopened = window(preferences)
        XCTAssertTrue(reopened.display.hidesQuiet)
        XCTAssertTrue(reopened.display.expert)
        XCTAssertTrue(reopened.sidebar.hidesQuiet)
        // Option is the key as it is now, never a preference.
        first.optionHeld = true
        XCTAssertEqual(preferences.values.count, 2)
    }

    // MARK: - Hide Complete, Hide Optional and the Expert switch

    func testTheButtonTitleFollowsOptionAndWhatIsHidden() {
        let display = ResolutionDisplay(preferences: LayoutPreferences())
        let controls = { ResolutionLeadingControls(display: display).hideTitle }
        // Opened on blocking rows: optional work is hidden, so the button offers Show All.
        XCTAssertTrue(display.hidesOptional, "the window opens with optional work hidden")
        XCTAssertEqual(controls(), ResolutionLeadingControls.showTitle)
        display.toggleHide()
        XCTAssertFalse(display.hidesQuiet || display.hidesOptional, "Show All clears both")
        XCTAssertEqual(controls(), ResolutionLeadingControls.hideCompleteTitle)
        display.optionHeld = true
        XCTAssertEqual(controls(), ResolutionLeadingControls.hideOptionalTitle)
        display.toggleHide()
        XCTAssertTrue(display.hidesQuiet && display.hidesOptional, "Hide Optional hides both")
        XCTAssertEqual(controls(), ResolutionLeadingControls.showTitle)
        display.optionHeld = false
        display.toggleHide()
        XCTAssertFalse(display.hidesQuiet || display.hidesOptional, "Show All clears both")
        display.toggleHide()
        XCTAssertTrue(display.hidesQuiet)
        XCTAssertFalse(display.hidesOptional, "without Option only complete work is hidden")
    }

    func testHideOptionalTakesOptionalFindingsAndTheirDashedPills() throws {
        let rows = [
            row(.gitRepos, title: "a", blocking: true, command: "git pull"),
            row(.rosetta, title: "b", blocking: false, itemCommand: "arch -arm64 x"),
        ]
        let shown = showingAll()
        _ = shown.contentView(showing: try report(rows))
        let before = findings(shown)
        shown.display.optionHeld = true
        shown.display.toggleHide()
        XCTAssertLessThan(findings(shown).count, before.count)
        let pills = shown.sidebar.visibleSections.flatMap(\.rows).map(\.category)
        XCTAssertEqual(pills, [.gitRepos], "the optional category leaves the column")
    }

    /// Opened as it opens, the outline holds only what fails a light, and the header says how
    /// many optional findings are out of view and where they are.
    func testTheWindowOpensOnBlockingRowsAndSaysWhereTheRestAre() throws {
        let rows = [
            row(.gitRepos, title: "a", blocking: true, command: "git pull"),
            row(.rosetta, title: "b", blocking: false, itemCommand: "arch -arm64 x"),
        ]
        let shown = window(LayoutPreferences())
        let content = shown.contentView(showing: try report(rows))
        XCTAssertEqual(findings(shown), ["a"])
        let header = Self.texts(in: content).first { $0.contains("Scanned") } ?? ""
        XCTAssertTrue(header.contains("1 optional finding is in Side Quests"), header)
        shown.display.toggleHide()
        XCTAssertEqual(findings(shown), ["a", "b"], "Show All lists the optional work here")
    }

    // MARK: - Light switches (T48)

    /// A switch off takes its light's heading out of the outline and its categories out of the
    /// column, and the header line still counts that light's blocking rows, naming the lights
    /// shown. The choice is saved and a new window, as after closing this one, reads it back.
    func testASwitchOffHidesItsLightButTheHeaderStillCountsIt() throws {
        let rows = [
            row(.macAppStore, title: "apple work", blocking: true, command: "open x"),
            row(.gitRepos, title: "git work", blocking: true, command: "git pull"),
            row(.rosetta, title: "third-party work", blocking: true, command: "arch x"),
        ]
        let preferences = LayoutPreferences()
        let shown = window(preferences)
        let content = shown.contentView(showing: try report(rows))
        XCTAssertEqual(Set(findings(shown)), ["apple work", "git work", "third-party work"])
        shown.sidebar.setShown("git", false)
        shown.sidebar.setShown("thirdparty", false)
        XCTAssertEqual(findings(shown), ["apple work"], "the hidden lights' headings went")
        XCTAssertEqual(shown.sidebar.hiddenLights, ["git", "thirdparty"])
        let header = Self.texts(in: content).first { $0.contains("Scanned") } ?? ""
        XCTAssertTrue(header.hasPrefix("3 categories with something to close."), header)
        XCTAssertTrue(header.hasSuffix(" (showing Apple only)"), header)
        XCTAssertEqual(shown.headerText, header)
        XCTAssertEqual(
            preferences.values[AppConfig.hiddenLightsPreferenceKey] as? [String],
            ["git", "thirdparty"]
        )
        let reopened = window(preferences)
        _ = reopened.contentView(showing: try report(rows))
        XCTAssertEqual(reopened.display.hiddenLights, ["git", "thirdparty"])
        XCTAssertEqual(findings(reopened), ["apple work"])
        XCTAssertTrue(reopened.headerText.hasSuffix(" (showing Apple only)"))
        reopened.sidebar.setShown("git", true)
        XCTAssertTrue(reopened.headerText.hasSuffix(" (showing Apple and Git only)"))
        reopened.sidebar.setShown("thirdparty", true)
        XCTAssertFalse(reopened.headerText.contains("(showing"), reopened.headerText)
    }

    func testTheFilterNoteNamesTheLightsShownAndIgnoresALightSwitchedOff() {
        let note = ResolutionWindow.filterNote
        XCTAssertEqual(note([], []), "")
        XCTAssertEqual(note(["git"], []), "(showing Apple and Third-party only)")
        XCTAssertEqual(note(["apple", "git", "thirdparty"], []), "(showing no light)")
        // A light that is off has no switch, so hiding it filters nothing.
        XCTAssertEqual(note(["git"], ["git"]), "")
        XCTAssertEqual(note(["apple"], ["git"]), "(showing Third-party only)")
    }

    /// A menu row naming a finding under a hidden light turns that light back on, so the
    /// landing selects it rather than nothing.
    func testALandingOnAHiddenLightsFindingTurnsItsSwitchOn() throws {
        let rows = [
            row(.macAppStore, title: "apple work", blocking: true, command: "open x"),
            row(.rosetta, title: "third-party work", blocking: true, command: "arch x"),
        ]
        let preferences = LayoutPreferences()
        preferences.values[AppConfig.hiddenLightsPreferenceKey] = ["thirdparty"]
        let shown = window(preferences)
        _ = shown.contentView(showing: try report(rows))
        XCTAssertEqual(findings(shown), ["apple work"])
        XCTAssertTrue(shown.land(on: .finding(category: "rosetta", title: "third-party work")))
        XCTAssertEqual(shown.display.hiddenLights, [])
    }

    private static func texts(in root: NSView) -> [String] {
        // Depth first: every label's string.
        [(root as? NSTextField)?.stringValue].compactMap { $0 }
            + root.subviews.flatMap { texts(in: $0) }
    }

    func testTheExpertSwitchStaysVisibleWhileExpertIsOn() {
        let display = ResolutionDisplay(preferences: LayoutPreferences())
        XCTAssertFalse(display.showsExpertSwitch)
        display.optionHeld = true
        XCTAssertTrue(display.showsExpertSwitch)
        display.expert = true
        display.optionHeld = false
        XCTAssertTrue(display.showsExpertSwitch, "on, it stays drawn until it is turned off")
        display.toggleHide()
        XCTAssertTrue(display.showsExpertSwitch, "no hide state eclipses it")
        display.expert = false
        XCTAssertFalse(display.showsExpertSwitch)
    }

    // MARK: - The update slot

    /// A host that records accessories, standing in for the window's title bar.
    private final class FakeTitlebar: TitlebarAccessoryHost {
        var titlebarAccessoryViewControllers: [NSTitlebarAccessoryViewController] = []
        func addTitlebarAccessoryViewController(
            _ childViewController: NSTitlebarAccessoryViewController
        ) {
            titlebarAccessoryViewControllers.append(childViewController)
        }
        func removeTitlebarAccessoryViewController(at index: Int) {
            titlebarAccessoryViewControllers.remove(at: index)
        }
    }

    /// Absent, not empty: with nothing staged there is no trailing accessory to take title-bar
    /// width at all, and it goes again when the offer is withdrawn.
    func testTheTrailingSlotExistsOnlyWhileAnUpdateIsStaged() {
        let titlebar = FakeTitlebar()
        let offer = StagedUpdate()
        var restarts = 0
        let slot = UpdateSlot(offer: offer, host: titlebar, action: { restarts += 1 })
        XCTAssertTrue(titlebar.titlebarAccessoryViewControllers.isEmpty, "nothing staged")
        offer.isStaged = true
        let trailing = titlebar.titlebarAccessoryViewControllers
        XCTAssertEqual(trailing.count, 1)
        XCTAssertEqual(trailing.first?.layoutAttribute, .trailing)
        XCTAssertGreaterThan(trailing.first?.view.frame.width ?? 0, 40, "sized to the pill")
        offer.isStaged = true
        XCTAssertEqual(titlebar.titlebarAccessoryViewControllers.count, 1, "added once")
        offer.isStaged = false
        XCTAssertTrue(titlebar.titlebarAccessoryViewControllers.isEmpty, "withdrawn")
        withExtendedLifetime(slot) {}
        XCTAssertEqual(restarts, 0, "nothing restarts without a click")
    }

    /// The one-time hand-over takes the same slot under its own title and only while offered; a
    /// staged build outranks it, and the slot is resized, not left at the other title's width.
    func testTheSlotOffersTheHandoverOnlyWhileItIsOffered() {
        let titlebar = FakeTitlebar()
        let offer = StagedUpdate()
        let slot = UpdateSlot(offer: offer, host: titlebar, action: {}, handover: {})
        XCTAssertTrue(titlebar.titlebarAccessoryViewControllers.isEmpty)
        offer.handoverOffered = true
        XCTAssertEqual(offer.slotTitle, RestartToUpdatePill.handoverTitle)
        XCTAssertEqual(titlebar.titlebarAccessoryViewControllers.count, 1)
        let handoverWidth = titlebar.titlebarAccessoryViewControllers.first?.view.frame.width ?? 0
        XCTAssertGreaterThan(handoverWidth, 40)
        offer.isStaged = true
        XCTAssertEqual(offer.slotTitle, RestartToUpdatePill.title)
        XCTAssertEqual(titlebar.titlebarAccessoryViewControllers.count, 1, "one slot")
        let restartWidth = titlebar.titlebarAccessoryViewControllers.first?.view.frame.width ?? 0
        XCTAssertNotEqual(restartWidth, handoverWidth, accuracy: 0.5, "resized for its title")
        offer.isStaged = false
        offer.handoverOffered = false
        XCTAssertTrue(titlebar.titlebarAccessoryViewControllers.isEmpty, "withdrawn")
        withExtendedLifetime(slot) {}
    }

    // MARK: - Check for Updates

    /// The slot's rank: a staged restart, then the hand-over, then a look in progress, then a
    /// look's answer, then the Option-revealed button, then nothing.
    func testTheSlotRanksRestartHandoverCheckingResultThenTheButton() {
        let answer = UpdateCheckResult(note: "current: build 20261212.1200 is the newest")
        func slot(
            staged: Bool = false, handover: Bool = false, option: Bool = false,
            checking: Bool = false, asked: Bool = false, result: UpdateCheckResult? = nil
        ) -> UpdateSlotState? {
            StagedUpdate.slot(
                staged: staged, handover: handover, optionHeld: option, checking: checking,
                asked: asked, result: result
            )
        }
        XCTAssertNil(slot(), "nothing to offer, Option up")
        XCTAssertEqual(slot(option: true), .checkButton)
        XCTAssertNil(slot(checking: true), "the daily look does not put up a spinner on its own")
        XCTAssertEqual(slot(option: true, checking: true), .checking, "no button during a look")
        XCTAssertEqual(slot(asked: true), .checking, "Option released mid-look")
        XCTAssertEqual(slot(result: answer), .result(answer))
        XCTAssertEqual(slot(option: true, result: answer), .result(answer))
        XCTAssertEqual(slot(handover: true, option: true, asked: true), .handover)
        XCTAssertEqual(slot(staged: true, handover: true, option: true, asked: true), .restart)
    }

    /// Option reveals the button and releasing it takes the slot away again, added and removed
    /// like the restart.
    func testOptionRevealsCheckForUpdatesAndReleasingItHidesIt() {
        let titlebar = FakeTitlebar()
        let offer = StagedUpdate()
        var checks = 0
        let slot = UpdateSlot(offer: offer, host: titlebar, action: {}, check: { checks += 1 })
        XCTAssertTrue(titlebar.titlebarAccessoryViewControllers.isEmpty)
        offer.optionHeld = true
        XCTAssertEqual(offer.slotTitle, RestartToUpdatePill.checkTitle)
        XCTAssertEqual(titlebar.titlebarAccessoryViewControllers.count, 1)
        XCTAssertGreaterThan(titlebar.titlebarAccessoryViewControllers.first?.view.frame.width ?? 0, 40)
        offer.optionHeld = false
        XCTAssertTrue(titlebar.titlebarAccessoryViewControllers.isEmpty, "Option released")
        XCTAssertEqual(checks, 0, "nothing is checked without a click")
        withExtendedLifetime(slot) {}
    }

    /// A click: the spinner while the look runs, kept when Option is released, a second click
    /// ignored, then the answer, which clears itself and leaves the button while Option is held.
    func testACheckShowsTheSpinnerThenItsAnswerThenClears() async {
        let offer = StagedUpdate()
        let gate = FetchGate()
        var looks = 0
        offer.optionHeld = true
        let task = offer.checkNow(look: {
            looks += 1
            await gate.wait()
        }, note: { "current: build 20261201.0000 is the newest" })
        XCTAssertNotNil(task)
        XCTAssertEqual(offer.slot, .checking)
        offer.optionHeld = false
        XCTAssertEqual(offer.slot, .checking, "the spinner stays without Option")
        XCTAssertNil(offer.checkNow(look: { looks += 1 }, note: { "" }), "one look asked at a time")
        await gate.open()
        await task?.value
        XCTAssertEqual(looks, 1)
        XCTAssertEqual(offer.slotTitle, "Up to date")
        offer.optionHeld = true
        XCTAssertEqual(offer.slotTitle, "Up to date", "the answer outranks the button")
        offer.expire(generation: 0)
        XCTAssertEqual(offer.slotTitle, "Up to date", "an older result's timer clears nothing")
        offer.expire(generation: offer.finish(note: "failed: the feed answered 503"))
        XCTAssertEqual(offer.slot, .checkButton)
    }

    /// A look that stages a build shows *Restart to Update*, not a result.
    func testACheckThatStagesABuildTurnsIntoTheRestart() async {
        let offer = StagedUpdate()
        let task = offer.checkNow(
            look: { offer.isStaged = true }, note: { "build 20261212.1200 is staged" }
        )
        await task?.value
        XCTAssertEqual(offer.slot, .restart)
        XCTAssertNil(offer.result)
    }

    /// The updater's line as a short title, the whole line kept for the help.
    func testACheckResultNamesTheOutcomeAndCutsALongReason() {
        XCTAssertEqual(UpdateCheckResult(note: "current: nothing newer").title, "Up to date")
        XCTAssertEqual(
            UpdateCheckResult(note: "updater idle: no UpdateFeedURL is set").title,
            "Updates off: no UpdateFeedURL is set"
        )
        XCTAssertEqual(
            UpdateCheckResult(note: "refused: the feed is older").title,
            "Update refused: the feed is older"
        )
        XCTAssertEqual(
            UpdateCheckResult(note: "build 20261212.1200 is staged").title,
            "Downloaded, not offered yet"
        )
        let long = "failed: " + String(repeating: "the feed did not answer ", count: 5)
        let result = UpdateCheckResult(note: long)
        XCTAssertEqual(result.title.count, UpdateCheckResult.titleLimit)
        XCTAssertTrue(result.title.hasPrefix("Check failed: the feed"), result.title)
        XCTAssertTrue(result.title.hasSuffix("…"))
        XCTAssertEqual(result.note, long)
    }
}
