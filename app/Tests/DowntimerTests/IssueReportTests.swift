import AppKit
import XCTest
@testable import Downtimer

/// Help > *Report an Issue…*: the form's address carries the template and the two fields alone,
/// percent-encoded, and the menu item opens it. `tests/test_issue_forms.py` holds the template
/// name and field ids to the form file.
@MainActor
final class IssueReportTests: XCTestCase {
    private let identity = BuildIdentity(info: [
        "CFBundleShortVersionString": "0.1.0 (abc1234)", "CFBundleVersion": "20261227.1320",
        BuildIdentity.fingerprintKey: "f00d", BuildIdentity.buildTimeKey: "2026-12-27T13:20:00Z",
    ])

    func testTheAddressNamesTheFormAndTheTwoFieldsOnly() throws {
        let url = IssueReport.url(identity: identity, macOS: "macOS 15.2.0 (24C101), arm64")
        XCTAssertEqual(
            url.absoluteString,
            "https://github.com/arubdesu/downtimer/issues/new?template=bug_report.yml"
                + "&version=0.1.0%20%28abc1234%29%2C%20build%2020261227.1320"
                + "&macos=macOS%2015.2.0%20%2824C101%29%2C%20arm64"
        )
        let items = try XCTUnwrap(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems)
        XCTAssertEqual(items.map(\.name), ["template", "version", "macos"])
        XCTAssertEqual(items[1].value, "0.1.0 (abc1234), build 20261227.1320")
        // The fingerprint and build time are the About window's, and stay out of the address.
        XCTAssertFalse(url.absoluteString.contains("f00d"))
        XCTAssertFalse(url.absoluteString.contains("2026-12-27T"))
    }

    func testCharactersAFormWouldMisreadAreEncoded() throws {
        let url = IssueReport.url(identity: identity, macOS: "a+b&c=d#e/f é")
        let query = try XCTUnwrap(url.query)
        XCTAssertTrue(query.hasSuffix("&macos=a%2Bb%26c%3Dd%23e%2Ff%20%C3%A9"), query)
        let items = try XCTUnwrap(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems)
        XCTAssertEqual(items.last?.value, "a+b&c=d#e/f é")
    }

    func testTheMacOSLineOmitsWhatWasNotRead() {
        let version = OperatingSystemVersion(majorVersion: 15, minorVersion: 2, patchVersion: 0)
        XCTAssertEqual(
            IssueReport.macOSText(version: version, build: "24C101", architecture: "arm64"),
            "macOS 15.2.0 (24C101), arm64"
        )
        XCTAssertEqual(
            IssueReport.macOSText(version: version, build: nil, architecture: ""), "macOS 15.2.0"
        )
        XCTAssertTrue(IssueReport.currentMacOS.hasPrefix("macOS "))
    }

    func testTheHelpMenuOpensTheBookAndTheForm() throws {
        let helpTarget = NSObject()
        let reporter = IssueReporter()
        var opened: [URL] = []
        reporter.open = { opened.append($0) }
        let menu = try XCTUnwrap(
            MainMenu.helpMenuItem(helpTarget: helpTarget, reportTarget: reporter).submenu
        )
        XCTAssertEqual(menu.title, "Help")
        XCTAssertEqual(menu.items.map(\.title), ["Downtimer Help", "", "Report an Issue…"])
        XCTAssertEqual(menu.items[0].action, #selector(NSApplication.showHelp(_:)))
        XCTAssertTrue(menu.items[0].target === helpTarget)
        let report = menu.items[2]
        XCTAssertTrue(report.target === reporter)
        XCTAssertEqual(report.action, #selector(IssueReporter.reportIssue(_:)))
        reporter.reportIssue(report)
        XCTAssertEqual(opened.count, 1)
        XCTAssertTrue(
            opened[0].absoluteString.hasPrefix(IssueReport.newIssue + "?template=bug_report.yml&")
        )
    }

    /// The status item's menu, where most people look, has the same row after *Help*.
    func testTheStatusMenuOffersTheFormAfterHelp() {
        let reporter = IssueReporter()
        let items = AppDelegate.aboutAndHelpMenuItems(
            target: NSObject(), helpTarget: NSObject(), reportTarget: reporter
        )
        XCTAssertEqual(items.map(\.title), ["About Downtimer", "Help", "Report an Issue…"])
        XCTAssertEqual(items[2].action, #selector(IssueReporter.reportIssue(_:)))
        XCTAssertTrue(items[2].target === reporter, "an untargeted item is grayed out")
        let defaulted = AppDelegate.aboutAndHelpMenuItems(target: nil, helpTarget: nil)
        XCTAssertTrue(defaulted[2].target === IssueReporter.shared)
    }
}
