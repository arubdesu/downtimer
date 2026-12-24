import Security

/// The file-based keychain's process-wide interaction switch, behind a protocol so calling it
/// does not warn.
///
/// `SecKeychainSetUserInteractionAllowed` is deprecated with the rest of `SecKeychain`, and it
/// is still the only switch that keeps the file-based login keychain from raising a prompt: the
/// query's `kSecUseAuthenticationContext` (`KeychainCredential.run`) speaks for the
/// data-protection keychain. The nvm mirror's item lives in the login keychain because the
/// data-protection keychain needs a keychain access group, which a Developer ID app gets only
/// with a provisioning profile (decision *The nvm mirror's credential is a login keychain item
/// the signed helper reads*). A build that moves the item to the data-protection keychain
/// retires this file.
///
/// The build treats warnings as errors. The call sits in an extension marked deprecated, where
/// a deprecated call does not warn, and is reached through the protocol, whose requirement is
/// not deprecated, so the caller does not warn either. The conformance is declared on the
/// struct, not on the extension: a deprecated conformance warns where it is used.
protocol FileKeychainInteraction {
    func disallowUserInteraction()
}

struct FileKeychainSwitch: FileKeychainInteraction {}

@available(macOS, deprecated: 10.10, message: "the file-based login keychain's prompt switch")
extension FileKeychainSwitch {
    func disallowUserInteraction() {
        SecKeychainSetUserInteractionAllowed(false)
    }
}
