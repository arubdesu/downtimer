import AppKit
import SwiftUI
import XCTest

@testable import Downtimer

/// One check for every window and tab the app ships, whatever draws it.
///
/// Each case builds its content through the builder the app uses, from fixtures, and puts it
/// where its window would: a width and height held at `windowSizeStayPut`, the priority a
/// window holds its own size at. Anything inside resisting compression harder than that is
/// what drags a window wider than its minimum - a plain label reporting its whole sentence as
/// its width did exactly that to Settings - so `fittingSize` against those two constraints is
/// the window's real floor. The other three checks need frames, so the content is then laid
/// out at the minimum size: no label wider than the view containing it, no ambiguous view, and
/// any wrapping label whose text does not fit on one line has more than one line's height.
/// A selected row is checked as well: it must be in view below the column header, and its title
/// must draw ink against the selection, emphasized and not.
///
/// A case may name states as well - each row of the Resolutions outline selected in turn - and
/// every state is checked at the minimum size, at a roomier one, and at the minimum again, in
/// that order on one view. A layout that only goes wrong after the content changes under it, or
/// after a resize, is the kind a single measurement of a freshly built view cannot see: the
/// detail pane was checked with nothing selected, so its text was empty, and a selected row's
/// title went to a word a line beside the (i) without failing anything.
///
/// The cases are plain views, so an AppKit builder and an `NSHostingView` are checked alike.
@MainActor
final class LayoutTests: XCTestCase {
    /// Something the content can be made to show, and what to call it in a failure.
    typealias State = (name: String, apply: @MainActor () -> Void)

    private struct Case {
        let name: String
        let minimum: NSSize
        let build: @MainActor () -> (content: NSView, states: [State])
    }

    private var directory: URL!

    override func setUp() {
        super.setUp()
        directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-layout-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: directory)
        super.tearDown()
    }

    private var cases: [Case] {
        [
            Case(name: "Resolutions", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
                let content = window.contentView(showing: LayoutFixtures.resolutionReport())
                // Through `land(on:)`, the path a click and the menu take, so the detail pane,
                // the (i) and the buttons are filled exactly as the operator sees them.
                let states = window.selectableRows.map { key in
                    (name: "\(key)", apply: { @MainActor in _ = window.land(on: key) })
                }
                Self.legacyScrollers(in: content)
                return (content, states)
            },
            // The title bar's choices change what the content draws: no quiet categories
            // under *Hide*, and expert findings back with Expert on.
            Case(name: "Resolutions, Hide on", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(
                    config: { AppConfig() }, preferences: LayoutPreferences()
                )
                window.display.hidesOptional = false
                window.display.hidesQuiet = true
                return Self.resolutionStates(window, LayoutFixtures.resolutionReport(mixed: true))
            },
            Case(name: "Resolutions, Expert on", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(
                    config: { AppConfig() }, preferences: LayoutPreferences()
                )
                window.display.hidesOptional = false
                window.display.expert = true
                return Self.resolutionStates(window, LayoutFixtures.resolutionReport(mixed: true))
            },
            // As the window opens: *Hide Optional* on, so the outline holds the blocking rows,
            // and the header says where the optional work went.
            Case(name: "Resolutions, opened on blocking rows", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(
                    config: { AppConfig() }, preferences: LayoutPreferences()
                )
                XCTAssertTrue(window.display.hidesOptional, "the window opens on blocking rows")
                return Self.resolutionStates(window, LayoutFixtures.resolutionReport(mixed: true))
            },
            // Every row with *More* open: the finding's whole account in the scrolling detail,
            // and the disclosure under it titled *Less*.
            Case(name: "Resolutions, More open", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(
                    config: { AppConfig() }, preferences: LayoutPreferences()
                )
                window.display.hidesOptional = false
                let content = window.contentView(showing: LayoutFixtures.longestCacheReport())
                window.toggleMore()
                let states = window.selectableRows.map { key in
                    (name: "\(key) more", apply: { @MainActor in _ = window.land(on: key) })
                }
                Self.legacyScrollers(in: content)
                return (content, states)
            },
            // Repo and app headings, the waiting rows under *Checked*, and categories that
            // could not be checked kept in the column under *Hide Complete*.
            Case(name: "Resolutions, grouped by repo with Checked", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(
                    config: { AppConfig() }, preferences: LayoutPreferences()
                )
                window.display.hidesOptional = false
                window.display.hidesQuiet = true
                let built = Self.resolutionStates(window, LayoutFixtures.groupedReport())
                XCTAssertTrue(
                    window.selectableRows.contains { if case .item = $0 { true } else { false } }
                )
                return built
            },
            // Each light's fold at the bottom of its section, closed as they arrive while
            // something blocks, and all opened. The column scrolls, so this checks its fit and ambiguity in the window;
            // `testTheResolutionsSidebarTruncatesInsteadOfWidening` checks the fold's lines.
            Case(name: "Resolutions, fold closed", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
                window.display.hidesOptional = false
                let built = Self.resolutionStates(
                    window, LayoutFixtures.resolutionReport(foldable: true)
                )
                XCTAssertFalse(
                    window.sidebar.foldIsOpen("thirdparty"), "the fixture blocks, so it is closed"
                )
                XCTAssertFalse(
                    window.sidebar.visibleSections.flatMap(\.folded).isEmpty,
                    "the fixture folds nothing"
                )
                return built
            },
            Case(name: "Resolutions, fold open", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
                window.display.hidesOptional = false
                let built = Self.resolutionStates(
                    window, LayoutFixtures.resolutionReport(foldable: true)
                )
                // Opened as a click opens it, then given the run loop SwiftUI redraws on; the
                // column's own height proves the case checks an open fold, not the closed one.
                let column = Self.sidebarColumn(in: built.content)
                built.content.layoutSubtreeIfNeeded()
                let closed = column?.intrinsicContentSize.height ?? 0
                for light in StatusStore.lightOrder {
                    window.sidebar.toggleFold(light)
                }
                Self.settle()
                built.content.layoutSubtreeIfNeeded()
                XCTAssertGreaterThan(
                    column?.intrinsicContentSize.height ?? 0, closed, "the fold did not open"
                )
                return built
            },
            // Each light's switch off in turn (T48): its section is a label and a switch alone,
            // its outline heading gone, and the header line naming the lights shown.
            switchOffCase("apple"),
            switchOffCase("git"),
            switchOffCase("thirdparty"),
            // Every row with a re-check's answer in the pane, worded as long as the daemon words
            // one. The outcome line competes for height with the remove command above it, which
            // for an `aws` receipt is hundreds of paths: the line must keep its wrapped lines and
            // the remove command scroll, and a line squeezed to one fails "does not wrap".
            Case(name: "Resolutions, re-checked", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
                let content = window.contentView(showing: LayoutFixtures.resolutionReport())
                let states = window.selectableRows.map { key in
                    (name: "\(key) re-checked", apply: { @MainActor in
                        _ = window.land(on: key)
                        window.showRecheckOutcome(LayoutFixtures.longRecheckLine)
                    })
                }
                Self.legacyScrollers(in: content)
                return (content, states)
            },
            // The longest explanation one finding writes: the AutoPkg cache row with folders
            // withheld, held paths and entries that did not read, and its re-check's answer.
            Case(name: "Resolutions, AutoPkg cache at its longest", minimum: NSSize(
                width: ResolutionWindowMetrics.minimumContentWidth, height: 420
            )) {
                let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
                let content = window.contentView(showing: LayoutFixtures.longestCacheReport())
                let states = window.selectableRows.flatMap { key -> [State] in
                    [
                        (name: "\(key)", apply: { @MainActor in _ = window.land(on: key) }),
                        (name: "\(key) re-checked", apply: { @MainActor in
                            _ = window.land(on: key)
                            window.showRecheckOutcome(LayoutFixtures.cacheRecheckLine)
                        }),
                    ]
                }
                Self.legacyScrollers(in: content)
                return (content, states)
            },
            Case(name: "About", minimum: NSSize(width: AboutWindow.contentWidth, height: 360)) {
                // A hosting view: this checks the window's height and ambiguity, and
                // `testTheAboutCommandStaysOnOneLineInsideItsMargins` the text.
                let content = AboutWindow.contentView(
                    identity: Self.aboutIdentity, icon: Self.aboutIcon, now: Date(),
                    updates: LayoutFixtures.longestUpdaterNote
                )
                return (content, [])
            },
            Case(name: "Side Quests", minimum: SideQuestsWindow.minimumContentSize) {
                let wheel = LayoutFixtures.sideQuestsModel()
                // Landed on each thing in turn, through the spin the button makes. The hosting
                // view publishes no size (`SideQuestsWindow.hostingView(for:)` says why), so this
                // case checks ambiguity; the sizes are `testTheSideQuestsWindowFitsItsMinimum…`.
                let states = wheel.model.slots.indices.map { index in
                    (name: "landed on \(index)", apply: { @MainActor in
                        wheel.land(on: index)
                        Self.settle()
                    })
                }
                return (SideQuestsWindow.hostingView(for: wheel.model), states)
            },
            Case(name: "Settings → Dependencies", minimum: SettingsWindow.minimumContentSize) {
                let defaults = LayoutPreferences()
                defaults.values[NodeMirrorModel.preferenceKey] = LayoutFixtures.longMirror
                let model = LayoutFixtures.dependenciesModel(defaults: defaults)
                // The mirror line in each state it is drawn in: redacted text, the field, and
                // the field under the status naming the index being fetched, which wraps.
                let states: [State] = [
                    (name: "mirror editing", apply: { @MainActor in model.mirror.toggleEditing() }),
                    (name: "mirror being checked", apply: { @MainActor in
                        model.mirror.draft = LayoutFixtures.longMirror + "x"
                        model.mirror.commit()
                    }),
                ]
                return (SettingsWindow.hostingView(for: model), states)
            },
            // Essentials on and fixing the mirror: the editor closed, its line saying why.
            Case(name: "Settings → Dependencies, mirror fixed by Essentials",
                 minimum: SettingsWindow.minimumContentSize) {
                let defaults = LayoutPreferences()
                defaults.values[NodeMirrorModel.preferenceKey] = LayoutFixtures.longMirror
                let keys = LayoutFixtures.essentialsKeys
                let model = LayoutFixtures.dependenciesModel(
                    defaults: defaults, load: { .loaded(LayoutFixtures.manifest(essentialsKeys: keys)) }
                )
                return (SettingsWindow.hostingView(for: model), [])
            },
            // With git resolving to the `/usr/bin` shim, which adds the git row's advice line and
            // its (i), wrapping under the row.
            Case(name: "Settings → Dependencies, git through the shim",
                 minimum: SettingsWindow.minimumContentSize) {
                let model = LayoutFixtures.dependenciesModel(
                    load: { .loaded(LayoutFixtures.manifest(resolvedPaths: ["git": "/usr/bin/git"])) }
                )
                return (SettingsWindow.hostingView(for: model), [])
            },
            // At the size its tab view gives it, collapsed as it opens, then each state that
            // adds content: Advanced open, and the Git light on with a long list of long paths.
            Case(
                name: "Settings → Setup",
                minimum: SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize)
            ) {
                let model = LayoutFixtures.setupModel()
                let states: [State] = [
                    (name: "advanced open", apply: { @MainActor in model.advancedExpanded = true }),
                    (name: "git light on", apply: { @MainActor in model.setGitEnabled(true) }),
                ]
                return (SettingsWindow.hostingView(for: model), states)
            },
            // The essentials switch enabled and on, at the end of Advanced, then off with a
            // profile forcing two of its keys, whose line names them.
            Case(
                name: "Settings → Setup, essentials defined",
                minimum: SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize)
            ) {
                let defaults = LayoutPreferences()
                let keys = LayoutFixtures.essentialsKeys
                let model = LayoutFixtures.setupModel(defaults: defaults, essentialsKeys: { keys })
                model.advancedExpanded = true
                let states: [State] = [
                    (name: "off, refused for a profile", apply: { @MainActor in
                        model.essentials.set(false)
                        defaults.forced = ["AutopkgCacheDir", "GitFetchFirst"]
                        model.reload()
                    }),
                ]
                return (SettingsWindow.hostingView(for: model), states)
            },
            // Every setting at the size its tab view gives it, with Essentials fixing some keys and
            // AutoPkgr installed: as it opens, with Advanced open, then with a profile managing
            // keys and every field's findings and outcome lines drawn, the most text a row has.
            Case(
                name: "Settings → All Settings",
                minimum: SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize)
            ) {
                let defaults = LayoutPreferences()
                let model = LayoutFixtures.allSettingsModel(defaults: defaults)
                let states: [State] = [
                    (name: "advanced open", apply: { @MainActor in model.advancedExpanded = true }),
                    (name: "managed, with findings and outcomes", apply: { @MainActor in
                        LayoutFixtures.crowd(model, defaults: defaults)
                    }),
                    // A query entered: the count line, then the matches under their headings.
                    (name: "searching", apply: { @MainActor in model.query = "cooldwon mirorr" }),
                    (name: "searching, misspelled", apply: { @MainActor in model.query = "mirorr" }),
                    (name: "searching, no match", apply: { @MainActor in model.query = "zqxjv" }),
                ]
                return (SettingsWindow.hostingView(for: model), states)
            },
            // The managed packages at the size its tab view gives it, then with every package
            // unchecked and a profile refusing a write, which adds the notice under the table.
            Case(
                name: "Settings → Managed Packages",
                minimum: SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize)
            ) {
                let defaults = LayoutPreferences()
                let directory = FileManager.default.temporaryDirectory
                    .appendingPathComponent("layout-managed-\(UUID().uuidString)")
                try? FileManager.default.createDirectory(
                    at: directory, withIntermediateDirectories: true
                )
                let report = directory.appendingPathComponent("team-managed.json")
                try? Data(ManagedPackagesModelTests.report.utf8).write(to: report)
                let model = ManagedPackagesModel(environment: .init(
                    defaults: defaults, reportURL: report,
                    configURL: directory.appendingPathComponent("config.json")
                ))
                let states: [State] = [
                    (name: "unchecked, refused for a profile", apply: { @MainActor in
                        model.setChecking(false, for: "munki:GoogleChrome")
                        defaults.forced = ["ManagedPackagesMine"]
                        model.setMine(true, for: "munki:GoogleChrome")
                    }),
                ]
                return (SettingsWindow.hostingView(for: model), states)
            },
        ]
    }

    /// The All Settings body as wide as its tab at the window's minimum and no wider, in each
    /// state, and taller when narrowed, so a long key line or value wraps rather than widening
    /// the window. Measured as the Setup body is, because SwiftUI draws no `NSTextField`.
    func testTheAllSettingsTabWrapsInsteadOfWidening() {
        let defaults = LayoutPreferences()
        let model = LayoutFixtures.allSettingsModel(defaults: defaults)
        let controller = NSHostingController(
            rootView: AllSettingsView(model: model).content.fixedSize(horizontal: false, vertical: true)
        )
        let minimum = SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize).width
            - 40
        func check(_ state: String) {
            let used = controller.sizeThatFits(in: CGSize(width: minimum, height: .infinity))
            XCTAssertLessThanOrEqual(used.width, minimum + 0.5, "\(state): \(used.width)pt wide")
            let wide = controller.sizeThatFits(in: CGSize(width: 1_400, height: CGFloat.infinity))
            XCTAssertGreaterThan(
                used.height, wide.height + 20, "\(state): \(used.height)pt narrow, \(wide.height)pt wide"
            )
        }
        check("as it opens")
        model.advancedExpanded = true
        Self.settle()
        check("advanced open")
        LayoutFixtures.crowd(model, defaults: defaults)
        Self.settle()
        check("crowded")
        // A query entered: `content` is evaluated when the controller is built, so the search
        // gets a controller of its own, built once the query is in.
        for query in ["retry", "cooldwon mirorr", "zqxjv"] {
            model.query = query
            let searching = NSHostingController(
                rootView: AllSettingsView(model: model).content
                    .fixedSize(horizontal: false, vertical: true)
            )
            let used = searching.sizeThatFits(in: CGSize(width: minimum, height: .infinity))
            XCTAssertLessThanOrEqual(used.width, minimum + 0.5, "searching \(query): \(used.width)pt")
        }
        model.query = ""
        Self.settle()
        // One row with a long value and every line under it: it wraps, never one line.
        let teams = SettingsCatalog.entry("AutopkgInHouseTeamIDs")!
        let row = NSHostingController(
            rootView: AllSettingsView(model: model).row(teams)
                .fixedSize(horizontal: false, vertical: true)
        )
        let narrowRow = row.sizeThatFits(in: CGSize(width: minimum, height: CGFloat.infinity))
        let wideRow = row.sizeThatFits(in: CGSize(width: 1_400, height: CGFloat.infinity))
        XCTAssertLessThanOrEqual(narrowRow.width, minimum + 0.5, "a row: \(narrowRow.width)pt")
        XCTAssertGreaterThan(
            narrowRow.height, wideRow.height + 5,
            "a long row: \(narrowRow.height)pt narrow, \(wideRow.height)pt wide"
        )
    }

    /// The Resolutions content from `report`, with each selectable row as a state.
    private static func resolutionStates(
        _ window: ResolutionWindow, _ report: ResolutionReport
    ) -> (content: NSView, states: [State]) {
        let content = window.contentView(showing: report)
        let states = window.selectableRows.map { key in
            (name: "\(key)", apply: { @MainActor in _ = window.land(on: key) })
        }
        legacyScrollers(in: content)
        return (content, states)
    }

    /// The title bar's two accessories, which SwiftUI draws, measured as the sidebar is. The
    /// leading controls are one width in every state, so the title bar never reflows when Option
    /// goes down or *Hide* changes its title, and they fit beside the traffic lights at the
    /// window's minimum width. The trailing pill is nothing at all until an update is staged.
    func testTheTitleBarControlsKeepOneWidthAndTheUpdateSlotIsEmptyUntilStaged() {
        let display = ResolutionDisplay(preferences: LayoutPreferences())
        let leading = NSHostingController(rootView: ResolutionLeadingControls(display: display))
        func measured() -> CGSize {
            leading.sizeThatFits(in: CGSize(width: CGFloat.infinity, height: CGFloat.infinity))
        }
        let first = measured()
        var widths: [String: CGFloat] = [:]
        // Every combination of the three hide states, Option and Expert: one width for all.
        let hides: [(quiet: Bool, optional: Bool)] = [(false, false), (true, false), (true, true)]
        for hide in hides {
            for held in [false, true] {
                for expert in [false, true] {
                    display.hidesQuiet = hide.quiet
                    display.hidesOptional = hide.optional
                    display.optionHeld = held
                    display.expert = expert
                    Self.settle()
                    let state = "hide \(hide), option \(held), expert \(expert)"
                    widths[state] = measured().width
                }
            }
        }
        for (state, width) in widths {
            XCTAssertEqual(width, first.width, accuracy: 0.5, "\(state): \(width)pt")
        }
        // A third of the minimum width is far more than two small controls need; past it they
        // would crowd the window's title.
        XCTAssertLessThanOrEqual(first.width, ResolutionWindowMetrics.minimumContentWidth / 3)
        XCTAssertLessThanOrEqual(first.height, 28, "taller than a title bar: \(first.height)pt")

        let offer = StagedUpdate()
        let pill = NSHostingController(rootView: RestartToUpdatePill(offer: offer, action: {}))
        let unbounded = CGSize(width: CGFloat.infinity, height: CGFloat.infinity)
        XCTAssertEqual(pill.sizeThatFits(in: unbounded).width, 0, accuracy: 0.5, "not staged")
        offer.isStaged = true
        Self.settle()
        let staged = pill.sizeThatFits(in: unbounded)
        XCTAssertGreaterThan(staged.width, 40, "the pill is drawn once staged")
        XCTAssertLessThanOrEqual(staged.height, 28, "taller than a title bar: \(staged.height)pt")
        // One line: narrowed, it must not wrap to a second and grow taller.
        let squeezed = pill.sizeThatFits(in: CGSize(width: 40, height: CGFloat.infinity))
        XCTAssertEqual(squeezed.height, staged.height, accuracy: 0.5, "the pill wrapped")
        // Every state of the slot, the spinner and the longest result included, fits the title
        // bar on one line and is no wider than half the window's minimum.
        let longest = UpdateCheckResult(note: "failed: " + String(repeating: "x", count: 200))
        let states: [UpdateSlotState] = [
            .restart, .handover, .checkButton, .checking, .result(longest),
            .result(UpdateCheckResult(note: "current: nothing newer")),
        ]
        for state in states {
            let size = NSHostingController(rootView: UpdateSlotContent(state: state))
                .sizeThatFits(in: unbounded)
            XCTAssertGreaterThan(size.width, 40, "\(state) is drawn")
            XCTAssertLessThanOrEqual(size.height, 28, "\(state): \(size.height)pt")
            XCTAssertLessThanOrEqual(
                size.width, ResolutionWindowMetrics.minimumContentWidth / 2, "\(state): \(size.width)pt"
            )
        }
    }

    /// The Setup tab's body in every state it is drawn in: as wide as its tab at the window's
    /// minimum and no wider, and taller when narrowed, so a long path wraps rather than widening
    /// the window. Measured as the Dependencies body is, because SwiftUI draws no `NSTextField`.
    func testTheSetupTabWrapsInsteadOfWidening() {
        let model = LayoutFixtures.setupModel()
        let controller = NSHostingController(
            rootView: SetupView(model: model).content.fixedSize(horizontal: false, vertical: true)
        )
        // Less the 20pt each side `body` pads the scrolled content by.
        let minimum = SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize).width
            - 40
        func check(_ state: String) {
            let used = controller.sizeThatFits(in: CGSize(width: minimum, height: .infinity))
            XCTAssertLessThanOrEqual(used.width, minimum + 0.5, "\(state): \(used.width)pt wide")
            let wide = controller.sizeThatFits(in: CGSize(width: 1_400, height: CGFloat.infinity))
            XCTAssertGreaterThan(
                used.height, wide.height + 20, "\(state): \(used.height)pt narrow, \(wide.height)pt wide"
            )
        }
        check("collapsed")
        // One location row: its whole path, wrapping, never one line however long. The row's
        // flexible frame reports the width offered even when its text overflows, so the height
        // is what shows a path held to one line.
        let row = NSHostingController(
            rootView: SetupView(model: model).rootRow(index: 0, entry: LayoutFixtures.longPath)
                .fixedSize(horizontal: false, vertical: true)
        )
        let narrowRow = row.sizeThatFits(in: CGSize(width: minimum, height: CGFloat.infinity))
        let wideRow = row.sizeThatFits(in: CGSize(width: 1_400, height: CGFloat.infinity))
        XCTAssertLessThanOrEqual(narrowRow.width, minimum + 0.5, "a row: \(narrowRow.width)pt")
        XCTAssertGreaterThan(
            narrowRow.height, wideRow.height + 5,
            "a long path: \(narrowRow.height)pt narrow, \(wideRow.height)pt wide"
        )
        model.advancedExpanded = true
        Self.settle()
        check("advanced open")
        model.setGitEnabled(true)
        Self.settle()
        check("git light on")
    }

    private static let aboutIdentity = BuildIdentity(info: [
        "CFBundleShortVersionString": "0.1.0 (1029a997-mod)",
        "CFBundleVersion": "20261209.0633",
        BuildIdentity.fingerprintKey: "4f936bde6048",
        BuildIdentity.buildTimeKey: "2026-12-09T06:33:05Z",
    ])
    private static let aboutIcon = NSImage(size: NSSize(width: 96, height: 96))

    /// The About window's one layout promise, measured through SwiftUI because it draws no
    /// `NSTextField`: the check command, offered the width inside the margins, keeps the height
    /// it has on one line. Wrapped, it reads as two paths. The window is sized from the hosting
    /// view's `fittingSize`, so that has to be `contentWidth` too, never a value's one-line width.
    func testTheAboutCommandStaysOnOneLineInsideItsMargins() {
        let view = AboutView(identity: Self.aboutIdentity, icon: Self.aboutIcon, now: Date())
        let inside = AboutWindow.contentWidth - 2 * AboutView.sideMargin
        let command = NSHostingController(rootView: view.command)
        let offered = command.sizeThatFits(in: CGSize(width: inside, height: .infinity))
        let unlimited = command.sizeThatFits(in: CGSize(width: CGFloat.infinity, height: .infinity))
        XCTAssertEqual(offered.height, unlimited.height, accuracy: 0.5, "the command wrapped")
        XCTAssertLessThanOrEqual(unlimited.width, inside + 0.5, "the command overruns the margin")
        let window = AboutWindow.contentView(
            identity: Self.aboutIdentity, icon: Self.aboutIcon, now: Date()
        ).fittingSize
        XCTAssertEqual(window.width, AboutWindow.contentWidth, accuracy: 0.5)
        XCTAssertGreaterThan(window.height, 96, "the window would open with no height")
    }

    /// Scrollers as a Mac with a mouse attached draws them, taking 15pt from what they scroll,
    /// whatever this host is set to: a long "About this check" brings the detail pane's scroller
    /// up, and the width that takes is what the (i) beside it was free to keep. A scroll view
    /// containing SwiftUI is left alone, because the sidebar pins overlay scrollers on purpose.
    private static func legacyScrollers(in view: NSView) {
        for scroll in descendants(of: view).compactMap({ $0 as? NSScrollView })
        where !(scroll.documentView is NSHostingView<SidebarView>) {
            scroll.scrollerStyle = .legacy
        }
    }

    /// The Resolutions pane's detail asks for its text's height: *More* opening grows it past its
    /// share of the window, closing gives the room back, and a fade is drawn over its bottom edge
    /// only while text continues below what is visible.
    func testTheDetailGrowsWithMoreAndFadesOnlyWhileTextIsBelow() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        window.display.hidesOptional = false
        let content = window.contentView(showing: LayoutFixtures.longestCacheReport())
        Self.legacyScrollers(in: content)
        content.translatesAutoresizingMaskIntoConstraints = false
        let width = ResolutionWindowMetrics.minimumContentWidth
        let container = NSView(frame: NSRect(x: 0, y: 0, width: width, height: 900))
        container.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            content.topAnchor.constraint(equalTo: container.topAnchor),
            content.bottomAnchor.constraint(equalTo: container.bottomAnchor),
        ])
        let heading = try XCTUnwrap(window.selectableRows.first {
            if case .finding = $0 { true } else { false }
        })
        XCTAssertTrue(window.land(on: heading))
        container.layoutSubtreeIfNeeded()
        let closed = window.paneDetailHeight
        XCTAssertFalse(window.paneDetailShowsOverflowCue, "a summary that fits draws no fade")

        window.toggleMore()
        container.layoutSubtreeIfNeeded()
        let open = window.paneDetailHeight
        XCTAssertGreaterThan(open, closed + 40, "More open grows the detail past its share")
        XCTAssertFalse(window.paneDetailShowsOverflowCue, "the whole account in view, no fade")

        container.setFrameSize(NSSize(width: width, height: 420))
        container.layoutSubtreeIfNeeded()
        XCTAssertLessThan(window.paneDetailHeight, open, "squeezed, the detail gives way")
        XCTAssertTrue(window.paneDetailShowsOverflowCue, "text below the visible part is faded")

        container.setFrameSize(NSSize(width: width, height: 900))
        window.toggleMore()
        container.layoutSubtreeIfNeeded()
        XCTAssertEqual(window.paneDetailHeight, closed, accuracy: 0.5, "Less gives the room back")
        XCTAssertFalse(window.paneDetailShowsOverflowCue)
        content.removeFromSuperview()
    }

    /// *More* opens downward: what it opened is directly under the disclosure, and the command
    /// is under that. It opened into the summary's text view, which sits above the disclosure,
    /// so the text appeared above the label that was clicked.
    func testMoreOpensItsTextBelowTheDisclosure() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        window.display.hidesOptional = false
        let content = window.contentView(showing: LayoutFixtures.longestCacheReport())
        Self.legacyScrollers(in: content)
        content.setFrameSize(NSSize(width: ResolutionWindowMetrics.minimumContentWidth, height: 900))
        let heading = try XCTUnwrap(window.selectableRows.first {
            if case .finding = $0 { true } else { false }
        })
        XCTAssertTrue(window.land(on: heading))
        window.toggleMore()
        content.layoutSubtreeIfNeeded()
        let frames = try XCTUnwrap(window.paneMoreFrames)
        // Distance down the pane from `upper`'s bottom edge to `lower`'s top edge.
        func gap(_ upper: NSRect, _ lower: NSRect) -> CGFloat {
            frames.flipped ? lower.minY - upper.maxY : upper.minY - lower.maxY
        }
        XCTAssertGreaterThan(frames.disclosure.height, 0, "the disclosure is drawn")
        XCTAssertGreaterThan(frames.opened.height, 20, "what More opened is drawn")
        XCTAssertGreaterThanOrEqual(gap(frames.disclosure, frames.opened), 0, "below the label")
        XCTAssertLessThanOrEqual(gap(frames.disclosure, frames.opened), 4, "directly below it")
        XCTAssertGreaterThanOrEqual(gap(frames.opened, frames.command), 0, "the command under it")

        window.toggleMore()
        content.layoutSubtreeIfNeeded()
        XCTAssertEqual(try XCTUnwrap(window.paneMoreFrames).opened.height, 0, "Less closes it")
    }

    func testEveryWindowFitsItsMinimumSize() {
        for layout in cases {
            let built = layout.build()
            let failures = Self.problems(
                in: built.content, at: layout.minimum, states: built.states
            )
            XCTAssertTrue(failures.isEmpty, "\(layout.name):\n" + failures.joined(separator: "\n"))
        }
    }

    /// SwiftUI draws no `NSTextField`, so the label checks above see nothing in a hosting view.
    /// The wrapping is asserted here instead: the unscrolled body, narrowed, has to grow taller.
    func testTheDependenciesTabWrapsInsteadOfWidening() {
        for resolvedPaths in [[:], ["git": "/usr/bin/git"]] {
            assertTheDependenciesTabWraps(LayoutFixtures.dependenciesModel(
                load: { .loaded(LayoutFixtures.manifest(resolvedPaths: resolvedPaths)) }
            ), "git at \(resolvedPaths["git"] ?? "a long path")")
        }
    }

    private func assertTheDependenciesTabWraps(_ model: DependenciesModel, _ label: String) {
        // SwiftUI's own measurement for a proposed width. A hosting view's `fittingSize` is no
        // use here: its minimum is every paragraph at its narrowest, a word to a line.
        let controller = NSHostingController(
            rootView: DependenciesView(model: model).content.fixedSize(horizontal: false, vertical: true)
        )
        func height(at width: CGFloat) -> CGFloat {
            controller.sizeThatFits(in: CGSize(width: width, height: .infinity)).height
        }
        // Less the 20pt each side `body` pads the scrolled content by.
        let minimum = SettingsWindow.minimumContentSize.width - 40
        let used = controller.sizeThatFits(in: CGSize(width: minimum, height: .infinity)).width
        XCTAssertLessThanOrEqual(
            used, minimum + 0.5, "\(label): the body is \(used)pt wide at \(minimum)pt"
        )
        let narrow = height(at: minimum)
        let wide = height(at: 1_400)
        XCTAssertGreaterThan(
            narrow, wide + 20, "\(label): \(narrow)pt at the minimum, \(wide)pt wide"
        )
    }

    /// The Resolutions window with `light`'s switch off, every row selected in turn.
    private func switchOffCase(_ light: String) -> Case {
        Case(name: "Resolutions, \(light) switch off", minimum: NSSize(
            width: ResolutionWindowMetrics.minimumContentWidth, height: 420
        )) {
            let preferences = LayoutPreferences()
            preferences.values[AppConfig.hiddenLightsPreferenceKey] = [light]
            let window = ResolutionWindow(config: { AppConfig() }, preferences: preferences)
            window.display.hidesOptional = false
            let built = Self.resolutionStates(window, LayoutFixtures.resolutionReport())
            let hidden = window.sidebar.visibleSections.first { $0.light == light }
            XCTAssertEqual(hidden?.isHidden, true, "\(light)'s switch is not off")
            XCTAssertEqual(hidden?.rows.isEmpty, true)
            XCTAssertNotNil(window.sidebar.snoozed, "the fixture snoozes, so the group is drawn")
            XCTAssertTrue(window.headerText.contains("(showing "), window.headerText)
            return built
        }
    }

    /// The search field sits over the outline's column headers, as wide as the outline, at the
    /// window's minimum size: it filters the outline, so it is drawn with it.
    func testTheOutlineSearchFieldSitsAboveTheColumnHeaders() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: LayoutFixtures.resolutionReport())
        Self.legacyScrollers(in: content)
        content.translatesAutoresizingMaskIntoConstraints = false
        let size = NSSize(width: ResolutionWindowMetrics.minimumContentWidth, height: 420)
        let container = NSView(frame: NSRect(origin: .zero, size: size))
        container.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            content.topAnchor.constraint(equalTo: container.topAnchor),
            content.bottomAnchor.constraint(equalTo: container.bottomAnchor),
        ])
        container.layoutSubtreeIfNeeded()
        let views = Self.descendants(of: content)
        let search = try XCTUnwrap(views.compactMap { $0 as? NSSearchField }.first)
        let table = try XCTUnwrap(views.compactMap { $0 as? NSOutlineView }.first)
        let scroll = try XCTUnwrap(table.enclosingScrollView)
        let headers = try XCTUnwrap(table.headerView)
        let field = search.convert(search.bounds, to: content)
        let columns = headers.convert(headers.bounds, to: content)
        let outline = scroll.convert(scroll.bounds, to: content)
        // Above in either coordinate system: the field's far edge from the header's.
        let gap = content.isFlipped ? columns.minY - field.maxY : field.minY - columns.maxY
        XCTAssertGreaterThanOrEqual(gap, 0, "field \(field), column headers \(columns)")
        XCTAssertGreaterThan(field.height, 0)
        XCTAssertEqual(field.minX, outline.minX, accuracy: 0.5, "the field starts with the outline")
        XCTAssertEqual(field.maxX, outline.maxX, accuracy: 0.5, "and ends with it")
        content.removeFromSuperview()
    }

    /// The *Snoozed* group's lines and every section label, with its switch on and off, at the
    /// column's width: none may truncate, wrap or widen it (T47, T48).
    func testTheSnoozedGroupAndTheSwitchedLabelsFitTheColumn() throws {
        let model = SidebarModel { _, _ in }
        let report = LayoutFixtures.resolutionReport()
        model.show(
            resolutions: report.resolutions, verifications: report.verifications,
            checked: report.checked, palette: .accessible, showsEmoji: true,
            snoozes: report.snoozes
        )
        let view = SidebarView(model: model)
        let column = ResolutionWindowMetrics.sidebarWidth
        func ideal<V: View>(_ content: V) -> CGSize {
            NSHostingController(rootView: content.fixedSize())
                .sizeThatFits(in: CGSize(width: CGFloat.infinity, height: CGFloat.infinity))
        }
        let group = try XCTUnwrap(model.snoozed)
        // The widest verdict lines the group writes: a dated end on a long weekday and month,
        // and only evidence snoozes. Measured at their ideal width inside the 6pt insets.
        let september = ISO8601DateFormatter().date(from: "2026-09-30T23:59:00Z")!
        let dated = SnoozedGroup(entries: [SnoozedEntry(record: group.entries[0].record, until: september)]
            + Array(repeating: group.entries[0], count: 120))
        let evidence = SnoozedGroup(entries: Array(
            repeating: SnoozedEntry(record: group.entries[0].record, until: nil), count: 120
        ))
        for candidate in [group, dated, evidence] {
            let width = ideal(view.snoozedLabel(candidate, now: Date.distantPast)).width
            XCTAssertLessThanOrEqual(
                width + 12, ResolutionWindowMetrics.sidebarPillWidth + 0.5,
                "\(model.snoozedLine(candidate, now: .distantPast)) truncates at \(width)pt"
            )
        }
        for light in StatusStore.lightOrder {
            for hidden in [false, true] {
                model.hiddenLights = hidden ? [light] : []
                let section = try XCTUnwrap(model.visibleSections.first { $0.light == light })
                // The switch is an overlay, so the words and the switch beside them must fit
                // together, with the label's 4pt spacing, or the words run under the switch.
                let width = ideal(view.sectionLabel(section)).width + 4
                    + ideal(view.lightSwitch(section)).width
                XCTAssertLessThanOrEqual(
                    width, column - ResolutionWindowMetrics.sidebarScrollerGutter + 0.5,
                    "\(SidebarModel.sectionTitle(section)) and its switch need \(width)pt"
                )
            }
        }
        let whole = NSHostingController(rootView: view.content)
        let atColumn = whole.sizeThatFits(in: CGSize(width: column, height: .infinity))
        XCTAssertLessThanOrEqual(atColumn.width, column + 0.5)
    }

    /// The Resolutions sidebar is a hosting view too. Its column is a fixed width, so the check
    /// is that nothing in it asks for more - a title truncates rather than widening the column,
    /// and rather than wrapping, which would make the rows different heights.
    func testTheResolutionsSidebarTruncatesInsteadOfWidening() {
        let model = SidebarModel { _, _ in }
        let report = LayoutFixtures.resolutionReport()
        // Every pill blocking, so every label is bold, the emoji on, and CLI tools' line carrying
        // its "· N not compared" count: the widest it gets.
        model.show(
            resolutions: report.resolutions, verifications: report.verifications,
            checked: report.checked, notCompared: report.notCompared, palette: .accessible,
            showsEmoji: true
        )
        let controller = NSHostingController(rootView: SidebarView(model: model).content)
        func size(at width: CGFloat) -> CGSize {
            controller.sizeThatFits(in: CGSize(width: width, height: .infinity))
        }
        let column = ResolutionWindowMetrics.sidebarWidth
        let atColumn = size(at: column)
        XCTAssertLessThanOrEqual(atColumn.width, column + 0.5, "\(atColumn.width)pt at \(column)pt")
        // Narrower than any label: nothing may push back, and no row may wrap and grow taller.
        let narrow = size(at: 60)
        XCTAssertLessThanOrEqual(narrow.width, 60.5, "\(narrow.width)pt wide at 60pt")
        XCTAssertEqual(narrow.height, atColumn.height, accuracy: 0.5, "rows changed height")
        // The pill's fixed height would hide a wrapped line by clipping it, so each pill's two
        // lines are measured free of it: narrowed, none may take a second line.
        let view = SidebarView(model: model)
        // A fold line too, which this report (every category blocking) does not draw: the
        // widest one, Third-party's, holding every quiet category it has.
        let widest = SidebarSection(
            light: "thirdparty", label: "Third-party", rows: [],
            folded: model.sections.flatMap(\.rows).filter {
                $0.category.light == "thirdparty" && !$0.category.canBlockALight
            }
        )
        let foldLines = NSHostingController(
            rootView: view.foldLabel(widest).fixedSize(horizontal: false, vertical: true)
        )
        let foldOneLine = foldLines.sizeThatFits(in: CGSize(width: column, height: CGFloat.infinity))
        let foldSqueezed = foldLines.sizeThatFits(in: CGSize(width: 60, height: CGFloat.infinity))
        XCTAssertEqual(foldSqueezed.height, foldOneLine.height, accuracy: 0.5, "the fold wrapped")
        XCTAssertLessThanOrEqual(foldOneLine.width, column + 0.5, "the fold widened the column")
        // Untruncated, not only unwrapped: the words say why these categories are together, and
        // a tail cut off them says nothing. Measured at their ideal width, free of the column.
        XCTAssertFalse(widest.folded.isEmpty)
        let foldIdeal = NSHostingController(rootView: view.foldLabel(widest).fixedSize())
            .sizeThatFits(in: CGSize(width: CGFloat.infinity, height: CGFloat.infinity))
        XCTAssertLessThanOrEqual(
            foldIdeal.width, column + 0.5,
            "\(SidebarModel.foldLabel(count: widest.folded.count)) truncates: \(foldIdeal.width)pt"
        )
        for pill in model.sections.flatMap(\.rows) {
            let lines = NSHostingController(
                rootView: view.label(pill).fixedSize(horizontal: false, vertical: true)
            )
            let oneLine = lines.sizeThatFits(in: CGSize(width: column, height: CGFloat.infinity))
            let squeezed = lines.sizeThatFits(in: CGSize(width: 60, height: CGFloat.infinity))
            XCTAssertEqual(
                squeezed.height, oneLine.height, accuracy: 0.5, "\(pill.category.label) wrapped"
            )
            // Untruncated too: at its ideal width, the icon and both lines fit inside the
            // category's 6pt insets. "15 optional · 71 not compared" clipped at 152pt.
            let ideal = NSHostingController(rootView: view.label(pill).fixedSize())
                .sizeThatFits(in: CGSize(width: CGFloat.infinity, height: CGFloat.infinity))
            XCTAssertLessThanOrEqual(
                ideal.width + 12, ResolutionWindowMetrics.sidebarPillWidth + 0.5,
                "\(pill.category.label): \(model.summaryLine(for: pill)) truncates at \(ideal.width)pt"
            )
        }
        XCTAssertTrue(
            model.sections.flatMap(\.rows).contains {
                model.summaryLine(for: $0).contains("not compared")
            },
            "the fixture must carry the not-compared count, the line that clipped"
        )
    }

    /// The column with every light's fold drawn, closed and open: neither may widen the column,
    /// and opening them adds exactly their categories' rows, each the fixed height, so nothing in
    /// them wraps.
    func testTheResolutionsSidebarFoldNeitherWidensNorWraps() {
        let model = SidebarModel { _, _ in }
        let report = LayoutFixtures.resolutionReport(foldable: true)
        model.show(
            resolutions: report.resolutions, verifications: report.verifications,
            checked: report.checked, palette: .accessible, showsEmoji: true
        )
        let column = ResolutionWindowMetrics.sidebarWidth
        // A controller per measurement: one built before the toggle does not redraw until the
        // run loop turns, so it would measure the closed fold twice.
        func size(at width: CGFloat) -> CGSize {
            NSHostingController(rootView: SidebarView(model: model).content)
                .sizeThatFits(in: CGSize(width: width, height: .infinity))
        }
        XCTAssertTrue(StatusStore.lightOrder.allSatisfy { !model.foldIsOpen($0) })
        let closed = size(at: column)
        let closedNarrow = size(at: 60)
        for light in StatusStore.lightOrder {
            model.toggleFold(light)
        }
        let open = size(at: column)
        let openNarrow = size(at: 60)
        for (name, measured, width) in [
            ("closed", closed, column), ("open", open, column),
            ("closed narrow", closedNarrow, 60), ("open narrow", openNarrow, 60),
        ] {
            XCTAssertLessThanOrEqual(measured.width, width + 0.5, "\(name): \(measured.width)pt")
        }
        XCTAssertEqual(closedNarrow.height, closed.height, accuracy: 0.5, "closed fold wrapped")
        XCTAssertEqual(openNarrow.height, open.height, accuracy: 0.5, "open fold wrapped")
        // Each folded row is one fixed-height row plus the column's 4pt spacing.
        let rows = CGFloat(model.visibleSections.flatMap(\.folded).count)
        XCTAssertEqual(
            open.height - closed.height, rows * (ResolutionWindowMetrics.sidebarRowHeight + 4),
            accuracy: 0.5
        )
    }

    /// The Side Quests window, measured by SwiftUI as the Settings tabs are, landed on the thing
    /// with the longest name, path, prose and command: the whole view must fit the window's
    /// minimum size, and the detail panel, at the width the wheel leaves it there, must fit that
    /// width and grow taller than it is at 1,400pt rather than wider.
    func testTheSideQuestsWindowFitsItsMinimumAndItsPanelWraps() {
        let wheel = LayoutFixtures.sideQuestsModel()
        let minimum = SideQuestsWindow.minimumContentSize
        let window = NSHostingController(rootView: SideQuestsView(model: wheel.model))
        // Before the first spin, then landed on each thing, the order the app runs in.
        for state in [-1] + Array(wheel.model.slots.indices) {
            if state >= 0 { wheel.land(on: state) }
            Self.settle()
            let needed = window.sizeThatFits(in: CGSize(width: minimum.width, height: 0))
            XCTAssertLessThanOrEqual(
                needed.width, minimum.width + 0.5, "state \(state): \(needed.width)pt wide"
            )
            XCTAssertLessThanOrEqual(
                needed.height, minimum.height + 0.5, "state \(state): \(needed.height)pt tall"
            )
        }
        wheel.land(on: 0)
        XCTAssertEqual(wheel.model.landedThing?.entries.count, 2, "the fixture's first thing")
        let panel = NSHostingController(
            rootView: SideQuestsView.Detail(model: wheel.model)
                .fixedSize(horizontal: false, vertical: true)
        )
        // Less the 16pt each side the view pads by, the wheel, and the gap beside it.
        let width = minimum.width - 32 - SideQuestsView.wheelWidth - 16
        let narrow = panel.sizeThatFits(in: CGSize(width: width, height: CGFloat.infinity))
        let wide = panel.sizeThatFits(in: CGSize(width: 1_400, height: CGFloat.infinity))
        XCTAssertLessThanOrEqual(narrow.width, width + 0.5, "the panel is \(narrow.width)pt wide")
        XCTAssertGreaterThan(
            narrow.height, wide.height + 20, "\(narrow.height)pt narrow, \(wide.height)pt wide"
        )
    }

    /// SwiftUI applies a published change on the next pass of the run loop, not when it is made,
    /// so a measurement taken straight after one sees the view as it was.
    /// The SwiftUI category column inside the Resolutions content.
    static func sidebarColumn(in root: NSView) -> NSView? {
        if root is NSHostingView<SidebarView> { return root }
        // Depth first: the first descendant that is the column.
        return root.subviews.lazy.compactMap { sidebarColumn(in: $0) }.first
    }

    static func settle() {
        RunLoop.current.run(until: Date().addingTimeInterval(0.05))
    }

    private func repositoriesModel(_ name: String) -> RepositoriesModel {
        let url = directory.appendingPathComponent(name)
        try? Data(LayoutFixtures.gitRepos.utf8).write(to: url)
        return RepositoriesModel(environment: RepositoriesModel.Environment(
            defaults: LayoutPreferences(), home: "/Users/me", reportURL: url,
            configURL: directory.appendingPathComponent("no-config.json"), findings: { nil },
            locateDaemon: { nil }, startRecheck: { _, _, _, _ in }, log: { _ in },
            copyToPasteboard: { _ in }
        ))
    }

    /// Settings → Repositories at the window's minimum size, with nothing selected and then with
    /// a repo selected after that first measurement, the order the app runs in. The hosting view
    /// publishes no size (`SettingsWindow.hostingView(for:)` says why), so the generic check
    /// above would pass it vacuously; SwiftUI is asked instead. The table has no floor of its
    /// own, so its minimum is the window's minimum height less everything else.
    func testTheRepositoriesTabFitsItsMinimumSize() {
        let model = repositoriesModel("git-repos.json")
        model.show(.list)
        let controller = NSHostingController(rootView: RepositoriesView(model: model))
        // What the tab gets inside the window at its minimum, not the window's whole content.
        let minimum = SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize)
        func check(_ state: String) {
            let needed = controller.sizeThatFits(in: CGSize(width: minimum.width, height: 0))
            XCTAssertLessThanOrEqual(
                needed.width, minimum.width + 0.5, "\(state): \(needed.width)pt wide"
            )
            XCTAssertLessThanOrEqual(
                needed.height + RepositoriesView.tableFloor, minimum.height + 0.5,
                "\(state): the tab needs \(needed.height)pt with the table at its least, "
                    + "which leaves the table \(minimum.height - needed.height)pt"
            )
        }
        check("nothing selected")
        model.show(.repo(LayoutFixtures.longPath + "/repo-1"))
        Self.settle()
        check("one selected")
    }

    /// The Repositories detail, measured as the Dependencies body is, in the order the app runs:
    /// measured with nothing selected, then given a repo. A command that kept the width it had
    /// before a repo was selected laid out a character to a line in the AppKit version; here
    /// the detail must fit the minimum width and grow taller when narrowed, not wider.
    func testTheRepositoriesDetailWrapsInsteadOfWidening() {
        let model = repositoriesModel("git-repos-detail.json")
        model.show(.list)
        let controller = NSHostingController(
            rootView: RepositoriesView.Detail(model: model)
                .fixedSize(horizontal: false, vertical: true)
        )
        // Less the 16pt each side `body` pads the tab by.
        let minimum = SettingsWindow.minimumContentSize.width - 32
        func size(at width: CGFloat) -> CGSize {
            controller.sizeThatFits(in: CGSize(width: width, height: .infinity))
        }
        let prompt = size(at: minimum)
        XCTAssertLessThanOrEqual(prompt.width, minimum + 0.5, "the prompt: \(prompt.width)pt")
        model.show(.repo(LayoutFixtures.longPath + "/repo-1"))
        XCTAssertNotNil(model.detail, "the fixture repo is selected")
        Self.settle()
        let narrow = size(at: minimum)
        let wide = size(at: 1_400)
        XCTAssertLessThanOrEqual(narrow.width, minimum + 0.5, "the detail: \(narrow.width)pt")
        XCTAssertGreaterThan(
            narrow.height, wide.height + 20, "\(narrow.height)pt narrow, \(wide.height)pt wide"
        )
    }

    /// One command row alone: the command takes what the title and *Copy* leave and wraps in it.
    func testARepositoryCommandFillsItsRowAndWraps() {
        let model = repositoriesModel("git-repos-command.json")
        model.show(.repo(LayoutFixtures.longPath + "/repo-1"))
        let command = model.detail?.removalCommand ?? ""
        let controller = NSHostingController(
            rootView: RepositoriesView(model: model)
                .commandRow(title: "Remove from disk", command: command, copying: .removal)
                .fixedSize(horizontal: false, vertical: true)
        )
        let minimum = SettingsWindow.minimumContentSize.width - 32
        let narrow = controller.sizeThatFits(in: CGSize(width: minimum, height: .infinity))
        let roomy: CGFloat = 1_400
        let wide = controller.sizeThatFits(in: CGSize(width: roomy, height: .infinity))
        XCTAssertLessThanOrEqual(narrow.width, minimum + 0.5, "the row is \(narrow.width)pt wide")
        XCTAssertEqual(wide.width, roomy, accuracy: 0.5, "the command fills a wide row")
        XCTAssertGreaterThan(
            narrow.height, wide.height + 10, "\(narrow.height)pt narrow, \(wide.height)pt wide"
        )
    }

    /// The *Unsafe* header control sits over the table inside the tab at its minimum size, draws
    /// the column's mix, and is the AppKit checkbox it claims to be: SwiftUI's `Toggle` cannot
    /// draw a mixed state without writing every row one at a time.
    func testTheUnsafeHeaderControlFitsTheTabAndDrawsTheMix() {
        let model = repositoriesModel("git-repos-unsafe.json")
        model.show(.list)
        let host = SettingsWindow.hostingView(for: model)
        let size = SettingsWindow.tabContentSize(for: SettingsWindow.minimumContentSize)
        host.frame = NSRect(origin: .zero, size: size)
        func control() -> NSButton? {
            host.layoutSubtreeIfNeeded()
            Self.settle()
            return Self.buttons(in: host).first {
                $0.title == RepositoriesView.unsafeForEveryRepoTitle
            }
        }
        guard let button = control() else { return XCTFail("no Unsafe header control") }
        XCTAssertEqual(button.state, .on, "every repo is unsafe by default")
        XCTAssertTrue(button.allowsMixedState)
        let frame = button.convert(button.bounds, to: host)
        XCTAssertTrue(host.bounds.contains(frame), "\(frame) outside \(host.bounds)")
        XCTAssertGreaterThanOrEqual(frame.width, button.fittingSize.width - 0.5, "title clipped")
        let paths = model.listings.map(\.row.path)
        XCTAssertGreaterThan(paths.count, 1, "the fixture needs two repos to draw a mix")
        model.setUnsafe(false, for: paths[0])
        XCTAssertEqual(control()?.state, .mixed)
        model.setAllUnsafe(false)
        XCTAssertEqual(control()?.state, .off)
    }

    private static func buttons(in view: NSView) -> [NSButton] {
        // This view if it is a button, then every button under it, depth first.
        let own: [NSButton] = (view as? NSButton).map { [$0] } ?? []
        return own + view.subviews.flatMap(buttons(in:))
    }

    /// SwiftUI's `Table` is an `NSTableView` on macOS, which is what the window hands the keyboard.
    func testTheRepositoriesTableIsATableTheWindowCanFocus() {
        let model = repositoriesModel("git-repos-focus.json")
        model.show(.list)
        let host = SettingsWindow.hostingView(for: model)
        host.frame = NSRect(origin: .zero, size: SettingsWindow.minimumContentSize)
        host.layoutSubtreeIfNeeded()
        XCTAssertNotNil(SettingsWindow.firstTable(in: host))
    }

    /// Everything wrong with `content` at `minimum`, one line each, so one failure names them all.
    /// With `states`, the frame checks run after each is applied, at each of `sizes` in turn.
    static func problems(
        in content: NSView, at minimum: NSSize, states: [State] = [],
        sizes: [CGFloat] = [0, 260, 0]
    ) -> [String] {
        var found: [String] = []
        content.translatesAutoresizingMaskIntoConstraints = false
        let held = [
            content.widthAnchor.constraint(equalToConstant: minimum.width),
            content.heightAnchor.constraint(equalToConstant: minimum.height),
        ]
        held.forEach { $0.priority = .windowSizeStayPut }
        NSLayoutConstraint.activate(held)
        let floor = content.fittingSize
        if floor.width > minimum.width + 0.5 {
            found.append("needs \(floor.width)pt of width, minimum is \(minimum.width)pt")
        }
        if floor.height > minimum.height + 0.5 {
            found.append("needs \(floor.height)pt of height, minimum is \(minimum.height)pt")
        }
        NSLayoutConstraint.deactivate(held)

        let container = NSView(frame: NSRect(origin: .zero, size: minimum))
        container.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            content.topAnchor.constraint(equalTo: container.topAnchor),
            content.bottomAnchor.constraint(equalTo: container.bottomAnchor),
        ])
        container.layoutSubtreeIfNeeded()
        found += frameProblems(in: content)
        // `sizes` are extra widths over the minimum: one view resized, never rebuilt, because a
        // width a label adopted at one size is exactly what it may keep at the next.
        for state in states {
            for extra in sizes {
                container.setFrameSize(NSSize(width: minimum.width + extra, height: minimum.height))
                state.apply()
                container.layoutSubtreeIfNeeded()
                // Prefixed, then deduplicated below, so a defect in every row is one line a row.
                found += frameProblems(in: content).map { "\(state.name) at +\(extra)pt: \($0)" }
            }
        }
        content.removeFromSuperview()
        var seen = Set<String>()
        // Order kept, repeats dropped: the same defect at two sizes says nothing new.
        return found.filter { seen.insert($0).inserted }
    }

    /// Whether `view` is one of a search field's own parts, however deep AppKit nests them.
    private static func insideSearchField(_ view: NSView) -> Bool {
        sequence(first: view, next: \.superview).dropFirst().contains { $0 is NSSearchField }
    }

    /// The checks that need frames, for `content` as it is laid out now.
    private static func frameProblems(in content: NSView) -> [String] {
        var found: [String] = []
        for view in descendants(of: content) where !view.isHiddenOrHasHiddenAncestor {
            if view.hasAmbiguousLayout {
                found.append("ambiguous: \(describe(view))")
            }
            if let table = view as? NSTableView, table.selectedRow >= 0 {
                found += selectedTitleProblems(in: table)
            }
            // A button stretched past its content took width meant for what is beside it. No
            // button here is meant to fill a span, and two views hugging at the same priority
            // are not reported as ambiguous: the solver picks one, and picked the (i), whose
            // icon then drew mid-pane while the detail beside it went to a word a line.
            // A search field's own buttons are its layout, not this window's: AppKit sizes the
            // magnifier and the clear button to the field, past their content.
            if let button = view as? NSButton, !Self.insideSearchField(button),
               button.intrinsicContentSize.width > 0,
               button.alignmentRect(forFrame: button.frame).width
                > button.intrinsicContentSize.width + 1 {
                found.append(
                    "stretched (\(button.frame.width)pt for \(button.intrinsicContentSize.width)pt "
                        + "of content): " + describe(view)
                )
            }
            // A scrolled text view must be as tall as its laid-out text, or its last lines are
            // cut off with nothing left to scroll to, and no wider than what scrolls it.
            if let text = view as? NSTextView, let clip = text.enclosingScrollView?.contentView,
               let manager = text.layoutManager, let container = text.textContainer,
               !text.string.isEmpty {
                manager.ensureLayout(for: container)
                let used = manager.usedRect(for: container).height
                    + text.textContainerInset.height * 2
                if text.frame.height + 1 < used {
                    found.append(
                        "clipped (\(used)pt of text in \(text.frame.height)pt): " + describe(text)
                    )
                }
                if text.frame.width > clip.bounds.width + 0.5 {
                    found.append(
                        "wider than its scroll view (\(text.frame.width)pt in "
                            + "\(clip.bounds.width)pt): " + describe(text)
                    )
                }
            }
            guard let label = view as? NSTextField, !label.isEditable,
                  let parent = label.superview
            else { continue }
            // The alignment rect, not the frame: a label's frame has a 2pt inset each side
            // for its focus ring, so the frame of a label filling its parent overhangs by 4pt.
            let drawn = label.alignmentRect(forFrame: label.frame)
            if drawn.maxX > parent.bounds.maxX + 0.5 || drawn.minX < parent.bounds.minX - 0.5 {
                found.append(
                    "outside its superview (\(drawn.minX)…\(drawn.maxX) in "
                        + "\(parent.bounds.minX)…\(parent.bounds.maxX), \(type(of: parent))): "
                        + describe(label)
                )
            }
            // Character wrapping too: a command crushed to one character a line breaks every word.
            if label.maximumNumberOfLines != 1,
               [.byWordWrapping, .byCharWrapping].contains(label.lineBreakMode),
               let font = label.font, !label.stringValue.isEmpty {
                // A word broken across lines is a column crushed, not text wrapping. A token
                // longer than any column, such as a long path, may break; 200pt is that line.
                let widest = label.stringValue.split(whereSeparator: \.isWhitespace).map {
                    (String($0) as NSString).size(withAttributes: [.font: font]).width
                }.max() ?? 0
                if drawn.width + 0.5 < min(widest, 200) {
                    found.append(
                        "breaks a word (\(widest)pt word in \(drawn.width)pt): " + describe(label)
                    )
                }
            }
            // Any break mode, not only word wrapping: a truncating mode is a one-line mode
            // whatever `maximumNumberOfLines` says, which is how the re-check outcome line,
            // built to wrap to four, was cut to one with room to spare and passed this check.
            // Measured with paragraph breaks flattened to spaces: a label of three paragraphs
            // measures three lines tall at infinite width, which made a finding heading's pane
            // text (title, a blank line, the check's account) read as stuck on one line.
            if label.maximumNumberOfLines != 1, label.frame.width > 0,
               let flat = label.cell?.copy() as? NSCell {
                flat.stringValue = label.stringValue
                    .components(separatedBy: .newlines).filter { !$0.isEmpty }.joined(separator: " ")
                let oneLine = flat.cellSize(forBounds: NSRect(
                    x: 0, y: 0, width: CGFloat.greatestFiniteMagnitude, height: 1_000
                ))
                if oneLine.width > label.frame.width + 4, label.frame.height < oneLine.height * 1.5 {
                    found.append(
                        "does not wrap (\(oneLine.width)pt of text in \(label.frame.width)pt, "
                            + "\(label.frame.height)pt tall): " + describe(label)
                    )
                }
            }
            // A label with no line limit promises its whole text, so a frame shorter than the
            // text wrapped at its own width cuts the last lines off with no ellipsis and, inside
            // a scroll view, nothing left to scroll to.
            if label.maximumNumberOfLines == 0, label.frame.width > 0, !label.stringValue.isEmpty,
               let cell = label.cell {
                let wrapped = cell.cellSize(forBounds: NSRect(
                    x: 0, y: 0, width: label.frame.width, height: CGFloat.greatestFiniteMagnitude
                ))
                if label.frame.height + 1 < wrapped.height {
                    found.append(
                        "clipped (\(wrapped.height)pt of text in \(label.frame.height)pt at "
                            + "\(label.frame.width)pt wide): " + describe(label)
                    )
                }
            }
        }
        return found
    }

    /// A selected row has to show what it is. An empty title, one with no width, one behind the
    /// floating column header, or one inked in the selection's own color all read the same way:
    /// a bar with nothing on it, while the pane below names the row. So the title is drawn, and
    /// the ink is counted - pixels that are opaque and far from the selection color - with the
    /// row emphasized, as in a key window, and not, as once focus moves to the sidebar.
    private static func selectedTitleProblems(in table: NSTableView) -> [String] {
        let row = table.selectedRow
        let label = "selected row \(row)"
        guard let rowView = table.rowView(atRow: row, makeIfNecessary: false),
              let cell = table.view(atColumn: 0, row: row, makeIfNecessary: false)
        else { return ["\(label) has no title cell"] }
        var found: [String] = []
        if let clip = table.enclosingScrollView?.contentView {
            let drawn = table.rect(ofRow: row)
            let top = clip.bounds.minY + clip.contentInsets.top
            if drawn.minY < top - 0.5 || drawn.maxY > clip.bounds.maxY + 0.5 {
                found.append("\(label) is not fully visible (\(drawn.minY)…\(drawn.maxY) in "
                    + "\(top)…\(clip.bounds.maxY)): " + describe(cell))
            }
        }
        let wasEmphasized = rowView.isEmphasized
        defer { rowView.isEmphasized = wasEmphasized }
        for emphasized in [true, false] {
            rowView.isEmphasized = emphasized
            rowView.layoutSubtreeIfNeeded()
            let selection: NSColor = emphasized
                ? .selectedContentBackgroundColor : .unemphasizedSelectedContentBackgroundColor
            let ink = inkPixels(in: cell, awayFrom: selection, appearance: table.effectiveAppearance)
            // A handful of glyphs at the body size is hundreds of pixels; 40 is a character.
            if ink < 40 {
                found.append("\(label) draws no title \(emphasized ? "emphasized" : "unemphasized") "
                    + "(\(ink) pixels of ink): " + describe(cell))
            }
        }
        return found
    }

    /// Opaque pixels `view` draws that differ from `background`, counted at 1x. Read from the
    /// bitmap's bytes because `colorAt` per pixel took half a minute over every state of the
    /// Resolutions window, and `background` is drawn into the same format first, so the two are
    /// compared after the same color conversion rather than across two color spaces.
    private static func inkPixels(
        in view: NSView, awayFrom background: NSColor, appearance: NSAppearance
    ) -> Int {
        func bitmap(_ width: Int, _ height: Int) -> NSBitmapImageRep? {
            NSBitmapImageRep(
                bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8,
                samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                bytesPerRow: width * 4, bitsPerPixel: 32
            )
        }
        let width = Int(view.bounds.width), height = Int(view.bounds.height)
        guard width >= 1, height >= 1, let drawn = bitmap(width, height),
              let swatch = bitmap(1, 1), let context = NSGraphicsContext(bitmapImageRep: swatch),
              let bytes = drawn.bitmapData, let swatchBytes = swatch.bitmapData
        else { return 0 }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        appearance.performAsCurrentDrawingAppearance {
            background.setFill()
            NSRect(x: 0, y: 0, width: 1, height: 1).fill()
        }
        NSGraphicsContext.restoreGraphicsState()
        view.cacheDisplay(in: view.bounds, to: drawn)
        var count = 0
        for offset in stride(from: 0, to: width * height * 4, by: 4) where bytes[offset + 3] > 127 {
            // Premultiplied: a channel over alpha is the color the pixel was drawn in.
            let alpha = Int(bytes[offset + 3])
            let distance = (0..<3).reduce(0) {
                $0 + abs(Int(bytes[offset + $1]) * 255 / alpha - Int(swatchBytes[$1]))
            }
            if distance > 76 { count += 1 }
        }
        return count
    }

    static func descendants(of view: NSView) -> [NSView] {
        // Depth first, the view itself included.
        [view] + view.subviews.flatMap { descendants(of: $0) }
    }

    private static func describe(_ view: NSView) -> String {
        // A button by its title, or by what VoiceOver calls it when it is only an icon.
        // An icon's title is AppKit's placeholder "Button", so its accessibility label comes first.
        let button = (view as? NSButton).map { $0.accessibilityLabel() ?? $0.title }
        let text = (view as? NSTextField)?.stringValue.prefix(60).description
            ?? (view as? NSTextView)?.string.prefix(60).description ?? button ?? ""
        return "\(type(of: view))" + (text.isEmpty ? "" : " \"\(text)\"")
    }
}

/// Fixtures sized to break a layout: long titles, long paths, and every sidebar category.
enum LayoutFixtures {
    /// A wheel and a way to land it on any slot, as the Spin button does with Reduce Motion on.
    @MainActor
    final class Wheel {
        /// A reference, so the model's roll reads whatever `land(on:)` set last.
        private final class Roll { var value = 0.0 }
        let model: SideQuestsModel
        private let roll = Roll()

        init(report: Data) {
            var environment = SideQuestsModel.Environment()
            environment.readReport = { report }
            environment.loadRanking = { nil }
            environment.reduceMotion = { true }
            environment.walkthroughDocument = { nil }
            environment.roll = { [roll] in roll.value }
            model = SideQuestsModel(environment: environment)
            model.reload()
        }

        /// Every slot weighs 1 with no ranking, so the middle of its share of the roll lands on it.
        func land(on index: Int) {
            roll.value = (Double(index) + 0.5) / Double(max(model.slots.count, 1))
            model.spinWheel()
        }
    }

    @MainActor
    static func sideQuestsModel() -> Wheel {
        let long = String(repeating: "A sentence long enough to wrap in the panel. ", count: 8)
        let first = SideQuestFixtures.finding("git-repos", command: "", items: [.init(
            name: "a-checkout-with-a-very-long-name behind its upstream by 14 commits", path: longPath,
            command: "sudo git -C \(longPath) pull --ff-only && echo \(longPath)"
        )])
            .replacingOccurrences(of: "About git-repos.", with: long)
        let second = SideQuestFixtures.finding("pre-commit", items: [.init(
            name: "hook pin", path: longPath, command: "pre-commit autoupdate --repo \(longPath)"
        )])
        let third = SideQuestFixtures.finding("unused-apps", items: [.init(
            name: "Old.app", path: "/Applications/Old.app", command: "open macappstore://showUpdatesPage"
        )])
        return Wheel(report: SideQuestFixtures.reportData([first, second, third]))
    }

    static let longPath = "/Users/me/Library/Application Support/Some Very Long Vendor Name/"
        + "toolchains/stable-2026-11-01/bin/a-tool-with-a-long-name"

    /// Shaped like the daemon's removal for a tool whose receipt lists hundreds of files, as
    /// `aws`'s does: one `sudo rm` per batch of paths, chained.
    static let longRemoveCommand = "sudo rm /usr/local/bin/go && sudo rm " + (1...300).map {
        "/usr/local/go/pkg/tool/darwin_arm64/component-\($0).a"
    }.joined(separator: " ") + " && sudo pkgutil --forget org.golang.go"

    /// A re-check answer as long as the daemon words one, in the tone of a row still open.
    static let longRecheckLine = RecheckLine(
        headline: "Re-checked 2 command-line tools behind upstream, with a recipe that installs "
            + "at 14:07 — still open",
        note: "cli-tools: installed versions re-read from each binary and compared with what "
            + "its recipe's download states; go and gofmt are still a patch release behind, "
            + "and the recipe that installs them is the one named in the command above",
        tone: .open
    )

    /// What `operator_cache.resolve` writes for a 27.7 GB cache with two folders withheld for the
    /// paths they hold and two entries that did not read: every optional sentence it has.
    static let longestCacheDetail = "/Users/someone/Library/AutoPkg/Cache contains 27.7 GB, "
        + "25.65 GB over the 2.0 GB threshold (AutopkgOperatorCacheThresholdGB). A large cache is "
        + "not a fault, so nothing fails for it. Each line clears one recipe's cache, the largest "
        + "first: its downloads, built packages, receipts and work folders, never the app. Clear "
        + "what you like, press Re-check This, and stop when the row clears. The cost is one full "
        + "download for that recipe on its next run, since there is then no local file to compare "
        + "the server's ETag and Last-Modified with. 2 entries did not read, so the total is at "
        + "least this: local.munki.Broken (PermissionError); com.github.autopkg.download.Locked "
        + "(PermissionError). Not offered while something still reads from it: ChatGPT Cache "
        + "(3.4 GB), holding /Users/someone/Library/AutoPkg/Cache/local.install.ChatGPT/downloads/"
        + "ChatGPT-1.2026.330.dmg; Zoom Cache (1.1 GB), holding /Users/someone/Library/AutoPkg/"
        + "Cache/com.github.autopkg.pkg.Zoom/Zoom-6.6.10.pkg. Install from its Updates ready row "
        + "first, and its line appears on the next re-check. Clearing everything is not offered "
        + "while the cache holds what another row or light reads: /Users/someone/Library/AutoPkg/"
        + "Cache/local.install.ChatGPT/downloads/ChatGPT-1.2026.330.dmg, /Users/someone/Library/"
        + "AutoPkg/Cache/com.github.autopkg.pkg.Zoom/Zoom-6.6.10.pkg."

    static let cacheCommandNote = "If `autopkg clear-cache` answers that no valid recipe was "
        + "found, no recipe autopkg can reach uses that folder any more: move it to the Trash in "
        + "Finder. Re-check This walks the cache again. To change when this appears: `defaults "
        + "write com.github.arubdesu.downtimer AutopkgOperatorCacheThresholdGB -float "
        + "<gigabytes>`, or 0 to turn it off."

    /// The cache row's re-check answer, worded as the daemon's summary words one.
    /// The longest note the updater writes in normal use, the hand-over's final answer with a
    /// long user name and date, for the About window's *Updates* row to wrap.
    static let longestUpdaterNote = "updater idle: this copy is owned by root, and the one-time "
        + "offer to hand it to christopher.applebaum was declined at 2026-12-17T13:46:24Z"

    static let cacheRecheckLine = RecheckLine(
        headline: "Re-checked at 9:26 — still listed as optional",
        note: "3 cleared, 21 left. AutoPkg's cache is now at least 27.7 GB, 25.65 GB over its "
            + "2.0 GB threshold, with 2 entries that did not read.",
        tone: .optional
    )

    static func longestCacheReport() -> ResolutionReport {
        let row = """
        {"category":"autopkg-cache","title":"2 lines clear AutoPkg's cache, 25.65 GB over its \
        2.0 GB threshold, by recipe","detail":"\(longestCacheDetail)","count":2,"command":"",
         "walkthrough":"clear-autopkg-cache","command_note":"\(cacheCommandNote)",
         "spends_credentials":false,"privileged":false,"tier":2,"light":"thirdparty",
         "blocks_light":false,
         "items":[{"name":"Firefox Cache: 900.0 MB (local.download.Firefox)",
                   "path":"/Users/someone/Library/AutoPkg/Cache/local.download.Firefox",
                   "command":"autopkg clear-cache local.download.Firefox"},
                  {"name":"Slack Cache: 600.0 MB (local.download.Slack)",
                   "path":"/Users/someone/Library/AutoPkg/Cache/local.download.Slack",
                   "command":"autopkg clear-cache local.download.Slack"}]}
        """
        let json = """
        {"schema":2,"generated_utc":"2026-12-16T00:00:00Z","resolutions":[\(row)],
         "verifications":[],"checked":[]}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    /// One repo two findings point at, one of them blocking, so the outline draws a repo
    /// heading; a waiting finding and confirmed groups under *Checked*; a category that could not
    /// be checked and one a setting switched off.
    static func groupedReport() -> ResolutionReport {
        let repo = "/Users/someone/Documents/GitHub/a-repository-with-a-long-name-for-wrapping"
        func row(_ category: String, _ title: String, blocks: Bool, actionable: Bool = true,
                 items: String) -> String {
            """
            {"category":"\(category)","title":"\(title)","detail":"\(String(
                repeating: "The check measured something worth a sentence. ", count: 5
            ))","count":1,"command":"","walkthrough":"","command_note":"A note.",
             "spends_credentials":false,"privileged":false,"tier":1,"light":"\(category ==
             "rosetta" ? "thirdparty" : "git")","blocks_light":\(blocks),"actionable":\(actionable),
             "items":[\(items)]}
            """
        }
        let item = """
            {"name":"a-repository-with-a-long-name-for-wrapping","path":"\(repo)",\
            "command":"git -C \(repo) pull --ff-only"}
            """
        let rows = [
            row("git-repos", "1 repo behind its upstream by commits not yet fetched",
                blocks: true, items: item),
            row("pre-commit", "12 hook pins behind upstream in one repository", blocks: false,
                items: item),
            row("rosetta", "1 app that needs Rosetta, with no arm64 build offered yet",
                blocks: false, actionable: false,
                items: #"{"name":"Old Intel App","path":"/Applications/Old.app","command":""}"#),
        ]
        let json = """
        {"schema":2,"generated_utc":"2026-12-17T00:00:00Z","resolutions":[\(rows
            .joined(separator: ","))],
         "verifications":[{"category":"git-repos","title":"53 repos on their default branch, \
        clean and level","count":2,"detail":"","items":[{"name":"one","path":"/r/one",\
        "command":""},{"name":"two","path":"/r/two","command":""}]}],
         "checked":["git-repos","pre-commit","rosetta","dependencies"],
         "checks_off":{"terraform":"GitToolchainRepos"}}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    /// With `mixed`, every other category fails no light and hands over a `sudo` command, so
    /// the title bar's *Hide* and Expert switch have pills and findings to take away. With
    /// `foldable`, the categories no row can block are optional, as the daemon writes them, so
    /// the sidebar folds them.
    static func resolutionReport(mixed: Bool = false, foldable: Bool = false) -> ResolutionReport {
        let entries = SidebarCategory.allCases.enumerated().map { index, category in
            let optional = (mixed && index % 2 == 1) || (foldable && !category.canBlockALight)
            // Duplicates as the daemon writes it: no command, so the pane says none fixes it,
            // and a walkthrough key, so the (i) beside the detail has something to open.
            let command = category == .duplicateRepos
                ? "" : optional ? "sudo rm \(longPath)"
                : "git -C \(longPath) pull --ff-only && echo done"
            return """
            {"category":"\(category.rawValue)","title":"\(category.label) needs attention on this \
            machine, and the title is long enough to wrap","detail":"\(String(
                repeating: "A detail long enough to need several lines in the pane. ", count: 6
            ))","count":3,"command":"\(command)","walkthrough":"duplicate-recipe-repo",
             "command_note":"Spends a credential.","spends_credentials":true,"privileged":false,
             "tier":2,"light":"git","blocks_light":\(!optional),
             "items":[{"name":"one","path":"\(longPath)","command":"echo \(longPath)"}]}
            """
        }
        // Shaped like the daemon's blocking CLI-tools row: no caution and no command, so its
        // header has nothing to the right and its title spans the row, and an item whose name
        // contains "->" and counts its tools, which its detail lists, as the daemon's
        // `grouped_cli_item` writes it. The item has a two-step removal, so the finding and the
        // item both draw the pane's *Or remove it:* line, at its longest.
        let spanning = """
        {"category":"cli-tools","title":"2 command-line tool(s) behind upstream, with a recipe \
        that installs","detail":"An install recipe exists.","count":2,"command":"",
         "walkthrough":"stale-cli-on-path","command_note":"","spends_credentials":false,
         "privileged":false,"tier":2,"light":"thirdparty","blocks_light":true,
         "items":[{"name":"go and gofmt go1.27.4 -> 1.27.5",
         "detail":"go go1.27.4 -> 1.27.5, gofmt go1.27.4 -> 1.27.5. Each upstream version is \
        stated by the package its recipe downloads.",
         "path":"/usr/local/go/bin/go","command":"autopkg run local.install.Go",
         "remove_command":"\(longRemoveCommand)",
         "remove_note":"Removes the toolchain and forgets its receipt; a copy installed some \
        other way is left alone."}]}
        """
        // A snoozed blocking finding, drawn in the Snoozed section with its end in the title, and
        // an open one with one item snoozed on its own, whose title gains the same suffix.
        let snoozed = """
        {"category":"dependencies","title":"git is below the version floor this light needs to \
        run","detail":"Snoozed.","count":1,"command":"","walkthrough":"","command_note":"",
         "spends_credentials":false,"privileged":false,"tier":1,"light":"apple",
         "blocks_light":true,"items":[],"snoozed":true,"snoozed_until_utc":"2026-11-21T00:00:00Z",
         "snooze_ids":["a1"]}
        """
        let partly = """
        {"category":"rosetta","title":"2 app(s) that need Rosetta","detail":"Two.",
         "count":2,"command":"","walkthrough":"","command_note":"","spends_credentials":false,
         "privileged":false,"tier":2,"light":"thirdparty","blocks_light":true,
         "items":[{"name":"alpha","path":"\(longPath)","command":""},
                  {"name":"beta-with-a-long-repository-name","path":"\(longPath)b","command":""}],
         "snoozed_items":[{"name":"beta-with-a-long-repository-name","path":"\(longPath)b",
                           "until_utc":"","id":"c3"}]}
        """
        let rows = entries + [spanning, snoozed, partly]
        // The dimmed heading for what was not compared, drawn whenever nothing is hidden: a
        // reason with a long remedy, a tool at a long path, and Apple's excluded copies.
        let notCompared = """
        [{"category":"cli-tools","light":"thirdparty","title":"77 CLI tools not compared",\
        "count":77,"detail":"\(String(
            repeating: "Eighteen of ninety-six were compared, and these were not. ", count: 4
        ))","compared":18,"out_of_scope":5,"groups":[\
        {"reason":"version_unreadable","label":"Version unreadable without running it",\
        "meaning":"The newest version is known and the installed one could not be read.",\
        "remedy":"Turn on the AutopkgCliExecuteVersionFlag setting. It runs --version only on a \
        binary signed with a Developer ID Team ID, so an ad hoc or unsigned copy stays unread.",\
        "excluded":false,"count":77,"items":[{"name":"coderabbit — newest 0.9.9",\
        "path":"\(longPath)","command":""}]},\
        {"reason":"apple","label":"Apple's own copies","meaning":"macOS ships these.",\
        "remedy":"","excluded":true,"count":1,"items":[{"name":"ggrep — a link to /usr/bin/grep",\
        "path":"/usr/local/bin/ggrep",\
        "command":""}]}]}]
        """
        // The snoozes behind both, so the column draws its *Snoozed* group (T47).
        let snoozes = """
        [{"id":"a1","light":"apple","category":"dependencies","title":"git is below the version \
        floor this light needs to run","item":"","period":"1d","until_utc":"2026-11-21T00:00:00Z",\
        "state":"active"},{"id":"c3","light":"thirdparty","category":"rosetta","title":"2 app(s) \
        that need Rosetta","item":"beta-with-a-long-repository-name\\t\(longPath)b",\
        "period":"evidence","until_utc":"","state":"active"}]
        """
        let json = """
        {"schema":2,"generated_utc":"2026-11-20T00:00:00Z","resolutions":[\((rows)
            .joined(separator: ","))],"verifications":[],"checked":[],\
        "not_compared":\(notCompared),"snoozes":\(snoozes)}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    @MainActor
    static func dependenciesModel(
        defaults: PreferenceStore = LayoutPreferences(),
        preflight: @escaping (@escaping @MainActor (Int32) -> Void) -> DependenciesModel.Preflight
            = { _ in .unavailable },
        askDaemon: @escaping (String, String) async -> (accepted: Bool, reason: String)?
            = { _, _ in nil },
        load: @escaping () -> DependencyManifestLoad = { .loaded(manifest()) },
        verifyMirror: @escaping NodeMirrorModel.Verifier = { _ in nil },
        walkthroughs: @escaping () -> String? = { nil },
        addedRecipeRepos: @escaping () -> Set<String> = { Set(ToolProbe.setupRecipeRepos) }
    ) -> DependenciesModel {
        DependenciesModel(environment: DependenciesModel.Environment(
            loadManifest: load, defaults: defaults,
            orientationLine: { "horizontal (built-in default)" }, askDaemon: askDaemon,
            runPreflight: preflight, choosePath: { _ in nil }, settingsFileURL: { nil },
            verifyMirror: verifyMirror, walkthroughDocument: walkthroughs,
            configURL: URL(fileURLWithPath: "/nonexistent/config.json"),
            mirrorCredentials: FakeMirrorCredentials(),
            addedRecipeRepos: addedRecipeRepos
        ))
    }

    /// Settings → Setup with every tool missing at a long path and twenty long locations, so
    /// each row has something to wrap.
    @MainActor
    static func setupModel(
        defaults: LayoutPreferences = LayoutPreferences(),
        essentialsKeys: @escaping () -> [String]? = { [] }
    ) -> SetupModel {
        defaults.values[SetupModel.rootsPreferenceKey] = (1...20).map { "\(longPath)/root-\($0)" }
        // A map from each tool to a finding that it is missing at a long path.
        let findings = ToolProbe.tools.map { tool in
            ToolProbe.Finding(
                tool: tool, path: longPath, presence: .missing(reason: "not found at \(longPath)")
            )
        }
        return SetupModel(environment: SetupModel.Environment(
            defaults: defaults, configURL: URL(fileURLWithPath: "/nonexistent/config.json"),
            probe: { _ in ToolProbe.Result(findings: findings) }, essentialsKeys: essentialsKeys,
            chooseDirectory: { nil }, isDirectory: { _ in true }, changed: { _ in }
        ))
    }

    /// Settings → All Settings with Essentials fixing a key in most groups, AutoPkgr installed,
    /// and a long list of apps recorded for one team.
    @MainActor
    static func allSettingsModel(
        defaults: LayoutPreferences = LayoutPreferences(),
        essentialsKeys: @escaping () -> [String]? = {
            ["GitFetchFirst", "GitDirtyGraceDays", "RetrySets", "AutopkgVersionMemo", "SofaBetaFeedURL"]
        },
        installed: @escaping () -> [String: URL] = {
            ["com.lindegroup.AutoPkgr": URL(fileURLWithPath: "/Applications/AutoPkgr.app")]
        }
    ) -> AllSettingsModel {
        AllSettingsModel(environment: AllSettingsModel.Environment(
            defaults: defaults, configURL: URL(fileURLWithPath: "/nonexistent/config.json"),
            essentialsKeys: essentialsKeys, applicationURL: { installed()[$0] },
            isExecutableFile: { _ in false },
            signingTeams: { _ in ["ABCDE12345": (1...12).map { "An Application Name \($0).app" }] },
            walkedRepoNames: { ["tfenv"] }, defaultTerminal: { nil }, announce: { _ in },
            changed: {}
        ))
    }

    /// The most text the tab draws: long values in the list fields, a profile managing a key in
    /// several lights, and a refused save under every field.
    @MainActor
    static func crowd(_ model: AllSettingsModel, defaults: LayoutPreferences) {
        model.advancedExpanded = true
        defaults.values["AutopkgInHouseTeamIDs"] = ["ABCDE12345", "ZZZZZ99999"]
        defaults.values["GitExecutedRepos"] = (1...6).map { "repository-with-a-long-name-\($0)" }
        defaults.values["GitOwnRemotes"] = [longPath]
        defaults.values["TerminalBundleIdentifier"] = "com.example.a-terminal-nobody-installed"
        defaults.values["SofaFeedURL"] = "https://" + longPath
        defaults.forced = ["SofaFeedURL", "GitOwnRemotes", "SplaySeconds", "IndicatorPalette"]
        defaults.values["SplaySeconds"] = 30
        defaults.values["IndicatorPalette"] = "traffic"
        model.reload()
        for entry in SettingsCatalog.entries where entry.presentation == .field {
            model.drafts[entry.key] = longPath
            model.commit(entry)
        }
    }

    /// Keys the daemon's essentials table fixes, the two the Settings window writes among them.
    /// `GitOverrideRepoHelpers` is not one: Essentials leaves the YOLO column open.
    static let essentialsKeys = [
        "AutopkgCacheDir", "GitFetchFirst", "NvmNodejsOrgMirror", "SplaySeconds",
    ]

    /// A mirror long enough to truncate, with a token the field must never show unredacted.
    static let longMirror = "https://token:placeholder-read-token@mirror.corp.example.com/"
        + "artifacts/a-very-long-repository-path/nodejs-dist-proxy/nodejs/"

    static func manifest(
        generatedUTC: String = "2026-11-20T00:00:00Z", publicationID: String? = nil,
        essentialsKeys: [String]? = [], resolvedPaths: [String: String] = [:]
    ) -> DependencyManifest {
        let tools = ["git", "python3", "osqueryi", "autopkg"].map { name in
            """
            {"name":"\(name)","provider":"vendor","required_by":"light 2 and light 3, every \
            scheduled run, and the re-check","default_path":"/usr/bin/\(name)",
             "resolved_path":"\(resolvedPaths[name] ?? longPath + "/" + name)","path_overridden":true,
             "preference_key":"\(name.capitalized)Path","minimum_version":"2.39.0",
             "found_version":"2.50.1","signature_pinned":\(name != "autopkg"),"present":true,
             "ok":\(name != "osqueryi"),"detail":"","notes":""}
            """
        }
        let publication = publicationID.map { "\"publication_id\":\"\($0)\"," } ?? ""
        // The count and the keys, as the daemon writes them, or neither.
        let essentials = essentialsKeys.map { keys in
            let quoted = keys.map { "\"\($0)\"" }.joined(separator: ",")
            return "\"essentials_values\":\(keys.count),\"essentials_keys\":[\(quoted)],"
        } ?? ""
        let json = """
        {"schema":1,"generated_utc":"\(generatedUTC)",\(publication)\(essentials)
         "preferences_domain":"com.github.arubdesu.downtimer","preferences_backend":"CFPreferences",
         "tools":[\(tools.joined(separator: ","))]}
        """
        return try! JSONDecoder().decode(DependencyManifest.self, from: Data(json.utf8))
    }

    static let gitRepos: String = {
        let repos = (1...12).map { index in
            """
            {"name":"repository-with-a-long-name-\(index)","path":"\(longPath)/repo-\(index)",
             "branch":"feature/a-branch-name-that-goes-on-for-a-while","upstream_state":"behind",
             "local_work":"uncommitted","local_work_detail":["M a/very/long/path/inside/the/\
            repository/that/keeps/going/file-\(index).swift"],
             "status_command":"git -C \(longPath)/repo-\(index) status --short",
             "status_label":"See what is uncommitted",
             "removal_command":"rm -rf \(longPath)/repo-\(index)"}
            """
        }
        return "{\"schema\":2,\"generated_utc\":\"2026-11-20T00:00:00Z\",\"repos\":["
            + repos.joined(separator: ",") + "]}"
    }()
}

/// A preference domain that lives in memory and nowhere else.
final class LayoutPreferences: PreferenceStore {
    var values: [String: Any] = [:]
    func object(forKey defaultName: String) -> Any? { values[defaultName] }
    func set(_ value: Any?, forKey defaultName: String) { values[defaultName] = value }
    func removeObject(forKey defaultName: String) { values.removeValue(forKey: defaultName) }
    /// Keys a configuration profile would force.
    var forced: Set<String> = []
    func objectIsForced(forKey key: String) -> Bool { forced.contains(key) }
}
