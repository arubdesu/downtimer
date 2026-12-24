import Foundation

/// Where the experimental updater keeps its files: one hidden directory beside the installed app.
///
/// Beside it rather than inside it, because an edit inside a sealed bundle breaks its signature,
/// and beside it rather than in the support directory, because `renamex_np` swaps two names only
/// on one volume. `.noindex` keeps Spotlight from listing a second copy of the app.
struct UpdateLayout: Equatable {
    static let directoryName = ".Downtimer-update.noindex"
    let installedApp: URL

    var directory: URL {
        installedApp.deletingLastPathComponent().appendingPathComponent(Self.directoryName)
    }
    /// Scratch for one download and unpack; emptied before every attempt.
    var incoming: URL { directory.appendingPathComponent("incoming") }
    var stagedApp: URL { directory.appendingPathComponent("staged/Downtimer.app") }
    var stagedRecord: URL { directory.appendingPathComponent("staged.json") }
    /// Exactly one previous version, kept for the rollback.
    var previousApp: URL { directory.appendingPathComponent("previous/Downtimer.app") }
    var pendingHealth: URL { directory.appendingPathComponent("health-pending.json") }
    var healthReport: URL { directory.appendingPathComponent("health.json") }
    /// Builds that failed their health check on this Mac, which are never staged again.
    var refusedRecord: URL { directory.appendingPathComponent("refused.json") }
    var rollbackAgent: URL { directory.appendingPathComponent("rollback-agent.plist") }
}

/// What staging recorded about the bundle waiting in `staged/`.
struct StagedRecord: Codable, Equatable {
    let build: String
    let shortVersion: String
    let stagedUTC: String
}

/// The network half, behind a protocol so tests serve fixtures and never reach the network.
protocol UpdateTransport {
    func fetch(_ url: URL) async throws -> Data
    func download(_ url: URL, to destination: URL) async throws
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
    private let session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.urlCache = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: configuration)
    }()

    func fetch(_ url: URL) async throws -> Data {
        let (data, response) = try await session.data(from: url)
        try Self.requireOK(response, url)
        return data
    }

    func download(_ url: URL, to destination: URL) async throws {
        let (temporary, response) = try await session.download(from: url)
        try Self.requireOK(response, url)
        try FileManager.default.moveItem(at: temporary, to: destination)
    }

    private static func requireOK(_ response: URLResponse, _ url: URL) throws {
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            throw TransportError(description: "\(url.absoluteString) answered \(code)")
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

    enum StageOutcome: Equatable {
        case staged(StagedRecord)
        case current(String)
        case refused(String)
        case failed(String)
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

    func stage(feedURL: URL) async -> StageOutcome {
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
        let parsed: (items: [UpdateFeedItem], dropped: [String])
        do {
            parsed = try UpdateFeed.parse(try await transport.fetch(feedURL))
        } catch {
            return .failed("feed: \(error)")
        }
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
            return .staged(record)
        }
        return await download(item, publicKey: publicKey)
    }

    private func download(_ item: UpdateFeedItem, publicKey: String) async -> StageOutcome {
        guard UpdateURLPolicy.allows(item.url) else {
            return .refused("the archive URL is not https: \(item.url.absoluteString)")
        }
        guard item.length <= Self.maximumArchiveBytes else {
            return .refused("the feed names \(item.length) bytes, past the limit")
        }
        let files = FileManager.default
        try? files.removeItem(at: layout.incoming)
        do {
            try files.createDirectory(at: layout.incoming, withIntermediateDirectories: true)
        } catch {
            return .failed("\(layout.incoming.path): \(error.localizedDescription)")
        }
        defer { try? files.removeItem(at: layout.incoming) }
        let archive = layout.incoming.appendingPathComponent("archive.zip")
        do {
            try await transport.download(item.url, to: archive)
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
        let unpacked = layout.incoming.appendingPathComponent("unpacked")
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
        /// The new bundle is at the installed path; `note` names anything about the previous copy
        /// that did not go as planned, which does not undo the swap.
        case swapped(note: String?)
        case deferred(String)
        case failed(String)
    }

    let layout: UpdateLayout
    let lockDirectory: URL

    func stagedRecord() -> StagedRecord? {
        guard let data = try? Data(contentsOf: layout.stagedRecord) else { return nil }
        return try? JSONDecoder().decode(StagedRecord.self, from: data)
    }

    func refusedBuilds() -> Set<String> {
        guard let data = try? Data(contentsOf: layout.refusedRecord),
            let builds = try? JSONDecoder().decode([String].self, from: data)
        else { return [] }
        return Set(builds)
    }

    /// Swaps the staged bundle into the installed path while every run lock is held, then keeps
    /// what was installed as the one previous version.
    func install(signing: SigningReader) -> InstallOutcome {
        guard let record = stagedRecord(),
            FileManager.default.fileExists(atPath: layout.stagedApp.path)
        else { return .failed("nothing is staged") }
        // Asked again: the bundle sat on disk since it was staged, writable by this user.
        let verdict = UpdateVerification.verifyBundle(
            at: layout.stagedApp, expectedBuild: record.build,
            runningTeam: signing.runningTeamIdentifier(), reader: signing
        )
        if case .refused(let why) = verdict { return .failed("the staged bundle: \(why)") }
        let handles: [Int32]
        switch UpdateRunLocks.takeAll(in: lockDirectory) {
        case .failure(let busy): return .deferred(busy.text)
        case .success(let taken): handles = taken
        }
        defer { UpdateRunLocks.release(handles) }
        if let failure = BundleSwap.exchange(layout.installedApp, layout.stagedApp) {
            return .failed(failure)
        }
        // `staged/Downtimer.app` is now the version that was installed: it becomes the previous one.
        try? FileManager.default.removeItem(at: layout.stagedRecord)
        return .swapped(note: keepAsPrevious(layout.stagedApp))
    }

    /// Puts back what `install` did when the health check could not be armed: the previous version
    /// at the installed path again, and the new one staged, as if the restart had not been chosen.
    /// Not a rollback, which would refuse the build for a failure that is not the build's.
    func undoInstall(_ record: StagedRecord) -> String? {
        let handles: [Int32]
        switch UpdateRunLocks.takeAll(in: lockDirectory) {
        case .failure(let busy): return busy.text
        case .success(let taken): handles = taken
        }
        defer { UpdateRunLocks.release(handles) }
        if let failure = BundleSwap.exchange(layout.installedApp, layout.previousApp) {
            return failure
        }
        do {
            try FileManager.default.moveItem(at: layout.previousApp, to: layout.stagedApp)
            try JSONEncoder().encode(record).write(to: layout.stagedRecord, options: .atomic)
        } catch {
            return "restaging: \(error.localizedDescription)"
        }
        return nil
    }

    /// Moves `bundle` to `previous/`, replacing whatever was there, so exactly one is kept.
    private func keepAsPrevious(_ bundle: URL) -> String? {
        let files = FileManager.default
        do {
            if files.fileExists(atPath: layout.previousApp.path) {
                try files.removeItem(at: layout.previousApp)
            }
            try files.createDirectory(
                at: layout.previousApp.deletingLastPathComponent(), withIntermediateDirectories: true
            )
            try files.moveItem(at: bundle, to: layout.previousApp)
            return nil
        } catch {
            return "the previous version was not kept: \(error.localizedDescription)"
        }
    }

    /// Swaps the previous version back into the installed path, records the build it replaces as
    /// refused, and removes that build. `deferred` while a light runs; the caller waits and asks again.
    func rollBack() -> InstallOutcome {
        guard FileManager.default.fileExists(atPath: layout.previousApp.path) else {
            return .failed("no previous version is kept")
        }
        let handles: [Int32]
        switch UpdateRunLocks.takeAll(in: lockDirectory) {
        case .failure(let busy): return .deferred(busy.text)
        case .success(let taken): handles = taken
        }
        defer { UpdateRunLocks.release(handles) }
        if let failure = BundleSwap.exchange(layout.installedApp, layout.previousApp) {
            return .failed(failure)
        }
        let info = NSDictionary(contentsOf: layout.previousApp.appendingPathComponent("Contents/Info.plist"))
        var note: String?
        if let failed = info?["CFBundleVersion"] as? String {
            let refused = (refusedBuilds().union([failed])).sorted()
            if (try? JSONEncoder().encode(refused).write(to: layout.refusedRecord, options: .atomic)) == nil {
                note = "build \(failed) could not be recorded as refused"
            }
        }
        do {
            try FileManager.default.removeItem(at: layout.previousApp)
        } catch {
            note = [note, "the failed build was not removed: \(error.localizedDescription)"]
                .compactMap { $0 }.joined(separator: "; ")
        }
        return .swapped(note: note)
    }
}
