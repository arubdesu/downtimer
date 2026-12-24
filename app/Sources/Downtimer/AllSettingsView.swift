import SwiftUI

/// Settings → All Settings, drawn by SwiftUI inside the AppKit window's tab. Everything it does
/// lives in `AllSettingsModel`; this file only says how it reads. By light, then by what the
/// setting changes, each field over its preference key and where its value came from.
struct AllSettingsView: View {
    @ObservedObject var model: AllSettingsModel
    @FocusState private var searchFieldFocused: Bool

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
        VStack(alignment: .leading, spacing: 14) {
            Text(localized("All Settings")).font(Font(Typography.heading)).bold()
            searchField
            if model.isSearching {
                results
            } else {
                note("Every setting a person may change, by light. Each shows its preference key "
                    + "and where its value came from; defaults read \(SettingsCatalog.domain) "
                    + "shows the same values. A value a configuration profile manages is shown "
                    + "and never editable.")
                ForEach(SettingLight.allCases, id: \.self) { light in
                    Divider()
                    section(light)
                }
            }
        }
        // Read so a reload redraws the values the rows read through methods.
        .id(model.revision)
    }

    /// The field over every setting. Cmd-F focuses it from anywhere in the tab and Esc empties
    /// it; both go through the model, which is what the tests drive.
    private var searchField: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").foregroundColor(.secondary)
                .accessibilityHidden(true)
            TextField(localized("Search settings"), text: $model.query)
                .textFieldStyle(.roundedBorder)
                .focused($searchFieldFocused)
                .onExitCommand { model.clearSearch() }
                .accessibilityLabel(localized("Search settings"))
                .accessibilityHint(localized("""
                    Matches keys, labels, help lines and light and group names, tolerating \
                    misspellings.
                    """))
        }
        .background(
            // Invisible, not hidden: a hidden button's shortcut is not delivered.
            Button("") { model.focusSearch() }
                .keyboardShortcut("f", modifiers: .command)
                .opacity(0).frame(width: 0, height: 0).accessibilityHidden(true)
        )
        .onChange(of: model.searchFocused) { searchFieldFocused = $0 }
        .onChange(of: searchFieldFocused) { model.searchFocused = $0 }
        .onChange(of: model.query) { _ in model.announceMatches() }
    }

    /// What a query shows: the count, then the matches best first, under their light and group
    /// in the order their best match ranks. A group with no match is not drawn at all.
    @ViewBuilder private var results: some View {
        let matches = model.matchingEntries
        if let count = model.matchCountText {
            note(count).accessibilityAddTraits(.updatesFrequently)
        }
        ForEach(Self.lights(of: matches), id: \.self) { light in
            Divider()
            Text(light.heading).font(Font(Typography.heading)).bold()
            let inLight = matches.filter { $0.light == light }
            ForEach(Self.groups(of: inLight), id: \.self) { group in
                Text(group).font(Font(Typography.body)).bold()
                ForEach(inLight.filter { $0.group == group }, id: \.key) { row($0) }
            }
        }
    }

    /// The lights in the order their first entry appears.
    static func lights(of entries: [SettingEntry]) -> [SettingLight] {
        var seen: [SettingLight] = []
        for entry in entries where !seen.contains(entry.light) { seen.append(entry.light) }
        return seen
    }

    @ViewBuilder private func section(_ light: SettingLight) -> some View {
        Text(light.heading).font(Font(Typography.heading)).bold()
        if light == .thirdParty, let companion = model.companionNote {
            note(companion)
        }
        let entries = SettingsCatalog.entries.filter { $0.light == light }
        let advanced = entries.filter { light == .thirdParty && $0.group == "Advanced" }
        ForEach(Self.groups(of: entries.filter { !advanced.contains($0) }), id: \.self) { group in
            Text(group).font(Font(Typography.body)).bold()
            ForEach(entries.filter { $0.group == group && !advanced.contains($0) }, id: \.key) {
                row($0)
            }
        }
        if !advanced.isEmpty {
            DisclosureGroup(isExpanded: $model.advancedExpanded) {
                VStack(alignment: .leading, spacing: 10) {
                    note("Downtimer's other AutoPkg settings, by key, each with its value and "
                        + "where it came from. " + SettingsCatalog.listedByKey)
                    ForEach(advanced, id: \.key) { row($0) }
                }
                .padding(.top, 6)
            } label: {
                Text(localized("Advanced")).font(Font(Typography.body)).bold()
            }
        }
    }

    /// The groups in the order their first entry appears.
    static func groups(of entries: [SettingEntry]) -> [String] {
        var seen: [String] = []
        for entry in entries where !seen.contains(entry.group) { seen.append(entry.group) }
        return seen
    }

    /// One setting. Not private, so the layout check can measure a row's wrapping.
    func row(_ entry: SettingEntry) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            switch entry.presentation {
            case .field:
                control(entry)
            case .elsewhere, .listed:
                wrapping(entry.title == entry.key ? model.value(of: entry).display
                    : "\(entry.title): \(model.value(of: entry).display)")
            }
            Text(model.keyLine(entry)).font(Font(Typography.mono)).foregroundColor(.secondary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            if case .listed(let reason) = entry.presentation {
                gray(reason)
            } else if let reason = model.lockReason(entry), entry.presentation == .field {
                gray(reason)
            } else {
                gray(model.checkLine(entry))
            }
            ForEach(model.findings(entry), id: \.self) { gray($0) }
            if let outcome = model.outcomes[entry.key] { gray(outcome) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private func control(_ entry: SettingEntry) -> some View {
        let editable = model.isEditable(entry)
        switch entry.kind {
        case .toggle:
            Toggle(isOn: Binding(
                get: { model.value(of: entry) == .flag(true) },
                set: { model.setFlag(entry, $0) }
            )) {
                wrapping(entry.title)
            }
            .disabled(!editable)
        case .optionalToggle:
            wrapping(entry.title)
            Picker(localized("Value"), selection: Binding(
                get: { Self.tristate(model.value(of: entry)) },
                set: { model.setOptionalFlag(entry, $0 == "on" ? true : $0 == "off" ? false : nil) }
            )) {
                Text(localized("Default")).tag("default")
                Text(localized("On")).tag("on")
                Text(localized("Off")).tag("off")
            }
            .labelsHidden().pickerStyle(.segmented).fixedSize()
            .disabled(!editable)
        case .choice(let options):
            wrapping(entry.title)
            Picker(localized("Value"), selection: Binding(
                get: { model.value(of: entry).draft },
                set: { model.choose(entry, $0) }
            )) {
                ForEach(Self.options(options, current: model.value(of: entry).draft), id: \.self) {
                    Text($0).tag($0)
                }
            }
            .labelsHidden().pickerStyle(.segmented).fixedSize()
            .disabled(!editable)
        case .integer, .decimal, .text, .list:
            wrapping(entry.title)
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                textField(entry)
                Button(localized("Save")) { model.commit(entry) }
                    .disabled(!editable || model.drafts[entry.key] == model.value(of: entry).draft)
                    .fixedSize()
                Button(localized("Use Default")) { model.useDefault(entry) }
                    .disabled(!model.canUseDefault(entry))
                    .fixedSize()
            }
            .disabled(!editable)
        }
    }

    @ViewBuilder private func textField(_ entry: SettingEntry) -> some View {
        let binding = Binding(
            get: { model.drafts[entry.key] ?? "" }, set: { model.drafts[entry.key] = $0 }
        )
        if entry.kind == .list {
            TextField(localized("One per line"), text: binding, axis: .vertical)
                .lineLimit(1...8)
                .font(Font(Typography.mono))
                .frame(maxWidth: .infinity)
                .accessibilityLabel(entry.key)
        } else {
            TextField(entry.key, text: binding)
                .onSubmit { model.commit(entry) }
                .font(Font(Typography.mono))
                .frame(maxWidth: .infinity)
                .accessibilityLabel(entry.key)
        }
    }

    /// The segmented control's tag for an optional Boolean.
    static func tristate(_ value: SettingValue) -> String {
        switch value {
        case .flag(true): return "on"
        case .flag(false): return "off"
        default: return "default"
        }
    }

    /// The choices, plus a stored value none of them names, so it is shown rather than hidden.
    static func options(_ options: [String], current: String) -> [String] {
        options.contains(current) || current.isEmpty ? options : options + [current]
    }

    private func wrapping(_ text: String) -> some View {
        Text(text).font(Font(Typography.body)).fixedSize(horizontal: false, vertical: true)
    }

    private func gray(_ text: String) -> some View {
        Text(text).font(Font(Typography.secondary)).foregroundColor(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func note(_ text: String) -> some View {
        Text(text).font(Font(Typography.body)).foregroundColor(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}
