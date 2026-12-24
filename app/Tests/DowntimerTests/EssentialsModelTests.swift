import XCTest

@testable import Downtimer

/// Settings → Setup → Advanced → Essentials settings: on unless set false, counted from the keys
/// the daemon's table fixes, refused while a profile forces one of them, and never written over a
/// managed key. The controls for a fixed key read `EssentialsModel.fixes`.
@MainActor
final class EssentialsModelTests: XCTestCase {
    private var defaults = LayoutPreferences()
    private let nowhere = URL(fileURLWithPath: "/nonexistent/config.json")
    private let keys = LayoutFixtures.essentialsKeys

    override func setUp() {
        super.setUp()
        defaults = LayoutPreferences()
    }

    private func model(keys: [String]?, configURL: URL? = nil) -> EssentialsModel {
        EssentialsModel(defaults: defaults, keys: keys, configURL: configURL ?? nowhere)
    }

    func testANewMacStartsWithEssentialsOnAndCanTurnItOff() {
        let model = model(keys: keys)
        XCTAssertTrue(model.isOn, "nothing set is on")
        XCTAssertTrue(model.isEnabled)
        XCTAssertEqual(model.note, "Fixes 4 settings in place; a value a profile manages is kept.")
        model.set(false)
        XCTAssertEqual(defaults.values[EssentialsModel.preferenceKey] as? Bool, false)
        XCTAssertFalse(model.isOn)
        model.set(true)
        XCTAssertEqual(defaults.values[EssentialsModel.preferenceKey] as? Bool, true)
    }

    func testConfigJSONSaysOffWhenTheDomainIsSilent() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let config = directory.appendingPathComponent("config.json")
        try Data(#"{"essentials_settings": false}"#.utf8).write(to: config)
        XCTAssertFalse(model(keys: keys, configURL: config).isOn)
        defaults.values[EssentialsModel.preferenceKey] = true
        XCTAssertTrue(model(keys: keys, configURL: config).isOn, "the domain outranks config.json")
    }

    func testWithNoValuesTheSwitchCannotTurnOn() {
        defaults.values[EssentialsModel.preferenceKey] = false
        let model = model(keys: [])
        XCTAssertFalse(model.isEnabled)
        model.set(true)
        XCTAssertEqual(defaults.values[EssentialsModel.preferenceKey] as? Bool, false)
        XCTAssertTrue(model.note.contains("not decided yet"), model.note)
    }

    func testADaemonThatDoesNotSayCannotBeTurnedOnAndFixesNothing() {
        defaults.values[EssentialsModel.preferenceKey] = false
        let model = model(keys: nil)
        XCTAssertFalse(model.isEnabled)
        XCTAssertTrue(model.note.contains("has not said"), model.note)
        defaults.values.removeValue(forKey: EssentialsModel.preferenceKey)
        XCTAssertFalse(
            EssentialsModel.fixes(
                "GitFetchFirst", defaults: defaults, keys: nil, configURL: nowhere
            ),
            "an unknown table claims no control"
        )
    }

    /// Turning on is refused while a profile forces a key Essentials fixes, and the line names
    /// the keys; while it is on, the profile's value is kept and named.
    func testAProfileForcingAFixedKeyRefusesTurningOnAndIsNamed() {
        defaults.values[EssentialsModel.preferenceKey] = false
        defaults.forced = ["GitFetchFirst", "SplaySeconds"]
        let off = model(keys: keys)
        XCTAssertEqual(off.conflicts, ["GitFetchFirst", "SplaySeconds"])
        XCTAssertFalse(off.isEnabled)
        off.set(true)
        XCTAssertEqual(defaults.values[EssentialsModel.preferenceKey] as? Bool, false)
        XCTAssertEqual(
            off.note,
            "A profile manages GitFetchFirst, SplaySeconds, which Essentials fixes, so "
                + "it cannot be turned on."
        )
        defaults.values.removeValue(forKey: EssentialsModel.preferenceKey)
        let on = model(keys: keys)
        XCTAssertTrue(on.isEnabled, "turning off stays possible")
        XCTAssertTrue(on.note.hasSuffix(" Kept: GitFetchFirst, SplaySeconds."), on.note)
    }

    func testAManagedKeyIsNeverWritten() {
        defaults.forced = [EssentialsModel.preferenceKey]
        let model = model(keys: keys)
        XCTAssertFalse(model.isEnabled)
        model.set(false)
        XCTAssertNil(defaults.values[EssentialsModel.preferenceKey])
        XCTAssertEqual(model.note, "Managed by profile.")
    }

    func testFixesNeedsSelectedListedAndUnforced() {
        let key = "GitFetchFirst"
        XCTAssertTrue(EssentialsModel.fixes(key, defaults: defaults, keys: keys, configURL: nowhere))
        XCTAssertFalse(
            EssentialsModel.fixes("GitIgnoreRepos", defaults: defaults, keys: keys, configURL: nowhere),
            "an open key"
        )
        defaults.forced = [key]
        XCTAssertFalse(
            EssentialsModel.fixes(key, defaults: defaults, keys: keys, configURL: nowhere),
            "a profile's value wins"
        )
        defaults.forced = []
        defaults.values[EssentialsModel.preferenceKey] = false
        XCTAssertFalse(EssentialsModel.fixes(key, defaults: defaults, keys: keys, configURL: nowhere))
    }

    /// The keys reach the switch from dependencies.json, through the Setup tab's model.
    func testTheSetupModelTakesTheKeysFromTheManifest() {
        var published: [String]? = nil
        let defaults = LayoutPreferences()
        defaults.values[EssentialsModel.preferenceKey] = false
        let model = LayoutFixtures.setupModel(defaults: defaults, essentialsKeys: { published })
        XCTAssertFalse(model.essentials.isEnabled)
        published = keys
        model.reload()
        XCTAssertTrue(model.essentials.isEnabled)
        XCTAssertEqual(model.essentials.valueCount, 4)
    }
}
