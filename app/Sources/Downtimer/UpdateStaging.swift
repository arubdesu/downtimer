import Foundation

/// Where the experimental updater keeps its files: one hidden directory beside the installed app.
///
/// Beside it rather than inside it, because an edit inside a sealed bundle breaks its signature,
/// and beside it rather than in the support directory, because `renamex_np` swaps two names only
/// on one volume. `.noindex` keeps Spotlight from listing a second copy of the app.
///
/// One folder per bundle name, `.<name>-update.noindex`, so two copies in one folder, such as
/// `Downtimer.app` and `Downtimer copy.app`, never finish, stage over or delete each other's
/// install. `Downtimer.app` keeps `.Downtimer-update.noindex`, the folder every copy shared
/// before, which is still where the first update of a renamed copy is armed and judged by the
/// build before this one (`legacyDirectory`).
struct UpdateLayout: Equatable {
    static let directoryName = ".Downtimer-update.noindex"
    let installedApp: URL
    /// Set only for the shared folder of a renamed copy's first update.
    private var directoryOverride: URL?

    init(installedApp: URL) {
        self.installedApp = installedApp
    }

    /// The same installed app, with its records read from the folder every copy shared before.
    var legacy: UpdateLayout {
        var layout = UpdateLayout(installedApp: installedApp)
        layout.directoryOverride = legacyDirectory
        return layout
    }

    var directory: URL {
        if let directoryOverride { return directoryOverride }
        let name = installedApp.deletingPathExtension().lastPathComponent
        return installedApp.deletingLastPathComponent().appendingPathComponent(".\(name)-update.noindex")
    }
    /// The folder every copy in this folder shared before each had its own.
    var legacyDirectory: URL {
        installedApp.deletingLastPathComponent().appendingPathComponent(Self.directoryName)
    }
    /// The installed path with symlinks resolved, which the journal and the watcher's label are
    /// bound to.
    var canonicalInstalledPath: String {
        installedApp.resolvingSymlinksInPath().standardizedFileURL.path
    }
    /// Scratch for downloads; each attempt works in its own folder inside, and removes only that.
    var incoming: URL { directory.appendingPathComponent("incoming") }
    var stagedApp: URL { directory.appendingPathComponent("staged/Downtimer.app") }
    var stagedRecord: URL { directory.appendingPathComponent("staged.json") }
    /// Exactly one previous version, kept for the rollback.
    var previousApp: URL { directory.appendingPathComponent("previous/Downtimer.app") }
    var pendingHealth: URL { directory.appendingPathComponent("health-pending.json") }
    var healthReport: URL { directory.appendingPathComponent("health.json") }
    /// Builds that failed their health check on this Mac, which are never staged again.
    var refusedRecord: URL { directory.appendingPathComponent("refused.json") }
    /// Builds whose health check ran out of time once; a second time refuses them.
    var timedOutRecord: URL { directory.appendingPathComponent("timed-out.json") }
    var rollbackAgent: URL { directory.appendingPathComponent("rollback-agent.plist") }
    /// Written before the swap and removed once the health check is armed or the swap is undone,
    /// so an install a crash interrupted is finished at the next launch.
    var installIntent: URL { directory.appendingPathComponent("install.json") }
    /// The newest build whose archive verified, per feed URL, below which that feed is not believed.
    var feedFloor: URL { directory.appendingPathComponent("feed-floor.json") }
    /// Taken by every step that changes `staged/`, `previous/` or the records beside them, so
    /// two processes never act on one another's stale reading of the directory.
    var directoryLock: URL { directory.appendingPathComponent("update.lock") }
    /// Builds the feed stopped listing whose deletion had to wait for `update.lock`: not offered
    /// and not installed, and deleted by the next look that takes the lock.
    var withdrawnRecord: URL { directory.appendingPathComponent("withdrawn.json") }
    /// What each feed URL listed at its latest fetch, written under `update.lock` by every look,
    /// so a download that finishes after a later look found its build gone stages nothing.
    var feedListing: URL { directory.appendingPathComponent("feed-listing.json") }
}

/// What staging recorded about the bundle waiting in `staged/`.
struct StagedRecord: Codable, Equatable {
    let build: String
    let shortVersion: String
    let stagedUTC: String
}

/// What `UpdateInstaller.install` records before it swaps.
struct InstallIntent: Codable, Equatable {
    let fromBuild: String
    let toBuild: String
    let startedUTC: String
    /// The installed path the install was for; nil from a build before this field.
    var installedApp: String? = nil
}

/// The builds one feed listed, and when that fetch started (seconds since 1970).
struct FeedListing: Codable, Equatable {
    let builds: [String]
    let fetched: Double
}

/// The newest build from one feed whose archive verified, and when.
struct FeedFloor: Codable, Equatable {
    let build: String
    let seenUTC: String
}

/// The network half, behind a protocol so tests serve fixtures and never reach the network.
/// Both calls stop once a body passes `maximumBytes`, while it is arriving, so a host that sends
/// more than it should cannot fill the memory or the disk.
protocol UpdateTransport {
    func fetch(_ url: URL, maximumBytes: Int) async throws -> Data
    func download(_ url: URL, to destination: URL, maximumBytes: Int) async throws
}

struct TransportError: Error, CustomStringConvertible {
    let description: String
}

/// URLSession with no cache and no cookies: the feed is read fresh, and nothing is sent but the GET.
///
/// `.ephemeral` alone still caches in memory, and a static host's `Last-Modified` lets it answer a
/// second look at the feed from that cache: measured against `http.server`, a replaced feed was
/// not read until the cache was removed.
struct URLSessionTransport: UpdateTransport {
    func fetch(_ url: URL, maximumBytes: Int) async throws -> Data {
        let body = Body()
        try await CappedTransfer.run(url, maximumBytes: maximumBytes) { body.data.append($0) }
        return body.data
    }

    func download(_ url: URL, to destination: URL, maximumBytes: Int) async throws {
        guard FileManager.default.createFile(atPath: destination.path, contents: nil) else {
            throw TransportError(description: "\(destination.path) could not be created")
        }
        let handle = try FileHandle(forWritingTo: destination)
        defer { try? handle.close() }
        try await CappedTransfer.run(url, maximumBytes: maximumBytes) { try handle.write(contentsOf: $0) }
    }

    static func requireOK(_ response: URLResponse, _ url: URL) throws {
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            throw TransportError(description: "\(url.absoluteString) answered \(code)")
        }
    }

    private final class Body: @unchecked Sendable {
        var data = Data()
    }
}

/// One request whose body is handed over as URLSession receives it, counted by the piece, and
/// cancelled once it passes `maximumBytes`, so nothing past the limit is ever written.
///
/// `data(from:)` and `download(from:)` take the whole body before anything can measure it, so a
/// limit checked afterwards limits what is kept, not what is written. Iterating `bytes(from:)`
/// byte by byte measured 0.30s for 12 MiB from a loopback server here, and a reviewer measured
/// 87.9s, mostly system time; a delegate sees each piece as it arrives and costs one call per
/// piece either way. The delegate's queue is serial, so the pieces arrive in order and one at a
/// time, and the caller is suspended until the request ends.
final class CappedTransfer: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private let url: URL
    private let maximumBytes: Int
    private let write: (Data) throws -> Void
    private var total = 0
    private var failure: Error?
    private var continuation: CheckedContinuation<Void, Error>?

    private init(url: URL, maximumBytes: Int, write: @escaping (Data) throws -> Void) {
        self.url = url
        self.maximumBytes = maximumBytes
        self.write = write
    }

    /// No cache and no cookies: the feed is read fresh, and nothing is sent but the GET.
    /// `.ephemeral` alone still caches in memory, and a static host's `Last-Modified` lets it
    /// answer a second look at the feed from that cache. It also keeps cookies in memory for the
    /// session, so a cookie set with a redirect went with the redirected request, measured against
    /// a loopback server: the cookie store is removed, and none is accepted or sent.
    static func configuration() -> URLSessionConfiguration {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.urlCache = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.httpCookieAcceptPolicy = .never
        // A transfer that has not finished in this time is given up, so a stalled one does not
        // hold its `incoming/` folder for URLSession's default of seven days.
        configuration.timeoutIntervalForResource = UpdateStager.transferLimit
        return configuration
    }

    static func run(_ url: URL, maximumBytes: Int, write: @escaping (Data) throws -> Void) async throws {
        let transfer = CappedTransfer(url: url, maximumBytes: maximumBytes, write: write)
        let configuration = Self.configuration()
        let queue = OperationQueue()
        queue.maxConcurrentOperationCount = 1
        let session = URLSession(configuration: configuration, delegate: transfer, delegateQueue: queue)
        // The session keeps its delegate until it is invalidated.
        defer { session.finishTasksAndInvalidate() }
        // Cancelling the Swift task cancels the request: without this the download ran on to
        // its end after whoever awaited it had gone.
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                queue.addOperation {
                    guard !transfer.isCancelled else {
                        continuation.resume(throwing: CancellationError())
                        return
                    }
                    transfer.continuation = continuation
                    let task = session.dataTask(with: request(for: url))
                    transfer.setTask(task)
                    task.resume()
                }
            }
        } onCancel: {
            transfer.cancel()
        }
    }

    /// `Accept-Encoding: identity`: a compressed body would be counted decoded, so the length
    /// check against the feed's `length` would measure something other than the bytes signed.
    /// Refuses a response before any of its body is accepted.
    static func check(_ response: URLResponse, url: URL, maximumBytes: Int) throws {
        try URLSessionTransport.requireOK(response, url)
        if response.expectedContentLength > Int64(maximumBytes) {
            throw TransportError(description: "\(url.absoluteString) names "
                + "\(response.expectedContentLength) bytes, past the limit of \(maximumBytes)")
        }
        // URLSession decodes an encoded body before the delegate counts it, so the count would
        // not be of the bytes signed, and a small compressed body could pass the cap expanded.
        if let encoding = (response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Encoding")?
            .trimmingCharacters(in: .whitespaces).lowercased(), !encoding.isEmpty, encoding != "identity" {
            throw TransportError(description: "\(url.absoluteString) answered with Content-Encoding "
                + "\(encoding), not the bytes themselves")
        }
    }

    static func request(for url: URL) -> URLRequest {
        var request = URLRequest(url: url)
        request.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        return request
    }

    private let guardLock = NSLock()
    private var cancelled = false
    private var task: URLSessionDataTask?

    private var isCancelled: Bool {
        guardLock.lock()
        defer { guardLock.unlock() }
        return cancelled
    }

    /// Stores the task, and cancels it at once if the Swift task was cancelled meanwhile.
    private func setTask(_ started: URLSessionDataTask) {
        guardLock.lock()
        task = started
        let cancelNow = cancelled
        guardLock.unlock()
        if cancelNow { started.cancel() }
    }

    private func cancel() {
        guardLock.lock()
        cancelled = true
        let running = task
        guardLock.unlock()
        running?.cancel()
    }

    func urlSession(
        _ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        do {
            try Self.check(response, url: url, maximumBytes: maximumBytes)
            completionHandler(.allow)
        } catch {
            failure = error
            completionHandler(.cancel)
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard failure == nil else { return }
        total += data.count
        guard total <= maximumBytes else {
            failure = TransportError(description: "\(url.absoluteString) sent more than \(maximumBytes) bytes")
            dataTask.cancel()
            return
        }
        do {
            try write(data)
        } catch {
            failure = error
            dataTask.cancel()
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        let ending = continuation
        continuation = nil
        if let ended = failure ?? error {
            ending?.resume(throwing: ended)
        } else {
            ending?.resume()
        }
    }
}

/// HTTPS, or plain HTTP to this Mac alone, which is how the fixture server is reached. The
/// signature decides what is believed either way; the scheme only decides who can watch.
enum UpdateURLPolicy {
    static func allows(_ url: URL) -> Bool {
        switch url.scheme?.lowercased() {
        case "https": return true
        case "http": return ["127.0.0.1", "localhost", "::1"].contains(url.host ?? "")
        default: return false
        }
    }
}

/// Every light's run lock, taken without waiting, so a swap never lands under a running check.
///
/// The daemon takes `run-<light>.lock` with `flock` for as long as a light runs and publishes, and
/// Python imports a module when it is first needed, so a check running across a swap could import
/// modules from two releases. Taking all three for the milliseconds of the swap is the price: a
/// scheduled run starting in that instant finds its light busy and exits 75, and the next one runs.
/// Nothing is written into the files, because the holder's pid inside is the daemon's message.
enum UpdateRunLocks {
    static let lights = ["apple", "git", "thirdparty"]

    struct Busy: Error, Equatable {
        let text: String
    }

    static func takeAll(in directory: URL) -> Result<[Int32], Busy> {
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var held: [Int32] = []
        for light in lights {
            let path = RunLock.url(light: light, directory: directory).path
            let handle = open(path, O_CREAT | O_RDWR | O_CLOEXEC, 0o644)
            guard handle >= 0 else {
                release(held)
                return .failure(Busy(text: "\(path): \(String(cString: strerror(errno)))"))
            }
            guard flock(handle, LOCK_EX | LOCK_NB) == 0 else {
                close(handle)
                release(held)
                return .failure(Busy(text: "the \(light) light is running"))
            }
            held.append(handle)
        }
        return .success(held)
    }

    /// Closing the descriptor is what releases a flock.
    static func release(_ handles: [Int32]) {
        handles.forEach { close($0) }
    }

    /// `checks.lock` exclusively, without waiting: busy while any `Downtimer Checks` run holds it
    /// shared, which it does from before its start delay until it exits (`artifacts.checks_lock`).
    /// A run lock is taken only once a light starts, so without this an install swapped the bundle
    /// under a run asleep in its start delay of up to 30 minutes, which then imported the rest of
    /// the daemon from the new build. Only the install waits for it: a rollback, an undo and a
    /// recovery do not, since a sleeping run of a failed build could hold them past the watcher's
    /// wait, and a run that wakes in a replaced bundle stops by itself (`replaced_since_start`).
    static func takeWaitingChecks(in directory: URL) -> Result<Int32, Busy> {
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let path = directory.appendingPathComponent(checksLockName).path
        let handle = open(path, O_CREAT | O_RDWR | O_CLOEXEC, 0o644)
        guard handle >= 0 else {
            return .failure(Busy(text: "\(path): \(String(cString: strerror(errno)))"))
        }
        guard flock(handle, LOCK_EX | LOCK_NB) == 0 else {
            close(handle)
            return .failure(Busy(text: "a scheduled check is waiting to start or running"))
        }
        return .success(handle)
    }

    static let checksLockName = "checks.lock"
}

/// The update directory's own lock, a `flock` on `update.lock`, taken without waiting.
///
/// The run locks keep a light from running across a swap, but staging and withdrawing take no
/// run lock, and two copies of the app, or the app and the watcher, can each act on the
/// directory. Every change to it reads what it acts on again after taking this lock.
enum UpdateDirectoryLock {
    /// Without waiting unless `waiting` is set, then retried every 50 ms until it passes.
    static func take(_ layout: UpdateLayout, waiting: TimeInterval = 0) -> Result<Int32, UpdateRunLocks.Busy> {
        let giveUp = Date().addingTimeInterval(waiting)
        while true {
            let result = takeOnce(layout)
            guard case .failure = result, Date() < giveUp else { return result }
            Thread.sleep(forTimeInterval: 0.05)
        }
    }

    private static func takeOnce(_ layout: UpdateLayout) -> Result<Int32, UpdateRunLocks.Busy> {
        try? FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        let handle = open(layout.directoryLock.path, O_CREAT | O_RDWR | O_CLOEXEC, 0o644)
        guard handle >= 0 else {
            return .failure(.init(text: "\(layout.directoryLock.path): \(String(cString: strerror(errno)))"))
        }
        guard flock(handle, LOCK_EX | LOCK_NB) == 0 else {
            close(handle)
            return .failure(.init(text: "another update step holds \(layout.directoryLock.lastPathComponent)"))
        }
        return .success(handle)
    }

    /// The directory lock, then `checks.lock` when `waitingChecks` is set, then every run lock, in
    /// that order everywhere; nil handles on busy.
    static func takeWithRunLocks(
        _ layout: UpdateLayout, lockDirectory: URL, waitingChecks: Bool = false
    ) -> Result<[Int32], UpdateRunLocks.Busy> {
        var held: [Int32] = []
        switch take(layout) {
        case .failure(let busy): return .failure(busy)
        case .success(let handle): held.append(handle)
        }
        if waitingChecks {
            switch UpdateRunLocks.takeWaitingChecks(in: lockDirectory) {
            case .failure(let busy):
                UpdateRunLocks.release(held)
                return .failure(busy)
            case .success(let handle): held.append(handle)
            }
        }
        switch UpdateRunLocks.takeAll(in: lockDirectory) {
        case .failure(let busy):
            UpdateRunLocks.release(held)
            return .failure(busy)
        case .success(let handles):
            return .success(held + handles)
        }
    }
}

/// `renamex_np` with `RENAME_SWAP`: both names exist before and after, and no reader ever finds
/// a half-replaced bundle. Nil when it worked, else the reason.
enum BundleSwap {
    static func exchange(_ first: URL, _ second: URL) -> String? {
        guard renamex_np(first.path, second.path, UInt32(RENAME_SWAP)) == 0 else {
            return "renamex_np(RENAME_SWAP): \(String(cString: strerror(errno)))"
        }
        return nil
    }
}

/// Fetch, verify, stage, and later swap, each step refusing rather than guessing.
struct UpdateStager {
    /// A release is about 12 MB; a feed naming more than this is not believed.
    static let maximumArchiveBytes = 512 * 1_048_576
    /// The longest a transfer may run (`timeoutIntervalForResource`).
    static let transferLimit: TimeInterval = 60 * 60
    /// Older than any attempt can be: an `incoming/` folder or a `previous-aside-` bundle this
    /// old was left by a process that crashed, and is swept.
    static let leftoverAge: TimeInterval = 2 * transferLimit
    /// How long a look waits for `update.lock` to record what the feed lists; every step that
    /// holds it finishes in well under this.
    static let listingLockWait: TimeInterval = 2

    enum StageOutcome: Equatable {
        case staged(StagedRecord)
        /// A look that downloads nothing found this newer build, which may be staged already.
        case available(UpdateFeedItem)
        case current(String)
        case refused(String)
        case failed(String)

        /// The outcome with `note` after its reason; a staged build's record has no room for one.
        func noting(_ note: String?) -> StageOutcome {
            guard let note else { return self }
            switch self {
            case .staged, .available: return self
            case .current(let why): return .current("\(why); \(note)")
            case .refused(let why): return .refused("\(why); \(note)")
            case .failed(let why): return .failed("\(why); \(note)")
            }
        }
    }

    let layout: UpdateLayout
    let lockDirectory: URL
    let publicKey: String?
    let runningBuild: String
    let system: OperatingSystemVersion
    let signing: SigningReader
    let transport: UpdateTransport
    let unpack: (_ archive: URL, _ destination: URL) throws -> Void

    var installer: UpdateInstaller { UpdateInstaller(layout: layout, lockDirectory: lockDirectory) }

    /// `downloads` false is a look that names the newer build and downloads nothing, as *Check for
    /// Updates…* does before *Install*: every step before the download runs as in a staging look,
    /// so what the feed stopped listing is withdrawn and a feed below its floor is refused alike.
    func stage(feedURL: URL, downloads: Bool = true) async -> StageOutcome {
        guard let publicKey, !publicKey.isEmpty else {
            return .refused("this build has no \(ArchiveSignature.publicKeyInfoKey)")
        }
        guard UpdateURLPolicy.allows(feedURL) else {
            return .refused("the feed URL is not https: \(feedURL.absoluteString)")
        }
        // Only the folder above is asked, which an administrator can write in `/Applications`
        // even beside a root-owned copy; the swap would then fail. `UpdateOffer` stops a
        // root-owned copy before this runs, so this refusal is reached by a user-owned copy alone.
        let parent = layout.installedApp.deletingLastPathComponent().path
        guard FileManager.default.isWritableFile(atPath: parent) else {
            return .refused("\(parent) is not writable by this user")
        }
        // `staged/` may hold the version that was installed, the only copy a rollback has.
        if let interrupted = installer.interruptedInstall() {
            return .failed(Self.interruptedText(interrupted))
        }
        // Any build's check, not only this one's: a copy still on the old build would otherwise
        // stage the build whose check is running, and install it again once that check refused it.
        if let pending = UpdateHealth.anyInFlight(layout: layout, now: Date()) {
            return .failed(Self.inFlightText(pending))
        }
        sweepLeftovers(now: Date())
        let fetched = Date()
        let parsed: (items: [UpdateFeedItem], dropped: [String])
        do {
            parsed = try UpdateFeed.parse(
                try await transport.fetch(feedURL, maximumBytes: UpdateFeed.maximumFeedBytes)
            )
        } catch {
            return .failed("feed: \(error)")
        }
        // Before anything is selected, and whatever is selected: a build the feed stopped
        // listing is not offered, even from a feed refused below.
        let withdrawn = recordListingAndWithdraw(
            listed: parsed.items.map(\.build), feedURL: feedURL, fetched: fetched
        )
        if let replay = floorRefusal(parsed.items, feedURL: feedURL) {
            return StageOutcome.refused(replay).noting(withdrawn)
        }
        return await select(parsed, publicKey: publicKey, feedURL: feedURL, downloads: downloads)
            .noting(withdrawn)
    }

    /// Under `update.lock`, when it is free: `incoming/` folders and `previous-aside-` bundles
    /// older than `leftoverAge`, which only a crashed process leaves. Busy skips the sweep.
    private func sweepLeftovers(now: Date) {
        guard case .success(let handle) = UpdateDirectoryLock.take(layout) else { return }
        defer { close(handle) }
        let files = FileManager.default
        func stale(_ url: URL) -> Bool {
            guard let modified = (try? files.attributesOfItem(atPath: url.path))?[.modificationDate] as? Date
            else { return false }
            return now.timeIntervalSince(modified) > Self.leftoverAge
        }
        let attempts = (try? files.contentsOfDirectory(at: layout.incoming, includingPropertiesForKeys: nil)) ?? []
        for attempt in attempts where stale(attempt) { try? files.removeItem(at: attempt) }
        rmdir(layout.incoming.path)
        let entries = (try? files.contentsOfDirectory(at: layout.directory, includingPropertiesForKeys: nil)) ?? []
        for aside in entries where aside.lastPathComponent.hasPrefix("previous-aside-") {
            // Aged by the time in its name, since a rename keeps the bundle's old modification
            // time; one named before the time was in the name is aged by its modification time.
            // `<epoch>-<uuid>.app` is six fields, the first all digits; a UUID alone is five, and
            // its first group may be digits too.
            let fields = aside.lastPathComponent.dropFirst("previous-aside-".count).split(separator: "-")
            let epoch = fields.count == 6 && fields[0].allSatisfy { ("0"..."9").contains($0) }
                ? TimeInterval(fields[0]) : nil
            let old = epoch.map { now.timeIntervalSince1970 - $0 > Self.leftoverAge } ?? stale(aside)
            if old { try? files.removeItem(at: aside) }
        }
    }

    static func inFlightText(_ pending: PendingHealth) -> String {
        "build \(pending.toBuild)'s health check, armed at \(pending.armedUTC), is in flight; nothing "
            + "is staged or installed until its watcher is done"
    }

    static func interruptedText(_ intent: InstallIntent) -> String {
        "the install of build \(intent.toBuild) at \(intent.startedUTC) was interrupted and is not "
            + "finished yet"
    }

    private func select(
        _ parsed: (items: [UpdateFeedItem], dropped: [String]), publicKey: String, feedURL: URL,
        downloads: Bool
    ) async -> StageOutcome {
        let selection = UpdateFeed.select(
            parsed.items, runningBuild: runningBuild, system: system, refused: installer.refusedBuilds()
        )
        guard case .newer(let item) = selection else {
            if case .current(let why) = selection {
                let dropped = parsed.dropped.isEmpty ? "" : "; dropped " + parsed.dropped.joined(separator: ", ")
                return .current(why + dropped)
            }
            return .current("no newer build")
        }
        if let record = installer.stagedRecord(), record.build == item.build,
            FileManager.default.fileExists(atPath: layout.stagedApp.path) {
            return downloads ? .staged(record) : .available(item)
        }
        // Said before any download: the final move would refuse it anyway, every day. A feed
        // whose newer builds are refused here leaves this Mac below its floor until the feed
        // lists a build above it, which republishing the last good code under a new build does.
        if let floor = installer.feedFloors()[feedURL.absoluteString],
            BuildNumber.compare(item.build, floor.build) == .orderedAscending {
            return .current("build \(item.build), the newest this Mac can take from this feed, is below "
                + "build \(floor.build), the newest whose archive verified from it here; nothing is "
                + "downloaded until the feed lists a build above it")
        }
        guard downloads else { return .available(item) }
        return await download(item, publicKey: publicKey, feedURL: feedURL)
    }

    /// Under `update.lock`, waiting up to `listingLockWait` for it: records what this feed URL
    /// listed (`writeListing`), so a download that finishes after this look stages nothing the
    /// feed stopped listing; lifts the withdrawal of a build listed again; and deletes a staged
    /// build the feed no longer lists, `staged/` and `staged.json`, so a build pulled from the feed
    /// is not offered from disk, remembering it in `withdrawn.json` until the deletion worked.
    /// Nothing is deleted while an install is interrupted, when `staged/` may hold the version
    /// that was installed, which the rollback needs. A lock still held after the wait changes
    /// nothing, and the note says so. Nil when there was nothing to say.
    private func recordListingAndWithdraw(listed builds: [String], feedURL: URL, fetched: Date) -> String? {
        let handle: Int32
        switch UpdateDirectoryLock.take(layout, waiting: Self.listingLockWait) {
        case .failure(let busy):
            return "what the feed lists is not recorded, and nothing it stopped listing is withdrawn, "
                + "until the next look: \(busy.text)"
        case .success(let taken): handle = taken
        }
        defer { close(handle) }
        // A response older than the recorded listing changes nothing: a later look already
        // decided from a newer one.
        guard installer.writeListing(builds, feedURL: feedURL, fetched: fetched) else { return nil }
        let listed = Set(builds)
        let remembered = installer.withdrawnBuilds()
        if !remembered.isDisjoint(with: listed) { installer.writeWithdrawn(remembered.subtracting(listed)) }
        guard let record = installer.stagedRecord(), !listed.contains(record.build),
            installer.interruptedInstall() == nil
        else { return nil }
        installer.writeWithdrawn(installer.withdrawnBuilds().union([record.build]))
        let files = FileManager.default
        do {
            let folder = layout.stagedApp.deletingLastPathComponent()
            if files.fileExists(atPath: folder.path) { try files.removeItem(at: folder) }
            try files.removeItem(at: layout.stagedRecord)
        } catch {
            return "build \(record.build), which the feed no longer lists, is not offered, and was not "
                + "deleted: " + error.localizedDescription
        }
        installer.writeWithdrawn(installer.withdrawnBuilds().subtracting([record.build]))
        return "deleted build \(record.build), which the feed no longer lists"
    }

    /// Nil when the feed's newest build is at least the floor this feed URL has here: the newest
    /// build from it whose archive's Ed25519 signature verified. The feed is not signed, so
    /// whoever controls its host could serve an older copy of it and offer a signed build older
    /// than the newest one released; a feed that went backwards is refused. Only verified builds
    /// raise the floor (`raiseFloor`), so an unsigned item with a huge build number, or one this
    /// macOS cannot run, raises nothing. Builds that are not build numbers are left out of the
    /// newest, and a floor that does not read or compare refuses nothing.
    private func floorRefusal(_ items: [UpdateFeedItem], feedURL: URL) -> String? {
        guard let floor = installer.feedFloors()[feedURL.absoluteString] else { return nil }
        let newest = items.map(\.build).filter { BuildNumber.components($0) != nil }
            .max { BuildNumber.compare($0, $1) == .orderedAscending }
        guard let newest, BuildNumber.compare(newest, floor.build) == .orderedAscending else { return nil }
        return "the feed's newest build is \(newest), older than build \(floor.build), whose archive "
            + "verified from this feed at \(floor.seenUTC)"
    }

    /// Records `build`, read from a bundle `verifyBundle` accepted, as this feed's floor when it is
    /// newer. Called under `update.lock`, and the floors are read again there, so two processes
    /// raising at once cannot lower or erase one another's.
    private func raiseFloor(to build: String, feedURL: URL) {
        var floors = installer.feedFloors()
        let key = feedURL.absoluteString
        if let floor = floors[key], BuildNumber.compare(build, floor.build) != .orderedDescending {
            return
        }
        floors[key] = FeedFloor(build: build, seenUTC: ISO8601DateFormatter().string(from: Date()))
        try? JSONEncoder().encode(floors).write(to: layout.feedFloor, options: .atomic)
    }

    private func download(_ item: UpdateFeedItem, publicKey: String, feedURL: URL) async -> StageOutcome {
        guard UpdateURLPolicy.allows(item.url) else {
            return .refused("the archive URL is not https: \(item.url.absoluteString)")
        }
        guard item.length <= Self.maximumArchiveBytes else {
            return .refused("the feed names \(item.length) bytes, past the limit")
        }
        let files = FileManager.default
        // This attempt's own folder: another process's download may be in `incoming/` too.
        let scratch = layout.incoming.appendingPathComponent(UUID().uuidString)
        do {
            try files.createDirectory(at: scratch, withIntermediateDirectories: true)
        } catch {
            return .failed("\(scratch.path): \(error.localizedDescription)")
        }
        defer {
            try? files.removeItem(at: scratch)
            // `incoming/` itself goes only when empty: `rmdir` refuses otherwise, so another
            // attempt that created its folder after a check could not lose it.
            rmdir(layout.incoming.path)
        }
        let archive = scratch.appendingPathComponent("archive.zip")
        do {
            // A byte past the feed's length already decides the refusal, so none is written.
            try await transport.download(item.url, to: archive, maximumBytes: item.length)
        } catch {
            return .failed("download: \(error)")
        }
        guard let bytes = try? Data(contentsOf: archive, options: .alwaysMapped) else {
            return .failed("the download could not be read back")
        }
        guard bytes.count == item.length else {
            return .refused("downloaded \(bytes.count) bytes and the feed names \(item.length)")
        }
        guard ArchiveSignature.verify(
            archive: bytes, signatureBase64: item.edSignature, publicKeyBase64: publicKey
        ) else {
            return .refused("build \(item.build): the archive's Ed25519 signature does not verify")
        }
        let unpacked = scratch.appendingPathComponent("unpacked")
        do {
            try unpack(archive, unpacked)
        } catch {
            return .failed("unpack: \(error)")
        }
        let contents = (try? files.contentsOfDirectory(atPath: unpacked.path)) ?? []
        guard contents.filter({ !$0.hasPrefix(".") }) == ["Downtimer.app"] else {
            return .refused("the archive contains \(contents.sorted()), not one Downtimer.app")
        }
        let candidate = unpacked.appendingPathComponent("Downtimer.app")
        let verdict = UpdateVerification.verifyBundle(
            at: candidate, expectedBuild: item.build,
            runningTeam: signing.runningTeamIdentifier(), reader: signing
        )
        if case .refused(let why) = verdict { return .refused("build \(item.build): \(why)") }
        let record = StagedRecord(
            build: item.build, shortVersion: item.shortVersion,
            stagedUTC: ISO8601DateFormatter().string(from: Date())
        )
        // After the awaited download, under the lock, and read again: an install that started or
        // was interrupted meanwhile may have left the installed version in `staged/`.
        let handle: Int32
        switch UpdateDirectoryLock.take(layout) {
        case .failure(let busy): return .failed("staging waits: \(busy.text)")
        case .success(let taken): handle = taken
        }
        defer { close(handle) }
        if let interrupted = installer.interruptedInstall() {
            return .failed(Self.interruptedText(interrupted))
        }
        if let pending = UpdateHealth.anyInFlight(layout: layout, now: Date()) {
            return .failed(Self.inFlightText(pending))
        }
        if installer.refusedBuilds().contains(item.build) {
            return .refused("build \(item.build) failed its health check here")
        }
        // Read again under the lock: a slower look may have selected from an older snapshot
        // while another staged something newer, which this must not replace.
        if let floor = installer.feedFloors()[feedURL.absoluteString],
            BuildNumber.compare(item.build, floor.build) == .orderedAscending {
            return .current("build \(item.build) is older than build \(floor.build), which verified "
                + "from this feed meanwhile; nothing was replaced")
        }
        // A later look may have found the build gone from the feed while this one downloaded it.
        if let listing = installer.feedListings()[feedURL.absoluteString], !listing.builds.contains(item.build) {
            return .current("build \(item.build) is not listed by the feed any more, as a later look "
                + "found; nothing was staged")
        }
        if let staged = installer.stagedRecord(), files.fileExists(atPath: layout.stagedApp.path),
            BuildNumber.compare(staged.build, item.build) == .orderedDescending {
            return .current("build \(staged.build), newer than build \(item.build), was staged "
                + "meanwhile; nothing was replaced")
        }
        // The floor only from a bundle `verifyBundle` accepted, by the build it states itself:
        // the feed's build number is unsigned, and a signed archive under a misstated number
        // must not raise it.
        // Raised only once the build is staged: a move that fails must not lock the feed out.
        let verified = UpdateInstaller.build(at: candidate)
        do {
            try? files.removeItem(at: layout.stagedApp)
            try files.createDirectory(
                at: layout.stagedApp.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            try files.moveItem(at: candidate, to: layout.stagedApp)
            try JSONEncoder().encode(record).write(to: layout.stagedRecord, options: .atomic)
        } catch {
            try? files.removeItem(at: layout.stagedRecord)
            return .failed("staging: \(error.localizedDescription)")
        }
        if let verified { raiseFloor(to: verified, feedURL: feedURL) }
        return .staged(record)
    }

    /// `ditto`, which keeps the extended attributes and resource forks a signed bundle relies on.
    static func dittoUnpack(_ archive: URL, _ destination: URL) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
        process.arguments = ["-x", "-k", archive.path, destination.path]
        try process.run()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw TransportError(description: "ditto exited \(process.terminationStatus)")
        }
    }
}

/// The swap in both directions, which the running app and the `--rollback` watcher share.
struct UpdateInstaller {
    enum InstallOutcome: Equatable {
        /// The new bundle is at the installed path; `note` names anything that did not go as
        /// planned and does not undo the swap.
        case swapped(note: String?)
        case deferred(String)
        case failed(String)
    }

    /// Why the watcher rolls back, which decides whether the build may be offered again.
    enum RollbackCause: Equatable {
        /// A probe answered false: refused for good.
        case failed
        /// The health check ran out of time: offered once more, refused the second time.
        case timedOut
    }

    /// What `recover` did, for the log and for the caller's next step.
    struct Recovery: Equatable {
        let note: String
        /// The health check was armed by this recovery, for `toBuild`.
        let armed: Bool
        let toBuild: String
        /// The new build is installed and a pending check names it, armed now or before: that
        /// build has to run and report, whichever copy is running.
        var awaitsReport = false
    }

    let layout: UpdateLayout
    let lockDirectory: URL
    /// Makes a file or a folder's entries durable (`UpdateDurability.flush`); a test records it.
    var flush: (URL) -> String? = UpdateDurability.flush

    /// Undoes an install whose relaunch started nothing, under the directory lock and every
    /// run lock, with no verdict, since the build never ran: the old build back at the installed
    /// path and the new one staged again. Journaled like the install: `install.json` and
    /// `staged.json` are written and flushed first, and to a recovery they read as an install put
    /// back, the old build installed and the new one in `previous/`, which it restages. The
    /// attempt's records stay until the exchange worked, so a failed exchange leaves the watcher
    /// judging what is installed, and the journal stays until the restage worked. Nil once the
    /// undo is committed, else why not.
    func undoAfterFailedRelaunch(attempt: PendingHealth) -> String? {
        let directory: Int32
        switch UpdateDirectoryLock.take(layout) {
        case .failure(let busy): return busy.text
        case .success(let taken): directory = taken
        }
        let handles: [Int32]
        switch UpdateRunLocks.takeAll(in: lockDirectory) {
        case .failure(let busy):
            // A light runs: the failure is recorded on the attempt, under `update.lock`, and its
            // watcher puts the install back once the lights finish, with no verdict.
            defer { close(directory) }
            guard var current = UpdateHealth.pending(in: layout), attempt.isAttempt(current) else { return busy.text }
            current.relaunchFailed = true
            try? JSONEncoder().encode(current).write(to: layout.pendingHealth, options: .atomic)
            _ = flush(layout.pendingHealth)
            return "\(busy.text); its watcher puts the install back once the lights finish"
        case .success(let taken): handles = [directory] + taken
        }
        defer { UpdateRunLocks.release(handles) }
        guard attempt.isAttempt(UpdateHealth.pending(in: layout)),
            Self.build(at: layout.installedApp) == attempt.toBuild,
            Self.build(at: layout.previousApp) == attempt.fromBuild
        else { return "the update directory changed since the install" }
        let files = FileManager.default
        let now = ISO8601DateFormatter().string(from: Date())
        let short = NSDictionary(contentsOf: layout.installedApp.appendingPathComponent("Contents/Info.plist"))?[
            "CFBundleShortVersionString"] as? String
        let record = StagedRecord(build: attempt.toBuild, shortVersion: short ?? attempt.toBuild, stagedUTC: now)
        let intent = InstallIntent(fromBuild: attempt.fromBuild, toBuild: attempt.toBuild, startedUTC: now,
                                   installedApp: layout.canonicalInstalledPath)
        func abandon(_ why: String) -> String {
            try? files.removeItem(at: layout.installIntent)
            try? files.removeItem(at: layout.stagedRecord)
            return why
        }
        do {
            try JSONEncoder().encode(intent).write(to: layout.installIntent, options: .atomic)
            try JSONEncoder().encode(record).write(to: layout.stagedRecord, options: .atomic)
        } catch {
            return abandon("before the undo: \(error.localizedDescription)")
        }
        if let failure = flush(layout.installIntent) ?? flush(layout.stagedRecord) ?? flush(layout.directory) {
            return abandon("the undo's record could not be made durable: \(failure); nothing was undone")
        }
        if let failure = BundleSwap.exchange(layout.installedApp, layout.previousApp) { return abandon(failure) }
        for leftover in [layout.pendingHealth, layout.rollbackAgent, layout.healthReport] {
            try? files.removeItem(at: leftover)
        }
        do {
            try files.createDirectory(
                at: layout.stagedApp.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            if files.fileExists(atPath: layout.stagedApp.path) { try files.removeItem(at: layout.stagedApp) }
            try files.moveItem(at: layout.previousApp, to: layout.stagedApp)
        } catch {
            return "restaging: \(error.localizedDescription); install.json is kept, and the next look "
                + "finishes the undo"
        }
        return commit()
    }

    /// Each feed URL's listing at its latest fetch; empty when none was recorded.
    func feedListings() -> [String: FeedListing] {
        guard let data = try? Data(contentsOf: layout.feedListing) else { return [:] }
        return (try? JSONDecoder().decode([String: FeedListing].self, from: data)) ?? [:]
    }

    /// Records what `feedURL` listed at a fetch that started at `fetched`, unless a later fetch
    /// is recorded already; one dated more than `UpdateHealth.clockSkew` past now is from
    /// a clock set wrong, and is written over. True when written. The caller holds `update.lock`.
    @discardableResult
    func writeListing(_ builds: [String], feedURL: URL, fetched: Date) -> Bool {
        var listings = feedListings()
        let key = feedURL.absoluteString
        let now = fetched.timeIntervalSince1970
        if let known = listings[key], known.fetched > now,
            known.fetched - Date().timeIntervalSince1970 <= UpdateHealth.clockSkew {
            return false
        }
        listings[key] = FeedListing(builds: builds, fetched: fetched.timeIntervalSince1970)
        try? JSONEncoder().encode(listings).write(to: layout.feedListing, options: .atomic)
        return true
    }

    /// Writes the verdict a rollback could not write, under the directory lock, then finishes
    /// that rollback: the failed build in `previous/` and the attempt's records go. Nil when
    /// there was nothing to retry or it worked, else why not.
    func retryUnrecordedVerdict() -> String? {
        guard let pending = UpdateHealth.pending(in: layout), let cause = pending.unrecordedVerdict else {
            return nil
        }
        let handle: Int32
        switch UpdateDirectoryLock.take(layout) {
        case .failure(let busy): return busy.text
        case .success(let taken): handle = taken
        }
        defer { close(handle) }
        guard let current = UpdateHealth.pending(in: layout), current.isAttempt(pending),
            current.unrecordedVerdict != nil
        else { return nil }
        return finishUnrecordedVerdict(current, cause: cause)
    }

    /// Under `update.lock`: writes the verdict, then removes the failed build in `previous/` and
    /// the attempt's records. Nil when it worked, else why not, with the marker kept.
    private func finishUnrecordedVerdict(_ pending: PendingHealth, cause: String) -> String? {
        if let failure = recordVerdict(
            build: pending.toBuild, cause: cause == "timedOut" ? .timedOut : .failed, attempt: pending
        ).failure {
            return failure
        }
        let files = FileManager.default
        if Self.build(at: layout.previousApp) == pending.toBuild { try? files.removeItem(at: layout.previousApp) }
        for leftover in [layout.pendingHealth, layout.rollbackAgent, layout.healthReport] {
            try? files.removeItem(at: leftover)
        }
        flushVerdictAndFolders()
        return nil
    }

    /// The verdict files and the folders a rollback changed, flushed as `install` flushes its
    /// own; a failure leaves what was written, which a look reads all the same.
    private func flushVerdictAndFolders() {
        let files = FileManager.default
        for url in [
            layout.refusedRecord, layout.timedOutRecord, layout.installedApp.deletingLastPathComponent(),
            layout.previousApp.deletingLastPathComponent(), layout.directory,
        ] where files.fileExists(atPath: url.path) {
            _ = flush(url)
        }
    }

    func stagedRecord() -> StagedRecord? {
        guard let data = try? Data(contentsOf: layout.stagedRecord) else { return nil }
        return try? JSONDecoder().decode(StagedRecord.self, from: data)
    }

    func refusedBuilds() -> Set<String> { builds(in: layout.refusedRecord) }

    func timedOutBuilds() -> Set<String> { Set(timedOutAttempts().keys) }

    /// Each build that timed out here, with the attempts it timed out in. A list of builds, as
    /// an earlier form of this file was, counts each as one attempt.
    func timedOutAttempts() -> [String: Set<String>] {
        guard let data = try? Data(contentsOf: layout.timedOutRecord) else { return [:] }
        if let attempts = try? JSONDecoder().decode([String: Set<String>].self, from: data) { return attempts }
        let builds = (try? JSONDecoder().decode([String].self, from: data)) ?? []
        return Dictionary(uniqueKeysWithValues: builds.map { ($0, ["earlier"]) })
    }

    /// Records a verdict: `.failed` into `refused.json`; `.timedOut` into `timed-out.json` with
    /// its attempt, in one write, then into `refused.json` once two attempts timed out. Running
    /// it again for the same attempt changes nothing, so a crash anywhere in it, or after it,
    /// never counts an attempt twice. `once` is true for a first timeout.
    func recordVerdict(
        build: String, cause: RollbackCause, attempt: PendingHealth?
    ) -> (failure: String?, once: Bool) {
        var refuse = cause == .failed
        if cause == .timedOut {
            var attempts = timedOutAttempts()
            attempts[build, default: []].insert(attempt?.attemptID ?? UUID().uuidString)
            guard (try? JSONEncoder().encode(attempts).write(to: layout.timedOutRecord, options: .atomic)) != nil
            else { return ("build \(build) could not be recorded in timed-out.json", false) }
            refuse = (attempts[build]?.count ?? 0) >= 2
            if !refuse { return (nil, true) }
        }
        let refused = refusedBuilds().union([build]).sorted()
        guard refuse, (try? JSONEncoder().encode(refused).write(to: layout.refusedRecord, options: .atomic)) != nil
        else { return ("build \(build) could not be recorded in refused.json", false) }
        return (nil, false)
    }

    private func builds(in record: URL) -> Set<String> {
        guard let data = try? Data(contentsOf: record),
            let builds = try? JSONDecoder().decode([String].self, from: data)
        else { return [] }
        return Set(builds)
    }

    /// The install a crash interrupted, nil when none was.
    func interruptedInstall() -> InstallIntent? {
        guard let data = try? Data(contentsOf: layout.installIntent) else { return nil }
        return try? JSONDecoder().decode(InstallIntent.self, from: data)
    }

    func withdrawnBuilds() -> Set<String> { builds(in: layout.withdrawnRecord) }

    func writeWithdrawn(_ builds: Set<String>) {
        if builds.isEmpty {
            try? FileManager.default.removeItem(at: layout.withdrawnRecord)
            return
        }
        try? FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        try? JSONEncoder().encode(builds.sorted()).write(to: layout.withdrawnRecord, options: .atomic)
    }

    /// Each feed URL's floor; empty when none was recorded or the file does not read.
    func feedFloors() -> [String: FeedFloor] {
        guard let data = try? Data(contentsOf: layout.feedFloor) else { return [:] }
        return (try? JSONDecoder().decode([String: FeedFloor].self, from: data)) ?? [:]
    }

    /// A bundle's `CFBundleVersion`, nil when its Info.plist does not read.
    static func build(at bundle: URL) -> String? {
        NSDictionary(contentsOf: bundle.appendingPathComponent("Contents/Info.plist"))?["CFBundleVersion"]
            as? String
    }

    /// Swaps the staged bundle into the installed path and arms the health check, under the
    /// directory lock and every run lock, as one transaction: it ends with the new build
    /// installed, the old one in `previous/` and the watcher armed, or with nothing changed and
    /// the new build still staged.
    ///
    /// `previous/` is emptied before the swap, so the move after it meets nothing in the way, and
    /// a move that fails anyway swaps back: a swap with no previous version kept would leave a
    /// watcher with nothing to roll back to. `install.json` is written before the swap and
    /// removed at the end, so a crash between the steps leaves a record `recover` finishes from.
    /// The locks are held until the health check is armed or the swap undone, so a light that
    /// starts in between cannot leave the undo with a busy lock. What the install acts on, the
    /// staged record and the interrupted install, is read again once the locks are held.
    func install(signing: SigningReader, arm: (_ from: String, _ to: String) -> String?) -> InstallOutcome {
        guard let verified = stagedRecord(),
            FileManager.default.fileExists(atPath: layout.stagedApp.path)
        else { return .failed("nothing is staged") }
        if let interrupted = interruptedInstall() {
            return .failed(UpdateStager.interruptedText(interrupted))
        }
        // Asked again: the bundle sat on disk since it was staged, writable by this user.
        let verdict = UpdateVerification.verifyBundle(
            at: layout.stagedApp, expectedBuild: verified.build,
            runningTeam: signing.runningTeamIdentifier(), reader: signing
        )
        if case .refused(let why) = verdict { return .failed("the staged bundle: \(why)") }
        let handles: [Int32]
        // `checks.lock` too: a scheduled check asleep in its start delay defers the swap, and the
        // automatic restart's retry timer, or the next click, asks again.
        switch UpdateDirectoryLock.takeWithRunLocks(layout, lockDirectory: lockDirectory, waitingChecks: true) {
        case .failure(let busy): return .deferred(busy.text)
        case .success(let taken): handles = taken
        }
        defer { UpdateRunLocks.release(handles) }
        if let interrupted = interruptedInstall() {
            return .failed(UpdateStager.interruptedText(interrupted))
        }
        guard let record = stagedRecord(), record == verified,
            Self.build(at: layout.stagedApp) == verified.build
        else { return .failed("the staged build changed while it was verified") }
        if withdrawnBuilds().contains(record.build) {
            return .failed("build \(record.build) was withdrawn from the feed")
        }
        if refusedBuilds().contains(record.build) {
            return .failed("build \(record.build) failed its health check here")
        }
        guard let fromBuild = Self.build(at: layout.installedApp) else {
            return .failed("the installed copy's build does not read")
        }
        // Read on disk, under the locks: a process started before another copy installed a newer
        // build still offers what it staged, which would be a downgrade.
        guard BuildNumber.compare(record.build, fromBuild) == .orderedDescending else {
            return .failed("build \(record.build) is not newer than the installed build \(fromBuild)")
        }
        // A second install now would empty `previous/`, the copy the watcher rolls back to, and
        // replace its pending record; that watcher may be the previous build's code, which does
        // not take `update.lock`.
        if let pending = UpdateHealth.anyInFlight(layout: layout, now: Date()) {
            return .failed(UpdateStager.inFlightText(pending))
        }
        let files = FileManager.default
        // An earlier attempt's record, out of flight: gone before this attempt writes its own,
        // so a recovery never takes it for this one's.
        if UpdateHealth.pending(in: layout) != nil {
            for leftover in [layout.pendingHealth, layout.healthReport, layout.rollbackAgent] {
                try? files.removeItem(at: leftover)
            }
        }
        do {
            if files.fileExists(atPath: layout.previousApp.path) {
                try files.removeItem(at: layout.previousApp)
            }
            try files.createDirectory(
                at: layout.previousApp.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            let intent = InstallIntent(
                fromBuild: fromBuild, toBuild: record.build,
                startedUTC: ISO8601DateFormatter().string(from: Date()),
                installedApp: layout.canonicalInstalledPath
            )
            try JSONEncoder().encode(intent).write(to: layout.installIntent, options: .atomic)
        } catch {
            return .failed("before the swap: \(error.localizedDescription)")
        }
        // The journal and the folder entry that names it reach the disk before the exchange,
        // so a power loss after the swap still finds the journal that explains it.
        if let failure = flush(layout.installIntent) ?? flush(layout.directory) {
            try? files.removeItem(at: layout.installIntent)
            return .failed("the install record could not be made durable: \(failure); nothing was swapped")
        }
        if let failure = BundleSwap.exchange(layout.installedApp, layout.stagedApp) {
            try? files.removeItem(at: layout.installIntent)
            return .failed(failure)
        }
        // `staged/Downtimer.app` is now the version that was installed: it becomes the previous one.
        do {
            try files.moveItem(at: layout.stagedApp, to: layout.previousApp)
        } catch {
            let kept = "the previous version could not be kept: \(error.localizedDescription)"
            if let back = BundleSwap.exchange(layout.installedApp, layout.stagedApp) {
                return .failed("\(kept); swapping back failed too, and the next launch finishes "
                    + "it: \(back)")
            }
            if let failure = commit() {
                return .failed("\(kept); the swap was undone, and install.json is kept until that is "
                    + "durable: \(failure)")
            }
            return .failed("\(kept); the swap was undone")
        }
        if let armFailure = arm(fromBuild, record.build) {
            let why = "the health check could not be armed: \(armFailure)"
            if let undo = putBack() {
                return .failed("\(why); putting the install back failed, and the next launch "
                    + "finishes it: \(undo)")
            }
            return .failed("\(why); the install was put back")
        }
        try? files.removeItem(at: layout.stagedRecord)
        if let failure = commit() {
            return .swapped(note: "install.json is kept until what it records is durable: \(failure); "
                + "the next look finishes it")
        }
        return .swapped(note: nil)
    }

    /// The step every install, recovery and undo ends with: the records it leaves and the
    /// folders it changed are flushed, so the swap, the moves and the armed records reach the
    /// disk before the journal that explains them goes, and then `install.json` is removed. Nil
    /// once it is; otherwise the journal stays, and the next recovery commits again.
    private func commit() -> String? {
        let files = FileManager.default
        let records = [layout.pendingHealth, layout.rollbackAgent, layout.stagedRecord]
        let folders = [
            layout.installedApp.deletingLastPathComponent(), layout.previousApp.deletingLastPathComponent(),
            layout.stagedApp.deletingLastPathComponent(), layout.directory,
        ]
        for url in records + folders where files.fileExists(atPath: url.path) {
            if let failure = flush(url) { return failure }
        }
        do {
            try files.removeItem(at: layout.installIntent)
        } catch {
            return error.localizedDescription
        }
        return nil
    }

    /// Under the locks `install` holds: the previous version at the installed path again and the
    /// new one staged, as if the restart had not been chosen. Not a rollback, which would refuse
    /// the build for a failure that is not the build's. The pending record goes first, so a
    /// watcher that did start finds nothing to judge. Nil when it worked, else the reason.
    private func putBack() -> String? {
        let files = FileManager.default
        for leftover in [layout.pendingHealth, layout.rollbackAgent] {
            try? files.removeItem(at: leftover)
        }
        if let failure = BundleSwap.exchange(layout.installedApp, layout.previousApp) {
            return failure
        }
        do {
            try files.moveItem(at: layout.previousApp, to: layout.stagedApp)
        } catch {
            return "restaging: \(error.localizedDescription)"
        }
        return commit().map { "install.json is kept until the put-back is durable: \($0)" }
    }

    /// Moves `bundle` into `previous/`. Whatever is already there is renamed aside first and
    /// removed only once the move worked, and nothing is removed on a failure, so the old
    /// version is never in neither place. Nil when it worked, else the reason.
    private func keepAsPrevious(_ bundle: URL) -> String? {
        let files = FileManager.default
        // The time is in the name: a rename keeps the bundle's own, older modification time.
        let aside = layout.directory.appendingPathComponent(
            "previous-aside-\(Int(Date().timeIntervalSince1970))-\(UUID().uuidString).app")
        do {
            try files.createDirectory(
                at: layout.previousApp.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            if files.fileExists(atPath: layout.previousApp.path) {
                try files.moveItem(at: layout.previousApp, to: aside)
            }
            try files.moveItem(at: bundle, to: layout.previousApp)
        } catch {
            if files.fileExists(atPath: aside.path), !files.fileExists(atPath: layout.previousApp.path) {
                try? files.moveItem(at: aside, to: layout.previousApp)
            }
            return error.localizedDescription
        }
        try? files.removeItem(at: aside)
        return nil
    }

    /// Finishes an install a crash interrupted, read from `install.json` and the builds on disk.
    /// Nil when nothing was interrupted, else what was done. `install.json` stays until a
    /// rollback copy is secured, so a recovery that fails is tried again.
    ///
    /// - The new build is installed: the swap happened. The old version is moved to `previous/`
    ///   if it is still in `staged/`; a move that fails keeps `install.json` and `staged.json`.
    ///   Then the health check is armed, unless `health-pending.json` already names the new
    ///   build: an attempt is then in flight, and arming again would replace its time and delete
    ///   its report, so `ensureWatcher` starts a watcher for it if none runs, and a failure there
    ///   keeps `install.json`.
    /// - The old build is installed: the swap never happened or was put back. The new build is
    ///   moved back to `staged/` if it is in `previous/`, and stays offered.
    /// - Neither: a build was installed by hand. Nothing is moved, a pending health check for the
    ///   new build is disarmed so no watcher swaps over it, and `install.json` is removed.
    ///
    /// Taken under the directory lock and every run lock, like the install.
    func recover(
        arm: (_ from: String, _ to: String) -> String?, ensureWatcher: () -> String? = { nil }
    ) -> Recovery? {
        guard let observed = interruptedInstall(), isThisCopys(observed) else { return nil }
        let handles: [Int32]
        switch UpdateDirectoryLock.takeWithRunLocks(layout, lockDirectory: lockDirectory) {
        case .failure(let busy):
            return Recovery(
                note: "the install of build \(observed.toBuild) was interrupted; finishing it waits: "
                    + busy.text, armed: false, toBuild: observed.toBuild
            )
        case .success(let taken): handles = taken
        }
        defer { UpdateRunLocks.release(handles) }
        guard let intent = interruptedInstall(), isThisCopys(intent) else { return nil }
        let files = FileManager.default
        let installed = Self.build(at: layout.installedApp)
        let interrupted = "the install of build \(intent.toBuild) at \(intent.startedUTC) was interrupted"
        func note(_ text: String, armed: Bool = false, awaitsReport: Bool = false) -> Recovery {
            Recovery(note: text, armed: armed, toBuild: intent.toBuild, awaitsReport: awaitsReport)
        }
        // The journal goes only through the commit, as at the end of an install.
        func finish(_ text: String, armed: Bool = false, awaitsReport: Bool = false) -> Recovery {
            guard let failure = commit() else { return note(text, armed: armed, awaitsReport: awaitsReport) }
            return note("\(text); install.json is kept until what it records is durable: \(failure)",
                        armed: armed, awaitsReport: awaitsReport)
        }
        if installed == intent.toBuild {
            if Self.build(at: layout.previousApp) != intent.fromBuild {
                guard Self.build(at: layout.stagedApp) == intent.fromBuild else {
                    return finish("\(interrupted) after the swap, and build \(intent.fromBuild) is not "
                        + "kept, so build \(intent.toBuild) stays installed with no health check")
                }
                if let failure = keepAsPrevious(layout.stagedApp) {
                    return note("\(interrupted) after the swap, and build \(intent.fromBuild) could not "
                        + "be moved to previous/: \(failure); it stays in staged/, and the next look "
                        + "tries again")
                }
            }
            if stagedRecord()?.build == intent.toBuild { try? files.removeItem(at: layout.stagedRecord) }
            if UpdateHealth.pending(in: layout)?.toBuild == intent.toBuild {
                // The record is not proof of a watcher: it is written before the bootstrap.
                if let failure = ensureWatcher() {
                    return note("\(interrupted) after its health check was armed, and its watcher "
                        + "could not be started: \(failure); the next look tries again")
                }
                return finish("\(interrupted) after its health check was armed; that check goes on, "
                    + "with a watcher", awaitsReport: true)
            }
            // The install's commit failed after its check was armed, and the watcher has since
            // accepted the build: arming again would delete that report. No record with the new
            // build installed and a final report from after the install started means accepted,
            // `unprobed` included, since a rollback swaps the build out and a failed one keeps
            // the record.
            let formatter = ISO8601DateFormatter()
            if let report = UpdateHealth.report(in: layout), report.build == intent.toBuild, report.isFinal,
                report.daemonImports != false, report.checksDryRun != false, report.timedOut != true,
                let up = formatter.date(from: report.menubarUTC),
                let started = formatter.date(from: intent.startedUTC), up >= started {
                return finish("\(interrupted) after its health check passed; nothing is armed again")
            }
            if let failure = arm(intent.fromBuild, intent.toBuild) {
                return note("\(interrupted) after the swap, and its health check could not be armed: "
                    + "\(failure); the next look tries again")
            }
            return finish("\(interrupted) after the swap; its health check is armed now", armed: true,
                          awaitsReport: true)
        }
        if installed == intent.fromBuild {
            // A rollback swapped back with its verdict unrecorded: the verdict first, since
            // restaging the failed build and disarming its marker would offer it again.
            if let pending = UpdateHealth.pending(in: layout), pending.toBuild == intent.toBuild,
                let cause = pending.unrecordedVerdict {
                if let failure = finishUnrecordedVerdict(pending, cause: cause) {
                    return note("\(interrupted), and build \(intent.toBuild)'s rollback verdict is still not "
                        + "recorded: \(failure); the next look tries again")
                }
                return finish("\(interrupted), and build \(intent.toBuild) was rolled back; its verdict is "
                    + "recorded now")
            }
            if Self.build(at: layout.stagedApp) != intent.toBuild,
                Self.build(at: layout.previousApp) == intent.toBuild {
                // Only once the new build is back in `staged/` is the journal finished: the next
                // install empties `previous/`, and with it the only copy of the new build.
                do {
                    try files.createDirectory(
                        at: layout.stagedApp.deletingLastPathComponent(), withIntermediateDirectories: true
                    )
                    // Not the new build, and the old one is installed: nothing is lost.
                    if files.fileExists(atPath: layout.stagedApp.path) {
                        try files.removeItem(at: layout.stagedApp)
                    }
                    try files.moveItem(at: layout.previousApp, to: layout.stagedApp)
                } catch {
                    return note("\(interrupted) before it finished, and build \(intent.fromBuild) is "
                        + "installed; build \(intent.toBuild) could not be moved back to staged/: "
                        + "\(error.localizedDescription); it stays in previous/, and the next look "
                        + "tries again")
                }
            }
            disarm(intent.toBuild)
            let staged = Self.build(at: layout.stagedApp) == intent.toBuild
                && stagedRecord()?.build == intent.toBuild
            return finish("\(interrupted) before it finished, and build \(intent.fromBuild) is installed; "
                + "build \(intent.toBuild) " + (staged ? "stays staged" : "is not staged any more"))
        }
        disarm(intent.toBuild)
        if let record = stagedRecord(), Self.build(at: layout.stagedApp) != record.build {
            try? files.removeItem(at: layout.stagedRecord)
        }
        return finish("\(interrupted), and build \(installed ?? "unreadable") is installed, neither "
            + "\(intent.fromBuild) nor \(intent.toBuild): taken as installed by hand, so nothing is "
            + "rolled back and updates go on")
    }

    /// A journal names the installed path it was written for; one for another path, a copy that
    /// shared this folder, is not this copy's to finish. One without a path is from a build
    /// before the field, and is taken as this copy's, as it always was.
    private func isThisCopys(_ intent: InstallIntent) -> Bool {
        guard let path = intent.installedApp else { return true }
        return URL(fileURLWithPath: path).resolvingSymlinksInPath().standardizedFileURL.path
            == layout.canonicalInstalledPath
    }

    /// Removes a pending health check for `build`, so no watcher judges a build that is not
    /// the one installed.
    private func disarm(_ build: String) {
        guard UpdateHealth.pending(in: layout)?.toBuild == build else { return }
        for leftover in [layout.pendingHealth, layout.rollbackAgent] {
            try? FileManager.default.removeItem(at: leftover)
        }
    }

    /// Swaps the previous version back into the installed path and removes the build it
    /// replaces, recording it as refused for `.failed`, and for `.timedOut` the second time an
    /// attempt runs out of time. `deferred` while a light runs; the caller waits and asks again.
    ///
    /// Under the locks, in this order. With `attempt`, the pending record must still be that
    /// attempt and `previous/` must hold its `fromBuild`: a watcher whose attempt was armed
    /// again, put back or replaced swaps nothing. The installed build must be the one judged
    /// (`attempt`'s `toBuild`, or `expectedInstalled`), so a build installed by hand meanwhile
    /// is not swapped out. The verdict is written before the swap (`recordVerdict`, which counts
    /// a timeout once per attempt), so a crash after it loses nothing. A verdict that could not
    /// be written keeps the failed build in `previous/` and the pending record, marked with the
    /// cause, which holds updates off until a look writes it. Then the swap, and the attempt's
    /// records are removed before the locks are released: once they are, another copy may
    /// install and arm, and its records are not this attempt's.
    func rollBack(
        cause: RollbackCause = .failed, attempt: PendingHealth? = nil, expectedInstalled: String? = nil
    ) -> InstallOutcome {
        guard FileManager.default.fileExists(atPath: layout.previousApp.path) else {
            return .failed("no previous version is kept")
        }
        let handles: [Int32]
        switch UpdateDirectoryLock.takeWithRunLocks(layout, lockDirectory: lockDirectory) {
        case .failure(let busy): return .deferred(busy.text)
        case .success(let taken): handles = taken
        }
        defer { UpdateRunLocks.release(handles) }
        let current = UpdateHealth.pending(in: layout)
        if let attempt {
            guard attempt.isAttempt(current) else {
                return .failed("the pending check is not this watcher's attempt any more; nothing was "
                    + "rolled back")
            }
            let previous = Self.build(at: layout.previousApp)
            guard previous == attempt.fromBuild else {
                return .failed("previous/ holds build \(previous ?? "unreadable"), not \(attempt.fromBuild); "
                    + "nothing was rolled back")
            }
        }
        let installed = Self.build(at: layout.installedApp)
        if let expected = attempt?.toBuild ?? expectedInstalled, installed != expected {
            return .failed("the installed build is \(installed ?? "unreadable"), not \(expected); "
                + "nothing was rolled back")
        }
        let files = FileManager.default
        var notes: [String] = []
        var recorded = false
        if let failed = installed {
            let verdict = recordVerdict(build: failed, cause: cause, attempt: attempt)
            if let failure = verdict.failure {
                notes.append(failure)
            } else {
                recorded = true
                // On disk before the swap it explains.
                flushVerdictAndFolders()
                if verdict.once { notes.append("build \(failed) ran out of time once, and may be offered again") }
            }
        }
        if let failure = BundleSwap.exchange(layout.installedApp, layout.previousApp) {
            return .failed(failure)
        }
        if recorded {
            do {
                try files.removeItem(at: layout.previousApp)
            } catch {
                notes.append("the failed build was not removed: \(error.localizedDescription)")
            }
        } else {
            notes.append("the failed build is kept in previous/, since its verdict was not recorded")
        }
        if let attempt, attempt.isAttempt(UpdateHealth.pending(in: layout)) {
            if recorded {
                if UpdateHealth.report(in: layout)?.build == attempt.toBuild {
                    try? files.removeItem(at: layout.healthReport)
                }
                try? files.removeItem(at: layout.pendingHealth)
                try? files.removeItem(at: layout.rollbackAgent)
            } else if var marked = current {
                marked.unrecordedVerdict = cause == .timedOut ? "timedOut" : "failed"
                try? JSONEncoder().encode(marked).write(to: layout.pendingHealth, options: .atomic)
                _ = flush(layout.pendingHealth)
            }
        }
        flushVerdictAndFolders()
        return .swapped(note: notes.isEmpty ? nil : notes.joined(separator: "; "))
    }
}

/// `fcntl(F_FULLFSYNC)` on a file or a folder, opened with `open(O_RDONLY)`, falling back to
/// `fsync` where the volume refuses it; on APFS plain `fsync` does not ask the drive to write
/// its cache. A folder is flushed for its entries, which is how a rename or a new file in it
/// lasts a power loss. Nil when it worked, else why not: an install stops before its swap when
/// its journal is not durable, and a commit keeps the journal while what it records is not.
enum UpdateDurability {
    static func flush(_ url: URL) -> String? {
        let descriptor = open(url.path, O_RDONLY)
        guard descriptor >= 0 else { return "\(url.path): \(String(cString: strerror(errno)))" }
        defer { close(descriptor) }
        guard fcntl(descriptor, F_FULLFSYNC) == -1 else { return nil }
        guard fsync(descriptor) == 0 else { return "\(url.path): \(String(cString: strerror(errno)))" }
        return nil
    }
}
