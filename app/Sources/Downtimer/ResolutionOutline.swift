import AppKit

/// The three levels the Resolution window shows, as one type the outline view can walk.
///
/// A flat table could not express what this window is actually for. It listed findings with no
/// grouping, so an autopkg override and a dirty git repo sat adjacent with nothing to say they
/// belonged to different lights; and its most prominent column was `Caution`, which is empty for
/// most rows. What somebody wants is the shape of the work: which light, what kind of problem,
/// then the individual things, each with the command that closes it.
enum OutlineNode {
    /// A light: apple, git, thirdparty. `findings` are in the order the window sorts them
    /// (`OutlineOrder`), each carrying which of its items moved under a repo or app heading.
    /// `notCompared` are its categories' dimmed headings, drawn after its findings.
    case light(
        key: String, label: String, findings: [Resolution], notCompared: [NotCompared] = []
    )
    /// One finding type within a light: the finding heading. Selecting it shows its title, the
    /// measured detail's first sentence with the rest under *More*, its caution and its command,
    /// in one pane (`PaneContent`) - the place a category click and a menu entry both land.
    case finding(Resolution)
    /// One thing to fix.
    case item(ResolutionItem, parent: Resolution)
    /// A repo or app that two or more findings point at, from any category: one heading for the
    /// thing, its findings' items nested under it as `entry` rows, so the work on one checkout
    /// is one visit. Not selectable, as a light is not: its rows are the things to act on.
    case thing(OutlineThing)
    /// An item under its repo or app heading. The same item as `.item` in every respect but its
    /// title, which names the finding, because the heading above it already names the thing.
    case entry(ResolutionItem, parent: Resolution)
    /// *Checked*, the heading over everything checked and found fine and every finding waiting
    /// on someone else. Collapsed on load, always last. `tracked` is how many things the report
    /// covers in all, work included, which is what the heading counts.
    case confirmed(waiting: [Resolution], groups: [Verification], tracked: Int)
    /// One category's worth of things confirmed fine.
    case verified(Verification)
    /// One confirmed thing, for a spot check.
    case verifiedItem(ResolutionItem, parent: Verification)
    /// The dimmed finding heading for what a check could not compare, after its category's
    /// findings: no ■ or ▫, nothing to copy, its rows grouped by reason. Not a finding, so it is
    /// counted as work nowhere and never struck through.
    case notCompared(NotCompared)
    /// One reason under it, "No recipe this Mac can run: 30", collapsed to its tools' names.
    case notComparedGroup(NotComparedGroup, parent: NotCompared)
    /// One tool not compared, for its name and where it is.
    case notComparedItem(ResolutionItem, group: NotComparedGroup, parent: NotCompared)
    /// A row that was here before the last refresh and is not in the report any more.
    ///
    /// Kept and struck through rather than removed. A row vanishing under the cursor is the
    /// window rearranging itself while somebody is reading it, and it also destroys the only
    /// evidence that the thing they just fixed was ever a finding. These are display-only:
    /// nothing can be re-checked or acted on, because there is nothing left to act on.
    case resolved(title: String, path: String)

    /// An `entry` as the `item` it is, for everything but drawing its title: selection, the
    /// pane, re-check, snooze and the walkthrough all treat the two alike. Nil for other rows.
    var asItem: OutlineNode? {
        guard case .entry(let entry, let parent) = self else { return nil }
        return .item(entry, parent: parent)
    }

    /// Whether this row, or the finding it belongs to, is one a light is failing for. Nil for
    /// the light header itself, which is neither.
    var blocksLight: Bool? {
        switch self {
        case .light, .resolved, .notCompared, .notComparedGroup, .notComparedItem:
            // Not work at all, so neither blocking nor optional: drawn dimmed for being unmeasured.
            return nil
        case .finding(let resolution):
            return resolution.blocksLight
        case .item(_, let parent), .entry(_, let parent):
            return parent.blocksLight
        case .thing(let thing):
            return thing.entries.contains { $0.finding.blocksLight }
        case .confirmed, .verified, .verifiedItem:
            // Nothing to block. Treated as neither so these rows are not dimmed as "optional
            // work" — they are not work at all, which is a third thing.
            return nil
        }
    }

    /// Whether this row is a snoozed finding or under one, or an item snoozed on its own.
    var isSnoozed: Bool {
        switch self {
        case .finding(let resolution):
            return resolution.snoozed
        case .item(let entry, let parent), .entry(let entry, let parent):
            return parent.snoozed || parent.snooze(of: entry) != nil
        default:
            return false
        }
    }

    /// Whether this row is part of the *Checked* section, so the window can leave it collapsed
    /// and skip it when expanding everything else.
    var isConfirmed: Bool {
        switch self {
        case .confirmed, .verified, .verifiedItem:
            return true
        case .light, .finding, .item, .thing, .entry, .resolved, .notCompared, .notComparedGroup,
             .notComparedItem:
            return false
        }
    }

    /// Whether this row is the dimmed heading for what was not compared, or under it.
    var isNotCompared: Bool {
        switch self {
        case .notCompared, .notComparedGroup, .notComparedItem: return true
        default: return false
        }
    }

    /// Whether the window leaves this row collapsed when it expands the work: *Checked*, and each
    /// reason under a dimmed heading, whose count is the row and whose names are one click away.
    var staysCollapsed: Bool {
        if case .notComparedGroup = self { return true }
        return isConfirmed
    }

    var children: [OutlineNode] {
        switch self {
        case .light(_, _, let findings, let notCompared):
            return OutlineNode.lightRows(findings) + notCompared.map { .notCompared($0) }
        case .finding(let resolution):
            // Items listed under their repo or app heading are not listed twice.
            return resolution.items
                .filter { !resolution.itemsUnderThings.contains(OutlineThing.key($0, resolution)) }
                .map { .item($0, parent: resolution) }
        case .thing(let thing):
            return thing.entries.map { .entry($0.item, parent: $0.finding) }
        case .item, .entry, .verifiedItem, .resolved, .notComparedItem:
            return []
        case .notCompared(let rollup):
            return rollup.groups.map { .notComparedGroup($0, parent: rollup) }
        case .notComparedGroup(let group, let parent):
            return group.items.map { .notComparedItem($0, group: group, parent: parent) }
        case .confirmed(let waiting, let groups, _):
            return waiting.map { .finding($0) } + groups.map { .verified($0) }
        case .verified(let group):
            return group.items.map { .verifiedItem($0, parent: group) }
        }
    }

    var isExpandable: Bool { !children.isEmpty }

    /// A light's rows: its finding headings in order, each repo or app heading drawn just above
    /// the first finding that points at it, which is its highest-placed one.
    static func lightRows(_ findings: [Resolution]) -> [OutlineNode] {
        let things = OutlineThing.shared(by: findings)
        var drawn = Set<String>()
        var rows: [OutlineNode] = []
        for finding in findings {
            for item in finding.items {
                let key = OutlineThing.key(item, finding)
                guard let thing = things[key], drawn.insert(key).inserted else { continue }
                rows.append(.thing(thing))
            }
            rows.append(.finding(finding))
        }
        return rows
    }

    /// A light's heading counts work, not findings: items that fail the light are "to fix", the
    /// rest of the actionable ones "optional", and a finding with nothing to do is not counted.
    /// Counting every item made light 1 read "6 to fix" while nothing failed it and three of the
    /// six were App Store updates Apple was not offering.
    static func workSummary(_ findings: [Resolution]) -> String {
        let toFix = findings.filter { $0.blocksLight }.reduce(0) { $0 + max($1.count, 1) }
        let optional = findings.filter { !$0.blocksLight && $0.actionable }
            .reduce(0) { $0 + max($1.count, 1) }
        switch (toFix, optional) {
        case (0, 0): return "nothing to do"
        case (0, _): return "\(optional) optional"
        case (_, 0): return "\(toFix) to fix"
        default: return "\(toFix) to fix, \(optional) optional"
        }
    }

    /// ■ for a row failing a light, ▫ for one the daemon detected and deliberately does not
    /// fail over. Heavy against light on the same axis the icon uses, so the two surfaces agree
    /// that filled means "wants attention".
    static func marker(blocks: Bool) -> String { blocks ? "\u{25A0}" : "\u{25AB}" }

    /// Column one. Indentation shows the level, so nothing repeats what the tree already says.
    var title: String {
        switch self {
        case .resolved(let title, _):
            return title
        case .light(let key, let label, let findings, _) where key == OutlineNode.snoozedKey:
            // The label outside the localized string, so the plural selects on the one number.
            return "\(label) — "
                + localized("\(findings.count) findings, back when each snooze ends")
        case .light(_, let label, let findings, _):
            return "\(label) — \(OutlineNode.workSummary(findings))"
        case .finding(let resolution) where resolution.snoozed:
            // ◌ for snoozed: neither the ■ of work asked now nor the ▫ of optional work.
            let until = SnoozeWording.snoozed(untilUTC: resolution.snoozedUntilUTC, now: Date())
            let fails = resolution.blocksLight ? ", fails its light when it ends" : ""
            return "\u{25CC}  \(resolution.displayTitle) — \(until)\(fails)"
        case .finding(let resolution):
            let qualifier = resolution.blocksLight
                ? "" : (resolution.actionable ? " — optional" : " — nothing to do now")
            // Said when some items are drawn under their repo or app instead, so the heading's
            // count never reads as the rows under it.
            let moved = resolution.itemsUnderThings.count
            let elsewhere = moved == 0 ? "" : " — " + localized("\(moved) under a repo or app above")
            return "\(OutlineNode.marker(blocks: resolution.blocksLight))  \(resolution.displayTitle)"
                + qualifier + elsewhere
        case .item(let entry, let parent):
            guard !parent.snoozed, let snooze = parent.snooze(of: entry) else { return entry.name }
            return entry.name + " — "
                + SnoozeWording.snoozed(untilUTC: snooze.untilUTC, now: Date())
        case .thing(let thing):
            return "\(OutlineNode.marker(blocks: thing.entries.contains { $0.finding.blocksLight }))  "
                + thing.name + " — " + localized("\(thing.findingCount) findings")
        case .entry(let entry, let parent):
            // The finding first, since the heading names the thing; the item's own words after,
            // which say what about this thing the finding measured.
            let item = OutlineNode.item(entry, parent: parent).title
            return "\(OutlineNode.marker(blocks: parent.blocksLight))  \(parent.displayTitle): \(item)"
        case .confirmed(let waiting, let groups, let tracked):
            let fine = groups.reduce(0) { $0 + $1.count }
            let held = waiting.reduce(0) { $0 + max($1.count, 1) }
            let counts = held == 0
                ? localized("\(fine) fine")
                : localized("\(fine) fine") + ", " + localized("\(held) waiting")
            return localized("Checked — \(tracked) things tracked") + ": " + counts
        case .verified(let group):
            return group.title
        case .verifiedItem(let entry, _):
            return entry.name
        case .notCompared(let rollup):
            // No marker: ■ and ▫ say whether work fails a light, and this is not work.
            return rollup.title
        case .notComparedGroup(let group, _):
            return OutlineNode.groupTitle(group)
        case .notComparedItem(let entry, _, _):
            return entry.name
        }
    }

    /// A reason's row: its label and count, and for Apple's copies that they are not a gap.
    static func groupTitle(_ group: NotComparedGroup) -> String {
        let title = "\(group.label): \(group.count)"
        return group.excluded ? title + " — " + localized("excluded, not a gap") : title
    }

    /// Column two: where the thing is. This replaced `Caution`, which was empty on most rows and
    /// told you nothing about the one thing you need in order to go and look at it.
    var path: String {
        switch self {
        case .item(let entry, _), .entry(let entry, _), .verifiedItem(let entry, _),
             .notComparedItem(let entry, _, _):
            return entry.path
        case .resolved(_, let path):
            return path
        case .finding(let resolution):
            return resolution.caution
        case .thing(let thing):
            return thing.path
        default:
            return ""
        }
    }

    /// Something on disk this row points at, for the Reveal affordance and a walkthrough's
    /// `<path>`. Nil when the row has no location — a finding is a category, not a place, unless
    /// it has exactly one item, which it stands for as it does in `command` — and when the item's
    /// path is not absolute: some categories put a name there (a recipe shortname, "no .download
    /// owner", a bundle id), which Finder would resolve against the app's working directory and a
    /// walkthrough would quote as if it were a file.
    var revealPath: String? {
        switch self {
        case .item(let entry, _), .entry(let entry, _), .verifiedItem(let entry, _),
             .notComparedItem(let entry, _, _):
            return entry.path.hasPrefix("/") ? entry.path : nil
        case .finding:
            return soleItem?.revealPath
        default:
            return nil
        }
    }

    /// The item's remove command and what it does, when the daemon composed one; nil otherwise,
    /// and for every row that is neither an item nor a finding of one item. See
    /// `PathRowButton.Kind.removableTool`.
    var removal: (command: String, note: String)? {
        if case .finding = self { return soleItem?.removal }
        if let item = asItem { return item.removal }
        guard case .item(let entry, _) = self, let command = entry.removeCommand,
            !command.isEmpty
        else { return nil }
        return (command, entry.removeNote ?? "")
    }

    /// The item's `update-trust-info`, the step after its review command, when the daemon gave
    /// one; nil otherwise, answered as `removal` is. See `PathRowButton.Kind.retrust`.
    var retrust: String? {
        if case .finding = self { return soleItem?.retrust }
        if let item = asItem { return item.retrust }
        guard case .item(let entry, _) = self, let command = entry.retrustCommand,
            !command.isEmpty
        else { return nil }
        return command
    }

    /// The folder check on the item's removal, as `removal` answers for a finding of one item.
    var removeCheck: RemoveCheck? {
        if case .finding = self { return soleItem?.removeCheck }
        if let item = asItem { return item.removeCheck }
        guard case .item(let entry, _) = self else { return nil }
        return entry.removeCheck
    }

    /// An app's full removal and what it takes, nil where the item has none.
    var fullRemoval: (command: String, note: String)? {
        if case .finding = self { return soleItem?.fullRemoval }
        if let item = asItem { return item.fullRemoval }
        guard case .item(let entry, _) = self, let command = entry.removeFullCommand,
            !command.isEmpty
        else { return nil }
        return (command, entry.removeFullNote ?? "")
    }

    /// The daemon's label for the item's command, `install early` on a cooling update; nil for
    /// every other row. A finding of one item answers for that item, as its command does.
    var commandLabel: String? {
        if case .finding = self { return soleItem?.commandLabel }
        if let item = asItem { return item.commandLabel }
        guard case .item(let entry, _) = self else { return nil }
        return entry.commandLabel
    }

    /// A finding's only item, which the finding row stands for: its command, path and remove
    /// command are that item's, so selecting the finding offers what selecting the item would.
    /// Selecting the header of a one-item finding and getting no *Copy Remove Command* while the
    /// item row had one sent the operator a row down to find it, as the command once did.
    private var soleItem: OutlineNode? {
        guard case .finding(let resolution) = self, resolution.items.count == 1,
            let only = resolution.items.first
        else { return nil }
        return .item(only, parent: resolution)
    }

    /// Column three: a one-liner to copy. Newlines are escaped so a multi-line command stays on
    /// one row rather than silently truncating at the first break.
    ///
    /// A finding with no command of its own and exactly one item offers that item's: one command
    /// does fix it, and saying "No single command fixes this one" sent the operator a row down to
    /// find it. Two or more items keep the empty answer, because no one of theirs closes the rest.
    var command: String {
        switch self {
        case .item(let entry, let parent), .entry(let entry, let parent):
            let raw = entry.command.isEmpty ? parent.command : entry.command
            return OutlineNode.singleLine(raw)
        case .finding(let resolution):
            if resolution.command.isEmpty, let only = soleItem {
                return only.command
            }
            return OutlineNode.singleLine(resolution.command)
        default:
            return ""
        }
    }

    /// The walkthrough key of the finding this row belongs to; "" where there is none.
    var walkthroughKey: String {
        switch self {
        case .finding(let resolution):
            return resolution.walkthrough
        case .item(_, let parent), .entry(_, let parent):
            return parent.walkthrough
        default:
            return ""
        }
    }

    static func singleLine(_ command: String) -> String {
        command
            .replacingOccurrences(of: "\\\n", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
            .split(separator: " ", omittingEmptySubsequences: true)
            .joined(separator: " ")
    }

    /// The key of the section snoozed findings are listed under, after the three lights.
    static let snoozedKey = "snoozed"

    /// Every finding the tree lists, wherever it is drawn: under a light, under *Snoozed*, or
    /// waiting under *Checked*. A re-check asks this whether its finding is still listed, so a
    /// waiting finding is never read as gone because it is not under a light.
    static func listedFindings(in tree: [OutlineNode]) -> [Resolution] {
        tree.flatMap { node -> [Resolution] in
            switch node {
            case .light(_, _, let findings, _): return findings
            case .confirmed(let waiting, _, _): return waiting
            default: return []
            }
        }
    }

    /// How many things a report covers: every item of every finding, a finding with no items as
    /// one, and every thing confirmed fine. *Checked* states it, so the heading says how much the
    /// checks look after, not only how much is fine.
    static func trackedCount(_ resolutions: [Resolution], _ verifications: [Verification]) -> Int {
        resolutions.reduce(0) { $0 + max($1.count, 1) } + verifications.reduce(0) { $0 + $1.count }
    }

    /// Groups findings under their light, in the daemon's light order, dropping empty lights.
    /// The caller decides which findings are on screen (`ExpertKnowledge.hiddenFromMainWindow`).
    /// Snoozed findings are listed together after the lights, so the work under each light is
    /// what is asked now and every snooze is visible, with its end, in one place. Findings with
    /// nothing to do now go under *Checked* beside what was confirmed fine, because they are not
    /// work. Within a light, rows are in `OutlineOrder`, and a repo or app two findings point at
    /// gets one heading (`OutlineThing`).
    ///
    /// `notCompared` are the dimmed headings, each under its light after the findings; the caller
    /// passes none under *Hide Complete*, and a light with only a dimmed heading is still drawn.
    static func tree(
        from resolutions: [Resolution], verifications: [Verification] = [],
        ranking: ResolutionRanking? = nil, tracked: Int? = nil, notCompared: [NotCompared] = []
    ) -> [OutlineNode] {
        let active = resolutions.filter { !$0.snoozed }
        let work = active.filter(\.actionable)
        let waiting = active.filter { !$0.actionable }
        var rows: [OutlineNode] = StatusStore.lightOrder.compactMap { key in
            let owned = OutlineOrder.sorted(work.filter { $0.light == key }, ranking: ranking)
            let unmeasured = notCompared.filter { $0.light == key }
            guard !owned.isEmpty || !unmeasured.isEmpty else { return nil }
            return .light(
                key: key, label: LightLabels.title(for: key),
                findings: OutlineThing.marking(owned), notCompared: unmeasured
            )
        }
        let snoozed = resolutions.filter(\.snoozed)
        if !snoozed.isEmpty {
            rows.append(.light(key: snoozedKey, label: "Snoozed", findings: snoozed))
        }
        // Last, and collapsed: reassurance should be reachable without being in the way of the
        // work. Somebody opening this window usually came to do something.
        if !verifications.isEmpty || !waiting.isEmpty {
            rows.append(.confirmed(
                waiting: waiting, groups: verifications,
                tracked: tracked ?? trackedCount(resolutions, verifications)
            ))
        }
        return rows
    }
}

/// A repo or app that two or more findings point at, with every item of theirs at it.
///
/// The Side Quests window's grouping rule (`SideQuests.things`): an item is at its path, or, when
/// it has none, at its category and name. Only a thing two findings share gets a heading; an item
/// only one finding names is already one row under that finding, and a heading over one row
/// would double the outline's length for nothing.
struct OutlineThing {
    let id: String
    let name: String
    let path: String
    let entries: [(item: ResolutionItem, finding: Resolution)]

    /// How many findings point at it, which the heading counts.
    var findingCount: Int {
        Set(entries.map { $0.finding.category + "\u{0}" + $0.finding.title }).count
    }

    /// Where `item` is, for grouping. NUL cannot appear in a path, so a key with no path never
    /// collides with one.
    static func key(_ item: ResolutionItem, _ finding: Resolution) -> String {
        item.path.isEmpty ? finding.category + "\u{0}" + item.name : item.path
    }

    /// The things two or more of `findings` point at, by key.
    static func shared(by findings: [Resolution]) -> [String: OutlineThing] {
        var order: [String] = []
        var grouped: [String: [(item: ResolutionItem, finding: Resolution)]] = [:]
        for finding in findings {
            for item in finding.items {
                let key = key(item, finding)
                if grouped[key] == nil { order.append(key) }
                grouped[key, default: []].append((item, finding))
            }
        }
        var things: [String: OutlineThing] = [:]
        for key in order {
            let entries = grouped[key] ?? []
            let thing = OutlineThing(
                id: key, name: displayName(entries[0].item), path: entries[0].item.path,
                entries: entries
            )
            if thing.findingCount > 1 { things[key] = thing }
        }
        return things
    }

    /// `findings` with each one told which of its items are drawn under a thing instead.
    static func marking(_ findings: [Resolution]) -> [Resolution] {
        let shared = shared(by: findings)
        return findings.map { finding in
            var marked = finding
            marked.itemsUnderThings = Set(
                finding.items.map { key($0, finding) }.filter { shared[$0] != nil }
            )
            return marked
        }
    }

    private static func displayName(_ item: ResolutionItem) -> String {
        item.path.hasPrefix("/") ? (item.path as NSString).lastPathComponent : item.name
    }
}

/// The order of rows within a light, top to bottom: what to do first.
///
/// Blocking before optional, always: a failing light is what the window is for (rule 1). Then
/// easy wins: the ranking table's Impact minus its Effort, highest first, so a one-command fix
/// that keeps a light clear rises above research that tidies a disk, and a critical row that
/// takes a day does not bury three quick ones. Then lower Effort, then the daemon's own
/// cheapest-first order. A category the table does not rank scores as `SideQuests` scores it,
/// after every ranked one. With no table in the build every score ties and the daemon's order
/// stands, as it did before the table existed.
enum OutlineOrder {
    static func sorted(_ findings: [Resolution], ranking: ResolutionRanking?) -> [Resolution] {
        let keyed = findings.enumerated().map { index, finding -> ([Int], Resolution) in
            let row = ranking?.categories[finding.category]
            let effort = row?.effort ?? SideQuests.unrankedEffort
            let impact = row?.impact ?? SideQuests.unrankedImpact
            let score = ranking == nil ? 0 : impact - effort
            return ([finding.blocksLight ? 0 : 1, -score, ranking == nil ? 0 : effort, index],
                    finding)
        }
        return keyed.sorted { $0.0.lexicographicallyPrecedes($1.0) }.map(\.1)
    }
}

enum LightLabels {
    static func title(for key: String) -> String {
        switch key {
        case "apple": return "Apple"
        case "git": return "Git"
        case "thirdparty": return "Third-party"
        default: return key
        }
    }
}

/// What the Resolution window keeps struck through after a reload: rows that were listed and are
/// not any more.
///
/// Matched by what a row is about, never by its title. A finding's title leads with its count,
/// so a finding that lost one of three items was drawn twice: as "2 apps…" in the list and as
/// "3 apps…" struck through below it, which reads as a finding that closed.
enum ResolvedHistory {
    /// One struck-through row: what it was about, and what it said when it was last listed.
    struct Entry: Equatable {
        let identity: String
        let title: String
        let path: String

        var node: OutlineNode { .resolved(title: title, path: path) }
    }

    /// The history after a reload from `before` to `after`: rows still absent stay, rows that
    /// came back leave, and each row listed before and absent now joins, once.
    static func update(
        _ history: [Entry], before: [OutlineNode], after: [OutlineNode]
    ) -> [Entry] {
        let now = Set(listed(after).map(\.identity))
        let stillGone = history.filter { !now.contains($0.identity) }
        let newlyGone = listed(before).filter { !now.contains($0.identity) }
        var seen = Set<String>()
        // Keeps the first entry for each identity, the older history ahead of the new.
        return (stillGone + newlyGone).filter { seen.insert($0.identity).inserted }
    }

    /// What a row is about, or nil for a row that is never struck through.
    ///
    /// A finding is its category, whether it blocks, and its `title_key` - its title with every
    /// number masked when it has no key - so a count moving or a build rewording its title keeps
    /// it the same finding while a blocking row emptied into an optional one does not. An item is its category and path - its name when it has no path - and not
    /// its finding, so a repo moved to another row of the same category is still listed. The
    /// confirmed section and lights are never struck through: a verification
    /// leaving the report means it stopped being checked, which is not the same as fixed.
    static func identity(of node: OutlineNode) -> String? {
        let separator = "\u{1F}"
        switch node {
        case .finding(let resolution):
            // The key when there is one: "1 app" and "2 apps" differ by a word.
            let masked = SeenFindings.shape(of: resolution)
            return ["finding", resolution.category, "\(resolution.blocksLight)", masked]
                .joined(separator: separator)
        case .item(let entry, let parent), .entry(let entry, let parent):
            return ["item", parent.category, entry.path.isEmpty ? entry.name : entry.path]
                .joined(separator: separator)
        case .light, .thing, .confirmed, .verified, .verifiedItem, .resolved, .notCompared,
             .notComparedGroup, .notComparedItem:
            // A dimmed heading leaving the report means the check compared more, or stopped
            // looking; neither is something fixed, so it is never struck through.
            return nil
        }
    }

    /// Every row in `tree` that can be struck through, depth first.
    private static func listed(_ tree: [OutlineNode]) -> [Entry] {
        tree.flatMap { node -> [Entry] in
            let own = identity(of: node).map {
                Entry(identity: $0, title: node.title, path: node.path)
            }
            return (own.map { [$0] } ?? []) + listed(node.children)
        }
    }
}
