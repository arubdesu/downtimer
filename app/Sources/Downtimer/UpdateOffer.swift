import AppKit
import Combine

/// The experimental updater's three settings, read from the preference domain like every other.
///
/// Off unless configured: with no `UpdateFeedURL` in any preference layer and no feed sealed into
/// the bundle as `DowntimerUpdateFeedURL`, nothing is fetched. A preference always takes
/// precedence over the sealed feed, a profile's or the user's alike. `UpdatesDisabled` true turns
/// staging and the offer off whichever layer sets it, and a configuration profile that forces it is
/// the administrator's answer, which nothing here overrides; equally, nothing here forces an update
/// on anyone, since a restart happens on a click unless `UpdateAutoRestart` says otherwise.
struct UpdatePreferences: Equatable {
    static let feedURLKey = "UpdateFeedURL"
    static let autoRestartKey = "UpdateAutoRestart"
    static let disabledKey = "UpdatesDisabled"
    /// The feed `build.sh` seals from `UPDATE_FEED_URL`, read only when no layer sets the key.
    static let sealedFeedURLInfoKey = "DowntimerUpdateFeedURL"
    /// Off: a restart chosen by nobody is the interruption this updater exists not to make.
    static let defaultAutoRestart = false

    let feedURL: URL?
    let autoRestart: Bool
    let disabled: Bool
    /// A profile forces `UpdatesDisabled`, so the value is not this user's to change.
    let disabledIsManaged: Bool

    /// `sealedFeedURL` is the bundle's `DowntimerUpdateFeedURL`. A blank preference counts as
    /// unset, so it falls back to the sealed feed; `UpdatesDisabled` is the off switch, not an
    /// empty URL.
    static func read(_ defaults: PreferenceStore, sealedFeedURL: String? = nil) -> UpdatePreferences {
        let preferred = (defaults.object(forKey: feedURLKey) as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let sealed = sealedFeedURL?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let feedText = preferred.isEmpty ? sealed : preferred
        return UpdatePreferences(
            feedURL: feedText.isEmpty ? nil : URL(string: feedText),
            autoRestart: (defaults.object(forKey: autoRestartKey) as? Bool) ?? defaultAutoRestart,
            disabled: (defaults.object(forKey: disabledKey) as? Bool) ?? false,
            disabledIsManaged: defaults.objectIsForced(forKey: disabledKey)
        )
    }

    /// Nil when the updater may act, else why it does nothing.
    var refusal: String? {
        if disabled {
            return disabledIsManaged ? "turned off by a configuration profile" : "turned off"
        }
        if feedURL == nil { return "no \(Self.feedURLKey) is set" }
        return nil
    }
}

/// What a look asked for by a person found: *Check for Updates…* in the application menu, or in
/// the Resolutions window's title bar while Option is held. Its window shows it.
enum UpdateLookAnswer: Equatable {
    /// A newer build this Mac can take. `staged` is true when it is downloaded and checked
    /// already, by an earlier look, so the window offers the restart and not *Install*.
    case newer(UpdateFeedItem, staged: Bool)
    /// The build *Install* staged, downloaded and checked, waiting for the restart.
    case staged(StagedRecord)
    /// Nothing newer: the running build is the newest this Mac can take. The updater's reason,
    /// such as "no newer build" or "build 20270101.0900 needs macOS 27.0".
    case newest(String)
    /// The updater does nothing here, and why: `UpdatePreferences.refusal`, as "turned off" or
    /// "no UpdateFeedURL is set", or `ownershipRefusal`'s reason for a copy it cannot swap.
    case off(String)
    /// The look did not finish, or the feed or the build was refused, and why.
    case failed(String)
}

/// What asking for the restart did.
enum UpdateRestartAnswer: Equatable {
    /// The new build is installed and starting, so this copy is about to quit.
    case restarting
    /// A check is running, or another update step is; nothing changed, and asking again can work.
    case waits
    /// Nothing will change by asking again, and why.
    case failed(String)
}

/// The state a title-bar slot reads, and the restart behind it.
///
/// `isStaged` is true only while a verified build newer than this one waits in `staged/` and the
/// preferences allow an offer; a slot bound to it shows nothing otherwise. Never modal, never a
/// badge on the squares, and quitting or ignoring the app while a build is staged loses nothing.
@MainActor
final class UpdateOffer: ObservableObject {
    @Published private(set) var isStaged = false
    @Published private(set) var stagedVersion: String?
    /// The staged build's number, beside `stagedVersion`, so a window can tell which build it is.
    @Published private(set) var stagedBuild: String?
    /// True while this copy is root-owned on a Mac nobody manages and the one-time offer to hand
    /// it to the user is unanswered; the title bar's slot offers it while this is true.
    @Published private(set) var handoverOffered = false
    /// The last thing the updater did or declined, for the log and for the About window's
    /// *Updates* row.
    @Published private(set) var note = ""
    /// True while a look at the feed runs, the scheduled one or one asked for from the title bar.
    /// The Resolutions window's slot draws its spinner from it.
    @Published private(set) var isChecking = false
    /// Callers that asked for a look while one ran, resumed when it ends.
    private var checkWaiters: [CheckedContinuation<Void, Never>] = []
    /// The look *Check for Updates…* runs, while it runs, so the menu item and the title bar's
    /// button share one look and one answer.
    private var askedLook: Task<UpdateLookAnswer, Never>?

    /// A daily look: a release is rare, and a staged build waits for a click anyway.
    static let checkInterval: TimeInterval = 24 * 60 * 60
    /// While a build is staged and auto-restart is on, how often the restart is attempted.
    static let autoRestartRetry: TimeInterval = 5 * 60
    /// A menubar copy started by launchd exits with this to be restarted from the swapped bundle:
    /// its `KeepAlive` restarts a job only after an unsuccessful exit. sysexits' EX_TEMPFAIL.
    static let restartStatus: Int32 = 75
    /// How long the kickstart and the `open` may each take, so both together leave the new
    /// copy most of `UpdateHealth.menubarDeadline` to bring its menubar up.
    nonisolated static let relaunchLimit: TimeInterval = 5

    struct Environment {
        var defaults: PreferenceStore
        /// Nil when this process is not running from an app bundle, as under `swift run`.
        var installedApp: URL?
        var runningBuild: String?
        var publicKey: String?
        /// The bundle's `DowntimerUpdateFeedURL`, used only when no preference sets the feed.
        var sealedFeedURL: String? = nil
        var lockDirectory: URL
        var system: OperatingSystemVersion
        var signing: SigningReader
        var transport: UpdateTransport
        var unpack: (URL, URL) throws -> Void
        /// A menu open, a window in use (`WindowUse`), or a check running: an auto-restart waits
        /// until there is none.
        var isBusy: () -> Bool
        var arm: (_ layout: UpdateLayout, _ from: String, _ to: String) -> String?
        /// Starts the installed build; nil when something is starting it, else why nothing is.
        /// `launchdExecutable` is the menubar job's executable, read before the swap.
        var relaunch: (_ installed: URL, _ launchdExecutable: String?) -> String?
        var log: (String) -> Void
        /// The logged-in user, who runs this process and would receive a root-owned copy.
        var userName: String
        var userID: UInt32
        /// The owner of a path's own directory entry, nil when it cannot be read.
        var owner: (URL) -> UInt32?
        /// Asked only for a root-owned copy whose offer is unanswered.
        var management: () -> UpdateManagement.Verdict
        /// Runs the hand-over's AppleScript, which raises the administrator password prompt.
        var elevate: @MainActor (String) -> UpdateHandover.Elevation
        /// The interpreter the health probes import the daemon with.
        var python: () -> String? = { nil }
        /// Starts a watcher for a pending record when none runs; nil when one runs or started.
        var ensureWatcher: (UpdateLayout) -> String? = { _ in nil }
        /// The executable of the process launchd runs for the menubar job, nil when none runs.
        var launchdExecutable: () -> String? = { nil }
    }

    /// How a copy that has just installed a build gets the new bundle running.
    enum RelaunchPlan: Equatable {
        /// launchd's copy exits unsuccessfully, and `KeepAlive` starts the swapped bundle.
        case exitForKeepAlive
        /// A copy opened by hand while launchd's menubar job runs the installed bundle: the job,
        /// still the old code, is restarted with `launchctl kickstart -k`, and this one quits.
        /// Opening a new copy instead would hand the icon to launchd's old copy and quit before
        /// its probes finish, and the watcher would roll a good build back.
        case kickstartLaunchdCopy
        /// A copy opened by hand with no launchd job for the installed bundle: open it and quit.
        case openNewCopy
    }

    /// Kickstart only when launchd's menubar job runs the installed bundle's own executable,
    /// read before the swap (`liveLaunchdExecutable`): `kickstart -k` restarts the job launchd
    /// registered, so one running another copy would start that copy and the new build would
    /// never run. No job running, or an executable that does not read, opens the installed
    /// bundle instead. An SMAppService job's `launchctl print` names no path: its
    /// `program identifier` is relative to the bundle and its `arguments` hold the bare name
    /// (measured by the round-4 review), so the running process's own executable decides.
    nonisolated static func relaunchPlan(
        serviceName: String?, launchdExecutable: String?, installed: URL
    ) -> RelaunchPlan {
        if serviceName == AgentRegistration.menubarLabel { return .exitForKeepAlive }
        guard let launchdExecutable, launchdExecutable.hasPrefix("/") else { return .openNewCopy }
        let program = URL(fileURLWithPath: launchdExecutable).resolvingSymlinksInPath().standardizedFileURL.path
        let macOS = installed.resolvingSymlinksInPath().standardizedFileURL.path + "/Contents/MacOS/"
        return program.hasPrefix(macOS) ? .kickstartLaunchdCopy : .openNewCopy
    }

    /// The `pid = N` line of a `launchctl print gui/<uid>/<label>` output; nil when the job runs
    /// no process, or for the 113 a label that is not loaded exits with, which is never parsed.
    nonisolated static func launchdPid(fromPrint output: String) -> pid_t? {
        for line in output.components(separatedBy: "\n") {
            let field = line.trimmingCharacters(in: .whitespaces)
            if field.hasPrefix("pid = "), let pid = pid_t(field.dropFirst("pid = ".count)), pid > 0 {
                return pid
            }
        }
        return nil
    }

    /// A process's executable path, from `proc_pidpath`. Read before the swap: after it, the old
    /// executable's path is the one it was renamed to.
    nonisolated static func executable(ofPid pid: pid_t) -> String? {
        var buffer = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))  // PROC_PIDPATHINFO_MAXSIZE
        guard proc_pidpath(pid, &buffer, UInt32(buffer.count)) > 0 else { return nil }
        return String(cString: buffer)
    }

    /// `launchctl print gui/<uid>/<menubar label>`, its `pid = ` line, then `proc_pidpath`; nil
    /// unless each answers.
    nonisolated static func liveLaunchdExecutable() -> String? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        process.arguments = ["print", "gui/\(getuid())/\(AgentRegistration.menubarLabel)"]
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch { return nil }
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0,
            let pid = launchdPid(fromPrint: String(decoding: data, as: UTF8.self))
        else { return nil }
        return executable(ofPid: pid)
    }

    /// Carries a plan out. This copy quits only once something else is starting the new build:
    /// a kickstart that fails falls back to `open -n` on the installed bundle, and an `open` that
    /// fails leaves this copy running, with the reason returned for the log.
    nonisolated static func carryOut(
        _ plan: RelaunchPlan, installed: URL, run: (_ executable: String, _ arguments: [String]) -> Int32,
        terminate: () -> Void, exitForKeepAlive: () -> Void
    ) -> String? {
        var tried: [String] = []
        if plan == .exitForKeepAlive {
            exitForKeepAlive()
            return nil
        }
        if plan == .kickstartLaunchdCopy {
            let status = run("/bin/launchctl", [
                "kickstart", "-k", "gui/\(getuid())/\(AgentRegistration.menubarLabel)",
            ])
            // Stopped at its limit: started, with the outcome unknown. Opening a second copy, or
            // undoing under a build that may be starting, would be worse than letting the
            // watcher judge.
            if status == 0 || status == UpdateHealth.stoppedAtLimit {
                terminate()
                return nil
            }
            tried.append("launchctl kickstart exited \(status)")
        }
        let status = run("/usr/bin/open", ["-n", installed.path])
        if status == 0 || status == UpdateHealth.stoppedAtLimit {
            terminate()
            return nil
        }
        tried.append("open -n exited \(status)")
        return "the new build was not started, so this copy keeps running: " + tried.joined(separator: "; ")
    }

    private let environment: Environment
    /// Set once this process has reported on its own build, so a recovery that arms and the
    /// launch path do not both write the report and run the probes.
    private var reportedHealth = false
    private var timer: Timer?
    /// True while the daily look is scheduled.
    var dailyLookIsScheduled: Bool { timer?.isValid == true }
    private var retryTimer: Timer?

    init(environment: Environment) {
        self.environment = environment
        refresh()
    }

    var preferences: UpdatePreferences {
        UpdatePreferences.read(environment.defaults, sealedFeedURL: environment.sealedFeedURL)
    }

    private var layout: UpdateLayout? {
        environment.installedApp.map { UpdateLayout(installedApp: $0) }
    }

    private var installer: UpdateInstaller? {
        layout.map { UpdateInstaller(layout: $0, lockDirectory: environment.lockDirectory) }
    }

    /// True while a health check for this build is in flight: nothing stages or installs, and
    /// a copy opened by hand does not hand the icon over and quit before its probes finish.
    var healthCheckInFlight: Bool {
        guard let layout = healthLayout else { return false }
        return UpdateHealth.inFlight(layout: layout, build: environment.runningBuild, now: Date()) != nil
    }

    /// Where this copy's own health check is recorded: its update folder, or, for a renamed
    /// copy's first update, the folder every copy shared before, where the build before this one
    /// armed it and its watcher judges it, when the record there names this copy's path.
    private var healthLayout: UpdateLayout? {
        guard let layout else { return nil }
        if UpdateHealth.pending(in: layout) != nil { return layout }
        return UpdateHealth.sharedLayout(naming: layout) ?? layout
    }

    /// The newer of this process's build and the installed one on disk: a process started before
    /// another copy installed a newer build neither stages nor offers what is already installed.
    private var newestBuild: String? {
        guard let running = environment.runningBuild else { return nil }
        guard let installed = layout.flatMap({ UpdateInstaller.build(at: $0.installedApp) }),
            BuildNumber.compare(installed, running) == .orderedDescending
        else { return running }
        return installed
    }

    /// Re-reads the preferences and what is staged; publishes `isStaged`. A withdrawn build, or
    /// one waiting behind a health check in flight, is not offered.
    func refresh() {
        guard preferences.refusal == nil, let installer, let running = newestBuild,
            let record = installer.stagedRecord(),
            FileManager.default.fileExists(atPath: installer.layout.stagedApp.path),
            BuildNumber.compare(record.build, running) == .orderedDescending,
            !installer.withdrawnBuilds().contains(record.build),
            !installer.refusedBuilds().contains(record.build),
            UpdateHealth.anyInFlight(layout: installer.layout, now: Date()) == nil
        else {
            isStaged = false
            stagedVersion = nil
            stagedBuild = nil
            return
        }
        isStaged = true
        stagedVersion = record.shortVersion
        stagedBuild = record.build
    }

    /// The first look a minute after launch, then daily. Nothing is scheduled when the preferences
    /// refuse, so an unconfigured or disabled updater makes no request at all.
    func start() {
        // Before any discard: `staged/` may hold the installed version after a crash.
        recoverInterruptedInstall()
        guard preferences.refusal == nil else {
            discardStagedBuildIfDisabled()
            record("updater idle: \(preferences.refusal ?? "")")
            return
        }
        Timer.scheduledTimer(withTimeInterval: 60, repeats: false) { _ in
            Task { @MainActor in await self.check() }
        }
        scheduleDailyLook()
    }

    private func scheduleDailyLook() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: Self.checkInterval, repeats: true) { _ in
            Task { @MainActor in await self.check() }
        }
    }

    /// One look at the feed at a time. A call made while a look runs, scheduled or asked for,
    /// starts no second one: it waits for that look to end and returns after it, so `note` and
    /// `isStaged` are then that look's answer. Two looks at once would race for `update.lock` and
    /// download the same archive twice.
    func check() async {
        guard !isChecking else {
            await withCheckedContinuation { checkWaiters.append($0) }
            return
        }
        await exclusiveLook(downloads: true)
    }

    /// The look *Check for Updates…* asks for, from the application menu or the title bar's
    /// button alike. It downloads nothing: a newer build is named, and staged only on *Install*
    /// (`installAsked`). A second ask while it runs starts nothing and gets the same answer. A
    /// scheduled look running when it is asked ends first, and this one runs after it.
    func lookAskedFor() async -> UpdateLookAnswer {
        if let askedLook { return await askedLook.value }
        let task = Task { @MainActor () -> UpdateLookAnswer in
            let answer = await self.exclusiveLook(downloads: false)
            self.askedLook = nil
            return answer
        }
        askedLook = task
        return await task.value
    }

    /// What the window's *Install* does: a look that stages the newest build, after any look
    /// running ends. `.staged` once a build waits for the restart, which may be a newer one than
    /// the window named if the feed changed in between, else why not.
    func installAsked() async -> UpdateLookAnswer {
        await exclusiveLook(downloads: true)
    }

    /// Runs one look once no other runs, then wakes every caller that waited on it.
    @discardableResult
    private func exclusiveLook(downloads: Bool) async -> UpdateLookAnswer {
        while isChecking { await withCheckedContinuation { checkWaiters.append($0) } }
        isChecking = true
        let answer = await look(downloads: downloads)
        isChecking = false
        let waiting = checkWaiters
        checkWaiters = []
        waiting.forEach { $0.resume() }
        return answer
    }

    /// `downloads` false names a newer build without fetching it (`UpdateStager.stage`).
    private func look(downloads: Bool) async -> UpdateLookAnswer {
        // Nothing is staged, withdrawn or deleted while an interrupted install is unfinished:
        // `staged/` may hold the installed version, the only copy a rollback has.
        guard recoverInterruptedInstall() else {
            refresh()
            return .failed(note)
        }
        // A rollback whose verdict could not be written holds updates off until it is.
        if let installer, let failure = installer.retryUnrecordedVerdict() {
            record("a rollback's verdict is still not recorded: \(failure)")
        }
        let preferences = self.preferences
        if let refusal = preferences.refusal {
            handoverOffered = false
            discardStagedBuildIfDisabled()
            record("updater idle: \(refusal)")
            refresh()
            return .off(refusal)
        }
        guard let layout, let feedURL = preferences.feedURL, let running = newestBuild
        else {
            record("updater idle: not running from an app bundle")
            return .off("not running from an app bundle")
        }
        // Before any download: a copy that cannot be swapped must not have anything staged.
        if let idle = ownershipRefusal(layout) {
            record("updater idle: \(idle)")
            refresh()
            return .off(idle)
        }
        let stager = UpdateStager(
            layout: layout, lockDirectory: environment.lockDirectory,
            publicKey: environment.publicKey, runningBuild: running, system: environment.system,
            signing: environment.signing, transport: environment.transport,
            unpack: environment.unpack
        )
        let outcome = await stager.stage(feedURL: feedURL, downloads: downloads)
        switch outcome {
        case .staged(let staged): record("build \(staged.build) is staged")
        case .available(let item):
            record("available: build \(item.build) (\(item.shortVersion)), not downloaded")
        case .current(let why): record("current: \(why)")
        case .refused(let why): record("refused: \(why)")
        case .failed(let why): record("failed: \(why)")
        }
        refresh()
        if isStaged && preferences.autoRestart { scheduleAutoRestart() }
        switch outcome {
        case .staged(let staged):
            // Staged but not offered: a health check is in flight, or the build was withdrawn.
            return isStaged && stagedBuild == staged.build
                ? .staged(staged) : .failed("build \(staged.build) is staged and not offered yet")
        case .available(let item): return .newer(item, staged: isStaged && stagedBuild == item.build)
        case .current(let why): return .newest(why)
        case .refused(let why), .failed(let why): return .failed(why)
        }
    }

    /// Nil when this user owns the installed copy, else why nothing is staged. A root-owned copy
    /// is the only case with a way out, the one-time hand-over, and it is offered only when the
    /// folder above is writable (an administrator), the offer is unanswered and the Mac is not
    /// managed. Every other outcome leaves `handoverOffered` false, so no button is shown.
    private func ownershipRefusal(_ layout: UpdateLayout) -> String? {
        handoverOffered = false
        let app = layout.installedApp
        guard let owner = environment.owner(app) else {
            return "the owner of \(app.path) could not be read"
        }
        if owner == environment.userID { return nil }
        guard owner == 0 else {
            return "this copy is owned by another user (uid \(owner)), so it cannot be swapped"
        }
        let parent = app.deletingLastPathComponent().path
        guard FileManager.default.isWritableFile(atPath: parent) else {
            return "this copy is owned by root and \(parent) is not writable by this user, so "
                + "nothing can be staged beside it"
        }
        let user = environment.userName
        if let answered = UpdateHandover.read(environment.defaults) {
            let outcome = switch answered.answer {
            case .done: "was accepted, but the copy is owned by root again"
            case .declined: "was declined"
            case .failed: "failed" + (answered.detail.map { " (\($0))" } ?? "")
            }
            return "this copy is owned by root, and the one-time offer to hand it to \(user) "
                + "\(outcome) at \(answered.utc)"
        }
        switch environment.management() {
        case .managed(let why):
            return "this copy is owned by root and this Mac is managed: \(why)"
        case .unknown(let why):
            return "this copy is owned by root and whether this Mac is managed is unknown: \(why)"
        case .unmanaged:
            handoverOffered = true
            return "this copy is owned by root; offering once to hand it to \(user)"
        }
    }

    /// What the title bar's *Allow Updates* button does: one administrator password prompt for
    /// `chown -R <user>:staff <bundle>`, the answer recorded so the offer is never made again,
    /// and a look at the feed straight away when the copy is the user's now.
    func handOver() async {
        guard handoverOffered, let layout else { return }
        // Asked again just before the prompt: a profile that turned updates off, or management
        // that arrived, after the offer appeared stops it here, not after an administrator chown.
        if let refusal = preferences.refusal {
            handoverOffered = false
            record("updater idle: \(refusal)")
            return
        }
        let idle = ownershipRefusal(layout)
        guard handoverOffered else {
            // Nil is a copy this user owns already, which needs no prompt: look at the feed.
            if let idle { record("updater idle: \(idle)") } else { await check() }
            return
        }
        handoverOffered = false
        let user = environment.userName
        let app = layout.installedApp
        let script = UpdateHandover.appleScript(
            command: UpdateHandover.command(user: user, bundle: app),
            prompt: UpdateHandover.prompt(user: user)
        )
        let answer: UpdateHandover.Answer
        var detail: String?
        switch environment.elevate(script) {
        case .declined:
            answer = .declined
        case .failed(let why):
            answer = .failed
            detail = why
        case .done:
            let owner = environment.owner(app)
            answer = owner == environment.userID ? .done : .failed
            if answer == .failed {
                detail = "the copy is owned by uid \(owner.map(String.init) ?? "unknown") afterwards"
            }
        }
        UpdateHandover.write(UpdateHandover.Record(
            answer: answer, path: app.path, utc: ISO8601DateFormatter().string(from: Date()),
            detail: detail
        ), to: environment.defaults)
        record("hand-over to \(user) \(answer.rawValue)" + (detail.map { ": \($0)" } ?? ""))
        if answer == .done { await check() }
    }

    /// With `UpdatesDisabled` true, deletes a build staged before updates were turned off, so a
    /// copy nobody may install does not sit beside the app. Only a build `staged.json` names, and
    /// never while `install.json` records an interrupted install, when `staged/` may hold the
    /// version that was installed, which the rollback needs. `previous/` is never touched.
    private func discardStagedBuildIfDisabled() {
        guard preferences.disabled, let installer, installer.interruptedInstall() == nil,
            let record = installer.stagedRecord()
        else { return }
        // Under `update.lock`, read again: another process may be installing or recovering.
        let handle: Int32
        switch UpdateDirectoryLock.take(installer.layout) {
        case .failure(let busy):
            self.record("build \(record.build), staged before updates were turned off, is not deleted "
                + "yet: \(busy.text)")
            return
        case .success(let taken): handle = taken
        }
        defer { close(handle) }
        guard installer.interruptedInstall() == nil, installer.stagedRecord() == record else { return }
        let files = FileManager.default
        do {
            let folder = installer.layout.stagedApp.deletingLastPathComponent()
            if files.fileExists(atPath: folder.path) { try files.removeItem(at: folder) }
            try files.removeItem(at: installer.layout.stagedRecord)
            self.record("deleted build \(record.build), staged before updates were turned off")
        } catch {
            self.record("build \(record.build), staged before updates were turned off, was not "
                + "deleted: \(error.localizedDescription)")
        }
    }

    private func scheduleAutoRestart() {
        guard retryTimer == nil else { return }
        attemptAutoRestart()
        guard isStaged else { return }
        // In the common modes: in the default one a modal alert stops the timer, so an alert left
        // open would hold the update back for as long as it stayed there.
        let timer = Timer(timeInterval: Self.autoRestartRetry, repeats: true) { _ in
            Task { @MainActor in self.attemptAutoRestart() }
        }
        RunLoop.main.add(timer, forMode: .common)
        retryTimer = timer
    }

    private func attemptAutoRestart() {
        guard isStaged, preferences.autoRestart, !environment.isBusy() else { return }
        restart()
    }

    /// What the *Restart to Update* button does: swap and arm the health check as one transaction
    /// while no light runs, then relaunch. A light that is running defers the swap and leaves the
    /// offer up; nothing is lost by asking again. An arming failure puts the install back.
    @discardableResult
    func restart() -> UpdateRestartAnswer {
        refresh()
        guard isStaged, let installer, environment.runningBuild != nil,
            let staged = installer.stagedRecord()
        else { return .failed(note) }
        let arm = environment.arm
        // Before the swap: afterwards the old executable's path is the one it was renamed to.
        let launchdExecutable = environment.launchdExecutable()
        // From the build on disk, read under the swap locks, not this process's own.
        switch installer.install(signing: environment.signing, arm: { from, to in
            arm(installer.layout, from, to)
        }) {
        case .deferred(let why):
            // Once per reason: the update window asks again every few seconds while it waits.
            let line = "restart waits: \(why)"
            if note != line { record(line) }
            return .waits
        case .failed(let why):
            record("restart failed: \(why)")
            let failure = note
            refresh()
            return .failed(failure)
        case .swapped(let swapNote):
            if let swapNote { record(swapNote) }
        }
        record("build \(staged.build) installed; restarting")
        retryTimer?.invalidate()
        timer?.invalidate()
        // Nothing started: this copy keeps running, so its looks go on.
        if !relaunchOrPutBack(installer, build: staged.build, launchdExecutable: launchdExecutable) {
            retryTimer = nil
            scheduleDailyLook()
            return .failed(note)
        }
        return .restarting
    }

    /// Starts the installed build. When nothing started it, it never ran, so the install is put
    /// back without a verdict (`undoAfterFailedRelaunch`) rather than left for its watcher to time
    /// out; the same for a restart and for a recovery's relaunch.
    /// True when something is starting the new build.
    @discardableResult
    private func relaunchOrPutBack(_ installer: UpdateInstaller, build: String, launchdExecutable: String?) -> Bool {
        guard let failure = environment.relaunch(installer.layout.installedApp, launchdExecutable) else {
            return true
        }
        record(failure)
        guard let attempt = UpdateHealth.pending(in: installer.layout), attempt.toBuild == build else { return false }
        if let undo = installer.undoAfterFailedRelaunch(attempt: attempt) {
            record("the install of build \(build) could not be put back: \(undo)")
        } else {
            record("the install of build \(build) was put back, since nothing started it")
        }
        refresh()
        return false
    }

    /// After a swap, launchd's job still runs the old build, whose executable now lies in
    /// `previous/`, or still in `staged/` before the move: that job is this installed path's, so
    /// its executable is read as the installed bundle's.
    nonisolated static func asInstalled(_ executable: String?, layout: UpdateLayout) -> String? {
        guard let executable else { return nil }
        let path = URL(fileURLWithPath: executable).resolvingSymlinksInPath().standardizedFileURL.path
        for bundle in [layout.previousApp, layout.stagedApp] {
            let prefix = bundle.resolvingSymlinksInPath().standardizedFileURL.path + "/"
            if path.hasPrefix(prefix) { return layout.installedApp.path + "/" + path.dropFirst(prefix.count) }
        }
        return executable
    }

    /// At launch: a pending record naming this build needs a watcher, which a logout, a restart or
    /// a crash during arming leaves it without. Started if none runs, keeping the record's time
    /// and any report; past the deadlines it judges from the report on disk.
    func ensureWatcherIfPending() {
        // A recovery at launch that armed has reported already: its watcher was just started,
        // and arming again would delete that report.
        guard !reportedHealth, let layout = healthLayout, let running = environment.runningBuild,
            UpdateHealth.pending(in: layout)?.toBuild == running
        else { return }
        // Under `update.lock`, read again, so an attempt armed meanwhile is not armed over;
        // held by another step, this waits for the next launch or look.
        guard case .success(let handle) = UpdateDirectoryLock.take(layout, waiting: UpdateStager.listingLockWait) else {
            record("build \(running)'s watcher check waits: another update step holds update.lock")
            return
        }
        defer { close(handle) }
        guard UpdateHealth.pending(in: layout)?.toBuild == running else { return }
        if let failure = environment.ensureWatcher(layout) {
            record("build \(running)'s health check has no watcher, and one could not be started: \(failure)")
        }
    }

    /// Finishes an install that `install.json` says was interrupted, before anything reads or
    /// reports on the update directory: at launch, ahead of `reportHealthIfPending`, and at the
    /// start of every look. When it arms the health check, the build it armed for must report:
    /// this copy reports now if it is that build, and relaunches into it otherwise. True when no
    /// install is left interrupted.
    @discardableResult
    func recoverInterruptedInstall() -> Bool {
        guard let installer else { return true }
        let arm = environment.arm
        let ensureWatcher = environment.ensureWatcher
        if let outcome = installer.recover(
            arm: { from, to in arm(installer.layout, from, to) },
            ensureWatcher: { ensureWatcher(installer.layout) }
        ) {
            record(outcome.note)
            // Arming removed any report this process wrote, so it reports again.
            if outcome.armed { reportedHealth = false }
            // The new build is installed with a check waiting on it, whether this recovery armed
            // it or found it armed: it reports now if it is this copy, and otherwise this copy,
            // the old build, relaunches into it unless it already reported in full.
            if outcome.awaitsReport {
                if environment.runningBuild == outcome.toBuild {
                    reportHealthIfPending()
                } else if UpdateHealth.report(in: installer.layout).map({
                    $0.build == outcome.toBuild && $0.isFinal
                }) != true {
                    relaunchOrPutBack(installer, build: outcome.toBuild, launchdExecutable: Self.asInstalled(
                        environment.launchdExecutable(), layout: installer.layout
                    ))
                }
            }
        }
        return installer.interruptedInstall() == nil
    }

    /// Called by the new copy once its menubar is up: records that, then the two probes, for the
    /// watcher the previous copy left running. Does nothing unless an update is waiting on this build.
    func reportHealthIfPending() {
        guard !reportedHealth, let layout = healthLayout, let running = environment.runningBuild,
            let pending = UpdateHealth.pending(in: layout), pending.toBuild == running
        else { return }
        reportedHealth = true
        // A report already written for this build belongs to this attempt, since arming removes
        // the last one. A final one is left for the watcher. One with only the menubar's time is
        // from a copy that quit before its probes finished: the time stays, the attempt's own,
        // and the probes run again while the deadline still allows them.
        let report: HealthReport
        if let earlier = UpdateHealth.report(in: layout), earlier.build == running {
            if earlier.isFinal { return }
            // Awake time within the boot the menubar came up in, as the judgment counts it.
            let uptime = ProcessInfo.processInfo.systemUptime
            let sinceMenubar: TimeInterval
            if let up = earlier.menubarUptime, earlier.bootSession != nil,
                earlier.bootSession == UpdateHealth.currentBootSession(), uptime >= up {
                sinceMenubar = uptime - up
            } else if let up = ISO8601DateFormatter().date(from: earlier.menubarUTC) {
                sinceMenubar = Date().timeIntervalSince(up)
            } else {
                return
            }
            guard sinceMenubar < UpdateHealth.probeDeadline else { return }
            report = earlier
        } else {
            report = HealthReport(
                build: running, menubarUTC: ISO8601DateFormatter().string(from: Date()),
                daemonImports: nil, checksDryRun: nil, failures: [],
                menubarUptime: ProcessInfo.processInfo.systemUptime,
                bootSession: UpdateHealth.currentBootSession()
            )
            UpdateHealth.write(report, in: layout)
        }
        let python = environment.python()
        let app = layout.installedApp
        // Off the main thread: the probes start an interpreter and the checks app, and wait.
        Task.detached(priority: .utility) { [report] in
            let result = UpdateHealth.probe(app: app, python: python) {
                UpdateHealth.run($0, $1, limit: UpdateHealth.probeLimit)
            }
            var finished = report
            finished.daemonImports = result.daemonImports
            finished.checksDryRun = result.checksDryRun
            finished.failures = result.failures
            finished.timedOut = result.timedOut
            finished.probedUTC = ISO8601DateFormatter().string(from: Date())
            finished.probedUptime = ProcessInfo.processInfo.systemUptime
            if python == nil { finished.unprobed = true }
            UpdateHealth.write(finished, in: layout)
        }
    }

    private func record(_ line: String) {
        note = line
        environment.log("Downtimer: update: \(line)")
    }
}

extension UpdateOffer {
    /// The running app's environment. `isBusy` and `log` come from the delegate that owns them.
    static func live(isBusy: @escaping () -> Bool, log: @escaping (String) -> Void) -> UpdateOffer {
        let bundle = Bundle.main
        let isApp = bundle.bundleURL.pathExtension == "app" && !AppIdentity.isChecksHelper
        return UpdateOffer(environment: Environment(
            defaults: UserDefaults.standard,
            installedApp: isApp ? bundle.bundleURL : nil,
            runningBuild: bundle.infoDictionary?["CFBundleVersion"] as? String,
            publicKey: bundle.infoDictionary?[ArchiveSignature.publicKeyInfoKey] as? String,
            sealedFeedURL: bundle.infoDictionary?[UpdatePreferences.sealedFeedURLInfoKey] as? String,
            lockDirectory: StatusStore.supportDirectory,
            system: ProcessInfo.processInfo.operatingSystemVersion,
            signing: SecuritySigningReader(),
            transport: URLSessionTransport(),
            unpack: UpdateStager.dittoUnpack,
            isBusy: isBusy,
            arm: { layout, from, to in
                UpdateHealth.arm(
                    layout: layout, fromBuild: from, toBuild: to, now: Date(),
                    launch: UpdateHealth.bootstrapAgent
                )
            },
            relaunch: { installed, launchdExecutable in
                let plan = UpdateOffer.relaunchPlan(
                    serviceName: ProcessInfo.processInfo.environment["XPC_SERVICE_NAME"],
                    launchdExecutable: launchdExecutable, installed: installed
                )
                return UpdateOffer.carryOut(
                    plan, installed: installed, run: { UpdateHealth.run($0, $1, limit: UpdateOffer.relaunchLimit) },
                    terminate: { NSApp.terminate(nil) },
                    exitForKeepAlive: { exit(UpdateOffer.restartStatus) }
                )
            },
            log: log,
            userName: NSUserName(),
            userID: getuid(),
            owner: UpdateHandover.owner(of:),
            management: UpdateManagement.live,
            elevate: { UpdateHandover.elevate($0) },
            python: { DaemonLocator.resolvePython() },
            ensureWatcher: { layout in
                UpdateHealth.ensureWatcher(
                    layout: layout,
                    isRunning: { UpdateHealth.watcherIsRunning(labels: UpdateHealth.watcherLabels(for: layout)) },
                    launch: UpdateHealth.bootstrapAgent
                )
            },
            launchdExecutable: { UpdateOffer.liveLaunchdExecutable() }
        ))
    }
}
