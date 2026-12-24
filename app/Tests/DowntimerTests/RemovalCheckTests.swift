import XCTest

@testable import Downtimer

/// T16's two additions to a removal: the folder check's mark on a collapsed package, with
/// *Verify Folder* asking the daemon through the re-check, and an app's *Copy Full Removal*.
@MainActor
final class RemovalCheckTests: XCTestCase {
    private func item(_ extra: [String: Any], category: String = "cli-tools") -> OutlineNode {
        var entry: [String: Any] = [
            "name": "aws 2.0", "path": "/usr/local/bin/aws", "command": "",
            "remove_command": "sudo rm -rf /usr/local/aws-cli && sudo pkgutil --forget aws",
            "remove_note": "⚠️ Not verified: files added under this folder are deleted too. Verify checks it once. Deletes it.",
        ]
        entry.merge(extra) { $1 }
        let payload: [String: Any] = [
            "category": category, "title": "t", "detail": "d", "count": 1, "command": "",
            "command_note": "", "spends_credentials": false, "privileged": false, "tier": 3,
            "light": "autopkg", "blocks_light": false, "items": [entry],
        ]
        let data = try! JSONSerialization.data(withJSONObject: payload)
        let resolution = try! JSONDecoder().decode(Resolution.self, from: data)
        return OutlineNode.item(resolution.items[0], parent: resolution)
    }

    private static let unverified: [String: Any] = [
        "state": "unverified", "symbol": "⚠️",
        "text": "Not verified: files added under this folder are deleted too. Verify checks it once.",
        "accessible": "Caution. Not verified: files added under this folder are deleted too. "
            + "Verify checks it once.",
        "checked_utc": "", "folders": ["/usr/local/aws-cli"], "unlisted": [],
    ]

    func testAnUnverifiedFolderOffersVerifyFolder() {
        let node = item(["remove_check": Self.unverified])
        XCTAssertEqual(node.removeCheck?.state, RemoveCheck.unverified)
        XCTAssertEqual(SecondaryAction.of(node), .verifyFolder(verified: false))
        XCTAssertEqual(SecondaryAction.of(node)?.title, "Verify Folder")
    }

    func testTheMarkIsReadAsWordsByVoiceOver() {
        let node = item(["remove_check": Self.unverified])
        let label = ResolutionWindow.removalHint(for: node.removal)!.label
        let spoken = RemoveCheckWords.accessibleLabel(label, check: node.removeCheck!)
        XCTAssertFalse(spoken.contains("⚠️"), spoken)
        XCTAssertTrue(spoken.hasPrefix("Or remove it: Caution. Not verified"), spoken)
        XCTAssertTrue(spoken.hasSuffix("Deletes it."), spoken)
    }

    func testVerifyFolderAsksTheDaemonThroughTheRecheck() {
        XCTAssertEqual(
            RecheckRunner.arguments(
                daemon: "/d.py", category: "cli-tools", path: "/usr/local/bin/aws",
                verifyFolder: true
            ),
            ["/d.py", "--recheck", "cli-tools", "--path", "/usr/local/bin/aws", "--verify-folder",
             "--outcome-json"]
        )
        XCTAssertFalse(
            RecheckRunner.arguments(daemon: "/d.py", category: "cli-tools", path: "/x")
                .contains("--verify-folder")
        )
    }

    func testAnAppOffersCopyFullRemoval() {
        let node = item(
            [
                "path": "/Applications/Dusty.app", "remove_command": "mv /Applications/Dusty.app ~/.Trash/",
                "remove_full_command": "mv a b && defaults delete com.example.Dusty",
                "remove_full_note": "Also deletes its preferences",
            ],
            category: "unused-apps"
        )
        XCTAssertEqual(
            SecondaryAction.of(node),
            .fullRemoval(
                command: "mv a b && defaults delete com.example.Dusty",
                note: "Also deletes its preferences"
            )
        )
        XCTAssertEqual(SecondaryAction.of(node)?.title, "Copy Full Removal")
    }

    func testAnUnusedAppsOpenIsNotCalledAnUpdate() {
        XCTAssertEqual(
            CopyCommandButton.title(
                command: "open -a /Applications/Dusty.app", removal: ("mv x y", ""),
                label: "open app"
            ),
            CopyCommandButton.plainTitle
        )
    }
}
