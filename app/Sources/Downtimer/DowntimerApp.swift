import AppKit

/// A `@main` type rather than top-level code in main.swift: top-level code is nonisolated, and
/// constructing the MainActor-bound AppDelegate from there is a concurrency error.
@main
struct DowntimerApp {
    /// LaunchAgents invoke this binary with `--run-checks` instead of calling the interpreter
    /// directly, so that TCC attributes the daemon's file access to *this signed bundle* rather
    /// than to `managed_python3`.
    ///
    /// It matters because the git check reads `~/Documents`, which is TCC-gated. Attributing
    /// that to the shared MacAdmins interpreter would grant Documents access to everything
    /// anyone runs under it; attributing it here scopes the grant to one Developer ID-signed
    /// app. A child process inherits its parent's responsible process, so the Python daemon
    /// spawned below is covered by this bundle's grant either way it is started — scheduled, or
    /// from the menubar's "Run all checks".
    static let runChecksFlag = "--run-checks"

    /// `EXIT_ALREADY_RUNNING` in downtimer.py: every light the run was asked for was already
    /// running in another process, so it measured and published nothing. Not a failure. A
    /// re-scan reads it to follow the run already going; see `AppDelegate.watchRun(of:)`.
    static let alreadyRunningStatus: Int32 = 75

    /// What launchd is told about a check run. A run that found its light already going exits
    /// 0 here, because launchd logs every other status as an abnormal exit and `launchctl list`
    /// shows it beside the agent, where deployment.md tells the operator to look for trouble.
    static func launchdStatus(forDaemonStatus status: Int32) -> Int32 {
        return status == alreadyRunningStatus ? 0 : status
    }

    /// Where a failure that happens *before* the daemon starts is recorded.
    ///
    /// Separate from the daemon's own `<light>.log` because nothing has parsed `--only` yet, so
    /// there is no label to write under. A launchd agent's stderr goes nowhere unless the plist
    /// names a file, and naming one there would bake an absolute home directory into a plist
    /// that ships to other machines — so the binary writes its own, next to the logs the daemon
    /// writes. Without this the worst failures are the silent ones: the agent fires, cannot find
    /// its payload or its interpreter, exits non-zero, and leaves nothing behind to read.
    private static let bootstrapLogPath = NSString(
        string: "~/Library/Logs/Downtimer/bootstrap.log"
    ).expandingTildeInPath

    /// stderr for a foreground run, and the log file for a scheduled one.
    private static func reportFailure(_ message: String) {
        let line = "\(ISO8601DateFormatter().string(from: Date())) downtimer: \(message)\n"
        FileHandle.standardError.write(Data(line.utf8))
        let directory = (bootstrapLogPath as NSString).deletingLastPathComponent
        _ = try? FileManager.default.createDirectory(
            atPath: directory, withIntermediateDirectories: true
        )
        guard let data = line.data(using: .utf8) else { return }
        if let handle = FileHandle(forWritingAtPath: bootstrapLogPath) {
            // A failing log must never be what stops the caller learning the exit code.
            defer { try? handle.close() }
            _ = try? handle.seekToEnd()
            try? handle.write(contentsOf: data)
        } else {
            try? data.write(to: URL(fileURLWithPath: bootstrapLogPath))
        }
    }

    static func main() {
        var arguments = Array(CommandLine.arguments.dropFirst())
        let bundleIdentifier = Bundle.main.bundleIdentifier
        // The previous version's executable, started by the one-shot agent an update arms, to
        // watch the new build's health and roll back to itself if it fails. No menubar, no checks.
        if arguments.first == UpdateHealth.rollbackFlag {
            exit(UpdateHealth.runWatcher(arguments: Array(arguments.dropFirst())))
        }
        if let flagIndex = arguments.firstIndex(of: runChecksFlag) {
            arguments.remove(at: flagIndex)
            if registersForAttribution(bundleIdentifier: bundleIdentifier) {
                registerAsBackgroundApplication()
            }
            let daemonStatus = runDaemon(passthrough: arguments)
            exit(launchdStatus(forDaemonStatus: daemonStatus))
        }
        // The helper is the same executable, so without this a double-click on it would start a
        // second menubar under the helper's identifier.
        guard !AppIdentity.isChecksHelper(bundleIdentifier: bundleIdentifier) else {
            reportFailure("Downtimer Checks only runs checks; open Downtimer.app instead")
            exit(64)  // EX_USAGE
        }
        runMenubar()
    }

    /// Runs the Python daemon to completion and returns its exit code, with no UI at all.
    private static func runDaemon(passthrough: [String]) -> Int32 {
        guard let daemonPath = DaemonLocator.resolve() else {
            reportFailure("daemon script not found")
            return 66  // EX_NOINPUT: the payload we were meant to run is missing
        }
        guard let pythonPath = DaemonLocator.resolvePython() else {
            reportFailure("interpreter \(DaemonLocator.pythonPath()) not found")
            return 69  // EX_UNAVAILABLE: a required dependency is absent
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: pythonPath)
        process.arguments = [daemonPath] + passthrough
        // The daemon lives inside this bundle's sealed Resources. A single __pycache__ write
        // there invalidates the signature, so bytecode writing is disabled for the child.
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = environment
        // The daemon leads a process group of its own, so a stop sent to this helper is passed
        // on (see `StopForwarding`); once it exits, SIGTERM goes to what is left of its group.
        // Installed before the daemon starts, so a stop while it starts is held, not lost.
        let forwarded = ForwardedStop()
        let sources = StopForwarding.install(
            StopForwarding.signals, queue: DispatchQueue.global(qos: .userInitiated)
        ) { number in
            if let daemonPID = forwarded.record(number) { kill(daemonPID, number) }
        }
        do {
            try process.run()
        } catch {
            sources.forEach { $0.cancel() }
            reportFailure("could not start daemon: \(error)")
            return 70  // EX_SOFTWARE
        }
        let daemonPID = process.processIdentifier
        if let pending = forwarded.started(daemonPID) { kill(daemonPID, pending) }
        process.waitUntilExit()
        sources.forEach { $0.cancel() }
        if forwarded.received != 0 {
            // A group id is not reused while it has a member, so this reaches only what the
            // daemon started in its own group; ESRCH when nothing is left.
            kill(-daemonPID, SIGTERM)
        }
        if let raised = StopForwarding.signalToRaise(
            reason: process.terminationReason, status: process.terminationStatus
        ) {
            // Ended the way the daemon was. The status below answers only if the signal does
            // not end this process.
            signal(raised, SIG_DFL)
            kill(getpid(), raised)
            return 128 + raised
        }
        return process.terminationStatus
    }

    /// Whether a check process lists itself with Launch Services: only as the helper.
    ///
    /// Registered under the main bundle's identifier, a check run is indistinguishable to
    /// Launch Services from the menubar app, and opening Downtimer.app while one runs fails
    /// with error -600 (see `AppIdentity`). A check started from the main executable - an
    /// agent still registered from an older build, or a run by hand - therefore skips the
    /// registration and costs only Secretive's attribution, which names `launchd` again.
    static func registersForAttribution(bundleIdentifier: String?) -> Bool {
        AppIdentity.isChecksHelper(bundleIdentifier: bundleIdentifier)
    }

    /// Lists this process with Launch Services as a background-only application, so a tool that
    /// walks up from a child to the nearest running application names Downtimer.
    ///
    /// Secretive does exactly that for the ssh signing request a git ask makes: it climbs parent
    /// processes until `NSRunningApplication(processIdentifier:)` answers. A check run never
    /// initialized AppKit, so the climb passed this process and named `launchd`. Run as the helper,
    /// it is named "Downtimer Checks", the helper's `CFBundleName`. `.prohibited`
    /// registers the process without a Dock icon, a menu bar, a delegate or a run loop, so check
    /// mode still shows nothing; measured in a scratch binary, a process doing only this is found
    /// with activation policy 2 and a plain one is not.
    @MainActor
    private static func registerAsBackgroundApplication() {
        NSApplication.shared.setActivationPolicy(.prohibited)
    }

    @MainActor
    private static func runMenubar() {
        let application = NSApplication.shared
        let delegate = AppDelegate()
        application.delegate = delegate
        // Menubar-only agent: no dock icon and no main window, so .accessory not .regular.
        application.setActivationPolicy(.accessory)
        // Keep a strong reference for the process lifetime; NSApplication.delegate is weak.
        withExtendedLifetime(delegate) {
            application.run()
        }
    }
}
