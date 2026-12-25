import XCTest

@testable import Downtimer

/// The check helper passes a stop on to the daemon, because Foundation puts the daemon in a
/// process group of its own where a stop meant for the helper does not reach it.
final class StopForwardingTests: XCTestCase {
    private func sleeper() throws -> Process {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sleep")
        process.arguments = ["30"]
        try process.run()
        addTeardownBlock { if process.isRunning { process.terminate() } }
        return process
    }

    /// The premise: a signal to the parent's group does not reach the child.
    func testAFoundationChildLeadsAGroupOfItsOwn() throws {
        let process = try sleeper()
        let child = process.processIdentifier
        XCTAssertEqual(getpgid(child), child)
        XCTAssertNotEqual(getpgid(child), getpgid(0))
    }

    /// SIGUSR2 stands in for the stop signals, which would end the test runner if one were missed.
    func testASignalToTheHelperIsPassedToTheChild() throws {
        let process = try sleeper()
        let child = process.processIdentifier
        let forwarded = ForwardedStop()
        let sources = StopForwarding.install(
            [SIGUSR2], queue: DispatchQueue.global(qos: .userInitiated)
        ) { number in
            forwarded.record(number)
            kill(child, SIGTERM)
        }
        defer {
            sources.forEach { $0.cancel() }
            signal(SIGUSR2, SIG_DFL)
        }
        kill(getpid(), SIGUSR2)
        // Bounded, so a signal that is never passed on fails here rather than hanging the suite.
        let deadline = Date().addingTimeInterval(5)
        while process.isRunning && Date() < deadline { usleep(20_000) }
        XCTAssertFalse(process.isRunning, "the signal was not passed on")
        guard !process.isRunning else { return }
        XCTAssertEqual(process.terminationReason, .uncaughtSignal)
        XCTAssertEqual(process.terminationStatus, SIGTERM)
        XCTAssertEqual(forwarded.received, SIGUSR2)
    }

    /// A stop that lands once the signal is ignored is passed on: ignored before its source
    /// registered, one landing in between was dropped, and the daemon still started.
    func testAStopOnceTheSignalIsIgnoredIsPassedOn() {
        let arrived = DispatchSemaphore(value: 0)
        let sources = StopForwarding.install(
            [SIGUSR2], queue: DispatchQueue.global(qos: .userInitiated),
            ignored: { number in kill(getpid(), number) }
        ) { _ in arrived.signal() }
        defer {
            sources.forEach { $0.cancel() }
            signal(SIGUSR2, SIG_DFL)
        }
        XCTAssertEqual(arrived.wait(timeout: .now() + 2), .success, "the stop was dropped")
    }

    /// The premise for installing before the daemon starts: Foundation starts a child with every
    /// signal's default action and none blocked, whatever the parent ignores.
    func testAFoundationChildDoesNotInheritAnIgnoredSignal() throws {
        let sources = StopForwarding.install(
            [SIGUSR2], queue: DispatchQueue.global(qos: .userInitiated)
        ) { _ in }
        defer {
            sources.forEach { $0.cancel() }
            signal(SIGUSR2, SIG_DFL)
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        // `kill -USR2 $$` ends the shell only where the signal has its default action.
        process.arguments = ["-c", "kill -USR2 $$; exit 7"]
        try process.run()
        process.waitUntilExit()
        XCTAssertEqual(process.terminationReason, .uncaughtSignal)
        XCTAssertEqual(process.terminationStatus, SIGUSR2)
    }

    /// A signal the helper inherited as ignored (`nohup`) is left ignored and passed nowhere: a
    /// caller that ignored it did not mean it to stop the run.
    func testASignalInheritedAsIgnoredIsNotPassedOn() {
        signal(SIGUSR2, SIG_IGN)
        defer { signal(SIGUSR2, SIG_DFL) }
        let sources = StopForwarding.install(
            [SIGUSR2], queue: DispatchQueue.global(qos: .userInitiated)
        ) { _ in }
        defer { sources.forEach { $0.cancel() } }
        XCTAssertTrue(sources.isEmpty)
    }

    /// A stop that lands before the daemon's pid is known is passed on once it is.
    func testAStopBeforeTheDaemonStartsIsPassedOnOnceItHas() {
        let forwarded = ForwardedStop()
        XCTAssertNil(forwarded.record(SIGTERM), "no pid to pass it to yet")
        XCTAssertEqual(forwarded.started(4242), SIGTERM)
        XCTAssertEqual(forwarded.record(SIGINT), 4242)
        XCTAssertEqual(forwarded.received, SIGTERM)
    }

    func testAStartWithNoStopPassesNothingOn() {
        let forwarded = ForwardedStop()
        XCTAssertNil(forwarded.started(4242))
        XCTAssertEqual(forwarded.record(SIGHUP), 4242)
    }

    /// The helper ends the way the daemon did, so launchd and a shell see a signal, not a status.
    func testADaemonEndedByAStopSignalIsReRaised() {
        XCTAssertEqual(StopForwarding.signalToRaise(reason: .uncaughtSignal, status: SIGTERM), SIGTERM)
        XCTAssertEqual(StopForwarding.signalToRaise(reason: .uncaughtSignal, status: SIGKILL), SIGKILL)
        XCTAssertNil(StopForwarding.signalToRaise(reason: .exit, status: SIGTERM))
        // A crash is not raised again: the helper would write a crash report of its own.
        XCTAssertNil(StopForwarding.signalToRaise(reason: .uncaughtSignal, status: SIGSEGV))
    }
}
