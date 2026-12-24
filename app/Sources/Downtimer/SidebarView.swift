import AppKit
import SwiftUI

/// The Resolution window's category column, drawn by SwiftUI inside the AppKit window.
///
/// Only the column: the outline beside it stays AppKit. `ResolutionWindow.buildSidebar` puts
/// this in an `NSHostingView` that is the document view of an `NSScrollView`, because the
/// overlay scroller is forced there and SwiftUI's `ScrollView` on macOS 13 cannot force it - a
/// legacy scroller would take 15pt from a column whose categories are exactly its width. Everything
/// the column decides lives in `SidebarModel`; this file only says how it reads.
struct SidebarView: View {
    @ObservedObject var model: SidebarModel

    var body: some View {
        content
    }

    /// The column at the width it is offered, separate so a test can measure it.
    var content: some View {
        // Section labels and categories share one stack, so each gap is the same 4pt.
        VStack(alignment: .leading, spacing: 4) {
            // The lights, then *Snoozed*, then *Requirements*: what was put off and what
            // downtimer needs sort to the bottom and have no switch, so they stay in view.
            ForEach(model.lightSections) { section in
                sectionContent(section)
            }
            if let group = model.snoozed {
                Text(SnoozedGroup.label)
                    .font(Font(NSFont.menuFont(ofSize: 0)))
                    .foregroundColor(Color(nsColor: .secondaryLabelColor))
                    .lineLimit(1)
                    .accessibilityAddTraits(.isHeader)
                snoozedButton(group)
            }
            ForEach(model.requirementSections) { section in
                sectionContent(section)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        // The overlay scroller's lane, so it never covers a category's trailing edge.
        .padding(.trailing, ResolutionWindowMetrics.sidebarScrollerGutter)
    }

    /// One section: its label, with the light's switch, then its categories and fold line.
    @ViewBuilder
    private func sectionContent(_ section: SidebarSection) -> some View {
        sectionLabel(section)
        ForEach(section.rows) { pill in
            button(pill)
        }
        // Last in the section: its light's categories no row can ever block, behind
        // the section's own fold line. A light with none drawn has no fold line.
        if !section.folded.isEmpty {
            foldLine(section)
            if model.foldIsOpen(section.light) {
                ForEach(section.folded) { pill in
                    button(pill)
                }
            }
        }
    }

    /// A section label, and for a light the switch that shows or hides it (T48). Off, the label
    /// reads "Apple · hidden" with a crossed-out eye, dimmed, beside a switch that is off, so a
    /// filtered column is never mistaken for a quiet one.
    func sectionLabel(_ section: SidebarSection) -> some View {
        HStack(spacing: 4) {
            if section.isHidden {
                Image(systemName: "eye.slash")
                    .font(.system(size: 10, weight: .semibold))
                    .accessibilityHidden(true)
            }
            Text(SidebarModel.sectionTitle(section))
                .font(Font(NSFont.menuFont(ofSize: 0)))
                .lineLimit(1)
                .truncationMode(.tail)
                .accessibilityAddTraits(.isHeader)
            Spacer(minLength: 0)
        }
        .foregroundColor(Color(
            nsColor: section.isHidden ? .tertiaryLabelColor : .secondaryLabelColor
        ))
        // An overlay, so the switch neither sets the row's height nor pushes back on the
        // column's width: the label is a line of text with the switch at its trailing edge.
        .overlay(alignment: .trailing) {
            if section.hasSwitch {
                lightSwitch(section)
            }
        }
    }

    /// A light's switch, separate so a test can add its width to the label's.
    func lightSwitch(_ section: SidebarSection) -> some View {
        Toggle(SidebarModel.switchAccessibilityLabel(section), isOn: Binding(
            get: { model.isShown(section.light) },
            set: { model.setShown(section.light, $0) }
        ))
        .toggleStyle(.switch)
        .controlSize(.mini)
        .labelsHidden()
        .disabled(model.switchesAreManaged)
        .help(section.isHidden
            ? "Show \(section.label)'s categories here and its heading in the outline"
            : "Hide \(section.label)'s categories here and its heading in the outline")
        .accessibilityLabel(SidebarModel.switchAccessibilityLabel(section))
    }

    /// The *Snoozed* group's one button (T47): the count and the nearest end on its face, every
    /// end's exact date and time, local, on hover.
    private func snoozedButton(_ group: SnoozedGroup) -> some View {
        Button {
            model.selectSnoozed()
        } label: {
            snoozedLabel(group)
                .padding(.horizontal, 6)
                .frame(
                    maxWidth: .infinity,
                    minHeight: ResolutionWindowMetrics.sidebarRowHeight,
                    maxHeight: ResolutionWindowMetrics.sidebarRowHeight
                )
                .background(SidebarPillBackground(
                    fill: SidebarVerdict.snoozed(group.entries.count).fill(palette: model.palette),
                    stroke: nil, outline: .none
                ))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(group.exactEnds)
        .accessibilityLabel("\(SnoozedGroup.label), \(group.summary())")
    }

    /// The group's two lines, separate so a test can measure that neither truncates.
    func snoozedLabel(_ group: SnoozedGroup, now: Date = Date()) -> some View {
        HStack(spacing: 4) {
            VStack(alignment: .leading, spacing: 0) {
                Text(SnoozedGroup.label)
                    .font(Font(NSFont.menuFont(ofSize: 0)))
                    .foregroundColor(Color(nsColor: .labelColor))
                Text(model.snoozedLine(group, now: now))
                    .font(Font(NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)))
                    .foregroundColor(Color(nsColor: SidebarVerdict.snoozed(0).tint))
            }
            .lineLimit(1)
            .truncationMode(.tail)
            Spacer(minLength: 0)
        }
    }

    /// A section's fold: a disclosure triangle, the line's words and a count line, the whole of
    /// it one click that opens or closes this light's fold only.
    func foldLine(_ section: SidebarSection) -> some View {
        Button {
            model.toggleFold(section.light)
        } label: {
            foldLabel(section)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(SidebarModel.foldSummary(section.folded))
        .accessibilityLabel(model.foldAccessibilityLabel(section))
        .accessibilityAddTraits(.isHeader)
    }

    /// The fold line's glyphs, before the button: the triangle, the label and the counts.
    /// Separate so a test can measure that neither of its lines wraps or truncates.
    func foldLabel(_ section: SidebarSection) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
            Image(systemName: model.foldIsOpen(section.light) ? "chevron.down" : "chevron.right")
                .font(.system(size: 9, weight: .semibold))
                .frame(width: Self.foldChevronWidth)
            VStack(alignment: .leading, spacing: 0) {
                Text(SidebarModel.foldLabel(count: section.folded.count))
                    .font(Font(Self.foldLabelFont))
                Text(SidebarModel.foldSummary(section.folded))
                    .font(Font(NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)))
            }
            .lineLimit(1)
            .truncationMode(.tail)
            Spacer(minLength: 0)
        }
        .foregroundColor(Color(nsColor: .secondaryLabelColor))
    }

    /// The triangle's column, and the font of the fold line's words, which a test measures the
    /// words against so they fit the column untruncated.
    static let foldChevronWidth: CGFloat = 10
    static let foldLabelFont = NSFont.menuFont(ofSize: 0)

    /// The icon and the two lines on a category, before the category's fixed height is applied, so a
    /// test can see whether a line wraps rather than only whether the row grew.
    func label(_ pill: SidebarPill) -> some View {
        HStack(spacing: 4) {
            if let icon = SidebarIcons.icon(for: pill.category) {
                Image(nsImage: icon)
                    .resizable()
                    .frame(width: SidebarIcons.side, height: SidebarIcons.side)
            }
            // Left-aligned, never centered: a centered two-line title makes the column look
            // ragged and puts the count somewhere different on every row.
            VStack(alignment: .leading, spacing: 0) {
                Text(pill.category.label)
                    .font(Font(pill.verdict.isEmphasized
                        ? NSFont.boldSystemFont(ofSize: NSFont.systemFontSize)
                        : NSFont.menuFont(ofSize: 0)))
                    .foregroundColor(Color(
                        nsColor: pill.isUnexamined ? .tertiaryLabelColor : .labelColor
                    ))
                Text(model.summaryLine(for: pill))
                    .font(Font(NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)))
                    .foregroundColor(Color(nsColor: pill.verdict.tint))
            }
            // One line each, truncated: a wrapped label is what made the rows different
            // heights, which read as broken rather than as emphasis.
            .lineLimit(1)
            .truncationMode(.tail)
            Spacer(minLength: 0)
        }
    }

    private func button(_ pill: SidebarPill) -> some View {
        Button {
            model.select(pill)
        } label: {
            label(pill)
                // Inset so the label never sits on the outline.
                .padding(.horizontal, 6)
                .frame(
                    maxWidth: .infinity,
                    minHeight: ResolutionWindowMetrics.sidebarRowHeight,
                    maxHeight: ResolutionWindowMetrics.sidebarRowHeight
                )
                .background(SidebarPillBackground(
                    fill: pill.verdict.fill(palette: model.palette),
                    stroke: pill.verdict.stroke(palette: model.palette),
                    outline: pill.verdict.outline
                ))
                // The whole category takes the click, not only the glyphs drawn on it.
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(pill.toolTip)
        .accessibilityLabel(pill.accessibilityLabel)
    }
}

/// The category behind one sidebar row: a tinted fill and an outline whose shape is the verdict.
///
/// The colors stay `NSColor` and are wrapped at draw time, because a dynamic system color then
/// resolves against the view's appearance and follows a light/dark change; a color resolved
/// once into a fixed value would not.
struct SidebarPillBackground: View {
    let fill: NSColor
    let stroke: NSColor?
    let outline: SidebarOutline
    static let radius: CGFloat = 6
    static let strokeWidth: CGFloat = 1.5

    var body: some View {
        // Inset by half the stroke so the outline lands inside the bounds instead of being
        // clipped in half by them - the same reason the menubar icon insets its ring.
        let shape = RoundedRectangle(cornerRadius: Self.radius).inset(by: Self.strokeWidth / 2)
        shape.fill(Color(nsColor: fill)).overlay {
            if let stroke {
                shape.stroke(
                    Color(nsColor: stroke),
                    style: StrokeStyle(lineWidth: Self.strokeWidth, dash: outline.dashPattern ?? [])
                )
            }
        }
    }
}
