import Foundation

/// What the pane says about one row, for both places a row is read: the Resolutions window's pane
/// and the Side Quests window's panel. **The one place that wording is decided**, so a finding
/// reads the same in both windows and a change to it is made once.
///
/// The finding's measured detail is split in two. `summary` is what is always shown: the row's
/// title and the detail's first sentence. `more` is the rest of the detail and the command note,
/// which each window draws under a *More* disclosure. The first sentence is the one the daemon
/// leads with, which states what was measured; the rest is how, and what to know before acting,
/// which the walkthrough behind the (i) also covers.
///
/// An item's summary leaves out what the reader can already see. In the Resolutions window the
/// outline shows the finding above the item (its heading, or the finding named in an entry row),
/// so the summary is the item's title (and its own detail, when the name counts tools rather than
/// listing them) and the first sentence leads *More*. The Side Quests
/// panel has no outline above it, so there the item keeps the finding's title and first sentence.
/// The caller says which, through `outlineShowsParent`; nothing here asks which window it is in.
struct PaneContent: Equatable {
    /// The always-visible text: the row's title, and for a finding the finding's first sentence.
    /// An item adds its own detail where it has one, and the finding's title and first sentence
    /// only where no outline shows them.
    let summary: String
    /// The rest of the measured detail and the command note, or "" when there is nothing more,
    /// in which case no *More* is drawn.
    let more: String
    /// The line beginning `$`, or the sentence saying why there is none.
    let commandLine: String
    /// The command *Copy Command* copies; "" when there is none.
    let command: String
    /// The step under the command, when the row has one: *Or remove it:* and the remove command,
    /// or a refused override's *After reading what changed, trust it again:* and its
    /// `update-trust-info`. The pane shows it in a label and a well under the command.
    let secondStep: SecondStep?
    /// The caution and the row's location, under the command.
    let note: String
    let copyTitle: String
    /// The walkthrough the (i) opens, by `**Walkthrough key:**`; "" when there is none.
    let walkthroughKey: String
    /// The path a walkthrough's `<path>` is filled with, and *Reveal* shows.
    let revealPath: String?

    struct SecondStep: Equatable {
        enum Kind: Equatable { case removal, retrust }
        let kind: Kind
        let label: String
        let command: String
    }

    /// The pane for `node`: a finding heading, an item (under its finding or under a repo or app),
    /// or a confirmed row. `outlineShowsParent` is whether the window draws the item's finding
    /// where the reader sees it beside the pane: true for the Resolutions window, false for the
    /// Side Quests panel. It changes only an item's pane.
    static func of(_ node: OutlineNode, outlineShowsParent: Bool) -> PaneContent {
        // A removal and a re-trust never meet on one item: one is a tool's, the other an
        // override's.
        let secondStep = ResolutionWindow.removalHint(for: node.removal).map {
            SecondStep(kind: .removal, label: $0.label, command: $0.command)
        } ?? ResolutionWindow.retrustHint(for: node.retrust).map {
            SecondStep(kind: .retrust, label: $0.label, command: $0.command)
        }
        let command = node.command
        let copyTitle = CopyCommandButton.title(
            command: command, removal: node.removal, label: node.commandLabel
        )
        switch node.asItem ?? node {
        case .finding(let resolution):
            let split = Self.split(resolution)
            return PaneContent(
                summary: paragraphs([node.title, split.first]),
                more: split.more,
                commandLine: ResolutionWindow.headingCommandLine(resolution, command),
                command: command, secondStep: secondStep,
                note: lines([caution(resolution)] + noticeLines(resolution.notices)),
                copyTitle: copyTitle, walkthroughKey: node.walkthroughKey,
                revealPath: node.revealPath
            )
        case .item(let entry, let parent):
            let split = Self.split(parent)
            let item = OutlineNode.item(entry, parent: parent)
            // A first sentence that only restates the item's title is said once, by the title.
            let first = Self.restates(split.first, item.title) ? "" : split.first
            // The Resolutions outline already shows the finding, so its title is not repeated and
            // what was measured moves under *More*. The Side Quests panel shows no finding above
            // the item, so there the item is followed by its finding and what was measured.
            // The item's own detail, where it has one, is what its name counted rather than
            // listed (every tool one recipe closes), so it follows the name in both windows.
            let own = entry.detail ?? ""
            let summary = outlineShowsParent
                ? paragraphs([item.title, own])
                : paragraphs([item.title, own, OutlineNode.finding(parent).title, first])
            return PaneContent(
                summary: summary,
                more: outlineShowsParent ? paragraphs([first, split.more]) : split.more,
                commandLine: plainCommandLine(command),
                command: command, secondStep: secondStep,
                note: lines(
                    [caution(parent), entry.path] + noticeLines(parent.notices(for: entry))
                ),
                copyTitle: copyTitle, walkthroughKey: node.walkthroughKey,
                revealPath: node.revealPath
            )
        case .notCompared(let rollup):
            // The heading: the funnel first, then each reason in a line of its own under *More*.
            let parts = firstSentence(of: rollup.detail)
            let reasons = rollup.groups.map { group in
                paragraphs([OutlineNode.groupTitle(group), group.meaning, group.remedy])
            }
            return notComparedPane(
                summary: paragraphs([rollup.title, parts.first]),
                more: paragraphs([parts.rest] + reasons), note: "", revealPath: nil
            )
        case .notComparedGroup(let group, let parent):
            return notComparedPane(
                summary: paragraphs([
                    OutlineNode.groupTitle(group), group.meaning,
                    group.remedy.isEmpty ? Self.nothingToDo : group.remedy,
                ]),
                more: "", note: parent.title, revealPath: nil
            )
        case .notComparedItem(let entry, let group, let parent):
            return notComparedPane(
                summary: paragraphs([
                    entry.name, OutlineNode.groupTitle(group), group.meaning,
                    group.remedy.isEmpty ? Self.nothingToDo : group.remedy,
                ]),
                more: "", note: [parent.title, entry.path].filter { !$0.isEmpty }
                    .joined(separator: "\n"),
                revealPath: node.revealPath
            )
        default:
            return PaneContent(
                summary: node.title, more: "", commandLine: plainCommandLine(command),
                command: command, secondStep: secondStep, note: node.path, copyTitle: copyTitle,
                walkthroughKey: node.walkthroughKey, revealPath: node.revealPath
            )
        }
    }

    /// The text the detail draws: the summary, and the rest under it once *More* is open.
    func detail(expanded: Bool) -> String {
        expanded && !more.isEmpty ? summary + "\n\n" + more : summary
    }

    /// The row's walkthrough with its placeholders filled from this row, or nil when the row
    /// names none or `document` is not in this build.
    func walkthroughText(in document: String?) -> String? {
        guard let document, let section = Walkthrough.section(key: walkthroughKey, in: document)
        else { return nil }
        return Walkthrough.readable(
            Walkthrough.filled(
                section, path: revealPath ?? "", command: CommandCredential.displayed(command)
            )
        )
    }

    /// The finding's first sentence, and the rest of its detail with the command note.
    static func split(_ resolution: Resolution) -> (first: String, more: String) {
        let parts = firstSentence(of: resolution.detail)
        return (parts.first, paragraphs([parts.rest, resolution.commandNote]))
    }

    /// Whether `sentence` says nothing `title` does not: equal once each is lowercased, a
    /// trailing period dropped, whitespace collapsed, and every version arrow or comparison
    /// (`->`, `→`, `<`, `<=`, `≤`, `>`, `>=`, `≥`) read as one mark. So "DaisyDisk 4.34.3 <
    /// 4.34.5" restates the item "DaisyDisk 4.34.3 -> 4.34.5".
    static func restates(_ sentence: String, _ title: String) -> Bool {
        !sentence.isEmpty && normalized(sentence) == normalized(title)
    }

    private static func normalized(_ text: String) -> String {
        var text = text.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        if text.hasSuffix(".") { text.removeLast() }
        for mark in ["->", "<=", ">=", "→", "≤", "≥", "<", ">"] {
            text = text.replacingOccurrences(of: mark, with: " → ")
        }
        return text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    /// `text`'s first sentence and everything after it, trimmed. The system's sentence boundaries
    /// rather than a split on ". ", so a version (`2.43.7.`), a decimal (`27.7 GB`) or `e.g.`
    /// does not end the sentence early.
    static func firstSentence(of text: String) -> (first: String, rest: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        var end: String.Index?
        trimmed.enumerateSubstrings(
            in: trimmed.startIndex..<trimmed.endIndex, options: .bySentences
        ) { _, range, _, stop in
            end = range.upperBound
            stop = true
        }
        guard let end else { return (trimmed, "") }
        return (
            String(trimmed[..<end]).trimmingCharacters(in: .whitespacesAndNewlines),
            String(trimmed[end...]).trimmingCharacters(in: .whitespacesAndNewlines)
        )
    }

    /// The command line under any row of a dimmed heading, which has nothing to copy.
    static let notComparedCommandLine = localized(
        "Nothing to copy: these were not compared, so no command applies."
    )
    /// A reason with no remedy says so, rather than leaving the pane to imply one.
    static let nothingToDo = localized("Nothing to do here for now.")

    /// A pane for a row of a dimmed heading: no command, no walkthrough, nothing to copy.
    private static func notComparedPane(
        summary: String, more: String, note: String, revealPath: String?
    ) -> PaneContent {
        PaneContent(
            summary: summary, more: more, commandLine: notComparedCommandLine, command: "",
            secondStep: nil, note: note, copyTitle: CopyCommandButton.plainTitle,
            walkthroughKey: "", revealPath: revealPath
        )
    }

    private static func paragraphs(_ parts: [String]) -> String {
        parts.filter { !$0.isEmpty }.joined(separator: "\n\n")
    }

    /// A flaky source's line under the command, worded as the light's details word it.
    static func noticeLines(_ notices: [LightNotice]) -> [String] {
        notices.map { localized("Flaky source (fails no light): ") + $0.text }
    }

    private static func lines(_ parts: [String]) -> String {
        parts.filter { !$0.isEmpty }.joined(separator: "\n")
    }

    private static func caution(_ resolution: Resolution) -> String {
        resolution.caution.isEmpty ? "" : "⚠︎ " + resolution.caution
    }

    private static func plainCommandLine(_ command: String) -> String {
        command.isEmpty
            ? localized("No single command fixes this one.")
            : "$ " + CommandCredential.displayed(command)
    }
}
