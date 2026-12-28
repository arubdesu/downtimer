import AppKit
import XCTest
@testable import Downtimer

/// The build's identity as the menu and the About window state it, from an injected Info
/// dictionary, and where the two menus put About. Menus are built with injected targets: reaching
/// `NSApp` from a test hangs it.
@MainActor
final class BuildIdentityTests: XCTestCase {
    /// `NSMenuItem.target` is weak, so the target has to outlive the builder that sets it.
    private let target = NSObject()
    private let helpTarget = NSObject()
    private static let built = "2026-12-09T06:00:00Z"
    private static let threeHoursLater = ISO8601DateFormatter().date(from: "2026-12-09T09:00:00Z")!
    private static let stamped: [String: Any] = [
        "CFBundleShortVersionString": "0.1.0 (1029a997-mod)",
        "CFBundleVersion": "20261209.0600",
        BuildIdentity.fingerprintKey: "8a9c1e57906e",
        BuildIdentity.buildTimeKey: built,
    ]
    /// The keys a bundle from before fingerprinting has, and nothing else.
    private static let unstamped: [String: Any] = [
        "CFBundleShortVersionString": "0.1.0 (1029a997-mod)", "CFBundleVersion": "20261208.1233",
    ]

    private static let english = Locale(identifier: "en_US")
    private static let utc = TimeZone(identifier: "UTC")!
    private static let tokyo = TimeZone(identifier: "Asia/Tokyo")!
    private static let newYork = TimeZone(identifier: "America/New_York")!

    /// The stamped build's date as this ICU draws it in English, which a line is compared with.
    private static func dec9(_ zone: TimeZone) -> String {
        plain(BuildIdentity.buildDateText(
            BuildIdentity.date(fromBuildVersion: "20261209.0600")!, locale: english, timeZone: zone
        ))
    }

    /// ICU puts a narrow no-break space before AM and PM; compared as a plain space.
    private static func plain(_ text: String) -> String {
        text.replacingOccurrences(of: "\u{202F}", with: " ")
            .replacingOccurrences(of: "\u{00A0}", with: " ")
    }

    /// `build.sh` and `tools/release.sh` stamp `date -u +%Y%m%d.%H%M`, so the number is UTC.
    func testTheBuildNumberIsReadAsUTC() {
        let expected = ISO8601DateFormatter().date(from: "2026-12-26T01:49:00Z")
        XCTAssertEqual(BuildIdentity.date(fromBuildVersion: "20261226.0149"), expected)
        XCTAssertEqual(
            BuildIdentity.date(fromBuildVersion: "20261226.149"), expected, "leading zero lost"
        )
        XCTAssertEqual(
            BuildIdentity.date(fromBuildVersion: "20261226.0"),
            ISO8601DateFormatter().date(from: "2026-12-26T00:00:00Z")
        )
        for bad in ["20260230.1200", "20261226.2460", "20261226.2400", "2026122.0149",
                    "20261226.01490", "20261226", "20261226.01.49", "unknown", "２０２６1226.0149"] {
            XCTAssertNil(BuildIdentity.date(fromBuildVersion: bad), bad)
        }
    }

    /// Month, day and hour in the viewer's own zone: a 01:49 UTC build is the evening before in
    /// New York and mid-morning in Tokyo. No year, no minutes.
    func testTheBuildDateIsLocalMonthDayAndHourOnly() throws {
        let built = try XCTUnwrap(BuildIdentity.date(fromBuildVersion: "20261226.0149"))
        let inTokyo = Self.plain(
            BuildIdentity.buildDateText(built, locale: Self.english, timeZone: Self.tokyo)
        )
        // The joiner between day and hour is ICU's ("Dec 26, 10 AM" or "Dec 26 at 10 AM").
        XCTAssertTrue(inTokyo.hasPrefix("Dec 26") && inTokyo.hasSuffix(" 10 AM"), inTokyo)
        let inNewYork = Self.plain(
            BuildIdentity.buildDateText(built, locale: Self.english, timeZone: Self.newYork)
        )
        XCTAssertTrue(inNewYork.hasPrefix("Dec 25") && inNewYork.hasSuffix(" 8 PM"), inNewYork)
        let japanese = BuildIdentity.buildDateText(
            built, locale: Locale(identifier: "ja_JP"), timeZone: Self.tokyo
        )
        XCTAssertTrue(japanese.contains("12月26日"), japanese)
        XCTAssertTrue(japanese.contains("10"), japanese)
        for text in [inTokyo, inNewYork, japanese] {
            XCTAssertFalse(text.contains("2026"), "a year in \(text)")
            XCTAssertFalse(text.contains("49"), "minutes in \(text)")
        }
        XCTAssertEqual(BuildIdentity.buildDateTemplate, "MMMdj")
    }

    /// The header names the check's age, then the build's local date, and no fingerprint.
    func testTheMenuHeaderNamesTheCheckThenTheBuildDate() {
        let identity = BuildIdentity(info: Self.stamped)
        XCTAssertEqual(
            Self.plain(AppDelegate.statusHeaderTitle(
                age: "3m ago", stale: false, identity: identity, locale: Self.english,
                timeZone: Self.utc
            )),
            "Checked 3m ago · build " + Self.dec9(Self.utc)
        )
        let stale = AppDelegate.statusHeaderTitle(
            age: "2d ago", stale: true, identity: identity, locale: Self.english,
            timeZone: Self.tokyo
        )
        XCTAssertEqual(Self.plain(stale), "Stale — last checked 2d ago · build " + Self.dec9(Self.tokyo))
        XCTAssertTrue(Self.dec9(Self.tokyo).hasSuffix(" 3 PM"), "06:00 UTC is 3 PM in Tokyo")
        XCTAssertFalse(stale.contains("8a9c1e57906e"), "the fingerprint is the About window's")
    }

    /// A bundle from before fingerprints still has a build number, so it still has a date. A
    /// number that does not parse falls back to the build time, then to the raw number.
    func testTheBuildDateFallsBackToTheBuildTimeThenTheRawNumber() {
        XCTAssertEqual(
            Self.plain(BuildIdentity(info: Self.unstamped).menuLine(
                checked: nil, locale: Self.english, timeZone: Self.utc
            )),
            "Build " + Self.plain(BuildIdentity.buildDateText(
                BuildIdentity.date(fromBuildVersion: "20261208.1233")!, locale: Self.english,
                timeZone: Self.utc
            ))
        )
        var info = Self.stamped
        info["CFBundleVersion"] = "1"
        XCTAssertEqual(
            Self.plain(BuildIdentity(info: info).buildDateText(
                locale: Self.english, timeZone: Self.utc
            )),
            Self.dec9(Self.utc),
            "from DowntimerBuildTimeUTC"
        )
        info[BuildIdentity.buildTimeKey] = "yesterday-ish"
        XCTAssertNil(BuildIdentity(info: info).builtDate)
        XCTAssertEqual(
            BuildIdentity(info: info).menuLine(checked: "Checked 1m ago"), "Checked 1m ago · build 1"
        )
    }

    func testAnUnstampedBuildSaysSoRatherThanInventingAFingerprint() {
        let identity = BuildIdentity(info: Self.unstamped)
        XCTAssertNil(identity.fingerprint)
        let rows = identity.aboutRows(now: Self.threeHoursLater)
        XCTAssertEqual(rows.map(\.value), [
            "before source fingerprints (20261208.1233)",
            "unknown; rebuild with build.sh to stamp them",
        ])
    }

    func testAnUnparseableBuildTimeIsShownRawNotAsAnAge() {
        var info = Self.stamped
        info[BuildIdentity.buildTimeKey] = "yesterday-ish"
        let identity = BuildIdentity(info: info)
        XCTAssertNil(identity.age(now: Self.threeHoursLater))
        XCTAssertEqual(identity.aboutRows(now: Self.threeHoursLater).first?.value, "yesterday-ish")
    }

    /// The build time once: `CFBundleVersion` is the same stamp, so it is not shown beside it.
    func testTheAboutWindowStatesTheBuildTimeOnceAndTheCommandToCheck() {
        let identity = BuildIdentity(info: Self.stamped)
        let rows = identity.aboutRows(now: Self.threeHoursLater)
        XCTAssertEqual(rows.map(\.label), ["Built", "Source fingerprint"])
        XCTAssertEqual(rows.map(\.value), ["2026-12-09T06:00:00Z (3h ago)", "8a9c1e57906e"])
        XCTAssertEqual(rows.map(\.monospaced), [false, true])
        XCTAssertEqual(
            BuildIdentity.checkCommand, "~/Documents/GitHub/downtimer/tools/build_is_current.py"
        )
        // Every string the window draws besides the command and the caption, which are fixed.
        let view = AboutView(identity: identity, icon: NSImage(), now: Self.threeHoursLater)
        XCTAssertEqual(view.versionLine, "Version 0.1.0 (1029a997-mod)")
        let drawn = [view.versionLine] + rows.map(\.label) + rows.map(\.value)
        XCTAssertFalse(drawn.contains { $0.contains("20261209.0600") }, "the build stamp twice")
        // That the command is one line inside the margins is `LayoutTests`' to measure.
        // The updater's state is one more row when the updater has a note, and none without.
        XCTAssertEqual(view.rows.map(\.label), ["Built", "Source fingerprint"])
        let idle = AboutView(
            identity: identity, icon: NSImage(), now: Self.threeHoursLater,
            updates: "updater idle: no UpdateFeedURL is set"
        )
        XCTAssertEqual(idle.rows.last?.label, "Updates")
        XCTAssertEqual(idle.rows.last?.value, "updater idle: no UpdateFeedURL is set")
    }

    func testTheBuildRowIsInformationalOnly() {
        let row = AppDelegate.buildInfoMenuItem(
            identity: BuildIdentity(info: Self.stamped), locale: Self.english, timeZone: Self.utc
        )
        XCTAssertFalse(row.isEnabled)
        XCTAssertNil(row.action)
        XCTAssertEqual(row.attributedTitle.map { Self.plain($0.string) }, "Build " + Self.dec9(Self.utc))
    }

    func testTheStatusMenuOffersAboutBeforeHelp() {
        let items = AppDelegate.aboutAndHelpMenuItems(target: target, helpTarget: helpTarget)
        XCTAssertEqual(items.map(\.title), ["About Downtimer", "Help", "Report an Issue…"])
        XCTAssertEqual(items.first?.action, #selector(AppDelegate.showAbout))
        XCTAssertTrue(items.first?.target === target, "an untargeted item is grayed out")
    }

    /// Help opens the bundled Help book through `NSApplication.showHelp(_:)`, not an alert. The
    /// app passes `NSApp` as the help target; a stand-in here, because a test must not touch it.
    func testTheStatusMenuHelpOpensTheHelpBook() {
        let help = AppDelegate.aboutAndHelpMenuItems(target: target, helpTarget: helpTarget)[1]
        XCTAssertEqual(help.action, #selector(NSApplication.showHelp(_:)))
        XCTAssertTrue(help.target === helpTarget, "an untargeted item is grayed out")
    }

    func testTheAppMenuAboutOpensTheFingerprintedPanel() {
        let items = MainMenu.applicationMenuItem(settingsTarget: target, quitTarget: target)
            .submenu?.items ?? []
        let about = items.first { $0.title == "About Downtimer" }
        XCTAssertEqual(about?.action, #selector(AppDelegate.showAbout))
        XCTAssertTrue(about?.target === target)
        XCTAssertEqual(items.filter { $0.title == "About Downtimer" }.count, 1)
    }
}
