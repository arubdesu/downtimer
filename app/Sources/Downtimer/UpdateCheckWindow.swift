import AppKit
import SwiftUI

/// What the *Check for Updates…* window shows, and its buttons' actions.
///
/// A look asked for from the application menu or the title bar's Option button names a newer
/// build here before anything is downloaded: its version, build, build date and changelog notes,
/// with *Install* and *Not Now*. *Install* stages it and offers the restart here. The actions are
/// injected, so a test drives every state without an updater, a window or `NSApp`.
@MainActor
final class UpdateCheckModel: ObservableObject {
    enum State: Equatable {
        case looking
        case newer(UpdateFeedItem, staged: Bool)
        /// *Install* was clicked: the build downloads and its signatures are checked.
        case installing(UpdateFeedItem)
        /// Staged and waiting for the restart: the version and build of what was staged.
        case ready(version: String, build: String)
        /// *Restart to Update* was clicked while a check runs: asked again until it goes through.
        case waiting(UpdateWait)
        case newest(String)
        case off(String)
        case failed(String)
    }

    @Published private(set) var state: State = .looking
    let runningVersion: String
    let runningBuild: String
    private let lookAction: @MainActor () async -> UpdateLookAnswer
    private let installAction: @MainActor () async -> UpdateLookAnswer
    private let restartAction: @MainActor () -> UpdateRestartAnswer
    private let waitAction: @MainActor () -> UpdateWait
    private var waitTask: Task<Void, Never>?
    private var waitPolls = 0
    var close: @MainActor () -> Void = {}

    init(
        running: BuildIdentity,
        look: @escaping @MainActor () async -> UpdateLookAnswer,
        install: @escaping @MainActor () async -> UpdateLookAnswer,
        restart: @escaping @MainActor () -> UpdateRestartAnswer,
        waitingFor: @escaping @MainActor () -> UpdateWait
    ) {
        runningVersion = running.version
        runningBuild = running.buildVersion
        lookAction = look
        installAction = install
        restartAction = restart
        waitAction = waitingFor
    }

    /// Asks for a look and shows its answer. While *Install* runs or a restart waits, nothing: the
    /// window stays on that step, which a second look would hide.
    func look() async {
        switch state {
        case .installing, .waiting: return
        default: break
        }
        state = .looking
        show(await lookAction())
    }

    func show(_ answer: UpdateLookAnswer) {
        switch answer {
        case .newer(let item, let staged): state = .newer(item, staged: staged)
        case .staged(let record): state = .ready(version: record.shortVersion, build: record.build)
        case .newest(let why): state = .newest(why)
        case .off(let why): state = .off(why)
        case .failed(let why): state = .failed(why)
        }
    }

    /// The right-hand button: *Install*, *Restart to Update* or *OK*; nil while a step runs.
    var primaryTitle: String? {
        switch state {
        case .looking, .installing, .waiting: return nil
        case .newer(_, let staged): return staged ? Self.restartTitle : Self.installTitle
        case .ready: return Self.restartTitle
        case .newest, .off, .failed: return localized("OK")
        }
    }

    /// The button beside it: *Not Now* while a build is on offer, *Close* while a step runs.
    var secondaryTitle: String? {
        switch state {
        case .looking, .installing: return localized("Close")
        case .waiting: return localized("Cancel")
        case .newer, .ready: return localized("Not Now")
        case .newest, .off, .failed: return nil
        }
    }

    static let installTitle = localized("Install")
    static let restartTitle = localized("Restart to Update")

    func primary() async {
        switch state {
        case .newer(let item, let staged):
            if staged { restart() } else { await install(item) }
        case .ready: restart()
        case .looking, .installing, .waiting: break
        case .newest, .off, .failed: close()
        }
    }

    private func install(_ item: UpdateFeedItem) async {
        state = .installing(item)
        show(await installAction())
    }

    /// What both *Restart to Update* buttons do. A restart that has to wait is asked for again
    /// until it goes through or the window closes.
    func restart() {
        if case .waiting = state { return }
        guard !settleRestart() else { return }
        waitPolls = 0
        waitTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: Self.waitPollNanoseconds)
                guard !Task.isCancelled, let self, !self.pollWait() else { return }
            }
        }
    }

    static let waitPollNanoseconds: UInt64 = 2_000_000_000
    /// Every tenth look asks for the restart even while a light's pid seems alive, since the
    /// number can belong to another process by now.
    static let waitPollsBetweenAsks = 10

    /// One look while waiting: shows how far the check is, and asks for the restart once no light
    /// seems to run. Asking verifies the whole staged bundle, so it is not done on every look.
    /// True when the wait is over.
    func pollWait() -> Bool {
        guard case .waiting = state else { return true }
        waitPolls += 1
        let wait = waitAction()
        guard wait.running.isEmpty || waitPolls % Self.waitPollsBetweenAsks == 0 else {
            state = .waiting(wait)
            return false
        }
        return settleRestart()
    }

    /// Asks for the restart once; false when it has to wait.
    private func settleRestart() -> Bool {
        switch restartAction() {
        case .restarting: return true
        case .failed(let why): state = .failed(why)
        case .waits:
            state = .waiting(waitAction())
            return false
        }
        return true
    }

    /// The window closed: a restart nobody is watching for no longer happens by itself.
    func stopWaiting() {
        waitTask?.cancel()
        waitTask = nil
        if case .waiting = state { state = .looking }
    }

    var headline: String {
        switch state {
        case .looking: return localized("Checking for updates…")
        case .newer(let item, _):
            return localized("Downtimer \(item.shortVersion) (\(item.build)) is available")
        case .installing(let item):
            return localized("Downloading Downtimer \(item.shortVersion) (\(item.build))…")
        case .ready(let version, let build):
            return localized("Downtimer \(version) (\(build)) is ready to install")
        case .waiting: return localized("Waiting for a check to finish")
        case .newest: return localized("Downtimer \(runningVersion) (\(runningBuild)) is the newest build")
        case .off: return localized("Downtimer does not look for updates here")
        case .failed: return localized("The update did not finish")
        }
    }

    /// The line under the headline, nil for none.
    func detail(locale: Locale = .current, timeZone: TimeZone = .current) -> String? {
        let running = localized("You have \(runningVersion) (\(runningBuild)).")
        switch state {
        case .looking: return nil
        case .newer(let item, let staged):
            let built = Self.builtText(item.build, locale: locale, timeZone: timeZone)
                .map { localized("Built \($0).") + " " } ?? ""
            let downloaded = staged ? " " + localized("It is downloaded and checked.") : ""
            return built + running + downloaded
        case .installing:
            return localized("Its signatures are checked before it can be installed.")
        case .ready:
            return localized("Downtimer restarts to install it. Not Now keeps it, and Restart to Update stays in the Resolutions window's title bar.")
        case .waiting(let wait): return wait.text
        // "no newer build" says nothing the headline does not; any other reason is worth reading.
        case .newest(let why): return why == "no newer build" ? nil : why
        case .off(let why), .failed(let why): return why
        }
    }

    /// The changelog notes, only while a build is on offer.
    var notes: String? {
        if case .newer(let item, _) = state { return item.notes }
        return nil
    }

    /// The build's UTC stamp as a local date and time, nil when the build is not a stamp.
    nonisolated static func builtText(
        _ build: String, locale: Locale = .current, timeZone: TimeZone = .current
    ) -> String? {
        guard let date = BuildIdentity.date(fromBuildVersion: build) else { return nil }
        let formatter = DateFormatter()
        formatter.locale = locale
        formatter.timeZone = timeZone
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }
}

/// The window, opened through `MainMenu.beginWindowedSession` like the About window. One window:
/// a second *Check for Updates…* brings it forward and looks again.
@MainActor
final class UpdateCheckWindow: NSObject, NSWindowDelegate {
    static let contentWidth: CGFloat = 480
    private var window: NSWindow?
    private weak var model: UpdateCheckModel?

    func show(_ model: UpdateCheckModel) {
        self.model = model
        model.close = { [weak self] in self?.window?.performClose(nil) }
        if let window {
            window.makeKeyAndOrderFront(nil)
            return
        }
        // The hosting view's default sizing options, so the window follows each state's height.
        let host = NSHostingView(rootView: UpdateCheckView(model: model))
        let created = NSWindow(
            contentRect: NSRect(origin: .zero, size: host.fittingSize),
            styleMask: [.titled, .closable], backing: .buffered, defer: false
        )
        created.title = localized("Check for Updates")
        created.isReleasedWhenClosed = false
        created.delegate = self
        created.contentView = host
        created.center()
        window = created
        created.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        window = nil
        model?.stopWaiting()
        // Deferred, because this window is still visible here.
        DispatchQueue.main.async { MainMenu.endWindowedSessionIfLastWindow() }
    }
}

/// The window's content: icon, headline, detail, the notes as plain text, then the buttons.
struct UpdateCheckView: View {
    @ObservedObject var model: UpdateCheckModel

    var body: some View {
        HStack(alignment: .top, spacing: 16) {
            Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 64, height: 64)
            VStack(alignment: .leading, spacing: 10) {
                Text(verbatim: model.headline).font(.headline)
                    .fixedSize(horizontal: false, vertical: true)
                if let detail = model.detail() {
                    Text(verbatim: detail).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if case .waiting = model.state { ProgressView().progressViewStyle(.linear) }
                if let notes = model.notes {
                    // `verbatim`: shown as written, never read as Markdown, so a link is text.
                    ScrollView {
                        Text(verbatim: notes).font(Font(Typography.body)).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(8)
                    }
                    .frame(height: 220)
                    .background(Color(nsColor: .textBackgroundColor))
                    .border(Color(nsColor: .separatorColor))
                }
                buttons
            }
        }
        .padding(20)
        .frame(width: UpdateCheckWindow.contentWidth)
    }

    private var buttons: some View {
        HStack {
            if case .looking = model.state { ProgressView().controlSize(.small) }
            if case .installing = model.state { ProgressView().controlSize(.small) }
            Spacer()
            if let secondary = model.secondaryTitle {
                Button(secondary) { model.close() }.keyboardShortcut(.cancelAction)
            }
            if let primary = model.primaryTitle {
                Button(primary) { Task { await model.primary() } }.keyboardShortcut(.defaultAction)
            }
        }
    }
}
