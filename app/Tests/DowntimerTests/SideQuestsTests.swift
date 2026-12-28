import AppKit
import XCTest

@testable import Downtimer

/// Findings and reports for the Side Quests tests, built as the daemon writes them.
enum SideQuestFixtures {
    struct Item {
        let name: String
        let path: String
        var command = ""
    }

    static func finding(
        _ category: String, blocks: Bool = false, actionable: Bool = true, command: String = "",
        privileged: Bool = false, items: [Item]
    ) -> String {
        let rows = items.map {
            #"{"name":"\#($0.name)","path":"\#($0.path)","command":"\#($0.command)"}"#
        }
        return """
        {"category":"\(category)","title":"\(category) finding","detail":"About \(category).",\
        "count":\(items.count),"command":"\(command)","command_note":"",\
        "spends_credentials":false,"privileged":\(privileged),"tier":1,"light":"git",\
        "blocks_light":\(blocks),"actionable":\(actionable),"walkthrough":"",\
        "items":[\(rows.joined(separator: ","))]}
        """
    }

    static func reportData(_ findings: [String]) -> Data {
        Data("""
        {"schema":2,"generated_utc":"2026-12-12T00:00:00Z","resolutions":[\
        \(findings.joined(separator: ","))],"verifications":[],"checked":[]}
        """.utf8)
    }

    static func resolutions(_ findings: [String]) -> [Resolution] {
        // A fixture that does not decode is a broken test, not a case to handle.
        try! JSONDecoder().decode(ResolutionReport.self, from: reportData(findings)).resolutions
    }

    /// `tests/fixtures/resolution-ranking.json`, which `test_resolution_ranking.py` proves is
    /// exactly what `tools/resolution_ranking.py` writes for the fixture table beside it.
    static func ranking() throws -> ResolutionRanking {
        let url = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("tests/fixtures/resolution-ranking.json")
        return try XCTUnwrap(ResolutionRanking.decode(try Data(contentsOf: url)))
    }

    /// A mixed report: two categories on one repo, an app, an expert blocking row, a beginner's
    /// blocking row, and one with nothing to do yet.
    static let mixed: [String] = [
        finding("git-repos", items: [Item(name: "utilities behind", path: "/r/utilities",
                                          command: "git -C /r/utilities pull --ff-only")]),
        finding("pre-commit", items: [Item(name: "hook pin", path: "/r/utilities",
                                           command: "pre-commit autoupdate")]),
        finding("unused-apps", items: [Item(name: "Old.app", path: "/Applications/Old.app")]),
        finding("cli-tools", blocks: true, items: [Item(name: "go", path: "/usr/local/go/bin/go",
                                                        command: "autopkg run Go.install")]),
        finding("mac-app-store", blocks: true, items: [Item(name: "Pages", path: "/Applications/Pages.app",
                                                            command: "open macappstore://showUpdatesPage")]),
        finding("staged-updates", actionable: false, items: [Item(name: "Slack", path: "/Applications/Slack.app")]),
    ]
}

final class SideQuestsTests: XCTestCase {
    private func things(_ findings: [String]) throws -> [SideQuestThing] {
        let entries = SideQuests.entries(
            from: SideQuestFixtures.resolutions(findings), ranking: try SideQuestFixtures.ranking()
        )
        return SideQuests.things(from: entries)
    }

    // MARK: - What is on the wheel

    func testFindingsAreGroupedByTheirItemPathAcrossCategories() throws {
        let found = try things(SideQuestFixtures.mixed)
        let utilities = try XCTUnwrap(found.first { $0.path == "/r/utilities" })
        XCTAssertEqual(utilities.entries.map(\.finding.category), ["git-repos", "pre-commit"])
        XCTAssertEqual(utilities.name, "utilities")
        // One thing per path, never one per finding.
        XCTAssertEqual(Set(found.map(\.id)).count, found.count)
    }

    func testOnlyOptionalWorkAndExpertWorkIsOnTheWheel() throws {
        let paths = Set(try things(SideQuestFixtures.mixed).map(\.path))
        // Optional and actionable.
        XCTAssertTrue(paths.contains("/Applications/Old.app"))
        // Blocking, in a category the fixture table marks expert.
        XCTAssertTrue(paths.contains("/usr/local/go/bin/go"))
        // Blocking and a beginner's: the main window's alone.
        XCTAssertFalse(paths.contains("/Applications/Pages.app"))
        // Nothing to do yet.
        XCTAssertFalse(paths.contains("/Applications/Slack.app"))
    }

    func testAnExpertWordMakesABeginnersBlockingRowExpert() throws {
        let findings = [
            SideQuestFixtures.finding("unused-apps", blocks: true, items: [
                .init(name: "Old.app", path: "/Applications/Old.app",
                      command: "sudo rm -rf /Applications/Old.app"),
                .init(name: "Other.app", path: "/Applications/Other.app",
                      command: "open /Applications/Other.app"),
            ]),
        ]
        XCTAssertEqual(try things(findings).map(\.path), ["/Applications/Old.app"])
    }

    func testAutoPkgsCacheIsNamedAsACacheNotAsItsFolder() throws {
        let cache = "/Users/someone/Library/AutoPkg/Cache"
        let findings = [
            SideQuestFixtures.finding("autopkg-cache", items: [
                .init(name: "ChatGPT Cache: 6.9 GB (local.install.ChatGPT)",
                      path: cache + "/local.install.ChatGPT",
                      command: "autopkg clear-cache local.install.ChatGPT"),
                .init(name: "Everything: dry run of clearing the whole cache", path: cache,
                      command: "autopkg clear-cache --dry-run all"),
                .init(name: "Everything: clear the whole cache, 23.2 GB", path: cache,
                      command: "autopkg clear-cache all"),
            ]),
        ]
        let found = try things(findings)
        // Never the bare identifier or `Cache`: a product's cache, and AutoPkg's as a whole.
        XCTAssertEqual(found.map(\.name), ["ChatGPT Cache", "AutoPkg Cache"])
        XCTAssertEqual(found.last?.entries.count, 2)
    }

    func testSnoozedFindingsAndItemsAreOffTheWheel() throws {
        var snoozedFinding = SideQuestFixtures.finding("unused-apps", items: [
            .init(name: "Old.app", path: "/Applications/Old.app", command: "open /Applications"),
        ])
        snoozedFinding.removeLast()
        snoozedFinding += #","snoozed":true,"snoozed_until_utc":"","snooze_ids":["s1"]}"#
        var partly = SideQuestFixtures.finding("git-repos", items: [
            .init(name: "a", path: "/r/a", command: "git -C /r/a pull --ff-only"),
            .init(name: "b", path: "/r/b", command: "git -C /r/b pull --ff-only"),
        ])
        partly.removeLast()
        partly += #","snoozed_items":[{"name":"a","path":"/r/a","until_utc":"","id":"s2"}]}"#
        XCTAssertEqual(try things([snoozedFinding, partly]).map(\.path), ["/r/b"])
    }

    func testABlockingRowTheTitleBarCallsExpertIsOnTheWheelWithoutARanking() {
        let findings = SideQuestFixtures.resolutions([
            SideQuestFixtures.finding("git-repos", blocks: true, items: [
                .init(name: "gone", path: "/r/gone", command: "git worktree remove /r/gone"),
                .init(name: "behind", path: "/r/behind", command: "git -C /r/behind pull"),
            ]),
        ])
        let entries = SideQuests.entries(from: findings, ranking: nil)
        XCTAssertEqual(entries.map { $0.item?.path }, ["/r/gone"])
    }

    func testAnItemWithNoPathIsItsOwnThingPerCategory() throws {
        let findings = [
            SideQuestFixtures.finding("unused-apps", items: [.init(name: "a key", path: "")]),
            SideQuestFixtures.finding("git-repos", items: [.init(name: "a key", path: "")]),
        ]
        XCTAssertEqual(try things(findings).count, 2)
    }

    func testExpertWordsAreWholeWords() {
        XCTAssertTrue(SideQuests.command("cd x && sudo make install", contains: "sudo"))
        XCTAssertFalse(SideQuests.command("echo pseudocode", contains: "sudo"))
        XCTAssertTrue(SideQuests.command("rm -rf /tmp/x", contains: "rm -rf"))
        XCTAssertFalse(SideQuests.command("rm -r -f /tmp/x", contains: "rm -rf"))
    }

    // MARK: - Weighting, from the fixture table

    func testTheWheelSortsByTheTickedRulesAndWeightsByPlace() throws {
        let ranking = try SideQuestFixtures.ranking()
        let findings = [
            // effort 3, impact 1 in the fixture table
            SideQuestFixtures.finding("autopkg-recipes", items: [.init(name: "r", path: "/recipe")]),
            // effort 1, impact 2
            SideQuestFixtures.finding("unused-apps", items: [.init(name: "a", path: "/a.app")]),
            // effort 1, impact 3
            SideQuestFixtures.finding("staged-updates", items: [.init(name: "s", path: "/s.app")]),
            // effort 2, impact 2, and blocking: the first rule puts it ahead of everything
            SideQuestFixtures.finding("cli-tools", blocks: true, items: [.init(name: "t", path: "/t")]),
            // effort 1, impact 2: equal to /a.app, so the same weight
            SideQuestFixtures.finding("git-repos", items: [.init(name: "g", path: "/g")]),
        ]
        let wheel = SideQuests.wheel(try things(findings), ranking: ranking)
        XCTAssertEqual(wheel.map(\.thing.path), ["/t", "/s.app", "/a.app", "/g", "/recipe"])
        XCTAssertEqual(wheel.map(\.weight), [4, 3, 2, 2, 1])
    }

    func testAThingIsAsEasyAsItsEasiestEntryAndAsWorthItAsItsBest() throws {
        let ranking = try SideQuestFixtures.ranking()
        let findings = [
            // One path with a hard, low-impact entry and an easy one.
            SideQuestFixtures.finding("autopkg-recipes", items: [.init(name: "r", path: "/both")]),
            SideQuestFixtures.finding("staged-updates", items: [.init(name: "s", path: "/both")]),
            SideQuestFixtures.finding("unused-apps", items: [.init(name: "a", path: "/easy.app")]),
        ]
        let wheel = SideQuests.wheel(try things(findings), ranking: ranking)
        // Effort 1 and impact 3 from its staged update, ahead of effort 1 and impact 2.
        XCTAssertEqual(wheel.map(\.thing.path), ["/both", "/easy.app"])
    }

    func testAnUntickedRuleChangesNothing() throws {
        let ranking = try SideQuestFixtures.ranking()
        let findings = [
            SideQuestFixtures.finding("unused-apps", items: [.init(name: "a", path: "/one.app")]),
            SideQuestFixtures.finding("unused-apps", items: [.init(name: "b", path: "/two.app")]),
            SideQuestFixtures.finding("git-repos", items: [.init(name: "c", path: "/two.app")]),
        ]
        // `findings` is unticked in the fixture, so closing two in one visit earns nothing.
        let wheel = SideQuests.wheel(try things(findings), ranking: ranking)
        XCTAssertEqual(wheel.map(\.weight), [1, 1])
    }

    func testWithNoRankingEveryThingWeighsTheSame() throws {
        let wheel = SideQuests.wheel(try things(SideQuestFixtures.mixed), ranking: nil)
        XCTAssertEqual(Set(wheel.map(\.weight)), [1])
    }

    func testTheRollLandsByWeight() {
        let thing = SideQuestThing(id: "x", name: "x", path: "", entries: [])
        let slots = [WheelSlot(thing: thing, weight: 3), WheelSlot(thing: thing, weight: 1)]
        XCTAssertEqual(SideQuests.land(on: slots, roll: 0), 0)
        XCTAssertEqual(SideQuests.land(on: slots, roll: 0.74), 0)
        XCTAssertEqual(SideQuests.land(on: slots, roll: 0.76), 1)
        XCTAssertEqual(SideQuests.land(on: slots, roll: 0.999_999_9), 1)
        XCTAssertNil(SideQuests.land(on: [], roll: 0.5))
    }

    // MARK: - The sudo warning

    private func wheel(sudo: Int, of total: Int) -> [WheelSlot] {
        let findings = (0..<total).map { index in
            SideQuestFixtures.finding("unused-apps", items: [.init(
                name: "app\(index)", path: "/app\(index).app",
                command: index < sudo ? "sudo rm -rf /app\(index).app" : "open /app\(index).app"
            )])
        }
        let entries = SideQuests.entries(from: SideQuestFixtures.resolutions(findings), ranking: nil)
        return SideQuests.wheel(SideQuests.things(from: entries), ranking: nil)
    }

    func testTheSudoWarningShowsUntilMoreThanHalfNeedSudo() throws {
        let one = wheel(sudo: 1, of: 3)
        XCTAssertTrue(SideQuests.showsSudoWarning(for: one[0].thing, on: one))
        // Half is not more than half.
        let half = wheel(sudo: 2, of: 4)
        XCTAssertTrue(SideQuests.showsSudoWarning(for: half[0].thing, on: half))
        let most = wheel(sudo: 2, of: 3)
        XCTAssertFalse(SideQuests.showsSudoWarning(for: most[0].thing, on: most))
    }

    func testNoSudoNoWarning() {
        let none = wheel(sudo: 1, of: 3)
        XCTAssertFalse(SideQuests.showsSudoWarning(for: none[2].thing, on: none))
    }

    func testAPrivilegedFindingNeedsSudoWhateverItsCommandSays() {
        let findings = [SideQuestFixtures.finding(
            "unused-apps", privileged: true, items: [.init(name: "a", path: "/a.app")]
        )]
        let entries = SideQuests.entries(from: SideQuestFixtures.resolutions(findings), ranking: nil)
        XCTAssertTrue(SideQuests.needsSudo(SideQuests.things(from: entries)[0]))
    }

    // MARK: - The spin

    func testASpinComesToRestOnItsTargetAfterAtLeastTheMinimumTravel() {
        for count in [1, 2, 5, 30] {
            for target in 0..<count {
                let spin = WheelSpin.toward(target, from: 3.2, count: count, duration: 1)
                XCTAssertEqual(WheelSpin.slot(at: spin.to, count: count), target)
                XCTAssertGreaterThanOrEqual(spin.to - spin.from, Double(WheelSpin.minimumTravel))
                XCTAssertEqual(spin.position(after: 0), spin.from)
                XCTAssertEqual(spin.position(after: 5), spin.to)
                XCTAssertGreaterThan(spin.position(after: 0.5), spin.from)
            }
        }
    }
}

@MainActor
final class SideQuestsModelTests: XCTestCase {
    private var pending: [@MainActor () -> Void] = []

    private func model(
        report: Data? = SideQuestFixtures.reportData(SideQuestFixtures.mixed),
        reduceMotion: Bool, roll: Double = 0, copied: @escaping (String, Bool) -> Void = { _, _ in }
    ) throws -> SideQuestsModel {
        let ranking = try SideQuestFixtures.ranking()
        var environment = SideQuestsModel.Environment()
        environment.readReport = { report }
        environment.loadRanking = { ranking }
        environment.roll = { roll }
        environment.reduceMotion = { reduceMotion }
        environment.after = { [weak self] _, work in self?.pending.append(work) }
        environment.copyToPasteboard = copied
        environment.mirrorCredentials = FakeMirrorCredentials()
        environment.openURL = { _ in XCTFail("nothing is opened in a test") }
        environment.revealInFinder = { _ in XCTFail("nothing is revealed in a test") }
        environment.walkthroughDocument = { nil }
        let built = SideQuestsModel(environment: environment)
        built.reload()
        return built
    }

    func testSnoozeSnoozesTheLandedThingThenSpinsAgain() throws {
        let built = try model(reduceMotion: true)
        XCTAssertFalse(built.canSnooze, "no hook, no button")
        var environment = SideQuestsModel.Environment()
        let ranking = try SideQuestFixtures.ranking()
        environment.readReport = { SideQuestFixtures.reportData(SideQuestFixtures.mixed) }
        environment.loadRanking = { ranking }
        environment.roll = { 0 }
        environment.reduceMotion = { true }
        var snoozed: [String] = []
        var finish: ((String?) -> Void)?
        environment.snooze = { thing, completion in
            snoozed.append(thing.path)
            finish = completion
        }
        let hooked = SideQuestsModel(environment: environment)
        hooked.reload()
        hooked.spinWheel()
        XCTAssertTrue(hooked.canSnooze)
        hooked.snoozeLanded()
        XCTAssertEqual(snoozed, ["/usr/local/go/bin/go"])
        XCTAssertFalse(hooked.canSnooze, "one snooze at a time")
        finish?("snoozes.json could not be read")
        XCTAssertEqual(hooked.snoozeNote, "snoozes.json could not be read")
        XCTAssertTrue(hooked.canSnooze)
        XCTAssertNotNil(hooked.landedThing, "it spun again")
    }

    func testReduceMotionLandsAtOnce() throws {
        let built = try model(reduceMotion: true)
        built.spinWheel()
        XCTAssertFalse(built.isSpinning)
        // Roll 0 lands on the first slot, which the first rule makes the blocking expert row.
        XCTAssertEqual(built.landedThing?.path, "/usr/local/go/bin/go")
        XCTAssertTrue(pending.isEmpty, "no timer for a spin that never moved")
    }

    func testASpinCanBeSkippedToWhereItWasGoing() throws {
        let built = try model(reduceMotion: false)
        built.spinWheel()
        XCTAssertTrue(built.isSpinning)
        XCTAssertNil(built.landedThing)
        built.skip()
        XCTAssertFalse(built.isSpinning)
        XCTAssertEqual(built.landedThing?.path, "/usr/local/go/bin/go")
        // The timer that would have ended it finds it already ended.
        pending.forEach { $0() }
        XCTAssertEqual(built.landedThing?.path, "/usr/local/go/bin/go")
    }

    func testASpinEndsByItself() throws {
        let built = try model(reduceMotion: false)
        built.spinWheel()
        pending.removeFirst()()
        XCTAssertFalse(built.isSpinning)
        XCTAssertNotNil(built.landedThing)
    }

    func testRespinningIsAlwaysAllowed() throws {
        let built = try model(reduceMotion: true)
        built.spinWheel()
        built.spinWheel()
        XCTAssertNotNil(built.landedThing)
    }

    func testAnUnchangedReportDoesNotMoveTheLanding() throws {
        let built = try model(reduceMotion: true, roll: 0.99)
        built.spinWheel()
        let landed = built.landedThing?.id
        built.selectedEntry = 0
        built.reloadIfChanged()
        XCTAssertEqual(built.landedThing?.id, landed)
    }

    func testTheCopyButtonCopiesTheSelectedEntrysCommand() throws {
        var copied: [String] = []
        var withCredential: [Bool] = []
        let built = try model(reduceMotion: true, copied: {
            copied.append($0)
            withCredential.append($1)
        })
        built.spinWheel()
        built.copyCommand()
        XCTAssertEqual(copied, ["autopkg run Go.install"])
        XCTAssertEqual(withCredential, [false], "no credential in it, so plain text")
    }

    func testAnUnreadableReportSaysSoAndLandsNowhere() throws {
        let built = try model(report: Data("{".utf8), reduceMotion: true)
        built.spinWheel()
        XCTAssertEqual(built.load, .unreadable)
        XCTAssertNil(built.landedThing)
        XCTAssertTrue(built.headerText.contains("could not be read"))
    }

    func testTheSnoozeHookIsOffUntilSnoozeIsBuilt() throws {
        let built = try model(reduceMotion: true)
        built.spinWheel()
        XCTAssertFalse(built.canSnooze)
    }

    func testTheStatusMenuOpensTheWheelUncounted() {
        let target = NSObject()
        let item = AppDelegate.sideQuestsMenuItem(target: target)
        XCTAssertEqual(item.title, "Side Quests…")
        XCTAssertEqual(item.action, #selector(AppDelegate.openSideQuests))
        XCTAssertTrue(item.target === target)
    }
}

/// A light switched off puts none of its findings on the wheel, whatever the report on disk lists.
@MainActor
final class SideQuestsLightOffTests: XCTestCase {
    func testTheGitLightOffTakesItsFindingsOffTheWheel() throws {
        var lightsOff: Set<String> = ["git"]
        var environment = SideQuestsModel.Environment()
        environment.readReport = { SideQuestFixtures.reportData(SideQuestFixtures.mixed) }
        environment.loadRanking = { nil }
        environment.lightsOff = { lightsOff }
        environment.walkthroughDocument = { nil }
        let model = SideQuestsModel(environment: environment)
        model.reload()
        let categories = Set(model.slots.flatMap { $0.thing.entries.map(\.finding.category) })
        XCTAssertFalse(categories.contains("git-repos"), "\(categories)")
        XCTAssertFalse(categories.contains("pre-commit"), "\(categories)")
        XCTAssertTrue(categories.contains("unused-apps"), "\(categories)")
        // Switched back on, the same bytes put them back.
        lightsOff = []
        model.reloadIfChanged()
        let back = Set(model.slots.flatMap { $0.thing.entries.map(\.finding.category) })
        XCTAssertTrue(back.contains("git-repos"), "\(back)")
    }
}
