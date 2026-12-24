import Foundation

/// Which findings the menu has already shown, so something that appeared since the last look
/// reads differently from something that has been standing for weeks.
///
/// The diffing is pure — a set in, a list in, what is new out — because the interesting parts
/// are three judgments, and every one of them is arithmetic on strings rather than anything
/// that needs a menubar to exercise.
///
/// **What identifies a finding.** Not the category. `resolutions.py` reuses one category across
/// several rows — `terraform`, `pre-commit` and `autopkg-repos` each produce two — so a category
/// cannot tell two findings apart. Not the title either: titles interpolate their own counts
/// ("3 apps unused long enough to be worth removing"), so closing one of three would rename
/// the finding and the two left over would read as brand new. Identity is per *item* instead:
/// light, category, and the item's name and path, which are the names of the offending things
/// themselves. A finding is new when it has an item that has not been shown yet. That is also
/// the granularity a person actually cares about — a fourth unused app is the news, not the row
/// it arrived in.
///
/// **A finding that vanishes and comes back counts as new.** The store is a snapshot of what was
/// on screen at the last look, not a ledger of everything ever seen, so recording drops
/// fingerprints that are no longer in the report. A cumulative union would be less work and
/// strictly worse: a repo you cleaned and then dirtied again is a regression, and regressions
/// are the whole reason for the feature. The price is being told twice about something that
/// flickered out and back, which is the direction to be wrong in — the other way silently hides
/// a real problem. It also bounds the file by what is wrong now instead of by history.
///
/// **When "seen" is recorded** is in `AppDelegate.recordSeen`, and only from two places: a
/// light's submenu opening, which records that light alone, and the Resolutions window opening,
/// which records all three because it lists all three. Not the background refresh — it runs every
/// 60 seconds and on every write to the support directory, so recording there would mean nothing
/// was ever new. Not the root menu either: it shows a per-light count rather than the findings,
/// so marking them read there would burn the notice for a submenu nobody expanded.
enum SeenFindings {
    /// Schema on the file so a future format change can be detected rather than mis-decoded.
    static let schema = 1

    /// The app's own file, alongside the daemon's output but never read by it. The daemon
    /// describes the machine; this describes what a person has been shown, and letting the two
    /// mix would make the daemon's output depend on who had looked at the menu.
    static var url: URL {
        StatusStore.supportDirectory.appendingPathComponent("seen-findings.json")
    }

    /// Tab-separated because no category, item name or filesystem path contains a tab, while all
    /// three can contain the punctuation an obvious separator would use.
    private static let separator = "\t"

    /// A title with its numbers collapsed, which is the only stable thing an item-less finding
    /// has. Every count-only title interpolates its own count, so the digits have to go or a
    /// third provider pin falling behind would rename the row and read as a different problem.
    static func shape(of title: String) -> String {
        title.replacingOccurrences(of: "[0-9]+", with: "#", options: .regularExpression)
    }

    /// The shape of a finding: its `title_key` when the daemon wrote one, else its masked title.
    /// The key is the same at every count ("1 app", "2 apps" differ by a word) and in every
    /// wording, so a build that rewords a title has not opened a new finding.
    static func shape(of finding: Resolution) -> String {
        guard let key = finding.titleKey, !key.isEmpty else { return shape(of: finding.title) }
        return "key:" + key
    }

    /// Every fingerprint a finding contributes: one per item, or one for the finding's shape when
    /// it has no items to name.
    static func fingerprints(of finding: Resolution) -> [String] {
        let prefix = finding.light + separator + finding.category
        guard !finding.items.isEmpty else {
            // Aggregate rows are identified by shape rather than by count. One category can emit
            // several of them — `autopkg-repos`, `terraform` and `pre-commit` each do — so the
            // shape is what keeps them apart, and leaving the count out of it means a row that
            // oscillates by one does not announce itself forever. The cost is that an extra
            // offender inside an aggregate row goes unremarked; the rows that can name their
            // offenders have items, and those are identified one by one above.
            return [prefix + separator + shape(of: finding)]
        }
        return finding.items.map { prefix + separator + $0.name + separator + $0.path }
    }

    /// The categories whose findings are never announced as new: pre-commit and Terraform,
    /// which the operator opts into per repository and which never fail a light (decision
    /// *Pre-commit and Terraform findings never fail a light, and a repo is checked only when
    /// ticked*). Listed in the window as always; only the menu's *new* count and mark skip them.
    static let unannounced: Set<String> = [
        SidebarCategory.terraform.rawValue, SidebarCategory.precommit.rawValue,
    ]

    /// New means "has something not shown yet", not "is entirely unshown": a row that grew by
    /// one item is news, and requiring every item to be unseen would hide exactly that. A
    /// finding in an `unannounced` category is never new.
    static func isNew(_ finding: Resolution, seen: Set<String>) -> Bool {
        guard !unannounced.contains(finding.category) else { return false }
        return fingerprints(of: finding).contains { !seen.contains($0) }
    }

    /// Order is preserved, so callers keep the report's cheapest-first sort.
    static func newFindings(in findings: [Resolution], seen: Set<String>) -> [Resolution] {
        findings.filter { isNew($0, seen: seen) }
    }

    /// The set to persist once `light`'s submenu has been on screen. Intersecting with what the
    /// whole report currently contains is what makes a vanished finding new again on its return;
    /// the union then marks just the light that was actually read.
    static func snapshot(
        afterShowing light: String, findings: [Resolution], seen: Set<String>
    ) -> Set<String> {
        let present = Set(findings.flatMap { fingerprints(of: $0) })
        let shown = findings.filter { $0.light == light }.flatMap { fingerprints(of: $0) }
        return seen.intersection(present).union(shown)
    }

    static func load() -> Set<String> {
        decode(try? Data(contentsOf: url))
    }

    /// Split from `load` so the failure path can be exercised without a support directory. An
    /// unreadable, absent or truncated store reads as "nothing seen yet", which shows everything
    /// currently standing as new exactly once. The opposite default — treating a damaged file as
    /// "all seen" — would swallow a genuine finding on the one run where the file was broken. A
    /// store of another schema is the same case: its fingerprints may not be this build's.
    static func decode(_ data: Data?) -> Set<String> {
        guard
            let data = data,
            let stored = try? JSONDecoder().decode(Stored.self, from: data),
            stored.schema == schema
        else {
            return []
        }
        return Set(stored.seen)
    }

    /// Sorted on the way out so hand-inspecting the file, or diffing two of them, is useful.
    /// The atomic write lands in the directory the app watches, so it costs one extra `refresh`;
    /// that repaints from the same status.json and is cheaper than a non-atomic write that could
    /// leave a truncated store behind.
    static func save(_ seen: Set<String>) {
        let formatter = ISO8601DateFormatter()
        let stored = Stored(
            schema: schema, recordedUTC: formatter.string(from: Date()), seen: seen.sorted()
        )
        guard let data = try? JSONEncoder().encode(stored) else { return }
        try? FileManager.default.createDirectory(
            at: StatusStore.supportDirectory, withIntermediateDirectories: true
        )
        try? data.write(to: url, options: .atomic)
    }

    struct Stored: Codable {
        let schema: Int
        let recordedUTC: String
        let seen: [String]

        enum CodingKeys: String, CodingKey {
            case schema
            case recordedUTC = "recorded_utc"
            case seen
        }
    }
}
