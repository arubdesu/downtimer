import Foundation

/// The stop signals the check helper passes on to the daemon it started.
///
/// Foundation starts each `Process` as the leader of a process group of its own (measured with a
/// scratch binary on 2026-12-25: the child's pgid was its own pid, not the parent's). So a stop
/// meant for the helper never reaches the daemon: launchd sends SIGTERM to the job's pid and, once
/// it exits, kills what is left of the job's own group (`AbandonProcessGroup` in
/// launchd.plist(5)), and a terminal's Control-C goes to its foreground group. Without this the
/// helper ended at once and the daemon ran on, reparented to launchd, with every child it had
/// started. The daemon's own handler (`child_usage.stop_children_on_signals`) then stops its
/// children.
enum StopForwarding {
    static let signals: [Int32] = [SIGTERM, SIGINT, SIGHUP]
    /// How long `install` waits for a source's registration before it ignores the signal anyway.
    static let registrationWait: DispatchTimeInterval = .seconds(1)

    /// Replaces each signal's default action with `forward(signal)`, called on `queue`, once the
    /// signal's source is registered. `ignored` runs right after each signal is ignored; tests
    /// send the signal there. The sources stop forwarding once canceled; keep them until the
    /// daemon exits. Installed before the daemon starts, so a stop in between is not the default
    /// action ending the helper alone:
    /// Foundation starts a child with every signal's default action and none blocked, whatever
    /// the parent ignores (measured 2026-12-25, `testAFoundationChildDoesNotInheritAnIgnoredSignal`).
    static func install(
        _ signals: [Int32], queue: DispatchQueue,
        ignored: (Int32) -> Void = { _ in },
        forward: @escaping @Sendable (Int32) -> Void
    ) -> [DispatchSourceSignal] {
        signals.compactMap { number in
            // One the helper inherited as ignored (`nohup`) stays ignored and is passed nowhere:
            // the caller that ignored it did not mean it to stop the run.
            guard !isIgnored(number) else { return nil }
            let source = DispatchSource.makeSignalSource(signal: number, queue: queue)
            source.setEventHandler { forward(number) }
            // The source registers with the kernel after `resume` returns, on dispatch's own
            // queue. Ignored before then, a stop in between was dropped and the daemon still
            // started; until then the inherited action stands, which ends the helper before
            // any daemon exists.
            let registered = DispatchSemaphore(value: 0)
            source.setRegistrationHandler { registered.signal() }
            source.resume()
            _ = registered.wait(timeout: .now() + registrationWait)
            // Ignored, so the kernel's default action (ending the helper) does not run; the
            // source still sees the signal arrive.
            signal(number, SIG_IGN)
            ignored(number)
            return source
        }
    }

    /// Whether `number`'s action in this process is to ignore it.
    static func isIgnored(_ number: Int32) -> Bool {
        var current = sigaction()
        guard sigaction(number, nil, &current) == 0 else { return false }
        return unsafeBitCast(current.__sigaction_u.__sa_handler, to: Int.self)
            == unsafeBitCast(SIG_IGN, to: Int.self)
    }

    /// The signal the helper ends itself with, after a daemon that `reason` and `status` say a
    /// signal ended: a stop signal or SIGKILL, so launchd and a shell see the run stopped as it
    /// was, not a status of 15. None for an exit, or for a crash, whose re-raise would write a
    /// crash report naming the helper; that answers as the status alone.
    static func signalToRaise(reason: Process.TerminationReason, status: Int32) -> Int32? {
        guard reason == .uncaughtSignal, signals.contains(status) || status == SIGKILL else {
            return nil
        }
        return status
    }
}

/// The first stop signal the helper received, and the daemon's pid once it started. Set from the
/// signal sources' queue and the main thread, under one lock, so a stop that lands while the
/// daemon starts is passed on exactly once: by `record` when the pid is known, else by the
/// caller of `started`.
final class ForwardedStop: @unchecked Sendable {
    private let lock = NSLock()
    private var signalNumber: Int32 = 0
    private var daemonPID: pid_t = 0

    /// Notes `number`; returns the pid to pass it to, nil while the daemon has not started.
    @discardableResult
    func record(_ number: Int32) -> pid_t? {
        lock.lock()
        defer { lock.unlock() }
        if signalNumber == 0 { signalNumber = number }
        return daemonPID == 0 ? nil : daemonPID
    }

    /// Notes the daemon's pid; returns a stop received before it, for the caller to pass on.
    func started(_ pid: pid_t) -> Int32? {
        lock.lock()
        defer { lock.unlock() }
        daemonPID = pid
        return signalNumber == 0 ? nil : signalNumber
    }

    var received: Int32 {
        lock.lock()
        defer { lock.unlock() }
        return signalNumber
    }
}
