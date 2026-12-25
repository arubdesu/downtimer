import Foundation

/// Mirrors the dependencies.json the daemon publishes beside status.json.
///
/// The Preferences window renders this rather than keeping its own copy of the version floors
/// and paths, so what a user reads is exactly what the daemon enforced on this machine.
struct DependencyManifest: Decodable, Equatable {
    let schema: Int
    let generatedUTC: String
    /// Unique per publication, so two written in the same second are still told apart, which
    /// `generated_utc`'s whole seconds cannot do. Nil from a daemon that predates the field.
    let publicationID: String?
    let preferencesDomain: String
    let preferencesBackend: String
    /// How many settings the daemon's essentials table fixes. Nil when the field is absent.
    let essentialsValues: Int?
    /// Which preference keys the essentials table fixes, sorted. Nil when the field is absent,
    /// which says nothing about the table: the switch cannot be turned on and no control reads
    /// as fixed.
    let essentialsKeys: [String]?
    let tools: [DependencyTool]

    enum CodingKeys: String, CodingKey {
        case schema
        case generatedUTC = "generated_utc"
        case publicationID = "publication_id"
        case preferencesDomain = "preferences_domain"
        case preferencesBackend = "preferences_backend"
        case essentialsValues = "essentials_values"
        case essentialsKeys = "essentials_keys"
        case tools
    }

    static var url: URL {
        StatusStore.supportDirectory.appendingPathComponent("dependencies.json")
    }

    /// The `schema` `dependencies.manifest_report` writes.
    static let supportedSchema = 1

    /// Whether `other` is this same publication rather than a later one. By `publication_id`
    /// when both have it, and by `generated_utc` otherwise, which reads two publications in
    /// one second as one.
    func isSamePublication(as other: DependencyManifest) -> Bool {
        if let mine = publicationID, let theirs = other.publicationID {
            return mine == theirs
        }
        return generatedUTC == other.generatedUTC
    }

    static func load(from url: URL = DependencyManifest.url) -> DependencyManifestLoad {
        guard let data = try? Data(contentsOf: url) else {
            return FileManager.default.fileExists(atPath: url.path)
                ? .unreadable("it exists but could not be read")
                : .missing
        }
        return decode(data)
    }

    /// The schema is read on its own first, so a document of another version is refused before
    /// its tools are resolved under this format's rules.
    static func decode(_ data: Data) -> DependencyManifestLoad {
        guard let header = try? JSONDecoder().decode(SchemaHeader.self, from: data) else {
            return .unreadable("it is not a JSON object")
        }
        guard header.schema == supportedSchema else {
            return .unsupportedSchema(header.schema)
        }
        guard let manifest = try? JSONDecoder().decode(DependencyManifest.self, from: data) else {
            return .unreadable("its tools did not decode")
        }
        return .loaded(manifest)
    }

    private struct SchemaHeader: Decodable {
        let schema: Int?
    }
}

/// What reading dependencies.json came to. Each case is its own sentence in the tab: a file
/// that is there and unreadable is not the same advice as one never written.
enum DependencyManifestLoad: Equatable {
    case loaded(DependencyManifest)
    case missing
    /// Nil when the document has no schema at all.
    case unsupportedSchema(Int?)
    case unreadable(String)

    var manifest: DependencyManifest? {
        if case .loaded(let manifest) = self { return manifest }
        return nil
    }

    /// The text shown instead of the tables, or nil when there are tables to show.
    var message: String? {
        switch self {
        case .loaded:
            return nil
        case .missing:
            return "No dependencies.json yet. Choose \(AppDelegate.runAllChecksMenuLabel) from "
                + "the menubar, or wait for the next scheduled run."
        case .unsupportedSchema(let schema):
            let found = schema.map { "schema \($0)" } ?? "no schema"
            return "dependencies.json has \(found) and this app reads schema "
                + "\(DependencyManifest.supportedSchema), so its tools are not shown."
        case .unreadable(let reason):
            return "dependencies.json could not be read: \(reason). Choose "
                + "\(AppDelegate.runAllChecksMenuLabel) from the menubar to publish it again."
        }
    }
}

struct DependencyTool: Decodable, Equatable {
    let name: String
    let provider: String
    let requiredBy: String
    let defaultPath: String
    let resolvedPath: String
    let pathOverridden: Bool
    let preferenceKey: String
    let minimumVersion: String
    let foundVersion: String
    let signaturePinned: Bool
    let present: Bool
    let ok: Bool
    /// False for a tool the daemon did not run because only a light that is off reads it, so
    /// `ok` is unknown rather than failing. Optional for a manifest written before the key.
    let measured: Bool?
    let detail: String
    let notes: String

    enum CodingKeys: String, CodingKey {
        case name
        case provider
        case requiredBy = "required_by"
        case defaultPath = "default_path"
        case resolvedPath = "resolved_path"
        case pathOverridden = "path_overridden"
        case preferenceKey = "preference_key"
        case minimumVersion = "minimum_version"
        case foundVersion = "found_version"
        case signaturePinned = "signature_pinned"
        case present
        case ok
        case measured
        case detail
        case notes
    }

    /// "3.14.5" or an em dash: a tool with no version floor is pinned by signature instead, and
    /// showing "0" or blank there reads as missing data rather than not-applicable.
    var minimumDisplay: String { minimumVersion.isEmpty ? "—" : minimumVersion }
    var foundDisplay: String { foundVersion.isEmpty ? "—" : foundVersion }
    var trustDisplay: String { signaturePinned ? "signature pinned" : "unsigned upstream" }
    /// Whether the verdict was measured; a manifest without the key measured every tool.
    var wasMeasured: Bool { measured ?? true }
}
