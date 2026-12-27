import XCTest

@testable import Downtimer

/// Decoding and lookup tests. Nothing here touches the real support directory: the daemon's
/// output is a contract, so the fixtures are the contract written down.
final class StatusDecodingTests: XCTestCase {
    private func decode(_ json: String) throws -> Status {
        try JSONDecoder().decode(Status.self, from: Data(json.utf8))
    }

    private let twoLights = """
    {"schema":1,"generated_utc":"2026-08-28T00:00:00Z","duration_seconds":1.5,
     "all_pass":false,
     "lights":[
       {"key":"git","label":"Git","passed":true,"summary":"clean","details":["a"]},
       {"key":"apple","label":"Apple","passed":false,"summary":"XProtect","details":[]}
     ]}
    """

    func testLightsAreLookedUpByKeyNotArrayPosition() throws {
        let status = try decode(twoLights)
        let ordered = StatusStore.ordered(status)
        // The fixture lists git first; order must still follow lightOrder, or a circle would
        // silently change which check it represents.
        XCTAssertEqual(StatusStore.lightOrder, ["apple", "git", "thirdparty"])
        XCTAssertEqual(ordered[0]?.key, "apple")
        XCTAssertEqual(ordered[1]?.key, "git")
    }

    func testMissingLightDecodesAsNilRatherThanPass() throws {
        let ordered = StatusStore.ordered(try decode(twoLights))
        XCTAssertNil(ordered[2], "thirdparty is absent from the fixture and must not be invented")
    }

    func testAbsentDetailsDecodeAsEmpty() throws {
        let status = try decode(twoLights)
        XCTAssertEqual(status.lights.first { $0.key == "apple" }?.details, [])
    }

    func testMalformedJSONFails() {
        XCTAssertThrowsError(try decode("{ not json"))
    }
}

/// Where a sidebar click lands, which is not "the first row of that category".
final class SidebarTargetTests: XCTestCase {
    private func resolution(
        category: String, title: String, blocking: Bool, items: [String]
    ) throws -> Resolution {
        let itemsJSON = items.map {
            "{\"name\":\"\($0)\",\"path\":\"/r/\($0)\",\"command\":\"\"}"
        }.joined(separator: ",")
        let json = """
        {"category":"\(category)","title":"\(title)","detail":"d","count":1,"command":"",
         "command_note":"n","spends_credentials":false,"privileged":false,"tier":3,
         "light":"git","blocks_light":\(blocking),"items":[\(itemsJSON)]}
        """
        return try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    func testTheBlockingFindingWinsOverAnEarlierOptionalOne() throws {
        // The bug: the report is sorted cheapest-first across a category's rows, so taking the
        // first one could select an optional row while the pill said "1 to fix".
        let optional = try resolution(
            category: "git-repos", title: "optional thing", blocking: false, items: ["quiet-repo"]
        )
        let blocking = try resolution(
            category: "git-repos", title: "the real one", blocking: true, items: ["loud-repo"]
        )
        let tree = OutlineNode.tree(from: [optional, blocking])
        let target = SidebarModel.target(for: .gitRepos, in: tree)
        XCTAssertEqual(target.flatMap(OutlineRowKey.init), .finding(category: "git-repos", title: "the real one"))
    }

    /// The finding heading, not its first item: its pane is the whole account of the check, and
    /// it is where the status menu's entry for the same finding lands.
    func testItLandsOnTheFindingHeadingRatherThanItsFirstItem() throws {
        let row = try resolution(
            category: "git-repos", title: "1 repo(s) on a topic branch", blocking: true,
            items: ["example-pipeline"]
        )
        let target = SidebarModel.target(for: .gitRepos, in: OutlineNode.tree(from: [row]))
        XCTAssertEqual(
            target.flatMap(OutlineRowKey.init),
            .finding(category: "git-repos", title: "1 repo(s) on a topic branch")
        )
    }

    func testAFindingWithNoItemsSelectsItsOwnRow() throws {
        let row = try resolution(
            category: "git-repos", title: "18 provider pin(s) behind", blocking: true, items: []
        )
        let target = SidebarModel.target(for: .gitRepos, in: OutlineNode.tree(from: [row]))
        XCTAssertEqual(target?.title.contains("18 provider pin(s) behind"), true)
    }

    func testAnOptionalOnlyCategoryStillHasSomewhereToGo() throws {
        let row = try resolution(
            category: "git-repos", title: "optional", blocking: false, items: ["a-repo"]
        )
        let target = SidebarModel.target(for: .gitRepos, in: OutlineNode.tree(from: [row]))
        XCTAssertEqual(target.flatMap(OutlineRowKey.init), .finding(category: "git-repos", title: "optional"))
    }
}

/// What a tool path has to clear before it is written.
///
/// Pure filesystem facts, so it is testable without a window. Whether a path is *acceptable* -
/// version floor, signature pin - is the daemon's answer and arrives after the write.
final class ToolPathValidationTests: XCTestCase {
    private var directory = ""

    override func setUp() {
        directory = NSTemporaryDirectory() + "downtimer-paths-" + UUID().uuidString
        try? FileManager.default.createDirectory(
            atPath: directory, withIntermediateDirectories: true
        )
    }

    private func file(named name: String, executable: Bool) -> String {
        let path = directory + "/" + name
        FileManager.default.createFile(atPath: path, contents: Data("#!/bin/sh\n".utf8))
        if executable {
            try? FileManager.default.setAttributes(
                [.posixPermissions: 0o755], ofItemAtPath: path
            )
        } else {
            try? FileManager.default.setAttributes(
                [.posixPermissions: 0o644], ofItemAtPath: path
            )
        }
        return path
    }

    func testAnExecutableFileIsAccepted() {
        XCTAssertNil(DependenciesModel.rejection(for: file(named: "tool", executable: true)))
    }

    func testEmptyMeansNoOverrideRatherThanAnError() {
        XCTAssertNil(DependenciesModel.rejection(for: ""), "clearing the field is a valid act")
    }

    func testATypoIsRefusedBeforeItIsSaved() {
        // The footgun this exists for: one stray keystroke in the interpreter's path, and the
        // daemon is pointed at nothing until somebody connects a failing light to what they typed.
        let reason = DependenciesModel.rejection(for: directory + "/managed_python3x")
        XCTAssertEqual(reason, "nothing exists at that path")
    }

    func testAFolderIsRefused() {
        XCTAssertEqual(
            DependenciesModel.rejection(for: directory), "that is a folder, not an executable"
        )
    }

    func testANonExecutableFileIsRefused() {
        let reason = DependenciesModel.rejection(for: file(named: "readme", executable: false))
        XCTAssertEqual(reason, "that file is not executable")
    }

    func testARelativePathIsRefused() {
        // `defaults` would store it happily and the daemon would resolve it against whatever
        // directory it happened to start in.
        XCTAssertEqual(
            DependenciesModel.rejection(for: "usr/local/bin/git"),
            "needs an absolute path, starting with /"
        )
    }

    func testAChildThatNeverAnswersStillReleasesTheField() async {
        // The deadline has to be armed before the pipe is read, not polled after it: a child
        // whose output handle outlives it leaves `readDataToEndOfFile` blocked, and a timeout
        // checked afterwards is never reached. Verified against the real path resolution: with
        // no daemon script this returns nil immediately, and with one the deadline answers.
        let started = Date()
        let answer = await DependenciesModel.askDaemon(
            about: "/usr/bin/true", named: "git", timeout: 0.2
        )
        XCTAssertLessThan(
            Date().timeIntervalSince(started), 10,
            "the call must be bounded whatever the child does"
        )
        // nil is the honest answer for both "could not ask" and "did not answer in time"; the
        // point being asserted is that one of them arrives.
        _ = answer
    }

    func testAPathTheDaemonRefusesIsNotStoredAtAll() {
        // The gate has to close before the write, not after it: a path that failed its pin used
        // to be the live preference until the preflight came back and reverted it.
        let decision = DependenciesModel.persistence(
            for: "/usr/bin/false", rejection: nil,
            verifierRefusal: "git: could not read version at /usr/bin/false"
        )
        XCTAssertEqual(
            decision, .refuse("the daemon refuses it: git: could not read version at /usr/bin/false")
        )
    }

    func testTheFilesystemCheckAnswersBeforeTheDaemonIsAsked() {
        // Cheap and local first, and its reason is the one worth showing - "nothing exists at that
        // path" beats whatever the verifier says about a path that is not there.
        let decision = DependenciesModel.persistence(
            for: "/nope/git", rejection: "nothing exists at that path",
            verifierRefusal: "git: missing at /nope/git"
        )
        XCTAssertEqual(decision, .refuse("nothing exists at that path: /nope/git"))
    }

    func testAnUnaskableVerifierStillPermitsTheWrite() {
        // No interpreter, no script: a dev tree must not be locked out of setting a path, and the
        // preflight afterwards still reports what it finds.
        XCTAssertEqual(
            DependenciesModel.persistence(for: "/usr/bin/git", rejection: nil, verifierRefusal: nil),
            .store
        )
    }

    func testClearingTheFieldRemovesTheKeyWithoutAskingTheDaemon() {
        // An empty field is not a candidate. Verifying one would refuse it, and a stored blank is
        // an override nobody can see.
        XCTAssertEqual(
            DependenciesModel.persistence(for: "", rejection: nil, verifierRefusal: "unknown path"),
            .remove
        )
    }
}

/// The menu conventions macOS expects, which an accessory app has to declare for itself.
///
/// Built through `applicationMenuItem` with explicit targets: reaching `NSApp` from a test
/// process hangs it, so the menu's structure is asserted without one.
@MainActor
final class SettingsMenuTests: XCTestCase {
    /// Held as a property on purpose: `NSMenuItem.target` is a weak reference, so a target
    /// created inside the helper is already gone by the time the assertions run. In the app it
    /// is the application delegate, which `NSApp` owns.
    private let target = NSObject()

    private func items() -> [NSMenuItem] {
        let item = MainMenu.applicationMenuItem(settingsTarget: target, quitTarget: target)
        return item.submenu?.items ?? []
    }

    func testTheAppMenuOffersSettingsWhereMacOSPutsIt() {
        let titles = items().map(\.title)
        XCTAssertTrue(titles.contains("Settings…"), "Ventura renamed Preferences; \(titles)")
        XCTAssertFalse(titles.contains("Preferences…"), "one name, not both")
    }

    func testCommandCommaIsBoundToIt() {
        // The bug: ⌘, was declared on the status item's menu, which registers no key
        // equivalents, so the shortcut existed on paper and did nothing.
        let settings = items().first { $0.title == "Settings…" }
        XCTAssertEqual(settings?.keyEquivalent, ",")
        XCTAssertEqual(settings?.keyEquivalentModifierMask, .command)
    }

    func testItTargetsSomethingThatCanOpenTheWindow() {
        let settings = items().first { $0.title == "Settings…" }
        XCTAssertEqual(settings?.action, #selector(AppDelegate.openSettings))
        XCTAssertNotNil(settings?.target, "an untargeted item is a grayed-out item")
    }

    func testSettingsSitsAboveQuitRatherThanAmongTheAppActions() {
        let titles = items().map(\.title)
        guard let settings = titles.firstIndex(of: "Settings…"),
              let quit = titles.firstIndex(where: { $0.hasPrefix("Quit") })
        else { return XCTFail("both items must exist") }
        XCTAssertLessThan(settings, quit)
    }
}

/// Where the app looks for state, which the daemon has always been allowed to move.
final class StatusLocationTests: XCTestCase {
    func testTheDefaultIsTheSupportDirectory() {
        let resolved = StatusStore.resolveStatusURL(override: nil)
        XCTAssertEqual(resolved.lastPathComponent, "status.json")
        XCTAssertEqual(
            resolved.deletingLastPathComponent().path,
            StatusStore.defaultSupportDirectory.path
        )
    }

    func testAnOverrideMovesEveryArtifactWithIt() {
        // The daemon derives every other artifact from `dirname(status_path)`; this asserts the
        // app derives them the same way, so one override cannot move half of them.
        let resolved = StatusStore.resolveStatusURL(override: "/opt/dt/state/status.json")
        XCTAssertEqual(resolved.deletingLastPathComponent().path, "/opt/dt/state")
    }

    func testATildeIsExpandedRatherThanTakenLiterally() {
        let resolved = StatusStore.resolveStatusURL(override: "~/Documents/dt/status.json")
        XCTAssertFalse(resolved.path.contains("~"))
        XCTAssertTrue(resolved.path.hasSuffix("/Documents/dt/status.json"))
    }

    func testAnEmptyOverrideIsTheDefaultRatherThanTheRootDirectory() {
        XCTAssertEqual(
            StatusStore.resolveStatusURL(override: "").path,
            StatusStore.resolveStatusURL(override: nil).path
        )
    }
}

/// Each square is judged on its own evidence, not on the file's timestamp.
///
/// The failure this prevents: three LaunchAgents run on different cadences, the apple job
/// refreshes `generated_utc` every thirty minutes, and reading that one stamp for all three
/// meant a git agent that had stopped weeks ago still showed its last green result.
final class PerLightStalenessTests: XCTestCase {
    private func status(gitCheckedHoursAgo: Double?, fileAgeHours: Double = 0.1) throws -> Status {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        let generated = formatter.string(from: Date().addingTimeInterval(-fileAgeHours * 3600))
        let gitStamp = gitCheckedHoursAgo.map {
            ",\"checked_utc\":\"" + formatter.string(from: Date().addingTimeInterval(-$0 * 3600)) + "\""
        } ?? ""
        let json = """
        {"schema":1,"generated_utc":"\(generated)","duration_seconds":1.0,"all_pass":true,
         "lights":[
           {"key":"apple","label":"Apple","passed":true,"summary":"s","details":[],
            "checked_utc":"\(generated)"},
           {"key":"git","label":"Git","passed":true,"summary":"s","details":[]\(gitStamp)},
           {"key":"thirdparty","label":"Third-party","passed":true,"summary":"s","details":[],
            "checked_utc":"\(generated)"}
         ]}
        """
        return try JSONDecoder().decode(Status.self, from: Data(json.utf8))
    }

    func testOneStoppedAgentGraysOnlyItsOwnSquare() throws {
        let decoded = try status(gitCheckedHoursAgo: 72)
        let git = try XCTUnwrap(decoded.lights.first { $0.key == "git" })
        let apple = try XCTUnwrap(decoded.lights.first { $0.key == "apple" })
        XCTAssertTrue(StatusStore.isStale(git, in: decoded), "three days is past the threshold")
        XCTAssertFalse(
            StatusStore.isStale(apple, in: decoded),
            "a live agent beside a dead one keeps its verdict"
        )
    }

    func testAFreshLightIsNotStaleJustBecauseTheFileIsOld() throws {
        // The reverse of the bug: after an `--only git` pass the file can be older than the
        // light that just ran, if another light was kept from an earlier run.
        let decoded = try status(gitCheckedHoursAgo: 0.2, fileAgeHours: 48)
        let git = try XCTUnwrap(decoded.lights.first { $0.key == "git" })
        XCTAssertFalse(StatusStore.isStale(git, in: decoded))
    }

    func testALightWithNoStampOfItsOwnFallsBackToTheFile() throws {
        // A status.json written before `checked_utc` existed: the file's age is all there is.
        let old = try status(gitCheckedHoursAgo: nil, fileAgeHours: 48)
        let git = try XCTUnwrap(old.lights.first { $0.key == "git" })
        XCTAssertTrue(StatusStore.isStale(git, in: old))
        let fresh = try status(gitCheckedHoursAgo: nil, fileAgeHours: 0.1)
        let stillGit = try XCTUnwrap(fresh.lights.first { $0.key == "git" })
        XCTAssertFalse(StatusStore.isStale(stillGit, in: fresh))
    }

    func testAnUnparsableStampIsStaleRatherThanCurrent() throws {
        let json = """
        {"schema":1,"generated_utc":"not a date","duration_seconds":1.0,"all_pass":true,
         "lights":[{"key":"git","label":"Git","passed":true,"summary":"s","details":[],
                    "checked_utc":"last Tuesday"}]}
        """
        let decoded = try JSONDecoder().decode(Status.self, from: Data(json.utf8))
        XCTAssertTrue(StatusStore.isStale(decoded.lights[0], in: decoded))
    }
}

/// A light says why it is failing in keys, not only in prose.
final class LightFailureDecodingTests: XCTestCase {
    private func light(_ failures: String) throws -> Light {
        let json = """
        {"schema":1,"generated_utc":"2026-09-18T03:00:00Z","duration_seconds":1.0,
         "all_pass":false,
         "lights":[{"key":"thirdparty","label":"Third-party","passed":false,
                    "summary":"2 update(s) available","details":[],"failures":[\(failures)]}]}
        """
        return try JSONDecoder().decode(Status.self, from: Data(json.utf8)).lights[0]
    }

    func testAReasonCarriesItsKeyAndTheCategoryThatClosesIt() throws {
        let decoded = try light(
            """
            {"reason":"updates_available","text":"2 update(s) available",
             "category":"autopkg-updates","count":2}
            """
        )
        XCTAssertEqual(decoded.failures?.first?.reason, "updates_available")
        XCTAssertEqual(decoded.failures?.first?.category, "autopkg-updates")
        XCTAssertEqual(decoded.failures?.first?.count, 2)
    }

    func testAReasonNothingClosesHasAnEmptyCategory() throws {
        // The one the menu calls out: no row exists for it, so clicking through finds nothing.
        let decoded = try light(
            """
            {"reason":"nothing_verified","text":"nothing verified","category":"","count":0}
            """
        )
        XCTAssertEqual(decoded.failures?.first?.category, "")
    }

    func testAStatusWrittenBeforeReasonsExistedStillDecodes() throws {
        // Optional for the same reason `checked_utc` is: a throwing decode here would blank
        // all three squares over a field an older daemon never wrote.
        let json = """
        {"schema":1,"generated_utc":"2026-09-18T03:00:00Z","duration_seconds":1.0,
         "all_pass":false,
         "lights":[{"key":"git","label":"Git","passed":false,"summary":"s","details":[]}]}
        """
        let decoded = try JSONDecoder().decode(Status.self, from: Data(json.utf8))
        XCTAssertNil(decoded.lights[0].failures)
    }
}

/// What a re-check does to a light that could not say why it was failing.
///
/// Two paths, and only this one leaves the verdict where it was: a status.json with no
/// structured reasons has nothing to reconcile against, so the verdict is marked superseded
/// and the square goes unknown. A light that names its reasons is promoted or left failing on
/// the strength of those reasons - covered on the daemon side, where the reconciliation lives.
final class RetiredVerdictTests: XCTestCase {

    private func status(superseded: Bool) throws -> Status {
        let retirement = superseded
            ? """
            ,"verdict_superseded":{"category":"cli-tools","at":"2026-09-16T04:00:00Z",
             "note":"last blocking finding cleared by a re-check; re-scan to confirm"}
            """
            : ""
        let json = """
        {"schema":1,"generated_utc":"2026-09-16T03:00:00Z","duration_seconds":1.0,
         "all_pass":false,
         "lights":[{"key":"thirdparty","label":"Third-party apps","passed":false,
                    "summary":"2 CLI tool(s) behind upstream","details":[]\(retirement)}]}
        """
        return try JSONDecoder().decode(Status.self, from: Data(json.utf8))
    }

    func testARetiredVerdictDrawsAsUnknownRatherThanFailing() throws {
        let light = try status(superseded: true).lights[0]
        XCTAssertEqual(light.state, .unknown, "the square must stop reading as failing")
        XCTAssertFalse(light.passed, "and the last measurement is kept, not overwritten")
    }

    func testARetiredVerdictNeverReadsAsPassing() throws {
        // The whole point: a light can fail for causes that never become rows, so nothing here
        // may turn an empty finding list into a green square.
        let light = try status(superseded: true).lights[0]
        XCTAssertNotEqual(light.state, .pass)
    }

    func testAnOrdinaryFailureIsUntouched() throws {
        XCTAssertEqual(try status(superseded: false).lights[0].state, .fail)
    }

    func testTheRetirementCarriesItsReason() throws {
        let light = try status(superseded: true).lights[0]
        XCTAssertEqual(light.verdictSuperseded?.category, "cli-tools")
        XCTAssertTrue(light.verdictSuperseded?.note.contains("re-scan") ?? false)
    }

    func testAStatusWithoutTheFieldStillDecodes() throws {
        // Compatibility: an older daemon writes no such key, and a throwing decode here would
        // blank all three squares over a field that is meant to be optional.
        XCTAssertNil(try status(superseded: false).lights[0].verdictSuperseded)
    }
}

final class LightStateTests: XCTestCase {
    func testEveryStateHasASpokenDescription() {
        // VoiceOver must never be left describing a color.
        for state in [LightState.pass, .fail, .unknown] {
            XCTAssertFalse(state.spokenDescription.isEmpty)
        }
        XCTAssertEqual(LightState.pass.spokenDescription, "passing")
        XCTAssertEqual(LightState.fail.spokenDescription, "failing")
        XCTAssertEqual(LightState.unknown.spokenDescription, "unknown")
    }
}

final class ResolutionDecodingTests: XCTestCase {
    /// Every key `make_resolution` in resolutions.py writes. The Python suite asserts the same
    /// set from its side, so a field renamed on one side fails on both rather than silently
    /// emptying the window — `ResolutionReport.load` swallows decode errors with `try?`.
    private let fullRow = """
    {"schema":2,"generated_utc":"2026-08-28T00:00:00Z","resolutions":[
      {"category":"unused-apps","title":"6 apps","detail":"d","count":6,
       "command":"","command_note":"n","spends_credentials":false,"privileged":false,
       "tier":3,"light":"thirdparty","items":[]}
    ]}
    """

    func testDecodesTheContractPythonWrites() throws {
        let report = try JSONDecoder().decode(ResolutionReport.self, from: Data(fullRow.utf8))
        XCTAssertEqual(report.resolutions.count, 1)
        XCTAssertEqual(report.resolutions[0].category, "unused-apps")
        XCTAssertTrue(report.resolutions[0].command.isEmpty, "a no-command row is valid")
        XCTAssertEqual(report.resolutions[0].caution, "", "neither flag set means no caution")
    }

    func testCautionTextReflectsBothFlags() throws {
        for (credential, privileged, expected) in [
            (false, false, ""),
            (true, false, "uses a credential"),
            (false, true, "needs sudo"),
            (true, true, "credential + sudo"),
        ] {
            let json = fullRow
                .replacingOccurrences(of: "\"spends_credentials\":false",
                                      with: "\"spends_credentials\":\(credential)")
                .replacingOccurrences(of: "\"privileged\":false",
                                      with: "\"privileged\":\(privileged)")
            let report = try JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
            XCTAssertEqual(report.resolutions[0].caution, expected)
        }
    }

    func testAnUnknownFieldIsIgnoredRatherThanFatal() throws {
        // Forward compatibility: the daemon may ship a new field before the app knows it.
        let json = fullRow.replacingOccurrences(
            of: "\"privileged\":false", with: "\"privileged\":false,\"future_field\":42"
        )
        XCTAssertNoThrow(try JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8)))
    }

    func testLoadOrdersCheapestWorkFirst() throws {
        // The window renders the array as given, so this order is the affordance.
        let json = """
        {"schema":2,"generated_utc":"2026-08-28T00:00:00Z","resolutions":[
          {"category":"c","title":"needs thought","detail":"d","count":99,"command":"",
           "command_note":"","spends_credentials":false,"privileged":false,"tier":4,"light":"git","items":[]},
          {"category":"a","title":"one command","detail":"d","count":1,"command":"",
           "command_note":"","spends_credentials":false,"privileged":false,"tier":1,"light":"apple","items":[]},
          {"category":"b","title":"per item","detail":"d","count":50,"command":"",
           "command_note":"","spends_credentials":false,"privileged":false,"tier":3,"light":"git","items":[]}
        ]}
        """
        let report = try JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
        XCTAssertEqual(report.sortedByEffort().resolutions.map(\.tier), [1, 3, 4])
    }

    /// A schema 1 report was written by a build whose removal commands could lose work, so none
    /// of its rows, and none of their commands, is shown before the daemon writes a fresh one.
    func testAReportFromAnOlderBuildIsNotRead() {
        let older = fullRow.replacingOccurrences(of: "\"schema\":2", with: "\"schema\":1")
        XCTAssertNotNil(ResolutionReport.decode(Data(fullRow.utf8)))
        XCTAssertNil(ResolutionReport.decode(Data(older.utf8)))
    }

    func testAMissingRequiredFieldFailsLoudlyHere() {
        // Documents the current strictness on purpose: `load()` uses `try?`, so a dropped field
        // shows an empty window with no error. This test is where that would be caught instead.
        let json = fullRow.replacingOccurrences(of: "\"privileged\":false", with: "\"x\":0")
        XCTAssertThrowsError(try JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8)))
    }
}

final class TypographyTests: XCTestCase {
    func testNoStyleCollapsesToAnUnreadableSize() {
        // The bug this guards: every window used to pass literal 10/11/12pt sizes.
        XCTAssertGreaterThanOrEqual(Typography.body.pointSize, 11)
        XCTAssertGreaterThanOrEqual(Typography.secondary.pointSize, 10)
        XCTAssertGreaterThanOrEqual(Typography.heading.pointSize, Typography.body.pointSize)
    }

    func testMonospacedTracksTheStyleItMatches() {
        XCTAssertEqual(Typography.mono.pointSize, Typography.body.pointSize)
        XCTAssertEqual(Typography.monoSecondary.pointSize, Typography.secondary.pointSize)
    }

    func testRowHeightLeavesRoomForDescenders() {
        // 22pt clipped once the font grew; the row must always exceed the glyph box.
        XCTAssertGreaterThan(Typography.rowHeight, Typography.body.boundingRectForFont.height)
    }
}

final class StatusIndicatorImageTests: XCTestCase {
    func testRendersAtMenubarHeightInBothOrientations() {
        for orientation in [IconOrientation.horizontal, .vertical] {
            let image = StatusIndicatorImage.make(
                states: [.pass, .fail, .unknown], orientation: orientation
            )
            XCTAssertGreaterThan(image.size.width, 0)
            XCTAssertGreaterThan(image.size.height, 0)
            XCTAssertLessThanOrEqual(image.size.height, 22, "must fit the 22pt menu bar")
        }
    }

    func testHorizontalIsWiderThanTallAndVerticalTheReverse() {
        let across = StatusIndicatorImage.make(states: [.pass, .pass, .pass], orientation: .horizontal)
        let down = StatusIndicatorImage.make(states: [.pass, .pass, .pass], orientation: .vertical)
        XCTAssertGreaterThan(across.size.width, down.size.width)
    }
}

/// The outline is what makes this window readable, so its grouping and its one-liner escaping
/// are both worth pinning.
final class OutlineTests: XCTestCase {
    private func resolution(
        category: String, light: String, command: String = "", items: [ResolutionItem] = [],
        blocksLight: Bool = true
    ) throws -> Resolution {
        let itemsJSON = items.map {
            "{\"name\":\"\($0.name)\",\"path\":\"\($0.path)\",\"command\":\"\($0.command)\"}"
        }.joined(separator: ",")
        let json = """
        {"category":"\(category)","title":"t","detail":"d","count":1,"command":"\(command)",
         "command_note":"n","spends_credentials":false,"privileged":false,"tier":3,
         "light":"\(light)","blocks_light":\(blocksLight),"items":[\(itemsJSON)]}
        """
        return try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    func testFindingsGroupUnderTheirLightInLightOrder() throws {
        let rows = [
            try resolution(category: "git-repos", light: "git"),
            try resolution(category: "autopkg-overrides", light: "thirdparty"),
            try resolution(category: "dependencies", light: "apple"),
        ]
        let tree = OutlineNode.tree(from: rows)
        let labels = tree.map(\.title)
        XCTAssertEqual(labels.count, 3)
        XCTAssertTrue(labels[0].hasPrefix("Apple"), "light order drives grouping")
        XCTAssertTrue(labels[1].hasPrefix("Git"))
        XCTAssertTrue(labels[2].hasPrefix("Third-party"))
    }

    func testALightWithNoFindingsIsNotShown() throws {
        let tree = OutlineNode.tree(from: [try resolution(category: "git-repos", light: "git")])
        XCTAssertEqual(tree.count, 1, "empty lights are dropped, not rendered empty")
    }

    func testAFindingHoldsOnlyItsItemsAndCarriesItsOwnAccount() throws {
        let row = try resolution(
            category: "c", light: "git",
            items: [ResolutionItem(name: "a", path: "/a", command: "x")]
        )
        let finding = OutlineNode.finding(row)
        XCTAssertEqual(finding.children.count, 1, "no About row: only the items")
        if case .item = finding.children[0] {} else { XCTFail("the only child should be the item") }
        let pane = PaneContent.of(finding, outlineShowsParent: true)
        XCTAssertEqual(pane.summary, finding.title + "\n\nd", "the heading leads with the detail")
        XCTAssertEqual(pane.more, "n", "the command note is under More")
    }

    /// The window draws no cell where one of these is empty, which is what lets the title grow
    /// into the space instead of being truncated beside two blank columns.
    func testStructuralRowsLeaveTheOtherTwoColumnsEmpty() throws {
        let row = try resolution(
            category: "c", light: "git",
            items: [ResolutionItem(name: "a", path: "/a", command: "x")]
        )
        let tree = OutlineNode.tree(from: [row])
        XCTAssertEqual(tree[0].path, "", "a light header has nowhere else to put its text")
        XCTAssertEqual(tree[0].command, "")
        let children = OutlineNode.finding(row).children
        XCTAssertEqual(children[0].path, "/a", "an item has a path and a command to show")
        XCTAssertEqual(children[0].command, "x")
    }

    func testAFindingWithAOneLinerStillFillsTheCommandColumn() throws {
        let row = try resolution(category: "c", light: "git", command: "autopkg repo-update all")
        XCTAssertEqual(OutlineNode.finding(row).command, "autopkg repo-update all")
    }

    /// One item means one command closes the finding, so its row offers it rather than saying no
    /// single command does; two or more keep the empty answer, since no one of them closes all.
    func testAFindingWithOneItemOffersThatItemsCommand() throws {
        let one = try resolution(
            category: "c", light: "thirdparty",
            items: [ResolutionItem(name: "ChatGPT", path: "/a", command: "autopkg run x.install")]
        )
        XCTAssertEqual(OutlineNode.finding(one).command, "autopkg run x.install")
        let two = try resolution(category: "c", light: "thirdparty", items: [
            ResolutionItem(name: "a", path: "/a", command: "autopkg run a.install"),
            ResolutionItem(name: "b", path: "/b", command: "autopkg run b.install"),
        ])
        XCTAssertEqual(OutlineNode.finding(two).command, "")
        let commandless = try resolution(
            category: "c", light: "thirdparty",
            items: [ResolutionItem(name: "a", path: "/a", command: "")]
        )
        XCTAssertEqual(OutlineNode.finding(commandless).command, "", "nothing to offer")
    }

    /// A heading whose items each carry a command points at them rather than saying none fixes it.
    func testAHeadingOverItemsWithCommandsPointsAtThem() throws {
        let two = try resolution(category: "c", light: "thirdparty", items: [
            ResolutionItem(name: "a", path: "/a", command: "autopkg run a.install"),
            ResolutionItem(name: "b", path: "/b", command: "autopkg run b.install"),
        ])
        XCTAssertEqual(
            ResolutionWindow.headingCommandLine(two, OutlineNode.finding(two).command),
            "Each of the 2 items below has its own command."
        )
        let commandless = try resolution(
            category: "c", light: "thirdparty", items: [ResolutionItem(name: "a", path: "/a", command: "")]
        )
        XCTAssertEqual(
            ResolutionWindow.headingCommandLine(commandless, ""), "No single command fixes this one."
        )
    }

    func testItemFallsBackToTheFindingCommandWhenItHasNoneOfItsOwn() throws {
        let row = try resolution(
            category: "c", light: "git", command: "parent-cmd",
            items: [ResolutionItem(name: "a", path: "/a", command: "")]
        )
        guard case .item = OutlineNode.finding(row).children[0] else { return XCTFail("shape") }
        XCTAssertEqual(OutlineNode.finding(row).children[0].command, "parent-cmd")
    }

    func testMultiLineCommandsCollapseToOneLine() {
        // A wrapped shell command must stay on one row rather than truncating at the first break.
        let collapsed = OutlineNode.singleLine("autopkg repo-add one \\\n    two   three")
        XCTAssertFalse(collapsed.contains("\n"))
        XCTAssertEqual(collapsed, "autopkg repo-add one two three")
    }

    func testLightRowsAreNotSelectable() throws {
        let tree = OutlineNode.tree(from: [try resolution(category: "git-repos", light: "git")])
        if case .light = tree[0] {} else { XCTFail("top level should be a light") }
    }
}

@MainActor
final class MenuPresentationTests: XCTestCase {
    func testRelativeAgeReadsAsElapsedTimeNotAnISOStamp() {
        let formatter = ISO8601DateFormatter()
        let now = Date()
        XCTAssertEqual(
            AppDelegate.relativeAge(from: formatter.string(from: now.addingTimeInterval(-30))),
            "just now"
        )
        XCTAssertEqual(
            AppDelegate.relativeAge(from: formatter.string(from: now.addingTimeInterval(-600))),
            "10m ago"
        )
        XCTAssertEqual(
            AppDelegate.relativeAge(from: formatter.string(from: now.addingTimeInterval(-7200))),
            "2h ago"
        )
        XCTAssertEqual(
            AppDelegate.relativeAge(from: formatter.string(from: now.addingTimeInterval(-259_200))),
            "3d ago"
        )
    }

    func testAnUnparsableStampIsShownRatherThanDiscarded() {
        // Losing the value entirely would be worse than showing something unfriendly.
        XCTAssertEqual(AppDelegate.relativeAge(from: "not-a-date"), "not-a-date")
    }
}

/// What a running check says about how much is left.
///
/// A pulsing square says *something is happening* and nothing else, and on this machine light 3
/// spent ninety-seven seconds inside one loop with no output at all — which from outside is
/// indistinguishable from a hang. The count is nice-to-have and never evidence: a missing file,
/// an old one or a stage with no work in it all render as no note rather than as a number.
@MainActor
final class CheckProgressTests: XCTestCase {
    private func progress(
        done: Int, total: Int, stage: String = "upstream versions", secondsAgo: TimeInterval = 5
    ) -> CheckProgress {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return CheckProgress(
            light: "thirdparty",
            stage: stage,
            done: done,
            total: total,
            generatedUTC: formatter.string(from: Date().addingTimeInterval(-secondsAgo))
        )
    }

    func testTheNoteCountsFinishedWorkAgainstTheTotal() {
        XCTAssertEqual(progress(done: 7, total: 18).note, "7 of 18 upstream versions")
    }

    func testAStageWithNoWorkInItSaysNothing() {
        // "0 of 0" reads as a stall at exactly the moment somebody is checking for one.
        XCTAssertNil(progress(done: 0, total: 0).note)
    }

    func testACountFromAKilledProcessIsNotFresh() {
        // The file outlives the process. Matches progress.FRESH_SECONDS on the daemon side.
        XCTAssertFalse(progress(done: 4, total: 18, secondsAgo: 600).isFresh)
        XCTAssertTrue(progress(done: 4, total: 18).isFresh)
    }

    func testAnUnparsableStampIsNotFresh() {
        let unparsable = CheckProgress(
            light: "thirdparty", stage: "recipe checks", done: 1, total: 7, generatedUTC: "soon"
        )
        XCTAssertFalse(unparsable.isFresh)
    }

    func testTheRescanRowNamesTheWorkWhileItRuns() {
        XCTAssertEqual(
            AppDelegate.rescanTitle(label: "Third-party", busy: true, progress: "7 of 18 upstream versions"),
            "Checking Third-party now — 7 of 18 upstream versions"
        )
    }

    func testARunThatHasNotReportedYetOmitsTheCountRatherThanFakingIt() {
        XCTAssertEqual(
            AppDelegate.rescanTitle(label: "Third-party", busy: true, progress: nil),
            "Checking Third-party now…"
        )
    }

    func testAnIdleLightOffersTheScanInstead() {
        XCTAssertEqual(
            AppDelegate.rescanTitle(label: "Git", busy: false, progress: "3 of 84 repos"),
            "Re-scan Git only"
        )
    }
}

/// Which commands the window will offer to open. The rule is narrow on purpose: this window
/// executes nothing, and opening a link is navigation rather than execution — so a shell command
/// must never acquire a one-click affordance, however convenient that would be.
final class OpenableCommandTests: XCTestCase {
    @MainActor
    func testAppStoreLinksAreOpenable() {
        let url = ResolutionWindow.openableURL(from: "macappstore://apps.apple.com/app/id361309726")
        XCTAssertEqual(url?.scheme, "macappstore")
    }

    @MainActor
    func testAnOpenPrefixedLinkIsStillOpenable() {
        // The row has `open <url>` so the copied line works at a prompt; the button has to
        // see through that to the URL, or the fix for the terminal breaks the click.
        let url = ResolutionWindow.openableURL(from: "open macappstore://apps.apple.com/app/id1")
        XCTAssertEqual(url?.scheme, "macappstore")
    }

    @MainActor
    func testTheOpenExceptionIsExactRatherThanAPrefixMatch() {
        for command in [
            "open -a 'App Store' macappstore://showUpdatesPage",
            "open https://example.com https://other.example",
            "opensesame https://example.com",
            "sudo open https://example.com",
        ] {
            XCTAssertNil(
                ResolutionWindow.openableURL(from: command),
                "\(command) is a shell line, not a link"
            )
        }
    }

    @MainActor
    func testHttpLinksAreOpenable() {
        XCTAssertNotNil(ResolutionWindow.openableURL(from: "https://apps.apple.com/app/id1"))
    }

    @MainActor
    func testShellCommandsAreNot() {
        for command in [
            "autopkg repo-add faumac-recipes",
            "git -C <repo> pull --ff-only",
            "open -a 'App Store' macappstore://showUpdatesPage",
            "claude update",
        ] {
            XCTAssertNil(
                ResolutionWindow.openableURL(from: command),
                "\(command) must not get a one-click button"
            )
        }
    }

    @MainActor
    func testAUrlBuriedInALongerCommandIsNot() {
        // The rest of that line is doing something too, so opening only the URL would be a
        // different action than the command describes.
        XCTAssertNil(ResolutionWindow.openableURL(from: "curl -s https://example.com | jq ."))
    }

    @MainActor
    func testEmptyAndWhitespaceAreNot() {
        XCTAssertNil(ResolutionWindow.openableURL(from: ""))
        XCTAssertNil(ResolutionWindow.openableURL(from: "   "))
    }

    @MainActor
    func testAnUnknownSchemeIsNot() {
        XCTAssertNil(ResolutionWindow.openableURL(from: "file:///etc/passwd"))
        XCTAssertNil(ResolutionWindow.openableURL(from: "ssh://host/repo"))
    }

    /// The Apple updates row's command, verbatim from `SOFTWARE_UPDATE_URL` in resolutions.py.
    static let softwareUpdate =
        "open x-apple.systempreferences:com.apple.Software-Update-Settings.extension"

    @MainActor
    func testTheSoftwareUpdateRowIsOpenable() {
        let url = ResolutionWindow.openableURL(from: Self.softwareUpdate)
        XCTAssertEqual(url?.scheme, "x-apple.systempreferences")
        XCTAssertEqual(url.map(ResolutionWindow.openTitle(for:)), "Open Software Update")
    }

    @MainActor
    func testAQuotedSettingsURLGetsNoButton() {
        // Why the daemon leaves the argument unquoted: quotes are part of the word this method
        // sees, and a word starting with one is not a URL.
        let quoted = Self.softwareUpdate.replacingOccurrences(of: "open ", with: "open \"") + "\""
        XCTAssertTrue(quoted.hasSuffix(".extension\""), quoted)
        XCTAssertNil(ResolutionWindow.openableURL(from: quoted))
    }

    @MainActor
    func testTheOpenTitleNamesWhereTheClickLands() throws {
        let titles = try [
            "macappstore://showUpdatesPage",
            "x-apple.systempreferences:com.apple.Software-Update-Settings.extension",
            "x-apple.systempreferences:com.apple.Network-Settings.extension",
            "https://apps.apple.com/app/id1",
        ].map { try ResolutionWindow.openTitle(for: XCTUnwrap(URL(string: $0))) }
        XCTAssertEqual(titles, [
            "Open in App Store", "Open Software Update", "Open System Settings", "Open Link",
        ])
    }
}

/// Decision 9 lets the window list work no light fails over, so the window has to distinguish
/// the two. Without it, a red light beside a long list reads as though every row caused it.
final class OptionalWorkTests: XCTestCase {
    private func row(blocking: Bool) throws -> Resolution {
        let json = """
        {"category":"autopkg-recipes","title":"4 app(s) matched no recipe","detail":"d",
         "count":4,"command":"","command_note":"","spends_credentials":false,
         "privileged":false,"tier":4,"light":"thirdparty","blocks_light":\(blocking),"items":[]}
        """
        return try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    func testABlockingFindingIsMarkedFilledAndNotQualified() throws {
        let title = OutlineNode.finding(try row(blocking: true)).title
        XCTAssertTrue(title.hasPrefix("\u{25A0}"), "blocking rows lead with the filled marker")
        XCTAssertFalse(title.contains("optional"))
    }

    func testAnOptionalFindingIsMarkedLightAndSaysSoInWords() throws {
        let title = OutlineNode.finding(try row(blocking: false)).title
        XCTAssertTrue(title.hasPrefix("\u{25AB}"), "optional rows lead with the light marker")
        XCTAssertTrue(title.hasSuffix("— optional"), "the words convey it for a screen reader")
    }

    func testTheFlagReachesEveryDescendantSoChildRowsDimTogether() throws {
        let finding = OutlineNode.finding(try row(blocking: false))
        XCTAssertEqual(finding.blocksLight, false)
        for child in finding.children {
            XCTAssertEqual(child.blocksLight, false, "a child of optional work is optional too")
        }
    }

    func testALightHeaderIsNeitherBlockingNorOptional() throws {
        let tree = OutlineNode.tree(from: [try row(blocking: false)])
        XCTAssertNil(tree.first?.blocksLight, "the header is structure, not a finding")
    }
}

extension OptionalWorkTests {
    /// The app and daemon ship together, but a launchd agent can be running a previous copy.
    func testAFileFromAnOlderDaemonStillDecodesAndReadsAsBlocking() throws {
        let json = """
        {"category":"git-repos","title":"t","detail":"d","count":1,"command":"",
         "command_note":"","spends_credentials":false,"privileged":false,"tier":3,
         "light":"git","items":[]}
        """
        let decoded = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
        XCTAssertTrue(decoded.blocksLight, "absent must not silently relabel work as optional")
    }
}

/// The sidebar answers a question the tree cannot: "is this category fine?" — where the answer is
/// often "yes, nothing here", which a tree can only express by omission.
final class SidebarTests: XCTestCase {
    private func resolution(
        category: String, blocking: Bool, count: Int = 1, actionable: Bool = true
    ) throws -> Resolution {
        let json = """
        {"category":"\(category)","title":"t","detail":"d","count":\(count),"command":"",
         "command_note":"","spends_credentials":false,"privileged":false,"tier":3,
         "light":"thirdparty","blocks_light":\(blocking),"items":[],"actionable":\(actionable)}
        """
        return try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
    }

    private func verification(category: String, count: Int) throws -> Verification {
        let json = """
        {"category":"\(category)","title":"t","count":\(count),"detail":"d","items":[]}
        """
        return try JSONDecoder().decode(Verification.self, from: Data(json.utf8))
    }

    func testABlockingFindingOutranksEverythingElseInItsCategory() throws {
        let verdict = SidebarModel.verdict(
            for: .cliTools,
            [try resolution(category: "cli-tools", blocking: true, count: 3)],
            [try verification(category: "cli-tools", count: 9)]
        )
        guard case .blocking(let count) = verdict else {
            return XCTFail("expected blocking, got \(verdict)")
        }
        XCTAssertEqual(count, 3)
    }

    func testAFindingWithNothingToDoIsNotCountedAsOptionalWork() throws {
        // Measured 2026-11-04: "App Store - 6 optional" while three of the six were updates
        // Apple was not offering. Those are listed, and the button says there is nothing to do.
        let waiting = try resolution(category: "mac-app-store", blocking: false, count: 3,
                                     actionable: false)
        guard case .waiting(3) = SidebarModel.verdict(for: .macAppStore, [waiting], []) else {
            return XCTFail("nothing to do now is neither optional work nor examined-and-clean")
        }
        let evidence = try verification(category: "mac-app-store", count: 9)
        guard case .waiting(3) = SidebarModel.verdict(for: .macAppStore, [waiting], [evidence])
        else {
            return XCTFail("confirmed items beside a waiting finding must not read as all fine")
        }
        let cleanup = try resolution(category: "mac-app-store", blocking: false, count: 3)
        guard case .optional(let count) = SidebarModel.verdict(
            for: .macAppStore, [waiting, cleanup], []
        ) else {
            return XCTFail("the actionable finding still counts")
        }
        XCTAssertEqual(count, 3)
    }

    func testAnUnreadDownloadWithARunToHandOverIsOptionalNotWaiting() throws {
        // The daemon's row for recipe downloads whose version was not read: it never blocks
        // (rule 2), and is actionable where an item hands over `autopkg run -v`.
        let unread = try resolution(category: "autopkg-updates", blocking: false, count: 3)
        guard case .optional(3) = SidebarModel.verdict(for: .autopkgUpdates, [unread], []) else {
            return XCTFail("a run that can install the release is work, not waiting")
        }
    }

    func testALightHeadingCountsOnlyWork() throws {
        let waiting = try resolution(category: "mac-app-store", blocking: false, count: 3,
                                     actionable: false)
        let cleanup = try resolution(category: "mac-app-store", blocking: false, count: 3)
        let failing = try resolution(category: "mac-app-store", blocking: true, count: 2)
        XCTAssertEqual(OutlineNode.workSummary([waiting]), "nothing to do")
        XCTAssertEqual(OutlineNode.workSummary([waiting, cleanup]), "3 optional")
        XCTAssertEqual(OutlineNode.workSummary([failing, waiting, cleanup]), "2 to fix, 3 optional")
        XCTAssertEqual(OutlineNode.workSummary([failing]), "2 to fix")
    }

    func testAFailingFindingIsAlwaysActionable() throws {
        // Rule 1: a light fails only with a remedy, so a report saying otherwise is ignored.
        XCTAssertTrue(try resolution(category: "mac-app-store", blocking: true,
                                     actionable: false).actionable)
    }

    func testOptionalFindingsReadAsOptionalRatherThanFine() throws {
        let verdict = SidebarModel.verdict(
            for: .cliTools, [try resolution(category: "cli-tools", blocking: false, count: 2)], []
        )
        guard case .optional = verdict else {
            return XCTFail("optional work must not read as fine")
        }
    }

    func testACategoryWithOnlyConfirmationsReadsAsFine() throws {
        let verdict = SidebarModel.verdict(
            for: .gitRepos, [], [try verification(category: "git-repos", count: 78)]
        )
        guard case .confirmed(let count) = verdict else { return XCTFail("expected confirmed") }
        XCTAssertEqual(count, 78)
    }

    func testAnExaminedCategoryWithNothingToReportReadsAsClean() {
        // The bug this replaced: every dependency passes on every run, and the column said
        // "nothing checked" — labeling the reassuring answer as ignorance.
        guard case .clean = SidebarModel.verdict(for: .dependencies, [], [], ["dependencies"])
        else {
            return XCTFail("examined and empty is good news, not an absence of news")
        }
    }

    func testACategoryNobodyExaminedSaysSoInstead() {
        // Pin currency is off by default, so this is the one case the words were right for.
        guard case .notChecked = SidebarModel.verdict(for: .terraform, [], [], ["dependencies"])
        else {
            return XCTFail("expected notChecked")
        }
    }

    func testAnAbsentCheckedListDoesNotClaimAnythingWasExamined() {
        // An older daemon writes no `checked` array. Assuming examination would invent good news.
        guard case .notChecked = SidebarModel.verdict(for: .dependencies, [], [], []) else {
            return XCTFail("no evidence of examination must not read as clean")
        }
    }

    func testOnlyTheUnexaminedRowIsDisabled() {
        // A clean row still jumps somewhere useful; an unexamined one has no target at all.
        let examined = [SidebarVerdict.clean, .confirmed(3), .waiting(1), .optional(1), .blocking(1)]
        for verdict in examined {
            XCTAssertNotEqual(verdict.summary, "not checked", "\(verdict) is examined")
        }
        XCTAssertEqual(SidebarVerdict.notChecked.summary, "not checked")
    }

    func testEveryCategoryAppearsExactlyOnceInLightThenRequirementOrder() {
        let sections = SidebarModel.sections(resolutions: [], verifications: [])
        XCTAssertEqual(
            sections.map(\.light),
            StatusStore.lightOrder + [SidebarCategory.prerequisite],
            "the menu's order, then requirements last — they are almost never acted on"
        )
        let placed = sections.flatMap { $0.rows.map(\.category) }
        // Every category but a manager's with no rows, which `appearsOnlyWithRows` leaves out.
        let always = SidebarCategory.allCases.filter { !$0.appearsOnlyWithRows }
        XCTAssertEqual(Set(placed).count, always.count, "every category is placed exactly once")
        XCTAssertEqual(placed.count, always.count, "and never twice")
    }

    func testDependenciesBelongToNoLight() {
        // Tools required by different lights, so filing the row under one picks arbitrarily.
        XCTAssertEqual(SidebarCategory.dependencies.light, SidebarCategory.prerequisite)
        for light in StatusStore.lightOrder {
            let rows = SidebarModel.sections(resolutions: [], verifications: [])
                .first { $0.light == light }?.rows.map(\.category) ?? []
            XCTAssertFalse(rows.contains(.dependencies), "\(light) does not own them")
        }
    }

    func testTheLabelDoesNotCollideWithTheRowAboutYourOwnBinaries() {
        // "Tooling" beside "CLI tools" read as two names for one thing; they are opposites —
        // what downtimer needs, versus what is installed on the machine it audits.
        XCTAssertEqual(SidebarCategory.dependencies.label, "Dependencies")
        XCTAssertNotEqual(
            SidebarCategory.dependencies.label, SidebarCategory.cliTools.label
        )
        XCTAssertFalse(SidebarCategory.dependencies.label.lowercased().contains("tool"))
    }

    func testTheAppleSectionOwnsTheOSAndStoreRows() {
        let sections = SidebarModel.sections(resolutions: [], verifications: [])
        let apple = sections.first { $0.light == "apple" }?.rows.map(\.category) ?? []
        XCTAssertTrue(apple.contains(.appleBundled), "macOS belongs to light 1")
        XCTAssertTrue(apple.contains(.macAppStore))
        XCTAssertTrue(apple.contains(.appleUpdates), "what Software Update offers is light 1's")
        XCTAssertFalse(apple.contains(.munkiManaged), "IT-managed apps are light 3's")
    }

    func testEveryVerdictCarriesWordsAndNotOnlyAnEmoji() {
        for verdict in [SidebarVerdict.blocking(1), .optional(1), .waiting(1), .confirmed(1),
                        .clean, .notChecked] {
            XCTAssertFalse(verdict.summary.isEmpty, "an emoji alone reaches no screen reader")
            XCTAssertFalse(verdict.emoji.isEmpty)
        }
    }

    func testTheJumpTargetPrefersAFindingOverAConfirmation() throws {
        let tree = OutlineNode.tree(
            from: [try resolution(category: "cli-tools", blocking: true)],
            verifications: [try verification(category: "cli-tools", count: 4)]
        )
        guard case .finding = SidebarModel.target(for: .cliTools, in: tree) else {
            return XCTFail("work comes before reassurance")
        }
    }

    func testConfirmedRowsAreMarkedSoTheStayCollapsed() throws {
        let tree = OutlineNode.tree(
            from: [], verifications: [try verification(category: "git-repos", count: 78)]
        )
        XCTAssertEqual(tree.count, 1)
        XCTAssertTrue(tree[0].isConfirmed, "the window skips these when expanding everything")
        XCTAssertNil(tree[0].blocksLight, "not work, so neither blocking nor optional")
    }
}

/// The window's own geometry, asserted arithmetically because a broken layout is only visible by
/// eye — and the way it broke was a control nobody could click.
final class ResolutionWindowGeometryTests: XCTestCase {
    /// Kept in step with the constraints by hand; the point is that the sum is checked at all.
    private let sidebarInset: CGFloat = 16
    private let gap: CGFloat = 14
    private let trailingInset: CGFloat = 16

    func testAWrappingLabelGrowsTallerWhenItIsNarrowed() {
        // At preferredMaxLayoutWidth 0 a wrapping NSTextField reports one line's height, which is
        // why the Re-check outcome showed one truncated line under the table at any width.
        let text = String(repeating: "Re-checked 16:19 - still open: installed versions re-read. ", count: 4)
        let label = WidthTrackingLabel(wrappingLabelWithString: text)
        label.maximumNumberOfLines = 4
        label.frame = NSRect(x: 0, y: 0, width: 900, height: 20)
        label.layout()
        let wide = label.intrinsicContentSize.height
        label.frame = NSRect(x: 0, y: 0, width: 240, height: 20)
        label.layout()
        XCTAssertEqual(label.preferredMaxLayoutWidth, 240)
        XCTAssertGreaterThan(label.intrinsicContentSize.height, wide)
    }

    @MainActor
    func testTheDefaultWidthFitsTheColumnsBesideTheSidebar() {
        // Measured on an outline built as the window builds it: the column widths alone left out
        // the inset style's padding and the space between columns, 66pt, and the window cut
        // *Command to copy* at its right edge on a VM on 2026-12-27.
        let table = NSOutlineView()
        table.style = .inset
        table.columnAutoresizingStyle = .noColumnAutoresizing
        for (index, width) in ResolutionWindowMetrics.columnWidths.enumerated() {
            let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("\(index)"))
            column.width = width
            table.addTableColumn(column)
        }
        table.outlineTableColumn = table.tableColumns.first
        let chrome = sidebarInset + ResolutionWindowMetrics.sidebarWidth + gap + trailingInset
        let scroll = NSScrollView(frame: NSRect(
            x: 0, y: 0, width: ResolutionWindowMetrics.defaultContentWidth - chrome, height: 300
        ))
        scroll.borderType = .bezelBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.documentView = table
        table.tile()
        XCTAssertLessThanOrEqual(
            table.frame.width, scroll.contentView.frame.width,
            "the table would be clipped at the default size"
        )
    }

    func testTheMinimumWidthLeavesRoomForTheButtonRow() {
        // Five buttons and four gaps. The table may scroll; the buttons may not, because a
        // control nobody can reach is worse than a column nobody can read.
        let buttons: CGFloat = 4 * 120 + 80 + 4 * 10
        let chrome = sidebarInset + ResolutionWindowMetrics.sidebarWidth + gap + trailingInset
        XCTAssertGreaterThanOrEqual(
            ResolutionWindowMetrics.minimumContentWidth, buttons + chrome,
            "the trailing button would be unreachable at the minimum size"
        )
    }

    @MainActor
    func testTheMeasuredButtonRowFitsAtTheMinimumWidth() {
        // Measured rather than estimated, with each button at the widest title it can show. The
        // open button's constraint stops it short of *Repositories…* whether or not that is
        // shown, so all four count on every row.
        func widest(_ titles: [String]) -> CGFloat {
            titles.map { NSButton(title: $0, target: nil, action: nil).intrinsicContentSize.width }
                .max() ?? 0
        }
        let copy = widest([
            CopyCommandButton.plainTitle, CopyCommandButton.updateTitle,
            CopyCommandButton.installEarlyTitle, "Copied",
        ])
        let recheck = widest(["Re-check This", "Checking…"])
        let open = widest([
            "Open Link", "Open in App Store", "Open Settings…",
            RepoRowButton.revealTitle, RepoRowButton.openTitle, PathRowButton.openAppTitle,
            PathRowButton.removeTitle, PathRowButton.removeTitlePlural, PathRowButton.retrustTitle,
            // The batch button takes the open button's slot on a finding.
            BatchCommandButton.title,
        ])
        // *Open App* beside the remove button holds its place hidden or not, as `open` does.
        let launch = widest([PathRowButton.openAppTitle])
        let repositories = widest([
            "Repositories…", "Copy Full Removal", "Verify Folder", "Verify Again", "Copied",
        ])
        let row = copy + recheck + open + launch + repositories + 4 * 10
        let chrome = sidebarInset + ResolutionWindowMetrics.sidebarWidth + gap + trailingInset
        let available = ResolutionWindowMetrics.minimumContentWidth - chrome
        XCTAssertLessThanOrEqual(
            row, available,
            "\(copy) + \(recheck) + \(open) + \(launch) + \(repositories) + 40 = \(row)pt of "
                + "\(available)pt"
        )
    }

    func testTheSidebarIsNarrowEnoughToBeChrome() {
        // It is navigation, not content: it must not take a meaningful share of the window.
        XCTAssertLessThan(
            ResolutionWindowMetrics.sidebarWidth,
            ResolutionWindowMetrics.minimumContentWidth / 4
        )
    }
}

extension SidebarTests {
    func testARowWithAPathCanBeRevealedAndAFindingOfSeveralCannot() throws {
        let json = """
        {"category":"git-repos","title":"t","detail":"d","count":2,"command":"",
         "command_note":"","spends_credentials":false,"privileged":false,"tier":3,
         "light":"git","blocks_light":true,
         "items":[{"name":"Mint","path":"/Users/x/GitHub/Mint","command":""},
                  {"name":"Rye","path":"/Users/x/GitHub/Rye","command":""}]}
        """
        let row = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
        let finding = OutlineNode.finding(row)
        XCTAssertNil(finding.revealPath, "a finding of several is a category, not a place")
        let item = finding.children.first { if case .item = $0 { return true } else { return false } }
        XCTAssertEqual(item?.revealPath, "/Users/x/GitHub/Mint")
    }

    /// A finding of one item stands for it, as its command already did: selecting the header
    /// offers the item's reveal and its *Copy Remove Command*, which the Packer row lacked.
    func testAFindingOfOneItemOffersThatItemsPathAndRemoval() throws {
        let json = """
        {"category":"cli-tools","title":"t","detail":"d","count":1,"command":"",
         "command_note":"","spends_credentials":false,"privileged":false,"tier":3,
         "light":"thirdparty","blocks_light":false,
         "items":[{"name":"packer 1.15.0 -> 1.16.3","path":"/usr/local/bin/packer",
                   "command":"autopkg make-override Packer.install",
                   "remove_command":"sudo rm /usr/local/bin/packer","remove_note":"n"}]}
        """
        let row = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
        let finding = OutlineNode.finding(row)
        XCTAssertEqual(finding.revealPath, "/usr/local/bin/packer")
        XCTAssertEqual(finding.removal?.command, "sudo rm /usr/local/bin/packer")
        XCTAssertEqual(finding.removal?.note, "n")
        XCTAssertEqual(finding.command, "autopkg make-override Packer.install")
        XCTAssertEqual(
            PathRowButton.kind(category: "cli-tools", path: "/usr/local/bin/packer",
                               removal: finding.removal),
            .removableTool(command: "sudo rm /usr/local/bin/packer", note: "n"))
    }

    /// An item's path is sometimes a name rather than a place - a recipe shortname, "no
    /// .download owner", a bundle id - and Finder would be asked to reveal it relative to
    /// wherever the app was launched. Only an absolute path is revealed or substituted.
    func testAnItemPathThatIsNotAFilesystemPathIsNotRevealed() throws {
        for path in ["Firefox.download", "no .download owner", "com.example.app", "~/x"] {
            let json = """
            {"category":"autopkg-recipes","title":"t","detail":"d","count":1,"command":"",
             "command_note":"","spends_credentials":false,"privileged":false,"tier":3,
             "light":"thirdparty","blocks_light":false,
             "items":[{"name":"n","path":"\(path)","command":""}]}
            """
            let row = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
            let item = OutlineNode.finding(row).children.first {
                if case .item = $0 { return true } else { return false }
            }
            XCTAssertNotNil(item)
            XCTAssertNil(item?.revealPath, "\(path) was offered to Finder")
            XCTAssertEqual(item?.path, path, "the Where column still shows it")
        }
    }

    func testAVerifiedItemIsRevealableToo() throws {
        let json = """
        {"category":"munki-managed","title":"t","count":1,"detail":"d",
         "items":[{"name":"Claude","path":"/Applications/Claude.app","command":""}]}
        """
        let group = try JSONDecoder().decode(Verification.self, from: Data(json.utf8))
        let child = OutlineNode.verified(group).children.first
        XCTAssertEqual(child?.revealPath, "/Applications/Claude.app")
    }

    func testFolderBackedCategoriesAskForTheFolderIcon() {
        for category in [SidebarCategory.gitRepos, .duplicateRepos, .autopkgRepos] {
            XCTAssertTrue(category.usesFolderIcon, "\(category) is about directories")
        }
        XCTAssertFalse(SidebarCategory.macAppStore.usesFolderIcon)
    }

    func testTheStoreAndOSRowsPointAtRealSystemApps() {
        // The icon is read from disk, so a wrong path means a silently missing icon.
        for category in [SidebarCategory.macAppStore, .appleBundled, .dependencies] {
            guard let path = category.iconPath else { return XCTFail("\(category) has no icon") }
            XCTAssertTrue(
                FileManager.default.fileExists(atPath: path), "\(category) points at \(path)"
            )
        }
    }
}

/// An NSRange counts UTF-16 units; `String.count` counts grapheme clusters. Every emoji here is
/// one grapheme spanning two units, so any range built from `.count` lands on a low surrogate and
/// splits the pair — which drew 🤷 as two replacement boxes.
final class SurrogateSafeStylingTests: XCTestCase {
    func testEveryVerdictEmojiIsASurrogatePair() {
        // If this ever stops being true the trap below changes shape, so it is worth asserting.
        for verdict in [SidebarVerdict.blocking(1), .optional(1), .waiting(1), .confirmed(1),
                        .clean, .notChecked] {
            XCTAssertEqual(verdict.emoji.count, 1, "one grapheme")
            XCTAssertEqual(verdict.emoji.utf16.count, 2, "two UTF-16 units: \(verdict.emoji)")
        }
    }

    func testTheVerdictRunKeepsItsEmojiIntact() {
        // The emoji must sit wholly inside one styled run, with both halves sharing a font.
        let row = Typography.menuVerdict(marker: "🤷", text: "5 optional", tint: .systemOrange)
        var range = NSRange()
        _ = row.attribute(.foregroundColor, at: 0, effectiveRange: &range)
        XCTAssertGreaterThanOrEqual(range.length, 2, "a run must not stop inside the pair")
    }

    func testAMarkerRunCoversWholeCharactersOnly() {
        for marker in ["🤷", "■", "◩"] {
            let row = Typography.menuVerdict(marker: marker, text: "x", tint: .systemTeal)
            var range = NSRange()
            _ = row.attribute(.foregroundColor, at: 0, effectiveRange: &range)
            XCTAssertEqual(
                range.length, marker.utf16.count,
                "the tinted run is exactly the marker, in UTF-16 units, for \(marker)"
            )
        }
    }
}

extension SidebarTests {
    func testBlockingIsSolidWorkToDoIsDashedAndTheRestAreUnoutlined() {
        // The outline's shape states the verdict with no color: a light fails over a solid one,
        // a dashed one is work that fails nothing, and the good-news rows stay quiet so the
        // column still answers "where is the work".
        XCTAssertEqual(SidebarVerdict.blocking(1).outline, .solid)
        XCTAssertEqual(SidebarVerdict.optional(1).outline, .dashed)
        XCTAssertNotNil(SidebarVerdict.blocking(1).stroke())
        XCTAssertNotNil(SidebarVerdict.optional(1).stroke())
        for verdict in [SidebarVerdict.waiting(1), .confirmed(1), .clean, .notChecked] {
            XCTAssertEqual(verdict.outline, .none)
            XCTAssertNil(verdict.stroke(), "\(verdict) is not where somebody should be sent")
        }
    }

    func testOnlyTheDashedOutlineHasADashPattern() {
        XCTAssertNil(SidebarOutline.solid.dashPattern)
        XCTAssertNil(SidebarOutline.none.dashPattern)
        XCTAssertEqual(SidebarOutline.dashed.dashPattern?.isEmpty, false)
    }

    func testWorkToDoKeepsItsShapeInEveryPalette() {
        // Monochrome is what Differentiate without color forces: the hue goes, the dash stays.
        for palette in [IndicatorPalette.accessible, .traffic, .monochrome] {
            XCTAssertEqual(SidebarVerdict.optional(1).outline, .dashed)
            XCTAssertNotNil(SidebarVerdict.optional(1).stroke(palette: palette))
            XCTAssertNotNil(SidebarVerdict.blocking(1).stroke(palette: palette))
        }
    }

    func testTheWorkRowsFollowTheMenubarPalette() {
        XCTAssertEqual(SidebarVerdict.workHue(.accessible), NSColor.systemOrange)
        XCTAssertEqual(SidebarVerdict.workHue(.traffic), NSColor.systemRed)
        XCTAssertEqual(SidebarVerdict.workHue(.monochrome), NSColor.labelColor)
    }

    func testTheBlockingFillIsDistinctFromEveryQuietRow() {
        // `bezelColor` was tried first and did nothing — the .inline bezel paints its own fill —
        // so the pill is drawn, and the fills have to actually differ.
        let blocking = SidebarVerdict.blocking(1).fill()
        for verdict in [SidebarVerdict.optional(1), .waiting(1), .confirmed(1), .clean,
                        .notChecked] {
            XCTAssertNotEqual(blocking, verdict.fill(), "\(verdict) must not look like a blocker")
        }
        // Work to do is tinted more faintly than a blocker, and still differs from the quiet rows.
        XCTAssertLessThan(
            SidebarVerdict.optional(1).fill().alphaComponent, blocking.alphaComponent
        )
        XCTAssertNotEqual(SidebarVerdict.optional(1).fill(), SidebarVerdict.clean.fill())
    }

    func testTheFillIsTranslucentSoTheLabelStaysLegible() {
        // A saturated orange needs dark text in light mode and light text in dark mode, and
        // hardcoding either makes the button unreadable for half of users.
        let alpha = SidebarVerdict.blocking(1).fill().alphaComponent
        XCTAssertLessThan(alpha, 0.5, "a solid fill would force a text color choice")
        XCTAssertGreaterThan(alpha, 0.2, "too faint to be the thing that draws the eye")
    }

    func testEmphasisIsCarriedByWeightAsWellAsColor() {
        // Decision 10: color is never the only carrier. Weight survives a wash nobody can see.
        XCTAssertTrue(SidebarVerdict.blocking(1).isEmphasized)
        for verdict in [SidebarVerdict.optional(1), .waiting(1), .confirmed(1), .clean,
                        .notChecked] {
            XCTAssertFalse(verdict.isEmphasized)
        }
    }

    func testABlockingRowStillSaysSoInWords() {
        // Wash, weight, emoji and words. Remove any three and the row still reports itself.
        XCTAssertEqual(SidebarVerdict.blocking(3).summary, "3 to fix")
        XCTAssertFalse(SidebarVerdict.blocking(3).emoji.isEmpty)
    }
}

extension SidebarTests {
    func testEveryCategoryExplainsWhatItCovers() {
        // The click has to answer "what does this mean" when the category is empty, which is
        // exactly when the daemon has written no finding to include the answer.
        for category in SidebarCategory.allCases {
            let text = category.explanation
            XCTAssertFalse(text.isEmpty, "\(category) has no explanation")
            XCTAssertGreaterThan(text.count, 60, "\(category)'s explanation is a label, not help")
        }
    }

    func testTheTwoRowsPeopleConfuseSaySoExplicitly() {
        // "Tooling" beside "CLI tools" was the original confusion; each now disowns the other.
        XCTAssertTrue(SidebarCategory.dependencies.explanation.contains("CLI tools"))
        XCTAssertTrue(
            SidebarCategory.inHouse.explanation.lowercased().contains("does not mean"),
            "in-house must disclaim the builder inference decision 24 forbids"
        )
    }

    func testEveryVerdictSaysWhyNoActionIsNeeded() {
        for verdict in [SidebarVerdict.blocking(2), .optional(2), .waiting(2), .confirmed(2),
                        .clean, .notChecked] {
            XCTAssertFalse(verdict.reasonNoActionIsNeeded.isEmpty, "\(verdict) is silent")
        }
    }

    func testCleanAndNotCheckedGiveDifferentReasons() {
        // The distinction is the whole point of having six verdicts rather than two.
        XCTAssertNotEqual(
            SidebarVerdict.clean.reasonNoActionIsNeeded,
            SidebarVerdict.notChecked.reasonNoActionIsNeeded
        )
        XCTAssertTrue(SidebarVerdict.notChecked.reasonNoActionIsNeeded.contains("Not examined"))
    }

    func testUnusedAppsExplainsThatRemovalNotPatchingEndsIt() {
        // The question that prompted this: what does "unused apps" actually mean?
        let text = SidebarCategory.unusedApps.explanation
        XCTAssertTrue(text.contains("idle threshold"))
        XCTAssertTrue(text.contains("uninstall"))
    }
}

extension OutlineTests {
    /// The window's re-check button answers a click, or says why it cannot — never neither.
    ///
    /// Both halves of this were live: the button stayed hidden after any sidebar click, because
    /// `describeCategory` hid it and only the *enabled* state was restored on selection; and on
    /// a row naming no single category the action fell through a guard silently, which reads as
    /// a broken feature rather than as one that does not apply here.
    private func sampleVerification() -> Verification {
        Verification(
            category: "apple-bundled", title: "2 app(s) Apple signs as system software",
            count: 2, detail: "", items: [ResolutionItem(name: "Safari", path: "/Applications", command: "")]
        )
    }

    func testAVerifiedRowNamesTheCategoryItWouldReDerive() {
        // Re-checking something the last pass called fine is how you confirm it still is.
        let group = sampleVerification()
        let node = OutlineNode.verified(group)
        guard case .verified(let decoded) = node else { return XCTFail("wrong case") }
        XCTAssertEqual(decoded.category, "apple-bundled")
    }

    func testAVerifiedItemCarriesItsParentJustAsAFindingsItemDoes() {
        let group = sampleVerification()
        let children = OutlineNode.verified(group).children
        XCTAssertEqual(children.count, 1)
        guard case .verifiedItem(_, let parent) = children[0] else { return XCTFail("wrong case") }
        XCTAssertEqual(parent.category, "apple-bundled",
                       "a verified item with no parent cannot be re-checked on its own")
    }

    func testALightStillNamesNoSingleCategory() {
        // Genuinely ambiguous rather than an oversight: a light groups several categories, so
        // the honest behavior is a disabled button with a reason, not an inert enabled one.
        let node = OutlineNode.light(key: "apple", label: "Apple", findings: [])
        if case .verified = node { XCTFail("a light is not a verification") }
        if case .finding = node { XCTFail("a light is not a finding") }
    }
}

extension OutlineTests {
    /// A finding that clears is struck through in place, never removed under the cursor.
    private func resolvedRow() -> OutlineNode {
        .resolved(title: "2 repo(s) behind", path: "/repos/x")
    }

    func testAResolvedRowKeepsItsTitleAndPath() {
        let node = resolvedRow()
        XCTAssertEqual(node.title, "2 repo(s) behind")
        XCTAssertEqual(node.path, "/repos/x")
    }

    func testAResolvedRowHasNoChildrenAndNoVerdict() {
        XCTAssertTrue(resolvedRow().children.isEmpty)
        // nil, not false: it fails no light either way, so "optional" would be a claim.
        XCTAssertNil(resolvedRow().blocksLight)
    }

    func testAResolvedRowIsNotFiledUnderConfirmed() {
        // The confirmed section means "checked and fine"; this means "was a finding, now gone".
        XCTAssertFalse(resolvedRow().isConfirmed)
    }

    func testAResolvedRowOffersNoCommand() {
        XCTAssertTrue(resolvedRow().command.isEmpty,
                      "there is nothing left to run against a finding that cleared")
    }
}

/// Every artifact the app reads refuses a schema it does not know, into the state it already
/// shows for a file it cannot read: an unknown format decoded as this one would render as an
/// empty, healthy report.
final class SchemaTests: XCTestCase {
    private static func status(schema: Int) -> Data {
        Data("""
        {"schema":\(schema),"generated_utc":"2026-11-24T00:00:00Z","duration_seconds":1,
         "all_pass":true,"lights":[]}
        """.utf8)
    }

    func testStatusOfAnotherSchemaIsAFailure() throws {
        if case .failure(let error) = StatusStore.decode(Self.status(schema: 1)) {
            return XCTFail("schema 1 refused: \(error)")
        }
        guard case .failure(let error) = StatusStore.decode(Self.status(schema: 2)) else {
            return XCTFail("schema 2 read as current")
        }
        XCTAssertEqual(error as? UnsupportedSchema, UnsupportedSchema(file: "status.json", found: 2))
    }

    func testAResolutionReportOfAnotherSchemaDoesNotDecode() {
        let json = #"{"schema":%d,"generated_utc":"2026-11-24T00:00:00Z","resolutions":[]}"#
        XCTAssertNotNil(ResolutionReport.decode(Data(String(format: json, 2).utf8)))
        XCTAssertNil(ResolutionReport.decode(Data(String(format: json, 3).utf8)))
    }

    func testAManifestOfAnotherSchemaDoesNotDecode() {
        let json = """
        {"schema":%d,"generated_utc":"2026-11-24T00:00:00Z","preferences_domain":"d",
         "preferences_backend":"b","tools":[]}
        """
        XCTAssertNotNil(DependencyManifest.decode(Data(String(format: json, 1).utf8)).manifest)
        XCTAssertEqual(
            DependencyManifest.decode(Data(String(format: json, 2).utf8)), .unsupportedSchema(2)
        )
    }

    func testAManifestThatIsNotThereIsMissingAndOneThatDoesNotDecodeIsUnreadable() {
        let nowhere = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("downtimer-absent-\(UUID().uuidString).json")
        XCTAssertEqual(DependencyManifest.load(from: nowhere), .missing)
        let torn = DependencyManifest.decode(Data("{\"schema\":1,\"tools\":[".utf8))
        XCTAssertEqual(torn, .unreadable("it is not a JSON object"))
        let toolless = DependencyManifest.decode(Data("{\"schema\":1}".utf8))
        XCTAssertEqual(toolless, .unreadable("its tools did not decode"))
        let schemaless = DependencyManifest.decode(Data("{\"tools\":[]}".utf8))
        XCTAssertEqual(schemaless, .unsupportedSchema(nil))
    }

    func testEveryWayOfNotHavingAManifestSaysWhichInOneLine() {
        let cases: [DependencyManifestLoad] = [
            .missing, .unsupportedSchema(2), .unsupportedSchema(nil),
            .unreadable("it is not a JSON object"),
        ]
        let messages = cases.compactMap(\.message)
        XCTAssertEqual(messages.count, cases.count, "every case has a message")
        XCTAssertEqual(Set(messages).count, cases.count, "no two causes read the same")
        for message in messages {
            XCTAssertFalse(message.contains("\n"), message)
            XCTAssertTrue(message.contains("dependencies.json"), message)
        }
        let missing = DependencyManifestLoad.missing.message ?? ""
        XCTAssertTrue(missing.hasPrefix("No dependencies.json yet."), missing)
    }

    func testASeenStoreOfAnotherSchemaReadsAsNothingSeen() {
        let json = #"{"schema":%d,"recorded_utc":"2026-11-24T00:00:00Z","seen":["a"]}"#
        XCTAssertEqual(SeenFindings.decode(Data(String(format: json, 1).utf8)), ["a"])
        XCTAssertEqual(SeenFindings.decode(Data(String(format: json, 2).utf8)), [])
    }
}

/// *Copy Batch Command* copies the daemon's quoted line for a finding, and nothing for an item.
final class BatchCommandButtonTests: XCTestCase {
    func testAFindingCopiesTheDaemonsLineAndAnItemOrAnOlderReportCopiesNothing() throws {
        let line = "managed_python3 /A/sidecar/batch_pull.py --path '/src/a b' --path /src/c"
        let json = """
        {"category":"git-repos","title":"2 repos behind","detail":"d.","count":2,
         "command":"git -C <repo> pull --ff-only","command_note":"","spends_credentials":false,
         "privileged":false,"tier":3,"light":"git","blocks_light":false,
         "items":[{"name":"a b","path":"/src/a b","command":"git -C '/src/a b' pull --ff-only"},
                  {"name":"c","path":"/src/c","command":"git -C /src/c pull --ff-only"}],
         "batch_command":"\(line)"}
        """
        let row = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
        XCTAssertEqual(BatchCommandButton.command(for: .finding(row)), line)
        XCTAssertEqual(BatchCommandButton.command(for: .item(row.items[0], parent: row)), "")
        let older = try JSONDecoder().decode(
            Resolution.self,
            from: Data(json.replacingOccurrences(of: ",\n \"batch_command\":\"\(line)\"", with: "")
                .utf8)
        )
        XCTAssertEqual(older.batchCommand, "")
    }
}
