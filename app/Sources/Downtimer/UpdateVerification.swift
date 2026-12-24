import CryptoKit
import Foundation
import Security

/// The Ed25519 signature the feed names for an archive, checked with CryptoKit.
///
/// `Curve25519.Signing` is Ed25519, which is what Sparkle's `sign_update` and
/// `tools/release_feed.py` produce. The public key is `DowntimerUpdatePublicEDKey` in this bundle's
/// Info.plist, sealed by the code signature, and never a preference: a preference can be written by
/// any process running as the user, and the key is what decides which archives are believed.
enum ArchiveSignature {
    static let publicKeyInfoKey = "DowntimerUpdatePublicEDKey"

    static func verify(archive: Data, signatureBase64: String, publicKeyBase64: String) -> Bool {
        guard let keyData = Data(base64Encoded: publicKeyBase64), keyData.count == 32,
            let signature = Data(base64Encoded: signatureBase64), signature.count == 64,
            let key = try? Curve25519.Signing.PublicKey(rawRepresentation: keyData)
        else { return false }
        return key.isValidSignature(signature, for: archive)
    }
}

/// What the Security framework says about a bundle's signature.
struct SigningFacts: Equatable {
    let valid: Bool
    let teamIdentifier: String?
    let failure: String?
}

/// The two Security framework questions the updater asks, behind a protocol so a test can answer
/// for a team-signed bundle no test can produce.
protocol SigningReader {
    /// The running process's team, or nil for an ad hoc or unsigned build.
    func runningTeamIdentifier() -> String?
    /// Validates the bundle and everything nested in it against `requirement`, and names its team.
    func check(bundle: URL, requirement: String) -> SigningFacts
}

enum UpdateVerification {
    enum Verdict: Equatable {
        case accepted
        case refused(String)
    }

    /// The code requirement a staged bundle has to meet, which stands in for a Gatekeeper
    /// assessment: Developer ID issued by Apple, the running copy's team, and notarized.
    ///
    /// Gatekeeper's own `SecAssessment` is not in the public SDK and `spctl` is a tool's prose, so
    /// the policy Gatekeeper applies to a Developer ID app is asked as a requirement instead: the
    /// two certificate extensions mark a Developer ID Application certificate, and `notarized`
    /// asks for a notarization ticket, stapled or found online. A download through URLSession has
    /// no quarantine attribute, so nothing else assesses the bundle before it runs.
    static func requirement(team: String) -> String {
        "anchor apple generic"
            + " and certificate 1[field.1.2.840.113635.100.6.2.6] exists"
            + " and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
            + " and certificate leaf[subject.OU] = \"\(team)\""
            + " and notarized"
    }

    /// Ten upper-case letters and digits; anything else is not interpolated into a requirement.
    static func isTeamIdentifier(_ text: String) -> Bool {
        text.count == 10 && text.allSatisfy { ("A"..."Z").contains($0) || ("0"..."9").contains($0) }
    }

    /// Whether `bundle` may replace the running app: the same bundle identifier and build the feed
    /// named, the nested checks app present, and a signature from the running copy's team that
    /// passes the requirement above.
    static func verifyBundle(
        at bundle: URL, expectedBuild: String, runningTeam: String?, reader: SigningReader
    ) -> Verdict {
        guard let runningTeam, isTeamIdentifier(runningTeam) else {
            return .refused("this copy is not team-signed, so there is no team to compare")
        }
        let info = NSDictionary(contentsOf: bundle.appendingPathComponent("Contents/Info.plist"))
        guard info?["CFBundleIdentifier"] as? String == AppIdentity.mainBundleIdentifier else {
            return .refused("the archive's app is not \(AppIdentity.mainBundleIdentifier)")
        }
        guard info?["CFBundleVersion"] as? String == expectedBuild else {
            let found = info?["CFBundleVersion"] as? String ?? "none"
            return .refused("the feed named build \(expectedBuild) and the app is \(found)")
        }
        let checks = bundle.appendingPathComponent(AppIdentity.checksBundleProgram)
        guard FileManager.default.isExecutableFile(atPath: checks.path) else {
            return .refused("the archive's app has no \(AppIdentity.checksBundleProgram)")
        }
        let facts = reader.check(bundle: bundle, requirement: requirement(team: runningTeam))
        // Compared on its own as well as in the requirement, so the refusal names both teams.
        if let team = facts.teamIdentifier, team != runningTeam {
            return .refused("signed by team \(team), and this copy by \(runningTeam)")
        }
        guard facts.valid else {
            return .refused("signature: \(facts.failure ?? "does not meet the requirement")")
        }
        guard facts.teamIdentifier == runningTeam else {
            return .refused("signed by no team, and this copy by \(runningTeam)")
        }
        return .accepted
    }
}

/// The Security framework's answers, through `SecStaticCode`, never `codesign`'s prose.
struct SecuritySigningReader: SigningReader {
    func runningTeamIdentifier() -> String? {
        var code: SecCode?
        guard SecCodeCopySelf([], &code) == errSecSuccess, let code else { return nil }
        var staticCode: SecStaticCode?
        guard SecCodeCopyStaticCode(code, [], &staticCode) == errSecSuccess, let staticCode else {
            return nil
        }
        return Self.team(of: staticCode)
    }

    func check(bundle: URL, requirement: String) -> SigningFacts {
        var staticCode: SecStaticCode?
        let created = SecStaticCodeCreateWithPath(bundle as CFURL, [], &staticCode)
        guard created == errSecSuccess, let staticCode else {
            return SigningFacts(valid: false, teamIdentifier: nil, failure: "not code (\(created))")
        }
        var compiled: SecRequirement?
        let compiledStatus = SecRequirementCreateWithString(requirement as CFString, [], &compiled)
        guard compiledStatus == errSecSuccess, let compiled else {
            return SigningFacts(
                valid: false, teamIdentifier: nil, failure: "requirement (\(compiledStatus))"
            )
        }
        // Strict, every architecture, and every nested piece of code: the checks app and the two
        // helpers are what launchd and the daemon run, so a valid outer seal alone is not enough.
        let flags = SecCSFlags(
            rawValue: kSecCSStrictValidate | kSecCSCheckAllArchitectures | kSecCSCheckNestedCode
        )
        var errors: Unmanaged<CFError>?
        let status = SecStaticCodeCheckValidityWithErrors(staticCode, flags, compiled, &errors)
        let team = Self.team(of: staticCode)
        guard status == errSecSuccess else {
            let reason = errors.map { CFErrorCopyDescription($0.takeRetainedValue()) as String }
            return SigningFacts(valid: false, teamIdentifier: team, failure: reason ?? "\(status)")
        }
        return SigningFacts(valid: true, teamIdentifier: team, failure: nil)
    }

    private static func team(of code: SecStaticCode) -> String? {
        var information: CFDictionary?
        let status = SecCodeCopySigningInformation(
            code, SecCSFlags(rawValue: kSecCSSigningInformation), &information
        )
        guard status == errSecSuccess, let dictionary = information as? [String: Any] else {
            return nil
        }
        return dictionary[kSecCodeInfoTeamIdentifier as String] as? String
    }
}
