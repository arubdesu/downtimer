import AppKit
import XCTest
@testable import Downtimer

/// Snoozes as the app reads and draws them: a passing light that says it is snoozed, snoozed
/// findings listed apart and counted as work nowhere, and the control's arguments to the daemon.
@MainActor
final class SnoozeTests: XCTestCase {
    /// `NSMenuItem.target` is weak, so the target has to outlive the helper that sets it.
    private let target = NSObject()
    private static let reasonText = "1 required tool unusable"

    private static func light(passed: Bool, snoozed: Int, reasonSnoozed: Bool) -> Light {
        let json = """
        {"key":"git","label":"Git","passed":\(passed),"summary":"snoozed: \(reasonText)",
         "details":[],"snoozed":\(snoozed),
         "failures":[{"reason":"dependency_unusable","text":"\(reasonText)",
           "category":"dependencies","count":1,"snoozed":\(reasonSnoozed),
           "snoozed_until_utc":"2026-12-13T12:00:00Z"}]}
        """
        return try! JSONDecoder().decode(Light.self, from: Data(json.utf8))
    }

    /// A snoozed blocking finding, a snoozed optional one, an open blocking one, and one whose
    /// second item alone is snoozed.
    static func report() -> ResolutionReport {
        let json = """
        {"schema":2,"generated_utc":"2026-12-12T12:00:00Z","checked":[],"verifications":[],
         "snooze_error":"","snoozes":[{"id":"a1","light":"apple","category":"dependencies",
           "title":"git is below its floor","item":"","period":"1d",
           "until_utc":"2026-12-13T12:00:00Z","state":"active"}],
         "resolutions":[
          {"category":"dependencies","title":"git is below its floor","detail":"","count":1,
           "command":"","command_note":"","spends_credentials":false,"privileged":false,
           "tier":1,"light":"apple","blocks_light":true,"items":[],
           "snoozed":true,"snoozed_until_utc":"2026-12-13T12:00:00Z","snooze_ids":["a1"]},
          {"category":"reference-clones","title":"1 reference clone(s)","detail":"","count":1,
           "command":"","command_note":"","spends_credentials":false,"privileged":false,
           "tier":1,"light":"git","blocks_light":false,
           "items":[{"name":"linux","path":"/r/linux","command":""}],
           "snoozed":true,"snoozed_until_utc":"","snooze_ids":["b2"]},
          {"category":"git-repos","title":"2 repo(s) with uncommitted changes","detail":"",
           "count":2,"command":"","command_note":"","spends_credentials":false,
           "privileged":false,"tier":2,"light":"git","blocks_light":true,
           "items":[{"name":"alpha","path":"/r/alpha","command":""},
                    {"name":"beta","path":"/r/beta","command":""}],
           "snoozed_items":[{"name":"beta","path":"/r/beta","until_utc":"","id":"c3"}]}]}
        """
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    func testAPassingSnoozedLightNamesItsReasonInTheMenu() {
        let light = Self.light(passed: true, snoozed: 1, reasonSnoozed: true)
        let now = ISO8601DateFormatter().date(from: "2026-12-12T12:00:00Z")!
        let lines = AppDelegate.failureLines(for: light, now: now)
        XCTAssertEqual(lines.count, 1)
        XCTAssertTrue(lines[0].hasPrefix("  " + Self.reasonText + " — snoozed until "), lines[0])
        XCTAssertEqual(
            AppDelegate.lightRowSuffix(newFindings: 0, progress: nil, snoozed: light.snoozedCount),
            " — 1 snoozed"
        )
        XCTAssertEqual(
            AppDelegate.lightRowSuffix(newFindings: 2, progress: nil, snoozed: 1),
            " — 2 new — 1 snoozed"
        )
        XCTAssertEqual(
            AppDelegate.lightRowSuffix(newFindings: 2, progress: "3 of 9", snoozed: 1),
            " — checking, 3 of 9 — 1 snoozed"
        )
    }

    func testALightWithNothingSnoozedSaysNothingAboutSnoozes() {
        let light = Self.light(passed: true, snoozed: 0, reasonSnoozed: false)
        XCTAssertEqual(AppDelegate.failureLines(for: light), [])
        XCTAssertEqual(AppDelegate.lightRowSuffix(newFindings: 0, progress: nil, snoozed: 0), "")
    }

    func testTheMenuListsASnoozedBlockingFindingAndHidesASnoozedOptionalOne() {
        let findings = Self.report().resolutions
        let titles = AppDelegate.findingMenuItems(findings, seen: [], target: target)
            .map(\.attributedTitle?.string)
        XCTAssertTrue(
            titles.contains { $0?.hasPrefix("git is below its floor — snoozed until") == true },
            "\(titles)"
        )
        XCTAssertFalse(titles.contains { $0?.contains("reference clone") == true }, "\(titles)")
        // The open blocking finding leads, marked as failing its light.
        XCTAssertEqual(titles.first, "\u{25A0}  2 repo(s) with uncommitted changes — new")
    }

    func testSnoozedFindingsAreListedApartAndCountedAsWorkNowhere() {
        let report = Self.report()
        let tree = OutlineNode.tree(from: report.resolutions)
        let sections = tree.compactMap { node -> (String, [String])? in
            guard case .light(let key, _, let findings, _) = node else { return nil }
            return (key, findings.map(\.title))
        }
        XCTAssertEqual(sections.map(\.0), ["git", OutlineNode.snoozedKey])
        XCTAssertEqual(sections[0].1, ["2 repo(s) with uncommitted changes"])
        XCTAssertEqual(sections[1].1.count, 2)
        XCTAssertEqual(ResolutionReport.workCategories(in: report.resolutions), ["git-repos"])
        XCTAssertEqual(
            SidebarModel.verdict(for: .dependencies, report.resolutions, []).summary, "1 snoozed"
        )
        // An item snoozed on its own is drawn so under the finding that is still open.
        let open = report.resolutions[2]
        XCTAssertTrue(OutlineNode.item(open.items[1], parent: open).isSnoozed)
        XCTAssertFalse(OutlineNode.item(open.items[0], parent: open).isSnoozed)
        XCTAssertTrue(
            OutlineNode.item(open.items[1], parent: open).title
                .hasSuffix("snoozed until the evidence changes")
        )
    }

    func testTheControlTargetsTheSelectionAndCancelsWhatCoversIt() {
        let report = Self.report()
        let open = report.resolutions[2]
        let item = SnoozeTarget.of(.item(open.items[1], parent: open))
        XCTAssertEqual(item?.snoozeIDs, ["c3"])
        XCTAssertEqual(
            SnoozeRunner.arguments(script: "s.py", target: item!, choice: .cancel),
            ["s.py", "--cancel", "c3"]
        )
        let finding = SnoozeTarget.of(.finding(open))!
        XCTAssertFalse(finding.isSnoozed)
        XCTAssertEqual(
            SnoozeRunner.arguments(script: "s.py", target: finding, choice: .snooze(.default)),
            ["s.py", "--category", "git-repos", "--title", open.title, "--period", "1d"]
        )
        let unsnoozedItem = SnoozeTarget.of(.item(open.items[0], parent: open))!
        XCTAssertEqual(
            SnoozeRunner.arguments(
                script: "s.py", target: unsnoozedItem, choice: .snooze(.untilEvidenceChanges)
            ),
            ["s.py", "--category", "git-repos", "--title", open.title,
             "--item-name", "alpha", "--item-path", "/r/alpha", "--period", "evidence"]
        )
        XCTAssertNil(SnoozeTarget.of(.confirmed(waiting: [], groups: [], tracked: 0)))
    }

    func testTheControlOffersEveryPeriodAndCancelOnlyWhenSnoozed() {
        let report = Self.report()
        let snoozed = SnoozeTarget.of(.finding(report.resolutions[0]))
        let open = SnoozeTarget.of(.finding(report.resolutions[2]))
        let periods = SnoozePeriod.allCases.map(\.menuTitle)
        XCTAssertEqual(SnoozeControl.entries(for: open), periods)
        let entries = SnoozeControl.entries(for: snoozed)
        XCTAssertEqual(Array(entries.suffix(periods.count + 2)), ["Cancel Snooze", "-"] + periods)
        XCTAssertTrue(entries[0].hasPrefix("Snoozed until"), entries[0])
        XCTAssertEqual(SnoozeControl.entries(for: nil), [])
        XCTAssertEqual(SnoozePeriod.default, .day)
        let control = SnoozeControl()
        XCTAssertFalse(control.isEnabled)
        control.snoozeTarget = open
        XCTAssertTrue(control.isEnabled)
        var chosen: SnoozeChoice?
        control.onChoice = { _, choice in chosen = choice }
        let week = control.menu?.items.first { $0.title == SnoozePeriod.week.menuTitle }
        // The item's own action sent to its own target, as a click would, without NSApp.
        guard let week, let action = week.action else { return XCTFail("no week item") }
        XCTAssertTrue(week.target === control)
        _ = control.perform(action, with: week)
        XCTAssertEqual(chosen, .snooze(.week))
    }

    func testAnUnreadableSnoozeFileIsDecodedAsAReasonNotAsSnoozes() {
        let json = """
        {"schema":2,"generated_utc":"2026-12-12T12:00:00Z","resolutions":[],
         "snoozes":[],"snooze_error":"could not read snoozes.json"}
        """
        let report = try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
        XCTAssertEqual(report.snoozeError, "could not read snoozes.json")
        XCTAssertEqual(report.snoozes, [])
    }

    // MARK: - The Snoozed group (T47)

    /// Tokyo, nine hours ahead of UTC with no daylight saving, so an end written in UTC differs
    /// from the local one by its hour and, near midnight, by its day.
    private static let tokyo: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Asia/Tokyo")!
        return calendar
    }()
    private static let english = Locale(identifier: "en_US")
    /// 2026-11-21T00:00:00Z: Saturday 21 November, 9:00 in Tokyo, and still Friday's midnight in
    /// UTC.
    private static let fixtureEnd = ISO8601DateFormatter().date(from: "2026-11-21T00:00:00Z")!

    private func end(now: String) -> String {
        SnoozeWording.end(
            Self.fixtureEnd, now: ISO8601DateFormatter().date(from: now)!,
            calendar: Self.tokyo, locale: Self.english
        )
    }

    func testASnoozeEndIsTheMacsLocalWeekdayDateAndTime() {
        // Days away: the weekday, date and time on the Mac's clock, never UTC's 12:00 AM.
        let later = end(now: "2026-11-10T00:00:00Z")
        XCTAssertTrue(later.hasPrefix("Sat, Nov 21"), later)
        XCTAssertTrue(later.contains("9:00"), later)
        XCTAssertFalse(later.contains("12:00"), "written in UTC: \(later)")
        XCTAssertFalse(later.contains("Fri"), "UTC's day: \(later)")
        // The same day and the day before, in Tokyo, read as the locale's Today and Tomorrow.
        let today = end(now: "2026-11-20T22:00:00Z")
        XCTAssertTrue(today.hasPrefix("Today"), today)
        XCTAssertTrue(today.contains("9:00"), today)
        let tomorrow = end(now: "2026-11-20T00:00:00Z")
        XCTAssertTrue(tomorrow.hasPrefix("Tomorrow"), tomorrow)
        // The tooltip's exact end is local as well, in full.
        let exact = SnoozeWording.exactEnd(
            Self.fixtureEnd, calendar: Self.tokyo, locale: Self.english
        )
        XCTAssertTrue(exact.hasPrefix("Saturday, November 21, 2026"), exact)
        XCTAssertTrue(exact.contains("9:00:00"), exact)
    }

    /// No end is ever a duration: "in 3 hours" and "2 days ago" are stale the moment they are
    /// read, from minutes to months either side of now.
    func testASnoozeEndIsNeverWrittenAsARelativeDuration() throws {
        let relative = try NSRegularExpression(
            pattern: #"\b(ago|in \d+|\d+ (seconds?|minutes?|hours?|days?|weeks?|months?))\b"#,
            options: [.caseInsensitive]
        )
        let now = Self.fixtureEnd
        let offsets: [TimeInterval] = [
            -40 * 86_400, -86_400, -3_600, 60, 3 * 3_600, 86_400, 2 * 86_400, 10 * 86_400,
            40 * 86_400,
        ]
        for offset in offsets {
            let until = now.addingTimeInterval(offset)
            for written in [
                SnoozeWording.end(until, now: now, calendar: Self.tokyo, locale: Self.english),
                SnoozeWording.exactEnd(until, calendar: Self.tokyo, locale: Self.english),
            ] {
                let range = NSRange(written.startIndex..., in: written)
                XCTAssertNil(relative.firstMatch(in: written, range: range), written)
            }
        }
    }

    /// The group is built from `snoozes`: active ones only, nearest end first and the evidence
    /// snoozes after, none of a light switched off, and nil when nothing is snoozed.
    func testTheSnoozedGroupListsActiveSnoozesNearestEndFirst() throws {
        func record(_ id: String, light: String, until: String, state: String = "active",
                    item: String = "") -> SnoozeRecord {
            let json = """
            {"id":"\(id)","light":"\(light)","category":"rosetta","title":"t",
             "item":"\(item)","period":"1d","until_utc":"\(until)","state":"\(state)"}
            """
            return try! JSONDecoder().decode(SnoozeRecord.self, from: Data(json.utf8))
        }
        let snoozes = [
            record("evidence", light: "thirdparty", until: "", item: "beta\\t/r/beta"),
            record("late", light: "thirdparty", until: "2026-12-30T00:00:00Z"),
            record("ended", light: "thirdparty", until: "2026-11-01T00:00:00Z", state: "expired"),
            record("soon", light: "apple", until: "2026-12-21T00:00:00Z"),
            record("git", light: "git", until: "2026-12-20T00:00:00Z"),
        ]
        let group = try XCTUnwrap(SnoozedGroup.from(snoozes, lightsOff: ["git"]))
        XCTAssertEqual(group.entries.map(\.record.id), ["soon", "late", "evidence"])
        XCTAssertEqual(group.entries[2].subject, "Rosetta: beta")
        XCTAssertTrue(group.summary().hasPrefix("3 snoozed · "), group.summary())
        XCTAssertEqual(group.exactEnds.split(separator: "\n").count, 3)
        XCTAssertTrue(group.exactEnds.hasSuffix("Rosetta: beta: until the evidence changes"))
        XCTAssertNil(SnoozedGroup.from([snoozes[2]]), "an ended snooze is not snoozed")
        XCTAssertNil(SnoozedGroup.from([]))
    }

    /// A category whose only finding is snoozed reads *1 snoozed*, not *waiting*, which stays
    /// for a release cooling off; the column has the group, and the pane says when each ends.
    func testASnoozedCategoryPointsAtTheGroupAndThePaneSaysWhenEachEnds() throws {
        let report = Self.report()
        let model = SidebarModel { _, _ in }
        model.show(
            resolutions: report.resolutions, verifications: [], checked: [],
            palette: .accessible, showsEmoji: false, snoozes: report.snoozes
        )
        let pill = try XCTUnwrap(
            model.sections.flatMap(\.rows).first { $0.category == .dependencies }
        )
        guard case .snoozed(1) = pill.verdict else {
            return XCTFail("a snoozed category reads \(pill.verdict)")
        }
        XCTAssertEqual(model.summaryLine(for: pill), "1 snoozed")
        let group = try XCTUnwrap(model.snoozed)
        XCTAssertEqual(group.entries.count, 1)
        let account = ResolutionWindow.snoozedAccount(group, resolutions: report.resolutions)
        XCTAssertTrue(account.hasPrefix("Dependencies: ends "), account)
        XCTAssertTrue(account.hasSuffix("then it fails the Apple light again."), account)
    }
}
