import XCTest
@testable import Downtimer

/// The String Catalog's plural entries, read back through `LocalizedStrings.bundle` as the app
/// reads them.
///
/// A counted string's key is the literal at its call site with `%lld` for the count, so a
/// call site edited without its catalog entry still compiles and reads "1 things" at runtime.
/// The call-site tests below catch that for the strings they name; the catalog-wide one catches
/// a bundle that did not load, or a plural entry that did not compile.
@MainActor
final class LocalizationTests: XCTestCase {
    /// Contents/Resources of the running app first, which is where build.sh puts it; then the
    /// linked bundle's resources (`swift test`); then beside the executable (`swift run`).
    func testTheCatalogIsLookedForInTheAppsResourcesFirst() {
        let resources = URL(fileURLWithPath: "/Applications/Downtimer.app/Contents/Resources")
        let tests = URL(fileURLWithPath: "/build/DowntimerPackageTests.xctest/Contents/Resources")
        let beside = URL(fileURLWithPath: "/build/Debug")
        let directories = [resources, tests, beside]
        let all: (String) -> Bool = { _ in true }
        XCTAssertEqual(
            LocalizedStrings.locate(in: directories, exists: all)?.path,
            resources.path + "/Downtimer_Downtimer.bundle"
        )
        let notInApp: (String) -> Bool = { !$0.hasPrefix(resources.path) }
        XCTAssertEqual(
            LocalizedStrings.locate(in: directories, exists: notInApp)?.path,
            tests.path + "/Downtimer_Downtimer.bundle"
        )
        XCTAssertNil(LocalizedStrings.locate(in: directories, exists: { _ in false }))
        XCTAssertEqual(LocalizedStrings.candidates().first, Bundle.main.resourceURL)
    }

    func testTheResourceBundleLoadsWithEnglishPlurals() throws {
        let bundle = LocalizedStrings.bundle
        XCTAssertNotEqual(bundle, .main, "the catalog's bundle was not found")
        let table = try XCTUnwrap(
            bundle.url(forResource: "Localizable", withExtension: "stringsdict"),
            "the catalog's plurals are not in \(bundle.bundlePath)"
        )
        let plurals = try XCTUnwrap(NSDictionary(contentsOf: table) as? [String: Any])
        XCTAssertFalse(plurals.isEmpty)
        // Every plural key: the count of one takes the "one" form, which differs from "other".
        for key in plurals.keys {
            let format = bundle.localizedString(forKey: key, value: nil, table: nil)
            let one = String.localizedStringWithFormat(format, 1)
            let two = String.localizedStringWithFormat(format, 2)
            XCTAssertNotEqual(
                one.replacingOccurrences(of: "1", with: "2"), two, "\(key) has no singular"
            )
        }
    }

    func testTheFoldLineAgreesWithItsCount() {
        XCTAssertEqual(SidebarModel.foldLabel(count: 1), "1 more, good to know")
        XCTAssertEqual(SidebarModel.foldLabel(count: 4), "4 more, good to know")
    }

    func testTheSidebarReasonsAgreeWithTheirCount() {
        XCTAssertEqual(
            SidebarVerdict.blocking(1).reasonNoActionIsNeeded,
            "1 thing here fails this light, and it is selected below."
        )
        XCTAssertEqual(
            SidebarVerdict.blocking(2).reasonNoActionIsNeeded,
            "2 things here fail this light, and the first is selected below."
        )
        XCTAssertTrue(
            SidebarVerdict.optional(1).reasonNoActionIsNeeded
                .hasPrefix("1 thing here is worth doing and does not fail a light, so it waits")
        )
        XCTAssertTrue(
            SidebarVerdict.waiting(1).reasonNoActionIsNeeded
                .hasPrefix("1 thing here is listed with nothing anybody can do about it yet")
        )
        XCTAssertTrue(
            SidebarVerdict.confirmed(1).reasonNoActionIsNeeded
                .hasPrefix("1 thing was checked and is fine.")
        )
        XCTAssertTrue(
            SidebarVerdict.confirmed(3).reasonNoActionIsNeeded
                .hasPrefix("3 things were checked and are fine.")
        )
    }

    func testTheSnoozedSectionAndTheEssentialsNoteAgreeWithTheirCount() throws {
        let json = """
        {"category":"rosetta","title":"t","detail":"d","count":1,"command":"",
         "command_note":"","spends_credentials":false,"privileged":false,"tier":2,
         "light":"thirdparty","blocks_light":true,"items":[]}
        """
        let row = try JSONDecoder().decode(Resolution.self, from: Data(json.utf8))
        let one = OutlineNode.light(key: OutlineNode.snoozedKey, label: "Snoozed", findings: [row])
        XCTAssertEqual(one.title, "Snoozed — 1 finding, back when its snooze ends")
        let two = OutlineNode.light(
            key: OutlineNode.snoozedKey, label: "Snoozed", findings: [row, row]
        )
        XCTAssertEqual(two.title, "Snoozed — 2 findings, back when each snooze ends")
        let defaults = LayoutPreferences()
        let nowhere = URL(fileURLWithPath: "/nonexistent/config.json")
        let single = EssentialsModel(defaults: defaults, keys: ["SplaySeconds"], configURL: nowhere).note
        XCTAssertEqual(single, "Fixes 1 setting in place; a value a profile manages is kept.")
        let keys = (1...52).map { "Key\($0)" }
        let several = EssentialsModel(defaults: defaults, keys: keys, configURL: nowhere).note
        XCTAssertEqual(several, "Fixes 52 settings in place; a value a profile manages is kept.")
    }

    // MARK: - The daemon's text, by key

    /// A daemon title the catalog has: rendered from the catalog's plural variations with the
    /// count, whatever English the daemon sent. The English given here is deliberately not the
    /// catalog's, so a pass cannot be the fallback echoed back.
    func testAKeyedTitleIsRenderedFromTheCatalogInBothPluralForms() {
        let key = "unused-apps.unused"
        XCTAssertEqual(
            DaemonText.render(key: key, count: 1, hasArgs: false, english: "fallback"),
            "1 app unused long enough to be worth removing"
        )
        XCTAssertEqual(
            DaemonText.render(key: key, count: 4, hasArgs: false, english: "fallback"),
            "4 apps unused long enough to be worth removing"
        )
    }

    /// A key the catalog does not have, as from a daemon newer than the app, shows its English.
    func testAKeyTheCatalogDoesNotHaveFallsBackToTheDaemonsEnglish() {
        XCTAssertEqual(
            DaemonText.render(
                key: "unused-apps.added-after-this-app", count: 2, hasArgs: false,
                english: "2 apps the daemon describes"
            ),
            "2 apps the daemon describes"
        )
        XCTAssertEqual(DaemonText.render(key: nil, count: 2, hasArgs: false, english: "old"), "old")
        XCTAssertEqual(DaemonText.render(key: "", count: 2, hasArgs: false, english: "fx"), "fx")
        // A title naming a value besides its count is English until the catalog takes arguments.
        XCTAssertEqual(
            DaemonText.render(key: "unused-apps.unused", count: 2, hasArgs: true, english: "e"), "e"
        )
    }

    func testARowAndAReasonShowTheCatalogsTextAndKeepTheDaemonsEnglish() throws {
        let row = """
        {"category":"unused-apps","title":"daemon English","title_key":"unused-apps.unused",
         "title_args":{},"detail":"d","count":1,"command":"","command_note":"",
         "spends_credentials":false,"privileged":false,"tier":3,"light":"thirdparty","items":[]}
        """
        let finding = try JSONDecoder().decode(Resolution.self, from: Data(row.utf8))
        XCTAssertEqual(finding.displayTitle, "1 app unused long enough to be worth removing")
        XCTAssertEqual(finding.title, "daemon English", "what goes back to the daemon")
        let reasons = """
        [{"reason":"check_errors","text":"daemon English","category":"autopkg-checks","count":3},
         {"reason":"beta_feed_unavailable","text":"daemon English","category":"","count":0},
         {"reason":"macos_behind","text":"macOS 26.1 < 26.2","category":"","count":0}]
        """
        let failures = try JSONDecoder().decode([LightFailure].self, from: Data(reasons.utf8))
        XCTAssertEqual(
            failures.map(\.displayText),
            ["3 check errors", "beta feed unavailable", "macOS 26.1 < 26.2"]
        )
    }
}
