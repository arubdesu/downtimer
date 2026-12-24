import XCTest

@testable import Downtimer

/// A full scan is three daemon processes now, not one. XCTest cannot start them and cannot wait
/// on a `terminationHandler`, so what is pinned here is the decision-making either side of the
/// `Process` calls: what each invocation asks the daemon for, and which lights get an invocation
/// at all. Those are the two places a regression would be silent — a serial run and a
/// double-launch both *work*, they are just slow and wasteful respectively.
final class CheckInvocationTests: XCTestCase {
    private let daemon = "/Applications/Downtimer.app/Contents/Resources/daemon/downtimer.py"

    @MainActor
    func testEachInvocationAsksForExactlyOneLight() {
        for key in StatusStore.lightOrder {
            let arguments = AppDelegate.checkArguments(daemonPath: daemon, key: key)
            XCTAssertEqual(arguments, [daemon, "--no-splay", "--only", key])
        }
    }

    @MainActor
    func testAFullScanIsThreeSingleLightInvocations() {
        let invocations = StatusStore.lightOrder.map {
            AppDelegate.checkArguments(daemonPath: daemon, key: $0)
        }
        XCTAssertEqual(invocations.count, 3)
        // The regression this exists to catch is a quiet return to one process running all three
        // checks in series: measured at 65.6s of wall clock against a 46.9s slowest light, with
        // nothing at all on the icon until the very end. Any invocation naming two lights, or a
        // full scan collapsing back to a single argument list, is that regression.
        for arguments in invocations {
            let named = arguments.filter { StatusStore.lightOrder.contains($0) }
            XCTAssertEqual(named.count, 1, "one --only per process: \(arguments)")
        }
        XCTAssertEqual(Set(invocations.map { $0[3] }), Set(StatusStore.lightOrder))
    }

    @MainActor
    func testNoInvocationRestoresTheSplay() {
        // --no-splay is why a hand-triggered check starts now rather than after a random sleep,
        // and it is easy to drop when the argument list moves.
        for key in StatusStore.lightOrder {
            XCTAssertTrue(
                AppDelegate.checkArguments(daemonPath: daemon, key: key).contains("--no-splay"), key
            )
        }
    }
}

/// The double-launch rule. One light must never have two processes racing to write the same
/// verdict; a *different* light starting alongside a running one is the whole point of the split.
final class LaunchGatingTests: XCTestCase {
    @MainActor
    func testALightAlreadyRunningIsNotLaunchedAgain() {
        XCTAssertEqual(AppDelegate.keysToLaunch(requested: ["git"], running: ["git"]), [])
    }

    @MainActor
    func testADifferentLightMayStartWhileOneRuns() {
        XCTAssertEqual(AppDelegate.keysToLaunch(requested: ["apple"], running: ["git"]), ["apple"])
    }

    @MainActor
    func testAFullScanFillsInOnlyTheLightsNotAlreadyGoing() {
        // Third-party takes the better part of a minute, so this is the ordinary case: the user
        // re-scans it, then asks for everything. Refusing outright would cost the two quick
        // lights; launching all three would put a second process on the slow one.
        let launch = AppDelegate.keysToLaunch(
            requested: StatusStore.lightOrder, running: ["thirdparty"]
        )
        XCTAssertEqual(launch, ["apple", "git"])
    }

    @MainActor
    func testNothingRunningLaunchesAllThreeInPaintOrder() {
        XCTAssertEqual(
            AppDelegate.keysToLaunch(requested: StatusStore.lightOrder, running: []),
            StatusStore.lightOrder
        )
    }
}

/// The menu title, the tooltip preamble and what VoiceOver announces, all of which come from one
/// note. The interesting frames are the middle ones: the lights finish seconds apart now, so the
/// note has to shrink to name only what is left rather than keep claiming three.
final class ScanningNoteTests: XCTestCase {
    private let labels = [
        "apple": "Apple / OS updates", "git": "Git repos", "thirdparty": "Third-party apps",
    ]

    @MainActor
    func testNothingRunningHasNoNote() {
        XCTAssertNil(AppDelegate.scanningNote(forKeys: [], labels: labels))
    }

    @MainActor
    func testAllThreeIsSaidAsAllThree() {
        XCTAssertEqual(
            AppDelegate.scanningNote(forKeys: Set(StatusStore.lightOrder), labels: labels),
            "Checking all three…"
        )
    }

    @MainActor
    func testTheNoteNarrowsAsLightsLand() {
        // Apple lands first in practice, then git, leaving third-party alone for ~35 more
        // seconds. A note still reading "all three" through that stretch is the specific wrong
        // thing this replaces.
        XCTAssertEqual(
            AppDelegate.scanningNote(forKeys: ["git", "thirdparty"], labels: labels),
            "Checking Git repos and Third-party apps…"
        )
        XCTAssertEqual(
            AppDelegate.scanningNote(forKeys: ["thirdparty"], labels: labels),
            "Checking Third-party apps…"
        )
    }

    @MainActor
    func testTwoLightsAreNamedInCircleOrderNotSetOrder() {
        // Same reasoning as the sweep: the words and the pulsing circles are read together, so
        // they must not disagree about which light comes first.
        XCTAssertEqual(
            AppDelegate.scanningNote(forKeys: ["thirdparty", "apple"], labels: labels),
            "Checking Apple / OS updates and Third-party apps…"
        )
    }

    @MainActor
    func testAGranularRescanNamesItsOwnLight() {
        XCTAssertEqual(
            AppDelegate.scanningNote(forKeys: ["git"], labels: labels), "Checking Git repos…"
        )
    }

    @MainActor
    func testAnUnlabeledLightFallsBackToItsKey() {
        // Labels come from status.json, so before the first successful run there are none. The
        // key is a poor name but an honest one, and far better than a note that silently
        // disappears while a check is genuinely running.
        XCTAssertEqual(AppDelegate.scanningNote(forKeys: ["git"], labels: [:]), "Checking git…")
        XCTAssertEqual(
            AppDelegate.scanningNote(forKeys: ["apple", "git"], labels: ["git": "Git repos"]),
            "Checking apple and Git repos…"
        )
    }
}

/// The flourish as the in-flight set shrinks, which is `LightAnimator` fed by `scanIndices`.
/// Neither half is new, but their composition is: the animator used to be built once per run.
final class NarrowingFlourishTests: XCTestCase {
    @MainActor
    func testTheSweepShortensAsLightsFinish() {
        let everything = AppDelegate.scanIndices(forKeys: Set(StatusStore.lightOrder))
        XCTAssertEqual(LightAnimator(scanning: everything).cycleLength, 18)
        let remaining = AppDelegate.scanIndices(forKeys: ["git", "thirdparty"])
        let twoLeft = LightAnimator(scanning: remaining)
        XCTAssertEqual(twoLeft.cycleLength, 12)
        XCTAssertEqual(twoLeft.highlight(frame: 0)?.index, 1)
        XCTAssertEqual(twoLeft.highlight(frame: 6)?.index, 2)
        XCTAssertEqual(twoLeft.highlight(frame: 12)?.index, 1, "wrapped over two, not three")
    }

    @MainActor
    func testTheLastLightLeftPulsesOnItsOwnCircle() {
        // The end of every full scan now: third-party alone for the last half-minute. It must
        // pulse circle 2 and nothing else, or the icon claims work that has already finished.
        let lastIndices = AppDelegate.scanIndices(forKeys: ["thirdparty"])
        let last = LightAnimator(scanning: lastIndices)
        for frame in 0..<40 {
            XCTAssertEqual(last.highlight(frame: frame)?.index, 2, "frame \(frame)")
        }
    }

    @MainActor
    func testTheFlourishStopsWhenTheLastProcessExits() {
        // Empty in, no highlight out. `syncScanAnimation` tears the timer down on this case, so
        // an empty set that still produced a ring would strand a pulse over an idle icon.
        let none = LightAnimator(scanning: AppDelegate.scanIndices(forKeys: []))
        XCTAssertNil(none.highlight(frame: 0))
        XCTAssertNil(none.highlight(frame: 9))
    }
}

/// A re-scan of a light another process is already running. The daemon refuses the second run
/// with `DowntimerApp.alreadyRunningStatus` and publishes nothing; what is pinned here is the
/// app's half - launchd hears a clean exit, and the holder's pid comes out of the lock file.
final class AlreadyRunningTests: XCTestCase {
    func testTheStatusMatchesTheDaemonsConstant() throws {
        // The two sides restate one number; the daemon's is EXIT_ALREADY_RUNNING.
        let daemon = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("daemon/downtimer.py")
        let source = try String(contentsOf: daemon, encoding: .utf8)
        XCTAssertTrue(
            source.contains("EXIT_ALREADY_RUNNING = \(DowntimerApp.alreadyRunningStatus)\n"),
            "downtimer.py and DowntimerApp disagree about the already-running status"
        )
    }

    func testLaunchdHearsACleanExitForASkippedRun() {
        XCTAssertEqual(DowntimerApp.launchdStatus(forDaemonStatus: 75), 0)
    }

    func testEveryOtherStatusReachesLaunchdUnchanged() {
        // A fatal code turned into 0 would hide a broken agent from `launchctl list`.
        for status: Int32 in [0, 1, 2, 3, 4, 5, 66, 69, 70] {
            XCTAssertEqual(DowntimerApp.launchdStatus(forDaemonStatus: status), status)
        }
    }

    func testTheHoldersPidIsReadFromTheLockFile() {
        let written = Data(#"{"pid": 4242, "since": "2026-10-27T05:25:46Z"}"#.utf8)
        XCTAssertEqual(RunLock.holderPID(from: written), 4242)
    }

    func testALockFileNamingNoPidIsNotFollowed() {
        // Empty is the instant between the holder truncating the file and writing it.
        for unreadable in ["", "{}", #"{"pid": 0}"#, #"{"pid": "4242"}"#, "[4242]", "not json"] {
            XCTAssertNil(RunLock.holderPID(from: Data(unreadable.utf8)), unreadable)
        }
    }

    func testTheLockSitsBesideStatusAsTheDaemonNamesIt() {
        let directory = URL(fileURLWithPath: "/tmp/support")
        XCTAssertEqual(
            RunLock.url(light: "thirdparty", directory: directory).path,
            "/tmp/support/run-thirdparty.lock"
        )
    }
}
