import AppKit

/// Where a walkthrough is in the bundled Help book, and the popover's *Open in Help* link to it.
///
/// `tools/help_book.py` writes one page per `**Walkthrough key:**`, at `walkthroughs/<key>.html`,
/// anchored by the key itself, and indexes the anchors with hiutil. So the key is the anchor and
/// nothing here maps one to the other by hand; `tests/test_help_book.py` holds the book name and
/// the page path to the generator's. The popover keeps the row's own path and command; the Help
/// page has placeholders instead, and room for links and images the popover does not.
enum HelpBook {
    /// The book's `CFBundleIdentifier`, which the app's Info.plist names in `CFBundleHelpBookName`
    /// and `openHelpAnchor(_:inBook:)` takes: `help_book.BOOK_IDENTIFIER`.
    static let bookName = "com.github.arubdesu.downtimer.help"
    /// `help_book.WALKTHROUGH_DIRECTORY`.
    static let walkthroughDirectory = "walkthroughs"
    static let openTitle = localized("Open in Help")

    /// The anchor that opens `key`'s page, or nil for a key the generator refuses to write a page
    /// for: it takes only lowercase letters, digits and hyphens, not starting with a hyphen.
    static func anchor(forWalkthrough key: String) -> String? {
        guard let first = key.unicodeScalars.first, first != "-",
              key.unicodeScalars.allSatisfy({ allowed.contains($0) })
        else { return nil }
        return key
    }

    /// The page inside the book's localized folder, for the same keys `anchor` accepts.
    static func page(forWalkthrough key: String) -> String? {
        anchor(forWalkthrough: key).map { "\(walkthroughDirectory)/\($0).html#\($0)" }
    }

    /// Opens `anchor` in Help Viewer. The default target of the popover's link.
    static func openInHelpViewer(anchor: String, book: String) {
        NSHelpManager.shared.openHelpAnchor(anchor, inBook: book)
    }

    private static let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyz0123456789-")

    /// The walkthrough popover's content: the selectable text, and under it the *Open in Help*
    /// link when `key` has a page. `open` receives the anchor and the book name; the default is
    /// Help Viewer, and a test passes its own, because opening Help Viewer from a test is not one.
    @MainActor
    static func popoverContent(
        text: NSAttributedString, key: String,
        open: @escaping (String, String) -> Void = openInHelpViewer
    ) -> NSView {
        let textView = NSTextView(frame: NSRect(x: 0, y: 0, width: 560, height: 440))
        textView.isEditable = false
        textView.isSelectable = true
        textView.drawsBackground = false
        textView.textContainerInset = NSSize(width: 12, height: 12)
        textView.textStorage?.setAttributedString(text)
        textView.setAccessibilityLabel(localized("Walkthrough"))
        textView.autoresizingMask = [.width]
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.documentView = textView
        scroll.translatesAutoresizingMaskIntoConstraints = false
        let container = PopoverContent(frame: NSRect(x: 0, y: 0, width: 560, height: 472))
        container.addSubview(scroll)
        var constraints = [
            scroll.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            scroll.topAnchor.constraint(equalTo: container.topAnchor),
        ]
        if let anchor = anchor(forWalkthrough: key) {
            let link = LinkTarget { open(anchor, bookName) }
            let button = NSButton(title: openTitle, target: link, action: #selector(LinkTarget.fire))
            button.bezelStyle = .inline
            button.controlSize = .small
            button.toolTip = localized("Open this walkthrough's page in Help Viewer")
            button.setAccessibilityLabel(localized("Open this walkthrough in Help"))
            button.translatesAutoresizingMaskIntoConstraints = false
            container.addSubview(button)
            // `NSButton.target` is weak, so the container holds the target for the button's life.
            container.link = link
            constraints += [
                button.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -12),
                button.topAnchor.constraint(equalTo: scroll.bottomAnchor, constant: 6),
                button.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -8),
            ]
        } else {
            constraints.append(scroll.bottomAnchor.constraint(equalTo: container.bottomAnchor))
        }
        NSLayoutConstraint.activate(constraints)
        return container
    }

    /// The popover's root view, which keeps the link's target alive.
    final class PopoverContent: NSView {
        var link: LinkTarget?
    }

    /// The link's action, as a closure an `NSButton` can send to.
    final class LinkTarget: NSObject {
        private let action: () -> Void
        init(_ action: @escaping () -> Void) { self.action = action }
        @objc func fire() { action() }
    }
}
