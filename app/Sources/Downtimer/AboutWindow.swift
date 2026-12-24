import AppKit
import SwiftUI

/// The About window: the build's identity at body size, wide enough that the check command stays
/// on one line.
///
/// Not `orderFrontStandardAboutPanel`: that panel has no width option, so the credits wrapped the
/// command mid-path, and it prints `CFBundleVersion` beside the short version, which is the build
/// time a second time. The content is built from an injected identity and icon so `LayoutTests`
/// can check it without a bundle or `NSApp`. Opened through `MainMenu.beginWindowedSession` like
/// every other window, because Cmd-C in the selectable check command reaches the Edit menu's Copy
/// only while the app owns a menu bar.
@MainActor
final class AboutWindow: NSObject, NSWindowDelegate {
    /// Wide enough for the check command in the monospaced body font on one line.
    static let contentWidth: CGFloat = 540
    private var window: NSWindow?
    /// Puts the activation policy back once nothing is on screen. Injected for the same reason as
    /// `SettingsWindow`'s: a test sees the close reach it without a running application.
    private let endWindowedSession: @MainActor () -> Void

    init(endWindowedSession: @escaping @MainActor () -> Void = {
        MainMenu.endWindowedSessionIfLastWindow()
    }) {
        self.endWindowedSession = endWindowedSession
        super.init()
    }

    func show(identity: BuildIdentity, icon: NSImage, now: Date, updates: String? = nil) {
        let content = Self.contentView(identity: identity, icon: icon, now: now, updates: updates)
        if let existing = window {
            existing.contentView = content
            existing.setContentSize(content.fittingSize)
            existing.makeKeyAndOrderFront(nil)
            return
        }
        let created = NSWindow(
            contentRect: NSRect(origin: .zero, size: content.fittingSize),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        created.title = localized("About Downtimer")
        created.isReleasedWhenClosed = false
        created.delegate = self
        created.contentView = content
        created.center()
        window = created
        created.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        // Deferred, because this window is still visible here.
        let endWindowedSession = endWindowedSession
        DispatchQueue.main.async { endWindowedSession() }
    }

    /// The window's content, as the window and the layout check build it. The intrinsic size
    /// only: the view's width is fixed, so its ideal height is its height at `contentWidth` and
    /// is what sizes the window, while a published maximum would fight a test or a window
    /// holding it taller.
    static func contentView(
        identity: BuildIdentity, icon: NSImage, now: Date, updates: String? = nil
    ) -> NSView {
        let host = NSHostingView(
            rootView: AboutView(identity: identity, icon: icon, now: now, updates: updates)
        )
        host.sizingOptions = [.intrinsicContentSize]
        return host
    }
}

/// What the About window draws, top to bottom, centered.
struct AboutView: View {
    let identity: BuildIdentity
    let icon: NSImage
    let now: Date
    /// The updater's last note, `UpdateOffer.note`: what it did, or why it is idle. No row when
    /// nil or empty, as for a copy not running from an app bundle.
    var updates: String?
    /// Inside `AboutWindow.contentWidth`, left and right.
    static let sideMargin: CGFloat = 24

    var versionLine: String { localized("Version \(identity.version)") }

    var body: some View {
        VStack(spacing: 0) {
            Image(nsImage: icon).resizable().frame(width: 96, height: 96)
            Text(verbatim: "Downtimer")
                .font(Font(NSFont.boldSystemFont(
                    ofSize: NSFont.preferredFont(forTextStyle: .title1).pointSize
                )))
                .padding(.top, 10)
            Text(versionLine).font(Font(Typography.body)).textSelection(.enabled)
                .padding(.top, 10)
            details.padding(.top, 18)
            // Below the grid rather than in it: beside a label column the command wraps
            // mid-path. Only for a stamped build, since an unstamped one has nothing to compare.
            if identity.fingerprint != nil {
                Text(localized("To compare it with a checkout, run:"))
                    .font(Font(Typography.body)).foregroundColor(.secondary)
                    .padding(.top, 18)
                command.padding(.top, 4)
            }
        }
        .padding(EdgeInsets(
            top: 20, leading: Self.sideMargin, bottom: 24, trailing: Self.sideMargin
        ))
        .frame(width: AboutWindow.contentWidth)
    }

    /// `BuildIdentity.aboutRows`, then the updater's state, labels right-aligned against their
    /// values' first baselines.
    var rows: [(label: String, value: String, monospaced: Bool)] {
        let updaterRow = updates.flatMap { $0.isEmpty ? nil : (localized("Updates"), $0, false) }
        return identity.aboutRows(now: now) + (updaterRow.map { [$0] } ?? [])
    }

    private var details: some View {
        Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 8, verticalSpacing: 6) {
            // One row per (label, value), in the order `rows` gives them.
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                GridRow {
                    Text(row.label).font(Font(Typography.body)).foregroundColor(.secondary)
                        .gridColumnAlignment(.trailing)
                    Text(row.value)
                        .font(Font(row.monospaced ? Typography.mono : Typography.body))
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    /// The check command, monospaced. Allowed to wrap rather than overrun the margins;
    /// `contentWidth` is what keeps it on one line, and `LayoutTests` measures that it does.
    var command: some View {
        Text(BuildIdentity.checkCommand).font(Font(Typography.mono)).textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
    }
}
