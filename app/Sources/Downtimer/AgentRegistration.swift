import AppKit
import ServiceManagement

/// Registration of the four launchd agents that now ship *inside* this bundle.
///
/// Why they moved out of `/Library/LaunchAgents`: a plist installed there declares no owning
/// application, so Background Task Management parents it to a developer-level container named
/// from the signing certificate and System Settings draws that name instead of this app's.
/// `AssociatedBundleIdentifiers` records the association and does not change the parent —
/// measured, and the reason this exists rather than another plist key. An `SMAppService`
/// registration produces an app-owned record, which is the only route that needs no
/// `com.apple.servicemanagement` profile.
///
/// The keys each plist has are unchanged by registration, which is what lets *Quit is
/// honored; only a bad exit is restarted* survive the move: the menubar agent keeps
/// `KeepAlive: {SuccessfulExit: false}`, so a quit is still honored and a crash is still
/// recovered. The alternative considered was registering the app itself as a login item, which
/// would have given quit for free and dropped crash recovery with it.
enum AgentRegistration {
    /// The plist file names, relative to `Contents/Library/LaunchAgents`. Ordered with the
    /// menubar agent first so a partial failure still leaves the icon that reports it.
    static let plistNames = [
        "com.github.arubdesu.downtimer.app.plist",
        "com.github.arubdesu.downtimer.apple.plist",
        "com.github.arubdesu.downtimer.git.plist",
        "com.github.arubdesu.downtimer.thirdparty.plist",
    ]

    /// The menubar agent's label, which is also the `XPC_SERVICE_NAME` launchd gives its copy.
    static let menubarLabel = "com.github.arubdesu.downtimer.app"

    /// The Git light's agent, registered only while the light is on. Off, it would wake every
    /// 90 minutes to log that the light is off and exit, so it is unregistered instead.
    static let gitPlistName = "com.github.arubdesu.downtimer.git.plist"

    /// The agents that should be registered: all four with the Git light on, three with it off.
    static func wantedPlists(gitEnabled: Bool) -> [String] {
        plistNames.filter { gitEnabled || $0 != gitPlistName }
    }

    /// The calls registration makes, injected so a test can assert them without reaching
    /// Background Task Management. `live` is `SMAppService.agent(plistName:)`.
    struct Registrar {
        var status: (String) -> SMAppService.Status
        var register: (String) throws -> Void
        var unregister: (String) throws -> Void

        static let live = Registrar(
            status: { SMAppService.agent(plistName: $0).status },
            register: { try SMAppService.agent(plistName: $0).register() },
            unregister: { try SMAppService.agent(plistName: $0).unregister() }
        )
    }

    /// Where a previous version installed the same agents. Kept as a list rather than derived,
    /// because it has to stay correct after the bundle stops shipping these paths at all.
    static let legacyPlistPaths = plistNames.map { "/Library/LaunchAgents/\($0)" }

    /// One agent's registration outcome. `status` is what the system reports *after* the
    /// attempt, which is not the same as whether the call returned true: a registration can
    /// succeed and still sit at `.requiresApproval` until somebody flips the switch.
    struct Outcome {
        let plistName: String
        let registered: Bool
        let status: SMAppService.Status
        let failure: String?
        /// Whether this launch called `unregister` and `register`, rather than reading the status
        /// of a registration the build gate left alone.
        var reregistered = false
        /// Whether it was unregistered because its light is off.
        var unregisteredOff = false
        /// Whether macOS refused the registration. The status can still read `.enabled` then, for
        /// the registration an earlier build made, whose schedule and arguments launchd keeps.
        var refused = false

        /// The label launchd knows it by, which is the file name without `.plist`.
        var label: String {
            (plistName as NSString).deletingPathExtension
        }
    }

    /// What a registration was made from: `CFBundleVersion`, which `build.sh` stamps with the
    /// UTC minute of the build, and the bundle's path.
    struct Build: Equatable {
        let version: String
        let path: String
    }

    /// Not operator-facing, and not read by the daemon, which ignores keys it does not know.
    static let lastRegisteredKey = "LastRegisteredBuild"

    /// The running bundle's build, or nil when it has no `CFBundleVersion` - an unbundled
    /// `swift run` - and so cannot be compared with anything.
    static func runningBuild(info: [String: Any]?, bundlePath: String) -> Build? {
        guard let version = info?["CFBundleVersion"] as? String, !version.isEmpty else {
            return nil
        }
        return Build(version: version, path: bundlePath)
    }

    static func lastRegistered(in defaults: PreferenceStore) -> Build? {
        guard let stored = defaults.object(forKey: lastRegisteredKey) as? [String: Any],
            let version = stored["Version"] as? String,
            let path = stored["Path"] as? String
        else { return nil }
        return Build(version: version, path: path)
    }

    static func recordRegistered(_ build: Build, in defaults: PreferenceStore) {
        defaults.set(["Version": build.version, "Path": build.path], forKey: lastRegisteredKey)
    }

    /// The agents this launch unregisters and registers again; empty means nothing is called.
    ///
    /// Every agent when the build or the bundle path differs from the last registration, since
    /// `SMAppService` wants re-registration after the plist or the executable changes and an
    /// upgrade changes both. Otherwise only an agent whose status is not `.enabled`, so one
    /// switched off in Login Items does not bounce the other three. An unknown build or a
    /// missing status is not a match. Never the agent this process is running as.
    static func plistsToReregister(
        statuses: [String: SMAppService.Status], last: Build?, running: Build?, runningAs: String?,
        wanted: [String] = plistNames
    ) -> [String] {
        let changed = running == nil || last != running
        return wanted.filter { plistName in
            guard shouldReregister(plistName: plistName, runningAs: runningAs) else { return false }
            return changed || statuses[plistName] != .enabled
        }
    }

    /// Registers the agents the build gate says are due, returning one outcome for every agent.
    ///
    /// The gate replaced registering on every launch, whose reason was that a fresh process
    /// could not tell whether it followed an upgrade: the stored build answers that. Registering
    /// unconditionally was not free, because every plist has `RunAtLoad`, so each registration
    /// starts its job - a copy opened by hand started launchd's menubar copy beside itself, and
    /// all three checks, on every launch.
    ///
    /// `unregister` before `register` on purpose: the framework's own guidance is that an app
    /// which has changed either the plist or the executable must re-register, and recommends
    /// unregistering first when the executable changed. A failure to unregister something that
    /// was never registered is expected and ignored.
    ///
    /// The build is recorded only when every agent ends `.enabled` and none was refused, so a
    /// refused or unapproved registration is attempted again next launch rather than remembered
    /// as done. The status alone does not say so: seen on 2026-12-29 after an update, both
    /// checks' registrations answered "Operation not permitted" and still read `.enabled`.
    ///
    /// The Git agent is one of them only while the Git light is on. Off, it is never registered,
    /// and unregistered when a launch finds it registered, so it no longer wakes to do nothing.
    static func registerAll(
        gitEnabled: Bool,
        runningAs: String? = ProcessInfo.processInfo.environment["XPC_SERVICE_NAME"],
        defaults: PreferenceStore = UserDefaults.standard,
        running: Build? = runningBuild(
            info: Bundle.main.infoDictionary, bundlePath: Bundle.main.bundlePath
        ),
        registrar: Registrar = .live
    ) -> (outcomes: [Outcome], summary: String) {
        let wanted = wantedPlists(gitEnabled: gitEnabled)
        // One status read per agent, keyed by plist name for the gate.
        let statuses = Dictionary(
            uniqueKeysWithValues: plistNames.map { ($0, registrar.status($0)) }
        )
        let last = lastRegistered(in: defaults)
        let due = plistsToReregister(
            statuses: statuses, last: last, running: running, runningAs: runningAs, wanted: wanted
        )
        let outcomes = plistNames.map { plistName -> Outcome in
            guard wanted.contains(plistName) else {
                return unregisterOff(plistName, runningAs: runningAs, registrar: registrar)
            }
            guard due.contains(plistName) else {
                let status = statuses[plistName] ?? .notFound
                return Outcome(
                    plistName: plistName, registered: status == .enabled, status: status,
                    failure: nil
                )
            }
            return reregister(plistName, registrar: registrar)
        }
        // Only the agents that should be registered decide whether the build is recorded: one
        // left unregistered because its light is off is the intended end state.
        let settled = outcomes.filter { wanted.contains($0.plistName) }
        if let running, running != last,
            settled.allSatisfy({ $0.status == .enabled && !$0.refused }) {
            recordRegistered(running, in: defaults)
        }
        return (outcomes, gateSummary(last: last, running: running, due: due))
    }

    /// `unregister`, then `register`, then the status the system reports.
    static func reregister(_ plistName: String, registrar: Registrar) -> Outcome {
        try? registrar.unregister(plistName)
        do {
            try registrar.register(plistName)
            return Outcome(
                plistName: plistName, registered: true, status: registrar.status(plistName),
                failure: nil, reregistered: true
            )
        } catch {
            // Already-registered is reported as an error by the framework and is not one:
            // the end state is what matters, so the status is read either way.
            let status = registrar.status(plistName)
            return Outcome(
                plistName: plistName, registered: status == .enabled, status: status,
                failure: error.localizedDescription, reregistered: true,
                refused: (error as NSError).code != kSMErrorAlreadyRegistered
            )
        }
    }

    /// Unregisters an agent whose light is off, when it is registered; never the one this
    /// process is running as.
    static func unregisterOff(
        _ plistName: String, runningAs: String?, registrar: Registrar
    ) -> Outcome {
        let before = registrar.status(plistName)
        let registered = before == .enabled || before == .requiresApproval
        guard registered, shouldReregister(plistName: plistName, runningAs: runningAs) else {
            return Outcome(plistName: plistName, registered: false, status: before, failure: nil)
        }
        var failure: String?
        do {
            try registrar.unregister(plistName)
        } catch {
            failure = error.localizedDescription
        }
        let after = registrar.status(plistName)
        return Outcome(
            plistName: plistName, registered: after == .enabled, status: after, failure: failure,
            unregisteredOff: true
        )
    }

    /// Registers or unregisters the Git agent after the switch moved, and returns what the
    /// system made of it; nil when `applied` already matches `enabled` and nothing is called.
    ///
    /// `applied` is what the last registration was made for: launch's `registerAll`, then each
    /// call here. Compared rather than acting on every read of the setting, because a
    /// registration starts the job (`RunAtLoad`) and the app reads the setting on every poll.
    static func syncGitAgent(
        enabled: Bool, applied: Bool, registrar: Registrar = .live
    ) -> Outcome? {
        guard enabled != applied else { return nil }
        guard enabled else {
            return unregisterOff(gitPlistName, runningAs: nil, registrar: registrar)
        }
        return reregister(gitPlistName, registrar: registrar)
    }

    /// The launch log's one line about what the gate decided and why.
    static func gateSummary(last: Build?, running: Build?, due: [String]) -> String {
        let labels = due.map { ($0 as NSString).deletingPathExtension }.joined(separator: ", ")
        guard let running else {
            return "no CFBundleVersion in this bundle, so the last registration cannot be "
                + "compared; re-registering \(labels)"
        }
        let here = "build \(running.version) at \(running.path)"
        guard !due.isEmpty else {
            return "\(here) is the one last registered and every agent is enabled; nothing called"
        }
        guard let last else { return "no registration recorded; registering \(labels)" }
        guard last == running else {
            return "last registered build \(last.version) at \(last.path), now \(here); "
                + "re-registering \(labels)"
        }
        return "\(here) unchanged; re-registering what is not enabled: \(labels)"
    }

    /// Whether this launch may unregister and re-register one agent: never the one it is.
    ///
    /// Unregistering its own label removes the job the process is running as: measured on
    /// 2026-10-22, launchd logged "service inactive … removing service" for the menubar agent
    /// the moment the copy it had just started called `unregister`, and the agent was gone until
    /// the next manual launch. launchd launching the process is proof the registration exists.
    ///
    /// `XPC_SERVICE_NAME` is the label launchd gives a job's process. A copy opened by hand
    /// has something else: `0` from a shell, and `application.<bundle id>.<n>.<n>` from
    /// Finder or `open`, measured 2026-10-27. Neither matches a label, so both re-register
    /// whatever the gate says is due.
    static func shouldReregister(plistName: String, runningAs: String?) -> Bool {
        (plistName as NSString).deletingPathExtension != runningAs
    }

    /// Current status per agent that should be registered, with no registration attempt. What
    /// the menu reads: the Git agent while its light is off is unregistered on purpose.
    static func currentStatuses(
        gitEnabled: Bool
    ) -> [(label: String, status: SMAppService.Status)] {
        wantedPlists(gitEnabled: gitEnabled).map { plistName in
            (
                (plistName as NSString).deletingPathExtension,
                SMAppService.agent(plistName: plistName).status
            )
        }
    }

    /// Agents a user has switched off, or that macOS is waiting to be approved.
    ///
    /// This is the half of the move that is a reliability gain rather than a cosmetic one. An
    /// agent disabled in Login Items is, under the old arrangement, invisible to this app: the
    /// checks simply stop and the squares go stale with no way to say why. `SMAppService`
    /// reports it, so a stopped agent can be named instead of inferred from staleness.
    static func notRunning(gitEnabled: Bool) -> [(label: String, status: SMAppService.Status)] {
        currentStatuses(gitEnabled: gitEnabled).filter { $0.status != .enabled }
    }

    /// Legacy plists a previous install left in `/Library/LaunchAgents`, by looking at the disk.
    ///
    /// The disk, not `SMAppService.statusForLegacyPlist(at:)`: measured on 2026-10-22 it
    /// answers `.notRegistered` for all four paths after their files were deleted, and for a
    /// path that never existed, so it cannot tell a leftover from nothing - and testing it
    /// against `.notFound` reported four stranded agents on every Mac. A plist on disk blocks
    /// registration under its label: Background Task Management matches the registration to the
    /// old *legacy agent* record, checks the code signature of the executable it names, and
    /// refuses with "Operation not permitted" when it cannot (measured 2026-10-21, with that app
    /// deleted). The old comment here said the copies would run side by side; nothing ran.
    static func legacyPlistsOnDisk(
        fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
    ) -> [String] {
        legacyPlistPaths.filter(fileExists)
    }

    /// The launch log's line about legacy plists still on disk, or nil when there are none.
    static func legacyWarning(_ onDisk: [String]) -> String? {
        guard !onDisk.isEmpty else { return nil }
        // A log line, so English on purpose: it is read beside the daemon's, which are.
        let plists = onDisk.count == 1
            ? "1 agent plist from a previous install is" : "\(onDisk.count) agent plists from a previous install are"
        return "Downtimer: \(plists) still in "
            + "/Library/LaunchAgents, and macOS refuses to register a bundled agent under a "
            + "label one of them uses. Remove them with:\n"
            + legacyCleanupCommand(for: onDisk) + "\n"
    }

    /// The `sudo` line that clears the stranded plists, for the operator to run or not.
    ///
    /// `bootout` before removal: deleting the file leaves the job loaded until the session ends,
    /// so removing first and unloading never is how an upgrade appears to have worked while the
    /// old agents keep firing.
    static func legacyCleanupCommand(for paths: [String]) -> String {
        let labels = paths.map { (($0 as NSString).lastPathComponent as NSString)
            .deletingPathExtension }
        let boots = labels.map { "launchctl bootout \"gui/$UID/\($0)\" 2>/dev/null" }
        let removal = "sudo rm " + paths.map { "\"\($0)\"" }.joined(separator: " ")
        return (boots + [removal]).joined(separator: "\n")
    }

    /// A one-line description of an outcome, for the log the app writes on launch.
    ///
    /// The framework's own error says only "Operation not permitted", which names no cause, so
    /// a failure says which of the two measured ones it could be: a legacy plist with this
    /// label still on disk, or the record macOS keeps after one is deleted, which no API here
    /// can see and which logging out and back in cleared on 2026-10-21.
    static func describe(_ outcome: Outcome, legacyOnDisk: Bool = false) -> String {
        let state = statusText(outcome.status) + (outcome.reregistered ? ", re-registered" : "")
            + (outcome.unregisteredOff ? ", unregistered because its light is off" : "")
        var reason = outcome.failure.map { " (\($0))" } ?? ""
        if outcome.status != .enabled, legacyOnDisk {
            reason += ": blocked by the old plist with this label in /Library/LaunchAgents"
        } else if outcome.status == .notRegistered, outcome.failure != nil {
            reason += ": if a previous install used this label, macOS may still have its record; "
                + "logging out and back in clears that"
        }
        return "\(outcome.label): \(state)\(reason)"
    }

    static func statusText(_ status: SMAppService.Status) -> String {
        switch status {
        case .enabled: return "enabled"
        case .requiresApproval: return "requires approval in Login Items"
        case .notRegistered: return "not registered"
        case .notFound: return "plist not found in the bundle"
        @unknown default: return "unknown status \(status.rawValue)"
        }
    }

    // MARK: - Handing the icon to launchd's copy

    /// How long a copy opened by hand waits for launchd's copy to appear, and how often it looks.
    /// Ten seconds is launchd's `ThrottleInterval` floor, the longest a respawn may be delayed. One
    /// look costs about 0.3 ms (an `NSRunningApplication` query and one `sysctl` per copy,
    /// measured 2026-10-27), so the same interval serves while a hand-off is deferred.
    static let handOffWait: TimeInterval = 10
    static let handOffPollInterval: TimeInterval = 0.5
    /// How often a copy that waited out keeps looking. launchd's copy can start well after ten
    /// seconds: after the 2026-11-17 restart, loginwindow reopened a copy at 11:25:10 and launchd
    /// started its own at 11:25:39, so a copy that stopped looking at ten seconds kept a second
    /// icon for the rest of the session.
    static let handOffWatchInterval: TimeInterval = 5

    /// One running process with this bundle identifier, as the hand-off sees it.
    struct RunningCopy: Equatable {
        let pid: pid_t
        /// Its `XPC_SERVICE_NAME`, read from its environment; nil when that could not be read.
        let serviceName: String?
        let policy: NSApplication.ActivationPolicy
    }

    /// What the operator could lose if this copy quit now. Nothing is lost when all are false.
    struct InUse: Equatable {
        var menu = false
        var window = false
        var checks = false
        /// An update's health check for this copy's build is in flight, and quitting would cut
        /// its probes short, so the watcher would roll back a build that works.
        var updateCheck = false

        var reason: String? {
            if updateCheck { return "an update's health check for this build is in flight" }
            if window { return "a window is open" }
            if menu { return "its menu is open" }
            if checks { return "a check it started is still running" }
            return nil
        }
    }

    enum HandOff: Equatable {
        /// launchd's copy has the icon; this one exits 0.
        case quit(String)
        /// This copy keeps the icon for the rest of its life, for the reason given.
        case stay(String)
        /// Not decided yet; look again after `handOffPollInterval`.
        case wait(String)
        /// launchd's copy was not seen in time, so this copy keeps the icon for now, and looks
        /// again every `handOffWatchInterval` in case it starts later.
        case watch(String)
    }

    /// Whether this copy hands the icon to launchd's, with the reason for the log.
    ///
    /// Only a copy opened by hand ever quits, and only for the one launchd supervises: that is
    /// the copy `KeepAlive` restarts after a crash, so it is the one worth keeping. Every way
    /// of not knowing - the menubar agent not enabled, launchd's copy not seen in time - keeps
    /// this copy (the second still watching for launchd's, which may start late), so the worst outcome is the two icons this replaced, never none. Busy defers
    /// rather than cancels: a window opened during the wait keeps the copy until it closes.
    static func handOff(
        runningAs: String?, menubarStatus: SMAppService.Status, copies: [RunningCopy],
        ownPid: pid_t, inUse: InUse, waitedOut: Bool
    ) -> HandOff {
        guard runningAs != menubarLabel else {
            return .stay("this is launchd's copy, which KeepAlive restarts after a crash")
        }
        guard menubarStatus == .enabled else {
            return .stay("the menubar agent is \(statusText(menubarStatus)), so launchd will "
                + "not run a copy of its own")
        }
        guard let launchd = copies.first(where: { isLaunchdMenubarCopy($0, ownPid: ownPid) }) else {
            guard waitedOut else { return .wait("waiting for launchd's copy to start") }
            return .watch("launchd's copy did not appear within \(Int(handOffWait))s, so this "
                + "copy keeps the icon and hands it over if launchd's starts later; saw "
                + describeCopies(copies, ownPid: ownPid))
        }
        if let busy = inUse.reason {
            return .wait("launchd's copy is pid \(launchd.pid); staying while \(busy)")
        }
        return .quit("launchd's copy is pid \(launchd.pid) and has the icon")
    }

    /// launchd's menubar copy, told apart from everything else that shares the bundle identifier.
    ///
    /// The label alone is not enough: a `--run-checks` process the menubar copy starts inherits
    /// its environment, label included, and can outlive a Quit. Scheduled checks run as
    /// `Downtimer Checks.app`, whose identifier keeps them out of `runningCopies` altogether, and
    /// a check started from this executable no longer registers with Launch Services; the
    /// `.prohibited` test below stays for a copy that does, from an older build. The policy alone is not enough either: a
    /// copy opened by hand is `.accessory` exactly like launchd's (measured 2026-10-27), and the
    /// three check agents have their own labels. `.regular` is a menubar copy with a window
    /// open, which `MainMenu` switches it to.
    static func isLaunchdMenubarCopy(_ copy: RunningCopy, ownPid: pid_t) -> Bool {
        guard copy.pid != ownPid, copy.serviceName == menubarLabel else { return false }
        return copy.policy == .accessory || copy.policy == .regular
    }

    /// The other copies, for the log line that says why none of them counted.
    static func describeCopies(_ copies: [RunningCopy], ownPid: pid_t) -> String {
        let others = copies.filter { $0.pid != ownPid }
        guard !others.isEmpty else { return "no other copy" }
        return others.map { copy in
            let policy: String
            switch copy.policy {
            case .regular: policy = "regular"
            case .accessory: policy = "accessory"
            case .prohibited: policy = "prohibited"
            @unknown default: policy = "policy \(copy.policy.rawValue)"
            }
            return "pid \(copy.pid) (\(copy.serviceName ?? "service name unreadable"), \(policy))"
        }.joined(separator: ", ")
    }

    /// Every running process with this bundle identifier, with its service name and policy.
    static func runningCopies(bundleIdentifier: String) -> [RunningCopy] {
        let applications = NSRunningApplication.runningApplications(
            withBundleIdentifier: bundleIdentifier
        )
        return applications.map { application in
            let pid = application.processIdentifier
            let serviceName = serviceName(ofProcess: pid)
            let policy = application.activationPolicy
            return RunningCopy(pid: pid, serviceName: serviceName, policy: policy)
        }
    }

    /// Another process's `XPC_SERVICE_NAME`, from the kernel's copy of its arguments and
    /// environment (`KERN_PROCARGS2`, what `ps -E` reads).
    ///
    /// Readable without privileges for this app's own processes: measured 2026-10-27 against a
    /// copy opened from Finder, and against 400 of the user's processes. Not for a platform
    /// binary, whose environment the kernel withholds - `/bin/sleep` came back as arguments only
    /// - which is why an absent value is nil rather than a guess.
    static func serviceName(ofProcess pid: pid_t) -> String? {
        var argumentMax: Int32 = 0
        var size = MemoryLayout<Int32>.size
        var limitName: [Int32] = [CTL_KERN, KERN_ARGMAX]
        guard sysctl(&limitName, 2, &argumentMax, &size, nil, 0) == 0, argumentMax > 0 else {
            return nil
        }
        var buffer = [UInt8](repeating: 0, count: Int(argumentMax))
        var length = buffer.count
        var processName: [Int32] = [CTL_KERN, KERN_PROCARGS2, pid]
        guard sysctl(&processName, 3, &buffer, &length, nil, 0) == 0 else { return nil }
        return serviceName(inProcessArguments: Array(buffer.prefix(length)))
    }

    /// `XPC_SERVICE_NAME` out of a `KERN_PROCARGS2` buffer.
    ///
    /// The layout, as measured: a 32-bit `argc`, the executable path, NUL padding, `argc`
    /// arguments, then the environment up to the first empty string. Arguments are skipped by
    /// count, so an argument that happens to read `XPC_SERVICE_NAME=…` is never taken for it.
    static func serviceName(inProcessArguments bytes: [UInt8]) -> String? {
        guard bytes.count > 4 else { return nil }
        let argc = Int(bytes.withUnsafeBytes { $0.loadUnaligned(as: Int32.self) })
        var index = 4
        while index < bytes.count, bytes[index] != 0 { index += 1 }  // the executable path
        while index < bytes.count, bytes[index] == 0 { index += 1 }  // its padding
        // Empty fields are kept: an empty string is where the environment ends.
        let fields = bytes[index...].split(separator: 0, omittingEmptySubsequences: false)
        guard argc >= 0, fields.count > argc else { return nil }
        let environment = fields.dropFirst(argc).prefix { !$0.isEmpty }
        let key = Array("XPC_SERVICE_NAME=".utf8)
        guard let entry = environment.first(where: { $0.starts(with: key) }) else { return nil }
        return String(decoding: entry.dropFirst(key.count), as: UTF8.self)
    }
}
