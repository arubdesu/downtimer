import AppKit
import SwiftUI

/// Settings → Repositories, drawn by SwiftUI inside the AppKit window's tab.
///
/// The intro, the two topic switches, a sortable table of every repo the git light walked (or
/// those the switches leave), and under it the selected
/// repo's local work and the two commands to look at it and to delete it. Everything it does
/// lives in `RepositoriesModel`; this file only says how it reads. `Text` wraps to the width it
/// is offered, so the width-tracking label and the `.fill` stack the AppKit version needed to
/// keep a command from laying out a character wide have no counterpart here.
struct RepositoriesView: View {
    @ObservedObject var model: RepositoriesModel

    /// One width for both command titles, so the two commands start in the same column.
    static let commandTitleWidth: CGFloat = 130

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            if model.load.message == nil {
                unsafeForEveryRepo
                table
                Detail(model: model)
                    .padding(.top, 2)
            } else {
                Spacer(minLength: 0)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    /// The intro and the notice line, separate so a test can measure how they wrap.
    var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            prose(model.intro, color: .secondary)
            let notice = model.noticeLines
            if !notice.isEmpty {
                prose(notice.joined(separator: "\n"), color: .primary)
            }
        }
    }

    private var table: some View {
        ScrollViewReader { proxy in
            Table(
                model.listings,
                selection: Binding(get: { model.selectedID }, set: { model.select($0) }),
                sortOrder: Binding(get: { model.sortOrder }, set: { model.sort(by: $0) })
            ) {
                // Narrow and centered: a checkbox is 14pt, and its title is the only text.
                TableColumn(RepositoryColumn.check.title,
                            sortUsing: RepositoryComparator(column: .check)) { listing in
                    checkBox(listing.row).frame(maxWidth: .infinity, alignment: .center)
                }
                .width(min: 40, ideal: RepositoryColumn.check.width, max: 70)
                TableColumn(RepositoryColumn.unsafe.title,
                            sortUsing: RepositoryComparator(column: .unsafe)) { listing in
                    unsafeBox(listing.row).frame(maxWidth: .infinity, alignment: .center)
                }
                .width(min: 40, ideal: RepositoryColumn.unsafe.width, max: 70)
                TableColumn(RepositoryColumn.toolchain.title,
                            sortUsing: RepositoryComparator(column: .toolchain)) { listing in
                    toolchainBox(listing.row).frame(maxWidth: .infinity, alignment: .center)
                }
                .width(min: 40, ideal: RepositoryColumn.toolchain.width, max: 70)
                TableColumn(RepositoryColumn.name.title,
                            sortUsing: RepositoryComparator(column: .name)) { listing in
                    cell(listing.row.name)
                }
                .width(min: 60, ideal: RepositoryColumn.name.width, max: 900)
                TableColumn(RepositoryColumn.location.title,
                            sortUsing: RepositoryComparator(column: .location)) { listing in
                    // The middle is what goes: the leading `~/` and the trailing folder are the
                    // parts that tell two locations apart.
                    locationCell(listing.row)
                }
                .width(min: 60, ideal: RepositoryColumn.location.width, max: 900)
                TableColumn(RepositoryColumn.state.title,
                            sortUsing: RepositoryComparator(column: .state)) { listing in
                    cell(listing.row.state)
                }
                .width(min: 60, ideal: RepositoryColumn.state.width, max: 900)
                TableColumn(RepositoryColumn.upstream.title,
                            sortUsing: RepositoryComparator(column: .upstream)) { listing in
                    // Clipped hard: the remote's host and owner lead, and the tooltip and the
                    // detail pane carry the whole URL, so this column gives its width away first.
                    cell(listing.row.upstream, color: .secondary).help(listing.row.upstream)
                }
                .width(min: 50, ideal: RepositoryColumn.upstream.width, max: 900)
                TableColumn(RepositoryColumn.localWork.title,
                            sortUsing: RepositoryComparator(column: .localWork)) { listing in
                    // Dimmed only when the daemon measured nothing local. Unknown is not
                    // dimmed: it is the cell that most needs reading before anything is deleted.
                    cell(listing.row.localWork,
                         color: listing.row.localWork == "none" ? .secondary : .primary)
                }
                .width(min: 60, ideal: RepositoryColumn.localWork.width, max: 900)
            }
            .tableStyle(.inset(alternatesRowBackgrounds: true))
            // No floor of its own: the table is the one flexible view, so a short window shortens
            // it before any wrapped text above or below is cut. `tableFloor` is what the window's
            // minimum size leaves it, which the layout check holds.
            .frame(minHeight: 0)
            .onChange(of: model.scrollTarget) { target in
                if let target {
                    proxy.scrollTo(target.id)
                }
            }
        }
    }

    /// What the table is left at the window's minimum size: about three rows under its header.
    static let tableFloor: CGFloat = 100

    private func checkBox(_ row: RepositoryRow) -> some View {
        Toggle("", isOn: Binding(
            get: { row.checked }, set: { model.setChecking($0, for: row.path) }
        ))
        .labelsHidden()
        .toggleStyle(.checkbox)
        .disabled(!row.canToggle)
        .help(model.checkHelp(for: row))
        .accessibilityLabel(localized("Check \(row.name)"))
    }

    private func unsafeBox(_ row: RepositoryRow) -> some View {
        Toggle("", isOn: Binding(
            get: { row.unsafe }, set: { model.setUnsafe($0, for: row.path) }
        ))
        .labelsHidden()
        .toggleStyle(.checkbox)
        .disabled(!row.canToggleUnsafe)
        .help(model.unsafeHelp(for: row))
        .accessibilityLabel(localized("YOLO \(row.name)"))
    }

    private func toolchainBox(_ row: RepositoryRow) -> some View {
        Toggle("", isOn: Binding(
            get: { row.toolchain }, set: { model.setToolchain($0, for: row.path) }
        ))
        .labelsHidden()
        .toggleStyle(.checkbox)
        .disabled(!row.canToggleToolchain)
        .help(model.toolchainHelp(for: row))
        .accessibilityLabel(localized("Check pre-commit and Terraform tools of \(row.name)"))
    }

    /// The *Pre-commit* and *Terraform* switches, over the YOLO control's line at its trailing
    /// edge. How many rows they leave is a notice line.
    var topicSwitches: some View {
        HStack(spacing: 10) {
            ForEach(RepoTopic.allCases, id: \.self) { topic in
                Toggle(topic.title, isOn: Binding(
                    get: { model.topics.contains(topic) },
                    set: { model.setTopic(topic, on: $0) }
                ))
                .toggleStyle(.switch).controlSize(.mini).font(Font(Typography.secondary))
                .fixedSize()
                .help(topic == .preCommit
                    ? localized("Show only repositories with a .pre-commit-config.yaml at the top")
                    : localized("Show only repositories with a .terraform.lock.hcl in them"))
            }
        }
    }

    /// A location opens: a click shows the checkout in Finder, an Option-click opens Terminal in
    /// it. Drawn as the plain secondary text it was, so the table reads the same.
    static let locationHelpSuffix = "Click to show in Finder; Option-click to open in Terminal."

    private func locationCell(_ row: RepositoryRow) -> some View {
        Button {
            model.openLocation(row.path, inTerminal: NSEvent.modifierFlags.contains(.option))
        } label: {
            // The middle is what goes: the leading `~/` and the trailing folder are the parts
            // that tell two locations apart.
            cell(row.location, color: .secondary).truncationMode(.middle)
                .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(row.path.isEmpty)
        .help(row.path.isEmpty ? row.location : row.path + "\n" + Self.locationHelpSuffix)
        .accessibilityHint(localized("Shows it in Finder; with Option, opens Terminal in it"))
    }

    /// The *YOLO* column's select-all, directly over the table. SwiftUI's `TableColumn` takes
    /// only `Text` for its header, so neither a control nor a tooltip can sit in the header
    /// itself; this box is the header control, with the column's explanation as its tooltip and
    /// what it risks written beside it, linked to Git's own security note.
    static let unsafeForEveryRepoTitle = "YOLO mode for every repository"

    private var unsafeForEveryRepo: some View {
        VStack(alignment: .leading, spacing: 2) {
            // The switches sit over the control's line as an overlay, as the sidebar's light
            // switches do, so the taller switch costs the table no height.
            HStack(alignment: .center, spacing: 12) {
                MixedCheckbox(
                    title: Self.unsafeForEveryRepoTitle, state: model.allUnsafe,
                    enabled: model.canToggleAllUnsafe,
                    help: model.helpersManaged
                        ? "Set by a managed profile"
                        : model.helpersFixed
                            ? RepositoriesModel.yoloFixedNote : RepositoriesModel.unsafeExplanation,
                    action: { model.setAllUnsafe($0) }
                )
                .fixedSize()
                Spacer(minLength: 0)
            }
            .overlay(alignment: .trailing) { topicSwitches }
            yoloWarning
        }
    }

    /// What YOLO mode risks, and Git's own page on it. Separate so a test can measure its wrap.
    var yoloWarning: some View {
        (Text(verbatim: RepositoriesModel.yoloWarning + " ")
            + Text(.init("[\(localized("Git's security note"))](\(RepositoriesModel.yoloSecurityURL.absoluteString))")))
            .font(Font(Typography.secondary)).foregroundColor(.secondary)
            .lineLimit(4).fixedSize(horizontal: false, vertical: true)
    }

    /// Single line inside a cell: a cell is a column's width, and the tooltip or the detail
    /// pane contains the rest.
    private func cell(_ text: String, color: Color = .primary) -> some View {
        Text(text).font(Font(Typography.body)).foregroundColor(color)
            .lineLimit(1).truncationMode(.tail)
    }

    /// The selected repo, or the prompt when there is none. A view of its own, observing the
    /// model, so a test can measure how its commands wrap before and after a repo is selected.
    struct Detail: View {
        @ObservedObject var model: RepositoriesModel

        var body: some View {
            RepositoriesView(model: model).detailContent
        }
    }

    @ViewBuilder fileprivate var detailContent: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let detail = model.detail {
                Text(detail.heading).font(Font(Typography.body)).fontWeight(.semibold)
                    .lineLimit(4).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                let lines = detail.lines.joined(separator: "\n")
                prose(lines, color: .primary, limit: 6).help(lines)
                // No command, no row: the daemon sends none when there is nothing local to look
                // at, and a title over "None offered" would name a look that is not there to take.
                if let label = detail.statusLabel {
                    commandRow(title: label, command: detail.statusCommand, copying: .status)
                }
                commandRow(
                    title: localized("Remove from disk"), command: detail.removalCommand,
                    copying: .removal
                )
                Text(localized("""
                    Deletes the checkout and everything in it. Ignored files are not checked, so \
                    anything git ignores here is not counted in Local work above.
                    """))
                    .font(Font(Typography.secondary)).foregroundColor(.secondary)
                    .lineLimit(4).fixedSize(horizontal: false, vertical: true)
            } else {
                prose("Select a repository to see what is local to it, and the commands to look "
                    + "at it before removing it.", color: .secondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// One labeled command: its title, the command in selectable monospace, and *Copy*.
    ///
    /// The command is the one flexible view in the row, so it takes the width the title and the
    /// button leave and wraps inside it; the title wraps too, because the status title is the
    /// daemon's prose and "See the commits no remote has" is wider than the column.
    func commandRow(
        title: String, command: String?, copying: RepositoriesModel.Command
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(title).font(Font(Typography.body)).fontWeight(.semibold)
                .frame(width: Self.commandTitleWidth, alignment: .leading)
                .fixedSize(horizontal: false, vertical: true)
            // The command exactly as the record spells it, or a plain absence with no button: a
            // copy button over a command this app made up would be a second quoting rule.
            Group {
                if let command {
                    Text(command).font(Font(Typography.mono)).textSelection(.enabled)
                        .help(command)
                } else {
                    Text(localized("None offered for this repo.")).font(Font(Typography.body))
                        .foregroundColor(.secondary)
                }
            }
            .lineLimit(3)
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
            if command != nil {
                Button(model.copied == copying ? localized("Copied") : localized("Copy")) {
                    model.copy(copying)
                }
                    .fixedSize()
            }
        }
    }

    private func prose(_ text: String, color: Color, limit: Int = 4) -> some View {
        Text(text).font(Font(Typography.body)).foregroundColor(color)
            .lineLimit(limit).textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// A checkbox that draws a mixed state, which SwiftUI's `Toggle` does only by writing every
/// source it summarizes one at a time; the header control has to write its list once.
///
/// A click from on goes off, and from off or mixed goes on, as a header checkbox does. The
/// button's own state is put back from `state` on every update, so it never shows a value the
/// model refused.
struct MixedCheckbox: NSViewRepresentable {
    let title: String
    /// nil is mixed.
    let state: Bool?
    let enabled: Bool
    let help: String
    let action: (Bool) -> Void

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSButton {
        let button = NSButton(
            checkboxWithTitle: title, target: context.coordinator,
            action: #selector(Coordinator.clicked(_:))
        )
        button.allowsMixedState = true
        button.font = Typography.body
        return button
    }

    func updateNSView(_ button: NSButton, context: Context) {
        context.coordinator.state = state
        context.coordinator.action = action
        button.title = title
        button.isEnabled = enabled
        button.toolTip = help
        button.state = Self.controlState(state)
    }

    static func controlState(_ state: Bool?) -> NSControl.StateValue {
        guard let state else { return .mixed }
        return state ? .on : .off
    }

    @MainActor
    final class Coordinator: NSObject {
        var state: Bool?
        var action: (Bool) -> Void = { _ in }

        @objc func clicked(_ sender: NSButton) {
            let target = state != true
            // AppKit has already advanced the button; the model's answer is what it shows.
            sender.state = MixedCheckbox.controlState(state)
            action(target)
        }
    }
}
