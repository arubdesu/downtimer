import AppKit
import Foundation
import Security

/// Where the nvm mirror's credential is kept: one generic password in the login keychain.
///
/// `NvmNodejsOrgMirror` holds the mirror's URL with no user or password, and
/// `NvmNodejsOrgMirrorCredential` says this item exists. The daemon never reads the keychain
/// itself and never through `security`: it asks the signed `downtimer-inventory` helper, which
/// reads this one item with the keychain's interface turned off. The item's access list names
/// this app and that helper, so neither is asked to confirm; anything else is. The decision
/// *The nvm mirror's credential is a login keychain item the signed helper reads* has the
/// alternatives. The service and account match `nvm_mirror.KEYCHAIN_SERVICE` and
/// `KEYCHAIN_ACCOUNT`, which `test_nvm_mirror` checks against this file.
protocol MirrorCredentialStore: AnyObject {
    /// The stored credential, nil when there is none; throws when the keychain cannot answer.
    func read() throws -> String?
    func write(_ credential: String) throws
    func delete() throws
}

struct KeychainError: Error, CustomStringConvertible {
    let status: OSStatus
    var description: String {
        (SecCopyErrorMessageString(status, nil) as String?) ?? "OSStatus \(status)"
    }
}

final class KeychainMirrorCredential: MirrorCredentialStore {
    static let service = "com.github.arubdesu.downtimer.nvm-mirror"
    static let account = "NvmNodejsOrgMirror"
    static let label = "Downtimer nvm mirror credential"

    private var query: [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: Self.service,
            kSecAttrAccount as String: Self.account,
        ]
    }

    func read() throws -> String? {
        var asked = query
        asked[kSecReturnData as String] = true
        asked[kSecMatchLimit as String] = kSecMatchLimitOne
        var found: CFTypeRef?
        let status = SecItemCopyMatching(asked as CFDictionary, &found)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw KeychainError(status: status) }
        guard let data = found as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    /// Replaces the item rather than updating it, so its access list is this build's: an update
    /// keeps the list an earlier build wrote, which names a helper that may no longer verify.
    func write(_ credential: String) throws {
        try delete()
        var item = query
        item[kSecValueData as String] = Data(credential.utf8)
        item[kSecAttrLabel as String] = Self.label
        if let access = Self.access() { item[kSecAttrAccess as String] = access }
        let status = SecItemAdd(item as CFDictionary, nil)
        guard status == errSecSuccess else { throw KeychainError(status: status) }
    }

    func delete() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw KeychainError(status: status)
        }
    }

    /// An access list naming this app and the bundled helper. `SecAccess` and
    /// `SecTrustedApplication` are deprecated, and they are still how a file-based keychain item
    /// names a second program; the data-protection keychain's access groups need an application
    /// identifier entitlement, which a Developer ID app gets only with a provisioning profile.
    /// The deprecated calls are made through `FileKeychainAccessList`, so they do not warn.
    /// Nil when it cannot be built, and the item then trusts this app alone: the helper's read
    /// fails without a prompt and light 3 reports the mirror as unreadable.
    private static func access(
        through calls: any FileKeychainAccessCalls = FileKeychainAccessList()
    ) -> SecAccess? {
        var trusted: [SecTrustedApplication] = []
        if let me = calls.trustedApplication(atPath: nil) {
            trusted.append(me)
        }
        let helper = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Helpers/downtimer-inventory").path
        if FileManager.default.isExecutableFile(atPath: helper),
            let helperApplication = calls.trustedApplication(atPath: helper)
        {
            trusted.append(helperApplication)
        }
        return calls.access(label: label, trusting: trusted)
    }
}

/// The credential's placeholder in a handed-over command, which no file downtimer writes
/// replaces: `nvm_mirror.CREDENTIAL_PLACEHOLDER`.
enum CommandCredential {
    static let placeholder = "<downtimer-keychain-credential>"
    static let mask = "•••"

    /// The command as the window shows it: the placeholder masked.
    static func displayed(_ command: String) -> String {
        command.replacingOccurrences(of: placeholder, with: mask)
    }

    enum Filled: Equatable {
        /// A command with no credential in it.
        case command(String)
        /// The command with the keychain's credential in place of the placeholder, which
        /// `CopiedCommand.write` marks concealed and for this Mac only.
        case withCredential(String)
        case refused(String)
    }

    static let missingNotice =
        "Not copied: the nvm mirror's credential is not in your login keychain. Enter the mirror "
        + "again in Settings → Dependencies. A command without it would not reach the mirror."

    /// The command to copy: unchanged with no placeholder, else the keychain's credential in
    /// its place. Refused when the keychain has no item or cannot be read, because the command
    /// without it would not reach the mirror, and the operator chose the mirror over nodejs.org.
    /// The placeholder sits inside a single-quoted argument (`shell_argument` quotes it), so a
    /// quote in the credential is closed, escaped and reopened.
    static func filled(_ command: String, from store: MirrorCredentialStore) -> Filled {
        guard command.contains(placeholder) else { return .command(command) }
        let credential: String?
        do {
            credential = try store.read()
        } catch {
            return .refused(
                "Not copied: the nvm mirror's credential could not be read from your login "
                    + "keychain (\(String(describing: error))). A command without it would "
                    + "not reach the mirror."
            )
        }
        guard let credential, !credential.isEmpty else { return .refused(missingNotice) }
        let quoted = credential.replacingOccurrences(of: "'", with: "'\\''")
        return .withCredential(command.replacingOccurrences(of: placeholder, with: quoted))
    }
}

/// The calls `CopiedCommand.write` makes, so a test can record them in place of the clipboard.
protocol PasteboardWriting: AnyObject {
    @discardableResult
    func prepareForNewContents(with options: NSPasteboard.ContentsOptions) -> Int
    @discardableResult
    func setString(_ string: String, forType dataType: NSPasteboard.PasteboardType) -> Bool
    @discardableResult
    func setData(_ data: Data?, forType dataType: NSPasteboard.PasteboardType) -> Bool
}

extension NSPasteboard: PasteboardWriting {}

/// A copied command on the clipboard. One with a credential in it is marked so it stays on this
/// Mac and out of clipboard history: `currentHostOnly` keeps it from Universal Clipboard, and the
/// nspasteboard.org markers ask clipboard history apps not to show (`ConcealedType`) or keep
/// (`TransientType`) it. A history app that ignores the markers still keeps it.
enum CopiedCommand {
    static let concealedType = NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType")
    static let transientType = NSPasteboard.PasteboardType("org.nspasteboard.TransientType")

    /// Replaces the clipboard's contents with `command` as plain text, marked when
    /// `withCredential` is true.
    static func write(_ command: String, withCredential: Bool, to pasteboard: PasteboardWriting) {
        pasteboard.prepareForNewContents(with: withCredential ? .currentHostOnly : [])
        pasteboard.setString(command, forType: .string)
        guard withCredential else { return }
        pasteboard.setData(Data(), forType: concealedType)
        pasteboard.setData(Data(), forType: transientType)
    }
}
