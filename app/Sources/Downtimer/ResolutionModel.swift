import Foundation

/// Mirrors the resolutions.json the daemon publishes: gaps that can be closed now.
/// One thing the last pass confirmed is fine.
///
/// The window lists these collapsed, beneath the findings. A window that only ever shows problems
/// makes the work look endless — close six things and it shows the four left, which reads as no
/// progress — so the evidence that something *is* done has to be reachable too.
struct Verification: Decodable {
    let category: String
    let title: String
    let count: Int
    let detail: String
    let items: [ResolutionItem]
}

/// What a check could not compare, rolled up by reason: one entry of the report's `not_compared`,
/// drawn as the dimmed finding heading after its category's findings. Not a finding: it blocks
/// nothing, counts as work nowhere and has nothing to copy, and its groups always add up, with
/// `compared` and `outOfScope`, to everything the check looked at (`daemon/not_compared.py`).
struct NotCompared: Decodable {
    let category: String
    let light: String
    /// "77 CLI tools not compared".
    let title: String
    /// Every tool in a group that is not excluded.
    let count: Int
    let detail: String
    let groups: [NotComparedGroup]

    enum CodingKeys: String, CodingKey {
        case category, light, title, count, detail, groups
    }
}

/// One reason a tool was not compared, with the tools it holds and its one remedy.
struct NotComparedGroup: Decodable {
    /// The daemon's key for the reason (`no_recipe`, `version_unreadable`, `apple`, ...).
    let reason: String
    let label: String
    let meaning: String
    /// The one thing to do about every tool here; "" when there is nothing.
    let remedy: String
    /// Listed and not counted: Apple's own copies, which are not a gap.
    let excluded: Bool
    let count: Int
    let items: [ResolutionItem]
}

struct ResolutionReport: Decodable {
    let schema: Int
    let generatedUTC: String
    let resolutions: [Resolution]
    /// Absent from a file an older daemon wrote, which is not an error: the window simply has no
    /// reassurance rows until the daemon catches up.
    private let verificationsRaw: [Verification]?
    var verifications: [Verification] { verificationsRaw ?? [] }
    /// Categories this pass examined. Absent from an older daemon's file, and an empty list
    /// makes every quiet row read as "not checked" — the conservative direction, since claiming
    /// something was examined when the daemon did not say so is the error worth avoiding.
    private let checkedRaw: [String]?
    var checked: [String] { checkedRaw ?? [] }
    /// Categories a setting switched off, each with that setting's preference key
    /// (`checks_off`). Absent from an older daemon's file, in which case every unchecked category
    /// reads as one that could not be checked, the conservative direction.
    private let checksOffRaw: [String: String]?
    var checksOff: [String: String] { checksOffRaw ?? [:] }
    /// Every recorded snooze and how it stands against this report: active, expired, or ended
    /// because its finding's evidence changed or the finding left. Absent from an older file.
    private let snoozesRaw: [SnoozeRecord]?
    var snoozes: [SnoozeRecord] { snoozesRaw ?? [] }
    /// Why snoozes.json could not be read, in which case nothing is snoozed; empty otherwise.
    private let snoozeErrorRaw: String?
    var snoozeError: String { snoozeErrorRaw ?? "" }
    /// The dimmed headings: what a check could not compare, by reason. Absent from an older
    /// daemon's file, in which case no category has one.
    private let notComparedRaw: [NotCompared]?
    var notCompared: [NotCompared] { notComparedRaw ?? [] }

    enum CodingKeys: String, CodingKey {
        case schema
        case generatedUTC = "generated_utc"
        case resolutions
        case verificationsRaw = "verifications"
        case checkedRaw = "checked"
        case checksOffRaw = "checks_off"
        case snoozesRaw = "snoozes"
        case snoozeErrorRaw = "snooze_error"
        case notComparedRaw = "not_compared"
    }

    static var url: URL {
        StatusStore.supportDirectory.appendingPathComponent("resolutions.json")
    }

    static func load() -> ResolutionReport? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return decode(data)
    }

    /// The `schema` the daemon's `RESOLUTIONS_SCHEMA` writes. 2 since every removal command a row
    /// hands over reads submodules, retired git dirs, linked worktrees and munki's catalog first:
    /// a schema 1 report's commands were composed by an older build, so none is shown.
    static let supportedSchema = 2

    /// The report in `data`, cheapest work first; nil when it does not decode or is of a schema
    /// this build does not read. Nil is what the window shows as unreadable and the menu as no
    /// work, never as rows of another format read as though they were this one's.
    static func decode(_ data: Data) -> ResolutionReport? {
        guard let decoded = try? JSONDecoder().decode(ResolutionReport.self, from: data),
              decoded.schema == supportedSchema
        else {
            return nil
        }
        return decoded.sortedByEffort()
    }

    /// The categories with something to do now, once each, in report order: the unit the menu
    /// title, the window's header and the sidebar all count. A category in the sidebar shows work exactly
    /// when one of its findings is actionable, so a category whose only findings are waiting - an
    /// App Store update not offered yet, a rate limit - is listed and counted nowhere.
    static func workCategories(in findings: [Resolution]) -> [String] {
        var seen = Set<String>()
        // `insert` answers whether the category was new, so each is kept once, first one first.
        return findings.filter { $0.countsAsWork }.map(\.category)
            .filter { seen.insert($0).inserted }
    }

    /// The report without the categories of the lights in `off`: findings, confirmations and the
    /// examined list. The daemon drops them when it publishes; this covers the report already on
    /// disk when the switch moves, until the next light publishes. A category this build does
    /// not know is kept, since nothing says which light it belongs to.
    func withoutLights(_ off: Set<String>) -> ResolutionReport {
        guard !off.isEmpty else { return self }
        // Whether a category key belongs to a light that is off.
        let dropped: (String) -> Bool = { key in
            SidebarCategory(rawValue: key).map { off.contains($0.light) } ?? false
        }
        return ResolutionReport(
            schema: schema,
            generatedUTC: generatedUTC,
            resolutions: resolutions.filter { !dropped($0.category) },
            verificationsRaw: verifications.filter { !dropped($0.category) },
            checkedRaw: checked.filter { !dropped($0) },
            checksOffRaw: checksOff.filter { !dropped($0.key) },
            snoozesRaw: snoozes,
            snoozeErrorRaw: snoozeError,
            notComparedRaw: notCompared.filter { !dropped($0.category) }
        )
    }

    /// Cheapest work first, matching `cheapest_first` in resolutions.py. Duplicated rather than
    /// trusted because the order is the whole affordance of this window: a spare twenty minutes
    /// should always land on something worth doing.
    func sortedByEffort() -> ResolutionReport {
        let ordered = resolutions.sorted {
            ($0.tier, -$0.count, $0.category) < ($1.tier, -$1.count, $1.category)
        }
        return ResolutionReport(
            schema: schema,
            generatedUTC: generatedUTC,
            resolutions: ordered,
            verificationsRaw: verifications,
            checkedRaw: checked,
            checksOffRaw: checksOff,
            snoozesRaw: snoozes,
            snoozeErrorRaw: snoozeError,
            notComparedRaw: notCompared
        )
    }
}

/// One thing to fix, as a row rather than as prose inside a sentence.
struct ResolutionItem: Decodable {
    let name: String
    /// Where it is. Empty when the finding has no location — a preference key, say.
    let path: String
    /// The single command that closes *this* one, which is usually narrower than the
    /// finding-level command. Empty when removal is deliberate and no command should exist.
    let command: String
    /// The command that removes a command-line tool the way it was installed, composed by the
    /// daemon's `cli_removal`; nil on every other item and from an older daemon, "" when the
    /// daemon looked and found no safe command. *Copy Remove Command(s)* appears only for a
    /// non-empty one.
    var removeCommand: String? = nil
    /// What the remove command does, or why there is none.
    var removeNote: String? = nil
    /// The `autopkg update-trust-info` that trusts an override autopkg refuses again, the step
    /// after reading the diff its `command` prints (`override_trust.refused_item`); nil on every
    /// other item and from an older daemon. *Copy Trust Command* appears only for a non-empty one.
    var retrustCommand: String? = nil
    /// The retry label of the source this item's verdict rests on (`autopkg-<target>`,
    /// `self-updater-<app>`); nil where it rests on no one source, and from an older daemon.
    var source: String? = nil
    /// What the command is when its row says more than *the command that closes this*: only
    /// `install early`, on a cooling update's item, whose command installs a release before its
    /// cooldown ends. Nil on every other item and from an older daemon.
    var commandLabel: String? = nil
    /// The folder check on a removal collapsed to its package's own folder (`cli_removal`);
    /// nil everywhere else and from an older daemon.
    var removeCheck: RemoveCheck? = nil
    /// An app's removal that also takes its caches, preferences and data (`app_removal`), and
    /// what it takes; nil on every other item.
    var removeFullCommand: String? = nil
    var removeFullNote: String? = nil
    /// What the name leaves out when it counts things rather than naming each: a command-line
    /// item one install recipe closes for several tools lists each with its figures here
    /// (`grouped_cli_item`). Nil on every other item and from an older daemon.
    var detail: String? = nil

    enum CodingKeys: String, CodingKey {
        case name, path, command, detail
        case removeCommand = "remove_command"
        case removeNote = "remove_note"
        case retrustCommand = "retrust_command"
        case source
        case commandLabel = "command_label"
        case removeCheck = "remove_check"
        case removeFullCommand = "remove_full_command"
        case removeFullNote = "remove_full_note"
    }
}

/// `resolution_model.RemoveCheck`: whether *Verify* ran the folder check and what it found.
struct RemoveCheck: Decodable, Equatable {
    let state: String
    let symbol: String
    let text: String
    /// The same words without the mark, for VoiceOver.
    let accessible: String
    let unlisted: [String]

    static let unverified = "unverified"
    static let verified = "verified"
    static let failed = "failed"
}

struct Resolution: Decodable {
    let category: String
    /// The daemon's English, which is what goes back to the daemon (a snooze names the finding
    /// by it) and what is shown when the catalog cannot say the title. Shown: `displayTitle`.
    let title: String
    /// What names the finding whatever its count or wording, `text_keys.TITLES` in the daemon and
    /// the catalog's key for its title. Nil from a daemon older than keys, empty on a fixture.
    let titleKey: String?
    /// The values the title names besides its count. A title with any is shown in the daemon's
    /// English until the catalog takes arguments.
    let titleArgs: [String: String]?
    let detail: String
    let count: Int
    let command: String
    let commandNote: String
    let spendsCredentials: Bool
    let privileged: Bool
    /// How much work this row is: 1 one command, 2 read the output, 3 a decision per item,
    /// 4 needs a decision nobody has made or new code. The daemon already sorts by it; the
    /// window sorts again so a hand-edited or reordered file still lists cheapest first.
    let tier: Int
    /// Which light owns this, so the window groups without knowing the categories.
    let light: String
    /// Absent when an older daemon wrote the file. The app and daemon ship together but a
    /// launchd agent can still be running a previous copy, and a hard requirement here would
    /// make the whole window undecodable rather than one field unknown.
    private let blocksLightRaw: Bool?

    /// Whether leaving this row alone keeps a light red. False means the daemon detected it and
    /// deliberately does not fail over it, so the window has to say so — otherwise a red light
    /// beside a long list reads as though every row is to blame for it.
    ///
    /// Missing reads as blocking, which is what every row was before the field existed.
    /// Defaulting the other way would quietly relabel real work as optional.
    var blocksLight: Bool { blocksLightRaw ?? true }
    let items: [ResolutionItem]
    /// The task in docs/common-downtime-tasks.md that walks this row step by step, by its
    /// `**Walkthrough key:**`. Optional for the same reason as `blocks_light`: a report written
    /// by an older daemon has none, and that is one missing button, not an undecodable window.
    private let walkthroughRaw: String?
    var walkthrough: String { walkthroughRaw ?? "" }
    /// False for a finding with nothing anybody can do about it now - an update the App Store does
    /// not offer yet - which is shown and never counted as work. Missing reads as actionable,
    /// which is what every finding was before the field existed.
    private let actionableRaw: Bool?
    var actionable: Bool { blocksLight || (actionableRaw ?? true) }
    /// Snoozed by the operator, as a whole or item by item. A snoozed finding is still listed,
    /// in the window's Snoozed section, and is counted as work nowhere until the snooze ends.
    private let snoozedRaw: Bool?
    var snoozed: Bool { snoozedRaw ?? false }
    /// When its snooze ends; empty when it lasts until the evidence changes.
    private let snoozedUntilRaw: String?
    var snoozedUntilUTC: String { snoozedUntilRaw ?? "" }
    /// The snoozes covering it, which cancelling it cancels.
    private let snoozeIDsRaw: [String]?
    var snoozeIDs: [String] { snoozeIDsRaw ?? [] }
    /// Items snoozed one by one while the rest of the finding is not.
    private let snoozedItemsRaw: [SnoozedItem]?
    var snoozedItems: [SnoozedItem] { snoozedItemsRaw ?? [] }
    /// The light's flaky-source notices for a source this row's verdict rests on (T8), the
    /// daemon's `footprint_store.attach_row_notices`. Advice only: it never makes a row block.
    /// Nil from an older daemon and on a row with none.
    private let noticesRaw: [LightNotice]?
    var notices: [LightNotice] { noticesRaw ?? [] }
    /// The one line that hands this finding's fast-forward pulls to the batch tool
    /// (`batch_handover.attach`), quoted by the daemon. Empty on a row with none and from an
    /// older daemon; *Copy Batch Command* copies it and runs nothing.
    private let batchCommandRaw: String?
    var batchCommand: String { batchCommandRaw ?? "" }

    /// The notices that concern `item`: the one for its own source, and those for a source
    /// the whole row rests on, which no item of the row names.
    func notices(for item: ResolutionItem) -> [LightNotice] {
        let itemSources = Set(items.compactMap(\.source))
        return notices.filter { $0.source == item.source || !itemSources.contains($0.source) }
    }
    /// Work somebody is asked to do now: actionable and not snoozed.
    var countsAsWork: Bool { actionable && !snoozed }
    /// Fails its light now, rather than being blocking work the operator snoozed.
    var failsLightNow: Bool { blocksLight && !snoozed }
    /// The keys (`OutlineThing.key`) of this finding's items that the Resolutions outline draws
    /// under a repo or app heading rather than under this finding. Set by the window as it builds
    /// the outline, never decoded: empty in the report and everywhere else.
    var itemsUnderThings: Set<String> = []

    /// The item snooze covering `item`, when there is one.
    func snooze(of item: ResolutionItem) -> SnoozedItem? {
        snoozedItems.first { $0.name == item.name && $0.path == item.path }
    }

    enum CodingKeys: String, CodingKey {
        case category
        case title
        case titleKey = "title_key"
        case titleArgs = "title_args"
        case detail
        case count
        case command
        case commandNote = "command_note"
        case spendsCredentials = "spends_credentials"
        case privileged
        case tier
        case light
        case blocksLightRaw = "blocks_light"
        case items
        case walkthroughRaw = "walkthrough"
        case actionableRaw = "actionable"
        case snoozedRaw = "snoozed"
        case snoozedUntilRaw = "snoozed_until_utc"
        case snoozeIDsRaw = "snooze_ids"
        case snoozedItemsRaw = "snoozed_items"
        case noticesRaw = "notices"
        case batchCommandRaw = "batch_command"
    }

    /// The title on screen: the catalog's entry for `titleKey` with the count, else `title`.
    var displayTitle: String {
        DaemonText.render(
            key: titleKey, count: count, hasArgs: !(titleArgs ?? [:]).isEmpty, english: title
        )
    }

    /// Surfaced in the table so a row that costs a credential or asks for sudo is obvious
    /// before anyone copies its command, not after.
    var caution: String {
        if spendsCredentials && privileged { return "credential + sudo" }
        if spendsCredentials { return "uses a credential" }
        if privileged { return "needs sudo" }
        return ""
    }
}

/// One item of a finding snoozed on its own, as the daemon marks it under `snoozed_items`.
struct SnoozedItem: Decodable, Equatable {
    let name: String
    let path: String
    let untilUTC: String
    let id: String

    enum CodingKeys: String, CodingKey {
        case name
        case path
        case untilUTC = "until_utc"
        case id
    }
}

/// One recorded snooze and how it stands, as the daemon publishes it under `snoozes`.
struct SnoozeRecord: Decodable, Equatable {
    let id: String
    let light: String
    let category: String
    let title: String
    /// `name<TAB>path` for an item snooze, empty for a whole finding.
    let item: String
    let period: String
    let untilUTC: String
    /// `active`, `expired`, `evidence_changed` or `no_finding`.
    let state: String

    enum CodingKeys: String, CodingKey {
        case id
        case light
        case category
        case title
        case item
        case period
        case untilUTC = "until_utc"
        case state
    }
}
