import XCTest

@testable import Downtimer

/// Settings → All Settings' search: prefixes, in-order letter runs inside a key, misspellings by
/// optimal string alignment distance, ranking, the empty answer, and the field's two keys.
@MainActor
final class SettingsSearchTests: XCTestCase {
    private var announced: [String] = []

    private func model() -> AllSettingsModel {
        AllSettingsModel(environment: AllSettingsModel.Environment(
            defaults: LayoutPreferences(), configURL: URL(fileURLWithPath: "/nonexistent/c.json"),
            essentialsKeys: { [] }, applicationURL: { _ in nil }, isExecutableFile: { _ in false },
            signingTeams: { _ in nil }, walkedRepoNames: { nil }, defaultTerminal: { nil },
            announce: { [weak self] in self?.announced.append($0) }, changed: {}
        ))
    }

    private func keys(_ query: String) -> [String] {
        let model = model()
        model.query = query
        return model.matchingEntries.map(\.key)
    }

    func testMisspellingsFindTheirKeys() {
        XCTAssertEqual(keys("cooldwon").first, "AutopkgCooldown", "a swap of neighbors is one edit")
        XCTAssertEqual(keys("mirorr").first, "NvmNodejsOrgMirror")
        XCTAssertTrue(keys("mirorr").contains("NvmNodejsOrgMirrorCredential"))
    }

    func testALetterRunFindsACamelCaseKey() {
        // Found, among the few keys whose letters run a-p-c-d: AppleConfigDataGraceDays too.
        let found = keys("apcd")
        XCTAssertTrue(found.prefix(5).contains("AutopkgCooldown"), "\(found)")
        let prose = SettingsSearch.Document(
            key: "Other", title: "approached", headings: [], help: "approached"
        )
        XCTAssertNil(SettingsSearch.score("apcd", prose), "a letter run is read inside keys only")
        XCTAssertTrue(SettingsSearch.isLetterRun("apcd", in: "autopkgcooldown"))
        XCTAssertFalse(SettingsSearch.isLetterRun("pacd", in: "autopkgcooldown"), "anchored")
    }

    func testANonsenseWordHidesEveryRow() {
        let model = model()
        model.query = "zqxjv"
        XCTAssertTrue(model.matchingEntries.isEmpty)
        XCTAssertEqual(model.matchCountText?.hasPrefix("No settings match"), true)
        XCTAssertNotNil(model.matchCountText?.range(of: "Closest key: "))
        // One nonsense word among good ones hides everything too: every word must match.
        model.query = "cooldown zqxjv"
        XCTAssertTrue(model.matchingEntries.isEmpty)
    }

    func testEveryWordMustMatchAndCaseIsIgnored() {
        XCTAssertEqual(keys("RETRY sets").first, "RetrySets")
        XCTAssertFalse(keys("retry sets").contains("SplaySeconds"))
    }

    func testAPointerEntryIsFoundByTheTabThatWritesIt() {
        // `OsqueryiPath` is written in Settings → Dependencies, and is still found here.
        XCTAssertTrue(keys("osqueryi").contains("OsqueryiPath"))
        XCTAssertTrue(keys("dependencies").contains("OsqueryiPath"))
    }

    func testAKeyMatchRanksAboveAHelpLineMatch() {
        let key = SettingsSearch.Document(key: "SplaySeconds", title: "t", headings: [], help: "")
        let help = SettingsSearch.Document(
            key: "Other", title: "t", headings: [], help: "splay before"
        )
        XCTAssertEqual(SettingsSearch.ranked("splay", [help, key]), [1, 0])
        XCTAssertEqual(SettingsSearch.ranked("", [help, key]), [0, 1], "no query keeps the order")
    }

    func testTheDistanceCountsASwapAsOneEditAndHonorsTheTolerance() {
        XCTAssertEqual(SettingsSearch.osaDistance("cooldwon", "cooldown"), 1)
        XCTAssertEqual(SettingsSearch.osaDistance("ca", "abc"), 3, "optimal string alignment")
        XCTAssertEqual(SettingsSearch.match("splya", "splay", runAllowed: false), 1)
        // A 5-letter word gets 1 edit, a longer one 2.
        XCTAssertEqual(SettingsSearch.match("spxyy", "splay", runAllowed: false), 0)
        XCTAssertEqual(SettingsSearch.match("cooxdowx", "cooldown", runAllowed: false), 1)
        XCTAssertEqual(SettingsSearch.camelWords("SofaFeedURL"), ["sofa", "feed", "url"])
        XCTAssertEqual(SettingsSearch.camelWords("MacAppStoreCountry"), [
            "mac", "app", "store", "country",
        ])
    }

    func testClearingEmptiesTheQueryAndShowsEverySettingAgain() {
        let model = model()
        model.focusSearch()
        XCTAssertTrue(model.searchFocused)
        model.query = "cooldwon"
        XCTAssertTrue(model.isSearching)
        model.clearSearch()
        XCTAssertEqual(model.query, "")
        XCTAssertFalse(model.isSearching)
        XCTAssertTrue(model.searchFocused, "focus stays for the next word")
        XCTAssertEqual(model.matchingEntries.count, SettingsCatalog.entries.count)
        XCTAssertNil(model.matchCountText)
    }

    func testFocusKeepsAQueryAlreadyTyped() {
        let model = model()
        model.query = "retry"
        model.searchFocused = false
        model.focusSearch()
        XCTAssertTrue(model.searchFocused)
        XCTAssertEqual(model.query, "retry")
    }

    func testTheMatchCountIsAnnounced() {
        let model = model()
        model.query = "cooldwon"
        model.announceMatches()
        XCTAssertEqual(announced.count, 1)
        XCTAssertTrue(announced[0].hasSuffix("match") || announced[0].hasSuffix("matches"))
        model.clearSearch()
        model.announceMatches()
        XCTAssertEqual(announced.count, 1, "nothing to say with no query")
    }
}
