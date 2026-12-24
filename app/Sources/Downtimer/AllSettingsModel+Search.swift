import AppKit

/// The search half of Settings → All Settings: which entries a query shows and in what order,
/// what the tab says when none match, and the two keys the field answers. The matching itself is
/// `SettingsSearch`, a pure type; this only feeds it what each entry shows.
extension AllSettingsModel {
    /// Whether a query is in force: one with at least one word.
    var isSearching: Bool { !SettingsSearch.words(of: query).isEmpty }

    /// The line under an entry as the tab draws it when nothing is wrong: the reason it has no
    /// field, or what the field checks (for an entry another tab writes, which tab).
    func helpLine(_ entry: SettingEntry) -> String {
        if case .listed(let reason) = entry.presentation { return reason }
        return checkLine(entry)
    }

    /// What `entry` is searched by. A pointer entry - one another tab writes - is searched as well,
    /// so a search finds a key Settings → Dependencies or Managed Packages writes, and its help
    /// line names that tab.
    func searchDocument(_ entry: SettingEntry) -> SettingsSearch.Document {
        SettingsSearch.Document(
            key: entry.key, title: entry.title, headings: [entry.light.heading, entry.group],
            help: helpLine(entry)
        )
    }

    /// The entries the query shows, best first; every entry in catalog order with no query.
    var matchingEntries: [SettingEntry] {
        let entries = SettingsCatalog.entries
        guard isSearching else { return entries }
        return SettingsSearch.ranked(query, entries.map(searchDocument)).map { entries[$0] }
    }

    /// "3 settings match", for the line under the field and for VoiceOver; nil with no query.
    var matchCountText: String? {
        guard isSearching else { return nil }
        let count = matchingEntries.count
        if count == 0 {
            let closest = SettingsSearch.closestKey(query, keys: SettingsCatalog.entries.map(\.key))
            return closest.map { localized("No settings match. Closest key: \($0)") }
                ?? localized("No settings match")
        }
        return count == 1 ? localized("1 setting matches") : localized("\(count) settings match")
    }

    /// Cmd-F: the field takes focus. Nothing else changes, so a query already typed stays.
    func focusSearch() {
        searchFocused = true
    }

    /// Esc in the field: the query is emptied, every setting is drawn again, and focus stays in
    /// the field so the next word can be typed at once.
    func clearSearch() {
        query = ""
    }

    /// Says the match count to VoiceOver when the query changes, since the rows changing under the
    /// field make no sound of their own.
    func announceMatches() {
        guard let text = matchCountText else { return }
        environment.announce(text)
    }
}
