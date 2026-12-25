import Foundation

/// The three answers a re-check gives.
///
/// `unknown` is not a failure and is never drawn as a success. On the daemon's side "I could not
/// look" and "it is fixed" are both an empty row list, which is the whole reason a third answer
/// exists and why nothing here may round it towards either of the other two.
enum RecheckVerdict: String, Decodable, Equatable {
    case cleared
    case open
    case unknown

    /// 0 cleared, 1 still open, anything else could not tell. A process killed by a signal has
    /// no exit code at all: `terminationStatus` then contains the signal's number, and SIGHUP is 1,
    /// so reading it as an exit code would turn a killed check into "still open".
    init(exitStatus: Int32, signaled: Bool) {
        guard !signaled else {
            self = .unknown
            return
        }
        switch exitStatus {
        case 0: self = .cleared
        case 1: self = .open
        default: self = .unknown
        }
    }

    /// The verdict when the exit code and the report both answered. Unknown from either side is
    /// the answer, because a check that could not look must never report cleared, and exit 0
    /// beside a report saying it could not tell is exactly that check. Between cleared and open
    /// the exit code wins: it was the contract before the report existed.
    static func reconciling(exit: RecheckVerdict, report: RecheckVerdict) -> RecheckVerdict {
        exit == .unknown || report == .unknown ? .unknown : exit
    }
}

/// The last stdout line of `resolutions.py --recheck <category> [--path <item>] --outcome-json`.
///
/// The identity and the verdict are required, so a line that cannot say what it answered or
/// what the answer was is not a report at all. The light fields are optional: a category with
/// no light has nothing to put there, and a missing explanation must not discard the note.
struct RecheckReport: Decodable, Equatable {
    static let supportedSchema = 1

    let schema: Int
    let category: String
    /// Empty when the re-check covered the whole category rather than one item.
    let path: String
    /// Decoded strictly: an outcome this app has no case for fails the whole line, which falls
    /// back to the exit code rather than guessing what a new word means.
    let outcome: RecheckVerdict
    /// What was measured, or why it could not be, as the log words it: category key and all.
    let note: String
    /// The same answer for a person: what moved, in words, then what was measured. Optional,
    /// because a daemon from before it writes none, and the note is then all there is.
    let summary: String?
    /// Item rows gone and still listed after the merge; -1 when nothing was published.
    let itemsCleared: Int?
    let itemsLeft: Int?
    let openRows: Int?
    let light: String?
    let lightReasonsOpen: Int?
    /// Null when the daemon could not read the light, which is not the same as failing.
    let lightPassed: Bool?
    let checkedUTC: String?

    enum CodingKeys: String, CodingKey {
        case schema
        case category
        case path
        case outcome
        case note
        case summary
        case itemsCleared = "items_cleared"
        case itemsLeft = "items_left"
        case openRows = "open_rows"
        case light
        case lightReasonsOpen = "light_reasons_open"
        case lightPassed = "light_passed"
        case checkedUTC = "checked_utc"
    }
}

/// The two answers one re-check gave, kept when they were not the same answer.
struct RecheckDisagreement: Equatable {
    let exitStatus: RecheckVerdict
    let report: RecheckVerdict
}

/// What one re-check established, once its report and its exit code have been reconciled.
struct RecheckOutcome: Equatable {
    /// `RecheckVerdict.reconciling` of the two halves, or the exit code alone when there is no
    /// usable report. A daemon whose halves disagree can only move this towards could not
    /// verify: the report cannot turn exit 1 into cleared, and exit 0 cannot outvote a report
    /// that says it did not look.
    let verdict: RecheckVerdict
    let note: String
    /// The parsed report, when it answered the question that was asked.
    let report: RecheckReport?
    /// Both answers when they differed, so the pane can say the two disagreed instead of
    /// quietly showing one of them.
    let disagreement: RecheckDisagreement?

    /// What the pane shows: the report's summary when it has one, else the note. A note the app
    /// composed itself (no report, a stopped process) is already in a person's words.
    var spoken: String {
        guard let summary = report?.summary, !summary.isEmpty else { return note }
        return summary
    }

    /// For every way the check never ran: no script, no interpreter, a launch that threw.
    static func couldNotRun(_ reason: String) -> RecheckOutcome {
        RecheckOutcome(verdict: .unknown, note: reason, report: nil, disagreement: nil)
    }
}

/// One process's stdout and exit, split into the verdict and everything that is only a log.
struct RecheckParse: Equatable {
    let outcome: RecheckOutcome
    /// The daemon's own log lines, forwarded to the app's stdout where they went before stdout
    /// was captured.
    let logLines: [String]
    /// What the app noticed about the answer: an absent or malformed report, a disagreement.
    let diagnostics: [String]
}

enum RecheckParser {
    /// Reads the report from the last non-empty line and reconciles it with the exit status.
    ///
    /// Everything before that line is log. A daemon older than the report prints a timestamped
    /// log line last, which does not start with `{` and falls through to the exit code.
    /// `stoppedAfter` is the ceiling the runner stopped the process at, nil when it ended alone;
    /// it has no default, so a caller cannot drop it and read a stopped process as an answer.
    static func parse(
        output: String, exitStatus: Int32, signaled: Bool, stoppedAfter: TimeInterval?,
        category: String, path: String
    ) -> RecheckParse {
        // Trimmed per line, so a trailing newline or a stray carriage return cannot hide the
        // report behind an "empty" last line.
        let lines = output.split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        let verdict = RecheckVerdict(exitStatus: exitStatus, signaled: signaled)
        let exitWords = signaled ? "signal \(exitStatus)" : "exit status \(exitStatus)"
        var diagnostics: [String] = []
        // Why there is no usable report, in the words the pane will show beside the verdict.
        var missing = "this daemon gave no reason with it"

        let decoded = lines.last.flatMap { decodeReport($0, diagnostics: &diagnostics) }
        if decoded == nil, lines.last?.hasPrefix("{") == true {
            missing = "its report could not be read"
        } else if decoded == nil {
            diagnostics.append("no outcome report on stdout; using the \(exitWords)")
        }
        let report = decoded.flatMap { candidate -> RecheckReport? in
            guard answers(candidate, category: category, path: path) else {
                diagnostics.append(
                    "report answers \(candidate.category) \(candidate.path) but the question "
                        + "was \(category) \(path); using the \(exitWords)"
                )
                missing = "its report answered a different question"
                return nil
            }
            return candidate
        }
        let logLines = decoded == nil ? lines : Array(lines.dropLast())

        if let stoppedAfter {
            // Ahead of everything the process said: once the ceiling passed, an exit status is
            // how it took being stopped, and a daemon that caught SIGTERM and exited 1 would
            // otherwise read as still open.
            let limit = String(format: "%gs", stoppedAfter)
            diagnostics.append(
                "no answer within \(limit); stopped it, and it ended with \(exitWords)"
            )
            return RecheckParse(
                outcome: RecheckOutcome(
                    verdict: .unknown, note: "no answer within \(limit), so it was stopped",
                    report: nil, disagreement: nil
                ),
                logLines: logLines, diagnostics: diagnostics
            )
        }
        if signaled {
            // A process stopped by a signal did not finish, whatever it printed on the way.
            diagnostics.append("stopped by \(exitWords) before it finished")
            return RecheckParse(
                outcome: RecheckOutcome(
                    verdict: .unknown,
                    note: "the re-check was stopped by \(exitWords) before it could answer",
                    report: nil, disagreement: nil
                ),
                logLines: logLines, diagnostics: diagnostics
            )
        }
        guard let report else {
            return RecheckParse(
                outcome: RecheckOutcome(
                    verdict: verdict, note: "\(exitWords); \(missing)", report: nil,
                    disagreement: nil
                ),
                logLines: logLines, diagnostics: diagnostics
            )
        }
        let reconciled = RecheckVerdict.reconciling(exit: verdict, report: report.outcome)
        var disagreement: RecheckDisagreement?
        if report.outcome != verdict {
            disagreement = RecheckDisagreement(exitStatus: verdict, report: report.outcome)
            let rule = reconciled == .unknown
                ? "either side not knowing makes it unknown" : "the exit status wins"
            diagnostics.append(
                "report says \(report.outcome.rawValue) but the \(exitWords) says "
                    + "\(verdict.rawValue); \(rule)"
            )
        }
        return RecheckParse(
            outcome: RecheckOutcome(
                verdict: reconciled, note: report.note, report: report, disagreement: disagreement
            ),
            logLines: logLines, diagnostics: diagnostics
        )
    }

    private static func decodeReport(
        _ line: String, diagnostics: inout [String]
    ) -> RecheckReport? {
        // A log line opens with its timestamp, never a brace, so only a line that opens like an
        // object is worth decoding; anything else is an older daemon, diagnosed by the caller.
        guard line.hasPrefix("{") else { return nil }
        do {
            let report = try JSONDecoder().decode(RecheckReport.self, from: Data(line.utf8))
            guard report.schema == RecheckReport.supportedSchema else {
                diagnostics.append(
                    "outcome report schema \(report.schema) is not "
                        + "\(RecheckReport.supportedSchema); using the exit status"
                )
                return nil
            }
            return report
        } catch {
            diagnostics.append(
                "last line is not an outcome report (\(error)); using the exit status"
            )
            return nil
        }
    }

    /// Whether a report is about the thing the window asked about. Paths are standardized on
    /// both sides so a trailing slash cannot turn a real answer into somebody else's.
    private static func answers(_ report: RecheckReport, category: String, path: String) -> Bool {
        // A closure so both sides go through the same rule; an empty path stays empty rather
        // than standardizing to ".".
        let standardized = { (raw: String) -> String in
            raw.isEmpty ? "" : (raw as NSString).standardizingPath
        }
        return report.category == category && standardized(report.path) == standardized(path)
    }
}

/// Everything one re-check process produced.
struct RecheckRun: Equatable {
    let output: String
    let exitStatus: Int32
    let signaled: Bool
    /// False when the process exited but something still held its stdout open past the grace
    /// period, so `output` contains what had arrived by then rather than everything.
    let drained: Bool
    /// The ceiling, when the process had not ended by it and was stopped; nil when it ended on
    /// its own.
    let stoppedAfter: TimeInterval?
}

/// Runs the daemon's re-check and hands back its stdout and exit together.
enum RecheckRunner {
    /// How long to keep reading after the process exits. The report is printed before exit, so
    /// it is normally already read; this only bounds the case where a grandchild inherited the
    /// descriptor and keeps the pipe open, which would otherwise hold "Checking…" on the button
    /// for as long as that grandchild lives.
    static let drainGrace: TimeInterval = 5

    /// How long from launch a re-check may run before it is stopped and settles as could not
    /// verify. Most categories answer from disk in well under a second and the network-backed
    /// ones need one round trip, so this is generous on purpose: it bounds the daemon that never
    /// answers, which would otherwise hold "Checking…" on the button for as long as it hangs.
    /// Stopping it is safe because the status lock is an flock, which the kernel releases when
    /// the holder dies, and every artifact is replaced whole, so a kill mid-write leaves the old
    /// document rather than part of a new one.
    static let ceiling: TimeInterval = 60

    /// How long a stopped re-check's process group has to exit on SIGTERM before SIGKILL.
    static let terminationGrace: TimeInterval = 2

    /// `--outcome-json` on every invocation. A daemon older than the report ignores flags it
    /// does not know, and its last line is then a log line, which is the fallback path.
    /// `verifyFolder` runs the folder check for the item's receipt first (*Verify Folder*), with
    /// a path only: the check is for one tool's package.
    static func arguments(
        daemon: String, category: String, path: String?, verifyFolder: Bool = false
    ) -> [String] {
        var argv = [daemon, "--recheck", category]
        if let path, !path.isEmpty {
            argv += ["--path", path]
            if verifyFolder { argv.append("--verify-folder") }
        }
        return argv + ["--outcome-json"]
    }

    /// Starts the process and calls `completion` exactly once, on a background queue.
    ///
    /// Stdout is drained while the process runs, never after it exits. A pipe buffers 64KB; a
    /// daemon that logs more than that before exiting blocks on its next write, and a reader
    /// that waits for the exit first waits for ever. Stderr is left inherited, so it still
    /// lands in the app's own log. A process still running at `ceiling` is stopped, and the
    /// completion then waits for its exit like any other.
    @discardableResult
    static func start(
        executable: String,
        arguments: [String],
        environment: [String: String]?,
        drainGrace: TimeInterval = drainGrace,
        ceiling: TimeInterval = ceiling,
        terminationGrace: TimeInterval = terminationGrace,
        completion: @escaping @Sendable (RecheckRun) -> Void
    ) throws -> Process {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        if let environment {
            process.environment = environment
        }
        let output = Pipe()
        process.standardOutput = output
        let collector = OutputCollector()
        let race = CeilingRace()
        process.terminationHandler = { finished in
            running.remove(finished)
            let status = finished.terminationStatus
            let signaled = finished.terminationReason == .uncaughtSignal
            let stoppedAfter = race.ended() ? ceiling : nil
            // Off the termination queue, because waiting for the reader can take the whole
            // grace period and that queue is Foundation's, not ours to hold.
            DispatchQueue.global(qos: .userInitiated).async {
                let drained = collector.waitForEnd(timeout: drainGrace)
                output.fileHandleForReading.readabilityHandler = nil
                completion(
                    RecheckRun(
                        output: collector.text, exitStatus: status, signaled: signaled,
                        drained: drained, stoppedAfter: stoppedAfter
                    )
                )
            }
        }
        try process.run()
        let leader = process.processIdentifier
        running.insert(process)
        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + ceiling) {
            guard race.expired() else { return }
            stop(leader, grace: terminationGrace)
        }
        // Attached after a successful launch: data written before this waits in the pipe, and a
        // launch that throws then leaves no handler attached to a pipe nobody will ever close.
        output.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            // Empty means end of file: every writer has closed, the child and anything it left
            // holding the descriptor.
            guard !chunk.isEmpty else {
                handle.readabilityHandler = nil
                collector.finish()
                return
            }
            collector.append(chunk)
        }
        return process
    }

    /// The re-checks started and not yet ended, for `stopRunning`.
    private static let running = RunningLeaders()

    /// SIGTERM to every re-check still running, for the app's quit: each is the leader of a
    /// group of its own, so it outlived the app, with whatever it started. Its stop handler
    /// stops its children. No SIGKILL after a grace, since the app is ending.
    static func stopRunning() {
        // Only those still running: Foundation reaps a child as it marks it ended, so a pid
        // whose process is still running has not been reused.
        for process in running.all() where process.isRunning {
            let leader = process.processIdentifier
            kill(getpgid(leader) == leader ? -leader : leader, SIGTERM)
        }
    }

    /// SIGTERM to the re-check's process group, then SIGKILL to whatever of it is left.
    ///
    /// The group, not the pid: Foundation starts each `Process` as the leader of a group of its
    /// own, so whatever the daemon starts without a session of its own stops with it. The
    /// daemon's `git` and `autopkg` children do run in sessions of their own, so the SIGTERM
    /// reaches them through the daemon's handler (`child_usage.stop_children_on_signals`), which
    /// stops each live child group before the daemon exits. The SIGKILL two seconds later
    /// cannot be caught, so a daemon that ignored the SIGTERM leaves its children running.
    /// The group only when it is the child's own: a group shared with the app would stop the
    /// app as well, so a child found in any other group is sent the signal by pid alone.
    private static func stop(_ leader: pid_t, grace: TimeInterval) {
        let target = getpgid(leader) == leader ? -leader : leader
        kill(target, SIGTERM)
        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + grace) {
            // Zero means something is still alive: a SIGTERM ignored, or a child that outlived
            // its parent. A group that answers is still the re-check's, because an id is not
            // reused while a group it names has a member.
            if kill(target, 0) == 0 {
                kill(target, SIGKILL)
            }
        }
    }

    /// The re-checks running, inserted at launch and removed at exit, under a lock: the
    /// termination handler runs on Foundation's queue and a quit on the main thread. One that
    /// ended before it was inserted is not kept, since its termination handler has run.
    final class RunningLeaders: @unchecked Sendable {
        private let lock = NSLock()
        private var processes: [ObjectIdentifier: Process] = [:]

        func insert(_ process: Process) {
            lock.lock()
            defer { lock.unlock() }
            guard process.isRunning else { return }
            processes[ObjectIdentifier(process)] = process
        }

        func remove(_ process: Process) {
            lock.lock()
            defer { lock.unlock() }
            processes[ObjectIdentifier(process)] = nil
        }

        func all() -> [Process] {
            lock.lock()
            defer { lock.unlock() }
            return Array(processes.values)
        }
    }

    /// Which came first, the process ending or the ceiling passing. Exactly one wins, under the
    /// lock, so a process cannot be both stopped and believed.
    ///
    /// A process that ends in the same instant the ceiling passes may lose the race and be
    /// reported as stopped. That is the side to err on: a real answer called could not verify
    /// costs one more click, where believing a stopped process would trust an exit status that
    /// was only how it took the signal.
    private final class CeilingRace: @unchecked Sendable {
        private enum Phase {
            case running
            case ended
            case stopped
        }

        private let lock = NSLock()
        private var phase = Phase.running

        /// The ceiling passed. True when it passed first, and the process is to be stopped.
        func expired() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            guard phase == .running else { return false }
            phase = .stopped
            return true
        }

        /// The process ended. True when the ceiling had already stopped it.
        func ended() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            if phase == .running {
                phase = .ended
            }
            return phase == .stopped
        }
    }

    /// Stdout accumulated from the readability handler's queue and read from another.
    ///
    /// `@unchecked Sendable` because the only mutable state is the buffer, and every access to
    /// it is inside the lock.
    private final class OutputCollector: @unchecked Sendable {
        private let lock = NSLock()
        private var buffer = Data()
        private let ended = DispatchSemaphore(value: 0)

        func append(_ chunk: Data) {
            lock.lock()
            buffer.append(chunk)
            lock.unlock()
        }

        func finish() {
            ended.signal()
        }

        func waitForEnd(timeout: TimeInterval) -> Bool {
            ended.wait(timeout: .now() + timeout) == .success
        }

        var text: String {
            lock.lock()
            defer { lock.unlock() }
            return String(decoding: buffer, as: UTF8.self)
        }
    }
}
