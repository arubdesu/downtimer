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

    func testTheMenuLineNamesTheAgeAndFingerprint() {
        let identity = BuildIdentity(info: Self.stamped)
        XCTAssertEqual(identity.menuLine(now: Self.threeHoursLater), "Built 3h ago · 8a9c1e57906e")
    }

    func testAnUnstampedBuildSaysSoRatherThanInventingAFingerprint() {
        let identity = BuildIdentity(info: Self.unstamped)
        XCTAssertNil(identity.fingerprint)
        XCTAssertEqual(
            identity.menuLine(now: Self.threeHoursLater),
            "Built before source fingerprints (20261208.1233)"
        )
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
        XCTAssertEqual(
            identity.menuLine(now: Self.threeHoursLater), "Built yesterday-ish · 8a9c1e57906e"
        )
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
            identity: BuildIdentity(info: Self.stamped), now: Self.threeHoursLater
        )
        XCTAssertFalse(row.isEnabled)
        XCTAssertNil(row.action)
        XCTAssertEqual(row.attributedTitle?.string, "Built 3h ago · 8a9c1e57906e")
    }

    func testTheStatusMenuOffersAboutBeforeHelp() {
        let items = AppDelegate.aboutAndHelpMenuItems(target: target, helpTarget: helpTarget)
        XCTAssertEqual(items.map(\.title), ["About Downtimer", "Help"])
        XCTAssertEqual(items.first?.action, #selector(AppDelegate.showAbout))
        XCTAssertTrue(items.first?.target === target, "an untargeted item is grayed out")
    }

    /// Help opens the bundled Help book through `NSApplication.showHelp(_:)`, not an alert. The
    /// app passes `NSApp` as the help target; a stand-in here, because a test must not touch it.
    func testTheStatusMenuHelpOpensTheHelpBook() {
        let help = AppDelegate.aboutAndHelpMenuItems(target: target, helpTarget: helpTarget).last
        XCTAssertEqual(help?.action, #selector(NSApplication.showHelp(_:)))
        XCTAssertTrue(help?.target === helpTarget, "an untargeted item is grayed out")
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
