import AppKit

/// Help > *Report an Issue…*: the browser on GitHub's new-issue page with the bug report form, its
/// version and macOS fields filled in.
///
/// Nothing is sent: the person reads the form, fills in the rest and submits it, or closes the
/// tab. GitHub fills an issue form's field from the query parameter named by the field's `id`
/// (*Syntax for GitHub's form schema*), and picks the form by its file name in `template`.
/// `tests/test_issue_forms.py` reads `template`, `versionField` and `macOSField` from this file
/// and holds them to `.github/ISSUE_TEMPLATE/bug_report.yml`, so renaming one on either side fails
/// the suite.
enum IssueReport {
    static let newIssue = "https://github.com/arubdesu/downtimer/issues/new"
    static let template = "bug_report.yml"
    static let versionField = "version"
    static let macOSField = "macos"

    /// The form's address with `template` and the two fields, each value percent-encoded. Only
    /// these three parameters: the URL lands in the browser's history and GitHub's logs, so it
    /// names nothing about the Mac's software, repositories or people.
    static func url(identity: BuildIdentity, macOS: String) -> URL {
        let values = [
            ("template", template), (versionField, versionText(identity)), (macOSField, macOS),
        ]
        var components = URLComponents(string: newIssue)!
        // Encoded here rather than by `queryItems`, which leaves `+`, `&` and `=` in a value as
        // they are, and a form reads `+` as a space.
        components.percentEncodedQueryItems = values.map { name, value in
            URLQueryItem(
                name: name, value: value.addingPercentEncoding(withAllowedCharacters: unreserved)
            )
        }
        return components.url!
    }

    /// "0.1.0 (abc1234), build 20261227.1320": the About window's version and `CFBundleVersion`.
    static func versionText(_ identity: BuildIdentity) -> String {
        "\(identity.version), build \(identity.buildVersion)"
    }

    /// "macOS 15.2.0 (24C101), arm64": the version, the OS build and the hardware's architecture.
    static func macOSText(
        version: OperatingSystemVersion, build: String?, architecture: String?
    ) -> String {
        var text = "macOS \(version.majorVersion).\(version.minorVersion).\(version.patchVersion)"
        if let build, !build.isEmpty { text += " (\(build))" }
        if let architecture, !architecture.isEmpty { text += ", \(architecture)" }
        return text
    }

    /// This Mac's `macOSText`: `kern.osversion` for the OS build and `hw.machine` for the
    /// architecture, which is the hardware's and not the process's under Rosetta.
    static var currentMacOS: String {
        macOSText(
            version: ProcessInfo.processInfo.operatingSystemVersion,
            build: sysctlString("kern.osversion"), architecture: sysctlString("hw.machine")
        )
    }

    /// The RFC 3986 unreserved characters. Every other character of a value is encoded.
    static let unreserved = CharacterSet(
        charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    )

    private static func sysctlString(_ name: String) -> String? {
        var size = 0
        guard sysctlbyname(name, nil, &size, nil, 0) == 0, size > 0 else { return nil }
        var buffer = [CChar](repeating: 0, count: size)
        guard sysctlbyname(name, &buffer, &size, nil, 0) == 0 else { return nil }
        return String(cString: buffer)
    }
}

/// The Help menu item's target: a menu item holds its target weakly, so this lives in `shared`.
/// `open` is injected so a test sees the URL without opening a browser.
@MainActor
final class IssueReporter: NSObject {
    static let shared = IssueReporter()
    var open: (URL) -> Void = { NSWorkspace.shared.open($0) }

    @objc func reportIssue(_ sender: Any?) {
        open(IssueReport.url(identity: BuildIdentity.main, macOS: IssueReport.currentMacOS))
    }
}
