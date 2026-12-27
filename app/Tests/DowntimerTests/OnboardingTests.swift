import AppKit
import XCTest

@testable import Downtimer

/// A fixture computer for `ToolProbe`: which paths exist, what each plist says, and a runner
/// that fails the test if it is ever asked to execute a `/usr/bin` stub.
private final class FixtureHost {
    var files: Set<String> = []
    var links: [String: String] = [:]
    var plists: [String: [String: Any]] = [:]
    var overrides: [String: String] = [:]
    /// What `xcode-select -p` answers; nil is the exit status 2 it gives with no tools.
    var developerDirectory: String?
    var pythonOutput: String?
    /// The last run's counts; never the host's status.json.
    var wouldAdd: ToolProbe.WouldAdd = [:]
    /// AutoPkg's preference domain; never the host's.
    var autopkgPreferences: [String: Any] = [:]
    private(set) var ran: [[String]] = []

    var environment: ToolProbe.Environment {
        ToolProbe.Environment(
            override: { self.overrides[$0.name] },
            fileExists: { self.files.contains($0) },
            resolveSymlinks: { self.links[$0] ?? $0 },
            readPlist: { self.plists[$0] },
            run: { argv in
                self.ran.append(argv)
                if ToolProbe.shims.contains(argv[0]) {
                    XCTFail("executed the stub \(argv[0]), which raises the install dialog")
                    return nil
                }
                if argv[0] == ToolProbe.xcodeSelect {
                    return self.developerDirectory.map { (0, $0 + "\n") } ?? (2, "error")
                }
                return self.pythonOutput.map { (0, $0) }
            },
            wouldAdd: { self.wouldAdd },
            autopkgPreference: { self.autopkgPreferences[$0] }
        )
    }

    /// Everything the default paths name, with MacAdmins Python at `version`, and the Command
    /// Line Tools' git file. `xcode-select` still answers no tools, so the Git light's `git`
    /// stays missing: that probe asks the developer directory, not this file.
    static func complete(pythonVersion version: String = "3.15.1") -> FixtureHost {
        let host = FixtureHost()
        let app = "/Library/ManagedFrameworks/Python/Python3.framework/Versions/Current/"
            + "Resources/Python.app"
        host.files = Set(ToolProbe.tools.map(\.defaultPath) + [ToolProbe.commandLineToolsGit])
        host.links["/usr/local/bin/managed_python3"] = app + "/Contents/MacOS/Python"
        host.plists[app + "/Contents/Info.plist"] = ["CFBundleShortVersionString": version]
        host.addRecipeRepos(ToolProbe.setupRecipeRepos)
        return host
    }

    static let recipeReposFolder = "/Users/fixture/Library/AutoPkg/RecipeRepos/"

    /// Each repo as `repo-add` records it: a `RECIPE_REPOS` key and a directory on disk.
    func addRecipeRepos(_ names: [String]) {
        var repos = autopkgPreferences["RECIPE_REPOS"] as? [String: Any] ?? [:]
        for name in names {
            let path = Self.recipeReposFolder + ToolProbe.recipeRepoPrefix + name
            repos[path] = ["URL": "https://github.com/autopkg/\(name)"]
            files.insert(path)
        }
        autopkgPreferences["RECIPE_REPOS"] = repos
    }
}

final class ToolProbeTests: XCTestCase {
    func testAFullToolsetIsCompleteAndTheGitLightIsNotProbedWhileOff() {
        let host = FixtureHost.complete()
        let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertFalse(result.setupIncomplete, result.missing.map(\.line).joined())
        XCTAssertFalse(result.findings.contains { $0.tool.name == "git" })
        let python = result.findings.first { $0.tool.name == "managed_python3" }
        XCTAssertEqual(python?.presence, .present(version: "3.15.1"))
        XCTAssertTrue(host.ran.isEmpty, "nothing executed: \(host.ran)")
    }

    /// The glossary's rule: Git off, the triangle follows the minimum (the interpreter and
    /// AutoPkg); Git on, it follows git alone, because a working Git light owns the middle.
    func testTheTriangleFollowsTheMinimumOrGitAndNeverOsquery() {
        let osquery = FixtureHost.complete()
        osquery.files.remove("/usr/local/bin/osqueryi")
        let noOsquery = ToolProbe.probe(gitEnabled: false, environment: osquery.environment)
        XCTAssertTrue(noOsquery.setupIncomplete, "the Setup row still names it")
        XCTAssertFalse(noOsquery.drawsTriangle(gitEnabled: false), "osquery is not the minimum")

        let autopkg = FixtureHost.complete()
        autopkg.files.remove("/usr/local/bin/autopkg")
        autopkg.developerDirectory = "/Library/Developer/CommandLineTools"
        autopkg.files.formUnion([
            "/Library/Developer/CommandLineTools", "/Library/Developer/CommandLineTools/usr/bin/git",
        ])
        XCTAssertTrue(
            ToolProbe.probe(gitEnabled: false, environment: autopkg.environment)
                .drawsTriangle(gitEnabled: false)
        )
        XCTAssertFalse(
            ToolProbe.probe(gitEnabled: true, environment: autopkg.environment)
                .drawsTriangle(gitEnabled: true),
            "a working Git light keeps the middle"
        )

        // Without the Command Line Tools' git, git resolves to the stub, and `xcode-select`
        // answers no tools, so git is missing: the stub proves nothing.
        let git = FixtureHost.complete()
        git.files.remove(ToolProbe.commandLineToolsGit)
        XCTAssertTrue(
            ToolProbe.probe(gitEnabled: true, environment: git.environment)
                .drawsTriangle(gitEnabled: true)
        )
    }

    /// git's default is the Command Line Tools' copy when that file exists, read by the file
    /// existing and never run; a configured `GitPath` still wins.
    /// `RECIPE_REPOS` keys and `RECIPE_SEARCH_DIRS` entries as `resolutions.added_recipe_repos`
    /// reads them: the prefix stripped and lower-cased, and only a directory that exists.
    func testRecipeReposAreReadAsTheDaemonReadsThem() {
        let host = FixtureHost.complete()
        host.autopkgPreferences = [:]
        host.files = host.files.filter { !$0.hasPrefix(FixtureHost.recipeReposFolder) }
        XCTAssertEqual(
            ToolProbe.probe(gitEnabled: false, environment: host.environment).missingRecipeRepos,
            ["recipes", "smithjw-recipes"]
        )
        let folder = FixtureHost.recipeReposFolder
        host.autopkgPreferences = [
            "RECIPE_REPOS": [folder + "com.github.autopkg.recipes": [:]],
            "RECIPE_SEARCH_DIRS": [
                ".", folder + "com.github.autopkg.SmithJW-Recipes", "/elsewhere/Recipes",
            ],
        ]
        host.files.formUnion([
            folder + "com.github.autopkg.SmithJW-Recipes", "/elsewhere/Recipes",
        ])
        let gone = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertEqual(gone.missingRecipeRepos, ["recipes"], "named, but not on disk")
        XCTAssertTrue(gone.recipeReposMissing)
        XCTAssertTrue(gone.setupIncomplete)
        XCTAssertFalse(gone.drawsTriangle(gitEnabled: false), "repos never raise the triangle")
        host.files.insert(folder + "com.github.autopkg.recipes")
        let added = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertEqual(added.missingRecipeRepos, [])
        XCTAssertFalse(added.setupIncomplete)
    }

    func testGitPrefersTheCommandLineToolsCopyWithoutRunningIt() {
        let host = FixtureHost.complete()
        let found = ToolProbe.probe(gitEnabled: true, environment: host.environment)
        let git = found.findings.first { $0.tool.name == "git" }
        XCTAssertEqual(git?.path, ToolProbe.commandLineToolsGit)
        XCTAssertEqual(git?.isPresent, true)
        XCTAssertFalse(found.drawsTriangle(gitEnabled: true))
        XCTAssertFalse(host.ran.contains { $0.first?.hasSuffix("git") == true }, "git was run")

        host.files.insert("/opt/custom/git")
        host.overrides["git"] = "/opt/custom/git"
        let configured = ToolProbe.probe(gitEnabled: true, environment: host.environment)
        XCTAssertEqual(configured.findings.first { $0.tool.name == "git" }?.path, "/opt/custom/git")
    }

    func testAMissingToolIsNamedWithWhatItUnlocks() {
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/autopkg")
        let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertTrue(result.setupIncomplete)
        XCTAssertEqual(result.missing.map(\.tool.name), ["autopkg"])
        XCTAssertEqual(
            result.hints(forLight: "thirdparty"),
            ["Add AutoPkg to check more apps against their recipes"]
        )
        XCTAssertEqual(result.hints(forLight: "apple"), [])
    }

    /// The operator's wording with a measured count, and the wording without one whenever the
    /// last run did not count the kind, counted none, or never ran: never "0 more".
    func testAHintStatesTheMeasuredCountAndKeepsItsWordingWithoutOne() {
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/autopkg")
        host.files.remove("/usr/local/bin/osqueryi")
        func hints() -> [String] {
            let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
            return result.hints(forLight: "thirdparty") + result.hints(forLight: "apple")
        }
        let unmeasured = [
            "Add AutoPkg to check more apps against their recipes",
            "Add osquery to compare macOS with SOFA's release feed",
        ]
        XCTAssertEqual(hints(), unmeasured)
        host.wouldAdd = ["autopkg": ["apps": 0, "cli_tools": 0], "osqueryi": [:]]
        XCTAssertEqual(hints(), unmeasured, "zero and empty read as no number")
        host.wouldAdd = ["autopkg": ["apps": 12], "osqueryi": ["apps": 1]]
        XCTAssertEqual(hints(), [
            "Add AutoPkg to check 12 more apps against their recipes",
            "Add osquery to compare macOS with SOFA's release feed and read when 1 app was last used",
        ])
        host.wouldAdd = ["autopkg": ["apps": 12, "cli_tools": 21, "packages": 18]]
        XCTAssertEqual(
            hints().first,
            "Add AutoPkg to check 12 more apps, 21 CLI tools and 18 packages against their recipes"
        )
        host.wouldAdd = ["autopkg": ["cli_tools": 1, "packages": 18]]
        XCTAssertEqual(
            hints().first, "Add AutoPkg to check 1 more CLI tool and 18 packages against their recipes"
        )
    }

    /// The Command Line Tools' git is the setup bar's third milestone: present by its file, and
    /// never executed, so no install dialog is raised to find out.
    func testTheCommandLineToolsGitIsAFileAndNeverRun() {
        let host = FixtureHost.complete()
        XCTAssertEqual(
            ToolProbe.probe(gitEnabled: false, environment: host.environment).commandLineToolsGit,
            true
        )
        host.files.remove(ToolProbe.commandLineToolsGit)
        XCTAssertEqual(
            ToolProbe.probe(gitEnabled: false, environment: host.environment).commandLineToolsGit,
            false
        )
        XCTAssertFalse(host.ran.contains { $0.first == ToolProbe.commandLineToolsGit })
        XCTAssertNil(ToolProbe.Result.unprobed.commandLineToolsGit, "unprobed is unknown")
    }

    func testAnInterpreterBelowTheFloorIsNotFullPower() {
        let host = FixtureHost.complete(pythonVersion: "3.14.5")
        let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertEqual(result.missing.map(\.tool.name), ["managed_python3"])
        XCTAssertTrue(result.missing[0].line.contains("3.14.5 is below 3.15"))
    }

    func testTheFrameworkDirectoryNamesTheVersionWithoutAPlist() {
        let host = FixtureHost.complete()
        host.plists.removeAll()
        host.links["/usr/local/bin/managed_python3"] =
            "/Library/ManagedFrameworks/Python/Python3.framework/Versions/3.16/bin/python3"
        let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        let python = result.findings.first { $0.tool.name == "managed_python3" }
        XCTAssertEqual(python?.presence, .present(version: "3.16"))
    }

    func testAPathOverrideIsProbedInsteadOfTheDefault() {
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/osqueryi")
        host.overrides["osqueryi"] = "/opt/osquery/bin/osqueryi"
        host.files.insert("/opt/osquery/bin/osqueryi")
        let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertFalse(result.setupIncomplete, result.missing.map(\.line).joined())
    }

    /// The stub exists on every Mac, so its presence proves nothing, and running it without the
    /// tools raises the install dialog. The runner fails the test if it is executed.
    func testGitIsMissingWithoutTheCommandLineToolsAndTheStubIsNeverRun() {
        let host = FixtureHost.complete()
        host.files.remove(ToolProbe.commandLineToolsGit)
        let result = ToolProbe.probe(gitEnabled: true, environment: host.environment)
        XCTAssertEqual(result.missing.map(\.tool.name), ["git"])
        XCTAssertTrue(result.missing[0].line.contains("Command Line Tools are not installed"))
        XCTAssertEqual(host.ran, [[ToolProbe.xcodeSelect, "-p"]])
    }

    /// A Mac with Xcode and without the Command Line Tools: git resolves to the stub, and the
    /// developer directory `xcode-select` names has the git behind it.
    func testGitIsPresentWhenTheDeveloperDirectoryHasIt() {
        let host = FixtureHost.complete()
        host.files.remove(ToolProbe.commandLineToolsGit)
        let xcode = "/Applications/Xcode.app/Contents/Developer"
        host.developerDirectory = xcode
        host.files.formUnion([xcode, xcode + "/usr/bin/git"])
        let result = ToolProbe.probe(gitEnabled: true, environment: host.environment)
        XCTAssertFalse(result.setupIncomplete, result.missing.map(\.line).joined())
        XCTAssertEqual(host.ran, [[ToolProbe.xcodeSelect, "-p"]], "git itself is never run")
    }

    /// An interpreter whose version no file states is asked with `-V`, but never the stub
    /// without the tools behind it.
    func testAnInterpreterThatIsTheStubIsNotRunWithoutTheCommandLineTools() {
        let host = FixtureHost.complete()
        host.overrides["managed_python3"] = "/usr/bin/python3"
        // The stub is on every Mac, so its existing says nothing about the tools behind it.
        host.files.insert("/usr/bin/python3")
        host.pythonOutput = "Python 3.15.0"
        let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertEqual(result.missing.map(\.tool.name), ["managed_python3"])
        XCTAssertFalse(host.ran.contains { $0.first == "/usr/bin/python3" })
    }

    func testAnInterpreterWithNoStatedVersionIsAsked() {
        let host = FixtureHost.complete()
        host.overrides["managed_python3"] = "/opt/python/bin/python3"
        host.files.insert("/opt/python/bin/python3")
        host.pythonOutput = "Python 3.15.2"
        let result = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        let python = result.findings.first { $0.tool.name == "managed_python3" }
        XCTAssertEqual(python?.presence, .present(version: "3.15.2"))
        XCTAssertEqual(host.ran, [["/opt/python/bin/python3", "-V"]])
    }

    func testVersionsCompareNumerically() {
        XCTAssertTrue(ToolProbe.isBelow("3.9", "3.15"))
        XCTAssertFalse(ToolProbe.isBelow("3.15", "3.15"))
        XCTAssertFalse(ToolProbe.isBelow("3.15.1", "3.15"))
        XCTAssertTrue(ToolProbe.isBelow("3.14.5", "3.15"))
    }
}

/// The menubar's middle position and the menu rows that go with it.
@MainActor
final class SetupIndicatorTests: XCTestCase {
    func testTheTriangleIsDrawnIffSetupIsIncomplete() {
        let states: [LightState] = [.pass, .fail, .pass]
        for gitEnabled in [false, true] {
            let incomplete = IndicatorSlot.layout(
                states: states, gitEnabled: gitEnabled, setupIncomplete: true
            )
            XCTAssertEqual(incomplete[1], .setup)
            let complete = IndicatorSlot.layout(
                states: states, gitEnabled: gitEnabled, setupIncomplete: false
            )
            XCTAssertNotEqual(complete[1], .setup)
            XCTAssertEqual([complete[0], complete[2]], [.light(.pass), .light(.pass)])
        }
    }

    func testTheMiddleLightIsDrawnOnlyWhenOptedIn() {
        let states: [LightState] = [.pass, .fail, .pass]
        XCTAssertEqual(
            IndicatorSlot.layout(states: states, gitEnabled: false, setupIncomplete: false)[1],
            .empty
        )
        XCTAssertEqual(
            IndicatorSlot.layout(states: states, gitEnabled: true, setupIncomplete: false)[1],
            .light(.fail)
        )
    }

    /// Rendered, not only modeled: the middle position has ink for the triangle, none when
    /// empty, and the triangle leaves the top corners a square would fill.
    func testTheRenderedMiddlePosition() {
        let middle = StatusIndicatorImage.indicatorRect(index: 1, orientation: .horizontal)
        func ink(_ slot: IndicatorSlot, in rect: NSRect) -> Int {
            let image = StatusIndicatorImage.make(
                slots: [.light(.pass), slot, .light(.pass)], orientation: .horizontal
            )
            return Self.opaquePixels(of: image, in: rect)
        }
        XCTAssertGreaterThan(ink(.setup, in: middle), 0, "the triangle draws")
        XCTAssertEqual(ink(.empty, in: middle), 0, "an empty middle draws nothing")
        let topLeft = NSRect(x: middle.minX, y: middle.maxY - 1, width: 1, height: 1)
        XCTAssertEqual(ink(.setup, in: topLeft), 0, "a triangle, not a square")
        XCTAssertGreaterThan(ink(.light(.fail), in: topLeft), 0, "a square fills the corner")
    }

    func testTheSpokenDescriptionNamesTheSetupState() {
        XCTAssertEqual(
            StatusIndicatorImage.accessibilityDescription(slots: [.light(.pass), .setup, .light(.fail)]),
            "Downtimer: pass, setup incomplete, fail"
        )
        XCTAssertEqual(
            StatusIndicatorImage.accessibilityDescription(slots: [.light(.pass), .empty, .light(.fail)]),
            "Downtimer: pass, fail"
        )
    }

    func testTheSetupRowExistsOnlyWhileSomethingIsMissing() {
        let complete = ToolProbe.probe(
            gitEnabled: false, environment: FixtureHost.complete().environment
        )
        XCTAssertNil(AppDelegate.setupMenuItem(probe: complete, target: nil))
        XCTAssertNil(AppDelegate.setupTooltipLine(complete))
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/autopkg")
        let missing = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        let target = NSObject()
        let row = AppDelegate.setupMenuItem(probe: missing, target: target)
        let rowTitle = row?.attributedTitle?.string ?? ""
        XCTAssertTrue(rowTitle.hasPrefix(StatusIndicatorImage.setupMarker), rowTitle)
        let titles = row?.submenu?.items.map { $0.attributedTitle?.string ?? $0.title } ?? []
        XCTAssertTrue(titles.contains { $0.hasPrefix("2. AutoPkg") }, "\(titles)")
        XCTAssertTrue(titles.contains("  Open AutoPkg's Releases Page"), "\(titles)")
        XCTAssertEqual(titles.last, "Open Setup…")
        XCTAssertTrue(row?.submenu?.items.last?.target === target)
    }

    /// Opaque pixels of `image` inside `rect`, at 8x so a 1pt outline is many pixels.
    static func opaquePixels(of image: NSImage, in rect: NSRect) -> Int {
        let scale: CGFloat = 8
        let width = Int(image.size.width * scale), height = Int(image.size.height * scale)
        guard let bitmap = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8,
            samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
            bytesPerRow: width * 4, bitsPerPixel: 32
        ), let bytes = bitmap.bitmapData else { return 0 }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        image.draw(in: NSRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)))
        NSGraphicsContext.restoreGraphicsState()
        var count = 0
        // Rows run top-down in the bitmap and AppKit's y runs bottom-up, so the row is flipped.
        for y in Int(rect.minY * scale)..<Int(rect.maxY * scale) {
            for x in Int(rect.minX * scale)..<Int(rect.maxX * scale) {
                let offset = ((height - 1 - y) * width + x) * 4
                if bytes[offset + 3] > 32 { count += 1 }
            }
        }
        return count
    }
}

/// Settings → Setup's model, over an in-memory domain.
@MainActor
final class SetupModelTests: XCTestCase {
    private var defaults: LayoutPreferences!
    private var changes: [Bool] = []

    override func setUp() {
        super.setUp()
        defaults = LayoutPreferences()
        changes = []
    }

    private func model(directories: Set<String> = []) -> SetupModel {
        SetupModel(environment: SetupModel.Environment(
            defaults: defaults,
            configURL: URL(fileURLWithPath: "/nonexistent/downtimer-config.json"),
            probe: { _ in .unprobed }, essentialsKeys: { nil }, chooseDirectory: { nil },
            isDirectory: { directories.contains($0) },
            changed: { self.changes.append($0) }
        ))
    }

    func testAdvancedIsCollapsedByDefault() {
        XCTAssertFalse(model().advancedExpanded)
    }

    func testTheGitLightIsOffUntilTurnedOn() {
        let setup = model()
        XCTAssertFalse(setup.gitEnabled)
        XCTAssertFalse(AppConfig.gitLightEnabled(
            defaults: defaults, configURL: URL(fileURLWithPath: "/nonexistent/config.json")
        ))
        setup.setGitEnabled(true)
        XCTAssertEqual(defaults.values[AppConfig.gitLightPreferenceKey] as? Bool, true)
        XCTAssertTrue(setup.gitEnabled)
        XCTAssertEqual(changes, [true], "turning it on asks for its first check")
        setup.setGitEnabled(false)
        XCTAssertEqual(changes, [true, false])
    }

    func testAManagedSwitchIsNeverWritten() {
        let managed = ForcedPreferences()
        managed.values[AppConfig.gitLightPreferenceKey] = false
        let setup = SetupModel(environment: SetupModel.Environment(
            defaults: managed, configURL: URL(fileURLWithPath: "/nonexistent/config.json"),
            probe: { _ in .unprobed }, essentialsKeys: { nil }, changed: { _ in }
        ))
        setup.setGitEnabled(true)
        XCTAssertEqual(managed.values[AppConfig.gitLightPreferenceKey] as? Bool, false)
    }

    func testTheSharedSSHLoginIsOnUntilTurnedOff() {
        let setup = model()
        XCTAssertTrue(setup.sshMultiplex)
        XCTAssertFalse(setup.sshMultiplexManaged)
        setup.setSSHMultiplex(false)
        XCTAssertEqual(defaults.values[SetupModel.sshMultiplexPreferenceKey] as? Bool, false)
        XCTAssertFalse(setup.sshMultiplex)
        XCTAssertTrue(setup.status.contains("signs in on its own"))
    }

    func testAProfileForcingTheSharedSSHLoginOffDisablesItsCheckbox() {
        let managed = ForcedPreferences()
        managed.values[SetupModel.sshMultiplexPreferenceKey] = false
        let setup = SetupModel(environment: SetupModel.Environment(
            defaults: managed, configURL: URL(fileURLWithPath: "/nonexistent/config.json"),
            probe: { _ in .unprobed }, essentialsKeys: { nil }, changed: { _ in }
        ))
        XCTAssertTrue(setup.sshMultiplexManaged, "the view disables the checkbox on this")
        XCTAssertFalse(setup.sshMultiplex)
        setup.setSSHMultiplex(true)
        XCTAssertEqual(managed.values[SetupModel.sshMultiplexPreferenceKey] as? Bool, false)
    }

    func testTheSharedSSHLoginHelpStatesWhatItCostsAnAgentUser() {
        let help = SetupModel.sshMultiplexHelp
        XCTAssertTrue(help.contains("without a signature request or a notification"), help)
        XCTAssertTrue(help.contains("one Secretive notification each"), help)
        XCTAssertTrue(RepositoriesModel.unsafeExplanation.contains("shared SSH login"))
    }

    func testRootsStartAtTheDefaultAndAreEditedAsAWholeList() {
        let setup = model(directories: ["/Volumes/Work/src"])
        XCTAssertEqual(setup.roots, SetupModel.defaultRoots)
        setup.addRoot(path: "/Volumes/Work/src")
        XCTAssertEqual(defaults.values[SetupModel.rootsPreferenceKey] as? [String],
                       SetupModel.defaultRoots + ["/Volumes/Work/src"])
        setup.removeRoot(at: 0)
        XCTAssertEqual(setup.roots, ["/Volumes/Work/src"])
        setup.resetRoots()
        XCTAssertNil(defaults.values[SetupModel.rootsPreferenceKey])
        XCTAssertEqual(setup.roots, SetupModel.defaultRoots)
    }

    func testARootThatIsNotAFolderOrIsAlreadyListedIsRefused() {
        let setup = model(directories: [SetupModel.displayPath("~/Library/AutoPkg/RecipeRepos")])
        setup.addRoot(path: "/nowhere")
        XCTAssertNil(defaults.values[SetupModel.rootsPreferenceKey])
        XCTAssertTrue(setup.status.contains("not a folder"))
        setup.addRoot(path: SetupModel.displayPath("~/Library/AutoPkg/RecipeRepos"))
        XCTAssertNil(defaults.values[SetupModel.rootsPreferenceKey])
        XCTAssertTrue(setup.status.contains("already in the list"))
    }

    func testARootThatIsNotAFolderStaysListedAndIsMarked() {
        defaults.values[SetupModel.rootsPreferenceKey] = ["~/Documents/GitHub", "/Volumes/Work/src"]
        let setup = model(directories: ["/Volumes/Work/src"])
        XCTAssertEqual(setup.roots, ["~/Documents/GitHub", "/Volumes/Work/src"])
        XCTAssertFalse(setup.rootExists("~/Documents/GitHub"))
        XCTAssertTrue(setup.rootExists("/Volumes/Work/src"))
    }

    func testTheLastRootCannotBeRemoved() {
        defaults.values[SetupModel.rootsPreferenceKey] = ["/only/one"]
        let setup = model()
        setup.removeRoot(at: 0)
        XCTAssertEqual(setup.roots, ["/only/one"])
        XCTAssertTrue(setup.status.contains("at least one location"))
    }
}

/// A domain where every key is forced, as a configuration profile forces it.
private final class ForcedPreferences: PreferenceStore {
    var values: [String: Any] = [:]
    func object(forKey defaultName: String) -> Any? { values[defaultName] }
    func set(_ value: Any?, forKey defaultName: String) { values[defaultName] = value }
    func removeObject(forKey defaultName: String) { values.removeValue(forKey: defaultName) }
    func objectIsForced(forKey key: String) -> Bool { true }
}

/// The VM case of 2026-12-26: a tool installed after the menu's last probe. The menu, its
/// *Setup* submenu and the setup bar read a fresh probe on every open (`AppDelegate.applyProbe`
/// from `menuNeedsUpdate`), so the next open drops the step, clears its confirmation and fills
/// its segment, and MacAdmins Python arriving queues every light's check (`SetupRecheck`).
@MainActor
final class SetupFreshProbeTests: XCTestCase {
    func testAToolInstalledAfterTheLastProbeLeavesTheMenuOnTheNextOpen() throws {
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/managed_python3")
        let before = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertTrue(before.interpreterMissing)
        let copied = SetupSteps.Action.copyCommand(SetupSteps.pythonCommand)
        let stale = try XCTUnwrap(AppDelegate.setupMenuItem(
            probe: before, target: nil, performed: copied
        ))
        let staleTitles = stale.submenu?.items.map { $0.attributedTitle?.string ?? $0.title } ?? []
        XCTAssertTrue(staleTitles.contains("  Copied: paste it into Terminal"), "\(staleTitles)")
        XCTAssertEqual(
            SetupProgress.state(probe: before, gitEnabled: false, gitHasRun: false).caption,
            "4 of 5 · Next: MacAdmins Python, so checks run"
        )

        host.files.insert("/usr/local/bin/managed_python3")
        let after = ToolProbe.probe(gitEnabled: false, environment: host.environment)
        XCTAssertNil(
            AppDelegate.setupMenuItem(probe: after, target: nil, performed: copied),
            "nothing is missing, so the Setup row leaves the menu"
        )
        let bar = SetupProgress.state(probe: after, gitEnabled: false, gitHasRun: false)
        XCTAssertTrue(bar.isComplete, bar.caption)
        XCTAssertNil(AppDelegate.setupBarMenuItem(bar))
        XCTAssertNil(
            SetupSteps.stillPending(copied, rows: SetupSteps.rows(probe: after)),
            "a present step's Copied line is dropped"
        )
        XCTAssertEqual(
            SetupSteps.stillPending(copied, rows: SetupSteps.rows(probe: before)), copied
        )
        XCTAssertTrue(SetupRecheck.interpreterArrived(previous: before, current: after))
        XCTAssertFalse(SetupRecheck.interpreterArrived(previous: after, current: after))
        XCTAssertFalse(
            SetupRecheck.interpreterArrived(previous: .unprobed, current: after),
            "a launch with Python in place starts nothing"
        )
    }

    func testTheMenuReprobesOnEveryOpen() throws {
        // Read from the source: the fresh probe is the first thing the root menu does.
        let source = try String(contentsOf: URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Sources/Downtimer/AppDelegate.swift"), encoding: .utf8)
        let body = try XCTUnwrap(source.components(separatedBy: "func menuNeedsUpdate(").last)
            .prefix(900)
        XCTAssertTrue(body.contains("applyProbe(ToolProbe.probe(gitEnabled: gitLightEnabled))"))
    }

    func testTheNoStatusRowSaysTheFirstCheckIsRunning() {
        XCTAssertEqual(AppDelegate.noStatusTitle(checking: false), "No status yet — run a check")
        XCTAssertEqual(
            AppDelegate.noStatusTitle(checking: true), "No status yet — the first check is running"
        )
        XCTAssertEqual(FootprintMenu.firstRecording(
            interpreterMissing: false, checked: nil, schedule: nil, now: Date(), running: true
        ), .running)
        XCTAssertEqual(FootprintMenu.placeholder(.running), [
            "No footprint yet: one is recorded when the check running now finishes",
        ])
    }
}

/// The VM case of 2026-12-27: the lights ran during Setup, before osquery, the macadmins extension
/// and AutoPkg, and kept *SOFA not checked* and *autopkg missing* after they were installed. Each
/// step that arrives re-runs the lights it feeds, coalesced and spaced so it never loops.
@MainActor
final class SetupRecheckTests: XCTestCase {
    let allLights = StatusStore.lightOrder
    let lightsWithoutGit = AppConfig.enabledLights(gitEnabled: false)

    fileprivate func probe(_ host: FixtureHost) -> ToolProbe.Result {
        ToolProbe.probe(gitEnabled: false, environment: host.environment)
    }

    func testOsqueryAndItsExtensionArrivingTogetherReRunTheLightsTheyFeedOnce() {
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/osqueryi")
        host.files.remove("/opt/osquery-extensions/macadmins_extension.ext")
        let before = probe(host)
        host.files.insert("/usr/local/bin/osqueryi")
        host.files.insert("/opt/osquery-extensions/macadmins_extension.ext")
        let arrivals = SetupRecheck.arrivals(
            previous: before, current: probe(host), enabled: lightsWithoutGit
        )
        XCTAssertEqual(arrivals.names, ["osquery", "the macadmins extension"])
        XCTAssertEqual(arrivals.lights, ["apple", "thirdparty"])
        var queue = SetupRecheck.Queue()
        queue.add(arrivals)
        XCTAssertEqual(
            queue.note(for: "apple"),
            "re-checking now that Setup added osquery and the macadmins extension"
        )
        let now = Date()
        let taken = queue.take(busy: [], now: now)
        XCTAssertEqual(taken.launch, ["apple", "thirdparty"])
        XCTAssertNil(taken.retryAfter, "nothing is left waiting")
        XCTAssertEqual(queue.take(busy: [], now: now).launch, [], "one run per arrival")
        queue.settle(busy: ["apple"])
        XCTAssertNotNil(queue.note(for: "apple"), "said until its run ends")
        XCTAssertNil(queue.note(for: "thirdparty"))
    }

    func testAutoPkgThenItsRecipeReposEachReRunTheThirdPartyLight() {
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/autopkg")
        host.autopkgPreferences = [:]
        let missing = probe(host)
        host.files.insert("/usr/local/bin/autopkg")
        let installed = probe(host)
        let first = SetupRecheck.arrivals(
            previous: missing, current: installed, enabled: lightsWithoutGit
        )
        XCTAssertEqual(first, SetupRecheck.Arrivals(names: ["AutoPkg"], lights: ["thirdparty"]))
        host.addRecipeRepos(ToolProbe.setupRecipeRepos)
        let added = SetupRecheck.arrivals(
            previous: installed, current: probe(host), enabled: lightsWithoutGit
        )
        XCTAssertEqual(
            added, SetupRecheck.Arrivals(names: ["AutoPkg's recipe repos"], lights: ["thirdparty"])
        )
    }

    func testTheCommandLineToolsReRunTheAppleLightAndTheGitLightOnlyWhenItIsOn() {
        let host = FixtureHost.complete()
        host.files.remove(ToolProbe.commandLineToolsGit)
        let before = probe(host)
        host.files.insert(ToolProbe.commandLineToolsGit)
        let after = probe(host)
        XCTAssertEqual(
            SetupRecheck.arrivals(previous: before, current: after, enabled: allLights).lights,
            ["apple", "git"]
        )
        XCTAssertEqual(
            SetupRecheck.arrivals(previous: before, current: after, enabled: lightsWithoutGit)
                .lights,
            ["apple"]
        )
    }

    func testMacAdminsPythonArrivingReRunsEveryEnabledLight() {
        let host = FixtureHost.complete()
        host.files.remove("/usr/local/bin/managed_python3")
        let before = probe(host)
        host.files.insert("/usr/local/bin/managed_python3")
        let arrivals = SetupRecheck.arrivals(
            previous: before, current: probe(host), enabled: lightsWithoutGit
        )
        XCTAssertEqual(arrivals.lights, lightsWithoutGit)
    }

    func testNothingArrivesAtLaunchOnAPreferenceOrWithoutTheInterpreter() {
        let host = FixtureHost.complete()
        let complete = probe(host)
        XCTAssertEqual(
            SetupRecheck.arrivals(previous: .unprobed, current: complete, enabled: allLights),
            SetupRecheck.Arrivals(), "a launch with every tool in place starts nothing"
        )
        // A path a preference names is a changed setting, which never starts a run.
        host.overrides["osqueryi"] = "/opt/elsewhere/osqueryi"
        let elsewhere = probe(host)
        host.files.insert("/opt/elsewhere/osqueryi")
        XCTAssertTrue(
            SetupRecheck.arrivals(previous: complete, current: elsewhere, enabled: allLights)
                .lights.isEmpty
        )
        // No check runs without the interpreter, so nothing is queued for it.
        let noPython = FixtureHost.complete()
        noPython.files.remove("/usr/local/bin/managed_python3")
        noPython.files.remove("/usr/local/bin/autopkg")
        let before = probe(noPython)
        noPython.files.insert("/usr/local/bin/autopkg")
        XCTAssertTrue(
            SetupRecheck.arrivals(previous: before, current: probe(noPython), enabled: allLights)
                .lights.isEmpty
        )
    }

    func testABusyLightWaitsAndALightReCheckedRecentlyWaitsOutTheSpacing() {
        var queue = SetupRecheck.Queue()
        let now = Date()
        queue.add(SetupRecheck.Arrivals(names: ["AutoPkg"], lights: ["thirdparty"]))
        let busy = queue.take(busy: ["thirdparty"], now: now)
        XCTAssertEqual(busy.launch, [])
        XCTAssertEqual(busy.retryAfter, SetupRecheck.busyRetry)
        XCTAssertEqual(queue.take(busy: [], now: now).launch, ["thirdparty"])
        queue.add(SetupRecheck.Arrivals(names: ["AutoPkg's recipe repos"], lights: ["thirdparty"]))
        let spaced = queue.take(busy: [], now: now.addingTimeInterval(30))
        XCTAssertEqual(spaced.launch, [])
        XCTAssertEqual(spaced.retryAfter, SetupRecheck.minimumSpacing - 30)
        XCTAssertEqual(
            queue.take(busy: [], now: now.addingTimeInterval(SetupRecheck.minimumSpacing)).launch,
            ["thirdparty"]
        )
    }

    func testTheMenuSaysTheLightIsBeingReChecked() {
        let note = SetupRecheck.note(names: ["AutoPkg"])
        XCTAssertEqual(
            AppDelegate.lightRowSuffix(newFindings: 2, progress: nil, snoozed: 0, recheck: note),
            " — re-checking now that Setup added AutoPkg"
        )
        XCTAssertEqual(
            AppDelegate.lightRowSuffix(
                newFindings: 0, progress: "12 of 40 apps", snoozed: 0, recheck: note
            ),
            " — re-checking now that Setup added AutoPkg, 12 of 40 apps"
        )
        XCTAssertEqual(
            AppDelegate.setupRecheckLine(note),
            "Re-checking now that Setup added AutoPkg: the lines below are from before"
        )
    }
}
