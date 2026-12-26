import AppKit

/// What Settings → Setup does, kept out of the view so it can be asserted.
///
/// Two jobs. It shows the app's own probe of the tools the enabled lights need (`ToolProbe`),
/// with what adding each missing one would unlock, so first launch has a next step. And under
/// *Advanced*, collapsed by default, it holds the settings that only matter once those tools
/// exist, in the menubar's order: osquery for the Apple light, the opt-in Git light and the
/// locations it walks, then AutoPkg for the third-party light.
///
/// It writes four keys through the preference domain, under decision *The Settings window writes
/// only what the daemon can verify before it is written*: `GitLightEnabled`, `GitSSHMultiplex`
/// and the app-only `FootprintMenuEnabled`, switches with nothing to verify, and `GitRoots`, whose
/// entries are refused unless each is a directory that exists. A key a profile forces is shown
/// and never written.
@MainActor
final class SetupModel: ObservableObject {
    struct Environment {
        var defaults: PreferenceStore = AppIdentity.preferences
        var configURL: URL = AppConfig.configURL
        var probe: (_ gitEnabled: Bool) -> ToolProbe.Result = { ToolProbe.probe(gitEnabled: $0) }
        /// The keys the daemon's essentials table fixes, from dependencies.json; nil when the
        /// manifest is missing or lacks the field.
        var essentialsKeys: () -> [String]? = { DependencyManifest.load().manifest?.essentialsKeys }
        var chooseDirectory: @MainActor () -> String? = SetupModel.chooseDirectory
        var isDirectory: (String) -> Bool = { path in
            var directory: ObjCBool = false
            let exists = FileManager.default.fileExists(atPath: path, isDirectory: &directory)
            return exists && directory.boolValue
        }
        /// A step's *Open Releases Page* and *Copy Command*; `SetupSteps.perform`'s defaults.
        var openURL: (URL) -> Void = { NSWorkspace.shared.open($0) }
        var copyToPasteboard: (String) -> Void = { command in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(command, forType: .string)
        }
        /// Told after every write, with whether the Git light was just turned on.
        var changed: @MainActor (_ gitTurnedOn: Bool) -> Void = { turnedOn in
            NotificationCenter.default.post(
                name: SetupModel.changedNotification, object: nil,
                userInfo: [SetupModel.gitTurnedOnKey: turnedOn]
            )
        }
    }

    static let changedNotification = Notification.Name("DowntimerSetupChanged")
    static let gitTurnedOnKey = "gitTurnedOn"
    static let rootsPreferenceKey = "GitRoots"
    /// One SSH login per git host per run; `dtconfig.FALLBACK_DEFAULTS["git"]["ssh_multiplex"]`,
    /// which `test_ssh_multiplex` compares with this.
    static let sshMultiplexPreferenceKey = "GitSSHMultiplex"
    static let defaultSSHMultiplex = true
    /// The checkbox's help: what sharing costs an SSH agent user, and what off brings back.
    static let sshMultiplexHelp = "On, each Git check signs in once to each SSH host and its "
        + "other asks to that host reuse the login, so an SSH agent such as Secretive asks to "
        + "sign once per host per check instead of once per repository. While that shared login "
        + "is open, until the check ends, any program running as you can reach the host through "
        + "it without a signature request or a notification. Off, every ask signs in on its own, "
        + "with one signature request and one Secretive notification each. Repositories with "
        + "YOLO unticked never use the shared login."
    /// What the *Footprint* checkbox shows, and what is not measured.
    static let footprintHelp = "For each light: what its last run, the last 24 hours and the "
        + "last 7 days cost in network, energy, CPU and memory, from footprint.json. Downtimer "
        + "records this whether or not the menu shows it. Network is counted for its own "
        + "downloads only; git and softwareupdate show not measured."
    /// `dtconfig.FALLBACK_DEFAULTS["git"]["roots"]`; `test_classification` compares the two.
    static let defaultRoots = ["~/Library/AutoPkg/RecipeRepos"]

    /// Collapsed until somebody opens it: what is inside needs tools a first launch may not have.
    @Published var advancedExpanded = false
    @Published private(set) var gitEnabled = AppConfig.defaultGitLightEnabled
    @Published private(set) var sshMultiplex = SetupModel.defaultSSHMultiplex
    /// The status menu's *Footprint* submenu (T8), off by default.
    @Published private(set) var footprintMenu = FootprintMenu.defaultEnabled
    /// The locations the Git light walks, in the order it walks them, as stored.
    @Published private(set) var roots: [String] = SetupModel.defaultRoots
    /// Which layer supplied `roots`, for the line under the list.
    @Published private(set) var rootsSource = "built-in default"
    @Published private(set) var probe = ToolProbe.Result.unprobed
    /// The action whose button reads *Copied* or *Opened*, for a moment after it was clicked.
    @Published private(set) var performed: SetupSteps.Action?
    @Published private(set) var status = ""

    private let environment: Environment
    /// The essentials switch under *Advanced*, enabled by the keys the manifest publishes.
    let essentials: EssentialsModel

    init(environment: Environment = Environment()) {
        self.environment = environment
        essentials = EssentialsModel(
            defaults: environment.defaults, keys: nil, configURL: environment.configURL
        )
        reload()
    }

    var gitManaged: Bool {
        environment.defaults.objectIsForced(forKey: AppConfig.gitLightPreferenceKey)
    }
    var rootsManaged: Bool { environment.defaults.objectIsForced(forKey: Self.rootsPreferenceKey) }
    var sshMultiplexManaged: Bool {
        environment.defaults.objectIsForced(forKey: Self.sshMultiplexPreferenceKey)
    }

    var footprintMenuManaged: Bool {
        environment.defaults.objectIsForced(forKey: FootprintMenu.preferenceKey)
    }

    func reload() {
        gitEnabled = AppConfig.gitLightEnabled(
            defaults: environment.defaults, configURL: environment.configURL
        )
        (roots, rootsSource) = resolveRoots()
        sshMultiplex = resolveSSHMultiplex()
        footprintMenu = FootprintMenu.enabled(defaults: environment.defaults)
        probe = environment.probe(gitEnabled)
        // A step present since its button was clicked says nothing more.
        performed = SetupSteps.stillPending(performed, rows: steps)
        essentials.reload(keys: environment.essentialsKeys())
    }

    /// The domain's list when the key is set, else config.json's `git.roots`, else the default:
    /// `dtconfig.load_config`'s order, where a set key replaces the lower layers whole.
    private func resolveRoots() -> ([String], String) {
        let defaults = environment.defaults
        if defaults.object(forKey: Self.rootsPreferenceKey) != nil {
            let source = rootsManaged ? "managed by profile" : "set in Settings or with defaults"
            return (PreferenceList.entries(Self.rootsPreferenceKey, in: defaults), source)
        }
        if case .loaded(let root) = ConfigFile.load(from: environment.configURL),
           let git = root["git"] as? [String: Any], git["roots"] != nil {
            return (PreferenceList.entries(of: git["roots"]), "config.json")
        }
        return (Self.defaultRoots, "built-in default")
    }

    /// The domain's value when set, else config.json's `git.ssh_multiplex`, else on.
    private func resolveSSHMultiplex() -> Bool {
        if let fromDomain = environment.defaults.object(forKey: Self.sshMultiplexPreferenceKey) {
            return (fromDomain as? NSNumber)?.boolValue ?? Self.defaultSSHMultiplex
        }
        if case .loaded(let root) = ConfigFile.load(from: environment.configURL),
           let git = root["git"] as? [String: Any], let shared = git["ssh_multiplex"] as? Bool {
            return shared
        }
        return Self.defaultSSHMultiplex
    }

    /// The five steps as rows, in setup's order, each missing one with its action.
    var steps: [SetupSteps.Row] { SetupSteps.rows(probe: probe) }
    var missingSteps: Int { steps.filter { !$0.isPresent }.count }
    /// Bumped on every action, so the reset of an earlier click cannot cut a later one short.
    private var performGeneration = 0

    /// A step's button: opens the page or copies the command, never runs it, and says which in
    /// the status line under the rows. `action` is one of the row's, its first when nil.
    func perform(_ row: SetupSteps.Row, action chosen: SetupSteps.Action? = nil) {
        guard let action = chosen ?? row.action, row.actions.contains(action) else { return }
        SetupSteps.perform(
            action, openURL: environment.openURL, copy: environment.copyToPasteboard
        )
        status = action.confirmation
        performed = action
        performGeneration += 1
        let generation = performGeneration
        DispatchQueue.main.asyncAfter(deadline: .now() + RepositoriesModel.copiedInterval) {
            [weak self] in
            guard let self, self.performGeneration == generation else { return }
            self.performed = nil
        }
    }

    /// Writes `GitSSHMultiplex`. Nothing is re-checked: it changes how the next run asks.
    func setSSHMultiplex(_ enabled: Bool) {
        guard !sshMultiplexManaged, enabled != sshMultiplex else { return }
        environment.defaults.set(enabled, forKey: Self.sshMultiplexPreferenceKey)
        reload()
        status = enabled
            ? "Shared SSH login on: each check signs in once per SSH host."
            : "Shared SSH login off: each SSH ask signs in on its own."
    }

    /// Writes `FootprintMenuEnabled`. The menu reads it when it next opens; nothing re-runs.
    func setFootprintMenu(_ enabled: Bool) {
        guard !footprintMenuManaged, enabled != footprintMenu else { return }
        environment.defaults.set(enabled, forKey: FootprintMenu.preferenceKey)
        reload()
        status = enabled
            ? "Footprint menu on: the status menu shows what each light cost."
            : "Footprint menu off. Downtimer still records its footprint."
    }

    func setGitEnabled(_ enabled: Bool) {
        guard !gitManaged, enabled != gitEnabled else { return }
        environment.defaults.set(enabled, forKey: AppConfig.gitLightPreferenceKey)
        reload()
        status = enabled
            ? "Git light on. Its first check is starting; macOS may ask for access to the folders "
                + "below."
            : "Git light off. Its square leaves the menubar and its check stops running."
        environment.changed(enabled)
    }

    /// The full path a row shows: stored entries may start with `~`, and the daemon expands it.
    static func displayPath(_ entry: String) -> String {
        (entry as NSString).expandingTildeInPath
    }

    /// Whether a listed location is a folder on this Mac. One that is not stays listed and is
    /// marked: the Git light walks past it and says so, and never fails for it.
    func rootExists(_ entry: String) -> Bool {
        environment.isDirectory(Self.displayPath(entry))
    }

    func addRoot() {
        guard let chosen = environment.chooseDirectory() else { return }
        addRoot(path: chosen)
    }

    func addRoot(path: String) {
        guard !rootsManaged else { return }
        let expanded = Self.displayPath(path)
        guard environment.isDirectory(expanded) else {
            status = "Not added: \(expanded) is not a folder that exists."
            return
        }
        guard !roots.map(Self.displayPath).contains(expanded) else {
            status = "Not added: \(expanded) is already in the list."
            return
        }
        write(roots + [path], note: "Added \(expanded).")
    }

    func removeRoot(at index: Int) {
        guard !rootsManaged, roots.indices.contains(index) else { return }
        guard roots.count > 1 else {
            // An empty list walks nothing, and a light that walked nothing would pass having
            // looked at nothing; turning the light off is the honest way to stop checking.
            status = "The Git light needs at least one location. Turn it off to stop checking."
            return
        }
        let removed = Self.displayPath(roots[index])
        var next = roots
        next.remove(at: index)
        write(next, note: "Removed \(removed).")
    }

    func resetRoots() {
        guard !rootsManaged else { return }
        environment.defaults.removeObject(forKey: Self.rootsPreferenceKey)
        reload()
        status = "Locations reset to \(rootsSource == "config.json" ? "config.json's" : "the default")."
        environment.changed(false)
    }

    var canResetRoots: Bool {
        !rootsManaged && environment.defaults.object(forKey: Self.rootsPreferenceKey) != nil
    }

    /// Stores `next` whole, as the daemon reads it: a set key replaces config.json's list and
    /// the default, so even a list equal to the default is stored rather than inferred.
    /// *Reset to Default* is the one way back to the lower layers.
    private func write(_ next: [String], note: String) {
        environment.defaults.set(next, forKey: Self.rootsPreferenceKey)
        reload()
        status = note
        environment.changed(false)
    }

    static func chooseDirectory() -> String? {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.message = "Choose a folder of Git repositories for the Git light to check"
        guard panel.runModal() == .OK else { return nil }
        return panel.url.map { ($0.path as NSString).abbreviatingWithTildeInPath }
    }
}
