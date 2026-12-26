import AppKit

/// Which sources this bundle was built from, read from the keys build.sh stamps into Info.plist.
///
/// The commit id in the short version is the same for every uncommitted rebuild, so it cannot say
/// whether a fix is in the running copy. The source fingerprint can: it is a digest of the files
/// the bundle is made from, and `tools/build_is_current.py` recomputes it from a checkout. Built
/// from an injected dictionary so the wording is testable without a bundle or `NSApp`.
struct BuildIdentity: Equatable {
    static let fingerprintKey = "DowntimerSourceFingerprint"
    static let buildTimeKey = "DowntimerBuildTimeUTC"
    /// What the operator runs to compare this bundle with a checkout, at GitHub Desktop's default
    /// clone location. Run by its own `env python3` shebang: the digest is of file bytes, so it
    /// does not depend on which interpreter computes it.
    static let checkCommand = "~/Documents/GitHub/downtimer/tools/build_is_current.py"

    let version: String
    let buildVersion: String
    /// Nil for a bundle built before builds were fingerprinted: unknown, never a value.
    let fingerprint: String?
    let builtUTC: String?

    init(info: [String: Any]) {
        version = info["CFBundleShortVersionString"] as? String ?? "unknown"
        buildVersion = info["CFBundleVersion"] as? String ?? "unknown"
        fingerprint = (info[Self.fingerprintKey] as? String).flatMap { $0.isEmpty ? nil : $0 }
        builtUTC = (info[Self.buildTimeKey] as? String).flatMap { $0.isEmpty ? nil : $0 }
    }

    @MainActor static var main: BuildIdentity {
        BuildIdentity(info: Bundle.main.infoDictionary ?? [:])
    }

    /// How long ago the build ran, in the menu's own wording; nil when the stamp is absent or does
    /// not parse, because an age computed from nothing would be invented.
    func age(now: Date) -> String? {
        guard let builtUTC, let built = ISO8601DateFormatter().date(from: builtUTC) else {
            return nil
        }
        return AppDelegate.relativeAge(seconds: Int(now.timeIntervalSince(built)))
    }

    /// When the build ran: `CFBundleVersion`, which `build.sh` and `tools/release.sh` stamp as
    /// `YYYYMMDD.HHMM` in UTC, else `DowntimerBuildTimeUTC`; nil when neither parses, because a
    /// date read from nothing would be invented.
    var builtDate: Date? {
        Self.date(fromBuildVersion: buildVersion)
            ?? builtUTC.flatMap { ISO8601DateFormatter().date(from: $0) }
    }

    /// A `YYYYMMDD.HHMM` build number read as UTC. The minutes field may have lost its leading
    /// zeros (`20261226.149`), as a plist editor that reads it as a number leaves it. A date that
    /// does not exist, such as February 30, is nil rather than rolled into March.
    nonisolated static func date(fromBuildVersion version: String) -> Date? {
        let parts = version.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 2, parts[0].count == 8, (1...4).contains(parts[1].count),
            parts.allSatisfy({ $0.allSatisfy { $0.isASCII && $0.isNumber } }),
            let day = Int(parts[0]), let time = Int(parts[1])
        else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        let wanted = DateComponents(
            year: day / 10000, month: day / 100 % 100, day: day % 100,
            hour: time / 100, minute: time % 100
        )
        guard let date = calendar.date(from: wanted) else { return nil }
        let read = calendar.dateComponents([.year, .month, .day, .hour, .minute], from: date)
        guard read.year == wanted.year, read.month == wanted.month, read.day == wanted.day,
            read.hour == wanted.hour, read.minute == wanted.minute
        else { return nil }
        return date
    }

    /// The template the build date is drawn from: month, day and hour in the locale's own order
    /// and clock, with no year and no minutes. A nightly is told apart by its day and hour.
    static let buildDateTemplate = "MMMdj"

    /// `date` in `timeZone` and `locale` through `buildDateTemplate`: in Tokyo, "Dec 26, 10 AM" in
    /// English (or "Dec 26 at 10 AM", by ICU version) and "12月26日 10時" in Japanese.
    nonisolated static func buildDateText(
        _ date: Date, locale: Locale = .current, timeZone: TimeZone = .current
    ) -> String {
        let formatter = DateFormatter()
        // The locale first: the template is resolved against the formatter's locale when set.
        formatter.locale = locale
        formatter.timeZone = timeZone
        formatter.setLocalizedDateFormatFromTemplate(buildDateTemplate)
        return formatter.string(from: date)
    }

    /// The build as the menu names it beside the check's age: its local build date, or the raw
    /// build number when no date parses.
    func buildDateText(locale: Locale = .current, timeZone: TimeZone = .current) -> String {
        builtDate.map { Self.buildDateText($0, locale: locale, timeZone: timeZone) } ?? buildVersion
    }

    /// The menubar menu's header: "Checked 3m ago · build Dec 26, 10 AM". `checked` is the
    /// header's own wording, or nil when there is no status yet, and then the build stands alone:
    /// "Build Dec 26, 10 AM". The source fingerprint is the About window's.
    func menuLine(
        checked: String?, locale: Locale = .current, timeZone: TimeZone = .current
    ) -> String {
        let build = buildDateText(locale: locale, timeZone: timeZone)
        guard let checked else { return localized("Build \(build)") }
        return checked + " · " + localized("build \(build)")
    }

    /// The About window's rows under the version, label then value.
    func aboutRows(now: Date) -> [(label: String, value: String, monospaced: Bool)] {
        guard let fingerprint else {
            let before = localized("before source fingerprints (\(buildVersion))")
            let unknown = localized("unknown; rebuild with build.sh to stamp them")
            return [(localized("Built"), before, false), (localized("Sources"), unknown, false)]
        }
        let built = builtUTC.map { stamp in age(now: now).map { "\(stamp) (\($0))" } ?? stamp }
        return [
            (localized("Built"), built ?? localized("at an unknown time"), false),
            (localized("Source fingerprint"), fingerprint, true),
        ]
    }
}
