import AppKit
import XCTest

@testable import Downtimer

/// The status menu's setup bar: five milestones, a Git notch outside them, hatched for what was
/// never measured, and a caption naming the next step with the last run's count.
@MainActor
final class SetupProgressTests: XCTestCase {
    /// The bar's milestones in order, the Command Line Tools as nil because no tool name fills it.
    private let barTools: [String?] = [
        nil, "autopkg", "managed_python3", "osqueryi", "macadmins_extension",
    ]
    private var probedTools: [String] { barTools.compactMap { $0 } }

    /// A probe where `present` names the tools found, with the Command Line Tools' git as given.
    private func probe(
        present: Set<String>, commandLineTools: Bool?, wouldAdd: ToolProbe.WouldAdd = [:]
    ) -> ToolProbe.Result {
        // A map from each non-Git tool to a finding, present or missing as `present` says.
        let findings = ToolProbe.tools.filter { $0.requiredBy != "git" }.map { tool in
            ToolProbe.Finding(
                tool: tool, path: tool.defaultPath,
                presence: present.contains(tool.name)
                    ? .present(version: nil) : .missing(reason: "not found")
            )
        }
        return ToolProbe.Result(
            findings: findings, commandLineToolsGit: commandLineTools, wouldAdd: wouldAdd
        )
    }

    func testBeforeTheFirstProbeEverySegmentIsHatchedNotEmpty() {
        let state = SetupProgress.state(probe: .unprobed, gitEnabled: false, gitHasRun: false)
        XCTAssertEqual(state.segments, Array(repeating: .unmeasured, count: 5))
        XCTAssertEqual(state.caption, "Setup not checked yet")
        XCTAssertFalse(state.isComplete, "unknown is not finished")
    }

    /// Every combination of the five milestones: each segment follows its own tool, the count is
    /// the filled ones, the caption names the first one missing, and only all five complete it.
    func testEveryMilestoneCombination() {
        let nextWords = ["Command Line Tools", "AutoPkg", "MacAdmins Python", "osquery",
                         "the macadmins extension"]
        for mask in 0..<32 {
            let filled = (0..<5).map { mask & (1 << $0) != 0 }
            // compactMap: the names of the probed tools this combination has.
            let present = Set(barTools.enumerated().compactMap { filled[$0.offset] ? $0.element : nil })
            let state = SetupProgress.state(
                probe: probe(present: present, commandLineTools: filled[0]),
                gitEnabled: false, gitHasRun: false
            )
            XCTAssertEqual(state.segments, filled.map { $0 ? .filled : .empty }, "mask \(mask)")
            let count = filled.filter { $0 }.count
            XCTAssertEqual(state.isComplete, count == 5, "mask \(mask)")
            XCTAssertTrue(state.caption.hasPrefix("\(count) of 5"), state.caption)
            if let next = filled.firstIndex(of: false) {
                XCTAssertTrue(
                    state.caption.contains("Next: \(nextWords[next]),"),
                    "mask \(mask): \(state.caption)"
                )
            } else {
                XCTAssertEqual(state.caption, "5 of 5")
            }
        }
    }

    func testTheCaptionUsesTheMeasuredCountAndItsWordingWithoutOne() {
        let three = Set(["managed_python3", "osqueryi", "macadmins_extension"])
        let counted = SetupProgress.state(
            probe: probe(present: three, commandLineTools: true,
                         wouldAdd: ["autopkg": ["apps": 12, "cli_tools": 21]]),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(counted.caption, "4 of 5 · Next: AutoPkg, to check 12 more apps")
        let unknown = SetupProgress.state(
            probe: probe(present: three, commandLineTools: true, wouldAdd: ["autopkg": [:]]),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(unknown.caption, "4 of 5 · Next: AutoPkg, to check apps against their recipes")
        let tools = SetupProgress.state(
            probe: probe(present: three, commandLineTools: false, wouldAdd: ["autopkg": [:]]),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(tools.caption, "3 of 5 · Next: Command Line Tools, whose git AutoPkg's "
            + "recipe repos and the Git light need", "the Command Line Tools come first")
        let osquery = SetupProgress.state(
            probe: probe(present: ["managed_python3", "autopkg"], commandLineTools: true,
                         wouldAdd: ["osqueryi": ["apps": 52]]),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(osquery.caption, "3 of 5 · Next: osquery, to read when 52 apps were last used")
    }

    func testAMilestoneNotMeasuredIsHatchedAndNeverNamedAsNext() {
        let state = SetupProgress.state(
            probe: probe(present: Set(probedTools), commandLineTools: nil),
            gitEnabled: false, gitHasRun: false
        )
        XCTAssertEqual(state.segments[0], .unmeasured, "the Command Line Tools are first")
        XCTAssertEqual(state.caption, "4 of 5 · the rest not checked yet")
        XCTAssertFalse(state.isComplete)
    }

    /// The notch never counts: all five filled is complete with it outlined, and it fills only
    /// once the Git light is on and has run.
    func testTheGitNotchIsOutsideTheCount() {
        let all = probe(present: Set(probedTools), commandLineTools: true)
        let off = SetupProgress.state(probe: all, gitEnabled: false, gitHasRun: true)
        XCTAssertTrue(off.isComplete)
        XCTAssertFalse(off.gitNotchFilled)
        XCTAssertFalse(SetupProgress.state(probe: all, gitEnabled: true, gitHasRun: false).gitNotchFilled)
        XCTAssertTrue(SetupProgress.state(probe: all, gitEnabled: true, gitHasRun: true).gitNotchFilled)
        XCTAssertNil(AppDelegate.setupBarMenuItem(off), "the bar leaves the menu when complete")
    }

    func testTheGitLightHasRunOnlyWithAVerdict() throws {
        func status(_ git: String) throws -> Status {
            let json = """
            {"schema":1,"generated_utc":"2026-12-15T00:00:00Z","duration_seconds":1,
             "all_pass":true,"lights":[\(git)]}
            """
            return try JSONDecoder().decode(Status.self, from: Data(json.utf8))
        }
        let ran = """
        {"key":"git","label":"Git","passed":true,"summary":"s","details":[],
         "checked_utc":"2026-12-15T00:00:00Z"}
        """
        XCTAssertTrue(AppDelegate.gitHasRun(try status(ran)))
        XCTAssertFalse(AppDelegate.gitHasRun(try status(
            ran.replacingOccurrences(of: "\"passed\":true", with: "\"passed\":true,\"off\":true")
        )))
        XCTAssertFalse(AppDelegate.gitHasRun(try status("")))
        XCTAssertFalse(AppDelegate.gitHasRun(nil))
    }

    /// Drawn, not only modeled: a filled segment is solid, an empty one is an outline with a
    /// bare middle, and a hatched one has ink in its middle that a filled one outweighs.
    func testTheThreeSegmentStatesDrawDifferently() {
        let size = NSSize(width: 260, height: SetupProgress.barHeight)
        let state = SetupProgress.State(
            segments: [.filled, .empty, .unmeasured, .empty, .empty],
            gitNotchFilled: false, caption: ""
        )
        let image = SetupProgress.image(for: state, size: size)
        let rects = SetupProgress.layout(width: size.width).segments
        func middle(_ index: Int) -> Int {
            SetupIndicatorTests.opaquePixels(of: image, in: rects[index].insetBy(dx: 3, dy: 2))
        }
        XCTAssertEqual(middle(1), 0, "an empty segment is an outline")
        XCTAssertGreaterThan(middle(2), 0, "a hatched segment has ink inside")
        XCTAssertGreaterThan(middle(0), middle(2), "filled outweighs hatched")
    }

    /// The menu row fits the menu's width and wraps a long caption onto more lines rather than
    /// widening the menu or clipping it.
    func testTheMenuRowFitsAndItsCaptionWraps() throws {
        let long = SetupProgress.State(
            segments: [.filled, .empty, .empty, .empty, .empty], gitNotchFilled: false,
            caption: "1 of 5 · Next: osquery, to read when 52 apps were last used, and more words"
        )
        let short = SetupProgress.State(
            segments: long.segments, gitNotchFilled: false, caption: "1 of 5"
        )
        let item = try XCTUnwrap(AppDelegate.setupBarMenuItem(long))
        let view = try XCTUnwrap(item.view)
        view.layoutSubtreeIfNeeded()
        XCTAssertEqual(view.fittingSize.width, SetupProgress.menuWidth, accuracy: 0.5)
        let caption = try XCTUnwrap(view.subviews.compactMap { $0 as? NSTextField }.first)
        XCTAssertTrue(view.bounds.contains(caption.frame), "\(caption.frame) in \(view.bounds)")
        let shortView = SetupProgress.menuView(for: short)
        XCTAssertGreaterThan(
            view.fittingSize.height, shortView.fittingSize.height, "the long caption wraps"
        )
        XCTAssertEqual(view.accessibilityLabel(), "Setup progress: \(long.caption)")
    }

    /// With the Git light off the Command Line Tools are their own row in the Setup submenu, and
    /// with it on the `git` finding already says so, once.
    func testTheSetupRowNamesTheCommandLineToolsOnce() throws {
        let toolsOnly = probe(present: Set(probedTools), commandLineTools: false)
        let row = try XCTUnwrap(AppDelegate.setupMenuItem(probe: toolsOnly, target: nil))
        XCTAssertTrue(row.attributedTitle?.string.contains("1 tool to add") ?? false)
        let titles = row.submenu?.items.map { $0.attributedTitle?.string ?? $0.title } ?? []
        XCTAssertEqual(titles.filter { $0.contains("Command Line Tools") }.count, 1, "\(titles)")
        XCTAssertNil(AppDelegate.setupMenuItem(
            probe: probe(present: Set(probedTools), commandLineTools: true), target: nil
        ))
        let gitTool = try XCTUnwrap(ToolProbe.tools.first { $0.name == "git" })
        let withGit = ToolProbe.Result(
            findings: toolsOnly.findings + [ToolProbe.Finding(
                tool: gitTool, path: gitTool.defaultPath,
                presence: .missing(reason: "the Command Line Tools are not installed")
            )],
            commandLineToolsGit: false
        )
        let gitRow = try XCTUnwrap(AppDelegate.setupMenuItem(probe: withGit, target: nil))
        XCTAssertTrue(gitRow.attributedTitle?.string.contains("1 tool to add") ?? false)
    }

    /// status.json's `coverage` is where the counts come from: only kinds a run counted, merged
    /// per tool across lights, and nothing at all from a status.json written before the key.
    func testTheCountsAreOnlyWhatARunCounted() throws {
        let json = """
        {"schema":1,"generated_utc":"2026-12-15T00:00:00Z","duration_seconds":1,"all_pass":true,
         "lights":[
          {"key":"apple","label":"Apple","passed":true,"summary":"s","details":[],
           "coverage":[{"tool":"osqueryi","would_add_count":null,"would_add_detail":{}}]},
          {"key":"thirdparty","label":"Third-party","passed":true,"summary":"s","details":[],
           "coverage":[
            {"tool":"autopkg","would_add_count":null,"would_add_detail":{"apps":12,"cli_tools":21}},
            {"tool":"osqueryi","would_add_count":52,"would_add_detail":{"apps":52}}]},
          {"key":"git","label":"Git","passed":true,"summary":"s","details":[]}]}
        """
        let status = try JSONDecoder().decode(Status.self, from: Data(json.utf8))
        let counts = ToolProbe.wouldAdd(from: status)
        XCTAssertEqual(counts["autopkg"], ["apps": 12, "cli_tools": 21])
        XCTAssertNil(counts["autopkg"]?["packages"], "an uncounted kind stays absent")
        XCTAssertEqual(counts["osqueryi"], ["apps": 52])
        XCTAssertEqual(ToolProbe.wouldAdd(from: nil), [:])
    }
}
