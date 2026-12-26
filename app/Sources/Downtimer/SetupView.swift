import AppKit
import SwiftUI

/// Settings → Setup, drawn by SwiftUI inside the AppKit window's tab. Everything it does lives
/// in `SetupModel`; this file only says how it reads.
struct SetupView: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        ScrollView(.vertical) {
            content
                .padding(.horizontal, 20)
                .padding(.vertical, 18)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// The scrolled body, separate so a test can measure how it wraps without the scroll view.
    @ViewBuilder var content: some View {
        VStack(alignment: .leading, spacing: 12) {
            heading("Setup")
            note(summary)
            VStack(alignment: .leading, spacing: 6) {
                ForEach(model.steps, id: \.milestone) { step in
                    stepRow(step)
                }
            }
            if !model.status.isEmpty {
                Text(model.status).font(Font(Typography.secondary)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Divider()
            DisclosureGroup(isExpanded: $model.advancedExpanded) {
                advanced.padding(.top, 8)
            } label: {
                Text(localized("Advanced")).font(Font(Typography.heading)).bold()
                    .accessibilityLabel(localized("Advanced settings"))
            }
        }
    }

    private var summary: String {
        let missing = model.missingSteps
        guard missing > 0 else {
            return "Every tool the lights you have turned on need is where the daemon looks for "
                + "it. The daemon's preflight on the Dependencies tab still checks each one's "
                + "signature and version."
        }
        return localized("""
            \(missing) tools to add. Until then the menubar shows a triangle between the two \
            squares, and each light checks only what it can without them. Paths are set on the \
            Dependencies tab.
            """)
    }

    /// One step: its line, and while it is missing what adding it unlocks and its button, or
    /// the earlier steps its command waits on. Not private, so a test can measure one row.
    func stepRow(_ step: SetupSteps.Row) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text((step.isPresent ? "present  " : "missing  ") + step.line)
                .font(Font(Typography.mono))
                .fixedSize(horizontal: false, vertical: true)
            if !step.isPresent {
                stepDetails(step).padding(.leading, 28)
            }
        }
    }

    /// What adding the step unlocks, how its pkg installs, then its buttons, a disabled one for
    /// a command that waits, and the earlier steps it waits on.
    private func stepDetails(_ step: SetupSteps.Row) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(step.hint).font(Font(Typography.secondary))
                .foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if !step.notes.isEmpty {
                Text(step.notes.joined(separator: " ")).font(Font(Typography.secondary))
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            // compactMap: the disabled action, when there is one, after the enabled ones. Two
            // commands share the title Copy Command, so each action is its own identity.
            ForEach(step.actions + [step.waitingAction].compactMap { $0 }, id: \.self) { action in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Button(model.performed == action ? action.doneTitle : action.title) {
                        model.perform(step, action: action)
                    }
                    .fixedSize()
                    .disabled(action == step.waitingAction)
                    if case .copyCommand(let command) = action {
                        Text(command).font(Font(Typography.mono)).textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if case .openPage(let url) = action {
                        Text(url.absoluteString).font(Font(Typography.mono))
                            .textSelection(.enabled)
                    }
                }
            }
            if !step.waitingOn.isEmpty {
                Text(SetupSteps.waitingText(step.waitingOn)).font(Font(Typography.secondary))
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// In the menubar's order: the Apple light's osquery, the Git light, then AutoPkg for the
    /// third-party light, which is the hardest of the three to configure.
    @ViewBuilder var advanced: some View {
        VStack(alignment: .leading, spacing: 14) {
            subheading("osquery and the macadmins extension — Apple light")
            note("With both present, the Apple light compares this Mac with SOFA's release feed. "
                + "Their paths are on the Dependencies tab; nothing else needs setting.")
            Divider()
            subheading("Git light")
            gitSection
            Divider()
            subheading("AutoPkg — third-party light")
            note("AutoPkg checks apps against their recipes. It is the hardest of the three to set "
                + "up: recipe repositories, overrides and the recipe map are AutoPkg's own "
                + "configuration, and downtimer's AutoPkg settings are on the All Settings tab. "
                + "Its path is on the Dependencies tab.")
            Divider()
            subheading("Footprint")
            footprintToggle
            Divider()
            subheading("Essentials settings")
            note("One switch that fixes a chosen set of settings in place and leaves this Mac's "
                + "own facts, such as tool paths, open. Kept as the EssentialsSettings preference.")
            EssentialsSwitch(model: model.essentials)
        }
    }

    @ViewBuilder private var gitSection: some View {
        Toggle(isOn: Binding(get: { model.gitEnabled }, set: { model.setGitEnabled($0) })) {
            Text(localized("Check Git repositories")).font(Font(Typography.body))
        }
        .disabled(model.gitManaged)
        .accessibilityLabel(localized("Turn on the Git light"))
        note("Adds the middle square: uncommitted and unpushed work, and repositories behind "
            + "their remotes. Off by default, because it needs the Command Line Tools and is for "
            + "people who keep repositories. It asks each remote over SSH or HTTPS, which may "
            + "need a key." + (model.gitManaged ? " Managed by a configuration profile." : ""))
        if model.gitEnabled {
            rootsEditor
            sshMultiplexToggle
        }
    }

    /// `FootprintMenuEnabled`: the status menu's *Footprint* submenu, off by default.
    /// Not private, so the layout check can measure its note wrapping.
    var footprintToggle: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: Binding(
                get: { model.footprintMenu }, set: { model.setFootprintMenu($0) }
            )) {
                Text(localized("Show a Footprint menu in the status menu (FootprintMenuEnabled)"))
                    .font(Font(Typography.body))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .disabled(model.footprintMenuManaged)
            note(SetupModel.footprintHelp
                + (model.footprintMenuManaged ? " Managed by a configuration profile." : ""))
        }
    }

    /// `GitSSHMultiplex`: disabled, and saying so, while a configuration profile sets it.
    /// Not private, so the layout check can measure its help text wrapping.
    var sshMultiplexToggle: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: Binding(
                get: { model.sshMultiplex }, set: { model.setSSHMultiplex($0) }
            )) {
                Text(localized("Share one SSH login per host during a check (GitSSHMultiplex)"))
                    .font(Font(Typography.body))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .disabled(model.sshMultiplexManaged)
            .help(model.sshMultiplexManaged
                ? "Set by a managed profile" : SetupModel.sshMultiplexHelp)
            note(SetupModel.sshMultiplexHelp
                + (model.sshMultiplexManaged ? " Managed by a configuration profile." : ""))
        }
    }

    /// One row per location: its position, the whole path wrapping rather than truncating, and
    /// a button to remove it. Rows rather than a table, so a long path is read whole
    /// and a long list scrolls with the tab.
    private var rootsEditor: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(localized("Where repositories live (GitRoots)")).font(
                Font(Typography.columnHeader)
            ).fontWeight(.semibold)
            ForEach(Array(model.roots.enumerated()), id: \.offset) { index, entry in
                rootRow(index: index, entry: entry)
            }
            HStack(spacing: 10) {
                Button(localized("Add Location…")) { model.addRoot() }
                    .disabled(model.rootsManaged)
                Button(localized("Reset to Default")) { model.resetRoots() }
                    .disabled(!model.canResetRoots)
            }
            .fixedSize()
            Text(localized("From: \(model.rootsSource)")).font(Font(Typography.secondary))
                .foregroundColor(.secondary)
        }
    }

    /// Not private, so the layout check can measure one row: a long path must wrap whole.
    func rootRow(index: Int, entry: String) -> some View {
        let path = SetupModel.displayPath(entry)
        let found = model.rootExists(entry)
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(path).font(Font(Typography.mono)).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                // A note, as the light's details say it: the light passes over a missing folder.
                if !found {
                    Text(localized("Not found on this Mac, so the Git light skips it"))
                        .font(Font(Typography.secondary)).foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            // No reordering: the order only decides which root's repos the light's details list
            // first, which is not worth a control.
            Button { model.removeRoot(at: index) } label: { Image(systemName: "minus") }
                .disabled(model.rootsManaged)
                .accessibilityLabel(localized("Remove \(path)"))
                .fixedSize()
        }
    }

    private func heading(_ text: String) -> some View {
        Text(text).font(Font(Typography.heading)).bold()
    }

    private func subheading(_ text: String) -> some View {
        Text(text).font(Font(Typography.body)).bold().fixedSize(horizontal: false, vertical: true)
    }

    private func note(_ text: String) -> some View {
        Text(text).font(Font(Typography.body)).foregroundColor(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}
