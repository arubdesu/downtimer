import Foundation

/// Settings → Dependencies → nvm download mirror: `NvmNodejsOrgMirror`, which is nvm's own
/// `NVM_NODEJS_ORG_MIRROR` stored as a downtimer preference.
///
/// A typed value, which the window otherwise refuses, admitted because it can be verified before
/// it is written: the daemon reads `<mirror>/index.tab`, the file nvm reads, as light 3 does, and
/// answers with the newest release it lists for this Mac, or why not - a mirror with no index.tab
/// is refused, because nvm can resolve no version from it. Only an answer of yes writes; a cleared
/// field removes the key. A pasted URL that includes a read token is split in two: the URL with no
/// credential goes to the preference, the credential to the login keychain
/// (`MirrorCredentialStore`), and `NvmNodejsOrgMirrorCredential` says one is stored. The daemon
/// receives the whole URL on standard input for the check, never on its command line. A URL typed
/// without a credential while one is stored keeps the stored one; clearing the field removes both.
@MainActor
final class NodeMirrorModel: ObservableObject {
    typealias Verifier = (_ mirror: String) async -> (accepted: Bool, reason: String)?

    nonisolated static let preferenceKey = "NvmNodejsOrgMirror"
    nonisolated static let credentialKey = "NvmNodejsOrgMirrorCredential"
    nonisolated static let redaction = "***"

    /// The value in the preference domain, raw. Shown only through `display` and the editor.
    @Published private(set) var stored = ""
    /// Whether the preference says the keychain holds the mirror's credential.
    @Published private(set) var credentialStored = false
    @Published var draft = ""
    @Published private(set) var editing = false
    @Published private(set) var checking = false
    @Published private(set) var status = ""
    private let defaults: PreferenceStore
    private let verify: Verifier
    private let credentials: MirrorCredentialStore
    /// Whether Essentials fixes the key now, at empty: the daemon then reads no mirror whatever
    /// is stored, so the editor is closed to writes.
    private let fixedByEssentials: () -> Bool
    /// Bumped by every edit session and every write, so an answer arriving after either is
    /// discarded rather than saving over what the operator did since.
    private var generation = 0

    init(
        defaults: PreferenceStore, verify: @escaping Verifier,
        credentials: MirrorCredentialStore,
        fixedByEssentials: @escaping () -> Bool = { false }
    ) {
        self.defaults = defaults
        self.verify = verify
        self.credentials = credentials
        self.fixedByEssentials = fixedByEssentials
        reload()
    }

    /// A key a configuration profile forces: writing it would succeed and change nothing.
    var isManaged: Bool { defaults.objectIsForced(forKey: Self.preferenceKey) }

    /// Essentials fixes the key; a forced key is managed instead, since a profile's value wins.
    var isFixed: Bool { fixedByEssentials() }

    /// Whether the editor may write: neither a profile nor Essentials owns the key.
    var isWritable: Bool { !isManaged && !isFixed }

    /// Which layer supplied the value, as the tool paths say it.
    var layer: String {
        if isManaged { return "managed by profile" }
        if isFixed { return "fixed by Essentials settings" }
        return stored.isEmpty ? "not set" : "set in this Mac's preferences"
    }

    var display: String {
        if isFixed {
            return "Not set while Essentials is on: nvm uses NVM_NODEJS_ORG_MIRROR from your "
                + "login shell, or nodejs.org"
        }
        if stored.isEmpty {
            return "Not set: nvm uses NVM_NODEJS_ORG_MIRROR from your login shell, or nodejs.org"
        }
        if !Self.split(stored).credential.isEmpty {
            return Self.redacted(stored) + " - its credential is in plain text: edit and save it "
                + "again to move it to the keychain"
        }
        return credentialStored ? Self.redacted(Self.joined(stored, Self.redaction)) : stored
    }

    func reload() {
        stored = (defaults.object(forKey: Self.preferenceKey) as? String) ?? ""
        credentialStored = (defaults.object(forKey: Self.credentialKey) as? Bool) ?? false
        if !editing { draft = stored }
    }

    /// Locked and reread on every open of the window, as the tool paths are.
    func beginSession() {
        editing = false
        checking = false
        status = ""
        generation += 1
        reload()
    }

    /// Opens the editor on the stored value, or commits what was typed and closes it.
    func toggleEditing() {
        if editing {
            commit()
            return
        }
        guard isWritable else { return }
        status = ""
        draft = stored
        editing = true
    }

    /// Saves the draft if the daemon verifies it, clears the key if the draft is empty, and
    /// leaves the editor open on a refusal so the value can be corrected.
    func commit() {
        guard isWritable, !checking else { return }
        let candidate = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        // A stored value holding its credential in plain text is saved again even unchanged,
        // so saving it moves the credential to the keychain.
        if candidate == stored, Self.split(stored).credential.isEmpty {
            editing = false
            return
        }
        generation += 1
        if candidate.isEmpty {
            defaults.removeObject(forKey: Self.preferenceKey)
            defaults.removeObject(forKey: Self.credentialKey)
            stored = ""
            credentialStored = false
            editing = false
            status = "Cleared. nvm here uses NVM_NODEJS_ORG_MIRROR from your login shell, or "
                + "nodejs.org; the next light 3 run compares node against that."
            if let failure = deleteCredential() { status += " " + failure }
            return
        }
        let (bare, typed) = Self.split(candidate)
        var credential = typed
        if credential.isEmpty, credentialStored {
            // A URL typed without its credential keeps the stored one.
            do {
                credential = try credentials.read() ?? ""
            } catch {
                status = "Not saved - the stored credential could not be read from your login "
                    + "keychain (\(String(describing: error))); paste the URL with its credential."
                return
            }
        }
        let whole = Self.joined(bare, credential)
        let kept = credential
        let asked = generation
        checking = true
        status = "Asking the daemon to read \(Self.redacted(whole))index.tab, the file nvm "
            + "reads…"
        let verify = verify
        Task { [weak self] in
            let answer = await verify(whole)
            guard let self, asked == self.generation else { return }
            self.checking = false
            self.settle(bare, credential: kept, answer: answer)
        }
    }

    /// Removes the keychain item, or says why it could not.
    private func deleteCredential() -> String? {
        do {
            try credentials.delete()
            return nil
        } catch {
            return "The old credential could not be removed from your login keychain "
                + "(\(String(describing: error))); delete it in Keychain Access."
        }
    }

    private func settle(
        _ candidate: String, credential: String, answer: (accepted: Bool, reason: String)?
    ) {
        guard let answer else {
            status = "Not saved - the daemon could not be asked to fetch the mirror's index, and "
                + "an unverified mirror is not saved."
            return
        }
        guard answer.accepted else {
            status = "Not saved - \(answer.reason)"
            return
        }
        var kept = ""
        if credential.isEmpty {
            kept = deleteCredential().map { " " + $0 } ?? ""
            defaults.removeObject(forKey: Self.credentialKey)
        } else {
            do {
                try credentials.write(credential)
            } catch {
                status = "Not saved - the login keychain refused the credential "
                    + "(\(String(describing: error)))."
                return
            }
            defaults.set(true, forKey: Self.credentialKey)
            kept = " Its credential is in your login keychain, not in the preference."
        }
        defaults.set(candidate, forKey: Self.preferenceKey)
        generation += 1
        stored = candidate
        credentialStored = !credential.isEmpty
        editing = false
        status = "Saved. \(answer.reason).\(kept) The next light 3 run compares node against it."
    }

    /// (the URL with no user or password, "user:password" or ""), as
    /// `nvm_mirror.split_credential` splits it.
    nonisolated static func split(_ url: String) -> (bare: String, credential: String) {
        guard let scheme = url.range(of: "://") else { return (url, "") }
        let rest = url[scheme.upperBound...]
        let authorityEnd = rest.firstIndex(where: { $0 == "/" || $0 == "?" || $0 == "#" })
            ?? rest.endIndex
        guard let at = rest[..<authorityEnd].lastIndex(of: "@") else { return (url, "") }
        let credential = String(rest[..<at])
        let bare = String(url[..<scheme.upperBound]) + String(rest[rest.index(after: at)...])
        return (bare, credential)
    }

    /// `url` with `credential` as its user and password, or unchanged when it is "".
    nonisolated static func joined(_ url: String, _ credential: String) -> String {
        guard !credential.isEmpty, let scheme = url.range(of: "://") else { return url }
        return String(url[..<scheme.upperBound]) + credential + "@"
            + String(url[scheme.upperBound...])
    }

    /// The URL with any user, password and query replaced by `redaction`, as the daemon redacts
    /// it. Display only: what is fetched, and how, is the daemon's.
    nonisolated static func redacted(_ url: String) -> String {
        var shown = url
        if let query = shown.firstIndex(of: "?") {
            shown = String(shown[..<query]) + "?" + redaction
        }
        guard let scheme = shown.range(of: "://") else {
            // No authority to contain a credential, unless an `@` says otherwise.
            return shown.contains("@") ? redaction : shown
        }
        let rest = shown[scheme.upperBound...]
        let authorityEnd = rest.firstIndex(where: { $0 == "/" || $0 == "?" }) ?? rest.endIndex
        let authority = rest[..<authorityEnd]
        guard let at = authority.lastIndex(of: "@") else { return shown }
        return String(shown[..<scheme.upperBound]) + redaction
            + String(rest[at..<authorityEnd]) + String(rest[authorityEnd...])
    }
}
