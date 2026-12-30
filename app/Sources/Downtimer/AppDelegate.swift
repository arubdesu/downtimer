import AppKit
import Combine
import ServiceManagement
import os

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    /// Where the registration and hand-off lines go besides stderr; see `logAgentLine`.
    private static let agentLog = Logger(
        subsystem: "com.github.arubdesu.downtimer", category: "agents"
    )
    private var statusItem: NSStatusItem!
    private var directoryWatcher: DispatchSourceFileSystemObject?
    private var pendingRefresh: DispatchWorkItem?
    private var watchedDescriptor: CInt = -1
    private var refreshTimer: Timer?
    /// One daemon process per light currently in flight, keyed by light. A full scan is three
    /// of these rather than one process running the three checks in series, so this is a map
    /// and not a single optional: which lights are still going is the thing the icon, the
    /// tooltip and the menu all have to agree about.
    private var runningChecks: [String: Process] = [:]
    /// Lights running in a process this app did not start, followed until that process exits.
    /// Filled when a re-scan exits `DowntimerApp.alreadyRunningStatus`; see `watchRun(of:)`.
    private var watchedRuns: [String: DispatchSourceProcess] = [:]
    /// Every light with a run in flight, ours or another process's. The icon, the tooltip and
    /// the menu all read this, so a scheduled run a re-scan found is drawn like one we started.
    private var busyLights: Set<String> {
        return Set(runningChecks.keys).union(watchedRuns.keys)
    }
    private var orientation: IconOrientation = .vertical
    private var iconSize: IconSize = AppConfig.defaultIconSize
    private var palette: IndicatorPalette = AppConfig.defaultPalette
    /// The verdicts the icon is currently painting. Stored rather than recomputed because the
    /// animation re-renders the image up to 15 times a second and must not re-read status.json
    /// to do it, and because the 60s poll would otherwise repaint over a running animation.
    private var currentStates: [LightState] = [.unknown, .unknown, .unknown]
    /// Whether the opt-in Git light is on, re-read on every refresh so Settings and a
    /// `defaults write` both take effect without a relaunch.
    private var gitLightEnabled = AppConfig.defaultGitLightEnabled
    /// The Git light setting the Git agent's registration was last made for; nil until launch
    /// registers. `refreshIcon` registers or unregisters the agent when the setting moves away
    /// from it, whether Settings or `defaults write` moved it.
    private var gitAgentApplied: Bool?
    /// The app's own probe of the tools the enabled lights need, taken on every refresh and
    /// every time the status menu opens (`applyProbe`): with `managed_python3` missing no daemon
    /// runs, so nothing else could say setup is incomplete.
    private var toolProbe = ToolProbe.Result.unprobed
    /// The lights waiting to re-run, or re-running, because a Setup step arrived (`applyProbe`).
    private var setupRechecks = SetupRecheck.Queue()
    /// Fires once to start the waiting re-checks; nil while none is scheduled.
    private var setupRecheckTimer: Timer?
    /// The last action chosen from the *Setup* submenu, which its row confirms on the next open.
    private var setupPerformed: SetupSteps.Action?
    private var animationTimer: Timer?
    private var animationFrame = 0
    private var animator: LightAnimator?
    /// Light key to the daemon's own label for it, refreshed on every status read. The
    /// scanning note names the lights still in flight, and it has to name them the way the
    /// rest of the menu does rather than by their internal key.
    private var lightLabels: [String: String] = [:]
    private var baseTooltip = ""
    /// Agents a previous version left in `/Library/LaunchAgents`. Stored from launch so the menu
    /// can name them without re-checking on every open: nothing removes them but a person.
    private var legacyAgents: [String] = []
    // Retained for the process lifetime so reopening Settings is instant and the window is
    // never deallocated while visible.
    private let settingsWindow = SettingsWindow()
    private let aboutWindow = AboutWindow()
    private let updateCheckWindow = UpdateCheckWindow()
    /// The update window's state, kept while the window is closed so a download started there
    /// is still shown when it opens again.
    private lazy var updateCheck = UpdateCheckModel(
        running: BuildIdentity.main,
        look: { [weak self] in
            await self?.updateOffer?.lookAskedFor() ?? .off("the updater is not running")
        },
        install: { [weak self] in
            await self?.updateOffer?.installAsked() ?? .off("the updater is not running")
        },
        restart: { [weak self] in
            self?.updateOffer?.restart() ?? .failed("the updater is not running")
        },
        waitingFor: { [weak self] in UpdateWait.now(labels: self?.lightLabels ?? [:]) }
    )
    private let resolutionWindow = ResolutionWindow()
    private let sideQuestsWindow = SideQuestsWindow()

    /// The experimental updater's state, for a title-bar slot to bind to; idle unless configured.
    private(set) var updateOffer: UpdateOffer?
    /// Copies the updater's `isStaged` into the Resolutions title bar's slot.
    private var stagedWatch: AnyCancellable?
    /// Copies the updater's `handoverOffered` into the same slot.
    private var handoverWatch: AnyCancellable?
    private var checkingWatch: AnyCancellable?
    /// Fingerprints of the findings the menu has already shown, re-read from disk whenever the
    /// menu opens so the per-light badge and the submenu rows cannot disagree within one look.
    private var seenFindings: Set<String> = []
    /// The findings the menu is currently rendering. Stored so "seen" records what was actually on
    /// screen rather than whatever resolutions.json says by the time a submenu is opened.
    private var menuFindings: [Resolution] = []
    /// The operator's ranking table, read once: with the code's rules it marks the expert rows
    /// the menu leaves out while Expert is off, as the Resolutions window does.
    private lazy var ranking: ResolutionRanking? = ResolutionRanking.bundled()
    /// Which light each findings submenu belongs to, so `menuWillOpen` can name it without a
    /// NSMenu subclass or a hijacked `title`. Cleared with the menu, so it cannot grow.
    private var findingsMenuLights: [ObjectIdentifier: String] = [:]
    /// Set while the status item's own menu is open, so a hand-off never quits from under it.
    private var rootMenuOpen = false
    /// Looks for launchd's copy until the hand-off is decided; nil before and after.
    private var handOffTimer: Timer?
    /// The last `.wait` reason logged, so a deferred hand-off logs each change once, not each look.
    private var handOffNote = ""

    /// Fallback poll: the directory watcher covers the daemon's atomic rename, but a timer means
    /// a missed FS event still cannot leave the icon indefinitely wrong.
    private static let pollInterval: TimeInterval = 60

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Off the list loginwindow reopens at login. launchd's menubar agent already starts this
        // app at login, so a reopened copy is always a second one: after the 2026-11-17 restart
        // loginwindow logged `persistentAppPreLaunch ... bundleID:com.github.arubdesu.downtimer`
        // and launched one 29 seconds before launchd's, and both kept an icon.
        NSApp.disableRelaunchOnLogin()
        let config = AppConfig.load()
        orientation = config.iconOrientation
        iconSize = config.iconSize
        palette = config.indicatorPalette
        // One line to stderr: settings resolve across a preference domain, a managed layer and
        // config.json, so which one won is the first thing worth knowing on support. Only a copy
        // started from a shell shows it; launchd and Finder send stderr nowhere.
        FileHandle.standardError.write(
            Data("Downtimer: orientation=\(orientation.rawValue) source=\(AppConfig.source())\n".utf8)
        )
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.imagePosition = .imageOnly
        let menu = NSMenu()
        // The single most important line for legibility. AppKit dims *disabled* items by
        // compositing gray over them, which no attributedTitle color can undo — and every
        // informational row here is disabled because it has no action. Turning off automatic
        // enabling lets those rows render at full contrast while staying unclickable.
        menu.autoenablesItems = false
        menu.delegate = self
        statusItem.menu = menu
        // After the status item exists, since repainting is what the window is asking for.
        resolutionWindow.requestIconRefresh = { [weak self] in self?.refreshIcon() }

        // After the status item exists: a pending update's health check counts this as the menubar
        // coming up.
        let offer = UpdateOffer.live(
            isBusy: { [weak self] in self?.updaterMayNotRestart ?? true },
            log: { [weak self] line in self?.logAgentLine(line) }
        )
        // Before the report: finishing an interrupted install may arm the health check, and the
        // report must answer that arming, not precede it.
        offer.recoverInterruptedInstall()
        offer.ensureWatcherIfPending()
        offer.reportHealthIfPending()
        offer.start()
        updateOffer = offer
        // `$isStaged` publishes on willSet with the new value, and once now with the current one.
        stagedWatch = offer.$isStaged.sink { [weak self] staged in
            MainActor.assumeIsolated { self?.resolutionWindow.stagedUpdate.isStaged = staged }
        }
        handoverWatch = offer.$handoverOffered.sink { [weak self] offered in
            MainActor.assumeIsolated { self?.resolutionWindow.stagedUpdate.handoverOffered = offered }
        }
        resolutionWindow.restartToUpdate = { [weak self] in self?.restartForUpdate() }
        resolutionWindow.handOverForUpdates = { [weak offer] in
            Task { @MainActor in await offer?.handOver() }
        }
        checkingWatch = offer.$isChecking.sink { [weak self] checking in
            MainActor.assumeIsolated { self?.resolutionWindow.stagedUpdate.checking = checking }
        }
        // The application menu's *Check for Updates…* look: it opens the window naming what it
        // found, and the slot keeps its spinner and short answer.
        resolutionWindow.checkForUpdates = { [weak self, weak offer] in
            guard let self, let offer else { return }
            self.resolutionWindow.stagedUpdate.checkNow(
                look: { [weak self] in await self?.lookForUpdates() }, note: { offer.note }
            )
        }

        let menubarStatus = registerAgents()
        seenFindings = SeenFindings.load()
        refresh()
        NotificationCenter.default.addObserver(
            self, selector: #selector(openSettingsFromNotification),
            name: ResolutionWindow.openSettingsRequest, object: nil
        )
        NotificationCenter.default.addObserver(
            self, selector: #selector(openRepositoriesFromNotification(_:)),
            name: ResolutionWindow.openRepositoriesRequest, object: nil
        )
        NotificationCenter.default.addObserver(
            self, selector: #selector(openSideQuests),
            name: ResolutionWindow.openSideQuestsRequest, object: nil
        )
        NotificationCenter.default.addObserver(
            self, selector: #selector(setupChanged(_:)),
            name: SetupModel.changedNotification, object: nil
        )
        startWatchingSupportDirectory()
        refreshTimer = Timer.scheduledTimer(withTimeInterval: Self.pollInterval, repeats: true) { _ in
            Task { @MainActor in self.refresh() }
        }
        let deadline = Date().addingTimeInterval(AgentRegistration.handOffWait)
        decideHandOff(menubarStatus: menubarStatus, deadline: deadline)
    }

    /// Registers the agents the build gate says are due, logs what the system made of it, and
    /// returns the menubar agent's status for the hand-off.
    ///
    /// Gated rather than every launch: each registration starts its job, because every plist
    /// has `RunAtLoad`, so registering unconditionally made a copy opened by hand start
    /// launchd's menubar copy beside itself. `AgentRegistration.plistsToReregister` has the rule.
    ///
    /// Nothing here is fatal. A registration that fails leaves the icon running and the failure
    /// named, which is strictly better than an app that refuses to start because launchd
    /// declined something the person at the keyboard can fix in System Settings.
    private func registerAgents() -> SMAppService.Status {
        let gitEnabled = AppConfig.gitLightEnabled()
        let registration = AgentRegistration.registerAll(gitEnabled: gitEnabled)
        gitAgentApplied = gitEnabled
        logAgentLine("Downtimer: registration: \(registration.summary)")
        // Previous versions installed these to /Library/LaunchAgents, where this app cannot
        // delete them and the package has no script that could. Each blocks registration under
        // its label, so it is named beside the failure it causes and surfaced in the menu.
        let legacy = AgentRegistration.legacyPlistsOnDisk()
        for outcome in registration.outcomes {
            let onDisk = legacy.contains("/Library/LaunchAgents/\(outcome.plistName)")
            let line = AgentRegistration.describe(outcome, legacyOnDisk: onDisk)
            logAgentLine("Downtimer: agent \(line)")
        }
        if let warning = AgentRegistration.legacyWarning(legacy) {
            logAgentLine(warning.trimmingCharacters(in: .newlines))
        }
        legacyAgents = legacy
        let menubar = registration.outcomes.first { $0.label == AgentRegistration.menubarLabel }
        return menubar?.status ?? .notFound
    }

    /// Gives the icon to launchd's copy when this one was opened by hand; see
    /// `AgentRegistration.handOff` for the rule. Called once at launch, then by `handOffTimer`
    /// until something other than `.wait` comes back.
    ///
    /// The timer runs in the default run-loop mode, so it does not fire while a menu is tracking
    /// or an alert is modal; `InUse` says the same thing explicitly rather than relying on that.
    private func decideHandOff(menubarStatus: SMAppService.Status, deadline: Date) {
        let runningAs = ProcessInfo.processInfo.environment["XPC_SERVICE_NAME"]
        let bundleIdentifier = Bundle.main.bundleIdentifier ?? ""
        let copies = AgentRegistration.runningCopies(bundleIdentifier: bundleIdentifier)
        // `.regular` is how `MainMenu` marks a window on screen, and it reverts on the last close.
        let inUse = AgentRegistration.InUse(
            menu: rootMenuOpen,
            window: NSApp.activationPolicy() == .regular,
            checks: !runningChecks.isEmpty,
            updateCheck: updateOffer?.healthCheckInFlight ?? false
        )
        let decision = AgentRegistration.handOff(
            runningAs: runningAs, menubarStatus: menubarStatus, copies: copies,
            ownPid: ProcessInfo.processInfo.processIdentifier, inUse: inUse,
            waitedOut: Date() >= deadline
        )
        switch decision {
        case .wait(let reason):
            if reason != handOffNote {
                handOffNote = reason
                logAgentLine("Downtimer: hand-off: \(reason)")
            }
            guard handOffTimer == nil else { return }
            handOffTimer = Timer.scheduledTimer(
                withTimeInterval: AgentRegistration.handOffPollInterval, repeats: true
            ) { _ in
                Task { @MainActor in
                    self.decideHandOff(menubarStatus: menubarStatus, deadline: deadline)
                }
            }
        case .watch(let reason):
            guard reason != handOffNote else { return }
            handOffNote = reason
            logAgentLine("Downtimer: hand-off: \(reason)")
            // Slower now: launchd's copy is late rather than imminent, and each look is ~0.3 ms.
            handOffTimer?.invalidate()
            handOffTimer = Timer.scheduledTimer(
                withTimeInterval: AgentRegistration.handOffWatchInterval, repeats: true
            ) { _ in
                Task { @MainActor in
                    self.decideHandOff(menubarStatus: menubarStatus, deadline: deadline)
                }
            }
        case .stay(let reason):
            handOffTimer?.invalidate()
            handOffTimer = nil
            logAgentLine("Downtimer: hand-off: this copy stays: \(reason)")
        case .quit(let reason):
            handOffTimer?.invalidate()
            handOffTimer = nil
            logAgentLine("Downtimer: hand-off: this copy quits: \(reason)")
            // Exit 0. This copy is not launchd's, so nothing restarts it either way.
            NSApp.terminate(nil)
        }
    }

    /// What an automatic restart waits for: an open menu, a window in use, or a check this copy
    /// started. A hand-off waits for any open window; `WindowUse` says when this one stops.
    private var updaterMayNotRestart: Bool {
        let window = WindowUse(
            isOpen: NSApp.activationPolicy() == .regular, isFront: NSApp.isActive,
            lastUsed: max(lastInFront, MainMenu.lastWindowShown),
            sinceInput: WindowUse.secondsSinceInput()
        )
        return rootMenuOpen || !runningChecks.isEmpty || window.holdsRestart(now: Date())
    }

    /// When this copy last stopped being the front app.
    private var lastInFront = Date.distantPast

    func applicationDidResignActive(_ notification: Notification) {
        lastInFront = Date()
    }

    /// stderr for a copy run from a terminal, and the unified log for every other launch:
    /// launchd and LaunchServices both point a menubar copy's stderr at `/dev/null` (measured
    /// 2026-10-27 for a copy opened from Finder), so a line written only there leaves no trace.
    /// Read it with `log show --predicate 'subsystem == "com.github.arubdesu.downtimer"'`.
    private func logAgentLine(_ line: String) {
        FileHandle.standardError.write(Data((line + "\n").utf8))
        Self.agentLog.notice("\(line, privacy: .public)")
    }

    func applicationWillTerminate(_ notification: Notification) {
        // A check the menubar started is not in the app's process group (Foundation makes each
        // `Process` a group leader), so quitting would leave it running. SIGTERM reaches its
        // stop handler, which stops its children too.
        for process in runningChecks.values where process.isRunning {
            process.terminate()
        }
        // The re-checks the window and the side quests started, for the same reason.
        RecheckRunner.stopRunning()
        stopWatchingSupportDirectory()
        refreshTimer?.invalidate()
        setupRecheckTimer?.invalidate()
        animationTimer?.invalidate()
        handOffTimer?.invalidate()
    }

    // MARK: - Status plumbing

    private func refresh() {
        refreshIcon()
        // The window reads the same directory this watcher already covers, so it has no reason
        // to make anyone ask for fresh findings. Cheap when it is closed: it returns at once.
        resolutionWindow.refreshIfVisible()
        sideQuestsWindow.refreshIfVisible()
        // git-repos.json is in that directory too. Equally cheap closed, and when open it
        // re-reads only if the file or the skip list moved.
        settingsWindow.refreshIfVisible()
    }

    /// Re-reads status.json and repaints the icon, and nothing else.
    ///
    /// Apart from `refresh` because a re-check calls it from inside the window's own reload,
    /// the moment it has unblocked a light: going through `refresh` would reload the window a
    /// second time in the same pass, and waiting for the watcher or the poll is the delay this
    /// exists to remove.
    private func refreshIcon() {
        gitLightEnabled = AppConfig.gitLightEnabled()
        syncGitAgent()
        applyProbe(ToolProbe.probe(gitEnabled: gitLightEnabled))
        switch StatusStore.load() {
        case .success(let status):
            let stale = StatusStore.isStale(status)
            currentStates = Self.states(from: status, stale: stale)
            baseTooltip = Self.tooltip(for: status, stale: stale)
            // Not cleared when the file later goes stale or unreadable: a slightly old label
            // still names a light better than its key does.
            for light in status.lights { lightLabels[light.key] = light.label }
        case .failure(let error):
            currentStates = [.unknown, .unknown, .unknown]
            baseTooltip = "Downtimer: no status yet (\(error.localizedDescription))"
        }
        renderIcon()
    }

    /// Takes a fresh probe: drops a *Setup* action's confirmation once its step is present, and
    /// queues a re-check of every enabled light a step that just arrived feeds
    /// (`SetupRecheck.arrivals`), so a light run before a tool was installed does not keep that
    /// answer until its agent's next run. MacAdmins Python arriving queues every light, so a new
    /// Mac shows lights without anybody finding *Run all checks*.
    private func applyProbe(_ probe: ToolProbe.Result) {
        let previous = toolProbe
        toolProbe = probe
        setupPerformed = SetupSteps.stillPending(setupPerformed, rows: SetupSteps.rows(probe: probe))
        setupRechecks.settle(busy: busyLights)
        let arrivals = SetupRecheck.arrivals(
            previous: previous, current: probe,
            enabled: AppConfig.enabledLights(gitEnabled: gitLightEnabled)
        )
        guard !arrivals.lights.isEmpty else { return }
        setupRechecks.add(arrivals)
        logAgentLine(
            "Downtimer: setup: \(arrivals.names.joined(separator: ", ")) arrived; re-checking "
                + arrivals.lights.joined(separator: ", ")
        )
        scheduleSetupRechecks(after: SetupRecheck.settleDelay)
    }

    /// One timer for every waiting re-check, so steps that arrive together start one run each.
    private func scheduleSetupRechecks(after delay: TimeInterval) {
        guard setupRecheckTimer == nil else { return }
        setupRecheckTimer = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { _ in
            Task { @MainActor in
                self.setupRecheckTimer = nil
                self.startSetupRechecks()
            }
        }
    }

    /// Starts the waiting re-checks that are due, as *Run all checks* starts a light, and
    /// schedules a look at the rest.
    private func startSetupRechecks() {
        let taken = setupRechecks.take(busy: busyLights, now: Date())
        if !taken.launch.isEmpty {
            runCheck(keys: taken.launch, labels: lightLabels)
        }
        if let retry = taken.retryAfter { scheduleSetupRechecks(after: retry) }
        // A light that failed to start is not running, so its note goes now.
        setupRechecks.settle(busy: busyLights)
        renderIcon()
    }

    /// Registers the Git agent when the light was turned on, and unregisters it when it was
    /// turned off. Registering starts its first run, which waits out its splay; the check the
    /// Setup switch starts at once is the one that draws the square.
    private func syncGitAgent() {
        guard let applied = gitAgentApplied,
              let outcome = AgentRegistration.syncGitAgent(
                  enabled: gitLightEnabled, applied: applied
              )
        else { return }
        gitAgentApplied = gitLightEnabled
        logAgentLine("Downtimer: agent \(AgentRegistration.describe(outcome))")
    }

    /// The single place the status item's image is set. Everything else changes `currentStates`
    /// or the animation frame and calls this, so a repaint can never disagree with a repaint.
    private func renderIcon() {
        let slots = currentSlots
        statusItem.button?.image = StatusIndicatorImage.make(
            slots: slots,
            orientation: orientation,
            size: iconSize,
            palette: palette,
            highlight: currentHighlight()
        )
        let tooltip = Self.setupTooltipLine(toolProbe).map { baseTooltip + "\n" + $0 } ?? baseTooltip
        statusItem.button?.toolTip = scanningNote().map { $0 + "\n" + tooltip } ?? tooltip
        describeStatusItem(slots)
    }

    /// The three positions as drawn now: decision *A setup state may take a shape other than a
    /// square* has the rule, `IndicatorSlot.layout` the code.
    private var currentSlots: [IndicatorSlot] {
        IndicatorSlot.layout(
            states: currentStates, gitEnabled: gitLightEnabled,
            setupIncomplete: toolProbe.drawsTriangle(gitEnabled: gitLightEnabled)
        )
    }

    static func setupTooltipLine(_ probe: ToolProbe.Result) -> String? {
        let missing = probe.missing.map(\.tool.name)
        guard !missing.isEmpty else { return nil }
        return "Setup incomplete: " + missing.joined(separator: ", ") + " missing"
    }

    /// The menu row that runs every light, and its key equivalent. Text elsewhere that tells
    /// somebody to choose it is built from these, so the instruction names the row that exists.
    nonisolated static let runAllChecksTitle = localized("Run all checks")
    nonisolated static let runAllChecksKey = "r"
    /// The row as an instruction reads it: quoted, with its shortcut.
    nonisolated static var runAllChecksMenuLabel: String {
        "\"\(runAllChecksTitle)\" (⌘\(runAllChecksKey.uppercased()))"
    }

    private func scanningNote() -> String? {
        return Self.scanningNote(forKeys: busyLights, labels: lightLabels)
    }

    /// What the menu title, the tooltip preamble and VoiceOver all say while checks run.
    ///
    /// Static and pure because the case worth pinning is the middle of a full scan. The three
    /// lights now run as three processes that finish at wildly different times — git and Apple
    /// in seconds, third-party close to a minute — so a note that still claims all three when
    /// one is left is simply a lie. Named in canonical square order, so the words and the
    /// pulsing squares can be read together.
    static func scanningNote(forKeys keys: Set<String>, labels: [String: String]) -> String? {
        guard !keys.isEmpty else { return nil }
        guard keys != Set(StatusStore.lightOrder) else { return "Checking all three…" }
        // Unknown keys are still worth announcing; they just cannot be placed in square order.
        let ordered = StatusStore.lightOrder.filter { keys.contains($0) }
            + keys.subtracting(StatusStore.lightOrder).sorted()
        let named = ordered.map { labels[$0] ?? $0 }
        guard let last = named.last, named.count > 1 else { return "Checking \(named[0])…" }
        return "Checking " + named.dropLast().joined(separator: ", ") + " and \(last)…"
    }

    private func currentHighlight() -> LightAnimator.Highlight? {
        guard let animator = animator else { return nil }
        guard !Self.reduceMotion else {
            // With motion suppressed the ring is only drawn when it can name one light. A
            // static ring on one of three would imply the other two were idle, and the menu
            // title shows the message for a full run instead.
            guard animator.scanning.count == 1, let index = animator.scanning.first else { return nil }
            return LightAnimator.Highlight(index: index, phase: 1)
        }
        return animator.highlight(frame: animationFrame)
    }

    static var reduceMotion: Bool {
        NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    }

    private func startScanAnimation(indices: [Int]) {
        animationFrame = 0
        animator = LightAnimator(scanning: indices)
        renderIcon()
        guard !Self.reduceMotion else { return }
        // Narrowing the sweep as a light lands re-enters here with a shorter index list, and a
        // second scheduled timer would then advance the frame counter twice as fast forever.
        guard animationTimer == nil else { return }
        animationTimer = Timer.scheduledTimer(
            withTimeInterval: LightAnimator.frameInterval, repeats: true
        ) { _ in
            Task { @MainActor in
                self.animationFrame += 1
                self.renderIcon()
            }
        }
    }

    private func stopScanAnimation() {
        animationTimer?.invalidate()
        animationTimer = nil
        animator = nil
        animationFrame = 0
    }

    /// Brings the flourish in line with what is actually running: starts it with the first
    /// process, narrows it to the survivors as lights land, and stops it only when the last
    /// one exits. Every mutation of `runningChecks` and `watchedRuns` ends here, so the icon can
    /// neither be left pulsing over a finished check nor go still while one is still grinding.
    private func syncScanAnimation() {
        let indices = Self.scanIndices(forKeys: busyLights)
        guard !indices.isEmpty else {
            stopScanAnimation()
            renderIcon()
            return
        }
        startScanAnimation(indices: indices)
    }

    /// Circles are filled by key via StatusStore.ordered, never by array position, and each is
    /// judged on its own evidence.
    ///
    /// Staleness used to be read from the file's single timestamp, so one live agent kept all
    /// three squares looking current: the apple job refreshes `generated_utc` every thirty
    /// minutes, and a git agent that had stopped weeks ago still showed its last green result.
    /// Each light has `checked_utc` precisely because they run apart, and this is what
    /// reads it. A stale light grays alone.
    private static func states(from status: Status, stale: Bool) -> [LightState] {
        // The file itself being unreadable or undated is still a whole-icon answer: with no
        // date to compare against, no square can claim to be current.
        guard !stale else { return [.unknown, .unknown, .unknown] }
        return StatusStore.ordered(status).map { light in
            guard let light else { return .unknown }
            return StatusStore.isStale(light, in: status) ? .unknown : light.state
        }
    }

    /// "3m ago", "4h ago", "2d ago". Falls back to the raw stamp if it will not parse, because
    /// an unparsed timestamp is still information and inventing "unknown" would lose it.
    static func relativeAge(from generatedUTC: String) -> String {
        let formatter = ISO8601DateFormatter()
        guard let written = formatter.date(from: generatedUTC) else { return generatedUTC }
        return relativeAge(seconds: Int(Date().timeIntervalSince(written)))
    }

    /// The same wording for an age that arrives as a number, such as a repo's upstream age, so
    /// the Repositories tab and the menu cannot round the same interval two ways. `nonisolated`
    /// because it is arithmetic on its argument and the table model is not main-actor code.
    nonisolated static func relativeAge(seconds: Int) -> String {
        switch seconds {
        case ..<0: return "just now"
        case ..<90: return "just now"
        case ..<5400: return "\(seconds / 60)m ago"
        case ..<172_800: return "\(seconds / 3600)h ago"
        default: return "\(seconds / 86400)d ago"
        }
    }

    private static func tooltip(for status: Status, stale: Bool) -> String {
        // A light switched off has no line: it states no verdict and draws no square.
        let shown = StatusStore.ordered(status).enumerated().filter { $0.element?.isOff != true }
        var lines = shown.map { index, light -> String in
            guard let light else { return "\(StatusStore.lightOrder[index]): unknown" }
            let age = StatusStore.isStale(light, in: status) ? " (stale)" : ""
            return "\(light.label): \(light.state.spokenDescription)\(age)"
        }
        lines.append("checked \(status.generatedUTC) in \(status.durationSeconds)s")
        if let notRefreshed = status.reportNotRefreshed,
            notRefreshed.isShown(stateLockHeld: StateLock.isHeld(lockPath: StateLock.statusLockPath))
        {
            lines.append(
                notRefreshed.tooltipText(age: relativeAge(from: notRefreshed.reportGeneratedUTC))
            )
        }
        if stale { lines.append("STALE - daemon may not be running") }
        return lines.joined(separator: "\n")
    }

    // MARK: - Filesystem watching

    /// The daemon writes via temp-file + rename, so the inode the app opened is replaced and a
    /// watcher on the file itself would go deaf. Watching the containing directory survives that.
    private func startWatchingSupportDirectory() {
        let directory = StatusStore.supportDirectory
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let descriptor = open(directory.path, O_EVTONLY)
        guard descriptor >= 0 else { return }
        watchedDescriptor = descriptor
        let source = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: descriptor,
            eventMask: [.write, .rename, .delete],
            queue: .main
        )
        source.setEventHandler { [weak self] in
            Task { @MainActor in self?.refreshWhenWritesSettle() }
        }
        source.setCancelHandler { close(descriptor) }
        source.resume()
        directoryWatcher = source
    }

    /// One refresh per burst of writes. A light publishes a dozen artifacts within a minute, and
    /// each atomic replace is a directory event, so refreshing on each one re-read status.json
    /// and redrew the icon a dozen times for one change a person could see.
    private func refreshWhenWritesSettle() {
        pendingRefresh?.cancel()
        let work = DispatchWorkItem { [weak self] in
            Task { @MainActor in self?.refresh() }
        }
        pendingRefresh = work
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.writeSettleDelay, execute: work)
    }

    /// Long enough to cover the artifacts one publish writes back to back, short enough that a
    /// re-check's answer still reaches the icon before anyone looks for it.
    private static let writeSettleDelay: TimeInterval = 1

    private func stopWatchingSupportDirectory() {
        directoryWatcher?.cancel()
        directoryWatcher = nil
        watchedDescriptor = -1
    }

    // MARK: - Menu actions

    /// Every light that is on: the Git light is skipped while it is off, here and in the daemon.
    @objc private func runCheckNow() {
        runCheck(keys: AppConfig.enabledLights(gitEnabled: gitLightEnabled), labels: lightLabels)
    }

    /// Settings → Setup or All Settings wrote a key. Reread the look settings, so a palette,
    /// orientation, icon size or emoji change shows at once; repaint, register or unregister the Git agent if
    /// the light was switched (`refreshIcon`), redraw the open windows without the work of a light
    /// switched off, and start the Git light's first check when it was just turned on, so its
    /// square shows a verdict rather than *never run*.
    @objc private func setupChanged(_ notification: Notification) {
        let config = AppConfig.load()
        orientation = config.iconOrientation
        iconSize = config.iconSize
        palette = config.indicatorPalette
        refreshIcon()
        resolutionWindow.restyle()
        resolutionWindow.refreshIfVisible()
        sideQuestsWindow.refreshIfVisible()
        if notification.userInfo?[SetupModel.gitTurnedOnKey] as? Bool == true {
            runCheck(keys: ["git"], labels: lightLabels)
        }
    }

    /// Re-run one light. Two things make this worth having over the full run:
    ///
    /// - **Consent prompts.** Only the git check reads `~/Documents`, so it is the only one that
    ///   can trigger that TCC dialog. Re-scanning Apple or third-party never touches it.
    /// - **Time.** The daemon's `--only` skips the other two checks outright and
    ///   `merge_with_previous` keeps their prior verdicts, so a partial pass still
    ///   writes a complete status.json and the icon keeps all three squares.
    @objc private func rescanLight(_ sender: NSMenuItem) {
        guard let request = sender.representedObject as? ScanRequest else { return }
        runCheck(
            keys: [request.key], labels: [request.key: request.label],
            checkAnyway: request.checkAnyway
        )
    }

    /// Which squares animate: the ones with a process in flight, in canonical paint order. That
    /// makes the flourish informative rather than decorative — it says which checks are running,
    /// and it narrows to the survivors as the quick lights land ahead of the slow one.
    static func scanIndices(forKeys keys: Set<String>) -> [Int] {
        guard !keys.isEmpty else { return [] }
        // An unrecognized key means the daemon and the app disagree about light names. Over-
        // animating is the safe direction to be wrong in; pulsing one specific wrong square
        // would be a lie about which check is touching the disk.
        guard keys.allSatisfy({ StatusStore.lightOrder.contains($0) }) else {
            return Array(StatusStore.lightOrder.indices)
        }
        // Driven by lightOrder rather than by the set, which has no order of its own: iterating
        // the keys would paint the sweep in whatever sequence hashing happened to produce.
        return StatusStore.lightOrder.indices.filter { keys.contains(StatusStore.lightOrder[$0]) }
    }

    /// Which of the requested lights still need a process started. Pure, because this is the one
    /// rule the concurrency turns on: the same light must never get two processes racing to write
    /// the same verdict, while a *different* light is free to start alongside a running one.
    static func keysToLaunch(requested: [String], running: Set<String>) -> [String] {
        return requested.filter { !running.contains($0) }
    }

    /// The daemon invocation for one light. Every launch is `--only <key>` now, a full scan
    /// included — see `runCheck` for why.
    static func checkArguments(daemonPath: String, key: String, checkAnyway: Bool = false)
        -> [String]
    {
        // --no-splay: a hand-triggered check should not sit sleeping for a random delay.
        // --check-anyway is per process, so it lasts this one run and is stored nowhere.
        return [daemonPath, "--no-splay", "--only", key] + (checkAnyway ? ["--check-anyway"] : [])
    }

    /// Starts one daemon process per requested light, all at once.
    ///
    /// A full scan used to be a single `downtimer.py --no-splay`. That ran apple, git and
    /// thirdparty in series inside one process and wrote status.json once at the very end:
    /// measured at 65.6s of an icon that said nothing, then all three squares at once. Three
    /// `--only` processes cost max(light) rather than sum(light), and — the part anyone actually
    /// notices — each writes status.json as its own light lands, so the squares fill in one by
    /// one instead of after a minute of nothing.
    ///
    /// Its `state_lock` is a *blocking* flock around the read-merge-write, written so the three
    /// scheduled per-check agents (30, 90 and 180 minutes, which do coincide) can overlap
    /// safely, and `merge_with_previous` keeps the lights a given run did not touch.
    /// Each light also holds a non-blocking run lock, so a launch here for a light a scheduled
    /// agent is already running exits `DowntimerApp.alreadyRunningStatus` having done nothing,
    /// and `watchRun(of:)` follows that agent's run instead. The directory watcher then picks
    /// up each intermediate write on its own.
    private func runCheck(keys: [String], labels: [String: String], checkAnyway: Bool = false) {
        let wanted = Self.keysToLaunch(requested: keys, running: busyLights)
        guard !wanted.isEmpty else { return }
        guard let daemonPath = DaemonLocator.resolve() else {
            presentAlert(
                title: localized("Daemon not found"),
                message: localized("""
                    Could not locate downtimer.py in the app bundle or \
                    \(StatusStore.supportDirectory.path)
                    """)
            )
            return
        }
        guard let pythonPath = DaemonLocator.resolvePython() else {
            presentAlert(
                title: localized("Interpreter not found"),
                message: localized("""
                    \(DaemonLocator.pythonPath()) is missing. Install MacAdmins \
                    managed_python3, or set the PythonPath preference in \
                    com.github.arubdesu.downtimer.
                    """)
            )
            return
        }
        var failures: [String] = []
        for key in wanted {
            if let label = labels[key] { lightLabels[key] = label }
            let process = Process()
            process.executableURL = URL(fileURLWithPath: pythonPath)
            process.arguments = Self.checkArguments(
                daemonPath: daemonPath, key: key, checkAnyway: checkAnyway
            )
            // Same seal protection as the --run-checks path; see DowntimerApp.runDaemon.
            var environment = ProcessInfo.processInfo.environment
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            process.environment = environment
            // Fires on a background queue, and every line inside touches main-actor state. The
            // status is read here, before the hop, because a `Process` is not Sendable.
            process.terminationHandler = { [weak self] finished in
                let status = finished.terminationStatus
                Task { @MainActor in
                    guard let self = self else { return }
                    self.runningChecks.removeValue(forKey: key)
                    // Another process holds this light, so this one did nothing: follow that
                    // run rather than reporting a scan that never happened.
                    if status == DowntimerApp.alreadyRunningStatus {
                        self.watchRun(of: key)
                    }
                    // Narrow the flourish first, then repaint from the status.json this process
                    // wrote before exiting. Refreshing per light is the whole feature; the
                    // animation stops only once the set empties, so the slow light keeps pulsing
                    // while the quick ones have already gone green.
                    self.syncScanAnimation()
                    self.refresh()
                }
            }
            do {
                try process.run()
                runningChecks[key] = process
            } catch {
                failures.append("\(labels[key] ?? key): \(error.localizedDescription)")
            }
        }
        // Sync from what actually started rather than from what was asked for, and before the
        // modal: one light failing to launch must neither leave the others unanimated nor strand
        // the flourish over a process that never ran.
        syncScanAnimation()
        if !failures.isEmpty {
            presentAlert(
                title: localized("Could not start check"), message: failures.joined(separator: "\n")
            )
        }
    }

    /// Follows a run of `key` this app did not start, until its process exits.
    ///
    /// Reached when a re-scan exits `DowntimerApp.alreadyRunningStatus`: another process - a
    /// scheduled agent, usually - holds that light's run lock, so the re-scan did nothing. The
    /// light then animates and its rows show the holder's `progress-<light>.json`, as for a run
    /// started here. The holder's pid comes from the lock file it wrote, and a process source
    /// says when it exits, which is after its verdict has been published.
    private func watchRun(of key: String) {
        guard watchedRuns[key] == nil,
            let data = try? Data(contentsOf: RunLock.url(light: key)),
            let pid = RunLock.holderPID(from: data)
        else { return }
        let source = DispatchSource.makeProcessSource(
            identifier: pid, eventMask: .exit, queue: .main
        )
        source.setEventHandler { [weak self] in
            Task { @MainActor in self?.stopWatchingRun(of: key) }
        }
        watchedRuns[key] = source
        source.resume()
        // Gone between the daemon reading the lock and this line: no exit event is coming.
        if kill(pid, 0) != 0 && errno == ESRCH {
            stopWatchingRun(of: key)
        }
    }

    private func stopWatchingRun(of key: String) {
        watchedRuns.removeValue(forKey: key)?.cancel()
        syncScanAnimation()
        refresh()
    }

    /// A row that names a finding has its `OutlineRowKey`, and the window opens on that row;
    /// the bare entry has nothing and opens wherever the window was.
    @objc func openResolutions(_ sender: NSMenuItem?) {
        resolutionWindow.show(selecting: sender?.representedObject as? OutlineRowKey)
        // The window is the same list with room for the reasoning, so reading it counts as having
        // been shown every light. Without this, anyone who works from the window rather than the
        // submenus would show a "new" badge that never cleared.
        recordSeen(lights: StatusStore.lightOrder)
    }

    /// The status menu's and the Resolutions window's way into the wheel. Activated first, as
    /// About is: an accessory app's window otherwise opens behind the frontmost app.
    @objc func openSideQuests() {
        NSApp.activate(ignoringOtherApps: true)
        sideQuestsWindow.show()
    }

    /// *Side Quests…*, under *Resolutions…*. Uncounted: no light waits on what it opens, and a
    /// number beside it would read as work owed. Static with the target injected so a test can
    /// assert it without `NSApp`; `NSMenuItem.target` is weak, so the caller holds the target.
    static func sideQuestsMenuItem(target: AnyObject?) -> NSMenuItem {
        let item = NSMenuItem(
            title: localized("Side Quests…"), action: #selector(openSideQuests), keyEquivalent: ""
        )
        item.target = target
        return item
    }

    /// Marks the given lights' findings as shown and persists that. The only two callers are a
    /// submenu opening and the window opening, which is deliberate: the poll and the directory
    /// watcher fire whether anyone is looking or not, and recording from either would mean
    /// nothing was ever new. `menuFindings` rather than a fresh read, so what is recorded is
    /// what was on screen and not whatever the daemon rewrote in between.
    private func recordSeen(lights: [String]) {
        var seen = seenFindings
        for light in lights {
            seen = SeenFindings.snapshot(afterShowing: light, findings: menuFindings, seen: seen)
        }
        seenFindings = seen
        SeenFindings.save(seen)
    }

    /// The status item is the only affordance this app has, so it says what it is to
    /// VoiceOver as well as to the eye. Without this it reads as an unlabeled button.
    private func describeStatusItem(_ slots: [IndicatorSlot]) {
        // compactMap: each drawn position named, an empty one left out.
        let spoken = zip(StatusStore.lightOrder, slots).compactMap { key, slot -> String? in
            switch slot {
            case .light(let state): return "\(lightLabels[key] ?? key): \(state.spokenDescription)"
            case .setup: return "setup incomplete"
            case .empty: return nil
            }
        }
        var label = "Downtimer — " + spoken.joined(separator: ", ")
        // The flourish is the sighted cue that work is happening; this is its equivalent.
        if let note = scanningNote() {
            label += ", " + note.replacingOccurrences(of: "…", with: "")
        }
        statusItem.button?.setAccessibilityLabel(label)
    }

    /// Also reached from the Resolution window's sidebar, which asks by notification rather
    /// than owning a second Settings window of its own. Always the Dependencies tab: that is
    /// the only thing a dependencies row's *Open Settings…* can mean.
    @objc private func openSettingsFromNotification() {
        settingsWindow.show(tab: .dependencies)
        MainMenu.beginWindowedSession()
    }

    /// Not private: `MainMenu`'s `Settings…` item targets this, which is what makes ⌘,
    /// work while a window is open. Opens on whichever tab was showing last.
    @objc func openSettings() {
        settingsWindow.show()
        MainMenu.beginWindowedSession()
    }

    /// The setup row's *Open Setup…*: always the Setup tab, which lists what is missing.
    @objc func openSetup() {
        settingsWindow.show(tab: .setup)
        MainMenu.beginWindowedSession()
    }

    /// A *Setup* submenu row's action: opens a releases page or copies the command, and
    /// remembers it so the row reads as done the next time the submenu opens. Runs nothing.
    @objc func performSetupAction(_ sender: NSMenuItem) {
        guard let action = (sender.representedObject as? SetupActionBox)?.action else { return }
        SetupSteps.perform(action)
        setupPerformed = action
    }

    /// The Resolution window's git rows: one repo selected, or the whole list.
    @objc private func openRepositoriesFromNotification(_ notification: Notification) {
        let link = RepositoriesLink(userInfo: notification.userInfo)
        guard case .repo(let path) = link else {
            openRepositories()
            return
        }
        settingsWindow.show(tab: .repositories, selecting: path)
        MainMenu.beginWindowedSession()
    }

    /// Not private, for the same reason as `openSettings`: `MainMenu` targets it.
    @objc func openRepositories() {
        settingsWindow.show(tab: .repositories)
        MainMenu.beginWindowedSession()
    }

    /// The status menu's *Settings › Advanced…*: the Setup tab with *Advanced* opened.
    @objc func openAdvanced() {
        settingsWindow.show(tab: .setup, expandingAdvanced: true)
        MainMenu.beginWindowedSession()
    }

    /// The status menu's *Settings › Dependencies…*.
    @objc func openDependencies() {
        settingsWindow.show(tab: .dependencies)
        MainMenu.beginWindowedSession()
    }

    /// *Settings*, one row in the status item's menu with a submenu naming each place in the
    /// window, so any of them is two moves away. *Repositories…* is listed only while the Git
    /// light is on: with it off the tab has nothing it could ever show, so it does not earn a
    /// row. Built here so it can be asserted on with an injected target; `NSMenuItem.target` is
    /// weak, so the caller has to hold whatever it passes.
    static func settingsMenuItems(target: AnyObject?, gitEnabled: Bool) -> [NSMenuItem] {
        let submenu = NSMenu()
        var places: [(String, Selector)] = [
            (localized("Setup…"), #selector(openSetup)),
            (localized("Advanced…"), #selector(openAdvanced)),
            (localized("Dependencies…"), #selector(openDependencies)),
        ]
        if gitEnabled { places.append((localized("Repositories…"), #selector(openRepositories))) }
        for (title, action) in places {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
            item.target = target
            submenu.addItem(item)
        }
        let settings = NSMenuItem(title: localized("Settings"), action: nil, keyEquivalent: "")
        settings.submenu = submenu
        return [settings]
    }

    /// `About Downtimer` and `Help`, for the status item's menu, after the Settings pair. About is
    /// here and not only in the application menu because that menu exists only while a window is
    /// open, and the About window is where the build's fingerprint is read.
    ///
    /// Help is `NSApplication.showHelp(_:)` on `helpTarget`, which the app passes as `NSApp`: it
    /// opens the book `CFBundleHelpBookName` names, which `build.sh` generates into
    /// `Contents/Resources/Downtimer.help`. A build without the book, such as `swift run`, gets
    /// the system's own "Help isn't available" alert. The target is injected so a test checks the
    /// wiring without touching `NSApp`.
    ///
    /// *Report an Issue…* follows Help, as in the application menu's Help menu: most people use
    /// this menu and never open a window, so the bug report form has to be reachable from here.
    static func aboutAndHelpMenuItems(
        target: AnyObject?, helpTarget: AnyObject?, reportTarget: AnyObject? = nil
    ) -> [NSMenuItem] {
        let about = NSMenuItem(
            title: localized("About Downtimer"), action: #selector(showAbout), keyEquivalent: ""
        )
        about.target = target
        let help = NSMenuItem(
            title: localized("Help"), action: #selector(NSApplication.showHelp(_:)),
            keyEquivalent: ""
        )
        help.target = helpTarget
        let report = NSMenuItem(
            title: localized("Report an Issue…"),
            action: #selector(IssueReporter.reportIssue(_:)), keyEquivalent: ""
        )
        // `IssueReporter.shared` here and not as the default: a default argument is evaluated
        // outside the main actor.
        report.target = reportTarget ?? IssueReporter.shared
        return [about, help, report]
    }

    /// The build's local date as one disabled row, for a menu with no status header to put it
    /// beside. The fingerprint is the About window's.
    static func buildInfoMenuItem(
        identity: BuildIdentity, locale: Locale = .current, timeZone: TimeZone = .current
    ) -> NSMenuItem {
        let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        item.attributedTitle = Typography.menuItem(
            identity.menuLine(checked: nil, locale: locale, timeZone: timeZone), secondary: true
        )
        item.isEnabled = false
        return item
    }

    /// The status header: the check's age, then the build's local date, on one line because the
    /// two answer one question, whether what is on screen is current.
    static func statusHeaderTitle(
        age: String, stale: Bool, identity: BuildIdentity, locale: Locale = .current,
        timeZone: TimeZone = .current
    ) -> String {
        identity.menuLine(
            checked: stale ? "Stale — last checked \(age)" : "Checked \(age)", locale: locale,
            timeZone: timeZone
        )
    }

    /// Not private: `MainMenu`'s application-menu item targets this too, so both open one window.
    /// The windowed session first: it activates the app, without which an accessory app's window
    /// opens behind the frontmost app, and gives it the menu bar Cmd-C needs.
    @objc func showAbout() {
        MainMenu.beginWindowedSession()
        aboutWindow.show(
            identity: BuildIdentity.main, icon: NSApp.applicationIconImage, now: Date(),
            updates: updateOffer?.note
        )
    }

    /// *Check for Updates…* in the application menu. Not private: `MainMenu` targets it.
    @objc func checkForUpdates() {
        Task { @MainActor in await lookForUpdates() }
    }

    /// Opens the update window and runs the shared look into it (`UpdateOffer.lookAskedFor`), for
    /// the menu item and the title bar's button alike; returns once the look answered.
    func lookForUpdates() async {
        MainMenu.beginWindowedSession()
        updateCheckWindow.show(updateCheck)
        await updateCheck.look()
    }

    /// The title bar's *Restart to Update*. A restart that cannot happen now opens the update
    /// window, which shows what it waits for or why it failed.
    private func restartForUpdate() {
        updateCheck.restart()
        switch updateCheck.state {
        case .waiting, .failed:
            MainMenu.beginWindowedSession()
            updateCheckWindow.show(updateCheck)
        default: break
        }
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }

    private func presentAlert(title: String, message: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = message
        alert.alertStyle = .warning
        alert.runModal()
    }
}

// MARK: - Menu construction

extension AppDelegate: NSMenuItemValidation {
    /// The application menu is built once, at launch, so *Repositories…* there is hidden here,
    /// on each open, while the Git light is off - the status menu leaves it out the same way.
    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        guard menuItem.action == #selector(openRepositories) else { return true }
        menuItem.isHidden = !Self.repositoriesListed(gitEnabled: gitLightEnabled)
        return !menuItem.isHidden
    }

    /// Whether either menu lists *Repositories…*: only while the Git light is on.
    nonisolated static func repositoriesListed(gitEnabled: Bool) -> Bool { gitEnabled }
}

extension AppDelegate: NSMenuDelegate {
    /// Rows for an agent the system is not running, and for agents a previous install left behind.
    ///
    /// This is the reliability half of moving the plists into the bundle. Under the old
    /// arrangement an agent switched off in Login Items was indistinguishable from one that was
    /// merely slow: the checks stopped, the squares went stale, and the most the menu could say
    /// was that a light had not been seen in a while. `SMAppService.status` names it, so a
    /// stopped agent is reported as stopped rather than inferred from staleness — which is the
    /// same rule the daemon already follows about never calling an unmeasured thing clean.
    private func addAgentWarnings(to menu: NSMenu) {
        let idle = AgentRegistration.notRunning(gitEnabled: gitLightEnabled)
        for agent in idle {
            let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            let blocked = legacyAgents.contains("/Library/LaunchAgents/\(agent.label).plist")
            let light = Self.lightName(forAgentLabel: agent.label)
            let line = agent.status == .requiresApproval
                ? localized("\(light) checks: needs approval in Login Items")
                : blocked
                    ? localized("\(light) checks: blocked by an old agent from a previous install")
                    : localized("\(light) checks: is not registered")
            item.attributedTitle = Typography.menuItem(line)
            item.isEnabled = false
            menu.addItem(item)
        }
        if !legacyAgents.isEmpty {
            let item = NSMenuItem(
                title: "", action: #selector(copyLegacyAgentCleanup), keyEquivalent: ""
            )
            item.attributedTitle = Typography.menuItem(
                localized("""
                    \(legacyAgents.count) old agents still installed — copy removal command
                    """)
            )
            item.target = self
            menu.addItem(item)
        }
        if !idle.isEmpty || !legacyAgents.isEmpty {
            menu.addItem(.separator())
        }
    }

    /// When each light's first footprint comes: never while MacAdmins Python is missing, when the
    /// running check finishes while one of that light's is running (`busy`), by its next
    /// scheduled check when status.json has its last check and its agent plist is in the
    /// bundle, else after its first check.
    static func footprintFirstRecording(
        probe: ToolProbe.Result, status: Status?, now: Date, bundle: Bundle = .main,
        busy: Set<String> = []
    ) -> (String) -> FootprintMenu.FirstRecording {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return { light in
            let checked = status?.lights.first { $0.key == light }?.checkedUTC
                .flatMap { formatter.date(from: $0) }
            return FootprintMenu.firstRecording(
                interpreterMissing: probe.interpreterMissing, checked: checked,
                schedule: FootprintMenu.schedule(
                    plist: FootprintMenu.agentPlist(light: light, bundle: bundle)
                ),
                now: now, running: busy.contains(light)
            )
        }
    }

    /// The menu's first row while there is no status.json: says a check is running when one is.
    static func noStatusTitle(checking: Bool) -> String {
        checking
            ? localized("No status yet — the first check is running")
            : localized("No status yet — run a check")
    }

    /// The lights the *Footprint* submenu lists, in the icon's order: the Git light only when on.
    static func footprintLights(gitEnabled: Bool) -> [(String, String)] {
        // The daemon's LIGHT_LABELs, for a support directory with no status.json yet.
        let labels = [
            "apple": "Apple / OS updates", "git": "Git repos", "thirdparty": "Third-party apps",
        ]
        return StatusStore.lightOrder.filter { $0 != "git" || gitEnabled }.map {
            ($0, labels[$0] ?? $0)
        }
    }

    /// The label's last component, which is the light key, rendered the way the menu names it.
    private static func lightName(forAgentLabel label: String) -> String {
        let key = label.components(separatedBy: ".").last ?? label
        return key == "app" ? "Menubar" : key.capitalized
    }

    /// Puts the `bootout` and `rm` lines on the clipboard. Never runs them: they need `sudo`,
    /// and nothing in this program runs a remediation for anybody.
    @objc private func copyLegacyAgentCleanup() {
        let command = AgentRegistration.legacyCleanupCommand(for: legacyAgents)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(command, forType: .string)
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        // The findings submenus set this object as their delegate only so that opening one is
        // observable; rebuilding them here would replace their rows with the root menu's.
        guard menu === statusItem?.menu else { return }
        menu.autoenablesItems = false
        menu.removeAllItems()
        // Installs happen in Terminal, outside the support folder the watcher covers, so the
        // probe the last refresh cached can be a minute old: the menu, its Setup submenu and
        // the setup bar read a fresh one, and the icon's triangle follows it.
        applyProbe(ToolProbe.probe(gitEnabled: gitLightEnabled))
        renderIcon()
        findingsMenuLights.removeAll()
        // One read of resolutions.json for the whole menu, where the count and each of the three
        // submenus used to parse it separately. The seen store is re-read rather than trusted
        // from memory so deleting the file clears the "new" marks without a relaunch.
        seenFindings = SeenFindings.load()
        // Without a switched-off light's work, as the window lists it.
        let lightsOff = AppConfig.lightsOff(gitEnabled: gitLightEnabled)
        // And without what the Expert switch hides, so *Resolutions… (n)* and each light's
        // submenu count what the window's sidebar and header count.
        menuFindings = ExpertKnowledge.shown(
            ResolutionReport.load()?.withoutLights(lightsOff).resolutions ?? [],
            expert: ExpertKnowledge.isOn(), ranking: ranking
        )
        let loaded = StatusStore.load()
        switch loaded {
        case .success(let status):
            addStatusItems(to: menu, status: status, findings: menuFindings)
        case .failure:
            let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            item.attributedTitle = Typography.menuItem(Self.noStatusTitle(checking: !busyLights.isEmpty))
            item.isEnabled = false
            menu.addItem(item)
            menu.addItem(Self.buildInfoMenuItem(identity: .main))
            // A raw install has no status.json, and it is where the setup row matters most.
            addSetupItems(to: menu, status: nil)
        }
        addAgentWarnings(to: menu)
        if FootprintMenu.enabled() {
            menu.addItem(.separator())
            menu.addItem(FootprintMenu.menuItem(
                document: FootprintMenu.load(),
                lights: Self.footprintLights(gitEnabled: gitLightEnabled),
                first: Self.footprintFirstRecording(
                    probe: toolProbe, status: try? loaded.get(), now: Date(), busy: busyLights
                ),
                setupTarget: self
            ))
        }
        menu.addItem(.separator())

        // First in the action group and named for what it opens. It used to sit third, called
        // "Close These Gaps…", which described the outcome rather than the window and gave no
        // hint that a list existed at all. The count is the real affordance: a number in the
        // menu says there is something to look at without anyone having to open it to find out.
        let resolve = NSMenuItem(
            title: Self.resolutionsTitle(findings: menuFindings, seen: seenFindings),
            action: #selector(openResolutions(_:)),
            keyEquivalent: "g"
        )
        resolve.target = self
        menu.addItem(resolve)
        menu.addItem(Self.sideQuestsMenuItem(target: self))

        // Named "all three" now that each light has its own re-scan row: "Run check now" gave
        // no hint that a cheaper, prompt-free subset was available one level down.
        let runTitle = scanningNote() ?? Self.runAllChecksTitle
        let run = NSMenuItem(
            title: runTitle, action: #selector(runCheckNow), keyEquivalent: Self.runAllChecksKey
        )
        run.target = self
        // Disabled while anything at all is in flight, even one light. The per-light rows in
        // the submenus are the way to start a second check alongside a running one; this row
        // would only ever re-ask for lights it can see are already going.
        run.isEnabled = busyLights.isEmpty
        menu.addItem(run)

        for item in Self.settingsMenuItems(target: self, gitEnabled: gitLightEnabled) {
            menu.addItem(item)
        }

        for item in Self.aboutAndHelpMenuItems(target: self, helpTarget: NSApp) {
            menu.addItem(item)
        }

        menu.addItem(.separator())
        let quitItem = NSMenuItem(
            title: localized("Quit Downtimer"), action: #selector(quit), keyEquivalent: "q"
        )
        quitItem.target = self
        menu.addItem(quitItem)
    }

    /// A light's findings are recorded as seen once its submenu is actually on screen. The root
    /// menu deliberately does not record: it shows a count per light, not the findings, so
    /// marking them read there would burn the notice for a submenu nobody expanded.
    func menuWillOpen(_ menu: NSMenu) {
        if menu === statusItem?.menu { rootMenuOpen = true }
        guard let light = findingsMenuLights[ObjectIdentifier(menu)] else { return }
        recordSeen(lights: [light])
    }

    func menuDidClose(_ menu: NSMenu) {
        if menu === statusItem?.menu { rootMenuOpen = false }
    }

    /// "Resolutions… (3)" for three categories with work, "(3, 1 new)" when one of them has
    /// a finding that arrived since the last look, plain when there is no work. Categories, the
    /// unit the window's header and sidebar count (`ResolutionReport.workCategories`), over the
    /// findings Expert leaves in view (`ExpertKnowledge.shown`, applied where `findings` is
    /// read), so the menu and the window never disagree about how much there is to do. Counting here rather
    /// than in the window means the menu is honest before anything is opened.
    static func resolutionsTitle(findings: [Resolution], seen: Set<String>) -> String {
        let work = ResolutionReport.workCategories(in: findings)
        guard !work.isEmpty else { return "Resolutions…" }
        let actionable = findings.filter { $0.countsAsWork }
        let fresh = ResolutionReport.workCategories(
            in: SeenFindings.newFindings(in: actionable, seen: seen)
        ).count
        guard fresh > 0 else { return "Resolutions… (\(work.count))" }
        return "Resolutions… (\(work.count), \(fresh) new)"
    }

    /// A light's submenu: what there is to fix, not how it was detected.
    ///
    /// This used to dump the light's whole `details` array — twenty-five rows of dependency
    /// confirmations, feed versions and every Mac App Store app that was already current. All of
    /// that is evidence for a verdict nobody is disputing, and it buried the two or three lines
    /// that named actual work. Findings come from resolutions.json, already grouped by light and
    /// already ordered cheapest-first, and the reasoning stays in the Resolution window where
    /// there is room for it.
    private func findingsSubmenu(
        for light: Light, findings allFindings: [Resolution], stale: Bool = false
    ) -> NSMenu {
        let submenu = NSMenu()
        submenu.autoenablesItems = false
        // Delegate and key together are how `menuWillOpen` learns that *this* light was read.
        // Registering it here rather than subclassing NSMenu keeps the submenu a plain menu.
        submenu.delegate = self
        findingsMenuLights[ObjectIdentifier(submenu)] = light.key

        let summary = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        summary.attributedTitle = Typography.menuItem(light.summary)
        summary.isEnabled = false
        submenu.addItem(summary)

        // Per-light age, not the run's. Once one light can be re-scanned alone, the menu header
        // dates the *run*, which after an Apple-only pass reads "just now" while git's verdict
        // is hours old. This is the only row that can tell you that.
        if let checked = light.checkedUTC {
            let age = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            // Says which one is stale, since the square can only say that one of them is: an
            // unknown square with no explanation reads as a bug rather than as a stopped agent.
            let when = Self.relativeAge(from: checked)
            age.attributedTitle = Typography.menuItem(
                stale
                    ? localized("Checked \(when) — stale, so this square shows unknown")
                    : localized("Checked \(when)")
            )
            age.isEnabled = false
            submenu.addItem(age)
        }

        if let recheck = setupRechecks.note(for: light.key) {
            let row = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            row.attributedTitle = Typography.menuItem(Self.setupRecheckLine(recheck))
            row.isEnabled = false
            submenu.addItem(row)
        }

        for line in Self.failureLines(for: light) {
            let row = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            row.attributedTitle = Typography.menuItem(line)
            row.isEnabled = false
            submenu.addItem(row)
        }

        // A source that keeps failing (T8), named where its stale answer is read. Dimmed: it
        // never fails the light, and the light's verdict above already says what that is.
        for line in Self.noticeLines(for: light) {
            let row = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            row.attributedTitle = Typography.menuItem(line, secondary: true)
            row.isEnabled = false
            submenu.addItem(row)
        }

        // The quiet call to action: what adding this light's missing tools would unlock. Dimmed,
        // and only while one is missing, so a complete setup's menu says nothing about it.
        for hint in toolProbe.hints(forLight: light.key) {
            let row = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            row.attributedTitle = Typography.menuItem(hint, secondary: true)
            row.isEnabled = false
            submenu.addItem(row)
        }

        if let superseded = light.verdictSuperseded {
            // Says why the square stopped being solid without claiming the check ran again.
            let retired = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            retired.attributedTitle = Typography.menuItem(superseded.note)
            retired.isEnabled = false
            submenu.addItem(retired)
        }

        let findings = allFindings.filter { $0.light == light.key }
        if findings.isEmpty {
            if light.passed {
                submenu.addItem(.separator())
                let clear = NSMenuItem(title: "", action: nil, keyEquivalent: "")
                clear.attributedTitle = Typography.menuItem(localized("Nothing to fix"))
                clear.isEnabled = false
                submenu.addItem(clear)
            }
        } else {
            submenu.addItem(.separator())
            for item in Self.findingMenuItems(findings, seen: seenFindings, target: self) {
                submenu.addItem(item)
            }
        }

        submenu.addItem(.separator())
        submenu.addItem(rescanItem(for: light))
        if let skipped = Self.lowDataSkips(in: light) {
            submenu.addItem(checkAnywayItem(
                for: light, skipped: skipped, lowPower: Self.lowPowerSkip(in: light)
            ))
        }
        return submenu
    }

    /// Why a failing light is failing, one indented line per reason, named rather than left to
    /// the summary: the summary is one line and truncates, and the reason somebody most needs to
    /// see is the one with no category — nothing in the window closes it, so no amount of
    /// clicking will. The summary is the reasons joined with "; ", so a light failing for one
    /// reason has that reason as its summary, and a line repeating the row above it is dropped
    /// unless it adds the no-finding note.
    ///
    /// A snoozed reason is listed on a passing light too, with when its snooze ends, because a
    /// light passing for a snooze must say so where the pass is read.
    static func noticeLines(for light: Light) -> [String] {
        (light.notices ?? []).map { "Flaky: \($0.text)" }
    }

    static func failureLines(for light: Light, now: Date = Date()) -> [String] {
        guard !light.passed || light.snoozedCount > 0 else { return [] }
        let summary = light.summary.trimmingCharacters(in: .whitespacesAndNewlines)
        // compactMap: nil drops the reason the summary already states word for word.
        return (light.failures ?? []).compactMap { failure in
            if failure.snoozed {
                return "  " + failure.displayText + " — "
                    + SnoozeWording.snoozed(untilUTC: failure.snoozedUntilUTC, now: now)
            }
            let suffix = failure.category.isEmpty ? "  — no finding closes this" : ""
            let text = failure.text.trimmingCharacters(in: .whitespacesAndNewlines)
            if suffix.isEmpty, text == summary { return nil }
            return "  " + failure.displayText + suffix
        }
    }

    /// What follows a light's label on its root menu row: the run in flight, else the new
    /// findings, then how many of its reasons are snoozed. The snoozed count is shown even
    /// while the light runs, since it is the one thing that says a pass is not a clean one.
    static func lightRowSuffix(
        newFindings: Int, progress: String?, snoozed: Int, recheck: String? = nil
    ) -> String {
        var parts: [String] = []
        // A re-check a Setup step started says so ahead of the verdict it is about to replace,
        // which was reached before that step's tool was there.
        if let recheck {
            parts.append(progress.map { "\(recheck), \($0)" } ?? recheck)
        } else if let progress {
            parts.append("checking, \(progress)")
        } else if newFindings > 0 {
            parts.append("\(newFindings) new")
        }
        if snoozed > 0 { parts.append("\(snoozed) snoozed") }
        return parts.map { " — " + $0 }.joined()
    }

    /// One row per finding, blocking findings first, then *Open in Resolutions…*. Static, with the target injected, so a
    /// test can read the rows without `NSApp`.
    ///
    /// Each row has the key of the finding it names, because the report is ordered
    /// cheapest-first with no regard for blocking: a row that opened the window bare landed on
    /// whatever sorted first, often another category's optional work, and the pane beside it
    /// showed that row's command. *Open in Resolutions…* names the light's blocking finding,
    /// else its first, so it too opens on this light rather than on another one.
    static func findingMenuItems(
        _ findings: [Resolution], seen: Set<String>, target: AnyObject?
    ) -> [NSMenuItem] {
        var items: [NSMenuItem] = []
        // Filters rather than `sorted`, which is not stable: the report's cheapest-first order
        // holds within the blocking findings, the snoozed blocking ones and the rest. A snoozed
        // optional finding is not listed: snoozing it was asking for it to be out of the way.
        let ordered = findings.filter(\.failsLightNow)
            + findings.filter { $0.blocksLight && $0.snoozed }
            + findings.filter { !$0.blocksLight && !$0.snoozed }
        for finding in ordered {
            if finding.snoozed {
                items.append(snoozedFindingItem(finding, target: target))
                continue
            }
            let row = NSMenuItem(
                title: "", action: #selector(openResolutions(_:)), keyEquivalent: ""
            )
            // The suffix makes the distinction, not the ink. Dimming the standing
            // findings is the readable half of it, but color alone says nothing to
            // VoiceOver and nothing to anyone who cannot separate two grays.
            let isNew = SeenFindings.isNew(finding, seen: seen)
            let blocking = finding.blocksLight
            // A blocking finding is never dimmed, whether seen or not: it is the work that fails
            // the light. It is marked the way the outline marks it, with ■, and bold, and says
            // so to VoiceOver in words, since neither the glyph nor the weight is read as that.
            let marked = blocking ? "\u{25A0}  " + finding.displayTitle : finding.displayTitle
            row.attributedTitle = Typography.menuItem(
                isNew ? marked + " — new" : marked, secondary: !isNew && !blocking, bold: blocking
            )
            if blocking {
                row.setAccessibilityLabel(
                    finding.displayTitle + (isNew ? ", new" : "") + ", fails this light"
                )
            }
            row.representedObject = OutlineRowKey.finding(
                category: finding.category, title: finding.title
            )
            row.target = target
            items.append(row)
        }
        items.append(.separator())
        let open = NSMenuItem(title: "", action: #selector(openResolutions(_:)), keyEquivalent: "")
        open.attributedTitle = Typography.menuItem(localized("Open in Resolutions…"))
        let preferred = findings.first { $0.failsLightNow } ?? findings.first { !$0.snoozed }
            ?? findings.first
        open.representedObject = preferred.map {
            OutlineRowKey.finding(category: $0.category, title: $0.title)
        }
        open.target = target
        items.append(open)
        return items
    }

    /// A snoozed blocking finding's menu row: listed because the light passes for it, so the
    /// pass is named where it is read, and drawn secondary because it is not asked of anyone now.
    static func snoozedFindingItem(_ finding: Resolution, target: AnyObject?) -> NSMenuItem {
        let row = NSMenuItem(title: "", action: #selector(openResolutions(_:)), keyEquivalent: "")
        let until = SnoozeWording.snoozed(untilUTC: finding.snoozedUntilUTC, now: Date())
        row.attributedTitle = Typography.menuItem(
            finding.displayTitle + " — " + until, secondary: true
        )
        row.setAccessibilityLabel(finding.displayTitle + ", " + until)
        row.representedObject = OutlineRowKey.finding(
            category: finding.category, title: finding.title
        )
        row.target = target
        return row
    }

    /// The granular re-scan row. Disabled only while *this* light has a run in flight, not while
    /// any check at all is running: the lights are three independent processes, each holding
    /// its own run lock, so re-scanning git while third-party grinds away is both safe and the
    /// quickest way to an answer. Disabled rather than hidden, because a row that vanishes
    /// mid-read is worse than one that explains itself.
    private func rescanItem(for light: Light) -> NSMenuItem {
        let item = NSMenuItem(title: "", action: #selector(rescanLight(_:)), keyEquivalent: "")
        let busy = busyLights.contains(light.key)
        let note = busy ? CheckProgress.load(light: light.key)?.note : nil
        item.attributedTitle = Typography.menuItem(
            Self.rescanTitle(label: light.label, busy: busy, progress: note)
        )
        item.representedObject = ScanRequest(key: light.key, label: light.label)
        item.target = self
        item.isEnabled = !busy
        return item
    }

    /// How many checks the light's last run skipped on a low data connection or postponed in
    /// Low Power Mode, from the download gate's `connection` or `power` coverage gap, or nil when
    /// it skipped none: the only time *Check anyway* shows.
    static func lowDataSkips(in light: Light) -> Int? {
        let gap = (light.coverage ?? []).first {
            ($0.tool == "connection" && $0.toolState == "low_data")
                || ($0.tool == "power" && $0.toolState == "low_power")
        }
        guard let gap else { return nil }
        return gap.wouldAddCount ?? 0
    }

    /// Whether the skip was Low Power Mode's, which the *Check anyway* title then names.
    static func lowPowerSkip(in light: Light) -> Bool {
        (light.coverage ?? []).contains { $0.tool == "power" && $0.toolState == "low_power" }
    }

    /// The one-time *Check anyway* row, beside the re-scan row: it starts the same re-scan with
    /// `--check-anyway`, so the skipped checks run once on this connection, downloads included,
    /// and the next scheduled run skips them again. Disabled while the light runs, as re-scan is.
    private func checkAnywayItem(for light: Light, skipped: Int, lowPower: Bool) -> NSMenuItem {
        let item = NSMenuItem(title: "", action: #selector(rescanLight(_:)), keyEquivalent: "")
        item.attributedTitle = Typography.menuItem(
            Self.checkAnywayTitle(skipped: skipped, lowPower: lowPower)
        )
        item.representedObject = ScanRequest(key: light.key, label: light.label, checkAnyway: true)
        item.target = self
        item.isEnabled = !busyLights.contains(light.key)
        return item
    }

    /// Says what it costs: it downloads on the connection the skip was protecting, or does the
    /// work Low Power Mode postponed.
    static func checkAnywayTitle(skipped: Int, lowPower: Bool = false) -> String {
        let checks = skipped == 1 ? "1 skipped check" : "\(skipped) skipped checks"
        let condition = lowPower ? "in Low Power Mode" : "on this low data connection"
        return skipped > 0
            ? "Check anyway — run \(checks) once \(condition)"
            : "Check anyway — run the skipped checks once \(condition)"
    }

    /// Static and pure so the wording is testable without a menu or a running process.
    ///
    /// The count is omitted rather than faked when the daemon has published none: a stage that
    /// has not reported yet is early in a run, and *0 of 0* would read as a stall at the one
    /// moment the operator is most likely to be looking.
    /// The findings submenu's line while a Setup step's re-check waits or runs: the rows under
    /// it are the answer from before the step, and this is what replaces them.
    static func setupRecheckLine(_ note: String) -> String {
        let sentence = note.prefix(1).uppercased() + note.dropFirst()
        return localized("\(sentence): the lines below are from before")
    }

    static func rescanTitle(label: String, busy: Bool, progress: String?) -> String {
        guard busy else { return "Re-scan \(label) only" }
        guard let progress else { return "Checking \(label) now…" }
        return "Checking \(label) now — \(progress)"
    }

    private func addStatusItems(to menu: NSMenu, status: Status, findings: [Resolution]) {
        let stale = StatusStore.isStale(status)
        // Relative, not the raw ISO stamp. "2026-08-28T06:50:50Z" makes a reader do arithmetic
        // to answer the only question they have, which is whether this is recent.
        let age = Self.relativeAge(from: status.generatedUTC)
        let header = NSMenuItem(
            title: Self.statusHeaderTitle(age: age, stale: stale, identity: .main),
            action: nil,
            keyEquivalent: ""
        )
        header.attributedTitle = Typography.menuItem(header.title)
        header.isEnabled = false
        menu.addItem(header)
        // Beside the check's age: lights this fresh over rows an earlier pass wrote are not one
        // answer, and nothing else on screen says the rows are older.
        if let notRefreshed = status.reportNotRefreshed,
            notRefreshed.isShown(stateLockHeld: StateLock.isHeld(lockPath: StateLock.statusLockPath))
        {
            let text = notRefreshed.menuText(
                age: Self.relativeAge(from: notRefreshed.reportGeneratedUTC)
            )
            let line = NSMenuItem(title: text, action: nil, keyEquivalent: "")
            line.attributedTitle = Typography.menuItem(line.title)
            line.isEnabled = false
            menu.addItem(line)
        }
        menu.addItem(.separator())

        for (index, maybeLight) in StatusStore.ordered(status).enumerated() {
            // In the icon's order: the setup row where the triangle is, then the Git light only
            // when it is on.
            if index == 1 { addSetupItems(to: menu, status: status) }
            if StatusStore.lightOrder[index] == "git", !gitLightEnabled { continue }
            guard let light = maybeLight else {
                let missing = NSMenuItem(title: "", action: nil, keyEquivalent: "")
                missing.attributedTitle = Typography.menuVerdict(
                    marker: StatusIndicatorImage.marker(for: .unknown),
                    text: "\(StatusStore.lightOrder[index]) — no result",
                    tint: StatusIndicatorImage.color(
                        for: .unknown, palette: StatusIndicatorImage.effectivePalette(palette)
                    )
                )
                missing.isEnabled = false
                menu.addItem(missing)
                continue
            }
            // The menu row must show what the square shows, or the two disagree about the same
            // light: a stale agent's last verdict is not a verdict either place.
            let stale = StatusStore.isStale(light, in: status)
            let state: LightState = stale ? .unknown : light.state
            let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            // The count belongs on the row that is visible without navigating: the point is to
            // know whether a submenu is worth opening before opening it.
            let new = SeenFindings.newFindings(
                in: findings.filter { $0.light == light.key && !$0.snoozed }, seen: seenFindings
            ).count
            // While this light runs - started here, or found by a re-scan - the row says how much
            // of it is left.
            // The badge is a count of findings and the progress is a count of work, so they
            // are never both useful at once: a run in flight has not produced its findings yet.
            let working = busyLights.contains(light.key)
                ? CheckProgress.load(light: light.key)?.note : nil
            let suffix = Self.lightRowSuffix(
                newFindings: new, progress: working, snoozed: light.snoozedCount,
                recheck: setupRechecks.note(for: light.key)
            )
            item.attributedTitle = Typography.menuVerdict(
                marker: StatusIndicatorImage.marker(for: state),
                text: "\(light.label)\(suffix)",
                tint: StatusIndicatorImage.color(
                    for: state, palette: StatusIndicatorImage.effectivePalette(palette)
                )
            )
            item.submenu = findingsSubmenu(for: light, findings: findings, stale: stale)
            menu.addItem(item)
        }
    }

    /// The *Setup* row and, under it, the setup bar while a milestone is not filled.
    private func addSetupItems(to menu: NSMenu, status: Status?) {
        if let setupRow = Self.setupMenuItem(
            probe: toolProbe, target: self, performed: setupPerformed
        ) {
            menu.addItem(setupRow)
        }
        let progress = SetupProgress.state(
            probe: toolProbe, gitEnabled: gitLightEnabled, gitHasRun: Self.gitHasRun(status)
        )
        if let bar = Self.setupBarMenuItem(progress) { menu.addItem(bar) }
    }

    /// Whether the Git light has a measured verdict to show: present, not switched off, and
    /// checked at least once. Its notch on the setup bar stays outlined until then.
    static func gitHasRun(_ status: Status?) -> Bool {
        guard let git = status?.lights.first(where: { $0.key == "git" }) else { return false }
        return !git.isOff && git.checkedUTC != nil
    }

    /// The setup bar as a menu row, nil once all five milestones are filled.
    static func setupBarMenuItem(_ progress: SetupProgress.State) -> NSMenuItem? {
        guard !progress.isComplete else { return nil }
        let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        item.view = SetupProgress.menuView(for: progress)
        item.isEnabled = false
        return item
    }

    /// The menu's row for the setup triangle, with a submenu naming each missing step in setup's
    /// order (`SetupSteps.rows`), short enough to scan and never wider than a menu: the step's
    /// numbered title (`Row.title`, no path), at most one short dimmed line (`Row.menuNote`:
    /// what it waits on, or that it can be done while the Command Line Tools install), then an
    /// enabled row per action by its short label (`Action.menuTitle`, never the command). A step
    /// already present has no rows. A waiting action (`Row.waitingAction`) is left out here and
    /// shown disabled in Settings → Setup. `performed`, the last action chosen from this
    /// submenu, reads as its short confirmation the next time the submenu opens, while its step
    /// is still missing (`SetupSteps.stillPending`). Nil when nothing is missing. Static, with
    /// the target injected, so a test can read the rows without `NSApp`.
    static func setupMenuItem(
        probe: ToolProbe.Result, target: AnyObject?, performed: SetupSteps.Action? = nil,
        installCommand: String? = SetupSteps.pythonInstallCommand
    ) -> NSMenuItem? {
        let rows = SetupSteps.rows(probe: probe, installCommand: installCommand)
        let missing = rows.filter { !$0.isPresent }
        guard !missing.isEmpty else { return nil }
        let performed = SetupSteps.stillPending(performed, rows: rows)
        let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        item.attributedTitle = Typography.menuVerdict(
            marker: StatusIndicatorImage.setupMarker,
            text: localized("Setup — \(missing.count) tools to add"),
            tint: .labelColor
        )
        let submenu = NSMenu()
        submenu.autoenablesItems = false
        for (index, step) in missing.enumerated() {
            if index > 0 { submenu.addItem(.separator()) }
            let row = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            row.attributedTitle = Typography.menuItem(step.title)
            row.isEnabled = false
            submenu.addItem(row)
            if let note = step.menuNote {
                let line = NSMenuItem(title: "", action: nil, keyEquivalent: "")
                line.attributedTitle = Typography.menuItem("  " + note, secondary: true)
                line.isEnabled = false
                submenu.addItem(line)
            }
            for action in step.actions {
                let act = NSMenuItem(title: "", action: nil, keyEquivalent: "")
                let text = action == performed ? action.menuConfirmation : action.menuTitle
                act.attributedTitle = Typography.menuItem("  " + text)
                act.action = #selector(performSetupAction(_:))
                act.target = target
                act.representedObject = SetupActionBox(action)
                act.isEnabled = true
                submenu.addItem(act)
            }
        }
        submenu.addItem(.separator())
        let open = NSMenuItem(
            title: localized("Open Setup…"), action: #selector(openSetup), keyEquivalent: ""
        )
        open.target = target
        submenu.addItem(open)
        item.submenu = submenu
        return item
    }
}
