import AppKit

/// Enough to find the same row again after a reload has rebuilt every node.
///
/// A title alone is not: an item name can repeat under two findings. Rows that cannot be selected - lights, the confirmed heading, struck-
/// through history - have no key.
enum OutlineRowKey: Equatable {
    case finding(category: String, title: String)
    case item(category: String, finding: String, name: String, path: String)
    case verified(category: String)
    case verifiedItem(category: String, name: String, path: String)
    /// A row of a dimmed heading: the heading with `reason` empty, a reason with `name` empty, or
    /// one tool.
    case notCompared(category: String, reason: String, name: String, path: String)

    init?(_ node: OutlineNode) {
        switch node {
        case .finding(let resolution):
            self = .finding(category: resolution.category, title: resolution.title)
        case .item(let entry, let parent), .entry(let entry, let parent):
            self = .item(
                category: parent.category, finding: parent.title, name: entry.name,
                path: entry.path
            )
        case .verified(let group):
            self = .verified(category: group.category)
        case .verifiedItem(let entry, let parent):
            self = .verifiedItem(category: parent.category, name: entry.name, path: entry.path)
        case .notCompared(let rollup):
            self = .notCompared(category: rollup.category, reason: "", name: "", path: "")
        case .notComparedGroup(let group, let parent):
            self = .notCompared(category: parent.category, reason: group.reason, name: "", path: "")
        case .notComparedItem(let entry, let group, let parent):
            self = .notCompared(
                category: parent.category, reason: group.reason, name: entry.name, path: entry.path
            )
        case .light, .thing, .confirmed, .resolved:
            return nil
        }
    }

    /// The category the row belongs to, which is what the sidebar knows it by.
    var category: String {
        switch self {
        case .finding(let category, _), .item(let category, _, _, _), .verified(let category),
             .verifiedItem(let category, _, _), .notCompared(let category, _, _, _):
            return category
        }
    }
}

enum OutlineSelection {
    /// Where the selection goes after a reload, given the row it was on.
    ///
    /// The same row if it survived; then the same thing under a new title, since a count in a
    /// finding's title moves whenever one of its items closes; then the finding it belonged to;
    /// then nothing. Never an unrelated row: landing on somebody else's finding reads as the
    /// window having navigated on its own, and leaving the old index selected does exactly that
    /// once the rows under it have shifted.
    static func restore(_ key: OutlineRowKey?, in tree: [OutlineNode]) -> OutlineRowKey? {
        guard let key else { return nil }
        let drawn = flatten(tree)
        let rows = drawn.map(\.key)
        if rows.contains(key) { return key }
        switch key {
        case .item(let category, _, let name, let path):
            return rows.first { sameItem($0, category: category, name: name, path: path) }
                ?? preferredFinding(category, in: drawn)
        case .verifiedItem(let category, let name, let path):
            let confirmed = rows.first {
                guard case .verifiedItem(category, let other, let otherPath) = $0 else {
                    return false
                }
                return path.isEmpty ? other == name : otherPath == path
            }
            return confirmed
                // The confirmed thing became a finding.
                ?? rows.first { sameItem($0, category: category, name: name, path: path) }
                ?? rows.first { $0 == .verified(category: category) }
                ?? preferredFinding(category, in: drawn)
        case .finding(let category, _), .verified(let category):
            return preferredFinding(category, in: drawn)
        case .notCompared(let category, let reason, _, _):
            // Its reason, then the heading: never a finding, which is work this row was not about.
            let heading = OutlineRowKey.notCompared(category: category, reason: "", name: "", path: "")
            let group = OutlineRowKey.notCompared(
                category: category, reason: reason, name: "", path: ""
            )
            return rows.first { $0 == group } ?? rows.first { $0 == heading }
        }
    }

    /// Whether `key` sits anywhere beneath `node`, so the outline knows what to expand.
    static func contains(_ key: OutlineRowKey, under node: OutlineNode) -> Bool {
        node.children.contains { OutlineRowKey($0) == key || contains(key, under: $0) }
    }

    /// Depth-first, in the order the outline draws them, so "first" means highest on screen.
    static func flatten(
        _ nodes: [OutlineNode]
    ) -> [(key: OutlineRowKey, node: OutlineNode)] {
        var rows: [(key: OutlineRowKey, node: OutlineNode)] = []
        for node in nodes {
            // A row with no key is skipped, not its children: a light header still contributes
            // everything beneath it.
            if let key = OutlineRowKey(node) {
                rows.append((key: key, node: node))
            }
            rows += flatten(node.children)
        }
        return rows
    }

    private static func sameItem(
        _ key: OutlineRowKey, category: String, name: String, path: String
    ) -> Bool {
        guard case .item(category, _, let other, let otherPath) = key else { return false }
        // A path is the identity when there is one; an item with no location has only its name.
        return path.isEmpty ? other == name : otherPath == path
    }

    /// The category's blocking finding if it has one, else its first: the same preference the
    /// sidebar applies, so a reload never lands on optional work while blocking work is listed.
    private static func preferredFinding(
        _ category: String, in drawn: [(key: OutlineRowKey, node: OutlineNode)]
    ) -> OutlineRowKey? {
        let findings = drawn.filter {
            guard case .finding(category, _) = $0.key else { return false }
            return true
        }
        return (findings.first { $0.node.blocksLight == true } ?? findings.first)?.key
    }
}

/// Whether the thing a re-check was about is still listed once the report has been re-read.
enum RecheckListing: Equatable {
    case absent
    /// Listed, and at least one listing fails a light.
    case blocking
    /// Listed only by findings that fail no light.
    case optionalOnly
    /// The report could not be re-read, so what is listed is whatever was on screen before.
    case unreadable

    /// Item-scoped when `path` is set, category-scoped otherwise - the same scope the daemon
    /// was asked about. Only live findings count: the confirmed section lists things that are
    /// fine, and a re-check clearing a category leaves those exactly where they were.
    static func of(category: String, path: String, in tree: [OutlineNode]?) -> RecheckListing {
        guard let tree else { return .unreadable }
        let findings = OutlineNode.listedFindings(in: tree).filter { $0.category == category }
        let listing = path.isEmpty
            ? findings
            : findings.filter { finding in finding.items.contains { $0.path == path } }
        if listing.contains(where: { $0.blocksLight }) { return .blocking }
        return listing.isEmpty ? .absent : .optionalOnly
    }
}

/// How the outcome line is drawn. Shape and words show it as well as ink, the same rule the
/// menubar squares follow, so none of these depends on telling two colors apart.
enum RecheckTone: Equatable {
    case checking
    case cleared
    case open
    case optional
    /// Could not verify, or the answer and the window disagree. Never drawn like `cleared`.
    case unverified

    var marker: String {
        switch self {
        case .checking: return ""
        case .cleared: return StatusIndicatorImage.marker(for: .pass)
        case .open: return StatusIndicatorImage.marker(for: .fail)
        case .optional: return "\u{25AB}"  // the optional-finding marker the outline uses
        case .unverified: return StatusIndicatorImage.marker(for: .unknown)
        }
    }

    var color: NSColor {
        switch self {
        case .checking, .optional: return .secondaryLabelColor
        // The window's own "fine" and "blocking" tints, so the line agrees with the sidebar.
        case .cleared: return .systemTeal
        case .open: return .systemOrange
        case .unverified: return .labelColor
        }
    }
}

/// The line the detail pane keeps after a re-check, until the selection changes.
struct RecheckLine: Equatable {
    /// The app's own words: when, and what the answer was.
    let headline: String
    /// The daemon's words for a person (`RecheckOutcome.spoken`): what moved and what it
    /// measured, or why it could not.
    let note: String
    let tone: RecheckTone

    static let checking = RecheckLine(headline: "Re-checking…", note: "", tone: .checking)

    var text: String { note.isEmpty ? headline : headline + ": " + note }

    /// What is drawn: the marker first, as the outline draws ■ before a finding.
    var displayed: String { tone.marker.isEmpty ? text : tone.marker + "  " + text }

    /// The words without the glyph, which VoiceOver would otherwise read as a shape name.
    var accessibilityLabel: String {
        tone == .checking ? "Re-check in progress" : "Re-check result: " + text
    }

    /// The pane's sentence for one outcome, given what the reload found.
    ///
    /// "Cleared" is said only when the row has gone. Exit 0 with the row still listed is a
    /// contradiction and is reported as one; showing "Cleared" over a row that is still there
    /// is the disappointment this exists to prevent.
    static func outcome(
        _ outcome: RecheckOutcome, listing: RecheckListing, wasConfirmed: Bool, clock: String,
        subject: String?
    ) -> RecheckLine {
        let (phrase, tone) = phrase(outcome.verdict, listing, wasConfirmed)
        let when = subject.map { "Re-checked \($0) at \(clock)" } ?? "Re-checked \(clock)"
        return RecheckLine(
            headline: "\(when) — \(phrase)\(disagreement(outcome))", note: outcome.spoken,
            tone: tone
        )
    }

    /// Says that the two halves disagreed without repeating either one's word: echoing it would
    /// put "cleared" on a line whose verdict is not, and the log keeps the specifics. When one
    /// could not tell, neither side "wins" - saying the exit status did would invite reading its
    /// cleared or open as what was found.
    private static func disagreement(_ outcome: RecheckOutcome) -> String {
        guard outcome.disagreement != nil else { return "" }
        let ending = outcome.verdict == .unknown ? "and one of them could not tell" : "which wins"
        return " (the daemon's report disagreed with its exit status, \(ending))"
    }

    private static func phrase(
        _ verdict: RecheckVerdict, _ listing: RecheckListing, _ wasConfirmed: Bool
    ) -> (String, RecheckTone) {
        switch (verdict, listing) {
        case (.unknown, _):
            return ("could not verify", .unverified)
        case (.cleared, .absent):
            // A confirmed row has nothing to clear; the honest answer is that it is still fine.
            return (wasConfirmed ? "still fine, nothing to fix" : "cleared", .cleared)
        case (.cleared, .optionalOnly):
            return ("nothing blocking remains; still listed as optional", .optional)
        case (.cleared, .blocking):
            return ("re-check reported cleared, but the row is still listed", .unverified)
        case (.cleared, .unreadable):
            return (
                "re-check reported cleared, but the report could not be re-read to confirm",
                .unverified
            )
        case (.open, .absent):
            return ("re-check reported still open, but the row is no longer listed", .unverified)
        case (.open, .optionalOnly):
            // Open, and nothing it lists blocks a light: the optional row's own hollow square,
            // never ■, which beside something that blocks nothing teaches a person to ignore ■.
            return ("still listed as optional", .optional)
        case (.open, _):
            return ("still open", .open)
        }
    }
}

/// One click of *Re-check This*, captured when it was made.
struct RecheckRequest: Equatable {
    /// Distinguishes two clicks on the same row, so a slow answer cannot land on a newer one.
    let id: Int
    let category: String
    /// Empty when the whole category was asked about.
    let path: String
    /// The row it was asked from.
    let key: OutlineRowKey?
    let title: String
    let wasConfirmed: Bool
    /// What each square drew when the click was made, or nil when status.json was unreadable.
    let lightsBefore: [String: LightState]?
}

/// What the window does once a re-check has answered and the report has been re-read.
struct RecheckAftermath: Equatable {
    let selection: OutlineRowKey?
    let line: RecheckLine
    let refreshIcon: Bool

    /// Decides everything, and asks for the icon to be repainted in the same pass when a
    /// square would now draw differently. Through a callback so the decision and the request
    /// are one step: a re-check that unblocked a light must not wait for the 60-second poll.
    ///
    /// `tree` is what the outline now draws. When the report could not be re-read the window
    /// draws no rows, so nothing is selected and the listing is `unreadable` rather than
    /// computed from an empty tree, which would read as the finding being gone.
    static func settle(
        _ request: RecheckRequest,
        outcome: RecheckOutcome,
        tree: [OutlineNode],
        reportReadable: Bool,
        lightsAfter: [String: LightState]?,
        clock: String,
        requestIconRefresh: () -> Void
    ) -> RecheckAftermath {
        let selection = OutlineSelection.restore(request.key, in: tree)
        let listing = RecheckListing.of(
            category: request.category, path: request.path, in: reportReadable ? tree : nil
        )
        // Named only when the selection is not on the row it was asked about, so a "cleared"
        // shown on the surviving parent finding cannot be read as being about that finding.
        // A finding heading re-checked answers for its whole category, so landing on a finding
        // of that category - the same one renamed, since its title counts its items - names
        // nothing: the old title would state the count from before the re-check.
        let subject = selection == request.key
            || sameCategoryFinding(request, selection) ? nil : request.title
        let line = RecheckLine.outcome(
            outcome, listing: listing, wasConfirmed: request.wasConfirmed, clock: clock,
            subject: subject
        )
        let refresh = needsIconRefresh(
            report: outcome.report, before: request.lightsBefore, after: lightsAfter
        )
        if refresh {
            requestIconRefresh()
        }
        return RecheckAftermath(selection: selection, line: line, refreshIcon: refresh)
    }

    private static func sameCategoryFinding(
        _ request: RecheckRequest, _ selection: OutlineRowKey?
    ) -> Bool {
        guard request.path.isEmpty, case .finding(let asked, _)? = request.key,
              case .finding(let landed, _)? = selection else { return false }
        return asked == landed
    }

    /// Whether the menubar would draw differently now than when the click was made.
    ///
    /// The report's `light_passed` is honored even when status.json cannot be compared, and any
    /// square that changed counts - a light whose verdict a re-check retired draws as unknown,
    /// which is as much a change as one that passed.
    static func needsIconRefresh(
        report: RecheckReport?, before: [String: LightState]?, after: [String: LightState]?
    ) -> Bool {
        if let report, report.lightPassed == true, let light = report.light,
           before?[light] != .pass {
            return true
        }
        return before != after
    }
}

/// The outcome line's lifetime: set by a click, kept through every reload, gone when the
/// operator selects something else.
///
/// The anchor is the row the line belongs to. A reload re-selects rows itself, and that must not
/// count as the operator moving; so the window moves the anchor with its own selection and only
/// a selection somewhere other than the anchor clears the line.
struct RecheckPaneState: Equatable {
    private(set) var anchor: OutlineRowKey?
    private(set) var line: RecheckLine?
    private(set) var pending: RecheckRequest?

    mutating func begin(_ request: RecheckRequest) {
        pending = request
        anchor = request.key
        line = .checking
    }

    /// A selection the operator made. The same row reported again is not a change.
    mutating func select(_ key: OutlineRowKey?) {
        guard key != anchor else { return }
        dismiss()
    }

    /// The window moved the selection itself, during a reload.
    mutating func follow(_ key: OutlineRowKey?) {
        guard line != nil else { return }
        anchor = key
    }

    mutating func dismiss() {
        anchor = nil
        line = nil
        pending = nil
    }

    /// Whether the operator is still on the row this request was made from.
    func isAttached(_ request: RecheckRequest) -> Bool {
        pending?.id == request.id
    }

    /// Takes the answer if it is still wanted. False when the operator moved on while it ran:
    /// the row they moved to has no line, and an old click's answer must not appear on it.
    @discardableResult
    mutating func finish(_ request: RecheckRequest, _ aftermath: RecheckAftermath) -> Bool {
        guard isAttached(request) else { return false }
        pending = nil
        anchor = aftermath.selection
        line = aftermath.line
        return true
    }
}
