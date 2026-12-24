import XCTest

@testable import Downtimer

/// The keychain seam: a credential store in memory, which can be told to fail. No test here or
/// in `LayoutTests` reaches the login keychain.
final class FakeMirrorCredentials: MirrorCredentialStore {
    var credential: String?
    var failure: OSStatus?
    private(set) var writes: [String] = []
    private(set) var deletes = 0

    init(_ credential: String? = nil, failure: OSStatus? = nil) {
        self.credential = credential
        self.failure = failure
    }

    func read() throws -> String? {
        if let failure { throw KeychainError(status: failure) }
        return credential
    }

    func write(_ credential: String) throws {
        if let failure { throw KeychainError(status: failure) }
        writes.append(credential)
        self.credential = credential
    }

    func delete() throws {
        if let failure { throw KeychainError(status: failure) }
        deletes += 1
        credential = nil
    }
}

/// Settings → Dependencies → nvm download mirror, through its model with an injected verifier:
/// only a value the daemon fetched an index for is written, its credential goes to the keychain
/// and never the preference, and the token is never displayed.
@MainActor
final class NodeMirrorModelTests: XCTestCase {
    private static let secret = "placeholder-read-token"
    private static let mirror =
        "https://token:\(secret)@mirror.corp.example.com/nodejs-dist-proxy/nodejs/"
    private static let bare = "https://mirror.corp.example.com/nodejs-dist-proxy/nodejs/"
    private var defaults = LayoutPreferences()
    private var asked: [String] = []
    private var keychain = FakeMirrorCredentials()

    override func setUp() {
        super.setUp()
        defaults = LayoutPreferences()
        asked = []
        keychain = FakeMirrorCredentials()
    }

    private func model(answer: (accepted: Bool, reason: String)?) -> NodeMirrorModel {
        NodeMirrorModel(defaults: defaults, verify: { [weak self] candidate in
            await MainActor.run { self?.asked.append(candidate) }
            return answer
        }, credentials: keychain)
    }

    /// The verifier answers off the main actor; this waits for the answer to land.
    private func settle(_ model: NodeMirrorModel) async {
        for _ in 0..<200 where model.checking {
            await Task.yield()
            try? await Task.sleep(nanoseconds: 5_000_000)
        }
    }

    private func type(_ value: String, into model: NodeMirrorModel) async {
        model.toggleEditing()
        model.draft = value
        model.commit()
        await settle(model)
    }

    func testAVerifiedMirrorIsWritten() async {
        let model = model(answer: (true, "verified: newest 26.12.1 for macOS arm64"))
        await type(Self.mirror, into: model)
        XCTAssertEqual(asked, [Self.mirror], "the daemon is handed the raw value to fetch")
        XCTAssertEqual(defaults.values[NodeMirrorModel.preferenceKey] as? String, Self.bare)
        XCTAssertEqual(defaults.values[NodeMirrorModel.credentialKey] as? Bool, true)
        XCTAssertEqual(keychain.writes, ["token:\(Self.secret)"])
        XCTAssertFalse(model.editing)
        XCTAssertTrue(model.status.contains("26.12.1"), model.status)
        XCTAssertEqual(
            model.display, "https://***@mirror.corp.example.com/nodejs-dist-proxy/nodejs/"
        )
    }

    func testNoPreferenceHoldsTheSecret() async {
        let model = model(answer: (true, "verified"))
        await type(Self.mirror, into: model)
        for (key, value) in defaults.values {
            XCTAssertFalse(String(describing: value).contains(Self.secret), key)
        }
    }

    func testAURLTypedWithoutItsCredentialKeepsTheStoredOne() async {
        defaults.values[NodeMirrorModel.preferenceKey] = Self.bare
        defaults.values[NodeMirrorModel.credentialKey] = true
        keychain.credential = "token:\(Self.secret)"
        let model = model(answer: (true, "verified"))
        await type(Self.bare + "v2/", into: model)
        XCTAssertEqual(asked, [Self.mirror + "v2/"], "verified with the stored credential")
        XCTAssertEqual(defaults.values[NodeMirrorModel.preferenceKey] as? String, Self.bare + "v2/")
        XCTAssertEqual(defaults.values[NodeMirrorModel.credentialKey] as? Bool, true)
    }

    func testAKeychainThatRefusesTheCredentialSavesNothing() async {
        keychain.failure = errSecAuthFailed
        let model = model(answer: (true, "verified"))
        await type(Self.mirror, into: model)
        XCTAssertNil(defaults.values[NodeMirrorModel.preferenceKey])
        XCTAssertNil(defaults.values[NodeMirrorModel.credentialKey])
        XCTAssertTrue(model.status.hasPrefix("Not saved - the login keychain refused"), model.status)
    }

    func testAPlainTextCredentialInThePreferenceIsShownMaskedAndNamed() {
        defaults.values[NodeMirrorModel.preferenceKey] = Self.mirror
        let model = model(answer: nil)
        XCTAssertFalse(model.display.contains(Self.secret), model.display)
        XCTAssertTrue(model.display.contains("plain text"), model.display)
    }

    func testSplittingMatchesTheDaemons() {
        // The cases tests/test_nvm_mirror.py checks `nvm_mirror.split_credential` against.
        XCTAssertEqual(NodeMirrorModel.split(Self.mirror).bare, Self.bare)
        XCTAssertEqual(NodeMirrorModel.split(Self.mirror).credential, "token:\(Self.secret)")
        XCTAssertEqual(NodeMirrorModel.split(Self.bare).credential, "")
        XCTAssertEqual(NodeMirrorModel.joined(Self.bare, "token:\(Self.secret)"), Self.mirror)
    }

    func testARefusedMirrorIsNotWrittenAndStaysInTheEditor() async {
        let model = model(answer: (false, "curl exit 22 for https://***@mirror/index.json"))
        await type(Self.mirror, into: model)
        XCTAssertNil(defaults.values[NodeMirrorModel.preferenceKey])
        XCTAssertTrue(model.editing, "left open so the value can be corrected")
        XCTAssertTrue(model.status.hasPrefix("Not saved - curl exit 22"), model.status)
    }

    func testADaemonThatCannotBeAskedWritesNothing() async {
        // Unlike a tool path, an unverified mirror is never saved: nothing reports on it later.
        let model = model(answer: nil)
        await type(Self.mirror, into: model)
        XCTAssertNil(defaults.values[NodeMirrorModel.preferenceKey])
        XCTAssertTrue(model.status.contains("could not be asked"), model.status)
    }

    func testAnEmptyValueClearsTheKeyWithoutAsking() async {
        defaults.values[NodeMirrorModel.preferenceKey] = Self.bare
        defaults.values[NodeMirrorModel.credentialKey] = true
        keychain.credential = "token:\(Self.secret)"
        let model = model(answer: (true, "unused"))
        await type("  ", into: model)
        XCTAssertNil(defaults.values[NodeMirrorModel.preferenceKey])
        XCTAssertNil(defaults.values[NodeMirrorModel.credentialKey])
        XCTAssertNil(keychain.credential, "the keychain item goes with it")
        XCTAssertEqual(asked, [])
        XCTAssertEqual(model.layer, "not set")
    }

    func testAManagedMirrorIsReadOnly() async {
        final class Forced: PreferenceStore {
            func object(forKey defaultName: String) -> Any? {
                defaultName == NodeMirrorModel.preferenceKey ? "https://managed.example.com/n/" : nil
            }
            func set(_ value: Any?, forKey defaultName: String) {
                XCTFail("a forced key was written")
            }
            func removeObject(forKey defaultName: String) { XCTFail("a forced key was removed") }
            func objectIsForced(forKey key: String) -> Bool { key == NodeMirrorModel.preferenceKey }
        }
        let model = NodeMirrorModel(
            defaults: Forced(), verify: { _ in (true, "verified") }, credentials: keychain
        )
        model.toggleEditing()
        XCTAssertFalse(model.editing, "the editor does not open on a managed value")
        model.draft = Self.mirror
        model.commit()
        await settle(model)
        XCTAssertEqual(model.layer, "managed by profile")
        XCTAssertEqual(model.stored, "https://managed.example.com/n/")
    }

    func testTheStoredValueIsShownRedacted() {
        defaults.values[NodeMirrorModel.preferenceKey] = Self.bare
        defaults.values[NodeMirrorModel.credentialKey] = true
        let model = model(answer: nil)
        XCTAssertFalse(model.display.contains(Self.secret), model.display)
        XCTAssertEqual(
            model.display, "https://***@mirror.corp.example.com/nodejs-dist-proxy/nodejs/"
        )
        XCTAssertEqual(model.layer, "set in this Mac's preferences")
    }

    func testRedactionMatchesTheDaemons() {
        // The same three cases tests/test_nvm_mirror.py checks `nvm_mirror.redact` against.
        XCTAssertEqual(
            NodeMirrorModel.redacted("https://user:pass@host.example.com/a/@b/"),
            "https://***@host.example.com/a/@b/"
        )
        XCTAssertEqual(
            NodeMirrorModel.redacted("https://nodejs.example.com/dist/"),
            "https://nodejs.example.com/dist/"
        )
        XCTAssertEqual(NodeMirrorModel.redacted("https://host/dist/?sig=abc"), "https://host/dist/?***")
    }

    func testAnAnswerAfterTheWindowReopenedIsDiscarded() async {
        let model = model(answer: (true, "verified"))
        model.toggleEditing()
        model.draft = Self.mirror
        model.commit()
        model.beginSession()
        await Task.yield()
        try? await Task.sleep(nanoseconds: 50_000_000)
        XCTAssertNil(defaults.values[NodeMirrorModel.preferenceKey])
    }

    /// Under Essentials the mirror is fixed at empty: the editor takes no edit and says why.
    func testEssentialsFixesTheMirror() {
        defaults.values[NodeMirrorModel.preferenceKey] = Self.mirror
        let model = NodeMirrorModel(
            defaults: defaults, verify: { _ in (true, "verified") }, credentials: keychain,
            fixedByEssentials: { true }
        )
        XCTAssertTrue(model.isFixed)
        XCTAssertFalse(model.isWritable)
        XCTAssertEqual(model.layer, "fixed by Essentials settings")
        XCTAssertTrue(model.display.contains("nodejs.org"), model.display)
        XCTAssertFalse(model.display.contains(Self.secret))
        model.toggleEditing()
        XCTAssertFalse(model.editing, "the editor opened")
        model.draft = ""
        model.commit()
        XCTAssertEqual(defaults.values[NodeMirrorModel.preferenceKey] as? String, Self.mirror)
    }
}
