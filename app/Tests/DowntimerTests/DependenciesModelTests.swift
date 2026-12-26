import XCTest

@testable import Downtimer

/// Settings → Dependencies, asserted through its model: the view only says how this reads.
@MainActor
final class DependenciesModelTests: XCTestCase {
    private var directory = ""
    private var defaults = LayoutPreferences()
    private var preflights = 0
    private var finishPreflight: (@MainActor (Int32) -> Void)?
    /// The `generated_utc` the fixture manifest reads with; a test moves it to stand for a
    /// `--publish` that replaced dependencies.json.
    private var stamp = "2026-11-20T00:00:00Z"
    /// What dependencies.json reads as instead of the fixture, when a test sets it.
    private var reads: DependencyManifestLoad?
    /// The fixture's `publication_id`; nil reads as a daemon that predates the field.
    private var publication: String?

    override func setUp() {
        super.setUp()
        directory = NSTemporaryDirectory() + "downtimer-dependencies-" + UUID().uuidString
        try? FileManager.default.createDirectory(atPath: directory, withIntermediateDirectories: true)
        defaults = LayoutPreferences()
        preflights = 0
        finishPreflight = nil
        stamp = "2026-11-20T00:00:00Z"
        reads = nil
        publication = nil
    }

    override func tearDown() {
        try? FileManager.default.removeItem(atPath: directory)
        super.tearDown()
    }

    private func executable() -> String {
        let path = directory + "/tool"
        FileManager.default.createFile(atPath: path, contents: Data("#!/bin/sh\n".utf8))
        try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: path)
        return path
    }

    private func model(daemon: (accepted: Bool, reason: String)? = nil) -> DependenciesModel {
        LayoutFixtures.dependenciesModel(
            defaults: defaults,
            preflight: { [weak self] finished in
                self?.preflights += 1
                self?.finishPreflight = finished
                return .started
            },
            askDaemon: { _, _ in daemon },
            load: { [weak self] in
                self?.reads ?? .loaded(LayoutFixtures.manifest(
                    generatedUTC: self?.stamp ?? "", publicationID: self?.publication
                ))
            }
        )
    }

    /// The daemon is asked off the main actor; this waits for its answer to land.
    private func settle(_ model: DependenciesModel, until done: () -> Bool) async {
        for _ in 0..<200 where !done() {
            await Task.yield()
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
    }

    /// The tasks document build.sh bundles, read from the checkout.
    private static let repositoryDocument: String? = try? String(
        contentsOf: URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("docs/common-downtime-tasks.md"),
        encoding: .utf8
    )

    private func shimModel(git: String, python: String? = nil) -> DependenciesModel {
        var paths = ["git": git]
        paths["python3"] = python
        return LayoutFixtures.dependenciesModel(
            load: { .loaded(LayoutFixtures.manifest(resolvedPaths: paths)) },
            walkthroughs: { Self.repositoryDocument }
        )
    }

    func testGitThroughTheShimGetsAdviceThatOpensItsWalkthrough() throws {
        let model = shimModel(git: "/usr/bin/git", python: "/usr/bin/python3")
        let tools = try XCTUnwrap(model.manifest?.tools)
        let git = try XCTUnwrap(tools.first { $0.preferenceKey == "GitPath" })
        let advice = try XCTUnwrap(model.shimAdvice(for: git))
        XCTAssertTrue(advice.contains("40.5ms against 21.2ms"), advice)
        XCTAssertTrue(advice.contains(ToolProbe.commandLineToolsGit), advice)
        XCTAssertFalse(advice.contains("AppleGit"), "the recipe is no longer recommended")
        // A list of the tools other than git that get advice: the python3 shim gets none.
        XCTAssertEqual(tools.filter { $0.name != "git" && model.shimAdvice(for: $0) != nil }, [])
        // Advice, never a failure: the row's verdict is the daemon's, untouched.
        XCTAssertTrue(git.ok)
        let walkthrough = try XCTUnwrap(
            model.gitShimWalkthrough, model.gitShimWalkthroughUnavailableReason
        )
        XCTAssertTrue(walkthrough.hasPrefix("### 26. Git on a Mac with only Xcode"), walkthrough)
        XCTAssertTrue(walkthrough.contains("xcode-select --install"), walkthrough)
    }

    func testGitOffTheShimGetsNoAdvice() throws {
        for path in ["/opt/apple-git/bin/git", "/Library/Developer/CommandLineTools/usr/bin/git"] {
            let model = shimModel(git: path)
            let git = try XCTUnwrap(model.manifest?.tools.first { $0.preferenceKey == "GitPath" })
            XCTAssertNil(model.shimAdvice(for: git), path)
        }
    }

    /// autopkg's and managed_python3's rows remind while AutoPkg is installed and the repo whose
    /// recipe checks them is not added, with Setup's command; other rows never do.
    func testARecipeRepoNotAddedIsAReminderUnderItsTool() throws {
        func manifest(autopkgPresent: Bool) -> DependencyManifestLoad {
            let tools = ["autopkg", "managed_python3", "osqueryi"].map { name in
                """
                {"name":"\(name)","provider":"vendor","required_by":"thirdparty",\
                "default_path":"/usr/local/bin/\(name)","resolved_path":"/usr/local/bin/\(name)",\
                "path_overridden":false,"preference_key":"\(name)Path","minimum_version":"",\
                "found_version":"","signature_pinned":false,\
                "present":\(name != "autopkg" || autopkgPresent),"ok":true,"detail":"","notes":""}
                """
            }
            let json = """
                {"schema":1,"generated_utc":"2026-12-26T00:00:00Z",\
                "preferences_domain":"com.github.arubdesu.downtimer",\
                "preferences_backend":"CFPreferences","tools":[\(tools.joined(separator: ","))]}
                """
            return .loaded(try! JSONDecoder().decode(DependencyManifest.self, from: Data(json.utf8)))
        }
        let model = LayoutFixtures.dependenciesModel(
            load: { manifest(autopkgPresent: true) }, addedRecipeRepos: { ["recipes"] }
        )
        let tools = try XCTUnwrap(model.manifest?.tools)
        // A map from each tool's name to its reminder, nil for none.
        let reminders = Dictionary(uniqueKeysWithValues: tools.map {
            ($0.name, model.recipeRepoReminder(for: $0))
        })
        XCTAssertNil(reminders["autopkg"] ?? nil, "recipes is added")
        XCTAssertNil(reminders["osqueryi"] ?? nil)
        XCTAssertEqual(reminders["managed_python3"] ?? nil, "The smithjw-recipes recipe repo is "
            + "not added, so nothing checks managed_python3 against its recipe. Add it in "
            + "Terminal: autopkg repo-add recipes smithjw-recipes")

        let none = LayoutFixtures.dependenciesModel(
            load: { manifest(autopkgPresent: true) }, addedRecipeRepos: { [] }
        )
        let autopkg = try XCTUnwrap(none.manifest?.tools.first { $0.name == "autopkg" })
        XCTAssertTrue(none.recipeRepoReminder(for: autopkg)?.contains("recipes recipe") ?? false)

        let noAutopkg = LayoutFixtures.dependenciesModel(
            load: { manifest(autopkgPresent: false) }, addedRecipeRepos: { [] }
        )
        XCTAssertTrue(
            try XCTUnwrap(noAutopkg.manifest?.tools).allSatisfy {
                noAutopkg.recipeRepoReminder(for: $0) == nil
            },
            "without AutoPkg, Setup's AutoPkg step says it"
        )
    }

    func testTheShimWalkthroughSaysWhyWhenTheBuildLacksIt() {
        let model = LayoutFixtures.dependenciesModel()
        XCTAssertNil(model.gitShimWalkthrough)
        XCTAssertTrue(model.gitShimWalkthroughUnavailableReason.contains("rebuild"))
    }

    func testPathsOpenLockedSoNothingCanTakeFocus() {
        let model = model()
        XCTAssertFalse(model.unlocked)
        XCTAssertTrue(model.manifest?.tools.allSatisfy { !model.isEditable($0) } ?? false)
        XCTAssertNil(model.firstEditableKey, "a locked tab has no field to focus")
    }

    func testAProfileForcedKeyStaysLockedWhenUnlocked() {
        final class Forced: PreferenceStore {
            func object(forKey defaultName: String) -> Any? { nil }
            func set(_ value: Any?, forKey defaultName: String) {}
            func removeObject(forKey defaultName: String) {}
            func objectIsForced(forKey key: String) -> Bool { key == "GitPath" }
        }
        let model = LayoutFixtures.dependenciesModel(defaults: Forced())
        model.toggleEditing()
        let tools = model.manifest?.tools ?? []
        let git = tools.first { $0.preferenceKey == "GitPath" }!
        XCTAssertTrue(model.isManaged(git))
        XCTAssertFalse(model.isEditable(git), "a write would succeed and change nothing")
        XCTAssertEqual(model.firstEditableKey, "Python3Path", "focus skips the managed field")
    }

    func testATypoIsRefusedAndTheFieldPutBack() {
        let model = model()
        model.toggleEditing()
        let original = model.drafts["GitPath"]
        model.drafts["GitPath"] = directory + "/gitx"
        model.commit("GitPath")
        XCTAssertEqual(model.status, "Not saved - nothing exists at that path: \(directory)/gitx")
        XCTAssertEqual(model.drafts["GitPath"], original)
        XCTAssertNil(defaults.values["GitPath"], "nothing reached the preference domain")
        XCTAssertEqual(preflights, 0)
    }

    func testLeavingAChangedFieldCommitsIt() async {
        // Saving on Return alone discarded an edit made by clicking the next field.
        let model = model()
        model.toggleEditing()
        let path = executable()
        model.focusMoved(to: "GitPath")
        model.drafts["GitPath"] = path
        model.focusMoved(to: "Python3Path")
        await settle(model) { defaults.values["GitPath"] != nil }
        XCTAssertEqual(defaults.values["GitPath"] as? String, path)
        XCTAssertEqual(preflights, 1)
        XCTAssertEqual(model.status, "Saved GitPath. Re-checking dependencies…")
    }

    func testDoneEditingCommitsTheFieldBeingEdited() async {
        let model = model()
        model.toggleEditing()
        let path = executable()
        model.focusMoved(to: "GitPath")
        model.drafts["GitPath"] = path
        model.toggleEditing()
        await settle(model) { defaults.values["GitPath"] != nil }
        XCTAssertEqual(defaults.values["GitPath"] as? String, path)
        XCTAssertFalse(model.unlocked)
    }

    func testLeavingAnUnchangedFieldWritesNothing() {
        let model = model()
        model.toggleEditing()
        model.focusMoved(to: "GitPath")
        model.focusMoved(to: nil)
        XCTAssertTrue(defaults.values.isEmpty)
        XCTAssertEqual(preflights, 0)
    }

    func testAPathTheDaemonRefusesIsNeverStored() async {
        let model = model(daemon: (false, "git: signature does not match its pin"))
        model.toggleEditing()
        let original = model.drafts["GitPath"]
        model.drafts["GitPath"] = executable()
        model.commit("GitPath")
        await settle(model) { model.status.hasPrefix("Not saved") }
        XCTAssertEqual(
            model.status, "Not saved - the daemon refuses it: git: signature does not match its pin"
        )
        XCTAssertNil(defaults.values["GitPath"])
        XCTAssertEqual(model.drafts["GitPath"], original)
    }

    func testResetRemovesTheKeyAndTheFinishedPreflightRebuilds() {
        defaults.values["GitPath"] = "/somewhere/git"
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        XCTAssertNil(defaults.values["GitPath"], "an empty override is removed, not stored")
        XCTAssertEqual(model.status, "Cleared GitPath. Re-checking dependencies…")
        model.drafts["GitPath"] = "typed after the reset"
        stamp = "2026-11-20T00:05:00Z"
        finishPreflight?(0)
        XCTAssertEqual(model.drafts["GitPath"], LayoutFixtures.longPath + "/git", "rebuilt from the manifest")
        XCTAssertTrue(model.status.hasPrefix("Dependency check re-run."))
    }

    func testASaveDuringARunningCheckRunsItOnceMoreAfterIt() {
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        XCTAssertEqual(preflights, 1)
        model.reset("Python3Path")
        model.reset("OsqueryiPath")
        XCTAssertEqual(preflights, 1, "a second process would race the first")
        XCTAssertEqual(
            model.status,
            "Saved OsqueryiPath. Re-checking dependencies once the check already running finishes…"
        )
        stamp = "2026-11-20T00:05:00Z"
        finishPreflight?(0)
        XCTAssertEqual(preflights, 2, "both waiting writes are measured by one more run")
        XCTAssertEqual(model.status, "Cleared OsqueryiPath. Re-checking dependencies…")
        stamp = "2026-11-20T00:06:00Z"
        finishPreflight?(0)
        XCTAssertEqual(preflights, 2, "nothing was written during the second run")
        XCTAssertTrue(model.status.hasPrefix("Dependency check re-run."), model.status)
    }

    func testACheckThatDidNotReplaceTheManifestDoesNotClaimItReran() {
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        finishPreflight?(0)
        XCTAssertEqual(
            model.status,
            "The dependency check finished but did not update dependencies.json, so the table "
                + "above is from before the save."
        )
    }

    func testAnUnreadableManifestShowsItsCauseInsteadOfTheTables() {
        let model = LayoutFixtures.dependenciesModel(
            load: { .unreadable("it is not a JSON object") }
        )
        XCTAssertNil(model.manifest)
        XCTAssertEqual(
            model.load.message,
            "dependencies.json could not be read: it is not a JSON object. Choose \"Run all "
                + "checks\" (⌘R) from the menubar to publish it again."
        )
    }

    func testDoneEditingKeepsTheRefusalItsCommitWrote() {
        let model = model()
        model.toggleEditing()
        model.focusMoved(to: "GitPath")
        model.drafts["GitPath"] = "relative/git"
        model.toggleEditing()
        XCTAssertEqual(
            model.status, "Not saved - needs an absolute path, starting with /: relative/git"
        )
        XCTAssertNil(defaults.values["GitPath"])
    }

    func testAResetMadeWhileAPathIsCheckedIsNotUndoneByTheAnswer() async {
        // The daemon answers only once the test says so, so the Reset lands while it is asking.
        let gate = AnswerGate()
        let model = LayoutFixtures.dependenciesModel(
            defaults: defaults, preflight: { _ in .started },
            askDaemon: { _, _ in await gate.wait(); return (true, "") }
        )
        model.toggleEditing()
        model.drafts["GitPath"] = executable()
        model.commit("GitPath")
        XCTAssertTrue(model.status.hasPrefix("Checking"))
        model.reset("GitPath")
        XCTAssertNil(defaults.values["GitPath"])
        await gate.open()
        await settle(model) { defaults.values["GitPath"] != nil }
        XCTAssertNil(defaults.values["GitPath"], "the accepted answer arrived after the Reset")
        XCTAssertEqual(model.drafts["GitPath"], "")
    }

    func testResetIsOfferedOnlyForAnOverriddenPath() {
        let model = model()
        let tool = model.manifest!.tools[0]
        XCTAssertFalse(model.canReset(tool), "locked")
        model.toggleEditing()
        XCTAssertEqual(model.canReset(tool), tool.pathOverridden)
    }

    func testARunThatLeavesNoManifestDoesNotClaimItReran() {
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        reads = .missing
        finishPreflight?(0)
        XCTAssertFalse(model.status.hasPrefix("Dependency check re-run."), model.status)
        XCTAssertTrue(model.status.contains("No dependencies.json yet"), model.status)
    }

    func testAFieldCommittedWhileAnotherIsCheckedIsCheckedNext() async {
        let gate = AnswerGate()
        let model = LayoutFixtures.dependenciesModel(
            defaults: defaults, preflight: { _ in .started },
            askDaemon: { _, _ in await gate.wait(); return (true, "") }
        )
        let gitPath = executable()
        let pythonPath = directory + "/python"
        FileManager.default.createFile(atPath: pythonPath, contents: Data("#!/bin/sh\n".utf8))
        try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: pythonPath)
        model.toggleEditing()
        model.focusMoved(to: "GitPath")
        model.drafts["GitPath"] = gitPath
        model.focusMoved(to: "Python3Path")
        model.drafts["Python3Path"] = pythonPath
        model.toggleEditing()
        XCTAssertFalse(model.status.hasPrefix("Still checking"), model.status)
        await gate.open()
        await settle(model) { defaults.values["Python3Path"] != nil }
        XCTAssertEqual(defaults.values["GitPath"] as? String, gitPath)
        XCTAssertEqual(defaults.values["Python3Path"] as? String, pythonPath, "B's edit was lost")
    }

    func testTwoPublicationsInOneSecondAreToldApartByTheirID() {
        publication = "first"
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        publication = "second"
        finishPreflight?(0)
        XCTAssertTrue(model.status.hasPrefix("Dependency check re-run."), model.status)
    }

    func testTheSamePublicationIDIsNotARerunWhateverTheStamp() {
        publication = "kept"
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        stamp = "2026-11-20T00:05:00Z"
        finishPreflight?(0)
        XCTAssertTrue(model.status.contains("did not update dependencies.json"), model.status)
    }

    func testANonZeroExitIsNotARerunEvenWithANewManifest() {
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        stamp = "2026-11-20T00:05:00Z"
        finishPreflight?(2)
        XCTAssertEqual(
            model.status,
            "The dependency check exited with status 2 and did not update dependencies.json, so "
                + "nothing shown here is its result."
        )
    }

    func testTheMissingManifestMessageNamesTheMenuRowAndItsShortcut() {
        XCTAssertEqual(
            DependencyManifestLoad.missing.message,
            "No dependencies.json yet. Choose \"Run all checks\" (⌘R) from the menubar, or "
                + "wait for the next scheduled run."
        )
        XCTAssertTrue(
            DependencyManifestLoad.missing.message?.contains(AppDelegate.runAllChecksTitle) == true
        )
    }

    func testEachWindowSessionStartsLockedOverTheLatestManifest() {
        let model = model()
        model.toggleEditing()
        model.drafts["GitPath"] = "typed and abandoned"
        stamp = "2026-11-20T00:05:00Z"
        model.beginSession()
        XCTAssertFalse(model.unlocked, "a reopened window was still unlocked")
        XCTAssertEqual(model.manifest?.generatedUTC, "2026-11-20T00:05:00Z")
        XCTAssertEqual(model.drafts["GitPath"], LayoutFixtures.longPath + "/git")
    }

    func testAReloadAfterACheckLeavesEditingUnlocked() {
        let model = model()
        model.toggleEditing()
        model.reset("GitPath")
        finishPreflight?(0)
        XCTAssertTrue(model.unlocked, "a reload mid-edit locked the fields")
    }
}

/// Keeps a fake daemon's answer until the test opens it.
private actor AnswerGate {
    private var isOpen = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        if isOpen { return }
        await withCheckedContinuation { waiting.append($0) }
    }

    func open() {
        isOpen = true
        waiting.forEach { $0.resume() }
        waiting = []
    }
}
