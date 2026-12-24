import AppKit
import CryptoKit

/// What the old copy records just before it relaunches into the new one.
struct PendingHealth: Codable, Equatable {
    let fromBuild: String
    let toBuild: String
    let armedUTC: String
    let installedApp: String
    /// `ProcessInfo.systemUptime` at arming, which does not advance while the Mac sleeps, so the
    /// deadlines count awake time. Nil from a build before this field: wall clock then.
    var armedUptime: Double? = nil
    /// `kern.bootsessionuuid` at arming: uptimes compare only within one boot.
    var bootSession: String? = nil
    /// The rollback's cause when its verdict could not be written: the record stays, and holds
    /// updates off, until a look writes it.
    var unrecordedVerdict: String? = nil
    /// The first arming's time for this install, kept when a watcher that was not running is
    /// armed again, so the install's timeouts count as one strike. Nil from a build before this
    /// field: the armed time then.
    var installID: String? = nil
    /// True when the relaunch started nothing and the undo had to wait for a light.
    var relaunchFailed: Bool? = nil

    /// The same attempt: one arming of one build. The fields the rollback adds do not count.
    func isAttempt(_ other: PendingHealth?) -> Bool {
        guard let other else { return false }
        return other.fromBuild == fromBuild && other.toBuild == toBuild && other.armedUTC == armedUTC
    }

    /// What `timed-out.json` keeps beside the build, so a strike is counted once per attempt.
    var attemptID: String { "\(fromBuild)->\(toBuild)@\(installID ?? armedUTC)" }

    /// Seconds awake since arming, when this record and the caller agree on the boot; nil to
    /// fall back to the wall clock.
    func awakeSinceArmed(uptime: TimeInterval?, bootSession: String?) -> TimeInterval? {
        guard let uptime, let armedUptime, let bootSession, self.bootSession == bootSession,
            uptime >= armedUptime
        else { return nil }
        return uptime - armedUptime
    }
}

/// What the new copy reports about itself: written once when its menubar is up, and again when
/// the two probes finish. Nil probe results are probes still running, never a pass.
///
/// The watcher that reads it is the previous build's code, so a field added here must be
/// optional: an older watcher ignores it, and a newer one reads its absence as unknown.
struct HealthReport: Codable, Equatable {
    let build: String
    let menubarUTC: String
    var daemonImports: Bool?
    var checksDryRun: Bool?
    var failures: [String]
    /// True when a probe was stopped at `UpdateHealth.probeLimit` rather than answering.
    var timedOut: Bool? = nil
    /// True when neither probe could run because this Mac has no interpreter: the probes say
    /// nothing about the build, and the menubar coming up is all that was measured.
    var unprobed: Bool? = nil
    /// `ProcessInfo.systemUptime` when the menubar came up; nil from a build before this field.
    var menubarUptime: Double? = nil
    var bootSession: String? = nil
    /// When both probes had answered: wall clock and `ProcessInfo.systemUptime`.
    var probedUTC: String? = nil
    var probedUptime: Double? = nil

    /// The probes have answered, or established they cannot: the watcher's judgment rests on
    /// what is written, and a relaunch does not run them again.
    var isFinal: Bool {
        (daemonImports != nil && checksDryRun != nil) || daemonImports == false || timedOut == true
            || unprobed == true
    }
}

/// The first health check after an update, and the rollback when it fails.
///
/// Three measurements, accepted by the operator as a first iteration: the daemon imports, the
/// nested `Downtimer Checks.app` passes a dry run, and the menubar comes up within 30 seconds.
/// The rollback is run by the **previous** bundle's own executable, started with `--rollback` by a
/// one-shot launch agent the old copy writes before relaunching, not by a script: App Management
/// guards edits to an app bundle by processes that are not signed by the bundle's team, and the
/// previous bundle is signed by the same team as the one it replaces. Whether that is true for a
/// rename of the bundle directory on macOS 27 and the current beta is not yet measured.
enum UpdateHealth {
    /// From arming to the new copy's menubar.
    static let menubarDeadline: TimeInterval = 30
    /// Each probe's own limit, after which it is stopped and counts as timed out.
    static let probeLimit: TimeInterval = 30
    /// From the menubar coming up, not from arming: the two probes run one after the other, so
    /// this is both their limits and a margin for writing the report and the watcher's next
    /// look. A deadline shorter than its parts rolled back a build whose probes were still
    /// inside their own limits.
    static let probeDeadline: TimeInterval = 2 * probeLimit + 30
    static let rollbackFlag = "--rollback"
    static let rollbackLabel = "com.github.arubdesu.downtimer.rollback"
    /// How long the watcher waits for a running light before giving up on the rollback.
    static let lockWait: TimeInterval = 15 * 60
    /// From arming to the last moment a watcher can still act: the whole check, the rollback's
    /// wait for the locks, and a minute's margin. Within it, nothing stages or installs, since
    /// the watcher of the first update that ships this is the previous build's code, which
    /// takes only the three run locks and not `update.lock`.
    static let watcherLifetime: TimeInterval = menubarDeadline + probeDeadline + lockWait + 60

    /// How far ahead of now an armed time may be and still count: a clock set back by more
    /// would otherwise hold updates off until it caught up.
    static let clockSkew: TimeInterval = 5 * 60

    /// The pending check for `build`, or for any build when `build` is nil, while a watcher may
    /// still act on it; nil otherwise. Nil for a record whose time does not parse or lies
    /// further ahead than `clockSkew`.
    ///
    /// Within the boot the record was armed in, the time is awake time, as the judgment counts
    /// it, so a Mac that slept does not reopen updates while the watcher still waits; otherwise
    /// the wall clock. A record whose verdict could not be written is in flight at any age, until
    /// a look writes it (`UpdateInstaller.retryUnrecordedVerdict`).
    static func inFlight(
        layout: UpdateLayout, build: String?, now: Date,
        uptime: TimeInterval? = ProcessInfo.processInfo.systemUptime,
        bootSession: String? = currentBootSession()
    ) -> PendingHealth? {
        guard let pending = pending(in: layout), build == nil || pending.toBuild == build else { return nil }
        if pending.unrecordedVerdict != nil { return pending }
        if let awake = pending.awakeSinceArmed(uptime: uptime, bootSession: bootSession) {
            return awake < watcherLifetime ? pending : nil
        }
        guard let armed = ISO8601DateFormatter().date(from: pending.armedUTC),
            now.timeIntervalSince(armed) < watcherLifetime,
            armed.timeIntervalSince(now) < clockSkew
        else { return nil }
        return pending
    }

    /// Any build's pending check while a watcher may act on it: in this copy's folder, or a
    /// renamed copy's first update in the folder every copy shared (`sharedLayout(naming:)`).
    static func anyInFlight(
        layout: UpdateLayout, now: Date, uptime: TimeInterval? = ProcessInfo.processInfo.systemUptime,
        bootSession: String? = currentBootSession()
    ) -> PendingHealth? {
        if let own = inFlight(layout: layout, build: nil, now: now, uptime: uptime, bootSession: bootSession) {
            return own
        }
        guard let shared = sharedLayout(naming: layout) else { return nil }
        return inFlight(layout: shared, build: nil, now: now, uptime: uptime, bootSession: bootSession)
    }

    /// The folder every copy in this folder shared before each had its own, when its pending
    /// record names this copy's installed path: a renamed copy's first update, armed there by the
    /// build before this one and judged there by its watcher. Nil when that folder is this
    /// copy's own, or its record is absent or another copy's.
    static func sharedLayout(naming layout: UpdateLayout) -> UpdateLayout? {
        guard layout.legacyDirectory != layout.directory else { return nil }
        let legacy = layout.legacy
        guard let pending = pending(in: legacy),
            URL(fileURLWithPath: pending.installedApp).resolvingSymlinksInPath().standardizedFileURL.path
                == layout.canonicalInstalledPath
        else { return nil }
        return legacy
    }

    /// This boot's `kern.bootsessionuuid`, read with `sysctlbyname`; a new one every boot, so
    /// uptimes are compared only within the boot they were taken in.
    static func currentBootSession() -> String? {
        var size = 0
        guard sysctlbyname("kern.bootsessionuuid", nil, &size, nil, 0) == 0, size > 0 else { return nil }
        var buffer = [CChar](repeating: 0, count: size)
        guard sysctlbyname("kern.bootsessionuuid", &buffer, &size, nil, 0) == 0 else { return nil }
        let session = String(cString: buffer)
        return session.isEmpty ? nil : session
    }

    /// The watcher's job label for one installed path: the shared label and the first 12 hex
    /// digits of the SHA-256 of the canonical installed path, so copies in different folders,
    /// each with its own update folder and `update.lock`, never boot out each other's watcher.
    static func rollbackLabel(for layout: UpdateLayout) -> String {
        let digest = SHA256.hash(data: Data(layout.canonicalInstalledPath.utf8))
        return rollbackLabel + "." + digest.map { String(format: "%02x", $0) }.joined().prefix(12)
    }

    /// Every label whose running job counts as this path's watcher: its own, and the shared
    /// label, the only one the build before this knows. The first update that ships this is armed
    /// and watched by that build under the shared label, so a job running under it is taken as
    /// the watcher, and no second one is started beside it; nothing here boots it out.
    static func watcherLabels(for layout: UpdateLayout) -> [String] {
        [rollbackLabel(for: layout), rollbackLabel]
    }

    enum Judgement: Equatable {
        case waiting
        case healthy
        /// A probe answered false: the build is broken here.
        case unhealthy(String)
        /// Something did not answer in time: whether the build is broken is not known.
        case timedOut(String)
    }

    /// `uptime` is `ProcessInfo.systemUptime` now. When it, the arming's and the menubar's are
    /// all known, every interval is awake time, so a Mac that slept between arming and the
    /// probes is not timed out for the sleep; otherwise the wall clock. `watcherFindsInterpreter`
    /// is the watcher's own lookup: a report that says no interpreter was found is believed only
    /// when the watcher finds none either, since the lookup is the new build's code.
    static func judge(
        pending: PendingHealth, report: HealthReport?, now: Date, uptime: TimeInterval? = nil,
        bootSession: String? = nil, watcherFindsInterpreter: Bool = false
    ) -> Judgement {
        let formatter = ISO8601DateFormatter()
        guard let armed = formatter.date(from: pending.armedUTC) else {
            return .unhealthy("the pending record's time does not parse")
        }
        let awake = pending.awakeSinceArmed(uptime: uptime, bootSession: bootSession)
            .flatMap { since in uptime.map { ($0, $0 - since) } }
        let sinceArmed = awake.map { $0.0 - $0.1 } ?? now.timeIntervalSince(armed)
        let menubar = Int(menubarDeadline)
        guard let report, report.build == pending.toBuild else {
            if sinceArmed > menubarDeadline {
                return .timedOut("build \(pending.toBuild)'s menubar did not come up within \(menubar)s")
            }
            return .waiting
        }
        guard let up = formatter.date(from: report.menubarUTC) else {
            return .unhealthy("build \(pending.toBuild)'s report has a menubar time that does not parse")
        }
        let upAwake = awake.flatMap { pair in
            report.menubarUptime.flatMap {
                report.bootSession == bootSession && $0 >= pair.1 && $0 <= pair.0 ? $0 : nil
            }
        }
        let armedToMenubar = awake.flatMap { pair in upAwake.map { $0 - pair.1 } } ?? up.timeIntervalSince(armed)
        let sinceMenubar = awake.flatMap { pair in upAwake.map { pair.0 - $0 } } ?? now.timeIntervalSince(up)
        if armedToMenubar > menubarDeadline {
            return .timedOut("build \(pending.toBuild)'s menubar came up after \(menubar)s")
        }
        // No interpreter: the probes measured nothing, and the menubar came up in time.
        if report.unprobed == true {
            guard !watcherFindsInterpreter else {
                return .unhealthy("build \(pending.toBuild) found no interpreter for its probes, and "
                    + "build \(pending.fromBuild) finds one")
            }
            return .healthy
        }
        // A definite false is a failure even beside a probe that was stopped, which says nothing.
        if report.daemonImports == false || report.checksDryRun == false {
            return .unhealthy(report.failures.joined(separator: "; "))
        }
        if report.timedOut == true {
            return .timedOut(report.failures.joined(separator: "; "))
        }
        if report.daemonImports == true && report.checksDryRun == true {
            // When they finished, by the same clock rules: a pass found late is still on time
            // only if it was written on time.
            let probedAwake = upAwake.flatMap { up in
                report.probedUptime.flatMap { probed in
                    awake.flatMap { pair in probed >= up && probed <= pair.0 ? probed - up : nil }
                }
            }
            let menubarToProbed = probedAwake
                ?? report.probedUTC.flatMap { formatter.date(from: $0) }.map { $0.timeIntervalSince(up) }
            if let menubarToProbed, menubarToProbed > probeDeadline {
                return .timedOut("build \(pending.toBuild)'s probes finished \(Int(menubarToProbed))s after "
                    + "its menubar, past \(Int(probeDeadline))s")
            }
            return .healthy
        }
        if sinceMenubar > probeDeadline {
            return .timedOut("build \(pending.toBuild)'s probes did not finish within "
                + "\(Int(probeDeadline))s of its menubar")
        }
        return .waiting
    }

    // MARK: - The old copy, before it relaunches

    /// Writes the pending record and the rollback agent, and hands the agent to launchd.
    /// Nil when armed, else the reason, in which case the caller swaps back.
    static func arm(
        layout: UpdateLayout, fromBuild: String, toBuild: String, now: Date,
        uptime: TimeInterval? = ProcessInfo.processInfo.systemUptime,
        bootSession: String? = currentBootSession(), installID: String? = nil,
        launch: (_ plist: URL) -> String?
    ) -> String? {
        let armedUTC = ISO8601DateFormatter().string(from: now)
        let pending = PendingHealth(
            fromBuild: fromBuild, toBuild: toBuild, armedUTC: armedUTC,
            installedApp: layout.installedApp.path, armedUptime: uptime, bootSession: bootSession,
            installID: installID ?? armedUTC
        )
        do {
            try? FileManager.default.removeItem(at: layout.healthReport)
            try JSONEncoder().encode(pending).write(to: layout.pendingHealth, options: .atomic)
            try writeAgent(layout)
        } catch {
            return "arming the health check: \(error.localizedDescription)"
        }
        return launch(layout.rollbackAgent)
    }

    /// The one-shot agent's plist, which runs the previous bundle's executable with `--rollback`.
    static func writeAgent(_ layout: UpdateLayout) throws {
        let agent: [String: Any] = [
            "Label": rollbackLabel(for: layout),
            "ProgramArguments": [
                layout.previousApp.appendingPathComponent("Contents/MacOS/Downtimer").path,
                rollbackFlag, layout.installedApp.path,
            ],
            "RunAtLoad": true,
            "ProcessType": "Background",
            // launchd sends a job's stderr nowhere unless the plist names a file.
            "StandardErrorPath": NSString(string: "~/Library/Logs/Downtimer/update.log")
                .expandingTildeInPath,
        ]
        let plist = try PropertyListSerialization.data(fromPropertyList: agent, format: .xml, options: 0)
        try plist.write(to: layout.rollbackAgent, options: .atomic)
    }

    /// Starts a watcher for the pending record on disk when none is running. A record is not
    /// proof of a watcher: `arm` writes it before the plist and the bootstrap, and the job lasts
    /// one login, so a crash in between, a logout or a restart leaves the record and no watcher.
    ///
    /// A final report is kept with its record, so the watcher judges the attempt as it ended.
    /// Without one, the attempt is armed again from now: judged against the old time, a logout
    /// or a restart inside the check would time out a build that never had its chance. Arming
    /// again keeps `timed-out.json`, so it adds no strike and removes none. Nil when a watcher
    /// runs or was started, else the reason; a reason too when `previous/` holds no executable
    /// to roll back with, since a watcher started then could not act.
    static func ensureWatcher(
        layout: UpdateLayout, isRunning: () -> Bool, launch: (URL) -> String?, now: Date = Date()
    ) -> String? {
        guard let pending = pending(in: layout), !isRunning() else { return nil }
        let executable = layout.previousApp.appendingPathComponent("Contents/MacOS/Downtimer")
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            return "previous/ has no Downtimer executable to roll back with"
        }
        let final = report(in: layout).map { $0.build == pending.toBuild && $0.isFinal } ?? false
        if !final {
            return arm(layout: layout, fromBuild: pending.fromBuild, toBuild: pending.toBuild, now: now,
                       installID: pending.installID ?? pending.armedUTC, launch: launch)
        }
        do {
            try writeAgent(layout)
        } catch {
            return "writing the rollback agent: \(error.localizedDescription)"
        }
        return launch(layout.rollbackAgent)
    }

    /// Whether launchd runs the rollback job now. A bootstrapped job with `RunAtLoad` stays loaded
    /// after its process exits, so loaded is not enough: `launchctl print` names the job's state,
    /// and no framework reads another job's state, so its `state = running` line is the answer.
    static func watcherIsRunning(labels: [String]) -> Bool {
        labels.contains { watcherIsRunning(label: $0) }
    }

    static func watcherIsRunning(label: String) -> Bool {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        process.arguments = ["print", "gui/\(getuid())/\(label)"]
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch { return false }
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { return false }
        return String(decoding: data, as: UTF8.self).contains("state = running")
    }

    /// `launchctl bootstrap` into this user's GUI domain, from a plist outside `~/Library/LaunchAgents`
    /// so it lasts one login at most and is never a Login Items entry. A leftover job of the same
    /// label from an earlier update is booted out first.
    /// Boots out only `label`, this path's own job from an earlier update, never the shared
    /// label, whose job may be the first update's watcher or another folder's.
    static func bootstrapAgent(
        _ plist: URL, label: String, run: (String, [String]) -> Int32
    ) -> String? {
        let domain = "gui/\(getuid())"
        _ = run("/bin/launchctl", ["bootout", "\(domain)/\(label)"])
        let status = run("/bin/launchctl", ["bootstrap", domain, plist.path])
        return status == 0 ? nil : "launchctl bootstrap exited \(status)"
    }

    /// The live form: the label is the plist's own.
    static func bootstrapAgent(_ plist: URL) -> String? {
        guard let label = NSDictionary(contentsOf: plist)?["Label"] as? String else {
            return "\(plist.path) names no Label"
        }
        return bootstrapAgent(plist, label: label) { run($0, $1) }
    }

    // MARK: - The new copy, after it relaunched

    static func pending(in layout: UpdateLayout) -> PendingHealth? {
        guard let data = try? Data(contentsOf: layout.pendingHealth) else { return nil }
        return try? JSONDecoder().decode(PendingHealth.self, from: data)
    }

    static func report(in layout: UpdateLayout) -> HealthReport? {
        guard let data = try? Data(contentsOf: layout.healthReport) else { return nil }
        return try? JSONDecoder().decode(HealthReport.self, from: data)
    }

    static func write(_ report: HealthReport, in layout: UpdateLayout) {
        try? JSONEncoder().encode(report).write(to: layout.healthReport, options: .atomic)
    }

    /// The probe script: import every module in the daemon directory, with the vendored bindings
    /// on the path, and write no bytecode into the sealed bundle.
    static let importScript = """
        import importlib, os, sys
        daemon = sys.argv[1]
        sys.path[:0] = [daemon, os.path.join(os.path.dirname(daemon), "vendor")]
        for name in sorted(entry[:-3] for entry in os.listdir(daemon) if entry.endswith(".py")):
            importlib.import_module(name)
        """

    /// `run`'s status for a program stopped at its limit.
    static let stoppedAtLimit: Int32 = -2
    /// How long a program stopped at its limit has to exit after SIGTERM before SIGKILL.
    static let killGrace: TimeInterval = 2

    /// The two probes, run against `app`. `runner` answers an executable and its arguments with an
    /// exit status, so a test can fail either probe without an interpreter. A probe stopped at its
    /// limit answers nil, not false, because it established nothing, and `timedOut` is true. The
    /// dry run runs after an import that was stopped, with its own limit, since a definite false
    /// from it is a failure whatever the import did.
    static func probe(
        app: URL, python: String?, runner: (_ executable: String, _ arguments: [String]) -> Int32
    ) -> (daemonImports: Bool?, checksDryRun: Bool?, failures: [String], timedOut: Bool) {
        var failures: [String] = []
        let limit = Int(probeLimit)
        let daemon = app.appendingPathComponent("Contents/Resources/daemon").path
        var imports: Bool?
        var timedOut = false
        if let python {
            let status = runner(python, ["-I", "-B", "-c", importScript, daemon])
            if status == stoppedAtLimit {
                failures.append("the daemon's import did not finish within \(limit)s")
                timedOut = true
            } else {
                imports = status == 0
                if status != 0 { failures.append("the daemon did not import (exit \(status))") }
            }
        } else {
            // Not the build's failure: no build's daemon runs on a Mac without the interpreter,
            // and the checks app needs it too. Unknown, not false, so no build is refused for it.
            return (nil, nil, ["not probed: no interpreter to import the daemon with"], false)
        }
        // `--help` runs the whole path a scheduled check takes - the helper finds the daemon and the
        // interpreter, and the daemon's top-level imports load - and stops before reading anything.
        let checks = app.appendingPathComponent(AppIdentity.checksBundleProgram).path
        let status = runner(checks, [DowntimerApp.runChecksFlag, "--help"])
        if status == stoppedAtLimit {
            failures.append("Downtimer Checks' dry run did not finish within \(limit)s")
            return (imports, nil, failures, true)
        }
        if status != 0 { failures.append("Downtimer Checks' dry run exited \(status)") }
        return (imports, status == 0, failures, timedOut)
    }

    /// Runs a program to completion with a time limit, output discarded; -1 when it would not start
    /// and `stoppedAtLimit` when it ran past the limit and was stopped.
    static func run(_ executable: String, _ arguments: [String], limit: TimeInterval = 30) -> Int32 {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = environment
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let finished = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in finished.signal() }
        do { try process.run() } catch { return -1 }
        if finished.wait(timeout: .now() + limit) == .timedOut {
            // SIGTERM, then SIGKILL for a program that ignores it, reaped before returning, so
            // the next probe never starts beside it.
            process.terminate()
            if finished.wait(timeout: .now() + killGrace) == .timedOut {
                // Its process group too, when it leads one, so a grandchild does not run on.
                let pid = process.processIdentifier
                kill(getpgid(pid) == pid ? -pid : pid, SIGKILL)
                process.waitUntilExit()
            }
            return stoppedAtLimit
        }
        return process.terminationStatus
    }

    // MARK: - The watcher: the previous bundle's executable, run with --rollback

    enum WatchOutcome: Equatable {
        case noPending
        case healthy
        case rolledBack(String)
        case rollbackFailed(String)

        /// The `--rollback` process's exit status, ascending in the order each can first happen.
        var exitStatus: Int32 {
            switch self {
            case .healthy: return 0
            case .noPending: return 1
            case .rolledBack: return 2
            case .rollbackFailed: return 3
            }
        }
    }

    /// Waits for the new build's report, and rolls back to the previous version if it is unhealthy.
    /// Every effect is injected, so a test drives the whole decision against fixture bundles.
    static func watch(
        layout: UpdateLayout, lockDirectory: URL, now: () -> Date, sleep: (TimeInterval) -> Void,
        stopFailedCopies: () -> Void, relaunch: (URL) -> Void, lockWait: TimeInterval = lockWait,
        uptime: () -> TimeInterval? = { ProcessInfo.processInfo.systemUptime },
        findsInterpreter: () -> Bool = { false }, bootSession: () -> String? = { currentBootSession() }
    ) -> WatchOutcome {
        guard let pending = pending(in: layout) else { return .noPending }
        var why = ""
        var cause = UpdateInstaller.RollbackCause.failed
        let interpreter = findsInterpreter()
        let boot = bootSession()
        // Awake time, as the judgment counts: a Mac asleep through a wait has not waited.
        func waitStart() -> (giveUp: Date, uptime: TimeInterval?) { (now().addingTimeInterval(lockWait), uptime()) }
        func waitedOut(_ start: (giveUp: Date, uptime: TimeInterval?)) -> Bool {
            if let startUptime = start.uptime, let current = uptime(), current >= startUptime {
                return current - startUptime >= lockWait
            }
            return now() >= start.giveUp
        }
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        while true {
            // The relaunch started nothing, and its undo waited for a light: finished here, with
            // no verdict, since the build never ran.
            // Not once the build reported: it started another way, and is judged as usual.
            if let current = self.pending(in: layout), pending.isAttempt(current), current.relaunchFailed == true,
                report(in: layout)?.build != pending.toBuild {
                let start = waitStart()
                while report(in: layout)?.build != pending.toBuild {
                    guard pending.isAttempt(self.pending(in: layout)) else { return .noPending }
                    guard let failure = installer.undoAfterFailedRelaunch(attempt: current) else { return .noPending }
                    if waitedOut(start) {
                        return .rollbackFailed("the relaunch started nothing, and putting the install back "
                            + "failed: \(failure)")
                    }
                    sleep(5)
                }
            }
            switch judge(
                pending: pending, report: report(in: layout), now: now(), uptime: uptime(),
                bootSession: boot, watcherFindsInterpreter: interpreter
            ) {
            case .waiting:
                // Armed again, or put back after a relaunch that started nothing: not this
                // watcher's attempt any more.
                guard pending.isAttempt(self.pending(in: layout)) else { return .noPending }
                sleep(1)
                continue
            case .healthy:
                // Under `update.lock`, read again, as every change to the folder is; only this
                // attempt's records, since one that is not this one is not this watcher's to
                // remove. A lock held past the wait leaves them, and the record goes out of
                // flight when its lifetime ends.
                let start = waitStart()
                while true {
                    switch UpdateDirectoryLock.take(layout) {
                    case .success(let handle):
                        if pending.isAttempt(self.pending(in: layout)) {
                            try? FileManager.default.removeItem(at: layout.pendingHealth)
                            try? FileManager.default.removeItem(at: layout.rollbackAgent)
                        }
                        close(handle)
                        return .healthy
                    case .failure:
                        if waitedOut(start) { return .healthy }
                        sleep(1)
                    }
                }
            case .unhealthy(let reason):
                why = reason
            case .timedOut(let reason):
                why = reason
                cause = .timedOut
            }
            break
        }
        let start = waitStart()
        while true {
            switch installer.rollBack(cause: cause, attempt: pending) {
            case .swapped(let note):
                // After the swap, so launchd's KeepAlive restarts the menubar from the restored
                // bundle. The records were removed under the locks, before this: once they are
                // released, another copy may install and arm, and those records are not this
                // attempt's.
                stopFailedCopies()
                relaunch(layout.installedApp)
                return .rolledBack([why, note].compactMap { $0 }.joined(separator: "; "))
            case .deferred(let busy):
                guard !waitedOut(start) else { return .rollbackFailed("\(why); still waiting: \(busy)") }
                sleep(5)
            case .failed(let failure):
                return .rollbackFailed("\(why); \(failure)")
            }
        }
    }

    /// The `--rollback` entry point. `arguments` is everything after the flag: the installed path.
    @MainActor
    static func runWatcher(arguments: [String]) -> Int32 {
        guard let installed = arguments.first else { return 64 }  // EX_USAGE
        let layout = UpdateLayout(installedApp: URL(fileURLWithPath: installed))
        let outcome = watch(
            layout: layout, lockDirectory: StatusStore.supportDirectory,
            now: Date.init, sleep: { Thread.sleep(forTimeInterval: $0) },
            stopFailedCopies: {
                let installedPath = layout.installedApp.standardizedFileURL.path
                for copy in NSRunningApplication.runningApplications(
                    withBundleIdentifier: AppIdentity.mainBundleIdentifier
                ) where copy.bundleURL?.standardizedFileURL.path == installedPath
                    && copy.processIdentifier != getpid() {
                    copy.forceTerminate()
                }
            },
            relaunch: { app in
                // Only when launchd's KeepAlive has not brought the restored copy back by itself.
                Thread.sleep(forTimeInterval: 12)
                let running = NSRunningApplication.runningApplications(
                    withBundleIdentifier: AppIdentity.mainBundleIdentifier
                ).contains { $0.bundleURL?.standardizedFileURL.path == app.standardizedFileURL.path }
                if !running { _ = run("/usr/bin/open", [app.path]) }
            },
            findsInterpreter: { DaemonLocator.resolvePython() != nil }
        )
        let line = "\(ISO8601DateFormatter().string(from: Date())) downtimer: update health: \(outcome)\n"
        FileHandle.standardError.write(Data(line.utf8))
        return outcome.exitStatus
    }
}
