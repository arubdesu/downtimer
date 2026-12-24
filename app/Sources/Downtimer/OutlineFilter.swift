import Foundation

/// One row of the outline as the search field leaves it: the row, the children still drawn under
/// it, and whether it is there for its own words or only for a match beneath it.
struct FilteredRow {
    let node: OutlineNode
    let children: [FilteredRow]
    /// True when the row's own name, *Where* or command matched; it then keeps every row under
    /// it. False on a heading kept only because something beneath it matched.
    let matchedItself: Bool
    /// How many children the row has with an empty field, the "of 101" in "2 of 101 match".
    let total: Int

    /// "2 of 101 match" on a heading some of whose children the search hid; nil otherwise, so a
    /// heading with every child drawn reads as it does with an empty field.
    var matchNote: String? {
        guard !matchedItself, children.count < total else { return nil }
        return OutlineFilter.matchNote(matched: children.count, of: total)
    }
}

/// The search over the Resolutions window's outline, as a pure function of the query and the
/// tree the title-bar choices and light switches already drew.
///
/// It narrows what is drawn and nothing else: the window's header line and the sidebar's counts
/// are computed from the report, never from this, so a filter cannot hide that a light is
/// failing. A heading whose children are partly hidden says how many matched for the same
/// reason - the rows it no longer draws are still there.
enum OutlineFilter {
    /// The query as matched: surrounding spaces dropped, so a stray space is not a search.
    static func normalized(_ query: String) -> String {
        query.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Whether `query` filters anything. An empty field draws the whole outline.
    static func isActive(_ query: String) -> Bool { !normalized(query).isEmpty }

    /// `rows` with only what matches `query`, its headings and everything under a matching
    /// heading; nil when `query` is empty, which means draw `rows` as they are. An empty array is
    /// a search that matched nothing, which the window draws as one line (`nothingMatches`).
    static func apply(_ query: String, to rows: [OutlineNode]) -> [FilteredRow]? {
        let needle = normalized(query)
        guard !needle.isEmpty else { return nil }
        return rows.compactMap { filter($0, needle) }
    }

    /// Whether `node`'s own words contain `needle`, ignoring case: its name, its *Where* and its
    /// command as the window draws them. A light is matched by its name, not by its heading's
    /// count line, so typing "fix" does not keep every light whole.
    static func matches(_ node: OutlineNode, _ needle: String) -> Bool {
        let name: String
        if case .light(_, let label, _, _) = node {
            name = label
        } else {
            name = node.title
        }
        // The command as drawn, so a masked credential is never matched through its mask.
        return [name, node.path, CommandCredential.displayed(node.command)].contains {
            $0.range(of: needle, options: [.caseInsensitive, .diacriticInsensitive]) != nil
        }
    }

    /// The one line the outline shows when the search matched nothing.
    static func nothingMatches(_ query: String) -> String {
        localized("Nothing matches “\(normalized(query))”")
    }

    static func matchNote(matched: Int, of total: Int) -> String {
        localized("\(matched) of \(total) match")
    }

    private static func filter(_ node: OutlineNode, _ needle: String) -> FilteredRow? {
        let children = node.children
        if matches(node, needle) {
            return whole(node)
        }
        let kept = children.compactMap { filter($0, needle) }
        guard !kept.isEmpty else { return nil }
        return FilteredRow(node: node, children: kept, matchedItself: false, total: children.count)
    }

    /// `node` and everything under it, drawn as it is with an empty field.
    private static func whole(_ node: OutlineNode) -> FilteredRow {
        let children = node.children
        return FilteredRow(
            node: node, children: children.map(whole), matchedItself: true, total: children.count
        )
    }
}

extension OutlineFilter {
    /// Whether the row `key` names is among `rows` or anywhere under them.
    static func contains(_ key: OutlineRowKey, in rows: [FilteredRow]) -> Bool {
        rows.contains { OutlineRowKey($0.node) == key || contains(key, in: $0.children) }
    }
}
