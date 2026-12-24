import Foundation

/// Display text from the String Catalog, `Resources/Localizable.xcstrings`.
///
/// The parameter is a `LocalizationValue`, so the compiler's `-emit-localized-strings` extracts
/// each literal passed here as a key, with `%lld` for an `Int` and `%@` for a `String`, exactly as
/// it does for `String(localized:)`.
///
/// Only text a person reads goes through here. Category keys, `reason` keys, walkthrough keys,
/// accessibility identifiers, preference keys, commands, paths and log lines do not: they are
/// matched by machines or read beside the daemon's English.
func localized(_ key: String.LocalizationValue) -> String {
    String(localized: key, bundle: LocalizedStrings.bundle)
}

/// Where the compiled catalog is: SwiftPM's resource bundle, `Downtimer_Downtimer.bundle`.
///
/// Our own lookup rather than SwiftPM's generated `Bundle.module`, whose accessor calls
/// `fatalError` when it finds nothing, so a bundle assembled without the catalog would stop the
/// menubar at its first string. Here a missing bundle falls back to `Bundle.main`, where every
/// key reads as its English source; build.sh refuses to assemble an app without the catalog
/// (exit 7), so that fallback is for a hand-built bundle, not a shipped one.
enum LocalizedStrings {
    static let bundleName = "Downtimer_Downtimer.bundle"

    static let bundle: Bundle = {
        locate(in: candidates()).flatMap(Bundle.init(url:)) ?? .main
    }()

    /// In order: Contents/Resources of the running app, where build.sh copies it for both
    /// `Downtimer.app` and `Downtimer Checks.app`; the resources of the bundle this code is linked
    /// into, where `swift test` puts it in the test bundle; beside the executable, where
    /// `swift run` and `swift build` leave it.
    static func candidates() -> [URL] {
        [
            Bundle.main.resourceURL,
            Bundle(for: Marker.self).resourceURL,
            Bundle.main.executableURL?.deletingLastPathComponent(),
        ].compactMap { $0 }
    }

    /// The first directory in `directories` holding the resource bundle.
    static func locate(
        in directories: [URL],
        exists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
    ) -> URL? {
        directories.map { $0.appendingPathComponent(bundleName) }.first { exists($0.path) }
    }

    private final class Marker {}
}

/// The daemon's titles and failure reasons, rendered from the catalog by the key the daemon
/// writes beside its English.
///
/// `tools/text_catalog.py --write` copies the daemon's keys and English into the catalog, a
/// counted one with `one` and `other` plural variations and `%lld` for the count, so plural rules
/// for any language live here rather than in the daemon. The key arrives at run time, so it is
/// looked up with `Bundle.localizedString(forKey:value:table:)`, which returns the plural-aware
/// format `String.localizedStringWithFormat` selects from, as `LocalizationTests` reads the
/// app's own plurals. A key the catalog does not have, from a daemon newer than the app, shows
/// the daemon's English, so the window and the log say the same thing.
enum DaemonText {
    /// The catalog key of a failure reason is its `reason` after this, as the daemon's
    /// `text_keys.REASON_PREFIX` writes it.
    static let reasonPrefix = "reason."
    /// What `localizedString` hands back for a key it does not have. Not a string any key maps to.
    private static let missing = "\u{1F}missing\u{1F}"

    /// `english` unless the catalog in `bundle` has `key`: then its entry for `count`. A message
    /// naming values besides the count (`hasArgs`) is English until the catalog takes arguments.
    static func render(
        key: String?, count: Int, hasArgs: Bool, english: String,
        bundle: Bundle = LocalizedStrings.bundle
    ) -> String {
        guard let key = key, !key.isEmpty, !hasArgs else { return english }
        let format = bundle.localizedString(forKey: key, value: missing, table: nil)
        guard format != missing else { return english }
        return String.localizedStringWithFormat(format, count)
    }
}
