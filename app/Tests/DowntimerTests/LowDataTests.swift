import XCTest

@testable import Downtimer
@testable import downtimer_inventory

/// T7: the status menu's one-time *Check anyway*, and the helper's `--network-path` document.
final class CheckAnywayTests: XCTestCase {
    private let daemon = "/Applications/Downtimer.app/Contents/Resources/daemon/downtimer.py"

    private func light(coverage: String) throws -> Light {
        let json = """
        {"schema":1,"generated_utc":"2026-12-17T03:00:00Z","duration_seconds":1.0,
         "all_pass":true,
         "lights":[{"key":"thirdparty","label":"Third-party apps","passed":true,
                    "summary":"6 apps ready","details":[],"coverage":[\(coverage)]}]}
        """
        return try JSONDecoder().decode(Status.self, from: Data(json.utf8)).lights[0]
    }

    @MainActor
    func testCheckAnywayAddsTheOneShotFlagAndARescanDoesNot() {
        XCTAssertEqual(
            AppDelegate.checkArguments(daemonPath: daemon, key: "thirdparty", checkAnyway: true),
            [daemon, "--no-splay", "--only", "thirdparty", "--check-anyway"]
        )
        XCTAssertFalse(
            AppDelegate.checkArguments(daemonPath: daemon, key: "thirdparty")
                .contains("--check-anyway"),
            "a plain re-scan must not run the skipped checks"
        )
    }

    @MainActor
    func testCheckAnywayShowsOnlyWhenTheLastRunSkippedOnLowData() throws {
        let skipped = try light(coverage: """
            {"tool":"connection","tool_state":"low_data","would_add_count":3,
             "would_add_detail":{}}
            """)
        XCTAssertEqual(AppDelegate.lowDataSkips(in: skipped), 3)
        let missingTool = try light(coverage: """
            {"tool":"autopkg","tool_state":"missing","would_add_count":3,"would_add_detail":{}}
            """)
        XCTAssertNil(AppDelegate.lowDataSkips(in: missingTool))
        XCTAssertNil(AppDelegate.lowDataSkips(in: try light(coverage: "")))
    }

    @MainActor
    func testTheTitleSaysItDownloadsOnThisConnection() {
        XCTAssertEqual(
            AppDelegate.checkAnywayTitle(skipped: 1),
            "Check anyway — run 1 skipped check once on this low data connection"
        )
        XCTAssertTrue(AppDelegate.checkAnywayTitle(skipped: 4).contains("4 skipped checks"))
    }
}

final class NetworkPathAnswerTests: XCTestCase {
    private func decoded(_ answer: NetworkPathAnswer) throws -> [String: Any] {
        let data = try NetworkPathReader.encoded(answer)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    /// The daemon reads `expensive`, `constrained` and `timed_out` by these names.
    func testAnAnswerCarriesBothFlagsUnderTheNamesTheDaemonReads() throws {
        let answer = NetworkPathAnswer(
            status: "satisfied", expensive: true, constrained: false,
            interfaces: ["en0:wifi"], timedOut: false
        )
        let document = try decoded(answer)
        XCTAssertEqual(document["expensive"] as? Bool, true)
        XCTAssertEqual(document["constrained"] as? Bool, false)
        XCTAssertEqual(document["timed_out"] as? Bool, false)
        XCTAssertEqual(document["status"] as? String, "satisfied")
    }

    /// A monitor that never answered states no flag: null, never false, which would read as
    /// "not low data".
    func testNoAnswerIsNullFlagsAndTimedOut() throws {
        let document = try decoded(.noAnswer)
        XCTAssertTrue(document["expensive"] is NSNull)
        XCTAssertTrue(document["constrained"] is NSNull)
        XCTAssertEqual(document["timed_out"] as? Bool, true)
    }
}
