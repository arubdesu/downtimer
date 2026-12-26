import XCTest

@testable import Downtimer
@testable import downtimer_inventory

/// T8: the *Footprint* submenu, a light's flaky notices, Low Power Mode's *Check anyway*, and
/// the helper's `low_power` field.
@MainActor
final class FootprintMenuTests: XCTestCase {
    private let now = ISO8601DateFormatter().date(from: "2026-12-17T12:00:00Z")!

    /// Git: nothing counted, so its network is null; Apple: SOFA counted, softwareupdate not.
    private func document() throws -> [String: Any] {
        let json = """
        {"schema":1,"lights":{
          "git":{"runs":[{"started_utc":"2026-12-17T11:00:00Z","network_bytes":null,
                  "network_unmeasured":{"git":105},"energy_joules_daemon":2.0,
                  "energy_joules_children":null,"cpu_seconds_daemon":1.5,
                  "cpu_seconds_children":4.0,"peak_memory_bytes_daemon":104857600,
                  "peak_memory_bytes_child":null,"heaviest_stage":"git: upstream"}],
                 "daily":[{"date":"2026-12-17","runs":1,"network_bytes":null,
                  "not_measured":{"network_bytes":1,"energy_joules_children":1},
                  "energy_joules_daemon":2.0,"cpu_seconds_daemon":1.5,
                  "cpu_seconds_children":4.0,"peak_memory_bytes_daemon":104857600}]},
          "apple":{"runs":[
                 {"started_utc":"2026-12-16T09:00:00Z","network_bytes":1048576,
                  "network_unmeasured":{"softwareupdate":1},"cpu_seconds_daemon":1.0},
                 {"started_utc":"2026-12-17T10:00:00Z","network_bytes":2097152,
                  "network_unmeasured":{"softwareupdate":1},"cpu_seconds_daemon":2.0,
                  "energy_joules_daemon":1.0,"energy_joules_children":0.5}],
                 "daily":[
                  {"date":"2026-12-01","runs":1,"network_bytes":5242880,"not_measured":{}},
                  {"date":"2026-12-16","runs":1,"network_bytes":1048576,"not_measured":{}},
                  {"date":"2026-12-17","runs":2,"network_bytes":2097152,
                   "not_measured":{"network_bytes":1}}]}}}
        """
        return try XCTUnwrap(
            JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any]
        )
    }

    /// Rule 2: a light whose transfers nothing counted reads *not measured*, never 0 MB.
    func testUnknownNetworkIsNotMeasuredNeverZero() throws {
        let git = try XCTUnwrap(FootprintMenu.lastRun(try document(), light: "git"))
        XCTAssertNil(git.networkBytes)
        let line = FootprintMenu.line("Last run", git)
        XCTAssertTrue(line.contains("network not measured (git)"), line)
        XCTAssertFalse(line.contains("0.0 MB down"), line)
        XCTAssertTrue(line.contains("(downtimer only)"), "children's energy was not measured")
        XCTAssertTrue(line.contains("5.5 s CPU"), line)
    }

    func testACountedSumNamesWhatWasNotCounted() throws {
        let apple = try XCTUnwrap(FootprintMenu.lastRun(try document(), light: "apple"))
        let line = FootprintMenu.line("Last run", apple)
        XCTAssertTrue(line.contains("2.0 MB down (softwareupdate not measured)"), line)
        XCTAssertTrue(line.contains("1.5 J"), line)
        XCTAssertFalse(line.contains("downtimer only"), line)
    }

    func testTwentyFourHoursAreRunsAndSevenDaysAreDailyTotals() throws {
        let document = try document()
        let day = FootprintMenu.recent(document, light: "apple", hours: 24, now: now)
        XCTAssertEqual(day.runs, 1, "the run from 27 hours ago is outside 24 hours")
        XCTAssertEqual(day.networkBytes, 2_097_152)
        let week = FootprintMenu.days(document, light: "apple", days: 7, now: now)
        XCTAssertEqual(week.runs, 3, "2026-12-01 is outside the last 7 days")
        XCTAssertEqual(week.networkBytes, 3_145_728)
        XCTAssertEqual(week.networkUnmeasuredRuns, 1)
        XCTAssertTrue(FootprintMenu.line("7 days", week).contains("(not measured in 1 run)"))
    }

    func testNoRecordSaysSoAndNamesTheHeaviestStageWhenThereIsOne() throws {
        XCTAssertEqual(FootprintMenu.lines(nil, light: "git", now: now), [
            "No footprint yet: one is recorded when this light's first check finishes",
            "\"Run all checks\" (⌘R) records one now",
        ])
        let lines = FootprintMenu.lines(try document(), light: "git", now: now)
        XCTAssertEqual(lines.last, "Heaviest stage last run: git: upstream")
        XCTAssertEqual(
            FootprintMenu.line("24 hours", FootprintMenu.Totals()), "24 hours: no runs recorded"
        )
    }

    func testTheMenuIsOffByDefaultAndListsTheGitLightOnlyWhenOn() {
        XCTAssertFalse(FootprintMenu.enabled(defaults: LayoutPreferences()))
        XCTAssertEqual(
            AppDelegate.footprintLights(gitEnabled: false).map(\.0), ["apple", "thirdparty"]
        )
        XCTAssertEqual(
            AppDelegate.footprintLights(gitEnabled: true).map(\.0), ["apple", "git", "thirdparty"]
        )
    }

    func testTheSetupCheckboxWritesTheKey() {
        let defaults = LayoutPreferences()
        let setup = SetupModel(environment: SetupModel.Environment(
            defaults: defaults,
            configURL: URL(fileURLWithPath: "/nonexistent/downtimer-config.json"),
            probe: { _ in .unprobed }, essentialsKeys: { nil }, changed: { _ in }
        ))
        XCTAssertFalse(setup.footprintMenu)
        setup.setFootprintMenu(true)
        XCTAssertEqual(defaults.values[FootprintMenu.preferenceKey] as? Bool, true)
        XCTAssertTrue(setup.footprintMenu)
    }
}

@MainActor
final class FlakyNoticeAndLowPowerTests: XCTestCase {
    private func light(_ fields: String) throws -> Light {
        let json = """
        {"schema":1,"generated_utc":"2026-12-17T03:00:00Z","duration_seconds":1.0,
         "all_pass":true,
         "lights":[{"key":"apple","label":"Apple / OS updates","passed":true,
                    "summary":"current","details":[]\(fields)}]}
        """
        return try JSONDecoder().decode(Status.self, from: Data(json.utf8)).lights[0]
    }

    func testANoticeIsShownOnTheLightsSubmenuAndAnOlderStatusDecodes() throws {
        let flaky = try light("""
            ,"notices":[{"source":"sofa-feed","kept_result_utc":"2026-12-16T22:00:00Z",
              "text":"SOFA feed: timed out in 3 of the last 8 runs, result from 14 hours ago"}]
            """)
        XCTAssertEqual(AppDelegate.noticeLines(for: flaky), [
            "Flaky: SOFA feed: timed out in 3 of the last 8 runs, result from 14 hours ago",
        ])
        XCTAssertTrue(flaky.passed, "a notice is never a failure")
        XCTAssertEqual(AppDelegate.noticeLines(for: try light("")), [])
    }

    func testLowPowerModeOffersCheckAnywayAndSaysWhy() throws {
        let postponed = try light("""
            ,"coverage":[{"tool":"power","tool_state":"low_power","would_add_count":5,
              "would_add_detail":{}}]
            """)
        XCTAssertEqual(AppDelegate.lowDataSkips(in: postponed), 5)
        XCTAssertTrue(AppDelegate.lowPowerSkip(in: postponed))
        XCTAssertEqual(
            AppDelegate.checkAnywayTitle(skipped: 5, lowPower: true),
            "Check anyway — run 5 skipped checks once in Low Power Mode"
        )
    }

    /// The daemon reads `low_power` by this name; nil (not read) is null, never false.
    func testTheHelperStatesLowPowerModeBesideThePath() throws {
        let unread = try NetworkPathReader.encoded(.noAnswer)
        let unreadDocument = try XCTUnwrap(
            JSONSerialization.jsonObject(with: unread) as? [String: Any]
        )
        XCTAssertTrue(unreadDocument["low_power"] is NSNull)
        let read = try NetworkPathReader.encoded(NetworkPathAnswer.noAnswer.withLowPower())
        let readDocument = try XCTUnwrap(
            JSONSerialization.jsonObject(with: read) as? [String: Any]
        )
        XCTAssertEqual(
            readDocument["low_power"] as? Bool, ProcessInfo.processInfo.isLowPowerModeEnabled
        )
    }

    /// T8 follow-up: a flaky notice is on the row whose verdict rests on that source, in the
    /// pane under the command; an item shows its own source's notice and not a sibling's.
    func testARowShowsTheFlakyNoticeOfTheSourceItRestsOn() throws {
        let json = """
        {"category":"autopkg-checks","title":"1 recipe check failed","detail":"d.","count":2,
         "command":"","command_note":"","spends_credentials":false,"privileged":false,"tier":2,
         "light":"thirdparty","blocks_light":true,
         "items":[{"name":"MunkiAdmin: timed out","path":"","command":"",
                   "source":"autopkg-local.install.MunkiAdmin"},
                  {"name":"Orion: failed","path":"","command":""}],
         "notices":[{"source":"autopkg-local.install.MunkiAdmin",
                     "kept_result_utc":"2026-12-16T22:00:00Z",
                     "text":"MunkiAdmin: timed out in 3 of the last 8 runs, result from 14 hours ago"}]}
        """
        let row = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
        let line = "Flaky source (fails no light): MunkiAdmin: timed out in 3 of the last 8 runs, "
            + "result from 14 hours ago"
        XCTAssertTrue(
            PaneContent.of(.finding(row), outlineShowsParent: true).note.contains(line)
        )
        XCTAssertTrue(
            PaneContent.of(.item(row.items[0], parent: row), outlineShowsParent: true).note
                .contains(line)
        )
        XCTAssertFalse(
            PaneContent.of(.item(row.items[1], parent: row), outlineShowsParent: true).note
                .contains("Flaky"),
            "a notice for one recipe is not shown on another's item"
        )
        let older = try JSONDecoder().decode(
            Resolution.self,
            from: Data(json.replacingOccurrences(of: "\"notices\"", with: "\"x\"").utf8)
        )
        XCTAssertTrue(older.notices.isEmpty, "a report without notices decodes with none")
    }
}
