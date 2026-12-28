import AppKit
import XCTest

@testable import Downtimer

/// A handed-over command carries the credential's placeholder: shown masked, filled from the
/// keychain seam when copied, and refused rather than copied without it.
@MainActor
final class MirrorCredentialTests: XCTestCase {
    private static let secret = "placeholder-read-token"
    /// As `resolutions.nvm_install_command` writes it, the placeholder inside a quoted argument.
    private static let command =
        ". /Users/me/.nvm/nvm.sh && NVM_NODEJS_ORG_MIRROR='https://"
        + CommandCredential.placeholder
        + "@mirror.corp.example.com/nodejs/' nvm install 26.12.1"

    func testThePlaceholderMatchesTheDaemons() {
        XCTAssertEqual(CommandCredential.placeholder, "<downtimer-keychain-credential>")
    }

    func testTheDisplayedCommandIsMasked() {
        let payload: [String: Any] = [
            "category": "cli-tools", "title": "node behind", "detail": "d", "count": 1,
            "command": Self.command, "command_note": "", "spends_credentials": false,
            "privileged": false, "tier": 1, "light": "autopkg", "blocks_light": true,
            "items": [],
        ]
        let data = try! JSONSerialization.data(withJSONObject: payload)
        let node = OutlineNode.finding(try! JSONDecoder().decode(Resolution.self, from: data))
        let line = PaneContent.of(node, outlineShowsParent: true).commandLine
        XCTAssertTrue(line.contains("https://•••@mirror.corp.example.com"), line)
        XCTAssertFalse(line.contains(CommandCredential.placeholder), line)
        XCTAssertEqual(
            CommandCredential.displayed(Self.command),
            Self.command.replacingOccurrences(of: CommandCredential.placeholder, with: "•••")
        )
    }

    func testTheCopyIsFilledFromTheKeychain() {
        let filled = CommandCredential.filled(
            Self.command, from: FakeMirrorCredentials("token:\(Self.secret)")
        )
        XCTAssertEqual(
            filled,
            .withCredential(
                Self.command.replacingOccurrences(
                    of: CommandCredential.placeholder, with: "token:\(Self.secret)"
                )
            )
        )
    }

    func testAQuoteInTheCredentialStaysInsideItsArgument() {
        let filled = CommandCredential.filled("echo '\(CommandCredential.placeholder)'",
                                              from: FakeMirrorCredentials("a'b"))
        XCTAssertEqual(filled, .withCredential("echo 'a'\\''b'"))
    }

    func testTheCopyRefusesWhenTheKeychainIsUnreadable() {
        let filled = CommandCredential.filled(
            Self.command, from: FakeMirrorCredentials(failure: errSecInteractionNotAllowed)
        )
        guard case .refused(let notice) = filled else {
            return XCTFail("copied \(filled) from an unreadable keychain")
        }
        XCTAssertTrue(notice.hasPrefix("Not copied"), notice)
    }

    func testTheCopyRefusesWhenTheKeychainHasNoItem() {
        XCTAssertEqual(
            CommandCredential.filled(Self.command, from: FakeMirrorCredentials(nil)),
            .refused(CommandCredential.missingNotice)
        )
    }

    func testACommandWithoutThePlaceholderNeverAsksTheKeychain() {
        let refusing = FakeMirrorCredentials(failure: errSecAuthFailed)
        XCTAssertEqual(
            CommandCredential.filled("autopkg run Go.install", from: refusing),
            .command("autopkg run Go.install")
        )
    }

    /// T62: a command with a credential in it is written for this Mac only, with the
    /// nspasteboard.org concealed and transient markers. One without is plain text alone.
    func testACopiedCredentialIsConcealedAndForThisMacOnly() {
        let pasteboard = RecordingPasteboard()
        CopiedCommand.write("echo 'secret'", withCredential: true, to: pasteboard)
        XCTAssertEqual(pasteboard.options, [.currentHostOnly])
        XCTAssertEqual(pasteboard.types, [
            .string, NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType"),
            NSPasteboard.PasteboardType("org.nspasteboard.TransientType"),
        ])
        XCTAssertEqual(pasteboard.strings, ["echo 'secret'"])

        let plain = RecordingPasteboard()
        CopiedCommand.write("autopkg run Go.install", withCredential: false, to: plain)
        XCTAssertEqual(plain.options, [[]])
        XCTAssertEqual(plain.types, [.string])
        XCTAssertEqual(plain.strings, ["autopkg run Go.install"])
    }

    /// The same calls on a real pasteboard of its own, never the general one, read back.
    func testTheMarkersReadBackFromAPasteboard() {
        let pasteboard = NSPasteboard(name: NSPasteboard.Name("downtimer-test-\(UUID().uuidString)"))
        defer { pasteboard.releaseGlobally() }
        CopiedCommand.write("echo 'secret'", withCredential: true, to: pasteboard)
        XCTAssertEqual(pasteboard.string(forType: .string), "echo 'secret'")
        let types = pasteboard.types ?? []
        XCTAssertTrue(types.contains(CopiedCommand.concealedType), "\(types)")
        XCTAssertTrue(types.contains(CopiedCommand.transientType), "\(types)")
    }
}

/// Records what `CopiedCommand.write` asks of a pasteboard.
final class RecordingPasteboard: PasteboardWriting {
    var options: [NSPasteboard.ContentsOptions] = []
    var types: [NSPasteboard.PasteboardType] = []
    var strings: [String] = []

    func prepareForNewContents(with options: NSPasteboard.ContentsOptions) -> Int {
        self.options.append(options)
        types = []
        strings = []
        return 0
    }

    func setString(_ string: String, forType dataType: NSPasteboard.PasteboardType) -> Bool {
        strings.append(string)
        types.append(dataType)
        return true
    }

    func setData(_ data: Data?, forType dataType: NSPasteboard.PasteboardType) -> Bool {
        types.append(dataType)
        return true
    }
}
