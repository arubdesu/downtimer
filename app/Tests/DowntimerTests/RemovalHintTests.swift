import AppKit
import XCTest
@testable import Downtimer

/// The pane's *Or remove it:* label and remove-command well: the alternative to a row's command,
/// shown de-emphasized under it for a row the daemon composed a removal for, and absent from
/// every other row; and the copy button's title, which names the update beside a removal.
/// Built offscreen through `contentView(showing:)` and `land(on:)`, as `MenuLandingTests` is.
@MainActor
final class RemovalHintTests: XCTestCase {
    private static let packerTitle = "1 command-line tool(s) behind upstream, with a recipe "
        + "that installs"
    private static let removeCommand = "sudo rm /usr/local/bin/packer && sudo pkgutil "
        + "--forget com.hashicorp.Packer"
    private static let removeNote = "Removes the binary and forgets its receipt."
    private static let otherTitle = "2 App Store app(s) behind the store"

    private static func report() -> ResolutionReport {
        let json = """
        {"schema":1,"generated_utc":"2026-12-14T00:00:00Z","checked":[],"verifications":[],
         "resolutions":[
          {"category":"cli-tools","title":"\(packerTitle)","detail":"","count":1,"command":"",
           "command_note":"","spends_credentials":false,"privileged":false,"tier":2,
           "light":"thirdparty","blocks_light":true,
           "items":[{"name":"packer 1.15.0 -> 1.16.3","path":"/usr/local/bin/packer",
                     "command":"autopkg make-override Packer.install",
                     "remove_command":"\(removeCommand)","remove_note":"\(removeNote)"}]},
          {"category":"mac-app-store","title":"\(otherTitle)","detail":"","count":2,
           "command":"open macappstore://showUpdatesPage","command_note":"",
           "spends_credentials":false,"privileged":false,"tier":2,"light":"thirdparty",
           "blocks_light":true,
           "items":[{"name":"Pages","path":"/Applications/Pages.app","command":""},
                    {"name":"Keynote","path":"/Applications/Keynote.app","command":""}]}]}
        """
        // A fixture that does not decode is a broken test, not a case to handle.
        return try! JSONDecoder().decode(ResolutionReport.self, from: Data(json.utf8))
    }

    /// Every visible label's and text view's text, depth first.
    private func shownTexts(in root: NSView) -> [String] {
        guard !root.isHidden else { return [] }
        let own = (root as? NSTextField)?.stringValue ?? (root as? NSTextView)?.string
        return [own].compactMap { $0 } + root.subviews.flatMap { shownTexts(in: $0) }
    }

    func testAFindingWhoseItemHasARemovalShowsTheHintUnderItsCommand() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        XCTAssertTrue(window.land(on: .finding(category: "cli-tools", title: Self.packerTitle)))
        let shown = shownTexts(in: content)
        XCTAssertTrue(shown.contains("Or remove it: " + Self.removeNote), "\(shown)")
        XCTAssertTrue(shown.contains("$ " + Self.removeCommand), "\(shown)")
        // The main command is still the update, not the removal.
        XCTAssertTrue(shown.contains("$ autopkg make-override Packer.install"), "\(shown)")
    }

    func testARowWithoutARemovalShowsNoHint() {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        XCTAssertTrue(window.land(on: .finding(category: "mac-app-store", title: Self.otherTitle)))
        let shown = shownTexts(in: content)
        XCTAssertFalse(shown.contains { $0.contains("Or remove it") }, "\(shown)")
        // And it goes away again after a row that had one.
        XCTAssertTrue(window.land(on: .finding(category: "cli-tools", title: Self.packerTitle)))
        XCTAssertTrue(window.land(on: .finding(category: "mac-app-store", title: Self.otherTitle)))
        XCTAssertFalse(shownTexts(in: content).contains { $0.contains("Or remove it") })
    }

    func testTheHintIsAbsentWithoutACommand() throws {
        XCTAssertNil(ResolutionWindow.removalHint(for: nil))
        XCTAssertNil(ResolutionWindow.removalHint(for: (command: "", note: "munki enforces it")))
        let hint = try XCTUnwrap(
            ResolutionWindow.removalHint(for: (command: Self.removeCommand, note: Self.removeNote))
        )
        XCTAssertEqual(hint.label, "Or remove it: " + Self.removeNote)
        XCTAssertEqual(hint.command, "$ " + Self.removeCommand)
        XCTAssertEqual(
            ResolutionWindow.removalHint(for: (command: "rm x", note: ""))?.label, "Or remove it:"
        )
    }

    /// Secondary ink, an italic label and a monospaced well, so it reads as an option rather
    /// than the remedy, in semantic colors that follow dark mode and Increase Contrast.
    func testTheLabelIsItalicAndTheWellMonospacedAndSecondary() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        XCTAssertTrue(window.land(on: .finding(category: "cli-tools", title: Self.packerTitle)))
        let views = LayoutTests.descendants(of: content)
        let label = try XCTUnwrap(views.compactMap { $0 as? NSTextField }.first {
            $0.stringValue.hasPrefix("Or remove it:")
        })
        XCTAssertEqual(label.textColor, .secondaryLabelColor)
        XCTAssertTrue(label.font?.fontDescriptor.symbolicTraits.contains(.italic) == true)
        let well = try XCTUnwrap(views.compactMap { $0 as? TextWell }.first)
        XCTAssertFalse(well.textView.isEditable)
        XCTAssertTrue(well.textView.isSelectable)
        let storage = try XCTUnwrap(well.textView.textStorage)
        let font = storage.attribute(.font, at: 0, effectiveRange: nil) as? NSFont
        XCTAssertTrue(font?.fontDescriptor.symbolicTraits.contains(.monoSpace) == true)
        XCTAssertEqual(
            storage.attribute(.foregroundColor, at: 0, effectiveRange: nil) as? NSColor,
            .secondaryLabelColor
        )
    }

    /// Hundreds of paths stay a few lines tall and scroll, and a row without a removal gives the
    /// pane back every point the well took.
    func testTheWellIsCappedAndCollapsesWithoutARemoval() throws {
        let well = TextWell(maximumLines: 4, font: Typography.mono, color: .secondaryLabelColor)
        well.setFrameSize(NSSize(width: 400, height: 200))
        well.layoutSubtreeIfNeeded()
        well.string = "$ " + LayoutFixtures.longRemoveCommand
        well.layoutSubtreeIfNeeded()
        XCTAssertEqual(well.intrinsicContentSize.height, well.height(showingLines: 4), accuracy: 1)
        well.string = "$ rm x"
        XCTAssertEqual(well.intrinsicContentSize.height, well.height(showingLines: 1), accuracy: 1)

        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        let width = ResolutionWindowMetrics.minimumContentWidth
        content.setFrameSize(NSSize(width: width, height: 600))
        let shown = try XCTUnwrap(LayoutTests.descendants(of: content).compactMap {
            $0 as? TextWell
        }.first)
        XCTAssertTrue(window.land(on: .finding(category: "cli-tools", title: Self.packerTitle)))
        content.layoutSubtreeIfNeeded()
        XCTAssertFalse(shown.isHidden)
        XCTAssertGreaterThanOrEqual(shown.frame.height, shown.height(showingLines: 1) - 0.5)
        // Off it again, the well hidden and every point given back, its 2pt bezel included.
        XCTAssertTrue(window.land(on: .finding(category: "mac-app-store", title: Self.otherTitle)))
        content.layoutSubtreeIfNeeded()
        XCTAssertTrue(shown.isHidden)
        XCTAssertEqual(shown.frame.height, 0)
    }

    /// *Copy Update Command* only where *Copy Remove Command(s)* can sit beside it: a main
    /// command and a removal. Everything else is *Copy Command*.
    func testTheCopyButtonNamesTheUpdateOnlyBesideARemoval() {
        let removal = (command: Self.removeCommand, note: Self.removeNote)
        XCTAssertEqual(
            CopyCommandButton.title(command: "autopkg run Packer.install", removal: removal),
            CopyCommandButton.updateTitle
        )
        XCTAssertEqual(CopyCommandButton.updateTitle, "Copy Update Command")
        XCTAssertEqual(
            CopyCommandButton.title(command: "autopkg run Packer.install", removal: nil),
            CopyCommandButton.plainTitle
        )
        XCTAssertEqual(
            CopyCommandButton.title(command: "autopkg run x", removal: (command: "", note: "n")),
            CopyCommandButton.plainTitle
        )
        // No main command: the button is disabled and has no update to name.
        XCTAssertEqual(
            CopyCommandButton.title(command: "", removal: removal), CopyCommandButton.plainTitle
        )
        // And the window shows it, on the row and off it again.
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        func copyTitle() -> String? {
            LayoutTests.descendants(of: content).compactMap { $0 as? NSButton }
                .first { $0.action == NSSelectorFromString("copyCommand") }?.title
        }
        XCTAssertTrue(window.land(on: .finding(category: "cli-tools", title: Self.packerTitle)))
        XCTAssertEqual(copyTitle(), "Copy Update Command")
        XCTAssertTrue(window.land(on: .finding(category: "mac-app-store", title: Self.otherTitle)))
        XCTAssertEqual(copyTitle(), "Copy Command")
    }

    /// A cooling update's item carries `command_label` `install early`, decoded and named on the
    /// copy button, so the command reads as installing early rather than as closing a gap.
    func testACoolingItemsCommandIsLabeledInstallEarly() throws {
        let json = #"{"name": "ChatGPT 1.2", "path": "/Applications/ChatGPT.app", "#
            + #""command": "autopkg run --pkg /k/ChatGPT.dmg local.install.ChatGPT", "#
            + #""command_label": "install early"}"#
        let decoded = try JSONDecoder().decode(ResolutionItem.self, from: Data(json.utf8))
        XCTAssertEqual(decoded.commandLabel, "install early")
        XCTAssertEqual(
            CopyCommandButton.title(command: decoded.command, removal: nil, label: decoded.commandLabel),
            "Copy Install Early"
        )
        XCTAssertEqual(
            CopyCommandButton.title(command: "", removal: nil, label: decoded.commandLabel),
            CopyCommandButton.plainTitle, "no command, nothing to install early"
        )
        let plain = try JSONDecoder().decode(
            ResolutionItem.self, from: Data(#"{"name": "a", "path": "", "command": "x"}"#.utf8)
        )
        XCTAssertNil(plain.commandLabel)
    }
    /// Selecting pane text to copy it by hand must not change how it is drawn. A selectable
    /// `NSTextField` is selected through a field editor, which takes only the cell's own font and
    /// color unless `allowsEditingTextAttributes` is set: the old italic hint turned upright and
    /// proportional on the click. Driven through the cell's `select(withFrame:…)`, the call a
    /// click makes, with an editor of its own, so no window and no `NSApp` are involved.
    func testSelectingPaneTextKeepsItsFontsAndInk() throws {
        let window = ResolutionWindow(config: { AppConfig() }, preferences: LayoutPreferences())
        let content = window.contentView(showing: Self.report())
        XCTAssertTrue(window.land(on: .finding(category: "cli-tools", title: Self.packerTitle)))
        window.showRecheckOutcome(RecheckLine(headline: "Re-checked at 14:07", note: "still open",
                                              tone: .open))
        var checked = 0
        for view in LayoutTests.descendants(of: content) where !view.isHiddenOrHasHiddenAncestor {
            if let field = view as? NSTextField, field.isSelectable, !field.stringValue.isEmpty,
               let cell = field.cell {
                let shown = field.attributedStringValue
                let editor = cell.setUpFieldEditorAttributes(NSTextView())
                cell.select(withFrame: field.bounds, in: field, editor: editor, delegate: nil,
                            start: 0, length: shown.length)
                let edited = try XCTUnwrap((editor as? NSTextView)?.textStorage)
                assertSameLook(shown, edited, String(field.stringValue.prefix(40)))
                cell.endEditing(editor)
                checked += 1
            }
            if let text = view as? NSTextView, !text.string.isEmpty,
               let storage = text.textStorage {
                let shown = NSAttributedString(attributedString: storage)
                text.setSelectedRange(NSRange(location: 0, length: storage.length))
                assertSameLook(shown, storage, String(text.string.prefix(40)))
                checked += 1
            }
        }
        // The header, the finding's title, its command, the remove label, the well and the
        // outcome: none skipped silently.
        XCTAssertGreaterThanOrEqual(checked, 6)
    }

    private func assertSameLook(
        _ shown: NSAttributedString, _ edited: NSAttributedString, _ name: String
    ) {
        XCTAssertEqual(shown.string, edited.string, name)
        let whole = NSRange(location: 0, length: min(shown.length, edited.length))
        shown.enumerateAttributes(in: whole) { attributes, range, _ in
            let after = edited.attributes(at: range.location, effectiveRange: nil)
            XCTAssertEqual(
                (attributes[.font] as? NSFont)?.fontName, (after[.font] as? NSFont)?.fontName,
                "\(name) at \(range.location): font"
            )
            if let ink = attributes[.foregroundColor] as? NSColor {
                XCTAssertEqual(ink, after[.foregroundColor] as? NSColor,
                               "\(name) at \(range.location): color")
            }
        }
    }
}
