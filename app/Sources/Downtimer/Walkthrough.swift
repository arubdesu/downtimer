import AppKit

/// The step-by-step walkthrough behind a Resolutions row's (i) button.
///
/// The text is not written here. It is the row's task in `docs/common-downtime-tasks.md`, which
/// owns the repeatable work, copied into the bundle by `build.sh`, so the window and the document
/// cannot say two different things. A row names its task by a stable `**Walkthrough key:**`,
/// because the tasks are renumbered and the keys are not; the daemon's `test_walkthroughs.py`
/// fails if a row names a key the document lacks.
///
/// Everything here is a pure function of strings, so the tests reach it without a window.
enum Walkthrough {
    static let resourceName = "common-downtime-tasks"
    static let resourceExtension = "md"

    /// Why the (i) cannot open anything for a row: shown as its tooltip while it is disabled.
    static func unavailableReason(key: String, documentLoaded: Bool) -> String {
        if !documentLoaded {
            return "The walkthroughs are not in this build; rebuild the app to include them."
        }
        if key.isEmpty {
            return "This report predates walkthroughs. Run any check from the menu and this row "
                + "gets one."
        }
        return "No walkthrough named \(key) in this build's tasks document."
    }

    /// The section containing `- **Walkthrough key:** \`key\``: from the heading above that line to
    /// the next heading at the same level or higher. Nil when no line names the key.
    static func section(key: String, in markdown: String) -> String? {
        guard !key.isEmpty else { return nil }
        let lines = markdown.components(separatedBy: "\n")
        let marker = "**Walkthrough key:** `\(key)`"
        guard let keyLine = lines.firstIndex(where: {
            $0.trimmingCharacters(in: .whitespaces) == "- " + marker
        }) else { return nil }
        guard let start = lines[...keyLine].lastIndex(where: { headingLevel($0) > 0 }) else {
            return nil
        }
        let level = headingLevel(lines[start])
        let rest = lines[(start + 1)...]
        let end = rest.firstIndex(where: {
            let other = headingLevel($0)
            return other > 0 && other <= level
        }) ?? lines.endIndex
        return lines[start..<end].joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// `#` count for a markdown heading line, 0 for anything else.
    static func headingLevel(_ line: String) -> Int {
        let hashes = line.prefix { $0 == "#" }.count
        guard hashes > 0, line.dropFirst(hashes).first == " " else { return 0 }
        return hashes
    }

    /// The walkthrough with the selected row's own values in its placeholders, quoted for zsh:
    /// `<path>` the item's path, `<name>` its last component, `<command>` its command. A value
    /// the row does not have leaves its placeholder for the reader.
    static func filled(_ text: String, path: String, command: String) -> String {
        var result = text
        if !path.isEmpty {
            result = result.replacingOccurrences(of: "<path>", with: shellQuoted(path))
            result = result.replacingOccurrences(
                of: "<name>", with: shellQuoted((path as NSString).lastPathComponent)
            )
        }
        if !command.isEmpty {
            result = result.replacingOccurrences(of: "<command>", with: command)
        }
        return result
    }

    /// One shell word. Left bare when it is only characters no shell treats specially, so the
    /// common path reads as written; single-quoted otherwise, which also keeps a `$(…)` inert.
    /// A quoted path followed by a suffix (`'/a b'.full`) is still one word to the shell.
    ///
    /// `~` and `=` are safe inside a word and not at its start: zsh expands a leading `~` as a
    /// home directory and a leading `=` as a command's path, and aborts the line on an unknown
    /// name, so a value starting with either is quoted.
    static func shellQuoted(_ value: String) -> String {
        let safe = CharacterSet(
            charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./~:@%+=,-"
        )
        if !value.isEmpty, !value.hasPrefix("~"), !value.hasPrefix("="),
           value.unicodeScalars.allSatisfy({ safe.contains($0) }) {
            return value
        }
        return "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// Markdown as the popover shows it: fence lines dropped and the indentation lists give code
    /// removed, inline emphasis and code kept. Not a markdown renderer, deliberately - the text
    /// has to stay copyable exactly as a shell will read it.
    static func readable(_ markdown: String) -> String {
        markdown.components(separatedBy: "\n")
            .filter { !$0.trimmingCharacters(in: .whitespaces).hasPrefix("```") }
            .joined(separator: "\n")
    }

    /// The bundled copy of the tasks document, read once. Nil in a build that does not include it.
    static func bundledDocument(bundle: Bundle = .main) -> String? {
        guard let url = bundle.url(forResource: resourceName, withExtension: resourceExtension)
        else { return nil }
        return try? String(contentsOf: url, encoding: .utf8)
    }

    /// The popover's text: monospaced, because nearly every line worth reading is a command.
    static func attributed(_ text: String) -> NSAttributedString {
        let options = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .inlineOnlyPreservingWhitespace
        )
        let base = (try? AttributedString(markdown: text, options: options))
            ?? AttributedString(text)
        let result = NSMutableAttributedString(base)
        let whole = NSRange(location: 0, length: result.length)
        result.addAttribute(.font, value: Typography.mono, range: whole)
        result.addAttribute(.foregroundColor, value: NSColor.labelColor, range: whole)
        return result
    }
}
