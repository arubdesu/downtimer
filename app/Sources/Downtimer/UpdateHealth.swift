import AppKit

/// What the old copy records just before it relaunches into the new one.
struct PendingHealth: Codable, Equatable {
    let fromBuild: String
    let toBuild: String
    let armedUTC: String
    let installedApp: String
}

/// What the new copy reports about itself: written once when its menubar is up, and again when
/// the two probes finish. Nil probe results are probes still running, never a pass.
struct HealthReport: Codable, Equatable {
    let build: String
    let menubarUTC: String
    var daemonImports: Bool?
    var checksDryRun: Bool?
    var failures: [String]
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
    static let menubarDeadline: TimeInterval = 30
    /// The probes run after the menubar is up; an interpreter's first start can take a while.
    static let probeDeadline: TimeInterval = 60
    static let rollbackFlag = "--rollback"
    static let rollbackLabel = "com.github.arubdesu.downtimer.rollback"
    /// How long the watcher waits for a running light before giving up on the rollback.
    static let lockWait: TimeInterval = 15 * 60

    enum Judgement: Equatable {
        case waiting
        case healthy
        case unhealthy(String)
    }

    static func judge(pending: PendingHealth, report: HealthReport?, now: Date) -> Judgement {
        let formatter = ISO8601DateFormatter()
        guard let armed = formatter.date(from: pending.armedUTC) else {
            return .unhealthy("the pending record's time does not parse")
        }
        guard let report, report.build == pending.toBuild else {
            if now.timeIntervalSince(armed) > menubarDeadline {
                return .unhealthy("build \(pending.toBuild)'s menubar did not come up within 30s")
            }
            return .waiting
        }
        if let up = formatter.date(from: report.menubarUTC), up.timeIntervalSince(armed) > menubarDeadline {
            return .unhealthy("build \(pending.toBuild)'s menubar came up after 30s")
        }
        if report.daemonImports == false || report.checksDryRun == false {
            return .unhealthy(report.failures.joined(separator: "; "))
        }
        if report.daemonImports == true && report.checksDryRun == true { return .healthy }
        if now.timeIntervalSince(armed) > probeDeadline {
            return .unhealthy("build \(pending.toBuild)'s probes did not finish within 60s")
        }
        return .waiting
    }

    // MARK: - The old copy, before it relaunches

    /// Writes the pending record and the rollback agent, and hands the agent to launchd.
    /// Nil when armed, else the reason, in which case the caller swaps back.
    static func arm(
        layout: UpdateLayout, fromBuild: String, toBuild: String, now: Date,
        launch: (_ plist: URL) -> String?
    ) -> String? {
        let pending = PendingHealth(
            fromBuild: fromBuild, toBuild: toBuild,
            armedUTC: ISO8601DateFormatter().string(from: now),
            installedApp: layout.installedApp.path
        )
        let agent: [String: Any] = [
            "Label": rollbackLabel,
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
        do {
            try? FileManager.default.removeItem(at: layout.healthReport)
            try JSONEncoder().encode(pending).write(to: layout.pendingHealth, options: .atomic)
            let plist = try PropertyListSerialization.data(fromPropertyList: agent, format: .xml, options: 0)
            try plist.write(to: layout.rollbackAgent, options: .atomic)
        } catch {
            return "arming the health check: \(error.localizedDescription)"
        }
        return launch(layout.rollbackAgent)
    }

    /// `launchctl bootstrap` into this user's GUI domain, from a plist outside `~/Library/LaunchAgents`
    /// so it lasts one login at most and is never a Login Items entry. A leftover job of the same
    /// label from an earlier update is booted out first.
    static func bootstrapAgent(_ plist: URL) -> String? {
        let domain = "gui/\(getuid())"
        _ = run("/bin/launchctl", ["bootout", "\(domain)/\(rollbackLabel)"])
        let status = run("/bin/launchctl", ["bootstrap", domain, plist.path])
        return status == 0 ? nil : "launchctl bootstrap exited \(status)"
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

    /// The two probes, run against `app`. `runner` answers an executable and its arguments with an
    /// exit status, so a test can fail either probe without an interpreter.
    static func probe(
        app: URL, python: String?, runner: (_ executable: String, _ arguments: [String]) -> Int32
    ) -> (daemonImports: Bool, checksDryRun: Bool, failures: [String]) {
        var failures: [String] = []
        let daemon = app.appendingPathComponent("Contents/Resources/daemon").path
        var imports = false
        if let python {
            let status = runner(python, ["-I", "-B", "-c", importScript, daemon])
            imports = status == 0
            if !imports { failures.append("the daemon did not import (exit \(status))") }
        } else {
            failures.append("no interpreter to import the daemon with")
        }
        // `--help` runs the whole path a scheduled check takes - the helper finds the daemon and the
        // interpreter, and the daemon's top-level imports load - and stops before reading anything.
        let checks = app.appendingPathComponent(AppIdentity.checksBundleProgram).path
        let status = runner(checks, [DowntimerApp.runChecksFlag, "--help"])
        if status != 0 { failures.append("Downtimer Checks' dry run exited \(status)") }
        return (imports, status == 0, failures)
    }

    /// Runs a program to completion with a time limit, output discarded; -1 when it would not start
    /// and -2 when it ran past the limit and was stopped.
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
            process.terminate()
            return -2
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
        stopFailedCopies: () -> Void, relaunch: (URL) -> Void, lockWait: TimeInterval = lockWait
    ) -> WatchOutcome {
        guard let pending = pending(in: layout) else { return .noPending }
        var why = ""
        while true {
            switch judge(pending: pending, report: report(in: layout), now: now()) {
            case .waiting:
                sleep(1)
                continue
            case .healthy:
                try? FileManager.default.removeItem(at: layout.pendingHealth)
                try? FileManager.default.removeItem(at: layout.rollbackAgent)
                return .healthy
            case .unhealthy(let reason):
                why = reason
            }
            break
        }
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let giveUp = now().addingTimeInterval(lockWait)
        while true {
            switch installer.rollBack() {
            case .swapped(let note):
                // After the swap, so launchd's KeepAlive restarts the menubar from the restored bundle.
                stopFailedCopies()
                relaunch(layout.installedApp)
                for leftover in [layout.pendingHealth, layout.healthReport, layout.rollbackAgent] {
                    try? FileManager.default.removeItem(at: leftover)
                }
                return .rolledBack([why, note].compactMap { $0 }.joined(separator: "; "))
            case .deferred(let busy):
                guard now() < giveUp else { return .rollbackFailed("\(why); still waiting: \(busy)") }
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
            }
        )
        let line = "\(ISO8601DateFormatter().string(from: Date())) downtimer: update health: \(outcome)\n"
        FileHandle.standardError.write(Data(line.utf8))
        return outcome.exitStatus
    }
}
