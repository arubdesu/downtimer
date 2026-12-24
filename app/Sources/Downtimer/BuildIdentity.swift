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

    /// The menubar menu's one line: "Built 3h ago · 8a9c1e57906e".
    func menuLine(now: Date) -> String {
        guard let fingerprint else { return "Built before source fingerprints (\(buildVersion))" }
        let when = age(now: now) ?? builtUTC ?? "at an unknown time"
        return "Built \(when) · \(fingerprint)"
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
