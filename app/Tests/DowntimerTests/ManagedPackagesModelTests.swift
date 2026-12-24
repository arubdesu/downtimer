import XCTest

@testable import Downtimer

/// Settings → Managed Packages, through its model: what it lists from `team-managed.json` and
/// what each of its three controls writes to the preference domain.
@MainActor
final class ManagedPackagesModelTests: XCTestCase {
    private var scratch: URL!
    private var defaults: LayoutPreferences!

    override func setUpWithError() throws {
        scratch = FileManager.default.temporaryDirectory
            .appendingPathComponent("managed-packages-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true)
        defaults = LayoutPreferences()
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: scratch)
    }

    // Nonisolated so `model(report:)` can name it as a default argument, which is evaluated
    // outside the class's main actor.
    nonisolated static let report = """
        {"schema": 1, "packages": [
          {"package": "munki:GoogleChrome", "manager": "munki", "name": "GoogleChrome",
           "display_name": "Google Chrome", "team": true, "puts_back": "munki",
           "installed_version": "159.0", "newer_version": "160.0", "newer_unknown": ""},
          {"package": "carafe:python@3.13", "manager": "carafe", "name": "python@3.13",
           "display_name": "python@3.13", "team": true,
           "puts_back": "carafe, through munki's python", "installed_version": "3.13.1",
           "newer_version": "", "newer_unknown": "Homebrew's API cache is not on disk"},
          {"package": "brewfile:jq", "manager": "brewfile", "name": "jq", "display_name": "jq",
           "team": false, "puts_back": "brew bundle", "installed_version": "1.7",
           "newer_version": "1.8", "newer_unknown": ""}
        ]}
        """

    private func model(report: String? = ManagedPackagesModelTests.report) throws -> ManagedPackagesModel {
        let reportURL = scratch.appendingPathComponent("team-managed.json")
        if let report { try Data(report.utf8).write(to: reportURL) }
        return ManagedPackagesModel(environment: .init(
            defaults: defaults, reportURL: reportURL,
            configURL: scratch.appendingPathComponent("config.json")
        ))
    }

    func testItListsEveryTeamPackageCheckedAndTheTeamsByDefault() throws {
        let model = try model()
        XCTAssertEqual(model.rows.map(\.id), ["carafe:python@3.13", "munki:GoogleChrome"])
        XCTAssertTrue(model.rows.allSatisfy { $0.checked && !$0.mine && $0.snoozedVersion.isEmpty })
        XCTAssertEqual(model.rows.map(\.newer), ["unknown", "160.0"])
        XCTAssertNil(model.emptyMessage)
    }

    func testCheckAndMineAreStoredAsTheExceptions() throws {
        let model = try model()
        model.setChecking(false, for: "munki:GoogleChrome")
        XCTAssertEqual(defaults.values["ManagedPackagesUnchecked"] as? [String], ["munki:GoogleChrome"])
        XCTAssertEqual(model.rows.first { $0.id == "munki:GoogleChrome" }?.newer, "not checked")
        model.setChecking(true, for: "munki:GoogleChrome")
        // Back to config.json's list, which is empty: the key goes rather than holding `[]`.
        XCTAssertNil(defaults.values["ManagedPackagesUnchecked"])
        model.setMine(true, for: "carafe:python@3.13")
        XCTAssertEqual(defaults.values["ManagedPackagesMine"] as? [String], ["carafe:python@3.13"])
        XCTAssertTrue(model.rows.first { $0.id == "carafe:python@3.13" }?.mine ?? false)
    }

    func testSnoozeStoresThePackageAndTheVersionAndOnlyThatVersion() throws {
        let model = try model()
        let chrome = try XCTUnwrap(model.rows.first { $0.id == "munki:GoogleChrome" })
        XCTAssertTrue(chrome.canSnooze)
        model.snooze(chrome)
        XCTAssertEqual(defaults.values["ManagedPackagesSnoozed"] as? [String], ["munki:GoogleChrome@160.0"])
        let snoozed = try XCTUnwrap(model.rows.first { $0.id == "munki:GoogleChrome" })
        XCTAssertFalse(snoozed.canSnooze)
        XCTAssertEqual(snoozed.newer, "160.0, snoozed")
        // A package with no newer version has nothing to snooze.
        XCTAssertFalse(try XCTUnwrap(model.rows.first { $0.id == "carafe:python@3.13" }).canSnooze)
        // A formula name holding an `@` splits at the last one.
        XCTAssertEqual(
            ManagedPackagesModel.snoozes(["carafe:python@3.13@3.13.2"]), ["carafe:python@3.13": "3.13.2"]
        )
    }

    func testAProfilesValueIsNotWritten() throws {
        let model = try model()
        defaults.forced = ["ManagedPackagesMine"]
        model.setMine(true, for: "munki:GoogleChrome")
        XCTAssertNil(defaults.values["ManagedPackagesMine"])
        XCTAssertNotNil(model.notice)
    }

    func testNoReportSaysSo() throws {
        let model = try model(report: nil)
        XCTAssertEqual(model.rows, [])
        XCTAssertNotNil(model.emptyMessage)
    }
}
