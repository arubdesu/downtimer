import Foundation
import Security

/// One bundle's provenance, as the daemon consumes it.
///
/// Field names are snake_case to match what `app_provenance.py` already expected from osquery's
/// `signature` table, so the Python side's parsing did not have to change shape when the source
/// did.
struct BundleProvenance: Encodable {
    let path: String
    /// Leaf certificate common name — "macOS Software Signing", "Developer ID Application: …".
    /// Empty for ad-hoc or unsigned code, which is a meaningful answer rather than an error.
    let authority: String
    let teamIdentifier: String
    /// What the publisher named the code — `com.scriptingosx.desktoppr`, or a bare `rg`. Empty
    /// when unsigned. The daemon tests a pkg receipt's package id against it.
    let signingIdentifier: String
    /// SF_RESTRICTED: System Integrity Protection. The difference between an app macOS installed
    /// and one a person did, and the only thing separating Safari from a downloaded Xcode.
    let restricted: Bool
    /// Signed with no identity at all — `codesign -s -`. Distinct from unsigned, and the
    /// distinction is load-bearing: an adhoc build is code somebody compiled locally, where an
    /// unsigned one may be anything. The daemon refuses to execute either for a version, and
    /// says which in the report.
    let adhoc: Bool
    /// Apple's own system binaries have a platform identifier and no Team ID, so without this
    /// they read as unsigned — indistinguishable from a blob somebody dropped in /usr/local.
    /// `codesign -dv` prints it as `Platform identifier=`.
    let platformBinary: Bool
    /// Contents/_MASReceipt/receipt — direct evidence of a store *install*.
    let masReceipt: Bool
    /// Which updater the bundle includes: "sparkle", "squirrel" or "". Read here because this is
    /// the one pass over every bundle; the daemon decides what to do with it.
    let updater: String
    /// `SUFeedURL` from Info.plist, "" when the app sets its feed in code instead.
    let sparkleFeedURL: String
    /// The main executable's architectures, `arm64` and `x86_64` among them, from
    /// `Bundle.executableArchitectures`, which reads the Mach-O header without loading or running
    /// it. nil when the bundle names no executable or it does not read: unknown, which is not
    /// "no arm64 slice", so the key is then left out rather than sent as an empty list.
    let architectures: [String]?
    /// `LSRequiresNativeExecution`: Launch Services never runs this app under Rosetta, whatever
    /// its *Open using Rosetta* preference says, and Get Info hides the checkbox.
    let requiresNative: Bool
    /// Populated only when the read failed, so a bad bundle is reported rather than skipped.
    let error: String?

    enum CodingKeys: String, CodingKey {
        case path
        case authority
        case teamIdentifier = "team_identifier"
        case signingIdentifier = "signing_identifier"
        case restricted
        case adhoc
        case platformBinary = "platform_binary"
        case masReceipt = "mas_receipt"
        case updater
        case sparkleFeedURL = "sparkle_feed_url"
        case architectures
        case requiresNative = "requires_native"
        case error
    }
}

/// Reads signing provenance through the Security framework rather than through osquery.
///
/// This replaced two osquery queries — `signature` for the authority and team, `file` for the BSD
/// flags — with one in-process pass. Measured on 47 apps: **128 ms against roughly 500 ms** for
/// the osquery round trip, and it removes light 2's only reason to hold an osquery session for
/// provenance at all.
///
/// `kSecCSSigningInformation` deliberately does *not* verify the signature. The question here is
/// who signed a bundle, not whether every byte still matches, and a full verification of
/// /Applications would cost more than the rest of the light put together. Nothing downstream
/// treats this as a trust decision: Santa and the codesign pins in `dependencies.py` do that, and
/// they do it with real verification.
///
/// `santactl fileinfo` was measured as an alternative and rejected for this job: it hashes every
/// binary to reach a rule decision, which is 9.6 seconds for the same 47 apps. Its rule state and
/// quarantine provenance are genuinely additive, but they answer a different question and belong
/// on an on-demand path rather than in a scheduled sweep.
enum ProvenanceReader {
    static let masReceiptSubpath = "Contents/_MASReceipt/receipt"

    static func read(paths: [String]) -> [BundleProvenance] {
        paths.map { read(path: $0) }
    }

    static func read(path: String) -> BundleProvenance {
        let receipt = FileManager.default.fileExists(
            atPath: (path as NSString).appendingPathComponent(masReceiptSubpath)
        )
        let restricted = isRestricted(path: path)
        let (updater, feed) = updaterDeclaration(path: path)
        let architectures = executableArchitectures(path: path)
        let requiresNative = requiresNativeExecution(path: path)

        var staticCode: SecStaticCode?
        let created = SecStaticCodeCreateWithPath(
            URL(fileURLWithPath: path) as CFURL, [], &staticCode
        )
        guard created == errSecSuccess, let code = staticCode else {
            return BundleProvenance(
                path: path, authority: "", teamIdentifier: "", signingIdentifier: "",
                restricted: restricted,
                adhoc: false, platformBinary: false, masReceipt: receipt,
                updater: updater, sparkleFeedURL: feed,
                architectures: architectures, requiresNative: requiresNative,
                error: "SecStaticCodeCreateWithPath: \(created)"
            )
        }
        var information: CFDictionary?
        let copied = SecCodeCopySigningInformation(
            code, SecCSFlags(rawValue: kSecCSSigningInformation), &information
        )
        guard copied == errSecSuccess, let dictionary = information as NSDictionary? else {
            return BundleProvenance(
                path: path, authority: "", teamIdentifier: "", signingIdentifier: "",
                restricted: restricted,
                adhoc: false, platformBinary: false, masReceipt: receipt,
                updater: updater, sparkleFeedURL: feed,
                architectures: architectures, requiresNative: requiresNative,
                error: "SecCodeCopySigningInformation: \(copied)"
            )
        }
        let flags = dictionary[kSecCodeInfoFlags as String] as? UInt32 ?? 0
        return BundleProvenance(
            path: path,
            authority: leafAuthority(from: dictionary),
            teamIdentifier: dictionary[kSecCodeInfoTeamIdentifier as String] as? String ?? "",
            signingIdentifier: dictionary[kSecCodeInfoIdentifier as String] as? String ?? "",
            restricted: restricted,
            adhoc: SecCodeSignatureFlags(rawValue: flags).contains(.adhoc),
            platformBinary: dictionary[kSecCodeInfoPlatformIdentifier as String] != nil,
            masReceipt: receipt,
            updater: updater,
            sparkleFeedURL: feed,
            architectures: architectures,
            requiresNative: requiresNative,
            error: nil
        )
    }

    /// (updater, Sparkle feed URL) from the bundle's own files; nothing is executed or loaded.
    ///
    /// A framework in Contents/Frameworks is the evidence: Sparkle apps often set their feed in
    /// code, so `SUFeedURL` alone misses them, and Squirrel has no Info.plist key at all. Measured
    /// on 50 apps here: 8 Sparkle (2 declaring `SUFeedURL`), 5 Squirrel.
    static func updaterDeclaration(path: String) -> (String, String) {
        let frameworks = (path as NSString).appendingPathComponent("Contents/Frameworks")
        let info = NSDictionary(
            contentsOfFile: (path as NSString).appendingPathComponent("Contents/Info.plist")
        )
        let feed = (info?["SUFeedURL"] as? String) ?? ""
        let manager = FileManager.default
        if !feed.isEmpty || manager.fileExists(
            atPath: (frameworks as NSString).appendingPathComponent("Sparkle.framework")
        ) {
            return ("sparkle", feed)
        }
        if manager.fileExists(
            atPath: (frameworks as NSString).appendingPathComponent("Squirrel.framework")
        ) {
            return ("squirrel", "")
        }
        return ("", "")
    }

    /// Names for the CPU types `Bundle` reports. `arm64e` shares `arm64`'s CPU type and differs
    /// only in subtype, which this API does not expose, so it reports as `arm64`: native either way.
    static let architectureNames: [Int: String] = [
        NSBundleExecutableArchitectureARM64: "arm64",
        NSBundleExecutableArchitectureX86_64: "x86_64",
        NSBundleExecutableArchitectureI386: "i386",
        NSBundleExecutableArchitecturePPC: "ppc",
        NSBundleExecutableArchitecturePPC64: "ppc64",
    ]

    /// The main executable's architectures, sorted, or nil when there is no executable to read.
    /// An unnamed CPU type is kept as its number, so it is never silently dropped from the list.
    static func executableArchitectures(path: String) -> [String]? {
        guard let types = Bundle(path: path)?.executableArchitectures, !types.isEmpty else {
            return nil
        }
        return types.map { architectureNames[$0.intValue] ?? "cpu-\($0.intValue)" }.sorted()
    }

    static func requiresNativeExecution(path: String) -> Bool {
        let info = NSDictionary(
            contentsOfFile: (path as NSString).appendingPathComponent("Contents/Info.plist")
        )
        return (info?["LSRequiresNativeExecution"] as? Bool) ?? false
    }

    /// The leaf is index 0 of the chain. Ad-hoc signed code has no certificates at all, which
    /// reports as an empty authority — the same way the daemon already treats "unsigned".
    static func leafAuthority(from information: NSDictionary) -> String {
        guard let certificates = information[kSecCodeInfoCertificates as String] as? [SecCertificate],
              let leaf = certificates.first,
              let summary = SecCertificateCopySubjectSummary(leaf) as String?
        else {
            return ""
        }
        return summary
    }

    /// Foundation exposes no BSD flags, so this is `lstat` directly. `lstat` rather than `stat`:
    /// the flag belongs to the bundle directory, not to whatever a symlink points at.
    static func isRestricted(path: String) -> Bool {
        var attributes = stat()
        guard lstat(path, &attributes) == 0 else { return false }
        return attributes.st_flags & UInt32(SF_RESTRICTED) != 0
    }
}
