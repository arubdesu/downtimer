import Foundation

/// `docs/resolution-ranking.md` as `tools/resolution_ranking.py` writes it at build time: the
/// operator's Expert, Effort and Impact per category, the command words that make any row expert,
/// and the wheel's sort rules in the order the document ticks them.
///
/// Nothing here restates a value from that table. The bundle has the JSON when `build.sh` built
/// it; a `swift run` build has none, and the window then says the wheel is unweighted rather than
/// weighting from numbers it made up.
struct ResolutionRanking: Decodable {
    struct Row: Decodable, Equatable {
        let expert: Bool
        let effort: Int
        let impact: Int
    }

    struct Rule: Decodable, Equatable {
        /// `blocking`, `effort`, `impact`, `findings` or `expert-off`: what the tool recognized
        /// the rule's prose as. A key this build does not know is ignored, never guessed at.
        let key: String
        let ticked: Bool
        /// `ascending` or `descending`, for `effort` and `impact` only.
        let order: String?
        let text: String
    }

    let schema: Int
    let categories: [String: Row]
    let expertWords: [String]
    let rules: [Rule]

    enum CodingKeys: String, CodingKey {
        case schema
        case categories
        case expertWords = "expert_words"
        case rules
    }

    static let resourceName = "resolution-ranking"
    static let resourceExtension = "json"
    /// The `RANKING_SCHEMA` the tool writes.
    static let supportedSchema = 1

    static func decode(_ data: Data) -> ResolutionRanking? {
        guard let decoded = try? JSONDecoder().decode(ResolutionRanking.self, from: data),
              decoded.schema == supportedSchema
        else { return nil }
        return decoded
    }

    static func bundled(_ bundle: Bundle = .main) -> ResolutionRanking? {
        guard let url = bundle.url(forResource: resourceName, withExtension: resourceExtension),
              let data = try? Data(contentsOf: url)
        else { return nil }
        return decode(data)
    }

    var tickedRules: [Rule] { rules.filter(\.ticked) }

    /// The category's box decides, and any expert word in the command overrides an empty box.
    func isExpert(category: String, command: String) -> Bool {
        if categories[category]?.expert == true { return true }
        return expertWords.contains { SideQuests.command(command, contains: $0) }
    }
}

/// One finding, or one item of it, on a side quest.
struct SideQuestEntry {
    let finding: Resolution
    /// Nil for a finding with no items, which is still one thing to do.
    let item: ResolutionItem?

    /// The same row the Resolutions outline draws for this entry, so the detail panel reads its
    /// title, command and walkthrough exactly as the main window's pane does.
    var node: OutlineNode { item.map { .item($0, parent: finding) } ?? .finding(finding) }
    var command: String { node.command }
}

/// A repo, an app, an executable: the thing the wheel lands on, with every side-quest entry
/// whose item points at it, from any category.
struct SideQuestThing: Identifiable {
    /// The item's path, or the category and name for an item that has none.
    let id: String
    let name: String
    let path: String
    let entries: [SideQuestEntry]
}

/// A thing on the wheel, in sort order, with how many chances it has of being landed on.
struct WheelSlot {
    let thing: SideQuestThing
    let weight: Int
}

/// What the Side Quests window shows, as functions of the report and the ranking, so the tests
/// reach every rule without a window.
enum SideQuests {
    /// Findings off the main path: work no light waits on, and work that needs expert knowledge.
    /// A blocking finding comes here only as expert work and stays in the Resolutions window too,
    /// which draws every finding; a finding with nothing to do yet comes here never.
    ///
    /// Per entry, because the expert words are per command: one item of a beginner's category
    /// whose command uses `sudo` is expert work while its siblings are not.
    static func entries(
        from findings: [Resolution], ranking: ResolutionRanking?
    ) -> [SideQuestEntry] {
        // A snoozed finding, or a snoozed item, is out of the work until its snooze ends.
        findings.filter { $0.actionable && !$0.snoozed }.flatMap { finding -> [SideQuestEntry] in
            let open = finding.items.filter { finding.snooze(of: $0) == nil }
            if !finding.items.isEmpty && open.isEmpty { return [] }
            let rows: [SideQuestEntry] = finding.items.isEmpty
                ? [SideQuestEntry(finding: finding, item: nil)]
                : open.map { SideQuestEntry(finding: finding, item: $0) }
            guard finding.blocksLight else { return rows }
            // A blocking row is here only when it needs expert knowledge: by the title bar's
            // criteria (`ExpertKnowledge`, the one place they live) or the ranking's table.
            return rows.filter {
                ExpertKnowledge.requires(command: $0.command)
                    || ranking?.isExpert(category: finding.category, command: $0.command) == true
            }
        }
    }

    /// Entries grouped by the thing their item points at, first appearance first.
    static func things(from entries: [SideQuestEntry]) -> [SideQuestThing] {
        var order: [String] = []
        var grouped: [String: [SideQuestEntry]] = [:]
        for entry in entries {
            let key = groupKey(entry)
            if grouped[key] == nil { order.append(key) }
            grouped[key, default: []].append(entry)
        }
        return order.map { key in
            let members = grouped[key] ?? []
            let path = members.first?.item?.path ?? ""
            return SideQuestThing(id: key, name: displayName(members[0]), path: path,
                                  entries: members)
        }
    }

    private static func groupKey(_ entry: SideQuestEntry) -> String {
        if let item = entry.item, !item.path.isEmpty { return item.path }
        // NUL cannot appear in a path, so this never collides with one.
        return entry.finding.category + "\u{0}" + (entry.item?.name ?? entry.finding.title)
    }

    private static let buildCacheCategories: Set<String> = [
        SidebarCategory.bazelCache.rawValue, SidebarCategory.goCache.rawValue,
        SidebarCategory.pipCache.rawValue, SidebarCategory.npmCache.rawValue,
    ]

    private static func displayName(_ entry: SideQuestEntry) -> String {
        // A cache folder's name is a recipe identifier, and the root's is `Cache`; either bare
        // could read as the app itself being thrown away. A recipe's line is named
        // `<Product> Cache: <size> (<identifier>)` by the daemon, so its name is the part before
        // the colon; the clear-all lines are the whole of AutoPkg's.
        if entry.finding.category == SidebarCategory.autopkgCache.rawValue {
            let name = entry.item?.name ?? ""
            if let colon = name.range(of: ": "), !name.hasPrefix("Everything") {
                return String(name[..<colon.lowerBound])
            }
            return "AutoPkg Cache"
        }
        // A build cache's line is named `<Tool> cache: <size> (…)`, and its path is a hash or a
        // folder like `go-build`, so the name before the colon says what it is.
        if Self.buildCacheCategories.contains(entry.finding.category),
           let name = entry.item?.name, let colon = name.range(of: ": ") {
            return String(name[..<colon.lowerBound])
        }
        guard let item = entry.item else { return entry.finding.displayTitle }
        if item.path.hasPrefix("/") { return (item.path as NSString).lastPathComponent }
        return item.path.isEmpty ? item.name : item.path
    }

    /// Effort and impact for a category the table does not name: after every ranked one, so a
    /// row nobody ranked is never presented as the easiest or the most worth doing.
    static let unrankedEffort = 4
    static let unrankedImpact = 0

    /// The things in the order the ticked rules put them, each weighted by its place: the last
    /// group of equals has weight 1, each group before it one more, so the easiest and most
    /// impactful are likeliest and nothing on the wheel is unreachable. With no ranking every
    /// thing weighs 1, in report order.
    static func wheel(
        _ things: [SideQuestThing], ranking: ResolutionRanking?, expertOn: Bool = true
    ) -> [WheelSlot] {
        guard let ranking else { return things.map { WheelSlot(thing: $0, weight: 1) } }
        let rules = ranking.tickedRules
        var kept = things
        if !expertOn, rules.contains(where: { $0.key == "expert-off" }) {
            kept = kept.compactMap { thing in
                let entries = thing.entries.filter {
                    !ranking.isExpert(category: $0.finding.category, command: $0.command)
                }
                return entries.isEmpty ? nil : SideQuestThing(
                    id: thing.id, name: thing.name, path: thing.path, entries: entries
                )
            }
        }
        // Each thing's sort key: one number per ticked rule, smaller first.
        let keyed = kept.map { (thing: $0, key: sortKey($0, rules: rules, ranking: ranking)) }
        let sorted = keyed.enumerated().sorted { left, right in
            left.element.key != right.element.key
                ? left.element.key.lexicographicallyPrecedes(right.element.key)
                : left.offset < right.offset
        }.map(\.element)
        // Dense rank: equal keys share a group, and the group count sets the top weight.
        var groups = 0
        var previous: [Int]?
        var groupOf: [Int] = []
        for entry in sorted {
            if entry.key != previous { groups += 1 }
            previous = entry.key
            groupOf.append(groups)
        }
        return zip(sorted, groupOf).map { entry, group in
            WheelSlot(thing: entry.thing, weight: groups - group + 1)
        }
    }

    static func sortKey(
        _ thing: SideQuestThing, rules: [ResolutionRanking.Rule], ranking: ResolutionRanking
    ) -> [Int] {
        let rows = thing.entries.map { ranking.categories[$0.finding.category] }
        let efforts = rows.map { $0?.effort ?? unrankedEffort }
        let impacts = rows.map { $0?.impact ?? unrankedImpact }
        return rules.compactMap { rule -> Int? in
            let ascending = rule.order != "descending"
            switch rule.key {
            case "blocking":
                return thing.entries.contains { $0.finding.blocksLight } ? 0 : 1
            case "effort":
                // The easiest entry decides, not the sum: a thing is as easy as its first step.
                return ascending ? efforts.min() ?? unrankedEffort : -(efforts.max() ?? 0)
            case "impact":
                return ascending ? impacts.min() ?? unrankedImpact : -(impacts.max() ?? 0)
            case "findings":
                let distinct = Set(thing.entries.map { "\($0.finding.category)\u{0}\($0.finding.title)" })
                return -distinct.count
            default:
                return nil
            }
        }
    }

    /// The slot `roll`, in 0..<1, lands on, by weight. Nil for an empty wheel.
    static func land(on slots: [WheelSlot], roll: Double) -> Int? {
        let total = slots.reduce(0) { $0 + $1.weight }
        guard total > 0 else { return nil }
        var remaining = min(max(roll, 0), 0.999_999) * Double(total)
        for (index, slot) in slots.enumerated() {
            remaining -= Double(slot.weight)
            if remaining < 0 { return index }
        }
        return slots.count - 1
    }

    /// Whether `phrase` appears in `command` as whole shell words: `sudo` in `sudo rm`, never in
    /// `pseudocode`, and `rm -rf` only as those two words in that order.
    static func command(_ command: String, contains phrase: String) -> Bool {
        let words = shellWords(command)
        let wanted = shellWords(phrase)
        guard !wanted.isEmpty, words.count >= wanted.count else { return false }
        return (0...(words.count - wanted.count)).contains {
            Array(words[$0..<($0 + wanted.count)]) == wanted
        }
    }

    /// Split on whitespace and the shell's command separators, which is enough to find a word.
    private static func shellWords(_ text: String) -> [String] {
        let separators = CharacterSet.whitespacesAndNewlines
            .union(CharacterSet(charactersIn: ";&|()`'\""))
        return text.components(separatedBy: separators).filter { !$0.isEmpty }
    }

    static func needsSudo(_ thing: SideQuestThing) -> Bool {
        thing.entries.contains { $0.finding.privileged || command($0.command, contains: "sudo") }
    }

    /// Say that the landed thing needs `sudo`, until more than half of what is on the wheel does:
    /// by then it is the ordinary case, and a warning on most spins teaches nothing but ignoring it.
    static func showsSudoWarning(for landed: SideQuestThing, on wheel: [WheelSlot]) -> Bool {
        guard needsSudo(landed) else { return false }
        let needing = wheel.filter { needsSudo($0.thing) }.count
        return needing * 2 <= wheel.count
    }
}

/// The wheel's motion, as arithmetic: reel position in rows against time, so the spin is testable
/// without a timer and the view only draws the number it is given.
struct WheelSpin: Equatable {
    let from: Double
    let to: Double
    let duration: TimeInterval

    /// Short enough to wait for, long enough to read as a spin.
    static let standardDuration: TimeInterval = 1.4
    /// The least number of rows a spin travels, so a two-thing wheel still visibly turns.
    static let minimumTravel = 12

    /// A spin from `position` that comes to rest with `landing` centered.
    static func toward(
        _ landing: Int, from position: Double, count: Int, duration: TimeInterval
    ) -> WheelSpin {
        guard count > 0 else { return WheelSpin(from: position, to: position, duration: 0) }
        let start = position.rounded()
        let current = ((Int(start) % count) + count) % count
        let delta = ((landing - current) % count + count) % count
        let laps = max(1, Int((Double(minimumTravel) / Double(count)).rounded(.up)))
        return WheelSpin(from: start, to: start + Double(laps * count + delta), duration: duration)
    }

    /// Fast at first and settling, a cubic ease-out; at or past the end it is exactly `to`.
    func position(after elapsed: TimeInterval) -> Double {
        guard duration > 0, elapsed < duration else { return to }
        let progress = max(elapsed, 0) / duration
        let eased = 1 - pow(1 - progress, 3)
        return from + (to - from) * eased
    }

    /// The slot a reel position shows in the middle of the window.
    static func slot(at position: Double, count: Int) -> Int {
        guard count > 0 else { return 0 }
        return ((Int(position.rounded()) % count) + count) % count
    }
}
