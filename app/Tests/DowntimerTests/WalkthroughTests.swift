import XCTest
@testable import Downtimer

/// The (i) button's text: one task's section of the tasks document, with the row's values in it.
final class WalkthroughTests: XCTestCase {
    private let fixture = """
    # Common downtime tasks

    ## Tasks

    ### 18. Remove a duplicate copy

    - **Command:** `rm <copy>`
    - **Walkthrough key:** `remove-shadowed-copy`
    - **Walkthrough:**

      1. Move it aside:

         ```bash
         mv <path> <path>.removed
         ```

    ### 19. Migrate a reference checkout

    - **Walkthrough key:** `shallow-clone-swap`
    - **Walkthrough:**

      1. <command>

    ## I'm the problem, it's me

    Not a task.
    """

    func testTheSectionRunsFromItsHeadingToTheNextAtTheSameLevel() throws {
        let section = try XCTUnwrap(Walkthrough.section(key: "remove-shadowed-copy", in: fixture))
        XCTAssertTrue(section.hasPrefix("### 18. Remove a duplicate copy"))
        XCTAssertTrue(section.contains("mv <path> <path>.removed"))
        XCTAssertFalse(section.contains("### 19."), "stops at the next task")
    }

    func testTheLastTaskStopsAtAHigherHeading() throws {
        let section = try XCTUnwrap(Walkthrough.section(key: "shallow-clone-swap", in: fixture))
        XCTAssertFalse(section.contains("I'm the problem"))
    }

    func testAnUnknownOrEmptyKeyFindsNothing() {
        XCTAssertNil(Walkthrough.section(key: "no-such-task", in: fixture))
        XCTAssertNil(Walkthrough.section(key: "", in: fixture))
    }

    func testAKeyMentionedInProseIsNotAKeyLine() {
        let prose = "### 1. Task\n\nSee `shallow-clone-swap` for the swap.\n"
        XCTAssertNil(Walkthrough.section(key: "shallow-clone-swap", in: prose))
    }

    func testThePlaceholdersTakeTheRowsValuesQuotedForTheShell() {
        let filled = Walkthrough.filled(
            "mv <path> <path>.removed && echo <name> && <command>",
            path: "/Users/me/Documents/GitHub/my repo", command: "git status"
        )
        XCTAssertEqual(
            filled,
            "mv '/Users/me/Documents/GitHub/my repo' '/Users/me/Documents/GitHub/my repo'.removed"
                + " && echo 'my repo' && git status"
        )
    }

    func testAPlainPathIsLeftReadableAndASubstitutionIsInert() {
        XCTAssertEqual(Walkthrough.shellQuoted("/usr/local/bin/rg"), "/usr/local/bin/rg")
        XCTAssertEqual(Walkthrough.shellQuoted("/tmp/$(touch x)"), "'/tmp/$(touch x)'")
        XCTAssertEqual(Walkthrough.shellQuoted("it's"), "'it'\\''s'")
    }

    /// zsh expands a word that starts with `~` as a home directory and one that starts with `=`
    /// as a command's path (`=ls` is `/bin/ls`), and an unknown name aborts the line. Inside a
    /// word both are literal, so only the first character forces quotes.
    func testALeadingTildeOrEqualsIsQuoted() {
        XCTAssertEqual(Walkthrough.shellQuoted("~root"), "'~root'")
        XCTAssertEqual(Walkthrough.shellQuoted("=ls"), "'=ls'")
        XCTAssertEqual(Walkthrough.shellQuoted("a~b=c"), "a~b=c")
        XCTAssertEqual(
            Walkthrough.filled("echo <name>", path: "/Users/me/~backup", command: ""),
            "echo '~backup'"
        )
    }

    func testAValueTheRowLacksLeavesItsPlaceholder() {
        XCTAssertEqual(Walkthrough.filled("<path> <command>", path: "", command: ""),
                       "<path> <command>")
    }

    func testReadableDropsFencesAndKeepsTheCommands() {
        let text = Walkthrough.readable("1. Run:\n\n   ```bash\n   git status\n   ```\n")
        XCTAssertFalse(text.contains("```"))
        XCTAssertTrue(text.contains("git status"))
    }

    func testTheRepositoryDocumentCarriesTheSwapWalkthrough() throws {
        // The document build.sh bundles, read from the checkout: every key a row names is
        // checked on the daemon side by test_walkthroughs.py; this proves the parser agrees
        // with the real file's layout.
        let document = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("docs/common-downtime-tasks.md")
        let text = try String(contentsOf: document, encoding: .utf8)
        let section = try XCTUnwrap(Walkthrough.section(key: "shallow-clone-swap", in: text))
        XCTAssertTrue(section.contains("mv <path> <path>.full"))
        XCTAssertTrue(section.contains("mv <path>.shallow <path>"))
    }

    func testADisabledButtonSaysWhy() {
        XCTAssertTrue(Walkthrough.unavailableReason(key: "", documentLoaded: true)
            .contains("Run any check"))
        XCTAssertTrue(Walkthrough.unavailableReason(key: "x", documentLoaded: false)
            .contains("rebuild"))
        XCTAssertTrue(Walkthrough.unavailableReason(key: "shallow-clone-swap", documentLoaded: true)
            .contains("shallow-clone-swap"))
    }
}
