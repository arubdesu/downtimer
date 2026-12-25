import Foundation

/// Mirrors git-repos.json: one record per repository the git light walked.
///
/// Every field of a record is optional, because the installed daemon may predate the fields the
/// Repositories tab reads, and a hard requirement on any one of them would blank the whole table
/// rather than leave one cell unknown. Absent renders as *unknown*, never as the reassuring
/// value: a record with no `local_work` is not a repo with nothing local, it is a repo nobody
/// measured, and showing "none" there would invite deleting a checkout on the strength of a
/// default.
struct GitRepoReport: Decodable, Equatable {
    /// The only shape this reader understands. A document stamped with any other is refused
    /// whole rather than read under rules it was not written to. 2 since a record's saved
    /// `removal_command` reads every submodule, retired git dir and worktree: one a schema 1
    /// build saved could delete work only there, so it is not offered to copy.
    static let supportedSchema = 2

    let generatedUTC: String?
    var repos: [GitRepoRecord]
    /// Repos `GitIgnoreRepos` parked, as name and path alone: the light did not look at them, so
    /// nothing else about them was measured. Absent from a daemon that predates the key.
    let parked: [GitRepoRecord]

    enum CodingKeys: String, CodingKey {
        case generatedUTC = "generated_utc"
        case repos
        case parked
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        generatedUTC = try container.decodeIfPresent(String.self, forKey: .generatedUTC)
        repos = try container.decode([GitRepoRecord].self, forKey: .repos)
        // Tolerant on its own, as every record field is: a parked list that does not decode
        // costs the parked rows, not the measured ones.
        parked = (try? container.decodeIfPresent([GitRepoRecord].self, forKey: .parked)) ?? []
    }

    static var url: URL {
        StatusStore.supportDirectory.appendingPathComponent("git-repos.json")
    }

    static func load(from url: URL = GitRepoReport.url) -> GitRepoLoad {
        guard let data = try? Data(contentsOf: url) else {
            return FileManager.default.fileExists(atPath: url.path)
                ? .unreadable("it exists but could not be read")
                : .missing
        }
        return decode(data)
    }

    /// The schema is read on its own before anything else, so a document of another version is
    /// refused before any of its records are interpreted as if they were this one's.
    static func decode(_ data: Data) -> GitRepoLoad {
        guard let header = try? JSONDecoder().decode(SchemaHeader.self, from: data) else {
            return .unreadable("it is not a JSON object")
        }
        guard header.schema == supportedSchema else {
            return .unsupportedSchema(header.schema)
        }
        guard let report = try? JSONDecoder().decode(GitRepoReport.self, from: data) else {
            return .unreadable("its repos list did not decode")
        }
        return .loaded(report)
    }

    private struct SchemaHeader: Decodable {
        let schema: Int?
    }
}

/// What reading the artifact came to. Each case is a different sentence on screen, and none of
/// them is an empty table: an empty table is how "the git check found no repos" looks.
enum GitRepoLoad: Equatable {
    case loaded(GitRepoReport)
    case missing
    /// Nil when the document has no schema at all.
    case unsupportedSchema(Int?)
    case unreadable(String)

    /// The one line shown instead of the table, or nil when there is a table to show.
    var message: String? {
        switch self {
        case .loaded:
            return nil
        case .missing:
            return "No git-repos.json yet: the git check has not published one. Re-scan the "
                + "git light from its menubar submenu, or wait for the next scheduled run."
        case .unsupportedSchema(let schema):
            let found = schema.map { "schema \($0)" } ?? "no schema"
            return "git-repos.json has \(found) and this app reads schema "
                + "\(GitRepoReport.supportedSchema), so its records are not shown."
        case .unreadable(let reason):
            return "git-repos.json could not be read: \(reason)."
        }
    }
}

/// One repository as the daemon recorded it, with every field optional.
///
/// Decoded field by field, each one tolerant on its own: a field of the wrong type reads as
/// absent rather than failing the record, because the alternative fails the whole document and
/// the table goes blank over one cell.
struct GitRepoRecord: Decodable, Equatable {
    let name: String?
    let path: String?
    let branch: String?
    let isRecipeRepo: Bool?
    let remediationClass: String?
    let upstreamState: String?
    let upstreamAgeHours: Double?
    let upstreamSkipReason: String?
    let upstreamSkipDetail: String?
    let localWork: String?
    let localWorkDetail: [String]?
    /// Built and quoted by the daemon. Shown and copied verbatim: nothing in this app composes,
    /// trims or prefixes a shell command, because the quoting is the daemon's to get right and
    /// one edit here would be a second, untested quoting rule.
    let statusCommand: String?
    /// What `statusCommand` shows, in words - it follows `local_work`, so the label does too.
    let statusLabel: String?
    var removalCommand: String?
    /// The daemon's words for each part of a chained `removalCommand` and its size: the
    /// checkout's Bazel output base, the checkout, and `pre-commit gc`. Absent for one part.
    /// Replaced by why there is none when a later Re-check walk vetoes it (`SubmoduleWalkVeto`).
    var removalNote: String?
    /// When the Git light's submodule walk of an already-shallow reference checkout started.
    let submoduleWalkedUTC: String?
    /// `pre-commit` and `terraform`, each when the repo has that file, as the daemon recorded
    /// it (`toolchain_scope.annotate_topics`). Absent from a daemon that predates the field,
    /// which the topic switches say rather than read as "neither".
    let topics: [String]?

    enum CodingKeys: String, CodingKey {
        case name
        case path
        case branch
        case isRecipeRepo = "is_recipe_repo"
        case remediationClass = "remediation_class"
        case upstreamState = "upstream_state"
        case upstreamAgeHours = "upstream_age_hours"
        case upstreamSkipReason = "upstream_skip_reason"
        case upstreamSkipDetail = "upstream_skip_detail"
        case localWork = "local_work"
        case localWorkDetail = "local_work_detail"
        case statusCommand = "status_command"
        case statusLabel = "status_label"
        case removalCommand = "removal_command"
        case removalNote = "removal_note"
        case submoduleWalkedUTC = "submodule_walked_utc"
        case topics
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        // `try?` around `decodeIfPresent` flattens to one optional: absent, null and the wrong
        // type all arrive as nil, which is the "unknown" every reader below expects.
        func field<Value: Decodable>(_ type: Value.Type, _ key: CodingKeys) -> Value? {
            try? container.decodeIfPresent(type, forKey: key)
        }
        name = field(String.self, .name)
        path = field(String.self, .path)
        branch = field(String.self, .branch)
        isRecipeRepo = field(Bool.self, .isRecipeRepo)
        remediationClass = field(String.self, .remediationClass)
        upstreamState = field(String.self, .upstreamState)
        upstreamAgeHours = field(Double.self, .upstreamAgeHours)
        upstreamSkipReason = field(String.self, .upstreamSkipReason)
        upstreamSkipDetail = field(String.self, .upstreamSkipDetail)
        localWork = field(String.self, .localWork)
        localWorkDetail = field([String].self, .localWorkDetail)
        statusCommand = field(String.self, .statusCommand)
        statusLabel = field(String.self, .statusLabel)
        removalCommand = field(String.self, .removalCommand)
        removalNote = field(String.self, .removalNote)
        submoduleWalkedUTC = field(String.self, .submoduleWalkedUTC)
        topics = field([String].self, .topics)
    }
}

/// A reference-clones Re-check's own submodule walks, from `submodule-walks.json` beside
/// git-repos.json, which the Re-check never rewrites (its bytes are what every git-repos
/// clearance is held against). A walk there that found anything, or read nothing, and started
/// no earlier than the light's walk the record carries, withholds the record's
/// `removal_command`: `rm -rf` deletes what that walk found. Nothing is walked here.
enum SubmoduleWalkVeto {
    static let filename = "submodule-walks.json"

    /// Path to (when the walk started, what it said), for every walk that is not clean. A
    /// document that does not read vetoes nothing: the record's own walk still stands, and the
    /// daemon writes this file only to add a later walk.
    static func vetoes(from data: Data?) -> [String: (started: Date?, found: String)] {
        guard let data,
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              object["schema"] as? Int == 1,
              let walks = object["walks"] as? [String: Any]
        else { return [:] }
        var found: [String: (started: Date?, found: String)] = [:]
        for (path, value) in walks {
            let walk = value as? [String: Any] ?? [:]
            let held = walk["submodule_local_work"]
            if let list = held as? [Any], list.isEmpty { continue }
            let started = (walk["walked_utc"] as? String).flatMap {
                ISO8601DateFormatter().date(from: $0)
            }
            let words = (held as? [String]).map { $0.joined(separator: "; ") }
                ?? "the submodules could not be read"
            found[path] = (started, words)
        }
        return found
    }

    /// `report` with each vetoed record's removal taken away and the reason in its note. A walk
    /// whose stamp does not parse, or a record whose own walk time does not, vetoes: which came
    /// first cannot be told, and the walk that withholds is the safe one to believe.
    static func applied(
        to report: GitRepoReport, vetoes: [String: (started: Date?, found: String)]
    ) -> GitRepoReport {
        guard !vetoes.isEmpty else { return report }
        var report = report
        report.repos = report.repos.map { record in
            guard let path = record.path, let veto = vetoes[path],
                  let command = record.removalCommand, !command.isEmpty
            else { return record }
            let light = (record.submoduleWalkedUTC ?? report.generatedUTC).flatMap {
                ISO8601DateFormatter().date(from: $0)
            }
            if let started = veto.started, let light, started < light { return record }
            var withheld = record
            withheld.removalCommand = nil
            withheld.removalNote = "not offered: a Re-check read the submodules again since the "
                + "Git light did and found " + veto.found
            return withheld
        }
        return report
    }
}

/// The four preference calls the skip list makes, which `UserDefaults` already answers.
///
/// A protocol so a test can hand over a dictionary instead of a preference domain. The obvious
/// alternative, `UserDefaults(suiteName:)` emptied with `removePersistentDomain` in tearDown,
/// still leaves an empty plist in `~/Library/Preferences` for every test that ran, because
/// cfprefsd keeps the file of a domain it has emptied.
protocol PreferenceStore: AnyObject {
    func object(forKey defaultName: String) -> Any?
    func set(_ value: Any?, forKey defaultName: String)
    func removeObject(forKey defaultName: String)
    func objectIsForced(forKey key: String) -> Bool
}

extension UserDefaults: PreferenceStore {}

/// Reading a list-valued preference the way the daemon reads it.
enum PreferenceList {
    /// A bare string is one entry, and blank entries mean nothing. Reading either differently
    /// would show a repo one way that the daemon treats another.
    static func entries(_ key: String, in defaults: PreferenceStore) -> [String] {
        entries(of: defaults.object(forKey: key))
    }

    /// The same reading of a value from any layer, config.json's included.
    static func entries(of value: Any?) -> [String] {
        let raw: [Any]
        switch value {
        case let single as String:
            raw = [single]
        case let list as [Any]:
            // Non-string elements are dropped rather than failing the read: `stringArray`
            // answers nil for a mixed array, which would read as an empty list.
            raw = list
        default:
            raw = []
        }
        // Strings only, and only ones with something in them besides whitespace.
        return raw.compactMap { $0 as? String }.filter {
            !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }

    /// A profile owns the key, so a write would succeed and change nothing - CFPreferences
    /// resolves the managed layer first.
    static func isManaged(_ key: String, in defaults: PreferenceStore) -> Bool {
        defaults.objectIsForced(forKey: key)
    }
}

/// `config.json` in the support folder, read for the layer the preference domain outranks.
enum ConfigFile {
    enum Load {
        case missing
        /// Present and not a JSON object. The daemon stops on this rather than run without it.
        case unreadable
        case loaded([String: Any])
    }

    static func load(from url: URL) -> Load {
        guard FileManager.default.fileExists(atPath: url.path) else { return .missing }
        guard let data = try? Data(contentsOf: url),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return .unreadable }
        return .loaded(root)
    }
}

/// A list setting resolved as `dtconfig.load_config` resolves it, under `git` in config.json
/// unless `section` names another. The preference key, when set at all, replaces config.json's
/// list whole rather than merging with it, so the domain's list is the answer even when it is
/// empty, and config.json's is the answer only without it.
struct LayeredList: Equatable {
    enum Source: Equatable {
        case domain
        case configJSON
        /// No domain key, and config.json could not be read: what it lists is unknown.
        case configUnreadable
    }

    /// What the daemon will use; empty when `source` is `configUnreadable`.
    let entries: [String]
    /// What config.json lists, whichever layer won.
    let configEntries: [String]
    let source: Source

    static func resolve(
        _ key: String, configKey: String, in defaults: PreferenceStore, config: ConfigFile.Load,
        section: String = "git"
    ) -> LayeredList {
        var configEntries: [String] = []
        if case .loaded(let root) = config, let block = root[section] as? [String: Any] {
            configEntries = PreferenceList.entries(of: block[configKey])
        }
        if defaults.object(forKey: key) != nil {
            return LayeredList(
                entries: PreferenceList.entries(key, in: defaults), configEntries: configEntries,
                source: .domain
            )
        }
        if case .unreadable = config {
            return LayeredList(entries: [], configEntries: [], source: .configUnreadable)
        }
        return LayeredList(entries: configEntries, configEntries: configEntries, source: .configJSON)
    }

    /// Writes `list` as the new value of `key`, given what it resolved to before the click.
    ///
    /// Removing the key hands the list to config.json, so it is removed only when config.json
    /// was read: an unreadable one has no list to match, `configEntries` is `[]` only for want of
    /// one, and the daemon stops on it. The domain keeps the value, `[]` included.
    static func store(
        _ list: [String], key: String, over layered: LayeredList, config: ConfigFile.Load,
        in defaults: PreferenceStore
    ) -> PreferenceListWrite {
        var configRead = true
        if case .unreadable = config { configRead = false }
        guard !(configRead && list == layered.configEntries) else {
            defaults.removeObject(forKey: key)
            return .removed
        }
        defaults.set(list, forKey: key)
        return .stored(list)
    }
}

/// What one click on a list the tab writes did.
enum PreferenceListWrite: Equatable {
    /// Written to the domain, config.json's entries included when the domain had no key:
    /// the key replaces config.json's list, so writing only the click would drop the rest.
    case stored([String])
    /// What is left is exactly config.json's list, so the key was removed and config.json
    /// decides again; an empty array left behind is a value somebody has to find and
    /// delete. `[]` is stored instead when config.json lists anything, since removing the
    /// key would bring those entries back, and when config.json could not be read, since
    /// removing the key would hand the list to a file the daemon refuses to run with.
    case removed
    case refusedManaged
    /// A record with no path cannot be named in the list at all.
    case refusedNoPath
    /// No domain key and an unreadable config.json: the first write would replace a list
    /// nobody could read.
    case refusedConfigUnreadable
}

/// What parking a repo re-checks at once, so a parked repo stops blocking light 2 now rather
/// than at the next git check, which can be hours away.
///
/// Only the categories that list the repo are asked, each with `--path`: the daemon's re-check
/// drops a parked repo's item without inspecting it, so nothing asks a remote or reads a
/// credential, and an item of another repo is left exactly as the last light measured it.
enum ParkRecheck {
    /// The categories whose items are checkouts the git light walks. `PARKABLE_CATEGORIES` in
    /// resolutions.py, which a test compares with this list.
    static let parkable = ["git-repos", "duplicate-recipe-repos", "reference-clones"]

    /// The parkable categories whose findings list `path`, in `parkable`'s order.
    static func categories(holding path: String, in report: ResolutionReport?) -> [String] {
        guard let report else { return [] }
        let wanted = (path as NSString).standardizingPath
        // A filter keeping each parkable category that has an item at the parked path.
        return parkable.filter { category in
            report.resolutions.contains { finding in
                finding.category == category && finding.items.contains {
                    ($0.path as NSString).standardizingPath == wanted
                }
            }
        }
    }

    /// One line for the tab's notice. Anything but cleared is named with the daemon's own note,
    /// because "could not tell" and "still listed" are the answers a person has to act on.
    static func summary(name: String, results: [(category: String, outcome: RecheckOutcome)])
        -> String {
        // The results whose verdict is not cleared.
        let unsettled = results.filter { $0.outcome.verdict != .cleared }
        guard !unsettled.isEmpty else {
            let asked = results.map(\.category).joined(separator: ", ")
            return "Parked \(name): re-checked \(asked), and no finding lists it now."
        }
        // One clause per category that did not clear, saying which answer it gave.
        let clauses = unsettled.map { result in
            let answer = result.outcome.verdict == .open ? "still lists it" : "could not tell"
            return "\(result.category) \(answer) (\(result.outcome.note))"
        }
        return "Parked \(name), but " + clauses.joined(separator: "; ") + "."
    }
}

/// The `GitIgnoreRepos` preference: repos the git light does not inspect at all, which the
/// Repositories tab's *Check* box writes.
///
/// It names repos two ways, matched exactly as `checks_git.parked_matcher` matches them: an
/// entry containing a `/` or starting with `~` is a path, and any other entry is a folder name that
/// parks every repo of that name in every root. The tab writes paths, so two checkouts sharing a
/// folder name are parked one at a time.
///
/// Written through the store it is handed - `UserDefaults.standard` in the app - which is the
/// same domain `defaults` edits and the daemon reads through CFPreferences, exactly as the tool
/// paths are written.
enum RepoIgnoreList {
    static let preferenceKey = "GitIgnoreRepos"
    static let configKey = "ignore_repos"

    static func entries(in defaults: PreferenceStore) -> [String] {
        PreferenceList.entries(preferenceKey, in: defaults)
    }

    static func resolved(in defaults: PreferenceStore, config: ConfigFile.Load) -> LayeredList {
        LayeredList.resolve(preferenceKey, configKey: configKey, in: defaults, config: config)
    }

    static func isManaged(in defaults: PreferenceStore) -> Bool {
        PreferenceList.isManaged(preferenceKey, in: defaults)
    }

    static func isPath(_ entry: String) -> Bool {
        let text = entry.trimmingCharacters(in: .whitespacesAndNewlines)
        return text.contains("/") || text.hasPrefix("~")
    }

    /// Whether any entry names `path`, by path or by folder name.
    static func parks(_ path: String, in list: [String]) -> Bool {
        guard !path.isEmpty else { return false }
        return list.contains { names($0, path) }
    }

    private static func names(_ entry: String, _ path: String) -> Bool {
        // Trimmed, as `checks_git.parked_matcher` trims it, so the tab and the light agree on
        // what an entry parks; a path with leading or trailing whitespace is unsupported on both
        // sides. Decision: *The Settings window writes only what the daemon can verify
        // before it is written*.
        let text = entry.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return false }
        if isPath(text) {
            return UpstreamSkipList.normalized(text) == UpstreamSkipList.normalized(path)
        }
        var trimmed = path
        while trimmed.count > 1, trimmed.hasSuffix("/") {
            trimmed.removeLast()
        }
        return (trimmed as NSString).lastPathComponent.lowercased() == text.lowercased()
    }

    /// The list after one *Check* click. Unticking appends the record's spelling once; ticking
    /// removes every entry that names the repo, path or folder name, so a hand-written name entry
    /// cannot leave the box ticked and the repo parked. A name entry parks every repo of that
    /// name, so ticking one of them checks all of them; `set` reports which entries went.
    static func updated(_ list: [String], path: String, checking: Bool) -> [String] {
        if checking {
            return list.filter { !names($0, path) }
        }
        return parks(path, in: list) ? list : list + [path]
    }

    typealias Write = PreferenceListWrite

    @discardableResult
    static func set(
        checking: Bool, for path: String, in defaults: PreferenceStore,
        config: ConfigFile.Load = .missing
    ) -> Write {
        guard !path.isEmpty else { return .refusedNoPath }
        guard !isManaged(in: defaults) else { return .refusedManaged }
        let layered = resolved(in: defaults, config: config)
        guard layered.source != .configUnreadable else { return .refusedConfigUnreadable }
        let list = updated(layered.entries, path: path, checking: checking)
        return LayeredList.store(
            list, key: preferenceKey, over: layered, config: config, in: defaults
        )
    }
}

/// The `GitOverrideRepoHelpers` preference: repos whose remote downtimer asks without the repo's
/// own credential helpers, which the Repositories tab's *Unsafe* box writes.
///
/// Stored as the exceptions. Every repo is *Unsafe* - today's behavior, its own helper runs when
/// the remote asks to log in - until it is unticked, which appends its path here; the daemon then
/// empties `credential.helper` and `core.askPass` for that repo's asks and keeps only the system
/// and global ones (`checks_git.helper_override_arguments`). Paths only, compared after the same
/// normalization as `GitUpstreamSkipRepos`, because `checks_git.override_helper_repos` reads it
/// that way: there is no folder-name form.
enum HelperOverrideList {
    static let preferenceKey = "GitOverrideRepoHelpers"
    static let configKey = "override_repo_helpers"

    static func resolved(in defaults: PreferenceStore, config: ConfigFile.Load) -> LayeredList {
        LayeredList.resolve(preferenceKey, configKey: configKey, in: defaults, config: config)
    }

    static func isManaged(in defaults: PreferenceStore) -> Bool {
        PreferenceList.isManaged(preferenceKey, in: defaults)
    }

    /// The list after one click on a box, or on the header control for every repo at once.
    /// Ticking removes every entry naming one of `paths`; unticking appends each path not yet
    /// named, in the record's own spelling, so the daemon matches the string it wrote.
    static func updated(_ list: [String], paths: [String], unsafe: Bool) -> [String] {
        let wanted = Set(paths.map(UpstreamSkipList.normalized))
        if unsafe {
            // The entries naming none of the clicked repos.
            return list.filter { !wanted.contains(UpstreamSkipList.normalized($0)) }
        }
        var result = list
        var named = Set(list.map(UpstreamSkipList.normalized))
        for path in paths where named.insert(UpstreamSkipList.normalized(path)).inserted {
            result.append(path)
        }
        return result
    }

    /// One write for any number of repos, so the header control changes the whole list at once.
    @discardableResult
    static func set(
        unsafe: Bool, for paths: [String], in defaults: PreferenceStore,
        config: ConfigFile.Load = .missing
    ) -> PreferenceListWrite {
        // The paths that can be named; a record with none cannot be.
        let named = paths.filter { !$0.isEmpty }
        guard !named.isEmpty else { return .refusedNoPath }
        guard !isManaged(in: defaults) else { return .refusedManaged }
        let layered = resolved(in: defaults, config: config)
        guard layered.source != .configUnreadable else { return .refusedConfigUnreadable }
        let list = updated(layered.entries, paths: named, unsafe: unsafe)
        return LayeredList.store(
            list, key: preferenceKey, over: layered, config: config, in: defaults
        )
    }
}

/// The `GitToolchainRepos` preference: repos whose pre-commit hooks and Terraform providers are
/// checked, which the Repositories tab's *Tools* box writes.
///
/// Stored as the opt-ins, empty by default: no repo produces a `terraform` or `pre-commit` row
/// until it is ticked, and none of those rows fails a light either way. Paths only, compared after
/// the same normalization as `GitOverrideRepoHelpers`, because `toolchain_scope.opted_in_repos`
/// reads it that way. Essentials leaves the key open.
enum ToolchainRepoList {
    static let preferenceKey = "GitToolchainRepos"
    static let configKey = "toolchain_repos"

    static func resolved(in defaults: PreferenceStore, config: ConfigFile.Load) -> LayeredList {
        LayeredList.resolve(preferenceKey, configKey: configKey, in: defaults, config: config)
    }

    static func isManaged(in defaults: PreferenceStore) -> Bool {
        PreferenceList.isManaged(preferenceKey, in: defaults)
    }

    /// The list after one click: ticking appends the record's spelling once, unticking removes
    /// every entry naming the repo.
    static func updated(_ list: [String], path: String, checked: Bool) -> [String] {
        let wanted = UpstreamSkipList.normalized(path)
        // The entries naming some other repo.
        let others = list.filter { UpstreamSkipList.normalized($0) != wanted }
        return checked ? (others.count == list.count ? list + [path] : list) : others
    }

    @discardableResult
    static func set(
        checked: Bool, for path: String, in defaults: PreferenceStore,
        config: ConfigFile.Load = .missing
    ) -> PreferenceListWrite {
        guard !path.isEmpty else { return .refusedNoPath }
        guard !isManaged(in: defaults) else { return .refusedManaged }
        let layered = resolved(in: defaults, config: config)
        guard layered.source != .configUnreadable else { return .refusedConfigUnreadable }
        let list = updated(layered.entries, path: path, checked: checked)
        return LayeredList.store(
            list, key: preferenceKey, over: layered, config: config, in: defaults
        )
    }
}

/// The two topics the Repositories tab's switches narrow the table by. The raw value is the
/// daemon's word in a record's `topics`.
enum RepoTopic: String, CaseIterable {
    case preCommit = "pre-commit"
    case terraform

    var title: String {
        switch self {
        case .preCommit: return "Pre-commit"
        case .terraform: return "Terraform"
        }
    }

    /// The rows a set of switches shows: all of them with none on, else each row that has any
    /// topic switched on. A row whose record predates the field has no topic to match.
    static func filtered(_ rows: [RepositoryRow], showing topics: Set<RepoTopic>) -> [RepositoryRow] {
        guard !topics.isEmpty else { return rows }
        let wanted = Set(topics.map(\.rawValue))
        // The rows with at least one topic switched on.
        return rows.filter { !wanted.isDisjoint(with: $0.record.topics ?? []) }
    }
}

/// The `GitUpstreamSkipRepos` preference: repos whose remote downtimer should not ask. Set from
/// the command line only; the Repositories tab reads it to say so and never writes it.
enum UpstreamSkipList {
    static let preferenceKey = "GitUpstreamSkipRepos"
    static let configKey = "upstream_skip_repos"

    static func resolved(in defaults: PreferenceStore, config: ConfigFile.Load) -> LayeredList {
        LayeredList.resolve(preferenceKey, configKey: configKey, in: defaults, config: config)
    }

    /// The form two spellings of one path compare equal in: tilde expanded, trailing slash
    /// removed, symlinks resolved. Comparison only - what is *stored* is the record's own
    /// spelling, so the daemon matches an entry against the string it wrote itself.
    ///
    /// `resolvingSymlinksInPath` also drops a leading `/private` where the result still exists,
    /// so `/private/tmp/x` and `/tmp/x` both come out as `/tmp/x`; Python's `realpath` goes the
    /// other way and both come out as `/private/tmp/x`. The canonical forms differ and equality
    /// agrees, which is all a membership test needs and why nothing normalized is ever written.
    static func normalized(_ path: String) -> String {
        // `URL(fileURLWithPath: "")` is the working directory, which no entry ever names.
        guard !path.isEmpty else { return "" }
        var trimmed = (path as NSString).expandingTildeInPath
        while trimmed.count > 1, trimmed.hasSuffix("/") {
            trimmed.removeLast()
        }
        return URL(fileURLWithPath: trimmed).resolvingSymlinksInPath().path
    }

    static func entries(in defaults: PreferenceStore) -> [String] {
        PreferenceList.entries(preferenceKey, in: defaults)
    }

    static func contains(_ path: String, in list: [String]) -> Bool {
        let wanted = normalized(path)
        return list.contains { normalized($0) == wanted }
    }
}

/// The words the Repositories table uses, kept apart from the view so each can be asserted.
enum RepositoryWording {
    static let unknown = "unknown"

    /// A remediation class in plain words. Shortened from the daemon's own finding titles, which
    /// are sentences written for a row that names many repos at once.
    ///
    /// An unrecognized class is shown as it was written. Dropping it, or folding it into
    /// "other", would hide the one row that says the app and the daemon disagree.
    static func state(_ remediationClass: String?) -> String {
        guard let raw = remediationClass, !raw.isEmpty else { return unknown }
        switch raw {
        case "clean": return "clean"
        case "unpushed_commits": return "unpushed commits"
        case "dirty_tree": return "uncommitted changes"
        case "pushed_topic_branch": return "off default, nothing unpushed"
        case "unmeasured_topic_branch": return "off default, unmeasured"
        case "behind_upstream": return "behind upstream"
        case "fork_behind_project": return "behind its upstream project"
        case "upstream_unknown": return "upstream not asked"
        case "upstream_declined": return "upstream not asked, by choice"
        case "autopkg_recipe_repo": return "recipe repo drifted"
        case "other": return "other"
        default: return raw
        }
    }

    static let parked = "parked"
    static let notInspected = "not inspected"
    /// What a repo `GitUpstreamSkipRepos` names shows, naming the key because the command line is
    /// the only place it is set.
    static let upstreamSkipped = "remote not asked (\(UpstreamSkipList.preferenceKey))"

    /// The State column. A parked repo's record measured nothing, so its state is the one thing
    /// known about it; a change of *Check* since the artifact was written is named as pending,
    /// because the measured state on screen came from a check that ran under the other setting.
    static func state(_ record: GitRepoRecord, parkedInReport: Bool, checked: Bool) -> String {
        switch (parkedInReport, checked) {
        case (true, false): return parked
        case (true, true): return "parked until the next git check"
        case (false, false): return "parked from the next git check"
        case (false, true): return state(record.remediationClass)
        }
    }

    /// The Upstream column: what the last git check did, and what will change.
    ///
    /// A setting wins only about the future. A repo named in `GitUpstreamSkipRepos` since the
    /// artifact was written still shows what the last check did, with the change named as
    /// pending - claiming "not asked" outright would describe a check that has not run yet.
    ///
    /// `upstream_age_hours` was measured when the artifact was written, so the artifact's own
    /// age is added: an "asked 1h ago" read from a three-hour-old file was asked four hours ago.
    static func upstream(
        _ record: GitRepoRecord, skipped: Bool, generatedUTC: String?, now: Date
    ) -> String {
        let state = record.upstreamState ?? ""
        if skipped {
            return state == "declined"
                ? upstreamSkipped
                : upstreamSkipped + ", from the next git check"
        }
        switch state {
        case "":
            return unknown
        case "asked":
            guard let hours = record.upstreamAgeHours else { return "asked" }
            let written = generatedUTC.flatMap { ISO8601DateFormatter().date(from: $0) }
            let sinceWritten = written.map { max(0, now.timeIntervalSince($0)) } ?? 0
            return "asked " + AppDelegate.relativeAge(seconds: Int(hours * 3600 + sinceWritten))
        case "stale", "not_asked":
            return "not asked: " + skipDetail(record)
        case "declined":
            // Removed from the skip list since the last check declined it.
            return upstreamSkipped + " until the next git check"
        default:
            return state
        }
    }

    /// The daemon's prose when it gave some, its key when it gave only that.
    private static func skipDetail(_ record: GitRepoRecord) -> String {
        if let detail = record.upstreamSkipDetail, !detail.isEmpty { return detail }
        if let reason = record.upstreamSkipReason, !reason.isEmpty { return reason }
        return "no reason recorded"
    }

    static func localWork(_ value: String?) -> String {
        guard let value, !value.isEmpty else { return unknown }
        return value
    }

    /// The parent directory, with the home directory written as `~`.
    static func location(of path: String, home: String) -> String {
        guard !path.isEmpty else { return "" }
        return abbreviated((path as NSString).deletingLastPathComponent, home: home)
    }

    static func abbreviated(_ path: String, home: String) -> String {
        let root = home.count > 1 && home.hasSuffix("/") ? String(home.dropLast()) : home
        guard !root.isEmpty, root != "/" else { return path }
        if path == root { return "~" }
        guard path.hasPrefix(root + "/") else { return path }
        return "~" + path.dropFirst(root.count)
    }
}

/// One table row, with every cell already in words.
struct RepositoryRow: Equatable {
    let record: GitRepoRecord
    /// The record's own spelling, which is what `GitIgnoreRepos` stores. Empty when absent.
    let path: String
    /// Computed once per reload, because the navigation and the membership test both compare in
    /// this form and resolving symlinks touches the filesystem.
    let normalizedPath: String
    let name: String
    let location: String
    let state: String
    let upstream: String
    let localWork: String
    /// The *Check* box: false when `GitIgnoreRepos` names the repo now, whatever the artifact says.
    let checked: Bool
    /// The artifact listed it under `parked`, so nothing in its record was measured.
    let parkedInReport: Bool
    /// `GitUpstreamSkipRepos` names it now. Read-only here: the key is set from the command line.
    let upstreamSkipped: Bool
    /// False under a managed profile, and for a record with no path to name in the list.
    let canToggle: Bool
    /// The *Unsafe* box: false when `GitOverrideRepoHelpers` names the repo now, so its asks run
    /// without its own credential helpers.
    var unsafe = true
    /// `canToggle` for the *Unsafe* box, whose key a profile can manage on its own.
    var canToggleUnsafe = false
    /// The *Tools* box: true when `GitToolchainRepos` names the repo now.
    var toolchain = false
    /// `canToggle` for the *Tools* box, whose key a profile can manage on its own.
    var canToggleToolchain = false

    static func rows(
        from report: GitRepoReport, ignoreList: [String], skipList: [String], managed: Bool,
        home: String, now: Date, overrideList: [String] = [], helpersManaged: Bool = false,
        toolchainList: [String] = [], toolchainManaged: Bool = false
    ) -> [RepositoryRow] {
        let skipped = Set(skipList.map(UpstreamSkipList.normalized))
        let overridden = Set(overrideList.map(UpstreamSkipList.normalized))
        let opted = Set(toolchainList.map(UpstreamSkipList.normalized))
        // A tuple per record saying which list it came from: parked records follow the measured
        // ones, and the sort puts every row in its place afterwards.
        let sources = report.repos.map { ($0, false) } + report.parked.map { ($0, true) }
        return sources.map { record, parkedInReport in
            let path = record.path ?? ""
            let normalizedPath = path.isEmpty ? "" : UpstreamSkipList.normalized(path)
            let isSkipped = !path.isEmpty && skipped.contains(normalizedPath)
            let checked = !RepoIgnoreList.parks(path, in: ignoreList)
            // The daemon names a repo by its directory, so the fallback is the same name rather
            // than an invented one.
            let name = record.name.flatMap { $0.isEmpty ? nil : $0 }
                ?? (path.isEmpty ? RepositoryWording.unknown : (path as NSString).lastPathComponent)
            // A parked record claims nothing: no upstream, and local work unknown rather than
            // the daemon's absent field read as anything reassuring.
            let upstream = parkedInReport
                ? RepositoryWording.notInspected
                : RepositoryWording.upstream(
                    record, skipped: isSkipped, generatedUTC: report.generatedUTC, now: now
                )
            return RepositoryRow(
                record: record,
                path: path,
                normalizedPath: normalizedPath,
                name: name,
                location: RepositoryWording.location(of: path, home: home),
                state: RepositoryWording.state(
                    record, parkedInReport: parkedInReport, checked: checked
                ),
                upstream: upstream,
                localWork: RepositoryWording.localWork(parkedInReport ? nil : record.localWork),
                checked: checked,
                parkedInReport: parkedInReport,
                upstreamSkipped: isSkipped,
                canToggle: !managed && !path.isEmpty,
                unsafe: path.isEmpty || !overridden.contains(normalizedPath),
                canToggleUnsafe: !helpersManaged && !path.isEmpty,
                toolchain: !path.isEmpty && opted.contains(normalizedPath),
                canToggleToolchain: !toolchainManaged && !path.isEmpty
            )
        }
    }
}

/// The table's columns, in display order. The raw value is the column identifier and the sort
/// descriptor key, so a header click names its column without a lookup table.
enum RepositoryColumn: String, CaseIterable {
    case check
    case unsafe
    case toolchain
    case name
    case location
    case state
    case upstream
    case localWork = "local_work"

    var title: String {
        switch self {
        case .check: return "Check"
        case .unsafe: return "YOLO"
        case .toolchain: return "Tools"
        case .name: return "Repository"
        case .location: return "Location"
        case .state: return "State"
        case .upstream: return "Upstream"
        case .localWork: return "Local work"
        }
    }

    var width: CGFloat {
        switch self {
        // Ideal widths that, with the inset table's 17pt between columns, fit Settings' default
        // width (`SettingsWindow.contentSize`) without a horizontal scroller.
        case .check: return 44
        case .unsafe: return 44
        case .toolchain: return 44
        case .name: return 125
        case .location: return 140
        case .state: return 130
        case .upstream: return 105
        case .localWork: return 100
        }
    }
}

enum RepositorySort {
    /// Rows ordered by one column, ties broken by name and then path - ascending whatever the
    /// direction, so equal rows never swap places between two clicks on the same header.
    static func sorted(
        _ rows: [RepositoryRow], by column: RepositoryColumn, ascending: Bool
    ) -> [RepositoryRow] {
        rows.sorted { first, second in
            let primary = compare(first, second, by: column)
            if primary != .orderedSame {
                return ascending ? primary == .orderedAscending : primary == .orderedDescending
            }
            let byName = first.name.localizedStandardCompare(second.name)
            if byName != .orderedSame { return byName == .orderedAscending }
            return first.path < second.path
        }
    }

    /// One column's comparison alone, ascending, with no tie-break.
    static func compare(
        _ first: RepositoryRow, _ second: RepositoryRow, by column: RepositoryColumn
    ) -> ComparisonResult {
        switch column {
        case .check:
            // Parked first ascending: the exceptions are what this column is sorted to find.
            return ordered(first.checked ? 1 : 0, second.checked ? 1 : 0)
        case .unsafe:
            // Overridden first ascending, for the same reason: those are the exceptions.
            return ordered(first.unsafe ? 1 : 0, second.unsafe ? 1 : 0)
        case .toolchain:
            // Ticked first ascending: off is the default, so the ticked ones are the exceptions.
            return ordered(first.toolchain ? 0 : 1, second.toolchain ? 0 : 1)
        case .name:
            return first.name.localizedStandardCompare(second.name)
        case .location:
            return first.location.localizedStandardCompare(second.location)
        case .state:
            return first.state.localizedStandardCompare(second.state)
        case .upstream:
            // By meaning, not by text: compared as strings, "asked 5m ago" sorts after "asked 2h
            // ago". Asked first and freshest first, then the ones nothing asked.
            let byRank = ordered(upstreamRank(first), upstreamRank(second))
            if byRank != .orderedSame { return byRank }
            let byAge = ordered(first.record.upstreamAgeHours ?? .infinity,
                                second.record.upstreamAgeHours ?? .infinity)
            if byAge != .orderedSame { return byAge }
            return first.upstream.localizedStandardCompare(second.upstream)
        case .localWork:
            return ordered(localWorkRank(first.localWork), localWorkRank(second.localWork))
        }
    }

    private static func upstreamRank(_ row: RepositoryRow) -> Int {
        guard !row.parkedInReport else { return 5 }
        guard !row.upstreamSkipped else { return 3 }
        switch row.record.upstreamState ?? "" {
        case "asked": return 0
        case "stale": return 1
        case "not_asked": return 2
        case "declined": return 3
        default: return 4
        }
    }

    /// The daemon's own precedence for `local_work`, least to lose first: nothing found, then a
    /// read that failed with nothing found, then what deleting would lose least recoverably. A
    /// value this app does not know sorts last, since nothing here can say what it costs.
    private static func localWorkRank(_ value: String) -> Int {
        switch value {
        case "none": return 0
        case RepositoryWording.unknown: return 1
        case "uncommitted changes": return 2
        // Content or commits inside submodules, which `rm -rf` deletes with the checkout.
        case "work in submodules": return 3
        case "stash": return 4
        case "unpushed commits": return 5
        default: return 6
        }
    }

    private static func ordered<Value: Comparable>(
        _ first: Value, _ second: Value
    ) -> ComparisonResult {
        if first < second { return .orderedAscending }
        if first > second { return .orderedDescending }
        return .orderedSame
    }
}

/// Where a request to open the Repositories tab should land.
enum RepositoriesLink: Equatable {
    /// The whole list, nothing selected.
    case list
    /// One repo, selected, by the path the request named.
    case repo(String)

    static let category = "git-repos"
    /// The notification's userInfo key. Absent means the whole list.
    static let pathKey = "path"

    /// Which outline rows offer the Repositories button, and with what selected.
    ///
    /// Only `git-repos`: the other git categories - duplicates, reference clones, pins - are
    /// about something other than one checkout's upstream, and the tab has nothing to add.
    static func link(for node: OutlineNode?) -> RepositoriesLink? {
        switch node {
        case .light(let key, _, _, _):
            return key == "git" ? .list : nil
        case .finding(let resolution):
            return resolution.category == category ? .list : nil
        case .item(let entry, let parent), .entry(let entry, let parent):
            guard parent.category == category else { return nil }
            return entry.path.isEmpty ? .list : .repo(entry.path)
        case .verified(let group):
            return group.category == category ? .list : nil
        case .verifiedItem(let entry, let parent):
            guard parent.category == category else { return nil }
            return entry.path.isEmpty ? .list : .repo(entry.path)
        case .thing, .confirmed, .resolved, .notCompared, .notComparedGroup, .notComparedItem,
             .none:
            return nil
        }
    }

    var userInfo: [String: String]? {
        guard case .repo(let path) = self else { return nil }
        return [Self.pathKey: path]
    }

    init(userInfo: [AnyHashable: Any]?) {
        if let path = userInfo?[Self.pathKey] as? String, !path.isEmpty {
            self = .repo(path)
        } else {
            self = .list
        }
    }

    /// The row to select, or nil for nothing: the whole list, or a path the last git check did
    /// not record. Never the nearest match - selecting some other repo would put its removal
    /// command under the operator's hand while they believe it is the one they asked for.
    func row(in rows: [RepositoryRow]) -> Int? {
        guard case .repo(let path) = self, !path.isEmpty else { return nil }
        let wanted = UpstreamSkipList.normalized(path)
        return rows.firstIndex { !$0.path.isEmpty && $0.normalizedPath == wanted }
    }
}

/// The Resolution window's open button on a row with a path, decided in one place so the title,
/// the help tag and the click cannot disagree about which of three things it does:
///
/// - a checkout reads *Open in Terminal*, because what follows a repo row is `git` - the copied
///   command lands in that directory, and looking before running it means `git status` there;
/// - an `unused-apps` item reads *Open App*, because opening an app is what the disuse check
///   measures, so for one worth keeping the launch is the remedy and *Re-check This* clears it;
/// - a command-line tool's item the daemon composed a remove command for reads *Copy Remove
///   Command(s)*, because an unused tool left on disk is what that row is about, and copying is
///   all the button does: the command is pasted and run by the operator, never by the window;
/// - an override autopkg refuses on trust reads *Copy Trust Command*, copying the daemon's
///   `autopkg update-trust-info` for it: the step after the review its *Copy Command* hands over;
/// - anything else reads *Reveal in Finder*, except a receipt in the receipt database, which gets
///   no button at all (`target(path:)`).
///
/// An unused app with a remove command gets both: *Copy Remove Command* as the main button and
/// *Open App* beside it (`launchBeside`), since either can be the answer for that row.
///
/// Option turns any of the first four into *Reveal in Finder*, which is all the last offers.
/// None of them runs anything destructive - Terminal opens on a folder with nothing typed into
/// it, an app launches as a double-click in Finder would, and a copied command sits on the
/// pasteboard - which keeps *Nothing destructive is ever run for you* true.
enum PathRowButton {
    enum Kind: Equatable {
        case repository
        case application
        /// The daemon's `remove_command` for the tool, and its `remove_note`.
        case removableTool(command: String, note: String)
        /// The daemon's `retrust_command` for a refused override.
        case retrust(command: String)
        case location
    }

    enum Action: Equatable {
        case openInTerminal(String)
        case openApplication(String)
        case copyRemoveCommand(String)
        case copyTrustCommand(String)
        case revealInFinder(String)
    }

    /// The categories whose remedy is to launch the app their item names: an unused app is
    /// cleared by using it, and a self-updating one updates once it is running.
    static let launchCategories: Set<String> = ["unused-apps", "self-updating"]
    static let openAppTitle = localized("Open App")
    static let removeTitle = localized("Copy Remove Command")
    static let removeTitlePlural = localized("Copy Remove Commands")
    static let retrustTitle = localized("Copy Trust Command")
    static let optionToolTip = localized("Hold Option to reveal in Finder instead")
    /// How the daemon chains the steps of one removal, so the title can say how many there are.
    static let removeStepSeparator = " && "
    /// The receipt directories osquery's `package_receipts` reads outside Apple's own, the first
    /// under both spellings: `/var` is a link to `/private/var`.
    static let receiptDirectories = [
        "/private/var/db/receipts/", "/var/db/receipts/", "/Library/Receipts/",
    ]

    /// The path the button acts on, or nil when the row gets no button. A receipt plist is the
    /// record of an install, not the install: revealing it pointed at nothing a person acts on
    /// in Finder and read as a suggestion to delete it. Where a receipt has a remedy it is the
    /// row's command, `pkgutil --forget`, which removes the record properly.
    static func target(path: String?) -> String? {
        guard let path else { return nil }
        return receiptDirectories.contains { path.hasPrefix($0) } ? nil : path
    }

    /// Which of the kinds the row is. An app is decided by category *and* disk: a bundle under the
    /// App Store or munki rows is the thing being audited, and stays a reveal so that looking at it
    /// never launches it; a bundle gone since the check ran has nothing to launch.
    static func kind(
        category: String?, path: String, removal: (command: String, note: String)? = nil,
        retrust: String? = nil,
        entry: (String) -> RepoRowButton.Entry = RepoRowButton.entry(atPath:)
    ) -> Kind {
        // Only a non-empty command: an item the daemon looked at and found no safe command for
        // keeps *Reveal in Finder* and no Option swap.
        if let removal, !removal.command.isEmpty {
            return .removableTool(command: removal.command, note: removal.note)
        }
        if let retrust, !retrust.isEmpty { return .retrust(command: retrust) }
        if let category, launchCategories.contains(category), path.hasSuffix(".app"),
            entry(path) == .directory {
            return .application
        }
        return RepoRowButton.isRepository(path, entry: entry) ? .repository : .location
    }

    /// The app to launch from *Open App* beside the main button, or nil. Only where the main
    /// button became *Copy Remove Command* on a row whose remedy is a launch: an unused app
    /// worth keeping is still cleared by opening it, and removing it is the other answer, so
    /// both stay one click away. Any other row already says all it does with one button.
    static func launchBeside(
        category: String?, path: String, kind: Kind,
        entry: (String) -> RepoRowButton.Entry = RepoRowButton.entry(atPath:)
    ) -> String? {
        guard case .removableTool = kind, let category, launchCategories.contains(category),
            path.hasSuffix(".app"), entry(path) == .directory
        else { return nil }
        return path
    }

    static func title(kind: Kind, optionHeld: Bool) -> String {
        switch (kind, optionHeld) {
        case (.repository, false): return RepoRowButton.openTitle
        case (.application, false): return openAppTitle
        case (.removableTool(let command, _), false):
            return command.contains(removeStepSeparator) ? removeTitlePlural : removeTitle
        case (.retrust, false): return retrustTitle
        default: return RepoRowButton.revealTitle
        }
    }

    /// Only a row with a second action has anything to point at. A removal's help tag says what
    /// the command does first, since the title cannot.
    static func toolTip(kind: Kind) -> String? {
        switch kind {
        case .location: return nil
        case .removableTool(_, let note):
            return note.isEmpty ? optionToolTip : note + " " + optionToolTip + "."
        default: return optionToolTip
        }
    }

    /// Decided from the modifier state at the click, not from the title: a title that missed a
    /// `flagsChanged` is stale, and the click is what the operator meant.
    static func action(path: String, kind: Kind, optionHeld: Bool) -> Action {
        switch (kind, optionHeld) {
        case (.repository, false): return .openInTerminal(path)
        case (.application, false): return .openApplication(path)
        case (.removableTool(let command, _), false): return .copyRemoveCommand(command)
        case (.retrust(let command), false): return .copyTrustCommand(command)
        default: return .revealInFinder(path)
        }
    }

    /// Launches the app at `path`, revealing it in Finder instead when the launch fails, so the
    /// click always lands somewhere and says why in the log.
    ///
    /// `open` is handed the bundle and calls back on the main actor with the error, if any. In the
    /// app it is `NSWorkspace.openApplication`, never `open -a` through a shell: the row's copied
    /// command is for a human, and the window runs no command.
    @MainActor
    static func openApplication(
        _ path: String,
        open: (_ application: URL, _ finished: @escaping @MainActor (Error?) -> Void) -> Void,
        reveal: @escaping @MainActor (String) -> Void,
        log: @escaping @MainActor (String) -> Void
    ) {
        let application = URL(fileURLWithPath: path, isDirectory: true)
        open(application) { error in
            guard let error else { return }
            log("\(path) did not launch: \(error.localizedDescription); revealed it instead")
            reveal(path)
        }
    }
}

/// The checkout half of `PathRowButton`: whether a path is one, and opening a terminal on it.
enum RepoRowButton {
    enum Entry: Equatable {
        case missing
        case file
        case directory
    }

    /// The terminal of last resort, named in the log when not even it is installed. Which
    /// terminal opens is `TerminalChoice.resolve()`'s answer.
    static let terminalBundleIdentifier = TerminalChoice.fallbackBundleIdentifier
    static let openTitle = localized("Open in Terminal")
    static let revealTitle = localized("Reveal in Finder")

    /// What is at `path` on disk, following symlinks as `fileExists` does.
    static func entry(atPath path: String) -> Entry {
        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory) else {
            return .missing
        }
        return isDirectory.boolValue ? .directory : .file
    }

    /// A directory containing `.git`, whichever kind: a clone has a directory there, and a linked
    /// worktree or a submodule has a one-line file naming where its repository lives. Testing
    /// for the directory alone would send exactly those rows to Finder.
    ///
    /// Decided from the disk rather than from the row's category, because checkouts arrive under
    /// several - `git-repos`, `duplicate-recipe-repos`, the recipe repos - and the row's path is
    /// the same kind of thing in all of them. An app bundle or a file has no `.git` and stays a
    /// reveal; so does a path that is gone, which Terminal could not open either.
    static func isRepository(
        _ path: String, entry: (String) -> Entry = RepoRowButton.entry(atPath:)
    ) -> Bool {
        guard !path.isEmpty, entry(path) == .directory else { return false }
        return entry((path as NSString).appendingPathComponent(".git")) != .missing
    }

    /// Opens `path` in a new terminal window, revealing it in Finder instead when no terminal can
    /// be found or the open fails, so the click always lands somewhere and says why in the log.
    /// `locate` is `TerminalChoice.resolve()`'s application: the preference, the Mac's default
    /// terminal, then Terminal, so nil means not even Terminal is installed.
    ///
    /// `open` is handed the folder and the terminal and calls back on the main actor with the error,
    /// if any. In the app it is Launch Services, never AppleScript: `do script` is an Apple Event
    /// of the app's own, and would raise the Automation prompt this app must never cause.
    @MainActor
    static func openInTerminal(
        _ path: String,
        locate: () -> URL?,
        open: (_ folder: URL, _ application: URL, _ finished: @escaping @MainActor (Error?) -> Void)
            -> Void,
        reveal: @escaping @MainActor (String) -> Void,
        log: @escaping @MainActor (String) -> Void
    ) {
        guard let terminal = locate() else {
            log("no application answers to \(terminalBundleIdentifier); revealed \(path) instead")
            reveal(path)
            return
        }
        let folder = URL(fileURLWithPath: path, isDirectory: true)
        open(folder, terminal) { error in
            guard let error else { return }
            log("\(terminal.path) did not open \(path): \(error.localizedDescription); "
                + "revealed it instead")
            reveal(path)
        }
    }
}

/// What the area under the table shows for the selected row.
struct RepositoryDetail: Equatable {
    let heading: String
    let lines: [String]
    /// Verbatim, or nil when the record has none - in which case the copy button is hidden
    /// rather than offering a command this app would have had to compose.
    let statusCommand: String?
    /// The status row's title, or nil when there is no status command and so no row.
    let statusLabel: String?
    let removalCommand: String?

    init(_ row: RepositoryRow, home: String) {
        var heading = row.name
        if let branch = row.record.branch, !branch.isEmpty {
            heading += " on " + branch
        }
        if !row.path.isEmpty {
            heading += "  ·  " + RepositoryWording.abbreviated(row.path, home: home)
        }
        if row.record.isRecipeRepo == true {
            heading += "  ·  AutoPkg recipe repo"
        }
        if row.parkedInReport {
            heading += "  ·  parked, not inspected by the last git check"
        }
        self.heading = heading
        var described = ["Local work: " + row.localWork] + (row.record.localWorkDetail ?? [])
        if let note = row.record.removalNote, !note.isEmpty {
            described.append("Remove from disk: " + note)
        }
        lines = described
        statusCommand = Self.verbatim(row.record.statusCommand)
        statusLabel = Self.statusLabel(row.record.statusLabel, command: statusCommand)
        removalCommand = Self.verbatim(row.record.removalCommand)
    }

    /// What a daemon that predates `status_label` gets: true of every command it could send.
    static let fallbackStatusLabel = "Status"

    /// The daemon's label for the command it chose, or the fallback. Never a label picked here
    /// from `local_work`: the daemon chooses the command by it, and a label guessed from the same
    /// field would name a command it did not send the day the two rules differ.
    static func statusLabel(_ label: String?, command: String?) -> String? {
        guard command != nil else { return nil }
        guard let label, !label.isEmpty else { return fallbackStatusLabel }
        return label
    }

    private static func verbatim(_ command: String?) -> String? {
        guard let command, !command.isEmpty else { return nil }
        return command
    }
}
