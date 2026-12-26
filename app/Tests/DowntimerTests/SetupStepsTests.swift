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
            [.checksRun, .autopkg, .commandLineTools, .osquery, .sofa]
        )
        // compactMap: the tool name of each milestone that has one.
        XCTAssertEqual(
            SetupProgress.Milestone.allCases.compactMap(\.toolName),
            ["managed_python3", "autopkg", "osqueryi", "macadmins_extension"]
        )
        XCTAssertEqual(
            ToolProbe.tools.map(\.name),
            ["managed_python3", "autopkg", "git", "osqueryi", "macadmins_extension"]
        )
        let rows = SetupSteps.rows(probe: probe(present: [], commandLineTools: false))
        XCTAssertEqual(rows.map(\.milestone), SetupProgress.Milestone.allCases)
        XCTAssertTrue(rows.allSatisfy { !$0.isPresent })
        let state = SetupProgress.state(
            probe: probe(present: [], commandLineTools: false), gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(state.caption, "0 of 5 · Next: MacAdmins Python, so checks run")
        let next = SetupProgress.state(
            probe: probe(present: ["managed_python3"], commandLineTools: false),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(next.caption, "1 of 5 · Next: AutoPkg, to check apps against their recipes")
        let tools = SetupProgress.state(
            probe: probe(present: ["managed_python3", "autopkg"], commandLineTools: false),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(
            tools.caption, "2 of 5 · Next: Command Line Tools, so AutoPkg can add recipe repos"
        )
        let sofa = SetupProgress.state(
            probe: probe(present: everything.subtracting(["macadmins_extension"]),
                         commandLineTools: true),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(
            sofa.caption, "4 of 5 · Next: the macadmins extension, to compare macOS with SOFA"
        )
    }

    /// Each step's action once nothing blocks it: two pages, three commands.
    func testEachActionOpensItsPageOrCopiesItsCommand() throws {
        let rows = SetupSteps.rows(probe: probe(present: ["autopkg"], commandLineTools: true))
        func action(_ milestone: SetupProgress.Milestone) -> SetupSteps.Action? {
            rows.first { $0.milestone == milestone }?.action
        }
        XCTAssertEqual(action(.checksRun), .openURL(
            try XCTUnwrap(URL(string: "https://github.com/macadmins/python/releases/latest"))
        ))
        XCTAssertNil(action(.autopkg), "present: no action")
        XCTAssertNil(action(.commandLineTools), "present: no action")
        XCTAssertEqual(action(.osquery), .copyCommand(
            "autopkg repo-add keeleysam-recipes && autopkg run osquery.install"
        ))
        XCTAssertEqual(action(.sofa), .copyCommand(
            "autopkg repo-add zentral-recipes && autopkg run macadmins-extension.install"
        ))
        let none = SetupSteps.rows(probe: probe(present: [], commandLineTools: false))
        XCTAssertEqual(none.first { $0.milestone == .autopkg }?.action, .openURL(
            try XCTUnwrap(URL(string: "https://github.com/autopkg/autopkg/releases/latest"))
        ))
        XCTAssertEqual(
            none.first { $0.milestone == .commandLineTools }?.action,
            .copyCommand("xcode-select --install")
        )
        XCTAssertNil(SetupSteps.pythonInstallCommand, "no upstream .install recipe yet")
    }

    /// osquery and the extension wait on AutoPkg and the Command Line Tools, naming whichever is
    /// missing, and never hand over a command that cannot run yet.
    func testTheAutoPkgCommandsWaitOnAutoPkgAndTheCommandLineTools() {
        let cases: [(Set<String>, Bool, [SetupProgress.Milestone], String?)] = [
            ([], false, [.autopkg, .commandLineTools],
             "Add AutoPkg and the Command Line Tools first: this command runs AutoPkg."),
            (["autopkg"], false, [.commandLineTools],
             "Add the Command Line Tools first: this command runs AutoPkg."),
            ([], true, [.autopkg], "Add AutoPkg first: this command runs AutoPkg."),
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
            XCTAssertNotNil(python?.action, "MacAdmins Python never waits")
        }
    }

    /// The Git light's missing `git` stands in for the Command Line Tools' row, once, and a
    /// `git` missing beside the tools' own git is a path, which the install command cannot fix.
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
        XCTAssertTrue(SetupSteps.rows(probe: .unprobed).isEmpty, "nothing measured, no rows")
    }

    /// The status menu: each missing step is its line, its hint and a clickable action row in
    /// setup's order, a blocked step's row is disabled and says what comes first, and the last
    /// action chosen reads as its confirmation.
    func testTheMenuRowsAreClickableAndConfirmTheLastCopy() throws {
        let target = NSObject()
        let result = probe(present: [], commandLineTools: false)
        let row = try XCTUnwrap(AppDelegate.setupMenuItem(probe: result, target: target))
        XCTAssertTrue(row.attributedTitle?.string.contains("5 tools to add") ?? false)
        let items = try XCTUnwrap(row.submenu?.items)
        let actions = items.filter { $0.action == #selector(AppDelegate.performSetupAction(_:)) }
        XCTAssertEqual(actions.count, 3, "Python, AutoPkg, Command Line Tools")
        XCTAssertTrue(actions.allSatisfy { $0.isEnabled && $0.target === target })
        // compactMap: each action row's action, in menu order.
        let boxed = actions.compactMap { ($0.representedObject as? SetupActionBox)?.action }
        XCTAssertEqual(boxed, [
            .openURL(SetupSteps.pythonReleases), .openURL(SetupSteps.autopkgReleases),
            .copyCommand("xcode-select --install"),
        ])
        let titles = items.map { $0.attributedTitle?.string ?? $0.title }
        XCTAssertTrue(titles.contains("  Copy Command: xcode-select --install"), "\(titles)")
        XCTAssertTrue(
            titles.contains("  Open Releases Page — github.com/macadmins/python/releases/latest"),
            "\(titles)"
        )
        XCTAssertEqual(
            titles.filter { $0.contains("first: this command runs AutoPkg") }.count, 2, "\(titles)"
        )
        XCTAssertEqual(titles.last, "Open Setup…")
        let lines = titles.filter { $0.contains(" — ") && !$0.hasPrefix("  ") }
        XCTAssertEqual(lines.map { String($0.prefix(8)) }, [
            "managed_", "autopkg ", "Command ", "osqueryi", "macadmin",
        ])

        let copied = try XCTUnwrap(AppDelegate.setupMenuItem(
            probe: result, target: target, performed: .copyCommand("xcode-select --install")
        ))
        let after = copied.submenu?.items.map { $0.attributedTitle?.string ?? $0.title } ?? []
        XCTAssertTrue(after.contains(
            "  Copied xcode-select --install. Paste it into Terminal to run it."
        ), "\(after)")
    }

    /// Settings → Setup: a button copies or opens, never runs, and says what it did in place.
    func testTheSettingsButtonCopiesAndSaysWhat() throws {
        var copied: [String] = []
        var opened: [URL] = []
        let model = SetupModel(environment: SetupModel.Environment(
            defaults: LayoutPreferences(),
            configURL: URL(fileURLWithPath: "/nonexistent/downtimer-config.json"),
            probe: { _ in self.probe(present: ["managed_python3"], commandLineTools: false) },
            essentialsKeys: { nil },
            openURL: { opened.append($0) }, copyToPasteboard: { copied.append($0) },
            changed: { _ in }
        ))
        XCTAssertEqual(model.missingSteps, 4)
        let tools = try XCTUnwrap(model.steps.first { $0.milestone == .commandLineTools })
        model.perform(tools)
        XCTAssertEqual(copied, ["xcode-select --install"])
        XCTAssertEqual(model.status, "Copied xcode-select --install. Paste it into Terminal to run it.")
        XCTAssertEqual(model.performed, .commandLineTools)
        let autopkg = try XCTUnwrap(model.steps.first { $0.milestone == .autopkg })
        model.perform(autopkg)
        XCTAssertEqual(opened, [SetupSteps.autopkgReleases])
        XCTAssertEqual(model.status, "Opened \(SetupSteps.autopkgReleases.absoluteString) in your browser.")
        let osquery = try XCTUnwrap(model.steps.first { $0.milestone == .osquery })
        model.perform(osquery)
        XCTAssertEqual(copied.count, 1, "a waiting step copies nothing")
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
        XCTAssertNotNil(schedule("thirdparty"))
        XCTAssertNotNil(schedule("git"))
        XCTAssertNil(schedule("nonexistent"))
    }

    /// Only an interpreter that is not there stops every check; one below the bar's 3.15 still
    /// runs them.
    func testOnlyAnAbsentInterpreterStopsTheChecks() throws {
        let python = try XCTUnwrap(ToolProbe.tools.first)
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
