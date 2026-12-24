import Security

/// The file-based keychain's access-list calls, behind a protocol so calling them does not warn.
///
/// `SecTrustedApplicationCreateFromPath` and `SecAccessCreate` are deprecated with the rest of
/// `SecKeychain`, and they are still the only way a file-based keychain item names a second
/// program: `KeychainMirrorCredential.access` uses them to let the bundled
/// `downtimer-inventory` read the nvm mirror's item without a prompt. The data-protection
/// keychain's replacement, a shared keychain access group, needs an application identifier
/// entitlement, which a Developer ID app gets only with a provisioning profile (decision *The
/// nvm mirror's credential is a login keychain item the signed helper reads*). A build that
/// moves the item to the data-protection keychain with an access group retires this file.
///
/// The build treats warnings as errors. The calls sit in an extension marked deprecated, where
/// a deprecated call does not warn, and are reached through the protocol, whose requirements
/// are not deprecated, so the caller does not warn either. The conformance is declared on the
/// struct, not on the extension: a deprecated conformance warns where it is used.
protocol FileKeychainAccessCalls {
    /// The program at `path`, or this process with nil; nil when the Security framework
    /// cannot read its signature.
    func trustedApplication(atPath path: String?) -> SecTrustedApplication?
    /// An access list naming `trusted`; nil when it cannot be built.
    func access(label: String, trusting trusted: [SecTrustedApplication]) -> SecAccess?
}

struct FileKeychainAccessList: FileKeychainAccessCalls {}

@available(macOS, deprecated: 10.10, message: "the file-based login keychain's access list")
extension FileKeychainAccessList {
    func trustedApplication(atPath path: String?) -> SecTrustedApplication? {
        var application: SecTrustedApplication?
        guard SecTrustedApplicationCreateFromPath(path, &application) == errSecSuccess else {
            return nil
        }
        return application
    }

    func access(label: String, trusting trusted: [SecTrustedApplication]) -> SecAccess? {
        var access: SecAccess?
        guard SecAccessCreate(label as CFString, trusted as CFArray, &access) == errSecSuccess
        else { return nil }
        return access
    }
}
