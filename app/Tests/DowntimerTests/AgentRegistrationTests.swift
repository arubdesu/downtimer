import AppKit
import ServiceManagement
import XCTest
@testable import Downtimer

/// The parts of `AgentRegistration` that do not touch the system.
///
/// `register()` and `status` are deliberately not exercised: they reach Background Task
/// Management, which would mean a suite that registers login items on whoever runs it and
/// answers differently depending on what System Settings already has. That is the same rule
/// as not touching `NSApp` from a test. What is left is still worth pinning, because every one
/// of these is a string another component or a person has to act on.
final class AgentRegistrationTests: XCTestCase {
    func testEveryPlistNameMatchesAnAgentLabel() {
        // The label is the file name without its extension, and launchd, the menu and the
        // cleanup command all derive from it. A plist renamed without its label is the bug.
        for name in AgentRegistration.plistNames {
            XCTAssertTrue(name.hasPrefix("com.github.arubdesu.downtimer."), name)
            XCTAssertTrue(name.hasSuffix(".plist"), name)
        }
        XCTAssertEqual(AgentRegistration.plistNames.count, 4)
    }

    func testTheMenubarAgentIsRegisteredFirst() {
        // Ordered so a partial failure still leaves the icon that reports the failure.
        XCTAssertEqual(
            AgentRegistration.plistNames.first, "com.github.arubdesu.downtimer.app.plist"
        )
    }

    func testLegacyPathsPointAtWhereThePreviousVersionInstalled() {
        XCTAssertEqual(AgentRegistration.legacyPlistPaths.count, 4)
        for path in AgentRegistration.legacyPlistPaths {
            XCTAssertTrue(path.hasPrefix("/Library/LaunchAgents/"), path)
        }
    }

    func testCleanupUnloadsBeforeRemoving() {
        // Order is the whole correctness of this command. Removing the file first leaves the job
        // loaded for the rest of the session, so the upgrade looks done while the old agents
        // keep firing - which is the failure the command exists to prevent.
        let command = AgentRegistration.legacyCleanupCommand(
            for: ["/Library/LaunchAgents/com.github.arubdesu.downtimer.app.plist"]
        )
        let bootout = command.range(of: "bootout")
        let removal = command.range(of: "sudo rm")
        XCTAssertNotNil(bootout)
        XCTAssertNotNil(removal)
        if let bootout, let removal {
            XCTAssertTrue(bootout.lowerBound < removal.lowerBound, command)
        }
    }

    func testCleanupQuotesEveryPathItHandsToAShell() {
        // A path reaches the operator's shell here. `Some Agent.plist` would break the line, and
        // the repository's rule is that anything handed to a shell is quoted per argument.
        let command = AgentRegistration.legacyCleanupCommand(
            for: ["/Library/LaunchAgents/a b.plist", "/Library/LaunchAgents/c.plist"]
        )
        XCTAssertTrue(command.contains("\"/Library/LaunchAgents/a b.plist\""), command)
        XCTAssertTrue(command.contains("\"/Library/LaunchAgents/c.plist\""), command)
    }

    func testCleanupNamesTheLabelNotTheFileInBootout() {
        let command = AgentRegistration.legacyCleanupCommand(
            for: ["/Library/LaunchAgents/com.github.arubdesu.downtimer.git.plist"]
        )
        XCTAssertTrue(command.contains("gui/$UID/com.github.arubdesu.downtimer.git\""), command)
        // Asserted against the bootout line alone. `.plist` belongs on the `rm` line and only
        // there, so searching the whole command cannot tell the two apart - which is what the
        // first version of this test got wrong.
        let bootoutLine = command.split(separator: "\n").first { $0.contains("bootout") }
        XCTAssertNotNil(bootoutLine)
        // `bootout` takes a service target, so a `.plist` suffix there is silently wrong.
        XCTAssertFalse(bootoutLine?.contains(".plist") ?? true, String(bootoutLine ?? ""))
    }

    func testDescribeNamesTheAgentAndItsState() {
        let outcome = AgentRegistration.Outcome(
            plistName: "com.github.arubdesu.downtimer.apple.plist",
            registered: false,
            status: .requiresApproval,
            failure: nil
        )
        let line = AgentRegistration.describe(outcome)
        XCTAssertTrue(line.contains("com.github.arubdesu.downtimer.apple"), line)
        XCTAssertTrue(line.contains("requires approval"), line)
    }

    func testOnlyPlistsOnDiskAreReportedAsLeftBehind() {
        // The disk is the evidence: `statusForLegacyPlist` answered `.notRegistered` for a path
        // that never existed, so asking it reported four stranded agents on every Mac.
        let appPath = "/Library/LaunchAgents/com.github.arubdesu.downtimer.app.plist"
        XCTAssertEqual(AgentRegistration.legacyPlistsOnDisk(fileExists: { $0 == appPath }), [appPath])
        XCTAssertEqual(AgentRegistration.legacyPlistsOnDisk(fileExists: { _ in false }), [])
    }

    func testTheWarningNeverSaysTheOldAgentsRunAlongside() {
        let warning = AgentRegistration.legacyWarning(
            ["/Library/LaunchAgents/com.github.arubdesu.downtimer.app.plist"]
        ) ?? ""
        XCTAssertFalse(warning.contains("alongside"), warning)
        XCTAssertTrue(warning.contains("refuses to register"), warning)
        XCTAssertTrue(warning.contains("sudo rm"), warning)
        XCTAssertNil(AgentRegistration.legacyWarning([]))
    }

    func testAFailureNamesTheCauseItCouldBe() {
        let outcome = AgentRegistration.Outcome(
            plistName: "com.github.arubdesu.downtimer.git.plist",
            registered: false,
            status: .notRegistered,
            failure: "Operation not permitted"
        )
        let onDisk = AgentRegistration.describe(outcome, legacyOnDisk: true)
        XCTAssertTrue(onDisk.contains("Operation not permitted"), onDisk)
        XCTAssertTrue(onDisk.contains("old plist with this label"), onDisk)
        // Nothing on disk to blame, so the leftover record is offered as a possibility only.
        let gone = AgentRegistration.describe(outcome)
        XCTAssertTrue(gone.contains("may still have its record"), gone)
        XCTAssertTrue(gone.contains("logging out and back in"), gone)
    }

    func testAnEnabledAgentIsNotCalledBlocked() {
        let outcome = AgentRegistration.Outcome(
            plistName: "com.github.arubdesu.downtimer.git.plist",
            registered: true,
            status: .enabled,
            failure: nil
        )
        let line = AgentRegistration.describe(outcome, legacyOnDisk: true)
        XCTAssertFalse(line.contains("blocked"), line)
        XCTAssertFalse(line.contains("may still have"), line)
    }

    func testTheMenubarAgentNeverUnregistersItself() {
        // Measured 2026-10-22: the agent's own launch unregistered its label and launchd
        // removed the job it was running as.
        let label = "com.github.arubdesu.downtimer.app"
        XCTAssertFalse(
            AgentRegistration.shouldReregister(plistName: label + ".plist", runningAs: label)
        )
        XCTAssertTrue(
            AgentRegistration.shouldReregister(
                plistName: "com.github.arubdesu.downtimer.git.plist", runningAs: label
            ),
            "the other three may still be re-registered when the gate says they are due"
        )
    }

    func testACopyOpenedByHandReregistersAllFour() {
        // `0` from a shell; the `application.` form is what a Finder launch had, measured.
        for runningAs in [nil, "0", Self.finderServiceName] {
            for name in AgentRegistration.plistNames {
                XCTAssertTrue(
                    AgentRegistration.shouldReregister(plistName: name, runningAs: runningAs),
                    "\(name) with XPC_SERVICE_NAME \(runningAs ?? "unset")"
                )
            }
        }
    }

    func testDescribeCarriesTheFailureWhenThereIsOne() {
        let outcome = AgentRegistration.Outcome(
            plistName: "com.github.arubdesu.downtimer.git.plist",
            registered: false,
            status: .notRegistered,
            failure: "Operation not permitted"
        )
        let line = AgentRegistration.describe(outcome)
        XCTAssertTrue(line.contains("not registered"), line)
        XCTAssertTrue(line.contains("Operation not permitted"), line)
    }

    /// What `XPC_SERVICE_NAME` read in a copy opened from Finder, measured 2026-10-27.
    static let finderServiceName = "application.com.github.arubdesu.downtimer.62387128.62387133"
}

/// A preference domain that lives in memory and nowhere else.
///
/// Not `UserDefaults(suiteName:)`, which leaves its plist in `~/Library/Preferences` even after
/// `removePersistentDomain`.
private final class InMemoryPreferences: PreferenceStore {
    var values: [String: Any] = [:]

    func object(forKey defaultName: String) -> Any? { values[defaultName] }
    func set(_ value: Any?, forKey defaultName: String) { values[defaultName] = value }
    func removeObject(forKey defaultName: String) { values.removeValue(forKey: defaultName) }
    func objectIsForced(forKey key: String) -> Bool { false }
}

/// The build gate: which agents a launch unregisters and registers again, decided without
/// touching `SMAppService`.
final class RegistrationGateTests: XCTestCase {
    private let menubar = "com.github.arubdesu.downtimer.app.plist"
    private let git = "com.github.arubdesu.downtimer.git.plist"
    private let built = AgentRegistration.Build(
        version: "20261027.0038", path: "/Applications/Downtimer.app"
    )
    private var allEnabled: [String: SMAppService.Status] {
        // Every plist name mapped to `.enabled`.
        Dictionary(uniqueKeysWithValues: AgentRegistration.plistNames.map { ($0, .enabled) })
    }

    func testTheSameBuildWithEveryAgentEnabledCallsNothing() {
        let identities = [
            nil, "0", AgentRegistrationTests.finderServiceName, AgentRegistration.menubarLabel,
        ]
        for runningAs in identities {
            let due = AgentRegistration.plistsToReregister(
                statuses: allEnabled, last: built, running: built, runningAs: runningAs
            )
            XCTAssertEqual(due, [], "XPC_SERVICE_NAME \(runningAs ?? "unset")")
        }
    }

    func testADifferentBuildReregistersEveryAgent() {
        let older = AgentRegistration.Build(version: "20261026.2359", path: built.path)
        let due = AgentRegistration.plistsToReregister(
            statuses: allEnabled, last: older, running: built, runningAs: "0"
        )
        XCTAssertEqual(due, AgentRegistration.plistNames)
    }

    func testADifferentPathReregistersEveryAgent() {
        // Same stamp, another bundle: registration belongs to the bundle that made it.
        let elsewhere = AgentRegistration.Build(
            version: built.version, path: "/Users/me/Applications/Downtimer.app"
        )
        let due = AgentRegistration.plistsToReregister(
            statuses: allEnabled, last: elsewhere, running: built, runningAs: nil
        )
        XCTAssertEqual(due, AgentRegistration.plistNames)
    }

    func testNoRecordOrNoBuildStampIsNotAMatch() {
        let unrecorded = AgentRegistration.plistsToReregister(
            statuses: allEnabled, last: nil, running: built, runningAs: nil
        )
        XCTAssertEqual(unrecorded, AgentRegistration.plistNames, "nothing recorded yet")
        let unstamped = AgentRegistration.plistsToReregister(
            statuses: allEnabled, last: nil, running: nil, runningAs: nil
        )
        XCTAssertEqual(unstamped, AgentRegistration.plistNames, "an unbundled run")
    }

    func testOneAgentNotEnabledIsTheOnlyOneReregistered() {
        for status in [SMAppService.Status.requiresApproval, .notRegistered, .notFound] {
            var statuses = allEnabled
            statuses[git] = status
            let due = AgentRegistration.plistsToReregister(
                statuses: statuses, last: built, running: built, runningAs: "0"
            )
            XCTAssertEqual(due, [git], "git at \(AgentRegistration.statusText(status))")
        }
        // A status that was never read is not `.enabled` either.
        var missing = allEnabled
        missing.removeValue(forKey: git)
        XCTAssertEqual(
            AgentRegistration.plistsToReregister(
                statuses: missing, last: built, running: built, runningAs: "0"
            ),
            [git]
        )
    }

    func testTheSelfAgentIsNeverReregistered() {
        let label = AgentRegistration.menubarLabel
        let older = AgentRegistration.Build(version: "20261026.2359", path: built.path)
        let changed = AgentRegistration.plistsToReregister(
            statuses: allEnabled, last: older, running: built, runningAs: label
        )
        XCTAssertEqual(changed, Array(AgentRegistration.plistNames.dropFirst()))
        var statuses = allEnabled
        statuses[menubar] = .notRegistered
        let disabled = AgentRegistration.plistsToReregister(
            statuses: statuses, last: built, running: built, runningAs: label
        )
        XCTAssertEqual(disabled, [])
    }

    func testTheRecordRoundTripsThroughThePreferenceStore() {
        let defaults = InMemoryPreferences()
        XCTAssertNil(AgentRegistration.lastRegistered(in: defaults))
        AgentRegistration.recordRegistered(built, in: defaults)
        XCTAssertEqual(AgentRegistration.lastRegistered(in: defaults), built)
        XCTAssertNotNil(defaults.values[AgentRegistration.lastRegisteredKey])
    }

    func testAMalformedRecordReadsAsNoRecord() {
        let defaults = InMemoryPreferences()
        let key = AgentRegistration.lastRegisteredKey
        for value: Any in ["20261027.0038", ["Version": "20261027.0038"], ["Path": "/x"], 7] {
            defaults.values[key] = value
            XCTAssertNil(AgentRegistration.lastRegistered(in: defaults), "\(value)")
        }
    }

    func testTheRunningBuildNeedsABuildStamp() {
        let info: [String: Any] = ["CFBundleVersion": "20261027.0038"]
        XCTAssertEqual(
            AgentRegistration.runningBuild(info: info, bundlePath: built.path), built
        )
        XCTAssertNil(AgentRegistration.runningBuild(info: nil, bundlePath: built.path))
        XCTAssertNil(
            AgentRegistration.runningBuild(info: ["CFBundleVersion": ""], bundlePath: built.path)
        )
    }

    func testTheSummarySaysWhetherAnythingWasCalledAndWhy() {
        let idle = AgentRegistration.gateSummary(last: built, running: built, due: [])
        XCTAssertTrue(idle.contains("nothing called"), idle)
        let older = AgentRegistration.Build(version: "20261026.2359", path: built.path)
        let upgrade = AgentRegistration.gateSummary(
            last: older, running: built, due: AgentRegistration.plistNames
        )
        XCTAssertTrue(upgrade.contains("20261026.2359"), upgrade)
        XCTAssertTrue(upgrade.contains("20261027.0038"), upgrade)
        let approval = AgentRegistration.gateSummary(last: built, running: built, due: [git])
        XCTAssertTrue(approval.contains("not enabled: com.github.arubdesu.downtimer.git"), approval)
    }
}

/// The hand-off: whether a copy opened by hand gives the icon to launchd's copy.
final class HandOffTests: XCTestCase {
    private let ownPid: pid_t = 100
    private let label = AgentRegistration.menubarLabel
    private var this: AgentRegistration.RunningCopy {
        let finder = AgentRegistrationTests.finderServiceName
        return .init(pid: ownPid, serviceName: finder, policy: .accessory)
    }
    private var launchd: AgentRegistration.RunningCopy {
        .init(pid: 200, serviceName: label, policy: .accessory)
    }
    private let handLaunches: [String?] = [nil, "0", AgentRegistrationTests.finderServiceName]

    private func decide(
        runningAs: String?, status: SMAppService.Status = .enabled,
        copies: [AgentRegistration.RunningCopy], inUse: AgentRegistration.InUse = .init(),
        waitedOut: Bool = false
    ) -> AgentRegistration.HandOff {
        AgentRegistration.handOff(
            runningAs: runningAs, menubarStatus: status, copies: copies, ownPid: ownPid,
            inUse: inUse, waitedOut: waitedOut
        )
    }

    private func isQuit(_ decision: AgentRegistration.HandOff) -> Bool {
        if case .quit = decision { return true }
        return false
    }

    private func isStay(_ decision: AgentRegistration.HandOff) -> Bool {
        if case .stay = decision { return true }
        return false
    }

    private func isWait(_ decision: AgentRegistration.HandOff) -> Bool {
        if case .wait = decision { return true }
        return false
    }

    private func isWatch(_ decision: AgentRegistration.HandOff) -> Bool {
        if case .watch = decision { return true }
        return false
    }

    func testAHandLaunchQuitsOnceLaunchdsCopyIsRunningAndEnabled() {
        for runningAs in handLaunches {
            let decision = decide(runningAs: runningAs, copies: [this, launchd])
            XCTAssertTrue(isQuit(decision), "\(runningAs ?? "unset"): \(decision)")
        }
    }

    func testLaunchdsOwnCopyNeverHandsOff() {
        // Even with what looks like another launchd copy beside it, and long after the wait.
        let other = AgentRegistration.RunningCopy(pid: 300, serviceName: label, policy: .accessory)
        for waitedOut in [false, true] {
            let decision = decide(runningAs: label, copies: [launchd, other], waitedOut: waitedOut)
            XCTAssertTrue(isStay(decision), "\(decision)")
        }
    }

    func testAMenubarAgentThatIsNotEnabledKeepsThisCopy() {
        for status in [SMAppService.Status.requiresApproval, .notRegistered, .notFound] {
            let decision = decide(runningAs: "0", status: status, copies: [this, launchd])
            XCTAssertTrue(isStay(decision), "\(AgentRegistration.statusText(status)): \(decision)")
        }
    }

    func testNoLaunchdCopyWaitsAndThenKeepsWatching() {
        XCTAssertTrue(isWait(decide(runningAs: "0", copies: [this])))
        let late = decide(runningAs: "0", copies: [this], waitedOut: true)
        XCTAssertTrue(isWatch(late), "\(late)")
    }

    func testLaunchdsCopyStartingAfterTheWaitStillTakesTheIcon() {
        // Measured 2026-11-17: loginwindow reopened a copy, launchd's started 29 seconds later,
        // and the copy that had stopped looking at ten seconds kept a second icon all session.
        XCTAssertTrue(isWatch(decide(runningAs: "0", copies: [this], waitedOut: true)))
        let later = decide(runningAs: "0", copies: [this, launchd], waitedOut: true)
        XCTAssertTrue(isQuit(later), "\(later)")
    }

    func testACheckRunIsNeverTakenForLaunchdsCopy() {
        // Check mode marks itself `.prohibited`. A check started by launchd's menubar copy also
        // inherits its label, and can outlive a Quit; the three check agents have their own.
        let inherited = AgentRegistration.RunningCopy(
            pid: 300, serviceName: label, policy: .prohibited
        )
        let agent = AgentRegistration.RunningCopy(
            pid: 301, serviceName: "com.github.arubdesu.downtimer.apple", policy: .prohibited
        )
        let unmarked = AgentRegistration.RunningCopy(
            pid: 302, serviceName: "com.github.arubdesu.downtimer.git", policy: .accessory
        )
        let mixes = [
            [this, inherited], [this, agent], [this, unmarked], [this, inherited, agent, unmarked],
        ]
        for copies in mixes {
            XCTAssertFalse(isQuit(decide(runningAs: "0", copies: copies)), "\(copies)")
            let late = decide(runningAs: "0", copies: copies, waitedOut: true)
            XCTAssertTrue(isWatch(late), "\(copies): \(late)")
        }
    }

    func testAnotherHandCopyIsNotLaunchds() {
        let shell = AgentRegistration.RunningCopy(pid: 300, serviceName: "0", policy: .accessory)
        let unreadable = AgentRegistration.RunningCopy(
            pid: 301, serviceName: nil, policy: .accessory
        )
        // Pathological, but this process must never count as the copy it is waiting for.
        let itself = AgentRegistration.RunningCopy(
            pid: ownPid, serviceName: label, policy: .accessory
        )
        for copy in [shell, unreadable, itself] {
            XCTAssertFalse(isQuit(decide(runningAs: "0", copies: [this, copy])), "\(copy)")
        }
    }

    func testAMenubarCopyWithAWindowOpenIsStillLaunchds() {
        let windowed = AgentRegistration.RunningCopy(pid: 200, serviceName: label, policy: .regular)
        XCTAssertTrue(isQuit(decide(runningAs: "0", copies: [this, windowed])))
    }

    func testAnythingInUseDefersTheHandOffForAsLongAsItLasts() {
        let uses: [AgentRegistration.InUse] = [
            .init(window: true), .init(menu: true), .init(checks: true),
        ]
        for inUse in uses {
            for waitedOut in [false, true] {
                let decision = decide(
                    runningAs: "0", copies: [this, launchd], inUse: inUse, waitedOut: waitedOut
                )
                guard case .wait(let reason) = decision else {
                    XCTFail("\(inUse) waitedOut \(waitedOut): \(decision)")
                    continue
                }
                XCTAssertTrue(reason.contains(inUse.reason ?? "?"), reason)
            }
        }
        XCTAssertNil(AgentRegistration.InUse().reason, "nothing in use is nothing to lose")
    }

    func testWatchingAfterTheWaitNamesWhatItSaw() {
        let check = AgentRegistration.RunningCopy(pid: 300, serviceName: label, policy: .prohibited)
        let decision = decide(runningAs: "0", copies: [this, check], waitedOut: true)
        guard case .watch(let reason) = decision else { return XCTFail("\(decision)") }
        XCTAssertTrue(reason.contains("pid 300"), reason)
        XCTAssertTrue(reason.contains("prohibited"), reason)
        XCTAssertFalse(reason.contains("pid 100"), "this copy is not one it was waiting for")
    }
}

/// `XPC_SERVICE_NAME` out of a `KERN_PROCARGS2` buffer, against the layout measured on
/// 2026-10-27: `argc`, the executable path, NUL padding, the arguments, the environment, then
/// NULs. Fixtures, so nothing here reads another process.
final class ProcessArgumentsTests: XCTestCase {
    private func buffer(
        path: String, arguments: [String], environment: [String], padding: Int = 7
    ) -> [UInt8] {
        var argc = Int32(arguments.count).littleEndian
        var bytes = withUnsafeBytes(of: &argc) { Array($0) }
        bytes += Array(path.utf8) + [UInt8](repeating: 0, count: padding + 1)
        for field in arguments + environment {
            bytes += Array(field.utf8) + [0]
        }
        return bytes + [0, 0, 0]
    }

    private let executable = "/Applications/Downtimer.app/Contents/MacOS/Downtimer"

    func testTheServiceNameComesFromTheEnvironment() {
        let bytes = buffer(
            path: executable, arguments: ["Downtimer"],
            environment: [
                "USER=me", "XPC_SERVICE_NAME=com.github.arubdesu.downtimer.app", "XPC_FLAGS=1",
            ]
        )
        XCTAssertEqual(
            AgentRegistration.serviceName(inProcessArguments: bytes),
            "com.github.arubdesu.downtimer.app"
        )
    }

    func testAWithheldEnvironmentIsNil() {
        // How `/bin/sleep` came back: arguments, and no environment at all.
        let bytes = buffer(path: "/bin/sleep", arguments: ["/bin/sleep", "5"], environment: [])
        XCTAssertNil(AgentRegistration.serviceName(inProcessArguments: bytes))
    }

    func testAnArgumentIsNeverTakenForTheEnvironment() {
        let bytes = buffer(
            path: executable,
            arguments: ["Downtimer", "XPC_SERVICE_NAME=com.github.arubdesu.downtimer.app"],
            environment: ["XPC_SERVICE_NAME=0"]
        )
        XCTAssertEqual(AgentRegistration.serviceName(inProcessArguments: bytes), "0")
    }

    func testNothingPastTheEndOfTheEnvironmentIsRead() {
        var bytes = buffer(path: executable, arguments: ["Downtimer"], environment: ["USER=me"])
        bytes += Array("XPC_SERVICE_NAME=com.github.arubdesu.downtimer.app".utf8) + [0]
        XCTAssertNil(AgentRegistration.serviceName(inProcessArguments: bytes))
    }

    func testATruncatedBufferIsNil() {
        XCTAssertNil(AgentRegistration.serviceName(inProcessArguments: []))
        XCTAssertNil(AgentRegistration.serviceName(inProcessArguments: [1, 0, 0, 0]))
        // An argc larger than the fields that follow it.
        var claimsMore = buffer(path: executable, arguments: ["Downtimer"], environment: [])
        claimsMore[0] = 9
        XCTAssertNil(AgentRegistration.serviceName(inProcessArguments: claimsMore))
    }
}

/// Check runs use the helper's identity, so a check is never *the* running Downtimer.
///
/// Registered under the main identifier, a `--run-checks` process was what Launch Services
/// handed `open Downtimer.app` to, and the open failed with error -600 while it slept in its
/// splay. These pin the two decisions that keep that from recurring: only the helper registers,
/// and the helper finds the daemon in the bundle that contains it.
final class ChecksHelperIdentityTests: XCTestCase {
    func testOnlyTheHelperRegistersACheckRunWithLaunchServices() {
        XCTAssertTrue(DowntimerApp.registersForAttribution(
            bundleIdentifier: AppIdentity.checksBundleIdentifier
        ))
        XCTAssertFalse(DowntimerApp.registersForAttribution(
            bundleIdentifier: AppIdentity.mainBundleIdentifier
        ), "a check run from the main executable must not become the running Downtimer")
        XCTAssertFalse(DowntimerApp.registersForAttribution(bundleIdentifier: nil))
    }

    func testTheHelperFindsTheDaemonInTheOuterBundle() {
        let helper = URL(fileURLWithPath:
            "/Users/x/Applications/Downtimer.app/Contents/Helpers/Downtimer Checks.app")
        let resources = AppIdentity.appResources(
            bundleIdentifier: AppIdentity.checksBundleIdentifier, bundleURL: helper,
            resourceURL: helper.appendingPathComponent("Contents/Resources")
        )
        XCTAssertEqual(resources?.path,
                       "/Users/x/Applications/Downtimer.app/Contents/Resources")
    }

    func testTheMainAppKeepsItsOwnResources() {
        let main = URL(fileURLWithPath: "/Applications/Downtimer.app")
        let own = main.appendingPathComponent("Contents/Resources")
        XCTAssertEqual(AppIdentity.appResources(
            bundleIdentifier: AppIdentity.mainBundleIdentifier, bundleURL: main, resourceURL: own
        ), own)
    }

    func testTheBundleProgramSitsUnderTheHelperPathTheResolverAssumes() {
        // appResources climbs two levels from the helper bundle to reach Contents, which holds
        // only while the helper is directly under Contents/Helpers.
        XCTAssertTrue(AppIdentity.checksBundleProgram.hasPrefix("Contents/Helpers/"))
        let components = AppIdentity.checksBundleProgram.split(separator: "/")
        XCTAssertEqual(components.count, 6)
        XCTAssertTrue(components[2].hasSuffix(".app"))
    }
}

/// A registrar that records every call and answers status from a table, so registration is
/// asserted without reaching Background Task Management or `launchctl`.
private final class RecordingRegistrar {
    var statuses: [String: SMAppService.Status] = [:]
    var calls: [String] = []
    /// What `register` throws for an agent, whose status then stays what it was.
    var errors: [String: NSError] = [:]

    var registrar: AgentRegistration.Registrar {
        AgentRegistration.Registrar(
            status: { [unowned self] in self.statuses[$0] ?? .notRegistered },
            register: { [unowned self] in
                self.calls.append("register \($0)")
                if let error = self.errors[$0] { throw error }
                self.statuses[$0] = .enabled
            },
            unregister: { [unowned self] in
                self.calls.append("unregister \($0)")
                if let error = self.errors[$0] { throw error }
                self.statuses[$0] = .notRegistered
            }
        )
    }
}

/// The Git agent follows the Git light: registered while it is on, unregistered while it is off.
final class GitAgentRegistrationTests: XCTestCase {
    private let git = AgentRegistration.gitPlistName
    private let built = AgentRegistration.Build(
        version: "20261215.0600", path: "/Applications/Downtimer.app"
    )

    func testTogglingTheLightUnregistersThenRegistersTheGitAgent() {
        let fake = RecordingRegistrar()
        fake.statuses[git] = .enabled
        let off = AgentRegistration.syncGitAgent(
            enabled: false, applied: true, registrar: fake.registrar
        )
        XCTAssertEqual(fake.calls, ["unregister \(git)"])
        XCTAssertEqual(off?.status, .notRegistered)
        XCTAssertEqual(off?.unregisteredOff, true)
        let on = AgentRegistration.syncGitAgent(
            enabled: true, applied: false, registrar: fake.registrar
        )
        XCTAssertEqual(fake.calls, ["unregister \(git)", "unregister \(git)", "register \(git)"])
        XCTAssertEqual(on?.status, .enabled)
    }

    func testAnUnmovedSettingCallsNothing() {
        // The app reads the setting on every poll, and a registration starts the job.
        let fake = RecordingRegistrar()
        for enabled in [true, false] {
            XCTAssertNil(
                AgentRegistration.syncGitAgent(
                    enabled: enabled, applied: enabled, registrar: fake.registrar
                )
            )
        }
        XCTAssertEqual(fake.calls, [])
    }

    func testALaunchWithTheLightOffNeverRegistersTheGitAgent() {
        let fake = RecordingRegistrar()
        let defaults = InMemoryPreferences()
        let launch = AgentRegistration.registerAll(
            gitEnabled: false, runningAs: "0", defaults: defaults, running: built,
            registrar: fake.registrar
        )
        XCTAssertFalse(fake.calls.contains("register \(git)"), "\(fake.calls)")
        XCTAssertFalse(fake.calls.contains("unregister \(git)"), "it was not registered")
        let others = AgentRegistration.plistNames.filter { $0 != git }
        XCTAssertEqual(fake.calls.filter { $0.hasPrefix("register") }, others.map { "register \($0)" })
        XCTAssertEqual(launch.outcomes.map(\.plistName), AgentRegistration.plistNames)
        // The three that should run are enabled, so the build is remembered as registered.
        XCTAssertEqual(AgentRegistration.lastRegistered(in: defaults), built)
    }

    func testALaunchWithTheLightOffUnregistersAGitAgentStillRegistered() {
        let fake = RecordingRegistrar()
        // Every agent registered by this build, the Git one from before the light went off.
        for plistName in AgentRegistration.plistNames { fake.statuses[plistName] = .enabled }
        let defaults = InMemoryPreferences()
        AgentRegistration.recordRegistered(built, in: defaults)
        let launch = AgentRegistration.registerAll(
            gitEnabled: false, runningAs: "0", defaults: defaults, running: built,
            registrar: fake.registrar
        )
        XCTAssertEqual(fake.calls, ["unregister \(git)"])
        let outcome = launch.outcomes.first { $0.plistName == git }
        XCTAssertEqual(outcome?.unregisteredOff, true)
        XCTAssertTrue(
            AgentRegistration.describe(outcome!).contains("unregistered because its light is off")
        )
    }

    func testALaunchWithTheLightOnRegistersAllFour() {
        let fake = RecordingRegistrar()
        _ = AgentRegistration.registerAll(
            gitEnabled: true, runningAs: "0", defaults: InMemoryPreferences(), running: built,
            registrar: fake.registrar
        )
        XCTAssertTrue(fake.calls.contains("register \(git)"), "\(fake.calls)")
    }

    /// Seen after an update: macOS refused both checks' registrations, and their status still read
    /// enabled for the build before, so the new build was recorded and nothing tried again.
    func testARefusedRegistrationIsTriedAgainAtTheNextLaunch() {
        let fake = RecordingRegistrar()
        AgentRegistration.plistNames.forEach { fake.statuses[$0] = .enabled }
        fake.errors[git] = NSError(domain: "SMAppServiceErrorDomain", code: 1)
        let defaults = FakePreferences([:])
        let first = AgentRegistration.registerAll(
            gitEnabled: true, runningAs: nil, defaults: defaults, running: built,
            registrar: fake.registrar
        )
        XCTAssertEqual(first.outcomes.filter(\.refused).map(\.plistName), [git])
        XCTAssertNil(AgentRegistration.lastRegistered(in: defaults))
        fake.errors = [:]
        fake.calls = []
        _ = AgentRegistration.registerAll(
            gitEnabled: true, runningAs: nil, defaults: defaults, running: built,
            registrar: fake.registrar
        )
        XCTAssertTrue(fake.calls.contains("register \(git)"))
        XCTAssertEqual(AgentRegistration.lastRegistered(in: defaults), built)
    }

    func testAnAgentAlreadyRegisteredIsNotARefusal() {
        let fake = RecordingRegistrar()
        AgentRegistration.plistNames.forEach { fake.statuses[$0] = .enabled }
        fake.errors[git] = NSError(domain: "SMAppServiceErrorDomain", code: kSMErrorAlreadyRegistered)
        let defaults = FakePreferences([:])
        let outcome = AgentRegistration.registerAll(
            gitEnabled: true, runningAs: nil, defaults: defaults, running: built,
            registrar: fake.registrar
        )
        XCTAssertEqual(outcome.outcomes.filter(\.refused).map(\.plistName), [])
        XCTAssertEqual(AgentRegistration.lastRegistered(in: defaults), built)
    }

    func testTheMenuNamesNoGitAgentWhileTheLightIsOff() {
        XCTAssertEqual(
            AgentRegistration.wantedPlists(gitEnabled: false),
            AgentRegistration.plistNames.filter { $0 != git }
        )
        XCTAssertEqual(AgentRegistration.wantedPlists(gitEnabled: true), AgentRegistration.plistNames)
    }
}
