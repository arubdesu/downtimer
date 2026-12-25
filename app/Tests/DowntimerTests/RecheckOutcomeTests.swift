import XCTest

@testable import Downtimer

/// What a re-check's stdout and exit status are taken to mean.
///
/// The fixtures are the contract written down: the report line `resolutions.py --recheck
/// --outcome-json` ends with, and the three log lines a daemon from before the report printed
/// instead (captured from that daemon with its config and status redirected to a scratch
/// directory). Nothing here runs the daemon.
final class RecheckParsingTests: XCTestCase {
    private let category = "autopkg-recipes"
    private let item = "/Users/someone/Library/AutoPkg/RecipeOverrides/Foo.download.recipe"

    private let olderDaemon = """
    2026-10-05T23:39:26Z no config.json at /tmp/scratch/config.json
    2026-10-05T23:39:26Z preferences via layered-plist-fallback: applied 0 key(s)
    2026-10-05T23:39:26Z unknown: autopkg-updates cannot be re-checked offline; \
    it needs a full light run
    """

    private func report(
        outcome: String = "cleared", category: String? = nil, path: String? = nil,
        schema: Int = 1, lightPassed: String = "true"
    ) -> String {
        """
        {"schema":\(schema),"category":"\(category ?? self.category)",\
        "path":"\(path ?? item)","outcome":"\(outcome)",\
        "note":"override removed; thirdparty light: 1 reason(s) cleared, 0 left",\
        "open_rows":0,"light":"thirdparty","light_reasons_open":0,\
        "light_passed":\(lightPassed),"checked_utc":"2026-10-06T14:03:00Z"}
        """
    }

    private func parse(
        _ output: String, exit: Int32, signaled: Bool = false, stoppedAfter: TimeInterval? = nil
    ) -> RecheckParse {
        RecheckParser.parse(
            output: output, exitStatus: exit, signaled: signaled, stoppedAfter: stoppedAfter,
            category: category, path: item
        )
    }

    func testTheReportOnTheLastLineIsReadAndEverythingBeforeItIsLog() {
        let parsed = parse("2026-10-06T14:03:00Z recheck: start\n" + report() + "\n", exit: 0)
        XCTAssertEqual(parsed.outcome.verdict, .cleared)
        XCTAssertEqual(
            parsed.outcome.note, "override removed; thirdparty light: 1 reason(s) cleared, 0 left"
        )
        XCTAssertEqual(parsed.outcome.report?.lightPassed, true)
        XCTAssertNil(parsed.outcome.disagreement)
        XCTAssertEqual(parsed.logLines, ["2026-10-06T14:03:00Z recheck: start"])
        XCTAssertEqual(parsed.diagnostics, [], "an agreeing report is nothing to remark on")
    }

    func testTrailingBlankLinesDoNotHideTheReport() {
        let parsed = parse(report() + "\n\n   \r\n", exit: 0)
        XCTAssertNotNil(parsed.outcome.report, "the last *non-empty* line is the report")
    }

    func testAnOlderDaemonFallsBackToTheExitCodeForEveryCode() {
        let codes: [(Int32, RecheckVerdict)] = [
            (0, .cleared), (1, .open), (2, .unknown), (7, .unknown),
        ]
        for (code, expected) in codes {
            let parsed = parse(olderDaemon, exit: code)
            XCTAssertEqual(parsed.outcome.verdict, expected, "exit \(code)")
            XCTAssertNil(parsed.outcome.report)
            XCTAssertEqual(
                parsed.outcome.note, "exit status \(code); this daemon gave no reason with it"
            )
            XCTAssertEqual(parsed.logLines.count, 3, "every line is log when none is a report")
            XCTAssertTrue(parsed.diagnostics.contains { $0.contains("no outcome report") })
        }
    }

    func testEmptyOutputFallsBackRatherThanFailing() {
        let parsed = parse("", exit: 2)
        XCTAssertEqual(parsed.outcome.verdict, .unknown)
        XCTAssertNil(parsed.outcome.report)
    }

    func testAMalformedReportFallsBackAndIsLogged() {
        let parsed = parse("{\"schema\":1,\"category\":", exit: 1)
        XCTAssertEqual(parsed.outcome.verdict, .open)
        XCTAssertEqual(parsed.outcome.note, "exit status 1; its report could not be read")
        XCTAssertTrue(parsed.diagnostics.contains { $0.contains("not an outcome report") })
    }

    func testAnOutcomeWordTheAppDoesNotKnowFallsBack() {
        // Strict on purpose: guessing what a new word means is how "partial" becomes "cleared".
        let parsed = parse(report(outcome: "partial"), exit: 1)
        XCTAssertNil(parsed.outcome.report)
        XCTAssertEqual(parsed.outcome.verdict, .open)
    }

    func testAnUnsupportedSchemaFallsBack() {
        let parsed = parse(report(schema: 2), exit: 0)
        XCTAssertNil(parsed.outcome.report)
        XCTAssertTrue(parsed.diagnostics.contains { $0.contains("schema 2") })
    }

    func testAReportAboutADifferentQuestionIsNotBelieved() {
        let otherCategory = parse(report(category: "cli-tools"), exit: 0)
        XCTAssertNil(otherCategory.outcome.report)
        XCTAssertEqual(
            otherCategory.outcome.note, "exit status 0; its report answered a different question"
        )
        let otherPath = parse(report(path: "/somewhere/else"), exit: 0)
        XCTAssertNil(otherPath.outcome.report)
    }

    func testATrailingSlashIsStillTheSamePath() {
        XCTAssertNotNil(parse(report(path: item + "/"), exit: 0).outcome.report)
    }

    func testBetweenClearedAndOpenTheExitCodeWinsAndItIsLogged() {
        let saysCleared = parse(report(outcome: "cleared"), exit: 1)
        XCTAssertEqual(saysCleared.outcome.verdict, .open)
        XCTAssertEqual(
            saysCleared.outcome.disagreement,
            RecheckDisagreement(exitStatus: .open, report: .cleared)
        )
        XCTAssertTrue(saysCleared.diagnostics.contains { $0.contains("the exit status wins") })

        let saysOpen = parse(report(outcome: "open"), exit: 0)
        XCTAssertEqual(saysOpen.outcome.verdict, .cleared)
        XCTAssertNotNil(saysOpen.outcome.disagreement)
    }

    func testUnknownFromEitherSideIsTheVerdict() {
        // Exit 0 beside a report that did not look is the case that matters: the exit code
        // winning there would put "cleared" on a row nothing verified.
        let cases: [(exit: Int32, report: String, exitVerdict: RecheckVerdict)] = [
            (0, "unknown", .cleared), (1, "unknown", .open),
            (2, "cleared", .unknown), (2, "open", .unknown), (7, "cleared", .unknown),
        ]
        for (code, said, exitVerdict) in cases {
            let parsed = parse(report(outcome: said), exit: code)
            let context = "exit \(code), report \(said)"
            XCTAssertEqual(parsed.outcome.verdict, .unknown, context)
            XCTAssertEqual(
                parsed.outcome.disagreement?.exitStatus, exitVerdict, "both sides kept: \(context)"
            )
            XCTAssertEqual(parsed.outcome.disagreement?.report.rawValue, said, context)
            XCTAssertNotNil(parsed.outcome.report, "the reason is still the report's: \(context)")
            XCTAssertTrue(
                parsed.diagnostics.contains { $0.contains("either side not knowing") }, context
            )
        }
    }

    func testAnUnknownExitWithAnUnknownReportIsNoDisagreement() {
        let parsed = parse(report(outcome: "unknown"), exit: 2)
        XCTAssertEqual(parsed.outcome.verdict, .unknown)
        XCTAssertNil(parsed.outcome.disagreement)
        XCTAssertEqual(parsed.diagnostics, [])
    }

    func testAReCheckStoppedAtTheCeilingCouldNotVerifyWhateverItSaid() {
        // Not signaled, exit 0, a cleared report: a daemon that caught SIGTERM and exited
        // cleanly, or one that answered in the instant the ceiling passed. Neither is an answer.
        let caughtIt = parse(report(outcome: "cleared"), exit: 0, stoppedAfter: 60)
        XCTAssertEqual(caughtIt.outcome.verdict, .unknown)
        XCTAssertEqual(caughtIt.outcome.note, "no answer within 60s, so it was stopped")
        XCTAssertNil(caughtIt.outcome.report)
        XCTAssertNil(caughtIt.outcome.disagreement)
        XCTAssertTrue(caughtIt.diagnostics.contains {
            $0 == "no answer within 60s; stopped it, and it ended with exit status 0"
        })

        let killed = parse(olderDaemon, exit: 9, signaled: true, stoppedAfter: 0.5)
        XCTAssertEqual(killed.outcome.verdict, .unknown)
        XCTAssertEqual(killed.outcome.note, "no answer within 0.5s, so it was stopped")
        XCTAssertEqual(killed.logLines.count, 3, "what it logged before it was stopped is kept")
    }

    func testAKilledProcessCouldNotTellEvenWhenItsSignalNumberIsOne() {
        // SIGHUP is 1, the same number as "still open". Read as an exit code it would be a verdict.
        let parsed = parse(report(outcome: "open"), exit: 1, signaled: true)
        XCTAssertEqual(parsed.outcome.verdict, .unknown)
        XCTAssertTrue(parsed.outcome.note.contains("signal 1"))
    }

    func testANullLightVerdictIsUnknownRatherThanFailing() {
        let parsed = parse(report(lightPassed: "null"), exit: 0)
        XCTAssertNotNil(parsed.outcome.report)
        XCTAssertNil(parsed.outcome.report?.lightPassed)
    }

    func testEveryInvocationAsksForTheReportAndNarrowsOnlyForAnItem() {
        let daemon = "/Applications/Downtimer.app/Contents/Resources/daemon/resolutions.py"
        XCTAssertEqual(
            RecheckRunner.arguments(daemon: daemon, category: "cli-tools", path: nil),
            [daemon, "--recheck", "cli-tools", "--outcome-json"]
        )
        XCTAssertEqual(
            RecheckRunner.arguments(daemon: daemon, category: "cli-tools", path: ""),
            [daemon, "--recheck", "cli-tools", "--outcome-json"],
            "an empty path is a whole-category re-check, not a --path with nothing after it"
        )
        XCTAssertEqual(
            RecheckRunner.arguments(daemon: daemon, category: "cli-tools", path: "/opt/x"),
            [daemon, "--recheck", "cli-tools", "--path", "/opt/x", "--outcome-json"]
        )
    }
}

/// The process plumbing, against `/bin/sh` standing in for a daemon. These are the three ways a
/// re-check could leave "Checking…" on the button for ever.
final class RecheckRunnerTests: XCTestCase {
    private func run(
        _ script: String, grace: TimeInterval = RecheckRunner.drainGrace,
        ceiling: TimeInterval = RecheckRunner.ceiling,
        terminationGrace: TimeInterval = RecheckRunner.terminationGrace
    ) throws -> (expectation: XCTestExpectation, result: () -> RecheckRun?, process: Process) {
        let answered = expectation(description: "the re-check answered")
        let box = RunBox()
        let process = try RecheckRunner.start(
            executable: "/bin/sh", arguments: ["-c", script], environment: nil, drainGrace: grace,
            ceiling: ceiling, terminationGrace: terminationGrace
        ) { run in
            box.set(run)
            answered.fulfill()
        }
        // A run that failed must not leave its processes for the next test to meet. The group
        // still answering means it is this run's: its id is not reused while it has a member.
        let leader = process.processIdentifier
        addTeardownBlock {
            if kill(-leader, 0) == 0 {
                kill(-leader, SIGKILL)
            }
        }
        return (answered, { box.get() }, process)
    }

    /// The pid the script printed as `child <pid>`, the stand-in for a daemon's `git`.
    private func childPID(in output: String) throws -> pid_t {
        let line = output.split(separator: "\n").first { $0.hasPrefix("child ") }
        return try XCTUnwrap(line.flatMap { pid_t($0.dropFirst("child ".count)) }, output)
    }

    /// Whether `pid` has gone, allowing a moment for launchd to reap an orphan it inherited.
    /// A child still there is killed before returning, so a failing run cannot leave one.
    private func isGone(_ pid: pid_t, within limit: TimeInterval = 2) -> Bool {
        let deadline = Date().addingTimeInterval(limit)
        repeat {
            if kill(pid, 0) == -1, errno == ESRCH { return true }
            usleep(20_000)
        } while Date() < deadline
        kill(pid, SIGKILL)
        return false
    }

    func testAReCheckPastTheCeilingIsStoppedAndLeavesNoChildRunning() throws {
        // A daemon blocked on its own `git`: both would honor SIGTERM, but only the daemon is
        // the pid, so the child dies only if the whole process group is signaled.
        let started = Date()
        let (answered, result, process) = try run(
            "sleep 30 & echo \"child $!\"; sleep 30", ceiling: 0.5, terminationGrace: 0.5
        )
        wait(for: [answered], timeout: 10)
        let finished = try XCTUnwrap(result())
        XCTAssertLessThan(Date().timeIntervalSince(started), 3, "answered at the ceiling")
        XCTAssertEqual(finished.stoppedAfter, 0.5)
        XCTAssertTrue(finished.signaled)
        XCTAssertEqual(finished.exitStatus, SIGTERM)
        XCTAssertTrue(finished.drained, "nothing was left holding stdout")
        XCTAssertFalse(process.isRunning)
        let child = try childPID(in: finished.output)
        XCTAssertTrue(isGone(child), "child \(child) outlived the re-check that started it")
    }

    func testAReCheckThatIgnoresSIGTERMIsKilledAfterTheGrace() throws {
        // `trap '' TERM` is inherited by the child, so neither goes until SIGKILL reaches both.
        let (answered, result, process) = try run(
            "trap '' TERM; sleep 30 & echo \"child $!\"; wait", ceiling: 0.5,
            terminationGrace: 0.5
        )
        wait(for: [answered], timeout: 10)
        let finished = try XCTUnwrap(result())
        XCTAssertEqual(finished.stoppedAfter, 0.5)
        XCTAssertTrue(finished.signaled)
        XCTAssertEqual(finished.exitStatus, SIGKILL)
        XCTAssertFalse(process.isRunning)
        let child = try childPID(in: finished.output)
        XCTAssertTrue(isGone(child), "child \(child) survived SIGKILL to the process group")
    }

    func testAReCheckThatAnswersInTimeIsNotMarkedStopped() throws {
        let (answered, result, _) = try run("echo '{\"schema\":1}'; exit 1", ceiling: 5)
        wait(for: [answered], timeout: 10)
        let finished = try XCTUnwrap(result())
        XCTAssertNil(finished.stoppedAfter)
        XCTAssertEqual(finished.exitStatus, 1)
        XCTAssertFalse(finished.signaled)
    }

    func testAChattyDaemonCannotDeadlockOnAFullPipe() throws {
        // About 1.4MB of log before the report: twenty times what a pipe buffers. A reader that
        // waits for the exit before reading never sees one, because the child is blocked writing.
        let script = """
        i=0; while [ $i -lt 30000 ]; do echo "2026-10-06T14:03:00Z log line $i padding padding"; \
        i=$((i+1)); done; echo '{"schema":1}'; exit 1
        """
        let (answered, result, _) = try run(script)
        wait(for: [answered], timeout: 30)
        let finished = try XCTUnwrap(result())
        XCTAssertEqual(finished.exitStatus, 1)
        XCTAssertFalse(finished.signaled)
        XCTAssertTrue(finished.drained)
        let lines = finished.output.split(separator: "\n")
        XCTAssertEqual(lines.count, 30001, "nothing dropped on the way through")
        XCTAssertEqual(lines.last, "{\"schema\":1}")
    }

    func testAGrandchildHoldingStdoutCannotHoldTheAnswer() throws {
        // `sleep` inherits the pipe and keeps it open for five seconds after the shell exits.
        // The report was printed before exit, so the answer must arrive with it, not after.
        let started = Date()
        let (answered, result, _) = try run(
            "sleep 5 & echo '{\"schema\":1}'; exit 0", grace: 0.3
        )
        wait(for: [answered], timeout: 3)
        let finished = try XCTUnwrap(result())
        XCTAssertLessThan(Date().timeIntervalSince(started), 3)
        XCTAssertEqual(finished.exitStatus, 0)
        XCTAssertFalse(finished.drained, "says that the read was cut short")
        XCTAssertTrue(finished.output.contains("{\"schema\":1}"))
    }

    func testAKilledProcessIsReportedAsSignaled() throws {
        let (answered, result, _) = try run("kill -9 $$")
        wait(for: [answered], timeout: 10)
        let finished = try XCTUnwrap(result())
        XCTAssertTrue(finished.signaled)
        XCTAssertEqual(finished.exitStatus, 9)
    }

    /// The completion runs on a background queue; the test reads on the main thread.
    private final class RunBox: @unchecked Sendable {
        private let lock = NSLock()
        private var value: RecheckRun?

        func set(_ run: RecheckRun) {
            lock.lock()
            value = run
            lock.unlock()
        }

        func get() -> RecheckRun? {
            lock.lock()
            defer { lock.unlock() }
            return value
        }
    }

    /// Quitting stops a re-check still running, and what it started, as it stops a check run:
    /// Foundation put it in a group of its own, out of reach of the app's.
    func testQuittingStopsARunningReCheckAndItsChildren() throws {
        let (answered, result, _) = try run("sleep 30 & echo \"child $!\"; sleep 30")
        // Long enough for the script to have started its child and printed its pid.
        usleep(300_000)
        RecheckRunner.stopRunning()
        wait(for: [answered], timeout: 10)
        let finished = try XCTUnwrap(result())
        XCTAssertTrue(finished.signaled)
        XCTAssertEqual(finished.exitStatus, SIGTERM)
        let child = try childPID(in: finished.output)
        XCTAssertTrue(isGone(child), "child \(child) outlived the quit")
    }

    /// A re-check that ended before it was recorded is not kept: its termination handler,
    /// which removes it, has already run.
    func testAReCheckThatEndedBeforeItWasRecordedIsNotKept() throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/true")
        try process.run()
        process.waitUntilExit()
        let running = RecheckRunner.RunningLeaders()
        running.insert(process)
        XCTAssertTrue(running.all().isEmpty)
    }
}
