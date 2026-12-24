import SwiftUI

/// Settings → Managed Packages, drawn by SwiftUI inside the AppKit window's tab, after
/// Repositories and shaped like it: the intro, then a table of every package a team manages
/// with a *Check* and a *Mine* box and a *Snooze* button per row. Everything it does lives in
/// `ManagedPackagesModel`.
struct ManagedPackagesView: View {
    @ObservedObject var model: ManagedPackagesModel

    static let snoozeTitle = "Snooze until next version"

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(ManagedPackagesModel.intro)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if let message = model.emptyMessage {
                Text(message).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            } else {
                table
            }
            if let notice = model.notice {
                Text(notice).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var table: some View {
        Table(model.rows) {
            TableColumn(localized("Check")) { row in
                Toggle("", isOn: Binding(
                    get: { row.checked }, set: { model.setChecking($0, for: row.id) }
                ))
                .labelsHidden()
                .toggleStyle(.checkbox)
                .accessibilityLabel(localized("Check \(row.record.displayName)"))
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .width(min: 40, ideal: 50, max: 70)
            TableColumn(localized("Mine")) { row in
                Toggle("", isOn: Binding(
                    get: { row.mine }, set: { model.setMine($0, for: row.id) }
                ))
                .labelsHidden()
                .toggleStyle(.checkbox)
                .help(row.consequence)
                .accessibilityLabel(localized("Mine \(row.record.displayName)"))
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .width(min: 40, ideal: 50, max: 70)
            TableColumn(localized("Package")) { row in
                Text(row.record.displayName).lineLimit(1).help(row.consequence)
            }
            .width(min: 60, ideal: 160, max: 600)
            TableColumn(localized("Manager")) { row in
                Text(row.managerLabel).lineLimit(1).foregroundStyle(.secondary)
            }
            .width(min: 50, ideal: 100, max: 300)
            TableColumn(localized("Installed")) { row in
                Text(row.record.installedVersion.isEmpty ? "–" : row.record.installedVersion)
                    .lineLimit(1)
            }
            .width(min: 50, ideal: 90, max: 300)
            TableColumn(localized("Newer")) { row in
                Text(row.newer).lineLimit(1).help(row.record.newerUnknown)
            }
            .width(min: 50, ideal: 110, max: 300)
            TableColumn("") { row in
                Button(localized("Snooze")) { model.snooze(row) }
                    .disabled(!row.canSnooze)
                    .help(Self.snoozeTitle)
                    .accessibilityLabel(localized("Snooze \(row.record.displayName) until next version"))
            }
            .width(min: 60, ideal: 80, max: 120)
        }
        .tableStyle(.inset(alternatesRowBackgrounds: true))
        .frame(minHeight: 0)
    }
}
