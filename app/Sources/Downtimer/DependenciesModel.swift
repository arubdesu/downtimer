import AppKit

/// What the Settings → Dependencies tab does, kept out of the view so it can be asserted.
///
/// Only `tool_paths` is editable here. Those are the settings somebody changes because a machine
/// is arranged differently, and each one has an answer the daemon can give immediately: the path
/// either passes the version floor and the signature pin or it does not, and `dependencies.py`
/// is what knows. Re-running it after a write is what makes the field trustworthy rather than
/// hopeful. Writes go through `UserDefaults.standard`, whose domain is the app's bundle
/// identifier: the store `defaults` edits, with any managed layer still merged on read.
@MainActor
final class DependenciesModel: ObservableObject {
    /// Everything the tab reaches outside itself, so a test can build it from fixtures.
    struct Environment {
        var loadManifest: () -> DependencyManifestLoad = { DependencyManifest.load() }
        var defaults: PreferenceStore = UserDefaults.standard
        var orientationLine: () -> String = {
            AppConfig.load().iconOrientation.rawValue + " (\(AppConfig.source()))"
        }
        var askDaemon: (_ path: String, _ name: String) async -> (accepted: Bool, reason: String)? = {
            await DependenciesModel.askDaemon(about: $0, named: $1)
        }
        var runPreflight: @MainActor (
            _ finished: @escaping @MainActor (_ exitStatus: Int32) -> Void
        ) -> Preflight = DependenciesModel.runPreflight
        var choosePath: @MainActor (_ key: String) -> String? = DependenciesModel.choosePath
        var settingsFileURL: @MainActor () -> URL? = DependenciesModel.settingsFileURL
        /// Asks the daemon to fetch a candidate nvm mirror's index; nil when it cannot be asked.
        var verifyMirror: NodeMirrorModel.Verifier = {
            await DependenciesModel.askDaemon(aboutMirror: $0)
        }
        /// The bundled tasks document, where the git row's advice opens its walkthrough.
        var walkthroughDocument: () -> String? = { Walkthrough.bundledDocument() }
        /// config.json, read for `essentials_settings` when the domain does not set it.
        var configURL: URL = AppConfig.configURL
        /// Where the mirror's credential is kept; a test hands in a fake, never the keychain.
        var mirrorCredentials: MirrorCredentialStore = KeychainMirrorCredential()
        /// The recipe repos AutoPkg can search, as Setup reads them.
        var addedRecipeRepos: () -> Set<String> = {
            ToolProbe.addedRecipeRepos(ToolProbe.Environment())
        }
    }

    /// Whether the re-run of `dependencies.py` after a write could be started.
    enum Preflight: Equatable {
        case started
        case unavailable
        case failed(String)
    }

    /// What a field's contents should do to the preference domain.
    enum Persistence: Equatable {
        case store
        case remove
        case refuse(String)
    }

    /// Why there is no table when there is none: missing, unreadable and another schema each
    /// say so in their own words.
    @Published private(set) var load: DependencyManifestLoad = .missing
    var manifest: DependencyManifest? { load.manifest }
    @Published private(set) var orientationLine = ""
    /// Paths are frozen until somebody asks to edit them. A settings window that opens with a
    /// live text field containing the path to the interpreter the daemon runs is one keystroke from
    /// breaking the thing it configures, and the field had focus on open - so the first
    /// keypress landed in it. Locked is the resting state; `Edit Paths` is the deliberate act.
    @Published private(set) var unlocked = false
    /// What each path field shows, keyed by preference key.
    @Published var drafts: [String: String] = [:]
    @Published private(set) var status = ""
    /// Read on reload rather than on every redraw: finding it flushes cfprefsd.
    @Published private(set) var settingsFile: URL?
    /// Read on reload: the recipe repos AutoPkg can search, for `recipeRepoReminder(for:)`.
    @Published private(set) var addedRecipeRepos: Set<String> = []
    /// What each field contained before the current edit, so a refused value can be put back rather
    /// than left on screen looking saved.
    private var lastGood: [String: String] = [:]
    /// The key whose candidate is being verified, and the candidate, so a second commit cannot
    /// start a second process racing the first to decide what the preference should say.
    private var verifying: (key: String, path: String)?
    /// Commits made while `verifying` was set, checked one at a time after it in the order they
    /// were made, one per key. Refusing them instead lost the field committed by *Done Editing*
    /// while another was being checked: the reload after the first check replaced its draft.
    private var queued: [(key: String, path: String)] = []
    /// Bumped by every write that takes effect, and captured by each daemon check when it starts.
    /// An answer lands only if no write happened since: a Reset made while a path was still being
    /// checked must not be undone by that check's answer arriving afterwards.
    private var writeGeneration = 0
    private var preflightRunning = false
    /// The latest write made while a run was going, which needs one more run after it.
    private var pendingRerun: (key: String, path: String)?
    /// The field that had focus, so leaving it commits what was typed there. An edit that saved
    /// only on Return was discarded by clicking *Done Editing* or the next field, which looked
    /// saved until the next rebuild put the old value back.
    private var focusedKey: String?
    private let environment: Environment
    private lazy var walkthroughs: String? = environment.walkthroughDocument()
    /// The nvm mirror field, over the same preference domain and asking the same daemon.
    let mirror: NodeMirrorModel

    /// How long to wait for the daemon's answer about one path. Long enough for a signature
    /// check that has to reach a network, short enough that a wedged child does not leave the
    /// field looking like it is still thinking.
    nonisolated static let verifyTimeout: TimeInterval = 20

    init(environment: Environment = Environment()) {
        self.environment = environment
        mirror = NodeMirrorModel(
            defaults: environment.defaults, verify: environment.verifyMirror,
            credentials: environment.mirrorCredentials,
            fixedByEssentials: {
                EssentialsModel.fixes(
                    NodeMirrorModel.preferenceKey, defaults: environment.defaults,
                    keys: environment.loadManifest().manifest?.essentialsKeys,
                    configURL: environment.configURL
                )
            }
        )
        reload()
    }

    /// The note in `docs/common-downtime-tasks.md` for a Mac whose git resolves to the shim.
    static let gitShimWalkthroughKey = "git-without-shim"
    static let gitPreferenceKey = "GitPath"

    /// Advice for the git row while git resolves to the `/usr/bin` shim, nil otherwise: a Mac
    /// with Xcode and without the Command Line Tools, or a `GitPath` naming the shim.
    ///
    /// Advice and never a failure: the shim works, so nothing here fails a light or reads as a
    /// blocking state. A light fails only for something with a known resolution, and a slower git
    /// that answers correctly is not that.
    func shimAdvice(for tool: DependencyTool) -> String? {
        guard tool.preferenceKey == Self.gitPreferenceKey,
              ToolProbe.shims.contains(tool.resolvedPath) else { return nil }
        return localized("""
            Every git call through the /usr/bin/git shim pays its lookup as well: 40.5ms against \
            21.2ms measured. With the Command Line Tools installed, downtimer uses their git at \
            /Library/Developer/CommandLineTools/usr/bin/git on its own. The shim works, so \
            nothing fails while it is used.
            """)
    }

    /// The git row's walkthrough as the Resolutions window's (i) shows it, nil when the bundle
    /// does not include the document or the document lacks the key.
    var gitShimWalkthrough: String? {
        guard let document = walkthroughs,
              let section = Walkthrough.section(key: Self.gitShimWalkthroughKey, in: document)
        else { return nil }
        return Walkthrough.readable(section)
    }

    var gitShimWalkthroughUnavailableReason: String {
        Walkthrough.unavailableReason(
            key: Self.gitShimWalkthroughKey, documentLoaded: walkthroughs != nil
        )
    }

    /// Re-reads the manifest and puts every field back to what the daemon resolved. The status
    /// line is cleared with it, because it described the table being replaced.
    func reload() {
        load = environment.loadManifest()
        orientationLine = environment.orientationLine()
        let paths = Dictionary(
            (manifest?.tools ?? []).map { ($0.preferenceKey, $0.resolvedPath) },
            uniquingKeysWith: { first, _ in first }
        )
        drafts = paths
        // A path still being checked, or waiting to be, stays on screen until it is answered.
        for pending in queued + [verifying].compactMap({ $0 }) {
            drafts[pending.key] = pending.path
        }
        lastGood = paths
        status = ""
        settingsFile = environment.settingsFileURL()
        addedRecipeRepos = environment.addedRecipeRepos()
    }

    /// A reminder under autopkg's and managed_python3's rows while AutoPkg is installed and the
    /// recipe repo whose recipe checks that tool is not added (`ToolProbe.recipeRepoFor`), with
    /// Setup's command; nil otherwise. Without the repo, the tool is not checked against its
    /// recipe.
    func recipeRepoReminder(for tool: DependencyTool) -> String? {
        guard let repo = ToolProbe.recipeRepoFor[tool.name], !addedRecipeRepos.contains(repo),
              manifest?.tools.first(where: { $0.name == "autopkg" })?.present == true
        else { return nil }
        return localized("""
            The \(repo) recipe repo is not added, so nothing checks \(tool.name) against its \
            recipe. Add it in Terminal: \(SetupSteps.recipeReposCommand)
            """)
    }

    /// A window session starts locked, over the latest dependencies.json. The window calls this
    /// each time it is shown. It is not part of `reload()`, which also runs after a check
    /// finishes, while somebody may still be editing.
    func beginSession() {
        unlocked = false
        reload()
        mirror.beginSession()
    }

    func isManaged(_ tool: DependencyTool) -> Bool {
        environment.defaults.objectIsForced(forKey: tool.preferenceKey)
    }

    /// A key a configuration profile forces is locked whatever the toggle says. Writing it would
    /// succeed and change nothing, because CFPreferences resolves the managed layer first.
    func isEditable(_ tool: DependencyTool) -> Bool { unlocked && !isManaged(tool) }

    func canReset(_ tool: DependencyTool) -> Bool { isEditable(tool) && tool.pathOverridden }

    /// Unlocks the fields, or locks them again. Locking first commits the field being edited,
    /// so *Done Editing* is never the click that throws a typed path away.
    func toggleEditing() {
        // Cleared before the commit, so a refusal or "Checking…" the commit writes is what shows.
        status = ""
        if unlocked, let key = focusedKey {
            commitIfChanged(key)
        }
        focusedKey = nil
        unlocked.toggle()
    }

    /// The key of the field that should take focus after unlocking: somebody who pressed the
    /// button meant to type, and making them tab there is friction for no safety.
    var firstEditableKey: String? {
        manifest?.tools.first(where: isEditable)?.preferenceKey
    }

    /// Called as focus moves between fields. Leaving one commits it if it was changed.
    func focusMoved(to key: String?) {
        if let previous = focusedKey, previous != key {
            commitIfChanged(previous)
        }
        focusedKey = key
    }

    /// Return in a field. Commits even when unchanged, which re-verifies the current path.
    func commit(_ key: String) {
        let path = (drafts[key] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        write(path: path, forKey: key)
    }

    private func commitIfChanged(_ key: String) {
        let path = (drafts[key] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard path != lastGood[key], verifying?.path != path,
              !queued.contains(where: { $0.key == key && $0.path == path })
        else { return }
        write(path: path, forKey: key)
    }

    func choose(_ key: String) {
        guard let chosen = environment.choosePath(key) else { return }
        drafts[key] = chosen
        write(path: chosen, forKey: key)
    }

    func reset(_ key: String) {
        write(path: "", forKey: key)
    }

    /// Why this path cannot be saved, or nil when it can. Empty is valid: it means "no override".
    ///
    /// Filesystem facts only. Whether a path is *acceptable* - the version floor and the
    /// signature pin - is the daemon's answer and comes after, from `dependencies.py`. What this
    /// catches is the typo: a path nothing is at, a directory chosen by mistake, a file nobody
    /// can execute. `nonisolated` because it is pure and callable from a test without a hop.
    nonisolated static func rejection(for path: String) -> String? {
        if path.isEmpty { return nil }
        if !path.hasPrefix("/") {
            return "needs an absolute path, starting with /"
        }
        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory) else {
            return "nothing exists at that path"
        }
        if isDirectory.boolValue {
            return "that is a folder, not an executable"
        }
        guard FileManager.default.isExecutableFile(atPath: path) else {
            return "that file is not executable"
        }
        return nil
    }

    /// The order of the two gates, and the one case where a missing verifier still permits a write.
    ///
    /// The first version wrote the preference and then re-ran the preflight, so a path failing
    /// its signature pin or version floor was already live, and every scheduled run until
    /// somebody noticed used it. Verification that can only report on what is already in effect
    /// is not a gate. An empty path removes the key rather than storing an empty string, because
    /// the daemon treats an empty override as none and a stored blank is an override nobody sees.
    ///
    /// `verifierRefusal` is nil both when the daemon accepted the candidate and when it could not
    /// be asked at all - no interpreter, no script. Those are the same answer here on purpose:
    /// refusing to save because the checker is absent would leave a development tree unable to set
    /// a path at all, and the preflight afterwards still reports what it finds.
    nonisolated static func persistence(
        for path: String, rejection: String?, verifierRefusal: String?
    ) -> Persistence {
        if let reason = rejection {
            return .refuse("\(reason): \(path)")
        }
        if path.isEmpty {
            return .remove
        }
        if let reason = verifierRefusal {
            return .refuse("the daemon refuses it: \(reason)")
        }
        return .store
    }

    private func write(path: String, forKey key: String) {
        let rejection = Self.rejection(for: path)
        // The cheap gate answers on the spot: a typo deserves an immediate reason, not a
        // spinner. Only a path that survives it is worth starting a process for.
        if rejection != nil || path.isEmpty {
            if rejection == nil {
                // A Reset takes effect now, so it supersedes any check still in flight, and any
                // commit to the same field still waiting for one.
                writeGeneration += 1
                verifying = nil
                queued.removeAll { $0.key == key }
            }
            apply(Self.persistence(for: path, rejection: rejection, verifierRefusal: nil),
                  path: path, forKey: key)
            checkNextQueued()
            return
        }
        if let current = verifying {
            queued.removeAll { $0.key == key }
            queued.append((key, path))
            status = "Checking \(current.path) with the daemon; \(key) is checked after it…"
            return
        }
        guard let name = manifest?.tools.first(where: { $0.preferenceKey == key })?.name else {
            apply(.store, path: path, forKey: key)
            return
        }
        status = "Checking \(path) with the daemon…"
        verifying = (key, path)
        writeGeneration += 1
        let generation = writeGeneration
        let ask = environment.askDaemon
        Task { [weak self] in
            let answer = await ask(path, name)
            guard let self, generation == self.writeGeneration else { return }
            self.verifying = nil
            // nil covers both "the daemon accepted it" and "the daemon could not be asked",
            // which are the same answer here: see `persistence`.
            let refusal = (answer?.accepted == false) ? answer?.reason : nil
            self.apply(
                Self.persistence(for: path, rejection: nil, verifierRefusal: refusal),
                path: path, forKey: key
            )
            self.checkNextQueued()
        }
    }

    /// Starts the oldest waiting commit once nothing is being checked.
    private func checkNextQueued() {
        guard verifying == nil, !queued.isEmpty else { return }
        let next = queued.removeFirst()
        write(path: next.path, forKey: next.key)
    }

    /// The write itself, once something has decided: the only place the domain is touched.
    private func apply(_ decision: Persistence, path: String, forKey key: String) {
        switch decision {
        case .refuse(let reason):
            status = "Not saved - \(reason)"
            drafts[key] = lastGood[key] ?? ""
            return
        case .remove:
            environment.defaults.removeObject(forKey: key)
        case .store:
            environment.defaults.set(path, forKey: key)
        }
        lastGood[key] = path
        drafts[key] = path
        rerunPreflight(after: key, path: path)
    }

    /// Re-runs `dependencies.py`, then rebuilds from the manifest it wrote. Rebuilt rather than
    /// patched: the manifest is the source for every column in the table, and half-updating it
    /// is how the two disagree.
    ///
    /// A write while a run is going may have landed after that run read the preferences, so it
    /// is not dropped: it is recorded, and one more run starts when the active one finishes.
    /// Writes during that wait coalesce into the same run, because each run reads every key.
    private func rerunPreflight(after key: String, path: String) {
        guard !preflightRunning else {
            pendingRerun = (key, path)
            status = "Saved \(key). Re-checking dependencies once the check already running "
                + "finishes…"
            return
        }
        // Read again, not taken from the table: an earlier run in the chain may have published
        // since the table was built, and this run is judged against what it starts from.
        let before = environment.loadManifest().manifest
        let started = environment.runPreflight { [weak self] exitStatus in
            self?.preflightFinished(before: before, exitStatus: exitStatus)
        }
        switch started {
        case .started:
            preflightRunning = true
            status = path.isEmpty
                ? "Cleared \(key). Re-checking dependencies…"
                : "Saved \(key). Re-checking dependencies…"
        case .unavailable:
            status = "Saved. Cannot re-verify: the daemon or its interpreter is not where this "
                + "app can find it."
        case .failed(let reason):
            status = "Saved, but the dependency check would not start: " + reason
        }
    }

    /// The table is rebuilt and the run reported only once no write is waiting, so the status
    /// line never says the check re-ran while the latest write is still unmeasured.
    private func preflightFinished(before: DependencyManifest?, exitStatus: Int32) {
        preflightRunning = false
        if let pending = pendingRerun {
            pendingRerun = nil
            rerunPreflight(after: pending.key, path: pending.path)
            if preflightRunning { return }
            // It would not start; the table is still worth rebuilding, and the reason stays.
            let reason = status
            reload()
            status = reason
            return
        }
        reload()
        status = Self.preflightOutcome(before: before, after: load, exitStatus: exitStatus)
    }

    /// What the status line says once the last run is over. A run is reported as re-run only
    /// when it exited 0 and a manifest other than the one it started from is loaded: a non-zero
    /// exit is `--publish` saying it wrote nothing, the same publication means it was kept, and
    /// no manifest at all is a table that cannot be shown, none of which is the save's result.
    nonisolated static func preflightOutcome(
        before: DependencyManifest?, after: DependencyManifestLoad, exitStatus: Int32
    ) -> String {
        if exitStatus != 0 {
            return "The dependency check exited with status \(exitStatus) and did not update "
                + "dependencies.json, so nothing shown here is its result."
        }
        guard let manifest = after.manifest else {
            return "The dependency check finished, but its result cannot be shown. "
                + (after.message ?? "")
        }
        if let before, manifest.isSamePublication(as: before) {
            return "The dependency check finished but did not update dependencies.json, so the "
                + "table above is from before the save."
        }
        return "Dependency check re-run. The table above is its result; a refused "
            + "path says why in its own row."
    }

    // MARK: - The world outside, as the app reaches it

    /// Asking the daemon rather than checking the file here: whether a path is acceptable is a
    /// version floor *and* a signature pin, both of which live in `dependencies.py`, and a
    /// second implementation in Swift would be a second answer to the same question.
    static func runPreflight(
        _ finished: @escaping @MainActor (_ exitStatus: Int32) -> Void
    ) -> Preflight {
        guard let script = DaemonLocator.resolveDependencies(),
              let python = DaemonLocator.resolvePython()
        else {
            return .unavailable
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        // `--publish` measures the configured paths and rewrites dependencies.json. The bare
        // preflight checks the defaults and writes nothing, so the reload after it would show
        // the manifest from before the save.
        process.arguments = [script, "--publish"]
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = environment
        process.terminationHandler = { process in
            let exitStatus = process.terminationStatus
            Task { @MainActor in finished(exitStatus) }
        }
        do {
            try process.run()
            return .started
        } catch {
            return .failed(error.localizedDescription)
        }
    }

    static func choosePath(_ key: String) -> String? {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.treatsFilePackagesAsDirectories = true
        // The tools live in /usr/local/bin and /usr/bin, which the panel hides by default.
        panel.showsHiddenFiles = true
        panel.message = "Choose the executable for \(key.replacingOccurrences(of: "Path", with: ""))"
        guard panel.runModal() == .OK else { return nil }
        return panel.url?.path
    }

    /// The preference domain's backing file, or nil when nothing local has been written.
    ///
    /// `CFPreferencesAppSynchronize` first: cfprefsd serves the domain from memory and may not
    /// have flushed a value set seconds ago, so revealing without it can highlight a file that
    /// does not mention the change somebody just made - or no file at all.
    static func settingsFileURL() -> URL? {
        CFPreferencesAppSynchronize(kCFPreferencesCurrentApplication)
        let domain = DependencyManifest.load().manifest?.preferencesDomain
            ?? Bundle.main.bundleIdentifier
            ?? "com.github.arubdesu.downtimer"
        let url = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Preferences/\(domain).plist")
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    /// Opens the folder rather than selecting one file inside it: somebody opening this is after
    /// the folder's contents, and highlighting one report implied it was the point.
    func revealSupportFolder() {
        NSWorkspace.shared.open(StatusStore.supportDirectory)
    }

    func revealSettingsFile() {
        guard let url = environment.settingsFileURL() else { return }
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }

    /// Asks the daemon whether it would accept this path, without configuring it.
    ///
    /// Off the main actor, and bounded. It runs a process, reads its output and waits for it to
    /// exit; doing that inline froze the window for as long as the check took - 0.12s when the
    /// signature evaluates locally, and unbounded when it does not, because trust evaluation
    /// can reach the network.
    ///
    /// Nil when the question cannot be asked at all - no script, no interpreter, or no answer
    /// inside the timeout - in which case the write goes ahead and the preflight afterwards
    /// reports as it always did.
    nonisolated static func askDaemon(
        about path: String, named name: String, timeout: TimeInterval = verifyTimeout
    ) async -> (accepted: Bool, reason: String)? {
        await askDaemon(arguments: ["--verify", name, path], input: nil, timeout: timeout)
    }

    /// Asks the daemon to fetch a candidate nvm mirror's index, the mirror on standard input:
    /// on the command line any process listing would show the token it may include. The daemon
    /// answers redacted; fetching stays the daemon's, which already does it for the light.
    nonisolated static func askDaemon(
        aboutMirror mirror: String, timeout: TimeInterval = verifyTimeout
    ) async -> (accepted: Bool, reason: String)? {
        await askDaemon(arguments: ["--verify-mirror"], input: mirror + "\n", timeout: timeout)
    }

    /// `dependencies.py` with `arguments`, `input` written to its standard input when given.
    nonisolated private static func askDaemon(
        arguments: [String], input: String?, timeout: TimeInterval
    ) async -> (accepted: Bool, reason: String)? {
        guard let script = DaemonLocator.resolveDependencies(),
              let python = DaemonLocator.resolvePython()
        else {
            return nil
        }
        return await withCheckedContinuation { continuation in
            let answer = OneAnswer(continuation)
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process()
                process.executableURL = URL(fileURLWithPath: python)
                process.arguments = [script] + arguments
                let output = Pipe()
                process.standardOutput = output
                process.standardError = output
                let stdin = Pipe()
                if input != nil { process.standardInput = stdin }
                do {
                    try process.run()
                } catch {
                    answer.resume(nil)
                    return
                }
                if let input {
                    // Written whole and closed, so the daemon's read to EOF returns. A child that
                    // exits without reading would otherwise answer the write with SIGPIPE, which
                    // ends the app rather than the question.
                    let writer = stdin.fileHandleForWriting
                    _ = fcntl(writer.fileDescriptor, F_SETNOSIGPIPE, 1)
                    try? writer.write(contentsOf: Data(input.utf8))
                    try? writer.close()
                }
                // The deadline is armed *before* the read, and it answers on its own rather
                // than being polled afterwards. `readDataToEndOfFile` returns when the last
                // writer closes the pipe, which is not necessarily when the child exits: a
                // grandchild inheriting the descriptor keeps it open, and a deadline checked
                // after the read would never be reached at all. `OneAnswer` is what makes the
                // race safe - whichever finishes first replies, the other is discarded.
                let killer = DispatchWorkItem {
                    if process.isRunning {
                        process.terminate()
                    }
                    answer.resume(nil)
                }
                DispatchQueue.global(qos: .userInitiated).asyncAfter(
                    deadline: .now() + timeout, execute: killer
                )
                let data = output.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                killer.cancel()
                let reason = String(decoding: data, as: UTF8.self)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                answer.resume((process.terminationStatus == 0, reason))
            }
        }
    }

    /// A continuation that may be resumed from either of two racing paths, exactly once.
    ///
    /// Resuming a `CheckedContinuation` twice is a crash, and not resuming it at all hangs the
    /// caller for ever, so the choice is made here under a lock rather than by reasoning about
    /// which one cannot happen. `@unchecked Sendable` because the mutable state is one optional
    /// and every access to it is inside the lock.
    private final class OneAnswer: @unchecked Sendable {
        private let lock = NSLock()
        private var continuation: CheckedContinuation<(accepted: Bool, reason: String)?, Never>?

        init(_ continuation: CheckedContinuation<(accepted: Bool, reason: String)?, Never>) {
            self.continuation = continuation
        }

        func resume(_ value: (accepted: Bool, reason: String)?) {
            lock.lock()
            let pending = continuation
            continuation = nil
            lock.unlock()
            pending?.resume(returning: value)
        }
    }
}
