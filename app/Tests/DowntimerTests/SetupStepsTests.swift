import AppKit
import XCTest

@testable import Downtimer

/// Setup's five steps as rows with actions, in the status menu and Settings → Setup, and the
/// Footprint submenu's rows before a light's first record.
@MainActor
final class SetupStepsTests: XCTestCase {
    /// A probe where `present` names the tools found, with the Command Line Tools' git as given
    /// and, when `git` is set, the Git light's `git` finding.
    private func probe(
        present: Set<String>, commandLineTools: Bool?, git: ToolProbe.Presence? = nil
    ) -> ToolProbe.Result {
        // A map from each tool the probe would look at to a finding, present as `present` says.
        let findings = ToolProbe.tools.filter { $0.requiredBy != "git" || git != nil }.map { tool in
            ToolProbe.Finding(
                tool: tool, path: tool.defaultPath,
                presence: tool.name == "git" ? git!
                    : present.contains(tool.name)
                    ? .present(version: nil) : .missing(reason: "not found at \(tool.defaultPath)")
            )
        }
        return ToolProbe.Result(findings: findings, commandLineToolsGit: commandLineTools)
    }

    private let everything: Set<String> = [
        "managed_python3", "autopkg", "osqueryi", "macadmins_extension",
    ]

    func testTheStepsAreInSetupsOrder() {
        XCTAssertEqual(
            SetupProgress.Milestone.allCases,
            [.commandLineTools, .autopkg, .checksRun, .osquery, .sofa]
        )
        // compactMap: the tool name of each milestone that has one.
        XCTAssertEqual(
            SetupProgress.Milestone.allCases.compactMap(\.toolName),
            ["autopkg", "managed_python3", "osqueryi", "macadmins_extension"]
        )
        XCTAssertEqual(
            ToolProbe.tools.map(\.name),
            ["git", "autopkg", "managed_python3", "osqueryi", "macadmins_extension"]
        )
        let rows = SetupSteps.rows(probe: probe(present: [], commandLineTools: false))
        XCTAssertEqual(rows.map(\.milestone), SetupProgress.Milestone.allCases)
        XCTAssertTrue(rows.allSatisfy { !$0.isPresent })
        XCTAssertEqual(rows.map(\.title), [
            "1. Command Line Tools — for AutoPkg's recipe repos and the Git light",
            "2. AutoPkg — to check apps against their recipes",
            "3. MacAdmins Python — every check runs on it",
            "4. osquery — for the Apple light and app usage",
            "5. macadmins extension — to compare macOS with SOFA",
        ])
        let state = SetupProgress.state(
            probe: probe(present: [], commandLineTools: false), gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(state.caption, "0 of 5 · Next: Command Line Tools, whose git AutoPkg's "
            + "recipe repos and the Git light need")
        let autopkgFirst = SetupProgress.state(
            probe: probe(present: ["autopkg"], commandLineTools: false),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(autopkgFirst.caption, "1 of 5 · Next: Command Line Tools, whose git "
            + "AutoPkg's recipe repos and the Git light need")
        let next = SetupProgress.state(
            probe: probe(present: [], commandLineTools: true), gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(
            next.caption, "1 of 5 · Next: AutoPkg, to check apps against their recipes"
        )
        let python = SetupProgress.state(
            probe: probe(present: ["autopkg"], commandLineTools: true),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(python.caption, "2 of 5 · Next: MacAdmins Python, so checks run")
        let sofa = SetupProgress.state(
            probe: probe(present: everything.subtracting(["macadmins_extension"]),
                         commandLineTools: true),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(
            sofa.caption, "4 of 5 · Next: the macadmins extension, to compare macOS with SOFA"
        )
    }

    /// Each step's actions once nothing blocks it: two releases pages, each with its command,
    /// and three commands.
    func testEachActionOpensItsPageOrCopiesItsCommand() throws {
        let rows = SetupSteps.rows(probe: probe(present: ["autopkg"], commandLineTools: true))
        func action(_ milestone: SetupProgress.Milestone) -> SetupSteps.Action? {
            rows.first { $0.milestone == milestone }?.action
        }
        XCTAssertEqual(rows.first { $0.milestone == .checksRun }?.actions, [
            .openPage(SetupSteps.pythonReleasesURL), .copyCommand(SetupSteps.pythonCommand),
        ])
        XCTAssertNil(action(.autopkg), "present: no action")
        XCTAssertNil(action(.commandLineTools), "present: no action")
        XCTAssertEqual(action(.osquery), .copyCommand(
            "autopkg repo-add keeleysam-recipes && autopkg run osquery.install"
        ))
        XCTAssertEqual(action(.sofa), .copyCommand(
            "autopkg repo-add zentral-recipes && autopkg run macadmins-extension.install"
        ))
        let none = SetupSteps.rows(probe: probe(present: [], commandLineTools: false))
        XCTAssertEqual(none.first { $0.milestone == .autopkg }?.actions, [
            .openPage(SetupSteps.autopkgReleasesURL), .copyCommand(SetupSteps.autopkgCommand),
        ])
        XCTAssertEqual(
            none.first { $0.milestone == .commandLineTools }?.action,
            .copyCommand("xcode-select --install")
        )
        XCTAssertNil(SetupSteps.pythonInstallCommand, "no upstream .install recipe yet")
    }

    /// The pages are the projects' latest releases, not a pinned file, and the commands install
    /// the newest matching pkg in ~/Downloads, unpinned.
    func testThePagesAreLatestReleasesAndTheCommandsInstallTheNewestPkg() {
        XCTAssertEqual(
            SetupSteps.autopkgReleasesURL.absoluteString,
            "https://github.com/autopkg/autopkg/releases/latest"
        )
        XCTAssertEqual(
            SetupSteps.pythonReleasesURL.absoluteString,
            "https://github.com/macadmins/python/releases/latest"
        )
        XCTAssertEqual(
            SetupSteps.autopkgCommand,
            "sudo installer -pkg \"$(ls -t ~/Downloads/autopkg-*.pkg | head -1)\" -target / "
                + "&& autopkg repo-add recipes smithjw-recipes"
        )
        XCTAssertEqual(SetupSteps.recipeReposCommand, "autopkg repo-add recipes smithjw-recipes")
        XCTAssertEqual(
            SetupSteps.Action.copyCommand(SetupSteps.recipeReposCommand).menuTitle,
            "Copy Recipe Repos Command"
        )
        XCTAssertEqual(SetupSteps.pythonCommand, "(cd \"$(mktemp -d)\" && pkg=\"$(ls -t "
            + "~/Downloads/python_recommended_signed-*.pkg | head -1)\" && spctl --assess --type "
            + "install \"$pkg\" && pkgutil --expand \"$pkg\" full && pkgutil --flatten full/*.pkg "
            + "python.pkg && sudo installer -pkg python.pkg -target /)")
        for command in [SetupSteps.autopkgCommand, SetupSteps.pythonCommand] {
            XCTAssertFalse(command.contains("curl"), "the browser downloads, never the command")
        }
        XCTAssertEqual(
            SetupSteps.Action.openPage(SetupSteps.autopkgReleasesURL).menuTitle,
            "Open AutoPkg's Releases Page"
        )
        XCTAssertEqual(
            SetupSteps.Action.openPage(SetupSteps.pythonReleasesURL).menuTitle,
            "Open MacAdmins Python's Releases Page"
        )
        XCTAssertEqual(
            SetupSteps.Action.copyCommand(SetupSteps.autopkgCommand).menuTitle,
            "Copy Install Command"
        )
        XCTAssertEqual(
            SetupSteps.Action.copyCommand(SetupSteps.extensionCommand).menuTitle,
            "Copy AutoPkg Install Command"
        )
        XCTAssertEqual(
            SetupSteps.Action.copyCommand(SetupSteps.autopkgCommand).confirmation,
            "Copied the command that installs the newest autopkg-….pkg in Downloads, then adds "
                + "its recipe repos. Paste it into Terminal once the download finishes."
        )
    }

    /// The menu's one short line per step, and Settings' longer notes.
    func testEachStepHasAtMostOneShortMenuLineAndSettingsHasTheNotes() {
        let rows = SetupSteps.rows(probe: probe(present: [], commandLineTools: false))
        func row(_ milestone: SetupProgress.Milestone) -> SetupSteps.Row? {
            rows.first { $0.milestone == milestone }
        }
        XCTAssertEqual(rows.map(\.menuNote), [
            "Its installer may open behind other windows",
            "Installs now, its recipe repos need the Command Line Tools",
            "Can install while the Command Line Tools do",
            "Needs the Command Line Tools and AutoPkg first",
            "Needs the Command Line Tools and AutoPkg first",
        ])
        XCTAssertEqual(row(.commandLineTools)?.hint, "Install the Command Line Tools: their git "
            + "lets AutoPkg add recipe repos and runs the Git light")
        XCTAssertEqual(row(.commandLineTools)?.notes, [
            "The command opens Install Command Line Developer Tools, which can open behind other "
                + "windows: look for it in the Dock.",
        ])
        XCTAssertEqual(row(.autopkg)?.notes.count, 2)
        XCTAssertTrue(row(.checksRun)?.notes.last?.contains("Rosetta 2") ?? false)
        XCTAssertEqual(row(.osquery)?.notes, [])
        let later = SetupSteps.rows(probe: probe(present: [], commandLineTools: true))
        XCTAssertNil(later.first { $0.milestone == .checksRun }?.menuNote)
        XCTAssertNil(later.first { $0.milestone == .autopkg }?.menuNote)
        XCTAssertEqual(
            later.first { $0.milestone == .osquery }?.menuNote, "Needs AutoPkg first"
        )
    }

    /// osquery and the extension wait on the Command Line Tools and AutoPkg, naming whichever
    /// is missing, and never hand over a command that cannot run yet. MacAdmins Python and
    /// AutoPkg never wait.
    func testTheAutoPkgCommandsWaitOnAutoPkgAndTheCommandLineTools() {
        let cases: [(Set<String>, Bool, [SetupProgress.Milestone], String?)] = [
            ([], false, [.commandLineTools, .autopkg],
             "Needs the Command Line Tools and AutoPkg first"),
            (["autopkg"], false, [.commandLineTools], "Needs the Command Line Tools first"),
            ([], true, [.autopkg], "Needs AutoPkg first"),
            (["autopkg"], true, [], nil),
        ]
        for (present, tools, waiting, text) in cases {
            let rows = SetupSteps.rows(probe: probe(present: present, commandLineTools: tools))
            for milestone in [SetupProgress.Milestone.osquery, .sofa] {
                let row = rows.first { $0.milestone == milestone }
                XCTAssertEqual(row?.waitingOn, waiting, "\(present) \(tools) \(milestone)")
                XCTAssertEqual(row?.action == nil, !waiting.isEmpty)
                if let text { XCTAssertEqual(SetupSteps.waitingText(waiting), text) }
            }
            let python = rows.first { $0.milestone == .checksRun }
            XCTAssertEqual(python?.actions, [
                .openPage(SetupSteps.pythonReleasesURL), .copyCommand(SetupSteps.pythonCommand),
            ], "MacAdmins Python never waits")
            XCTAssertNil(python?.waitingAction)
            XCTAssertEqual(python?.waitingOn, [])
            let autopkg = rows.first { $0.milestone == .autopkg }
            XCTAssertTrue(
                autopkg?.isPresent ?? false || autopkg?.actions.count == 2,
                "AutoPkg never waits on the Command Line Tools"
            )
        }
    }

    /// Once `pythonInstallCommand` is set, MacAdmins Python's row keeps its page and command and
    /// adds the AutoPkg command third: disabled in Settings and left out of the menu until
    /// AutoPkg and the Command Line Tools are present. Injected, because the constant stays nil
    /// until autopkg/smithjw-recipes#99 merges.
    func testAPythonInstallCommandIsAThirdActionOnceAutoPkgCanRunIt() throws {
        let install = "autopkg repo-add smithjw-recipes && autopkg run Mac_Admins_Python.install"
        let pkg: [SetupSteps.Action] = [
            .openPage(SetupSteps.pythonReleasesURL), .copyCommand(SetupSteps.pythonCommand),
        ]
        let cases: [(Set<String>, Bool, [SetupProgress.Milestone])] = [
            ([], false, [.commandLineTools, .autopkg]),
            (["autopkg"], false, [.commandLineTools]),
            ([], true, [.autopkg]),
            (["autopkg"], true, []),
        ]
        for (present, tools, waiting) in cases {
            let python = SetupSteps.rows(
                probe: probe(present: present, commandLineTools: tools), installCommand: install
            ).first { $0.milestone == .checksRun }
            XCTAssertEqual(python?.waitingOn, waiting, "\(present) \(tools)")
            if waiting.isEmpty {
                XCTAssertEqual(python?.actions, pkg + [.copyCommand(install)])
                XCTAssertNil(python?.waitingAction)
            } else {
                XCTAssertEqual(python?.actions, pkg, "the page and command never wait")
                XCTAssertEqual(python?.waitingAction, .copyCommand(install))
            }
        }
        let target = NSObject()
        let blocked = try XCTUnwrap(AppDelegate.setupMenuItem(
            probe: probe(present: [], commandLineTools: false), target: target,
            installCommand: install
        ))
        let titles = blocked.submenu?.items.map { $0.attributedTitle?.string ?? $0.title } ?? []
        XCTAssertFalse(
            titles.contains("  Copy AutoPkg Install Command"),
            "a waiting command is left out of the menu: \(titles)"
        )
        let ready = try XCTUnwrap(AppDelegate.setupMenuItem(
            probe: probe(present: ["autopkg"], commandLineTools: true), target: target,
            installCommand: install
        ))
        // compactMap: each enabled action row's action, in menu order.
        let boxed = (ready.submenu?.items ?? []).filter(\.isEnabled)
            .compactMap { ($0.representedObject as? SetupActionBox)?.action }
        XCTAssertEqual(Array(boxed.prefix(3)), pkg + [.copyCommand(install)])
    }

    /// The Git light's missing `git` stands in for the Command Line Tools' row, once, and a
    /// `git` missing beside the tools' own git is a path, which the install command cannot fix.
    /// AutoPkg present and a recipe repo missing: the step is not complete, the row offers only
    /// `repo-add`, osquery's and the extension's commands do not wait on it, and without the
    /// Command Line Tools both lines say `repo-add` needs them.
    func testAutoPkgWithoutItsRecipeReposOffersOnlyRepoAdd() throws {
        var result = probe(present: everything, commandLineTools: true)
        result.missingRecipeRepos = ["smithjw-recipes"]
        XCTAssertTrue(result.recipeReposMissing)
        XCTAssertTrue(result.setupIncomplete)
        let state = SetupProgress.state(probe: result, gitEnabled: false, gitHasRun: false)
        XCTAssertEqual(state.segments, [.filled, .empty, .filled, .filled, .filled])
        XCTAssertEqual(state.caption, "4 of 5 · Next: AutoPkg's recipe repos, to check AutoPkg "
            + "and MacAdmins Python")
        let rows = SetupSteps.rows(probe: result)
        let autopkg = try XCTUnwrap(rows.first { $0.milestone == .autopkg })
        XCTAssertFalse(autopkg.isPresent)
        XCTAssertEqual(autopkg.line, "autopkg — recipe repos not added: smithjw-recipes")
        XCTAssertEqual(autopkg.actions, [.copyCommand(SetupSteps.recipeReposCommand)])
        XCTAssertEqual(autopkg.menuNote, "Its recipe repos are not added yet")
        XCTAssertEqual(rows.filter { !$0.isPresent }.map(\.milestone), [.autopkg])

        let menu = try XCTUnwrap(AppDelegate.setupMenuItem(probe: result, target: nil))
        // compactMap: each non-separator row's text, in menu order.
        let titles = try XCTUnwrap(menu.submenu?.items).filter { !$0.isSeparatorItem }
            .map { $0.attributedTitle?.string ?? $0.title }
        XCTAssertEqual(titles, [
            "2. AutoPkg — to check apps against their recipes",
            "  Its recipe repos are not added yet",
            "  Copy Recipe Repos Command",
            "Open Setup…",
        ])

        var noTools = probe(
            present: everything.subtracting(["osqueryi"]), commandLineTools: false
        )
        noTools.missingRecipeRepos = ToolProbe.setupRecipeRepos
        let waiting = SetupSteps.rows(probe: noTools)
        let repos = try XCTUnwrap(waiting.first { $0.milestone == .autopkg })
        XCTAssertEqual(repos.line, "autopkg — recipe repos not added: recipes, smithjw-recipes")
        XCTAssertEqual(repos.menuNote, "Its recipe repos need the Command Line Tools first")
        XCTAssertTrue(repos.notes.contains { $0.contains("install them first") })
        let osquery = try XCTUnwrap(waiting.first { $0.milestone == .osquery })
        XCTAssertEqual(osquery.waitingOn, [.commandLineTools], "AutoPkg itself is present")
    }

    /// Both repos added, or autopkg itself missing: the repos say nothing of their own.
    func testTheReposCountOnlyOnceAutoPkgIsPresent() {
        var result = probe(present: everything, commandLineTools: true)
        XCTAssertFalse(result.setupIncomplete)
        var noAutopkg = probe(present: everything.subtracting(["autopkg"]), commandLineTools: true)
        noAutopkg.missingRecipeRepos = ToolProbe.setupRecipeRepos
        XCTAssertFalse(noAutopkg.recipeReposMissing)
        let autopkg = SetupSteps.rows(probe: noAutopkg).first { $0.milestone == .autopkg }
        XCTAssertEqual(
            autopkg?.actions,
            [.openPage(SetupSteps.autopkgReleasesURL), .copyCommand(SetupSteps.autopkgCommand)]
        )
        result.missingRecipeRepos = []
        XCTAssertTrue(SetupProgress.state(probe: result, gitEnabled: false, gitHasRun: false)
            .isComplete)
    }

    func testTheGitFindingIsTheCommandLineToolsRow() {
        let noTools = SetupSteps.rows(probe: probe(
            present: everything, commandLineTools: false,
            git: .missing(reason: "the Command Line Tools are not installed")
        ))
        XCTAssertEqual(noTools.map(\.milestone), SetupProgress.Milestone.allCases)
        let row = noTools.first { $0.milestone == .commandLineTools }
        XCTAssertEqual(row?.line, "git — the Command Line Tools are not installed")
        XCTAssertEqual(row?.action, .copyCommand("xcode-select --install"))
        let wrongPath = SetupSteps.rows(probe: probe(
            present: everything, commandLineTools: true,
            git: .missing(reason: "not found at /opt/git")
        )).first { $0.milestone == .commandLineTools }
        XCTAssertEqual(wrongPath?.isPresent, false)
        XCTAssertNil(wrongPath?.action)
        XCTAssertTrue(wrongPath?.hint.contains("Dependencies tab") ?? false)
        XCTAssertEqual(wrongPath?.menuNote, "Its path is set on the Dependencies tab")
        XCTAssertTrue(SetupSteps.rows(probe: .unprobed).isEmpty, "nothing measured, no rows")
    }

    /// The status menu: each missing step is its numbered title, at most one short dimmed line,
    /// and its actions by short labels, with no path or command anywhere, and the last action
    /// chosen reads as its short confirmation while its step is missing.
    func testTheMenuIsShortAndScannable() throws {
        let target = NSObject()
        let result = probe(present: [], commandLineTools: false)
        let row = try XCTUnwrap(AppDelegate.setupMenuItem(probe: result, target: target))
        XCTAssertTrue(row.attributedTitle?.string.contains("5 tools to add") ?? false)
        let items = try XCTUnwrap(row.submenu?.items)
        let actions = items.filter { $0.action == #selector(AppDelegate.performSetupAction(_:)) }
        XCTAssertEqual(actions.count, 5, "Command Line Tools, AutoPkg's two, Python's two")
        XCTAssertTrue(actions.allSatisfy { $0.isEnabled && $0.target === target })
        // compactMap: each action row's action, in menu order.
        let boxed = actions.compactMap { ($0.representedObject as? SetupActionBox)?.action }
        XCTAssertEqual(boxed, [
            .copyCommand("xcode-select --install"),
            .openPage(SetupSteps.autopkgReleasesURL), .copyCommand(SetupSteps.autopkgCommand),
            .openPage(SetupSteps.pythonReleasesURL), .copyCommand(SetupSteps.pythonCommand),
        ])
        // compactMap: each non-separator row's text, in menu order.
        let titles = items.filter { !$0.isSeparatorItem }
            .map { $0.attributedTitle?.string ?? $0.title }
        XCTAssertEqual(titles, [
            "1. Command Line Tools — for AutoPkg's recipe repos and the Git light",
            "  Its installer may open behind other windows",
            "  Copy Install Command",
            "2. AutoPkg — to check apps against their recipes",
            "  Installs now, its recipe repos need the Command Line Tools",
            "  Open AutoPkg's Releases Page",
            "  Copy Install Command",
            "3. MacAdmins Python — every check runs on it",
            "  Can install while the Command Line Tools do",
            "  Open MacAdmins Python's Releases Page",
            "  Copy Install Command",
            "4. osquery — for the Apple light and app usage",
            "  Needs the Command Line Tools and AutoPkg first",
            "5. macadmins extension — to compare macOS with SOFA",
            "  Needs the Command Line Tools and AutoPkg first",
            "Open Setup…",
        ])
        XCTAssertTrue(titles.allSatisfy { $0.count <= 70 }, "no row is wider than a menu")
        XCTAssertFalse(titles.contains { $0.contains("/") }, "no path or command: \(titles)")

        let copied = try XCTUnwrap(AppDelegate.setupMenuItem(
            probe: result, target: target, performed: .copyCommand("xcode-select --install")
        ))
        let after = copied.submenu?.items.map { $0.attributedTitle?.string ?? $0.title } ?? []
        XCTAssertTrue(after.contains("  Copied: paste it into Terminal"), "\(after)")
        let installed = try XCTUnwrap(AppDelegate.setupMenuItem(
            probe: probe(present: [], commandLineTools: true), target: target,
            performed: .copyCommand("xcode-select --install")
        ))
        let gone = installed.submenu?.items.map { $0.attributedTitle?.string ?? $0.title } ?? []
        XCTAssertFalse(gone.contains { $0.hasPrefix("1. Command Line Tools") }, "\(gone)")
        XCTAssertFalse(gone.contains("  Copied: paste it into Terminal"), "\(gone)")
    }

    /// Settings → Setup: a button copies or opens, never runs, and says what it did in place.
    func testTheSettingsButtonCopiesAndSaysWhat() throws {
        var copied: [String] = []
        var opened: [URL] = []
        let model = SetupModel(environment: SetupModel.Environment(
            defaults: LayoutPreferences(),
            configURL: URL(fileURLWithPath: "/nonexistent/downtimer-config.json"),
            probe: { _ in self.probe(present: [], commandLineTools: false) },
            essentialsKeys: { nil },
            openURL: { opened.append($0) }, copyToPasteboard: { copied.append($0) },
            changed: { _ in }
        ))
        XCTAssertEqual(model.missingSteps, 5)
        let tools = try XCTUnwrap(model.steps.first { $0.milestone == .commandLineTools })
        model.perform(tools)
        XCTAssertEqual(copied, ["xcode-select --install"])
        XCTAssertEqual(model.status, "Copied xcode-select --install. Paste it into Terminal to run it.")
        XCTAssertEqual(model.performed, .copyCommand("xcode-select --install"))
        let autopkg = try XCTUnwrap(model.steps.first { $0.milestone == .autopkg })
        model.perform(autopkg)
        XCTAssertEqual(opened, [SetupSteps.autopkgReleasesURL], "the first action is the page")
        XCTAssertEqual(model.status, "Opened AutoPkg's releases page in your browser. Download "
            + "the newest .pkg there.")
        model.perform(autopkg, action: .copyCommand(SetupSteps.autopkgCommand))
        XCTAssertEqual(copied.last, SetupSteps.autopkgCommand)
        model.perform(autopkg, action: .copyCommand("echo another step"))
        XCTAssertEqual(copied.count, 2, "only the row's own actions run")
        let python = try XCTUnwrap(model.steps.first { $0.milestone == .checksRun })
        model.perform(python)
        XCTAssertEqual(opened, [SetupSteps.autopkgReleasesURL, SetupSteps.pythonReleasesURL])
        let osquery = try XCTUnwrap(model.steps.first { $0.milestone == .osquery })
        model.perform(osquery)
        XCTAssertEqual(copied.count, 2, "a waiting step copies nothing")
    }

    /// Settings → Setup probes again on reload, and a step present since its button was clicked
    /// drops its *Copied*.
    func testSettingsReloadDropsTheConfirmationOfAStepNowPresent() throws {
        var tools = false
        let model = SetupModel(environment: SetupModel.Environment(
            defaults: LayoutPreferences(),
            configURL: URL(fileURLWithPath: "/nonexistent/downtimer-config.json"),
            probe: { _ in self.probe(present: [], commandLineTools: tools) },
            essentialsKeys: { nil },
            openURL: { _ in }, copyToPasteboard: { _ in }, changed: { _ in }
        ))
        model.reload()
        model.perform(try XCTUnwrap(model.steps.first { $0.milestone == .commandLineTools }))
        XCTAssertNotNil(model.performed)
        tools = true
        model.reload()
        XCTAssertNil(model.performed)
        XCTAssertEqual(model.steps.first { $0.milestone == .commandLineTools }?.isPresent, true)
    }

    // MARK: - Footprint before its first record

    func testTheFootprintPlaceholderSaysWhenTheFirstRecordComes() throws {
        let now = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-12-26T05:00:00Z"))
        let checked = now.addingTimeInterval(-600)
        let schedule = FootprintMenu.Schedule(interval: 1800, splay: 600)
        XCTAssertEqual(FootprintMenu.firstRecording(
            interpreterMissing: true, checked: checked, schedule: schedule, now: now
        ), .noInterpreter)
        XCTAssertEqual(FootprintMenu.firstRecording(
            interpreterMissing: false, checked: checked, schedule: schedule, now: now
        ), .nextCheck(checked.addingTimeInterval(2400)))
        XCTAssertEqual(FootprintMenu.firstRecording(
            interpreterMissing: false, checked: nil, schedule: schedule, now: now
        ), .afterFirstCheck)
        XCTAssertEqual(FootprintMenu.firstRecording(
            interpreterMissing: false, checked: now.addingTimeInterval(-3 * 3600),
            schedule: schedule, now: now
        ), .afterFirstCheck, "an estimate already past says nothing")
        XCTAssertEqual(FootprintMenu.firstRecording(
            interpreterMissing: false, checked: checked, schedule: nil, now: now
        ), .afterFirstCheck)

        XCTAssertEqual(FootprintMenu.lines(nil, light: "apple", now: now, first: .noInterpreter), [
            "No footprint yet: no check runs until MacAdmins Python is added",
            "Open Setup… below says where to get it",
        ])
        XCTAssertEqual(FootprintMenu.lines(
            nil, light: "apple", now: now, first: .nextCheck(now), time: { _ in "14:40" }
        ), [
            "No footprint yet: one is recorded when the next check finishes",
            "That check starts by about 14:40",
        ])
        let empty: [String: Any] = ["schema": 1, "lights": ["apple": ["runs": [], "daily": []]]]
        XCTAssertEqual(
            FootprintMenu.lines(empty, light: "apple", now: now).first,
            "No footprint yet: one is recorded when this light's first check finishes"
        )
    }

    func testTheFootprintMenuPointsToSetupOnlyWithoutPython() throws {
        let target = NSObject()
        let waiting = FootprintMenu.menuItem(
            document: nil, lights: [("apple", "Apple")], first: { _ in .noInterpreter },
            setupTarget: target
        )
        let last = try XCTUnwrap(waiting.submenu?.items.last)
        XCTAssertEqual(last.title, "Open Setup…")
        XCTAssertTrue(last.target === target)
        let ready = FootprintMenu.menuItem(document: nil, lights: [("apple", "Apple")])
        XCTAssertFalse(ready.submenu?.items.contains { $0.title == "Open Setup…" } ?? true)
    }

    /// The schedule comes from the agent plists the bundle ships, read here from the checkout.
    func testTheScheduleIsReadFromTheAgentPlists() {
        let agents = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("LaunchAgents")
        func schedule(_ light: String) -> FootprintMenu.Schedule? {
            FootprintMenu.schedule(plist: agents.appendingPathComponent(
                "com.github.arubdesu.downtimer.\(light).plist"
            ))
        }
        XCTAssertEqual(schedule("apple"), FootprintMenu.Schedule(interval: 1800, splay: 600))
        XCTAssertEqual(schedule("git"), FootprintMenu.Schedule(interval: 5400, splay: 900))
        XCTAssertEqual(schedule("thirdparty"), FootprintMenu.Schedule(interval: 10800, splay: 1800))
        XCTAssertNil(schedule("nonexistent"))
        XCTAssertNil(FootprintMenu.longestGap([]))
        XCTAssertNil(FootprintMenu.longestGap([["Minute": 0], ["Hour": 1, "Minute": 0]]))
        XCTAssertEqual(FootprintMenu.longestGap([["Hour": 1, "Minute": 0], ["Hour": 7, "Minute": 0]]), 18 * 3600)
    }

    /// Only an interpreter that is not there stops every check; one below the bar's 3.15 still
    /// runs them.
    func testOnlyAnAbsentInterpreterStopsTheChecks() throws {
        let python = try XCTUnwrap(ToolProbe.tools.first { $0.name == "managed_python3" })
        func result(_ presence: ToolProbe.Presence) -> ToolProbe.Result {
            ToolProbe.Result(findings: [ToolProbe.Finding(
                tool: python, path: python.defaultPath, presence: presence
            )])
        }
        XCTAssertTrue(result(.missing(reason: "not found at /usr/local/bin/managed_python3"))
            .interpreterMissing)
        XCTAssertFalse(result(.missing(reason: "version 3.14.5 is below 3.15, at /x"))
            .interpreterMissing)
        XCTAssertFalse(result(.present(version: "3.15.1")).interpreterMissing)
    }
}
