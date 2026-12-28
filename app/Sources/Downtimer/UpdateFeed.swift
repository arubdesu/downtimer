import Foundation

/// One release in the update feed, read from a Sparkle-format appcast item.
///
/// The experimental updater reads the format Sparkle's `generate_appcast` and
/// `tools/release_feed.py` both write, so either tool can produce the feed and the feed stays
/// readable by anything that reads Sparkle's. `build` is `sparkle:version`, which is
/// `CFBundleVersion`: the UTC build stamp, and the only field that orders two releases.
struct UpdateFeedItem: Equatable {
    let title: String
    let build: String
    let shortVersion: String
    let minimumSystemVersion: String?
    let url: URL
    let length: Int
    let edSignature: String
    /// The build's changelog section, from the item's `<description>`, as plain text; nil when the
    /// feed has none. Shown as text and never rendered as HTML or Markdown, so nothing in it can
    /// link or run anything. Older builds ignore the element.
    var notes: String? = nil
}

enum UpdateFeed {
    static let sparkleNamespace = "http://www.andymatuschak.org/xml-namespaces/sparkle"
    /// A feed is a few kilobytes; anything past this is not one, and is not parsed.
    static let maximumFeedBytes = 1_048_576
    /// The most characters of an item's notes kept: a changelog section is a few kilobytes, and a
    /// longer one is cut with an ellipsis rather than fill the window.
    static let maximumNotesCharacters = 20_000

    enum ParseError: Error, Equatable {
        case tooLarge(Int)
        case notAFeed(String)
    }

    /// Every item the feed lists, and why each one that could not be read was dropped: an item
    /// missing a field is reported, never silently skipped, so a feed that offers nothing says why.
    static func parse(_ data: Data) throws -> (items: [UpdateFeedItem], dropped: [String]) {
        guard data.count <= maximumFeedBytes else { throw ParseError.tooLarge(data.count) }
        let reader = FeedReader()
        let parser = XMLParser(data: data)
        parser.shouldProcessNamespaces = true
        // No DTD, no external entities: the feed is untrusted until its archive's signature checks.
        parser.shouldResolveExternalEntities = false
        parser.delegate = reader
        guard parser.parse(), reader.sawChannel else {
            let reason = parser.parserError.map { "\($0.localizedDescription)" } ?? "no <channel>"
            throw ParseError.notAFeed(reason)
        }
        var items: [UpdateFeedItem] = []
        var dropped: [String] = []
        for (index, fields) in reader.items.enumerated() {
            switch item(from: fields) {
            case .success(let item): items.append(item)
            case .failure(let reason): dropped.append("item \(index + 1): \(reason.text)")
            }
        }
        return (items, dropped)
    }

    struct Missing: Error { let text: String }

    private static func item(from fields: [String: String]) -> Result<UpdateFeedItem, Missing> {
        // Sparkle allows the version on the enclosure as an attribute or on the item as an element.
        guard let build = fields["version"] ?? fields["enclosure.version"], !build.isEmpty else {
            return .failure(Missing(text: "no sparkle:version"))
        }
        guard let urlText = fields["enclosure.url"], let url = URL(string: urlText) else {
            return .failure(Missing(text: "build \(build): no enclosure url"))
        }
        guard let lengthText = fields["enclosure.length"], let length = Int(lengthText), length > 0
        else {
            return .failure(Missing(text: "build \(build): no enclosure length"))
        }
        guard let signature = fields["enclosure.edSignature"], !signature.isEmpty else {
            return .failure(Missing(text: "build \(build): no sparkle:edSignature"))
        }
        let shortVersion = fields["shortVersionString"] ?? fields["enclosure.shortVersionString"]
        return .success(UpdateFeedItem(
            title: fields["title"] ?? "",
            build: build,
            shortVersion: shortVersion ?? build,
            minimumSystemVersion: fields["minimumSystemVersion"],
            url: url,
            length: length,
            edSignature: signature,
            notes: notes(fields["description"])
        ))
    }

    /// The description as plain text: trimmed, nil when empty, cut at `maximumNotesCharacters`.
    static func notes(_ text: String?) -> String? {
        guard let text = text?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty
        else { return nil }
        guard text.count > maximumNotesCharacters else { return text }
        return String(text.prefix(maximumNotesCharacters - 1)) + "…"
    }

    enum Selection: Equatable {
        case newer(UpdateFeedItem)
        /// Nothing newer than the running build that this Mac can run and that has not failed here.
        case current(String)
    }

    /// The newest item newer than `runningBuild` that this macOS can run and that is not in
    /// `refused`, the builds that failed their health check on this Mac.
    static func select(
        _ items: [UpdateFeedItem], runningBuild: String, system: OperatingSystemVersion,
        refused: Set<String> = []
    ) -> Selection {
        var notes: [String] = []
        let newer = items.filter { item in
            guard let order = BuildNumber.compare(item.build, runningBuild) else {
                notes.append("build \(item.build) does not compare with \(runningBuild)")
                return false
            }
            guard order == .orderedDescending else { return false }
            if refused.contains(item.build) {
                notes.append("build \(item.build) failed its health check here")
                return false
            }
            if let minimum = item.minimumSystemVersion, !BuildNumber.allows(minimum, system) {
                notes.append("build \(item.build) needs macOS \(minimum)")
                return false
            }
            return true
        }
        // Sorted rather than trusting feed order: the newest is decided by the build number.
        let newest = newer.max { BuildNumber.compare($0.build, $1.build) == .orderedAscending }
        if let newest { return .newer(newest) }
        return .current(notes.isEmpty ? "no newer build" : notes.joined(separator: "; "))
    }
}

/// Period-separated integers, compared component by component, as `CFBundleVersion` orders.
enum BuildNumber {
    static func components(_ text: String) -> [Int]? {
        let parts = text.split(separator: ".", omittingEmptySubsequences: false).map { Int($0) }
        guard !parts.isEmpty, parts.allSatisfy({ $0 != nil }) else { return nil }
        return parts.compactMap { $0 }
    }

    /// Nil when either side is not a build number: unknown is not older.
    static func compare(_ left: String, _ right: String) -> ComparisonResult? {
        guard var first = components(left), var second = components(right) else { return nil }
        let width = max(first.count, second.count)
        first += Array(repeating: 0, count: width - first.count)
        second += Array(repeating: 0, count: width - second.count)
        for (lhs, rhs) in zip(first, second) where lhs != rhs {
            return lhs < rhs ? .orderedAscending : .orderedDescending
        }
        return .orderedSame
    }

    /// Whether `system` is at least `minimum`; an unreadable minimum allows nothing.
    static func allows(_ minimum: String, _ system: OperatingSystemVersion) -> Bool {
        let running = "\(system.majorVersion).\(system.minorVersion).\(system.patchVersion)"
        guard let order = compare(running, minimum) else { return false }
        return order != .orderedAscending
    }
}

/// Collects each `<item>`'s fields as flat keys: `title`, `version`, `enclosure.url` and so on.
/// A class because `XMLParserDelegate` is an Objective-C protocol.
///
/// Only an `enclosure` that is a direct child of its `item` is read. Sparkle's `generate_appcast`
/// writes delta archives as further enclosures inside `<sparkle:deltas>`, after the full one, and
/// reading every enclosure into the same fields let the last delta replace the full archive.
private final class FeedReader: NSObject, XMLParserDelegate {
    var items: [[String: String]] = []
    var sawChannel = false
    private var current: [String: String]?
    private var text = ""
    /// The open elements, innermost last, so an enclosure's parent is known.
    private var open: [String] = []

    func parser(
        _ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?,
        qualifiedName qName: String?, attributes attributeDict: [String: String] = [:]
    ) {
        text = ""
        let parent = open.last
        open.append(elementName)
        if elementName == "channel" { sawChannel = true }
        if elementName == "item" { current = [:] }
        guard current != nil, elementName == "enclosure", parent == "item" else { return }
        // With namespace processing on, attributes keep their prefix, whatever the feed called it.
        for (name, value) in attributeDict {
            let local = name.split(separator: ":").last.map(String.init) ?? name
            current?["enclosure.\(local)"] = value
        }
    }

    func parser(_ parser: XMLParser, foundCharacters string: String) {
        text += string
    }

    /// `tools/release_feed.py` writes the notes as CDATA, which arrives here and not as characters.
    func parser(_ parser: XMLParser, foundCDATA CDATABlock: Data) {
        text += String(decoding: CDATABlock, as: UTF8.self)
    }

    func parser(
        _ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?,
        qualifiedName qName: String?
    ) {
        if !open.isEmpty { open.removeLast() }
        if elementName == "item", let finished = current {
            items.append(finished)
            current = nil
            return
        }
        guard current != nil else { return }
        let value = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let sparkle = namespaceURI == UpdateFeed.sparkleNamespace
        switch elementName {
        case "title" where !sparkle, "pubDate" where !sparkle:
            current?[elementName] = value
        case "description" where !sparkle:
            // The item's own only, a direct child as RSS puts it.
            if open.last == "item" { current?[elementName] = value }
        case "version", "shortVersionString", "minimumSystemVersion":
            if sparkle { current?[elementName] = value }
        default:
            break
        }
    }
}
