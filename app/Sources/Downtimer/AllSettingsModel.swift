import AppKit

/// Which layer supplied a setting's value, as the line under each field says it.
enum SettingSource: Equatable {
    case builtInDefault
    case configFile
    case preferences
    case managed
    case essentials

    /// The same words the Git folders field's `From: …` uses, so the two never disagree.
    var label: String {
        switch self {
        case .builtInDefault: return "built-in default"
        case .configFile: return "config.json"
        case .preferences: return "set in Settings or with defaults"
        case .managed: return "managed by profile"
        case .essentials: return "fixed by Essentials settings"
        }
    }
}

/// What Settings → All Settings does, kept out of the view so it can be asserted (T10).
///
/// Every entry in `SettingsCatalog` is drawn with its preference key and the layer its value came
/// from, in the daemon's order: a profile's forced value, then Essentials when it fixes the key,
/// then the preference domain, then config.json, then the built-in default. A field writes the
/// domain through the same `PreferenceStore` the other tabs use, and only when it may: a value a
/// profile manages is shown and never written, and a key Essentials fixes is shown with the reason
/// and never written, because the daemon would read neither write.
///
/// What a field checks before writing is its entry's `SettingCheck`. Checks the app can answer
/// from the disk or from what a check recorded run here; nothing here starts a light, asks the
/// network or runs the daemon. A value no check can say anything about is written as typed and the
/// field says it was not verified.
@MainActor
final class AllSettingsModel: ObservableObject {
    struct Environment {
        var defaults: PreferenceStore = AppIdentity.preferences
        var configURL: URL = AppConfig.configURL
        /// The keys the daemon's essentials table fixes, from dependencies.json.
        var essentialsKeys: () -> [String]? = { DependencyManifest.load().manifest?.essentialsKeys }
        /// The installed application answering to a bundle identifier, from Launch Services.
        var applicationURL: (String) -> URL? = {
            NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0)
        }
        var isExecutableFile: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) }
        /// Team ID to the app names the last third-party check read signed by it, from the recipe
        /// map at the path given; nil when the map is missing or predates the field.
        var signingTeams: (_ mapPath: String) -> [String: [String]]? = {
            AllSettingsModel.recordedSigningTeams(mapPath: $0)
        }
        /// The folder names of the repos the last Git check walked; nil with no record.
        var walkedRepoNames: () -> [String]? = { AllSettingsModel.recordedRepoNames() }
        /// The Mac's default terminal, `TerminalChoice.systemDefaultShellHandler`.
        var defaultTerminal: () -> String? = { TerminalChoice.systemDefaultShellHandler() }
        /// Told after every write, so the menubar and the Resolutions window pick up a look
        /// setting at once.
        /// Says a line to VoiceOver: the search's match count. A test passes its own, because
        /// the default touches `NSApp`, which hangs a test run.
        var announce: @MainActor (String) -> Void = { text in
            NSAccessibility.post(
                element: NSApp as Any, notification: .announcementRequested,
                userInfo: [
                    .announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue,
                ]
            )
        }
        var changed: @MainActor () -> Void = {
            NotificationCenter.default.post(
                name: SetupModel.changedNotification, object: nil,
                userInfo: [SetupModel.gitTurnedOnKey: false]
            )
        }
    }

    /// Apps that edit AutoPkg's own settings, `com.github.autopkg`. Shown as a note when
    /// installed; nothing is locked for them, and downtimer needs neither. AutoPkg Wizard's
    /// identifier is its project's `PRODUCT_BUNDLE_IDENTIFIER` (macadmins/autopkg-wizard).
    static let autopkgCompanions: [(bundleIdentifier: String, name: String)] = [
        ("com.lindegroup.AutoPkgr", "AutoPkgr"),
        ("com.grahamrpugh.AutoPkg-Wizard", "AutoPkg Wizard"),
    ]

    static let notVerified = "Not verified: saved as typed."

    /// What each text field shows, by key.
    @Published var drafts: [String: String] = [:]
    /// The last save's outcome, by key.
    @Published private(set) var outcomes: [String: String] = [:]
    /// *Advanced* under the third-party light, collapsed until opened.
    @Published var advancedExpanded = false
    /// Bumped by every reload, so the view redraws values it reads through methods.
    @Published private(set) var revision = 0
    /// The search field's text (`AllSettingsModel+Search`). Searching changes only what is drawn.
    @Published var query = ""
    /// Whether the search field has focus: set by Cmd-F, mirrored from the field.
    @Published var searchFocused = false
    private var essentialsKeys: [String]?
    let environment: Environment

    init(environment: Environment = Environment()) {
        self.environment = environment
        reload()
    }

    func reload() {
        essentialsKeys = environment.essentialsKeys()
        var next: [String: String] = [:]
        for entry in SettingsCatalog.entries where entry.presentation == .field {
            next[entry.key] = value(of: entry).draft
        }
        drafts = next
        revision += 1
    }

    // MARK: - Reading

    func source(of entry: SettingEntry) -> SettingSource {
        let defaults = environment.defaults
        if defaults.objectIsForced(forKey: entry.key) { return .managed }
        if fixedByEssentials(entry) { return .essentials }
        if defaults.object(forKey: entry.key) != nil { return .preferences }
        if configValue(entry) != nil { return .configFile }
        return .builtInDefault
    }

    /// The value the daemon (or the app, for its own keys) reads, from the layer `source` names.
    func value(of entry: SettingEntry) -> SettingValue {
        switch source(of: entry) {
        case .managed, .preferences:
            return Self.read(environment.defaults.object(forKey: entry.key), as: entry.kind)
                ?? entry.defaultValue
        case .essentials, .builtInDefault:
            return entry.defaultValue
        case .configFile:
            return Self.read(configValue(entry), as: entry.kind) ?? entry.defaultValue
        }
    }

    /// The key and the layer, under every entry: the window and `defaults read` then agree.
    func keyLine(_ entry: SettingEntry) -> String {
        "\(entry.key)  ·  From: \(source(of: entry).label)"
    }

    /// Whether the field writes. Never for a managed key or one Essentials fixes.
    func isEditable(_ entry: SettingEntry) -> Bool {
        guard entry.presentation == .field else { return false }
        switch source(of: entry) {
        case .managed, .essentials: return false
        case .builtInDefault, .configFile, .preferences: return true
        }
    }

    /// Why a field does not write, or nil when it does.
    func lockReason(_ entry: SettingEntry) -> String? {
        switch source(of: entry) {
        case .managed: return "Managed by a configuration profile, so it is not editable here."
        case .essentials: return EssentialsModel.fixedNote
        case .builtInDefault, .configFile, .preferences: return nil
        }
    }

    /// Whether *Use Default* has anything to remove.
    func canUseDefault(_ entry: SettingEntry) -> Bool {
        isEditable(entry) && environment.defaults.object(forKey: entry.key) != nil
    }

    /// What the field checks before saving, said under it.
    func checkLine(_ entry: SettingEntry) -> String {
        switch entry.check {
        case .none:
            return Self.notVerified
        case .range:
            switch entry.kind {
            case .integer(let range):
                return "Checked before saving: a whole number from \(range.lowerBound) to "
                    + "\(range.upperBound)."
            case .decimal(let range):
                return "Checked before saving: a number from "
                    + "\(SettingValue.number(range.lowerBound).display) to "
                    + "\(SettingValue.number(range.upperBound).display)."
            default:
                return Self.notVerified
            }
        case .choice:
            return "One of the choices shown."
        case .url:
            return "Checked before saving: an http or https address. The feed is not fetched, so "
                + "whether it answers is not verified."
        case .countryCode:
            return "Checked before saving: two letters, such as us. Whether the App Store has "
                + "that country is not verified."
        case .executableFile:
            return "Checked before saving: an executable file that exists. It is offered in a "
                + "command, never run."
        case .teamIDs:
            return "Checked before saving: each is a 10-character team ID. Below, the apps the "
                + "last third-party check read that each team signed."
        case .walkedRepos:
            return "Saved as typed; below, whether the last Git check walked a repository of each "
                + "name. A repository cloned since is not in that record yet."
        case .installedApplication:
            return "Checked before saving: an installed app answers to the identifier."
        case .elsewhere:
            if case .elsewhere(let tab) = entry.presentation {
                return "Set and checked in \(tab)."
            }
            return ""
        }
    }

    /// What the check found about the current value: matching apps, walked repos, the terminal.
    func findings(_ entry: SettingEntry) -> [String] {
        switch entry.check {
        case .teamIDs: return teamFindings(entry)
        case .walkedRepos: return repoFindings(entry)
        case .installedApplication: return terminalFindings(entry)
        default: return []
        }
    }

    /// The installed apps that also edit AutoPkg's settings.
    var installedCompanions: [String] {
        Self.autopkgCompanions.filter { environment.applicationURL($0.bundleIdentifier) != nil }
            .map(\.name)
    }

    /// The note the third-party light shows while one of them is installed, nil otherwise.
    var companionNote: String? {
        let names = installedCompanions
        guard !names.isEmpty else { return nil }
        let joined = names.joined(separator: " and ")
        return "\(joined) \(names.count == 1 ? "is" : "are") installed and also "
            + "\(names.count == 1 ? "edits" : "edit") AutoPkg's own settings (the "
            + "com.github.autopkg domain), which these checks read. Nothing here is locked for "
            + "\(names.count == 1 ? "it" : "them"): only a value a configuration profile manages is."
    }

    // MARK: - Writing

    func setFlag(_ entry: SettingEntry, _ on: Bool) {
        guard isEditable(entry), entry.kind == .toggle else { return }
        write(entry, .flag(on), note: "Saved: \(on ? "on" : "off"). \(Self.notVerified)")
    }

    /// nil removes the key, which defers to the daemon's own choice.
    func setOptionalFlag(_ entry: SettingEntry, _ on: Bool?) {
        guard isEditable(entry), entry.kind == .optionalToggle else { return }
        guard let on else {
            useDefault(entry)
            return
        }
        write(entry, .flag(on), note: "Saved: \(on ? "on" : "off"). \(Self.notVerified)")
    }

    func choose(_ entry: SettingEntry, _ option: String) {
        guard isEditable(entry), case .choice(let options) = entry.kind,
              options.contains(option) else { return }
        write(entry, .text(option), note: "Saved: \(option).")
    }

    /// Checks the draft and writes it, or says why not and leaves the draft for correcting.
    func commit(_ entry: SettingEntry) {
        guard isEditable(entry) else { return }
        let draft = drafts[entry.key] ?? ""
        switch validate(entry, draft: draft) {
        case .failure(let refusal):
            outcomes[entry.key] = "Not saved: \(refusal.reason)"
        case .success(nil):
            useDefault(entry)
        case .success(let value?):
            let checked = entry.check == .none ? " " + Self.notVerified : ""
            write(entry, value, note: "Saved: \(value.display).\(checked)")
        }
    }

    /// Removes the key, so config.json or the built-in default decides again.
    func useDefault(_ entry: SettingEntry) {
        guard isEditable(entry) else { return }
        environment.defaults.removeObject(forKey: entry.key)
        reload()
        outcomes[entry.key] = "Removed: now \(value(of: entry).display), from "
            + "\(source(of: entry).label)."
        environment.changed()
    }

    struct Refusal: Error, Equatable {
        let reason: String
    }

    /// The value a draft writes, nil to remove the key, or why it is refused.
    func validate(_ entry: SettingEntry, draft: String) -> Result<SettingValue?, Refusal> {
        let trimmed = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        switch entry.kind {
        case .integer(let range):
            guard let number = Int(trimmed) else {
                return .failure(Refusal(reason: "\(trimmed.isEmpty ? "empty" : trimmed) is not a "
                    + "whole number."))
            }
            guard range.contains(number) else {
                return .failure(Refusal(reason: "\(number) is outside \(range.lowerBound) to "
                    + "\(range.upperBound)."))
            }
            return .success(.number(Double(number)))
        case .decimal(let range):
            guard let number = Double(trimmed), number.isFinite else {
                return .failure(Refusal(reason: "\(trimmed.isEmpty ? "empty" : trimmed) is not a "
                    + "number."))
            }
            guard range.contains(number) else {
                return .failure(Refusal(reason: "\(trimmed) is outside "
                    + "\(SettingValue.number(range.lowerBound).display) to "
                    + "\(SettingValue.number(range.upperBound).display)."))
            }
            return .success(.number(number))
        case .list:
            // One entry per line, each trimmed, blank lines dropped, as the daemon reads a list.
            let entries = PreferenceList.entries(of: draft.components(separatedBy: .newlines))
                .map { $0.trimmingCharacters(in: .whitespaces) }
            if entries.isEmpty, entry.defaultValue == .list([]) { return .success(nil) }
            if entry.check == .teamIDs, let bad = entries.first(where: { !Self.isTeamID($0) }) {
                return .failure(Refusal(reason: "\(bad) is not a team ID: ten capital letters "
                    + "and digits, such as ABCDE12345."))
            }
            return .success(.list(entries))
        case .text:
            if trimmed.isEmpty, entry.defaultValue == .text("") { return .success(nil) }
            return validateText(entry, trimmed)
        case .toggle, .optionalToggle, .choice:
            return .failure(Refusal(reason: "this setting has no text field."))
        }
    }

    private func validateText(_ entry: SettingEntry, _ text: String) -> Result<SettingValue?, Refusal> {
        switch entry.check {
        case .url:
            // Empty is a value for a feed whose empty means off (`SofaBetaFeedURL`).
            guard text.isEmpty || Self.isWebAddress(text) else {
                return .failure(Refusal(reason: "\(text) is not an http or https address."))
            }
        case .countryCode:
            guard text.count == 2, text.allSatisfy({ $0.isASCII && $0.isLetter }) else {
                return .failure(Refusal(reason: "\(text) is not a two-letter country code."))
            }
            return .success(.text(text.lowercased()))
        case .executableFile:
            let expanded = (text as NSString).expandingTildeInPath
            guard environment.isExecutableFile(expanded) else {
                return .failure(Refusal(reason: "\(expanded) is not an executable file that "
                    + "exists."))
            }
        case .installedApplication:
            guard environment.applicationURL(text) != nil else {
                return .failure(Refusal(reason: "no installed app answers to \(text)."))
            }
        case .none, .range, .choice, .teamIDs, .walkedRepos, .elsewhere:
            break
        }
        return .success(.text(text))
    }

    private func write(_ entry: SettingEntry, _ value: SettingValue, note: String) {
        let stored: Any
        switch value {
        case .flag(let on): stored = on
        case .number(let number):
            if case .integer = entry.kind { stored = Int(number) } else { stored = number }
        case .text(let text): stored = text
        case .list(let entries): stored = entries
        case .unset:
            useDefault(entry)
            return
        }
        environment.defaults.set(stored, forKey: entry.key)
        reload()
        outcomes[entry.key] = note
        environment.changed()
    }

    // MARK: - Layers

    private func fixedByEssentials(_ entry: SettingEntry) -> Bool {
        EssentialsModel.fixes(
            entry.key, defaults: environment.defaults, keys: essentialsKeys,
            configURL: environment.configURL
        )
    }

    /// config.json's value at the entry's path, nil when it has none or will not read.
    private func configValue(_ entry: SettingEntry) -> Any? {
        guard let path = entry.path, case .loaded(let root) = ConfigFile.load(
            from: environment.configURL
        ) else { return nil }
        var node: Any? = root
        for segment in path {
            node = (node as? [String: Any])?[segment]
        }
        return node is NSNull ? nil : node
    }

    /// A stored value read as `kind`, nil when it is not one: the default is drawn instead, as
    /// the daemon falls back on a value it cannot use.
    nonisolated static func read(_ raw: Any?, as kind: SettingKind) -> SettingValue? {
        guard let raw else { return nil }
        switch kind {
        case .toggle, .optionalToggle:
            return (raw as? NSNumber).map { .flag($0.boolValue) }
        case .integer, .decimal:
            if let number = raw as? NSNumber { return .number(number.doubleValue) }
            return (raw as? String).flatMap(Double.init).map { .number($0) }
        case .text, .choice:
            return (raw as? String).map { .text($0) }
        case .list:
            return .list(PreferenceList.entries(of: raw))
        }
    }

    nonisolated static func isTeamID(_ text: String) -> Bool {
        text.count == 10 && text.allSatisfy { $0.isASCII && ($0.isUppercase || $0.isNumber) }
    }

    nonisolated static func isWebAddress(_ text: String) -> Bool {
        guard let components = URLComponents(string: text),
              let scheme = components.scheme?.lowercased(),
              let host = components.host, !host.isEmpty else { return false }
        return scheme == "https" || scheme == "http"
    }

    // MARK: - What each check found

    private func teamFindings(_ entry: SettingEntry) -> [String] {
        guard case .list(let teams) = value(of: entry), !teams.isEmpty else { return [] }
        let mapEntry = SettingsCatalog.entry("AutopkgRecipeMapPath")
        let mapPath = mapEntry.map { value(of: $0).draft } ?? ""
        guard let recorded = environment.signingTeams((mapPath as NSString).expandingTildeInPath)
        else {
            return ["No record of which team signed which app yet: the third-party check writes "
                + "one to the recipe map on its next run."]
        }
        // One line per team: the apps it signed, or that it signed none the check read.
        return teams.map { team in
            let apps = recorded[team] ?? []
            return apps.isEmpty
                ? "\(team): signed no app the last third-party check read."
                : "\(team): \(apps.joined(separator: ", "))."
        }
    }

    private func repoFindings(_ entry: SettingEntry) -> [String] {
        guard case .list(let names) = value(of: entry), !names.isEmpty else { return [] }
        guard let walked = environment.walkedRepoNames() else {
            return ["No Git check record to compare with yet."]
        }
        let known = Set(walked.map { $0.lowercased() })
        // The daemon matches these names case-insensitively, so this does too.
        let missing = names.filter { !known.contains($0.lowercased()) }
        return missing.isEmpty
            ? ["The last Git check walked a repository of each name."]
            : ["The last Git check walked no repository named " + missing.joined(separator: ", ")
                + "."]
    }

    private func terminalFindings(_ entry: SettingEntry) -> [String] {
        let choice = TerminalChoice.resolve(TerminalChoice.Lookup(
            preferred: { [self] in
                if case .text(let text) = value(of: entry) { return text }
                return nil
            },
            systemDefault: environment.defaultTerminal,
            locate: environment.applicationURL
        ))
        let name = choice.url.map { $0.deletingPathExtension().lastPathComponent }
            ?? choice.bundleIdentifier
        var lines: [String] = []
        if case .text(let typed) = value(of: entry), !typed.isEmpty,
           environment.applicationURL(typed) == nil {
            lines.append("No installed app answers to \(typed).")
        }
        switch choice.basis {
        case .preference:
            lines.append("Open in Terminal opens \(name) (\(choice.bundleIdentifier)).")
        case .systemDefault:
            lines.append("Open in Terminal opens \(name) (\(choice.bundleIdentifier)), this "
                + "Mac's default terminal.")
        case .fallback:
            lines.append(choice.url == nil
                ? "No terminal is installed, so Open in Terminal reveals the folder in Finder."
                : "Open in Terminal opens Terminal (\(choice.bundleIdentifier)).")
        }
        return lines
    }

    /// The recipe map's `signing_teams`, read as written: team ID to app names.
    nonisolated static func recordedSigningTeams(mapPath: String) -> [String: [String]]? {
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: mapPath)),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let teams = root["signing_teams"] as? [String: [String]]
        else { return nil }
        return teams
    }

    /// Folder names from git-repos.json, measured and parked both.
    nonisolated static func recordedRepoNames(url: URL = GitRepoReport.url) -> [String]? {
        guard case .loaded(let report) = GitRepoReport.load(from: url) else { return nil }
        // The record's name, which is what the daemon matches `GitExecutedRepos` against.
        return (report.repos + report.parked).compactMap { record in
            record.name ?? record.path.map { ($0 as NSString).lastPathComponent }
        }
    }
}
