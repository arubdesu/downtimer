import Foundation

/// Mirrors the status.json the Python daemon writes atomically. Decoding failures are surfaced
/// as a stale/unknown state rather than crashing the menubar app.
struct Status: Decodable {
    let schema: Int
    let generatedUTC: String
    let durationSeconds: Double
    let allPass: Bool
    let lights: [Light]
    /// Set when this pass could not write resolutions.json, so the rows the window shows are an
    /// earlier pass's. Optional: absent whenever the report was written.
    let reportNotRefreshed: ReportNotRefreshed?

    enum CodingKeys: String, CodingKey {
        case schema
        case generatedUTC = "generated_utc"
        case durationSeconds = "duration_seconds"
        case allPass = "all_pass"
        case lights
        case reportNotRefreshed = "report_not_refreshed"
    }
}

/// Why resolutions.json is older than the lights beside it, `downtimer.REPORT_NOT_REFRESHED_KEY`.
struct ReportNotRefreshed: Decodable, Equatable {
    let error: String
    /// When the report on disk was written; empty when there is no readable report.
    let reportGeneratedUTC: String
    /// Set on the mark every pass writes before its report (`downtimer.REPORT_PENDING_ERROR`).
    /// Optional: absent on a mark that says a report failed.
    private let pendingRaw: Bool?
    var pending: Bool { pendingRaw ?? false }

    enum CodingKeys: String, CodingKey {
        case error
        case reportGeneratedUTC = "report_generated_utc"
        case pendingRaw = "pending"
    }

    /// Whether the menu and the tooltip say it. A pending mark while the daemon holds the state
    /// lock is a report on its way, a few seconds each pass, so nothing is said; with the lock
    /// free it is a run that stopped before its report, and it is said.
    func isShown(stateLockHeld: Bool) -> Bool {
        !(pending && stateLockHeld)
    }

    /// The menu's line: the findings are not this pass's, and from when they are. A fixed,
    /// localized sentence; the daemon's English error, which can be any length, goes to the
    /// tooltip (`tooltipText`) and the daemon's log. `age` is the report's age as the menu words
    /// it, which the caller computes on the main actor.
    func menuText(age: String) -> String {
        reportGeneratedUTC.isEmpty
            ? localized("Findings not refreshed; none are readable")
            : localized("Findings not refreshed; these are from \(age)")
    }

    /// The tooltip's line: the menu's, then why, in the daemon's English.
    func tooltipText(age: String) -> String {
        "\(menuText(age: age)): \(error)"
    }
}

struct Light: Decodable {
    let key: String
    let label: String
    let passed: Bool
    let summary: String
    let details: [String]
    /// When *this* light was last actually checked, which after a granular re-scan is not the
    /// file's `generated_utc`. Optional so a status.json written before the field existed still
    /// decodes: a throwing decode here would blank the whole icon over a missing date.
    let checkedUTC: String?
    /// Set by a re-check on a light that never said *why* it was failing - a status.json
    /// written before `failures` existed. Nothing can map prose to a row, so the verdict below
    /// is marked as the last *measured* one rather than recomputed, and the square draws as
    /// unknown until a re-scan settles it.
    ///
    /// This is the fallback, not the rule. A light that names its reasons is reconciled
    /// against them: each reason whose category has no blocking rows left is closed, and a
    /// light whose every reason is closed is promoted to passing with this field cleared.
    /// Optional for the same compatibility reason as `checkedUTC`.
    let verdictSuperseded: VerdictSuperseded?
    /// Why this light is failing, one entry per reason. Optional for a status.json written
    /// before lights said why in anything but prose; empty on a passing light, and empty on a
    /// failing one whose check could not get far enough to name a cause.
    let failures: [LightFailure]?
    /// How many of `failures` are snoozed. A light whose every reason is snoozed passes, and
    /// this is what keeps that pass from being silent: the menu says "1 snoozed" beside it.
    /// Optional for a status.json written before snoozes existed, which snoozed nothing.
    private let snoozedRaw: Int?
    var snoozedCount: Int { snoozedRaw ?? 0 }
    /// Set by the daemon on a light the operator switched off: the Git light while
    /// `GitLightEnabled` is not true. It states no verdict, so it draws as unknown wherever it is
    /// drawn at all. Optional for a status.json written before the field existed.
    private let offRaw: Bool?
    var isOff: Bool { offRaw ?? false }
    /// The tools this light ran without and what each would add, which the setup hints and the
    /// Setup row's bar read their counts from. Optional for a status.json written before the key.
    let coverage: [CoverageGap]?
    /// Sources that keep failing, from the daemon's footprint record (T8): each line names the
    /// source and how old the result the light kept is. Never a reason the light fails.
    /// Optional for a status.json written before the field existed.
    let notices: [LightNotice]?

    enum CodingKeys: String, CodingKey {
        case key
        case label
        case passed
        case summary
        case details
        case checkedUTC = "checked_utc"
        case verdictSuperseded = "verdict_superseded"
        case failures
        case snoozedRaw = "snoozed"
        case offRaw = "off"
        case coverage
        case notices
    }

    /// What a light's square should draw, which is not always what it last measured.
    var state: LightState {
        if verdictSuperseded != nil || isOff { return .unknown }
        return passed ? .pass : .fail
    }
}

/// One flaky source on a light, `dtcommon.LightNotice`: the retry label and the menu's words.
struct LightNotice: Decodable, Equatable {
    let source: String
    let text: String
}

/// Why a light's verdict is no longer current. A re-check verified the last blocking row was
/// closed, which retires the failing verdict without claiming the light now passes: a light can
/// fail for causes that never become rows, so recomputing a pass from an empty row list would
/// paint a green square over one of those.
/// One reason a light is failing, as something other than a sentence.
///
/// `reason` is a stable key and the text is free to be reworded; `category` names the findings
/// that would close it, and empty means nothing in the window can — a feed that would not
/// answer is not work somebody can pick up.
struct LightFailure: Decodable {
    let reason: String
    let text: String
    let category: String
    let count: Int
    /// Set by the daemon when every blocking finding behind this reason is snoozed. The reason
    /// stays in the list, marked, rather than being deleted, so the menu can still name it.
    private let snoozedRaw: Bool?
    var snoozed: Bool { snoozedRaw ?? false }
    /// When the first snooze covering it ends; empty when it lasts until the evidence changes.
    private let snoozedUntilRaw: String?
    var snoozedUntilUTC: String { snoozedUntilRaw ?? "" }
    /// The reason on screen: the catalog's `reason.<reason>` entry with the count, else `text`.
    var displayText: String {
        DaemonText.render(
            key: DaemonText.reasonPrefix + reason, count: count, hasArgs: false, english: text
        )
    }

    enum CodingKeys: String, CodingKey {
        case reason
        case text
        case category
        case count
        case snoozedRaw = "snoozed"
        case snoozedUntilRaw = "snoozed_until_utc"
    }
}

/// One tool a light ran without, `dtcommon.CoverageGap`. Only the fields the app reads.
///
/// `wouldAddDetail` holds only what the run counted: a kind it could not count is absent, not
/// zero, and a light that stopped at its preflight counted nothing, so its detail is empty. An
/// absent kind is how the hints know to keep their wording without a number.
struct CoverageGap: Decodable, Equatable {
    let tool: String
    let wouldAddDetail: [String: Int]?
    /// `missing` or `unusable` for a tool, or a condition of the run for `download_gate`'s
    /// `connection` gap: `low_data`. Optional for a status.json written before it was read here.
    let toolState: String?
    /// How many checks the gap cost, measured; nil where nothing countable exists.
    let wouldAddCount: Int?

    enum CodingKeys: String, CodingKey {
        case tool
        case wouldAddDetail = "would_add_detail"
        case toolState = "tool_state"
        case wouldAddCount = "would_add_count"
    }

    init(tool: String, wouldAddDetail: [String: Int]?, toolState: String? = nil,
         wouldAddCount: Int? = nil) {
        self.tool = tool
        self.wouldAddDetail = wouldAddDetail
        self.toolState = toolState
        self.wouldAddCount = wouldAddCount
    }
}

struct VerdictSuperseded: Decodable {
    let category: String
    let at: String
    let note: String
}

/// What a single square should render as. `unknown` covers "no status yet" and "status is stale",
/// which are deliberately not shown as green.
enum LightState {
    case pass
    case fail
    case unknown

    /// Spoken by VoiceOver on the status item. Color is not a description.
    var spokenDescription: String {
        switch self {
        case .pass: return "passing"
        case .fail: return "failing"
        case .unknown: return "unknown"
        }
    }
}

enum StatusStore {
    /// Canonical square order (left to right, or top to bottom when vertical), matching
    /// LIGHT_ORDER in the daemon. Lights are
    /// looked up by key rather than array index so a short or reordered array can never paint
    /// one check's verdict onto another check's square.
    static let lightOrder = ["apple", "git", "thirdparty"]

    /// Lights in canonical order, with nil where the daemon reported nothing for that key.
    static func ordered(_ status: Status) -> [Light?] {
        let byKey = Dictionary(status.lights.map { ($0.key, $0) }, uniquingKeysWith: { first, _ in first })
        return lightOrder.map { byKey[$0] }
    }

    /// Where the daemon writes when nothing relocates it.
    static let defaultSupportDirectory = FileManager.default
        .homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/Downtimer", isDirectory: true)

    /// The preference key the daemon resolves its own `status_path` from, read here so the two
    /// halves cannot disagree about where the machine's state lives.
    static let statusPathPreferenceKey = "StatusPath"

    /// The status file, honoring `StatusPath`.
    ///
    /// The daemon has always honored it and this app had the default path compiled in, so a
    /// managed deployment that relocated the support directory would run a healthy daemon
    /// writing to one place while the menubar read another - reporting missing or stale data
    /// with nothing wrong. Every other artifact is derived from this file's directory, exactly
    /// as the daemon derives them from `os.path.dirname(status_path)`, so one override moves
    /// the reports, the manifest, the seen-findings file, the watcher and Reveal together.
    ///
    /// Read from the preference domain rather than from `config.json`: the domain is the layer
    /// the daemon prefers, and a config file that lives in the directory it is relocating
    /// cannot be found until the relocation is already known.
    static let statusURL: URL = resolveStatusURL(
        override: UserDefaults.standard.string(forKey: statusPathPreferenceKey)
    )

    static let supportDirectory = statusURL.deletingLastPathComponent()

    /// Pure, so the contract is testable without touching the real preference domain.
    static func resolveStatusURL(override: String?) -> URL {
        guard let override, !override.isEmpty else {
            return defaultSupportDirectory.appendingPathComponent("status.json")
        }
        return URL(fileURLWithPath: (override as NSString).expandingTildeInPath)
    }

    /// Anything older than this is treated as unknown: a daemon that stopped running must not
    /// leave a reassuring green icon behind.
    static let stalenessThreshold: TimeInterval = 6 * 60 * 60

    /// The `schema` the daemon's `STATUS_SCHEMA_VERSION` writes.
    static let supportedSchema = 1

    static func load() -> Result<Status, Error> {
        do {
            return decode(try Data(contentsOf: statusURL))
        } catch {
            return .failure(error)
        }
    }

    /// Split from `load` so a document can be refused without a support directory. A schema this
    /// build does not know is a failure, which paints every square unknown: decoding it as this
    /// version would read lights whose meaning may have moved as current verdicts.
    static func decode(_ data: Data) -> Result<Status, Error> {
        do {
            let status = try JSONDecoder().decode(Status.self, from: data)
            guard status.schema == supportedSchema else {
                return .failure(UnsupportedSchema(file: "status.json", found: status.schema))
            }
            return .success(status)
        } catch {
            return .failure(error)
        }
    }

    static func age(of status: Status) -> TimeInterval? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        guard let generated = formatter.date(from: status.generatedUTC) else { return nil }
        return Date().timeIntervalSince(generated)
    }

    static func isStale(_ status: Status) -> Bool {
        guard let age = age(of: status) else { return true }
        return age > stalenessThreshold
    }

    /// How old *this light's* evidence is, which is not the file's age.
    ///
    /// Each light has its own `checked_utc` because `--only` exists: three LaunchAgents run
    /// on different cadences, and after an apple-only pass the file is seconds old while git's
    /// verdict can be hours old. Reading the file's timestamp for all three says a dead agent's
    /// last green result is current, which is the one failure the staleness rule exists to
    /// prevent. Falls back to the file when a light has no stamp of its own, which is a
    /// status.json written before the field existed.
    static func age(of light: Light, in status: Status) -> TimeInterval? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        guard let stamp = light.checkedUTC, let checked = formatter.date(from: stamp) else {
            return age(of: status)
        }
        return Date().timeIntervalSince(checked)
    }

    /// Whether this light's own evidence is too old to report as a verdict.
    ///
    /// One threshold for all three rather than each light's cadence: the agent intervals live
    /// in launchd's plists and nothing publishes them here, so a per-light window would be this
    /// app guessing at a number the daemon does not know. Six hours is longer than the slowest
    /// cadence and short enough that a stopped agent shows within a working day.
    static func isStale(_ light: Light, in status: Status) -> Bool {
        guard let age = age(of: light, in: status) else { return true }
        return age > stalenessThreshold
    }
}

/// A daemon artifact whose `schema` this build does not read. Its description is what the
/// menubar tooltip shows after "no status yet".
struct UnsupportedSchema: LocalizedError, Equatable {
    let file: String
    let found: Int
    var errorDescription: String? {
        "\(file) is schema \(found), which this build of Downtimer does not read"
    }
}

/// Whether a daemon holds the state lock beside status.json (`artifacts.state_lock`), asked with
/// a non-blocking `flock` that is let go at once. No lock file is no holder.
enum StateLock {
    static func isHeld(lockPath: String) -> Bool {
        let descriptor = open(lockPath, O_RDONLY)
        guard descriptor >= 0 else { return false }
        defer { close(descriptor) }
        if flock(descriptor, LOCK_EX | LOCK_NB) == 0 {
            flock(descriptor, LOCK_UN)
            return false
        }
        return errno == EWOULDBLOCK
    }

    /// The state lock beside the status.json the app reads.
    static var statusLockPath: String { StatusStore.statusURL.path + ".lock" }
}
