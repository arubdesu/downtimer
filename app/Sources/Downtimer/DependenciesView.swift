import AppKit
import SwiftUI

/// Settings → Dependencies, drawn by SwiftUI inside the AppKit window's tab.
///
/// SwiftUI because the tab is a document of prose and two small tables, which is what it lays
/// out without help: `Text` wraps to the width it is offered, so the width-tracking label the
/// AppKit version needed has no counterpart here. Everything it does lives in
/// `DependenciesModel`; this file only says how it reads.
struct DependenciesView: View {
    @ObservedObject var model: DependenciesModel
    @FocusState private var focused: String?
    @State private var showingWalkthrough = false

    private static let columnTitles = ["Dependency", "Minimum", "Found", "Trust", "State"]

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
            heading("Dependencies")
            if let manifest = model.manifest {
                note("Versions and paths below are the ones the daemon enforced on this machine. "
                    + "Minimum is the accepted floor; Found is what is installed.")
                dependencyGrid(manifest.tools)
                Divider()
                heading("Tool paths")
                note("Point the daemon at a different copy of any of these. Saving re-runs the "
                    + "dependency preflight, so the verdict above updates in place - including "
                    + "the reason when a path is refused. Reset clears the preference and falls "
                    + "back to the default path.")
                pathEditor(manifest.tools)
                Divider()
                heading("nvm download mirror")
                note("nvm's own NVM_NODEJS_ORG_MIRROR, kept as the NvmNodejsOrgMirror "
                    + "preference. Set, node is compared with the newest release this mirror's "
                    + "index lists for this Mac, and the update handed over downloads from it. "
                    + "Empty, the variable from your login shell is used, and with neither nvm "
                    + "downloads from nodejs.org. A value is saved only after the daemon fetches "
                    + "its index; it may include a read token, so it is shown redacted.")
                NodeMirrorEditor(model: model.mirror)
                Divider()
                heading("Where settings come from")
                settingsGrid(manifest)
                Text("Everything other than a tool path, the nvm mirror or a switch on the Setup tab is "
                    + "set with the preference key "
                    + "shown above, e.g.\n"
                    + "  defaults write \(manifest.preferencesDomain) IconOrientation "
                    + "-string vertical\n"
                    + "config.json in the support folder is a lower-precedence layer for "
                    + "settings somebody wants in git; this domain outranks it, and nothing "
                    + "here writes it. A value forced by a configuration profile outranks both "
                    + "and shows as managed below.")
                    .font(Font(Typography.mono))
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Divider()
                footer
            } else if let message = model.load.message {
                note(message)
            }
        }
    }

    private func heading(_ text: String) -> some View {
        Text(text).font(Font(Typography.heading)).bold()
    }

    private func note(_ text: String, font: NSFont = Typography.body) -> some View {
        Text(text).font(Font(font)).foregroundColor(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func dependencyGrid(_ tools: [DependencyTool]) -> some View {
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 6) {
            GridRow {
                ForEach(Self.columnTitles, id: \.self) { title in
                    Text(title).font(Font(Typography.columnHeader)).fontWeight(.semibold)
                }
            }
            ForEach(tools, id: \.preferenceKey) { tool in
                GridRow {
                    Text(tool.name).font(Font(Typography.mono))
                    Text(tool.minimumDisplay).font(Font(Typography.mono))
                    Text(tool.foundDisplay).font(Font(Typography.mono))
                    Text(tool.trustDisplay)
                        .foregroundColor(tool.signaturePinned ? .primary : Color(nsColor: .systemOrange))
                    verdict(tool)
                }
                .fixedSize()
                // Second line per tool: where it resolved from and how to move it. Indented,
                // dimmed and spanning the row so the grid still scans as five columns, and free
                // to wrap: it is the widest thing in the tab and must not set its width.
                GridRow {
                    Text(detailLine(tool))
                        .font(Font(Typography.monoSecondary))
                        .foregroundColor(.secondary)
                        .padding(.leading, 28)
                        .fixedSize(horizontal: false, vertical: true)
                        .gridCellColumns(5)
                }
                if let reminder = model.recipeRepoReminder(for: tool) {
                    GridRow {
                        Text(reminder).font(Font(Typography.secondary))
                            .foregroundColor(.secondary).textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.leading, 28).gridCellColumns(5)
                    }
                }
                if let advice = model.shimAdvice(for: tool) {
                    GridRow {
                        shimAdvice(advice).padding(.leading, 28).gridCellColumns(5)
                    }
                }
            }
        }
    }

    /// OK, FAILING, or NOT CHECKED for a tool only a light that is off reads, which the daemon
    /// does not run: unknown is not failing.
    @ViewBuilder
    private func verdict(_ tool: DependencyTool) -> some View {
        if !tool.wasMeasured {
            Text(localized("NOT CHECKED")).foregroundColor(.secondary)
        } else {
            Text(tool.ok ? localized("OK") : localized("FAILING"))
                .foregroundColor(Color(nsColor: tool.ok ? .systemGreen : .systemRed))
        }
    }

    /// The git row's third line while git is the shim: why a stable copy is faster, and the (i)
    /// that opens the walkthrough setting one, as a Resolutions row's does.
    private func shimAdvice(_ advice: String) -> some View {
        let text = model.gitShimWalkthrough
        return HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(advice).font(Font(Typography.secondary)).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Button { showingWalkthrough = true } label: { Image(systemName: "info.circle") }
                .buttonStyle(.borderless)
                .disabled(text == nil)
                .help(text == nil
                    ? model.gitShimWalkthroughUnavailableReason
                    : localized("How to do this, step by step"))
                .accessibilityLabel(localized("How to run git without the shim"))
                .popover(isPresented: $showingWalkthrough, arrowEdge: .trailing) {
                    ScrollView {
                        Text(text ?? "").font(Font(Typography.mono)).textSelection(.enabled)
                            .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(width: 560, height: 440)
                }
        }
    }

    private func detailLine(_ tool: DependencyTool) -> String {
        var detail = "\(tool.resolvedPath)  ·  needed by \(tool.requiredBy)"
        if tool.pathOverridden { detail += "  ·  path overridden" }
        return detail + "  ·  override with \(tool.preferenceKey)"
    }

    /// One editable line per dependency: the path, a browse button, and a reset. A locked path
    /// is text rather than a disabled field, so it can still be selected and copied and cannot
    /// take focus at all.
    private func pathEditor(_ tools: [DependencyTool]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Button(model.unlocked ? localized("Done Editing") : localized("Edit Paths…")) {
                    model.toggleEditing()
                    focused = model.unlocked ? model.firstEditableKey : nil
                }
                .accessibilityLabel(
                    model.unlocked
                        ? localized("Finish editing tool paths")
                        : localized("Unlock tool paths for editing")
                )
                note(model.unlocked
                    ? "A path is checked before it is saved: it must exist, be a file, and be "
                        + "executable. Anything else is refused and the field put back."
                    : "Frozen so a stray keystroke cannot repoint the daemon at a path that "
                        + "does not exist.",
                    font: Typography.secondary)
            }
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 6) {
                GridRow {
                    Text(localized("Tool")).font(Font(Typography.columnHeader))
                        .fontWeight(.semibold)
                    Text(localized("Path")).font(Font(Typography.columnHeader))
                        .fontWeight(.semibold)
                    Color.clear.gridCellUnsizedAxes([.horizontal, .vertical])
                }
                ForEach(tools, id: \.preferenceKey) { tool in
                    GridRow {
                        Text(tool.name).font(Font(Typography.mono)).fixedSize()
                        pathField(tool)
                        pathButtons(tool)
                    }
                }
            }
            Text(model.status).font(Font(Typography.secondary)).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .onChange(of: focused) { model.focusMoved(to: $0) }
    }

    @ViewBuilder private func pathField(_ tool: DependencyTool) -> some View {
        let key = tool.preferenceKey
        Group {
            if model.isEditable(tool) {
                TextField(tool.defaultPath, text: Binding(
                    get: { model.drafts[key] ?? "" }, set: { model.drafts[key] = $0 }
                ))
                .textFieldStyle(.roundedBorder)
                .focused($focused, equals: key)
                .onSubmit { model.commit(key) }
            } else {
                Text(model.drafts[key] ?? "").textSelection(.enabled)
            }
        }
        .font(Font(Typography.mono))
        .lineLimit(1)
        .truncationMode(.middle)
        // Wide enough to read a `/usr/local/bin/...` path and free to grow past it: the column
        // takes the slack, so widening the window shows more of a long path.
        .frame(minWidth: 260, maxWidth: .infinity, alignment: .leading)
        .accessibilityLabel(localized("\(tool.name) path"))
    }

    @ViewBuilder private func pathButtons(_ tool: DependencyTool) -> some View {
        if model.isManaged(tool) {
            Text(localized("managed by profile")).font(Font(Typography.secondary))
                .foregroundColor(.secondary)
                .fixedSize()
        } else {
            HStack(spacing: 8) {
                Button(localized("Choose…")) { model.choose(tool.preferenceKey) }
                    .disabled(!model.isEditable(tool))
                    .accessibilityLabel(localized("Choose the \(tool.name) executable"))
                Button(localized("Reset")) { model.reset(tool.preferenceKey) }
                    .disabled(!model.canReset(tool))
                    .accessibilityLabel(localized("Reset the \(tool.name) path"))
            }
            .fixedSize()
        }
    }

    private func settingsGrid(_ manifest: DependencyManifest) -> some View {
        let rows: [(String, String)] = [
            ("Preference domain", manifest.preferencesDomain),
            ("Read via", manifest.preferencesBackend),
            ("Icon orientation", model.orientationLine),
            ("Last dependency scan", manifest.generatedUTC),
        ]
        return Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 4) {
            ForEach(rows, id: \.0) { row in
                GridRow {
                    Text(row.0).font(Font(Typography.secondary)).fontWeight(.semibold).fixedSize()
                    Text(row.1).font(Font(Typography.monoSecondary))
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    /// Two destinations, because the two things somebody comes looking for are not in the same
    /// place: the support folder contains what the daemon *wrote*, and the settings are in the
    /// preference domain, whose backing file lives under ~/Library/Preferences.
    private var footer: some View {
        let settingsFile = model.settingsFile
        return HStack(spacing: 10) {
            Button(localized("Reveal Reports Folder")) { model.revealSupportFolder() }
            Button(localized("Reveal Settings File")) { model.revealSettingsFile() }
                .disabled(settingsFile == nil)
                .help(settingsFile?.path
                    ?? "No settings file yet: every value is a built-in default or comes from a "
                        + "configuration profile, so nothing local has been written.")
            Button(localized("Reload")) { model.reload() }
        }
    }
}

/// The essentials switch and the line saying why it is disabled when it is.
struct EssentialsSwitch: View {
    @ObservedObject var model: EssentialsModel

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Toggle(localized("Use Essentials settings"), isOn: Binding(
                get: { model.isOn }, set: { model.set($0) }
            ))
            .toggleStyle(.switch)
            .disabled(!model.isEnabled)
            .accessibilityHint(model.note)
            Text(model.note).font(Font(Typography.secondary)).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// The mirror's line: redacted text when locked, the raw value in a field while editing.
struct NodeMirrorEditor: View {
    @ObservedObject var model: NodeMirrorModel
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Button(model.editing ? localized("Done") : localized("Edit Mirror…")) {
                    model.toggleEditing()
                    focused = model.editing
                }
                .disabled(!model.isWritable || model.checking)
                .help(model.isFixed ? EssentialsModel.fixedNote : "")
                .accessibilityLabel(
                    model.editing
                        ? localized("Verify and save the nvm mirror")
                        : localized("Edit the nvm mirror")
                )
                .fixedSize()
                Group {
                    if model.editing {
                        TextField("https://mirror.example.com/nodejs/", text: $model.draft)
                            .textFieldStyle(.roundedBorder)
                            .focused($focused)
                            .onSubmit { model.commit() }
                            .disabled(model.checking)
                    } else {
                        Text(model.display).textSelection(.enabled)
                    }
                }
                .font(Font(Typography.mono))
                .lineLimit(1)
                .truncationMode(.middle)
                .frame(minWidth: 260, maxWidth: .infinity, alignment: .leading)
                .accessibilityLabel(localized("nvm mirror"))
                Text(model.layer).font(Font(Typography.secondary)).foregroundColor(.secondary)
                    .fixedSize()
            }
            if model.isFixed {
                Text(EssentialsModel.fixedNote).font(Font(Typography.secondary))
                    .foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            if !model.status.isEmpty {
                Text(model.status).font(Font(Typography.secondary)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
