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

/// The state a title-bar slot reads, and the restart behind it.
///
/// `isStaged` is true only while a verified build newer than this one waits in `staged/` and the
/// preferences allow an offer; a slot bound to it shows nothing otherwise. Never modal, never a
/// badge on the squares, and quitting or ignoring the app while a build is staged loses nothing.
@MainActor
final class UpdateOffer: ObservableObject {
    @Published private(set) var isStaged = false
    @Published private(set) var stagedVersion: String?
    /// True while this copy is root-owned on a Mac nobody manages and the one-time offer to hand
    /// it to the user is unanswered; the title bar's slot offers it while this is true.
    @Published private(set) var handoverOffered = false
    /// The last thing the updater did or declined, for the log and for the About window's
    /// *Updates* row.
    @Published private(set) var note = ""

    /// A daily look: a release is rare, and a staged build waits for a click anyway.
    static let checkInterval: TimeInterval = 24 * 60 * 60
    /// While a build is staged and auto-restart is on, how often the restart is attempted.
    static let autoRestartRetry: TimeInterval = 5 * 60
    /// A menubar copy started by launchd exits with this to be restarted from the swapped bundle:
    /// its `KeepAlive` restarts a job only after an unsuccessful exit. sysexits' EX_TEMPFAIL.
    static let restartStatus: Int32 = 75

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
        /// A menu open, a window on screen, or a check running: an auto-restart waits for none.
        var isBusy: () -> Bool
        var arm: (_ layout: UpdateLayout, _ from: String, _ to: String) -> String?
        var relaunch: (_ installed: URL) -> Void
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
    }

    private let environment: Environment
    private var timer: Timer?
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

    /// Re-reads the preferences and what is staged; publishes `isStaged`.
    func refresh() {
        guard preferences.refusal == nil, let installer, let running = environment.runningBuild,
            let record = installer.stagedRecord(),
            FileManager.default.fileExists(atPath: installer.layout.stagedApp.path),
            BuildNumber.compare(record.build, running) == .orderedDescending
        else {
            isStaged = false
            stagedVersion = nil
            return
        }
        isStaged = true
        stagedVersion = record.shortVersion
    }

    /// The first look a minute after launch, then daily. Nothing is scheduled when the preferences
    /// refuse, so an unconfigured or disabled updater makes no request at all.
    func start() {
        guard preferences.refusal == nil else {
            discardStagedBuildIfDisabled()
            record("updater idle: \(preferences.refusal ?? "")")
            return
        }
        Timer.scheduledTimer(withTimeInterval: 60, repeats: false) { _ in
            Task { @MainActor in await self.check() }
        }
        timer = Timer.scheduledTimer(withTimeInterval: Self.checkInterval, repeats: true) { _ in
            Task { @MainActor in await self.check() }
        }
    }

    func check() async {
        let preferences = self.preferences
        if let refusal = preferences.refusal {
            handoverOffered = false
            discardStagedBuildIfDisabled()
            record("updater idle: \(refusal)")
            refresh()
            return
        }
        guard let layout, let feedURL = preferences.feedURL, let running = environment.runningBuild
        else {
            record("updater idle: not running from an app bundle")
            return
        }
        // Before any download: a copy that cannot be swapped must not have anything staged.
        if let idle = ownershipRefusal(layout) {
            record("updater idle: \(idle)")
            refresh()
            return
        }
        let stager = UpdateStager(
            layout: layout, lockDirectory: environment.lockDirectory,
            publicKey: environment.publicKey, runningBuild: running, system: environment.system,
            signing: environment.signing, transport: environment.transport,
            unpack: environment.unpack
        )
        switch await stager.stage(feedURL: feedURL) {
        case .staged(let staged): record("build \(staged.build) is staged")
        case .current(let why): record("current: \(why)")
        case .refused(let why): record("refused: \(why)")
        case .failed(let why): record("failed: \(why)")
        }
        refresh()
        if isStaged && preferences.autoRestart { scheduleAutoRestart() }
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
    /// copy nobody may install does not sit beside the app. Only a build `staged.json` names: a
    /// `staged/` without it is what a swap leaves when keeping the previous version failed, which
    /// is the copy a rollback needs. `previous/` is never touched.
    private func discardStagedBuildIfDisabled() {
        guard preferences.disabled, let installer, let record = installer.stagedRecord() else { return }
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
        retryTimer = Timer.scheduledTimer(withTimeInterval: Self.autoRestartRetry, repeats: true) { _ in
            Task { @MainActor in self.attemptAutoRestart() }
        }
    }

    private func attemptAutoRestart() {
        guard isStaged, preferences.autoRestart, !environment.isBusy() else { return }
        restart()
    }

    /// What the *Restart to Update* button does: swap while no light runs, arm the health check, relaunch. A light that
    /// is running defers the swap and leaves the offer up; nothing is lost by asking again.
    func restart() {
        refresh()
        guard isStaged, let installer, let running = environment.runningBuild,
            let staged = installer.stagedRecord()
        else { return }
        switch installer.install(signing: environment.signing) {
        case .deferred(let why):
            record("restart waits: \(why)")
            return
        case .failed(let why):
            record("restart failed: \(why)")
            refresh()
            return
        case .swapped(let swapNote):
            if let swapNote { record(swapNote) }
        }
        if let armFailure = environment.arm(installer.layout, running, staged.build) {
            let undo = installer.undoInstall(staged)
            record("restart undone, the health check could not be armed: \(armFailure)"
                + (undo.map { "; undoing it failed too: \($0)" } ?? ""))
            refresh()
            return
        }
        record("build \(staged.build) installed; restarting")
        retryTimer?.invalidate()
        timer?.invalidate()
        environment.relaunch(installer.layout.installedApp)
    }

    /// Called by the new copy once its menubar is up: records that, then the two probes, for the
    /// watcher the previous copy left running. Does nothing unless an update is waiting on this build.
    func reportHealthIfPending(python: String?) {
        guard let layout, let running = environment.runningBuild,
            let pending = UpdateHealth.pending(in: layout), pending.toBuild == running
        else { return }
        let report = HealthReport(
            build: running, menubarUTC: ISO8601DateFormatter().string(from: Date()),
            daemonImports: nil, checksDryRun: nil, failures: []
        )
        UpdateHealth.write(report, in: layout)
        let app = layout.installedApp
        // Off the main thread: the probes start an interpreter and the checks app, and wait.
        Task.detached(priority: .utility) { [report] in
            let result = UpdateHealth.probe(app: app, python: python) { UpdateHealth.run($0, $1) }
            var finished = report
            finished.daemonImports = result.daemonImports
            finished.checksDryRun = result.checksDryRun
            finished.failures = result.failures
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
            relaunch: { installed in
                // launchd's copy exits unsuccessfully so KeepAlive starts the swapped bundle; a copy
                // opened by hand opens a new instance of it and quits.
                let service = ProcessInfo.processInfo.environment["XPC_SERVICE_NAME"]
                if service == AgentRegistration.menubarLabel { exit(UpdateOffer.restartStatus) }
                _ = UpdateHealth.run("/usr/bin/open", ["-n", installed.path])
                NSApp.terminate(nil)
            },
            log: log,
            userName: NSUserName(),
            userID: getuid(),
            owner: UpdateHandover.owner(of:),
            management: UpdateManagement.live,
            elevate: { UpdateHandover.elevate($0) }
        ))
    }
}
