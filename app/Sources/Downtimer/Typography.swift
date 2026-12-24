import AppKit

/// Semantic text styles, so no view hard-codes a point size.
///
/// Every label in this app used to pass a literal `size:` — 10, 11, 12 — which has two problems.
/// The sizes were below the platform's own conventions, so the windows read as cramped next to
/// any system UI; and a literal ignores the text size a person has chosen in accessibility
/// settings, which is the whole reason the semantic APIs exist.
///
/// `preferredFont(forTextStyle:)` scales with that setting. The monospaced variants cannot use it
/// directly — there is no monospaced text style — so they derive their size from the matching
/// style instead, which keeps a command line and the prose beside it visually the same weight of
/// text rather than drifting apart.
enum Typography {
    /// Section headings inside a window.
    static var heading: NSFont { .preferredFont(forTextStyle: .headline) }
    /// Ordinary window text. 13pt at the default setting: the macOS control size.
    static var body: NSFont { .preferredFont(forTextStyle: .body) }
    /// Secondary text — captions, provenance, notes.
    static var secondary: NSFont { .preferredFont(forTextStyle: .subheadline) }
    /// Column headers and other small emphasis.
    static var columnHeader: NSFont {
        .systemFont(ofSize: NSFont.smallSystemFontSize, weight: .semibold)
    }

    /// Paths, commands, identifiers — anything where character alignment matters.
    static var mono: NSFont { monospaced(matching: body) }
    /// Monospaced at the secondary size, for detail rows under a heading.
    static var monoSecondary: NSFont { monospaced(matching: secondary) }

    private static func monospaced(matching font: NSFont) -> NSFont {
        .monospacedSystemFont(ofSize: font.pointSize, weight: .regular)
    }

    /// Menu item text that stays legible on the translucent material behind a menubar menu.
    ///
    /// Liquid Glass renders menu backgrounds as a light-diffusing material, and AppKit's default
    /// disabled-item color is a *system* gray that composites against it — which is why every
    /// informational row in this menu read as washed out. Disabled here means "not clickable",
    /// not "less important": these rows are the entire content of the menu.
    ///
    /// So informational rows are drawn with explicit opaque ink at regular weight. Bold is the
    /// wrong reach for this, and worth saying because it is the obvious one: emboldening
    /// low-contrast text thickens the strokes without fixing the contrast ratio, and a menu of
    /// bold rows has no emphasis left for the rows that need it. `bold` is kept for the one row
    /// that needs it: a finding that fails its light, among the optional ones beside it.
    static func menuItem(
        _ text: String, secondary: Bool = false, bold: Bool = false
    ) -> NSAttributedString {
        let regular = NSFont.menuFont(ofSize: 0)
        return NSAttributedString(
            string: text,
            attributes: [
                .font: bold ? NSFont.boldSystemFont(ofSize: regular.pointSize) : regular,
                .foregroundColor: secondary ? NSColor.secondaryLabelColor : NSColor.labelColor,
            ]
        )
    }

    /// A menu row whose leading verdict glyph is tinted, and whose text is not.
    ///
    /// The glyph already says pass or fail by its shape, so the color is reinforcement — which
    /// is why it is applied to the marker alone. Tinting the label too would make the row read
    /// as a colored entry rather than as a verdict beside a name, and would fight the menu's
    /// own selection highlight.
    static func menuVerdict(marker: String, text: String, tint: NSColor) -> NSAttributedString {
        // Two runs rather than one plus a range. `marker.count` is a grapheme count and an
        // NSRange wants UTF-16 units; they agree for the geometric shapes used here and would
        // stop agreeing the moment somebody passed an emoji, splitting it.
        let row = NSMutableAttributedString(string: marker, attributes: [
            .font: NSFont.menuFont(ofSize: 0),
            .foregroundColor: tint,
        ])
        row.append(NSAttributedString(string: "  " + text, attributes: [
            .font: NSFont.menuFont(ofSize: 0),
            .foregroundColor: NSColor.labelColor,
        ]))
        return row
    }

    /// Monospaced detail rows inside a submenu, at the same opaque ink.
    static func menuDetail(_ text: String) -> NSAttributedString {
        NSAttributedString(
            string: text,
            attributes: [
                .font: NSFont.monospacedSystemFont(
                    ofSize: NSFont.smallSystemFontSize, weight: .regular
                ),
                .foregroundColor: NSColor.labelColor,
            ]
        )
    }

    /// Table row height that actually fits `body` with the platform's usual breathing room,
    /// rather than the 22pt that clipped descenders once the font grew.
    static var rowHeight: CGFloat { ceil(body.boundingRectForFont.height) + 10 }
}
