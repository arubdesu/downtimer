import Foundation
import LocalAuthentication
import Security

/// The nvm mirror's credential, read for the daemon's index fetch: `--nvm-mirror-credential`.
///
/// One generic password, the one Settings writes (`KeychainMirrorCredential` in the app, the
/// same service and account). Read with the keychain's interface off, both the process-wide
/// legacy switch and the query's own, so an access list that does not name this helper - a
/// rebuild with an ad-hoc signature, an item an earlier build wrote - fails here rather than
/// raising a prompt from a scheduled run. The credential goes to standard output and nowhere
/// else; the exit status says why there is none, as `nvm_mirror.HELPER_NO_ITEM` and
/// `HELPER_UNREADABLE` read it.
enum KeychainCredential {
    static let service = "com.github.arubdesu.downtimer.nvm-mirror"
    static let account = "NvmNodejsOrgMirror"
    static let noItem: Int32 = 3
    static let unreadable: Int32 = 4

    static func run() -> Never {
        // Deprecated, and still the file-based keychain's switch: the query's context below is
        // the data-protection keychain's. `FileKeychainSwitch` makes the call without a warning.
        let fileKeychain: any FileKeychainInteraction = FileKeychainSwitch()
        fileKeychain.disallowUserInteraction()
        // The replacement for `kSecUseAuthenticationUIFail`: a context that may not show any
        // interface, so an item that would need one fails rather than prompting.
        let context = LAContext()
        context.interactionNotAllowed = true
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
            kSecUseAuthenticationContext as String: context,
        ]
        var found: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &found)
        if status == errSecItemNotFound {
            FileHandle.standardError.write(Data("downtimer-inventory: no keychain item\n".utf8))
            exit(noItem)
        }
        guard status == errSecSuccess, let data = found as? Data else {
            let message = (SecCopyErrorMessageString(status, nil) as String?) ?? "\(status)"
            FileHandle.standardError.write(
                Data("downtimer-inventory: OSStatus \(status): \(message)\n".utf8)
            )
            exit(unreadable)
        }
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data("\n".utf8))
        exit(0)
    }
}
