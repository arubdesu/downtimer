import Foundation

/// One package a team manages, as `team-managed.json` records it: the fields the table reads.
struct ManagedPackageRecord: Decodable, Equatable {
    let package: String
    let manager: String
    let name: String
    let displayName: String
    let team: Bool
    let putsBack: String
    let installedVersion: String
    let newerVersion: String
    let newerUnknown: String

    enum CodingKeys: String, CodingKey {
        case package, manager, name, team
        case displayName = "display_name"
        case putsBack = "puts_back"
        case installedVersion = "installed_version"
        case newerVersion = "newer_version"
        case newerUnknown = "newer_unknown"
    }

    init(from decoder: Decoder) throws {
        // Tolerant per field, as the Repositories records are: a missing string reads as empty.
        let container = try decoder.container(keyedBy: CodingKeys.self)
        func text(_ key: CodingKeys) -> String {
            (try? container.decodeIfPresent(String.self, forKey: key)) ?? ""
        }
        package = text(.package)
        manager = text(.manager)
        name = text(.name)
        displayName = text(.displayName)
        team = (try? container.decodeIfPresent(Bool.self, forKey: .team)) ?? false
        putsBack = text(.putsBack)
        installedVersion = text(.installedVersion)
        newerVersion = text(.newerVersion)
        newerUnknown = text(.newerUnknown)
    }
}

/// `team-managed.json`, which light 3's `team_managed.survey` writes beside status.json.
enum ManagedPackagesReport {
    static let supportedSchema = 1
    static let fileName = "team-managed.json"

    static var url: URL { StatusStore.supportDirectory.appendingPathComponent(fileName) }

    enum Load: Equatable {
        case missing
        case unreadable(String)
        case loaded([ManagedPackageRecord])
    }

    private struct Document: Decodable {
        let schema: Int?
        let packages: [ManagedPackageRecord]?
    }

    static func load(from url: URL) -> Load {
        guard let data = try? Data(contentsOf: url) else {
            return FileManager.default.fileExists(atPath: url.path)
                ? .unreadable("it exists but could not be read") : .missing
        }
        return decode(data)
    }

    static func decode(_ data: Data) -> Load {
        guard let document = try? JSONDecoder().decode(Document.self, from: data) else {
            return .unreadable("it is not the JSON light 3 writes")
        }
        guard document.schema == supportedSchema else {
            return .unreadable("its schema is \(document.schema.map(String.init) ?? "missing")")
        }
        return .loaded(document.packages ?? [])
    }
}

/// The three preferences the Managed Packages tab writes, each a list under `autopkg` in
/// config.json, resolved the way `dtconfig.load_config` resolves it (`LayeredList`).
enum ManagedPackageList: String, CaseIterable {
    /// Packages not checked for a newer version: every package is checked until listed here.
    case unchecked = "ManagedPackagesUnchecked"
    /// Packages the user manages: every package is its team's until listed here.
    case mine = "ManagedPackagesMine"
    /// `<package>@<version>`: that newer version is hidden until another appears.
    case snoozed = "ManagedPackagesSnoozed"

    var preferenceKey: String { rawValue }

    var configKey: String {
        switch self {
        case .unchecked: return "managed_packages_unchecked"
        case .mine: return "managed_packages_mine"
        case .snoozed: return "managed_packages_snoozed"
        }
    }

    func resolved(in defaults: PreferenceStore, config: ConfigFile.Load) -> LayeredList {
        LayeredList.resolve(
            preferenceKey, configKey: configKey, in: defaults, config: config, section: "autopkg"
        )
    }
}

/// One row of the table: a package, its manager, and the three choices made for it.
struct ManagedPackageRow: Identifiable, Equatable {
    let record: ManagedPackageRecord
    let checked: Bool
    let mine: Bool
    /// The newer version snoozed, "" for none; a snooze of an older version no longer applies.
    let snoozedVersion: String
    var id: String { record.package }

    var managerLabel: String {
        switch record.manager {
        case "munki": return "munki"
        case "carafe": return "carafe (munki)"
        case "workbrew": return "Workbrew"
        default: return record.manager
        }
    }

    /// What the Newer column says: the version, why it is unknown, or that it is snoozed.
    var newer: String {
        if !checked { return localized("not checked") }
        if !record.newerUnknown.isEmpty { return localized("unknown") }
        if record.newerVersion.isEmpty { return localized("none") }
        if snoozedVersion == record.newerVersion {
            return localized("\(record.newerVersion), snoozed")
        }
        return record.newerVersion
    }

    /// Snooze needs a newer version to set aside, and one not already set aside.
    var canSnooze: Bool {
        checked && !record.newerVersion.isEmpty && snoozedVersion != record.newerVersion
    }

    /// Who puts it back and what to run, or that the user's own commands apply.
    var consequence: String {
        if mine {
            return localized("Yours: its rows offer install and remove commands, and it fails the light while behind.")
        }
        return localized("\(record.putsBack) puts it back; no command is offered.")
    }
}

/// What Settings → Managed Packages does, kept out of the view so it can be asserted.
///
/// It lists every package a team manages - munki's items, carafe's formulae, Workbrew's
/// formulae and casks - from `team-managed.json`, and writes three per-package choices:
/// *Check*, *Mine*, and *Snooze until next version*. Each is stored as the exceptions, as the
/// Repositories tab stores *Check*: a package is checked and its team's until it is listed.
@MainActor
final class ManagedPackagesModel: ObservableObject {
    struct Environment {
        var defaults: PreferenceStore = UserDefaults.standard
        var reportURL: URL = ManagedPackagesReport.url
        var configURL: URL = AppConfig.configURL
    }

    @Published private(set) var rows: [ManagedPackageRow] = []
    @Published private(set) var load: ManagedPackagesReport.Load = .missing
    /// The last write that was refused, said under the table until the next click.
    @Published private(set) var notice: String?

    private let environment: Environment

    init(environment: Environment = Environment()) {
        self.environment = environment
        reload()
    }

    static let intro = """
        Every package a team manages on this Mac, from the last third-party check. Check looks \
        for a newer version and lists it under the package's manager. Mine says you manage it: \
        its rows then offer install and remove commands and fail the light while it is behind. \
        Left unticked, its team puts it back and its updater installs the newer version, so it \
        fails nothing. Snooze hides the newer version shown until upstream publishes another. \
        Each choice is read at the next third-party check.
        """

    var emptyMessage: String? {
        switch load {
        case .missing:
            return localized("No third-party check has listed managed packages yet.")
        case .unreadable(let why):
            return localized("team-managed.json could not be read: \(why).")
        case .loaded(let records):
            return records.contains(where: \.team)
                ? nil : localized("No team manages a package on this Mac.")
        }
    }

    func reload() {
        load = ManagedPackagesReport.load(from: environment.reportURL)
        let config = ConfigFile.load(from: environment.configURL)
        let unchecked = Set(ManagedPackageList.unchecked.resolved(in: environment.defaults, config: config).entries)
        let mine = Set(ManagedPackageList.mine.resolved(in: environment.defaults, config: config).entries)
        let snoozed = Self.snoozes(
            ManagedPackageList.snoozed.resolved(in: environment.defaults, config: config).entries
        )
        guard case .loaded(let records) = load else {
            rows = []
            return
        }
        // The team's packages, sorted by manager then name, each with its three choices.
        rows = records.filter(\.team)
            .sorted { ($0.manager, $0.name) < ($1.manager, $1.name) }
            .map { record in
                ManagedPackageRow(
                    record: record, checked: !unchecked.contains(record.package),
                    mine: mine.contains(record.package),
                    snoozedVersion: snoozed[record.package] ?? ""
                )
            }
    }

    /// {package: snoozed version} from `<package>@<version>` entries, split at the last `@`:
    /// formula names contain one (`python@3.13`) and versions do not.
    nonisolated static func snoozes(_ entries: [String]) -> [String: String] {
        var found: [String: String] = [:]
        for entry in entries {
            guard let separator = entry.lastIndex(of: "@") else { continue }
            let package = String(entry[..<separator])
            let version = String(entry[entry.index(after: separator)...])
            if !package.isEmpty, !version.isEmpty { found[package] = version }
        }
        return found
    }

    func setChecking(_ checking: Bool, for package: String) {
        write(.unchecked) { list in
            checking ? list.filter { $0 != package } : (list.contains(package) ? list : list + [package])
        }
    }

    func setMine(_ mine: Bool, for package: String) {
        write(.mine) { list in
            mine ? (list.contains(package) ? list : list + [package]) : list.filter { $0 != package }
        }
    }

    /// Hides `row`'s newer version until another appears: one entry per package, replaced.
    func snooze(_ row: ManagedPackageRow) {
        guard row.canSnooze else { return }
        let entry = row.record.package + "@" + row.record.newerVersion
        write(.snoozed) { list in
            list.filter { Self.snoozes([$0]).keys.first != row.record.package } + [entry]
        }
    }

    private func write(_ list: ManagedPackageList, _ change: ([String]) -> [String]) {
        let defaults = environment.defaults
        guard !PreferenceList.isManaged(list.preferenceKey, in: defaults) else {
            notice = localized("A configuration profile sets \(list.preferenceKey), so it cannot be changed here.")
            return
        }
        let config = ConfigFile.load(from: environment.configURL)
        let layered = list.resolved(in: defaults, config: config)
        guard layered.source != .configUnreadable else {
            notice = localized("config.json could not be read, so \(list.preferenceKey) was not written.")
            return
        }
        // Which of the two writes happened changes nothing here: `reload` reads back either.
        _ = LayeredList.store(
            change(layered.entries), key: list.preferenceKey, over: layered, config: config,
            in: defaults
        )
        notice = nil
        reload()
    }
}
