import Foundation

/// The search field of Settings → All Settings, as a pure function of the query and the text an
/// entry shows, so what matches and in which order is asserted without a window.
///
/// Every typed word must match some word of the entry, case-insensitively, by one of three rules,
/// best first:
///
/// 1. **A prefix**, the whole word included: `cool` finds `Cooldown`.
/// 2. **An in-order letter run** inside a preference key, its first letter the key's or a CamelCase
///    word's first letter: `apcd` finds `AutopkgCooldown` (a-utopkg, p, c-ooldown, d). Only keys,
///    because a run through prose matches almost anything (`apcd` runs through "approached").
/// 3. **A misspelling**: an optimal string alignment distance (Damerau–Levenshtein where a swap of
///    two neighboring letters is one edit) within 1 for a typed word of 5 letters or fewer and
///    within 2 for a longer one, compared with each word whole. Only for typed words of 3 letters
///    or more: within 1 of a 2-letter word is nearly every short word.
///
/// An entry's score adds each typed word's best match, weighted by where the word was found: the
/// key first, then the field's label, then the light and group names, then the help line. Ties
/// keep catalog order, so equal matches read as the tab does.
enum SettingsSearch {
    /// Where a word of the entry came from, which weights its match.
    enum Field: Int, CaseIterable {
        case key = 4
        case title = 3
        case heading = 2
        case help = 1
    }

    /// The text one entry is searched by: its key, the label of its field (or the tab that writes
    /// it, for an entry written elsewhere), its light and group, and the line under it.
    struct Document: Equatable {
        var key: String
        var title: String
        var headings: [String]
        var help: String
    }

    /// The query's words, lowercased; empty for a query of nothing but spaces and punctuation.
    static func words(of query: String) -> [String] {
        tokens(query.lowercased())
    }

    /// The entry's score for `query`, or nil when some typed word matches nothing. An empty
    /// query matches every entry with score 0.
    static func score(_ query: String, _ document: Document) -> Int? {
        let typed = words(of: query)
        guard !typed.isEmpty else { return 0 }
        let fields = indexed(document)
        var total = 0
        for word in typed {
            var best = 0
            for (field, words) in fields {
                for candidate in words {
                    let quality = match(word, candidate, runAllowed: field == .key)
                    if quality > 0 { best = max(best, quality * 10 + field.rawValue) }
                }
            }
            guard best > 0 else { return nil }
            total += best
        }
        return total
    }

    /// The indexes of `documents` that match, best first, ties in their given order.
    static func ranked(_ query: String, _ documents: [Document]) -> [Int] {
        documents.enumerated()
            .compactMap { index, document in score(query, document).map { (index, $0) } }
            .sorted { $0.1 != $1.1 ? $0.1 > $1.1 : $0.0 < $1.0 }
            .map(\.0)
    }

    /// The key closest to what was typed, for "No settings match": the smallest distance from any
    /// typed word to the whole key or one of its CamelCase words, ties by catalog order. Nil for
    /// an empty query or no keys.
    static func closestKey(_ query: String, keys: [String]) -> String? {
        let typed = words(of: query)
        guard !typed.isEmpty else { return nil }
        var best: (key: String, distance: Int)?
        for key in keys {
            let candidates = [key.lowercased()] + camelWords(key)
            let distance = typed.flatMap { word in candidates.map { osaDistance(word, $0) } }
                .min() ?? Int.max
            if best == nil || distance < best!.distance { best = (key, distance) }
        }
        return best?.key
    }

    // MARK: - Matching

    /// 3 for a prefix, 2 for a letter run, 1 for a misspelling, 0 for none.
    static func match(_ typed: String, _ candidate: String, runAllowed: Bool) -> Int {
        if candidate.hasPrefix(typed) { return 3 }
        if runAllowed, typed.count >= 2, isLetterRun(typed, in: candidate) { return 2 }
        if typed.count >= 3, osaDistance(typed, candidate) <= tolerance(for: typed) { return 1 }
        return 0
    }

    /// How many edits a typed word may be from a word it finds.
    static func tolerance(for typed: String) -> Int { typed.count <= 5 ? 1 : 2 }

    /// `typed`'s letters appear in `candidate` in order, starting at its first letter.
    static func isLetterRun(_ typed: String, in candidate: String) -> Bool {
        guard let first = typed.first, candidate.first == first else { return false }
        var remaining = typed.dropFirst()[...]
        for letter in candidate.dropFirst() where letter == remaining.first {
            remaining = remaining.dropFirst()
            if remaining.isEmpty { return true }
        }
        return remaining.isEmpty
    }

    /// The optimal string alignment distance: insertions, deletions, substitutions, and a swap of
    /// two neighboring letters, each one edit, no substring edited twice.
    static func osaDistance(_ left: String, _ right: String) -> Int {
        let first = Array(left), second = Array(right)
        if first.isEmpty { return second.count }
        if second.isEmpty { return first.count }
        var table = [[Int]](
            repeating: [Int](repeating: 0, count: second.count + 1), count: first.count + 1
        )
        for row in 0...first.count { table[row][0] = row }
        for column in 0...second.count { table[0][column] = column }
        for row in 1...first.count {
            for column in 1...second.count {
                let cost = first[row - 1] == second[column - 1] ? 0 : 1
                var value = min(
                    table[row - 1][column] + 1, table[row][column - 1] + 1,
                    table[row - 1][column - 1] + cost
                )
                if row > 1, column > 1, first[row - 1] == second[column - 2],
                    first[row - 2] == second[column - 1] {
                    value = min(value, table[row - 2][column - 2] + 1)
                }
                table[row][column] = value
            }
        }
        return table[first.count][second.count]
    }

    // MARK: - Words

    /// Each field's words. A key is searched whole and by its CamelCase words, so `autopkgcool`
    /// and `cooldown` both find `AutopkgCooldown`; prose is split into words.
    static func indexed(_ document: Document) -> [(Field, [String])] {
        [
            (.key, [document.key.lowercased()] + camelWords(document.key)),
            (.title, tokens(document.title.lowercased())),
            (.heading, document.headings.flatMap { tokens($0.lowercased()) }),
            (.help, tokens(document.help.lowercased())),
        ]
    }

    /// `AutopkgCooldown` → `autopkg`, `cooldown`; `SofaFeedURL` → `sofa`, `feed`, `url`; a run of
    /// capitals is one word until the capital that starts the next.
    static func camelWords(_ key: String) -> [String] {
        let letters = Array(key)
        var words: [String] = []
        var current = ""
        for (index, letter) in letters.enumerated() {
            let next = index + 1 < letters.count ? letters[index + 1] : nil
            let previous = index > 0 ? letters[index - 1] : nil
            let startsWord = letter.isUppercase && !current.isEmpty
                && (previous?.isLowercase == true || previous?.isNumber == true
                    || next?.isLowercase == true)
            if startsWord || !(letter.isLetter || letter.isNumber) {
                if !current.isEmpty { words.append(current.lowercased()) }
                current = ""
            }
            if letter.isLetter || letter.isNumber { current.append(letter) }
        }
        if !current.isEmpty { words.append(current.lowercased()) }
        return words
    }

    /// Lowercased text split on everything that is not a letter or a digit.
    static func tokens(_ text: String) -> [String] {
        text.split { !($0.isLetter || $0.isNumber) }.map(String.init)
    }
}
