import AppKit
import Foundation

/// Whether this Mac is managed, for the one question the updater asks about it: may it offer to
/// hand a root-owned copy to the person using it.
///
/// Managed is any one of four signals, each read without privilege and without a prompt, and
/// asked in this order so the cheap file checks answer before a process is started:
/// a configuration profile forcing `UpdatesDisabled` or `UpdateFeedURL`; munki's configuration
/// or its Managed Installs folder; the Jamf binary or its preferences; MDM enrollment, as
/// `profiles status -type enrollment` states it. Any of them means an administrator delivers
/// software here, and handing their copy to the user would take it out of their hands.
///
/// An enrollment that cannot be read is `unknown`, never `unmanaged`: offering a hand-over on a
/// Mac whose management could not be established is the guess rule 2 forbids, so it offers
/// nothing and says why.
enum UpdateManagement {
    enum Verdict: Equatable {
        case unmanaged
        case managed(String)
        case unknown(String)
    }

    /// munki's configuration file and the folder it keeps its reports and catalogs in.
    static let munkiPaths = ["/Library/Preferences/ManagedInstalls.plist", "/Library/Managed Installs"]
    static let jamfPaths = [
        "/usr/local/jamf/bin/jamf", "/Library/Preferences/com.jamfsoftware.jamf.plist",
    ]
    static let profilesTool = "/usr/bin/profiles"
    static let enrollmentArguments = ["status", "-type", "enrollment"]
    private static let enrollmentLabel = "MDM enrollment:"

    static func assess(
        defaults: PreferenceStore, fileExists: (String) -> Bool,
        enrollment: () -> (status: Int32, output: String)?
    ) -> Verdict {
        for key in [UpdatePreferences.disabledKey, UpdatePreferences.feedURLKey]
        where defaults.objectIsForced(forKey: key) {
            return .managed("\(key) is set by a configuration profile")
        }
        if let path = munkiPaths.first(where: fileExists) {
            return .managed("munki is configured (\(path))")
        }
        if let path = jamfPaths.first(where: fileExists) {
            return .managed("Jamf is installed (\(path))")
        }
        let asked = "profiles " + enrollmentArguments.joined(separator: " ")
        guard let answer = enrollment(), answer.status == 0 else {
            return .unknown("\(asked) did not answer")
        }
        switch mdmEnrolled(answer.output) {
        case true?: return .managed("it is enrolled in MDM")
        case false?: return .unmanaged
        case nil: return .unknown("\(asked) printed no \(enrollmentLabel) line")
        }
    }

    /// The `MDM enrollment:` line: `Yes`, `Yes (User Approved)` or `No`. Parsed as prose because
    /// `profiles status` has no machine format: measured on macOS 27.3, `-o stdout-xml` is
    /// accepted and ignored, and the same three lines print. Any other value is nil, not No.
    static func mdmEnrolled(_ output: String) -> Bool? {
        for line in output.split(separator: "\n") {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            guard trimmed.hasPrefix(enrollmentLabel) else { continue }
            let value = trimmed.dropFirst(enrollmentLabel.count).trimmingCharacters(in: .whitespaces)
            if value == "Yes" || value.hasPrefix("Yes ") { return true }
            if value == "No" { return false }
            return nil
        }
        return nil
    }

    /// `profiles status -type enrollment`, run as this user, which needs no privilege.
    static func readEnrollment() -> (status: Int32, output: String)? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: profilesTool)
        process.arguments = enrollmentArguments
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(decoding: data, as: UTF8.self))
    }

    /// The live verdict: the app's preference domain, this Mac's files and `profiles`.
    static func live() -> Verdict {
        assess(
            defaults: UserDefaults.standard,
            fileExists: { FileManager.default.fileExists(atPath: $0) },
            enrollment: readEnrollment
        )
    }
}

/// The one-time offer to hand a root-owned copy to the logged-in user.
///
/// An AutoPkg `.install`, a package, munki, Jamf and MDM all leave `/Applications/Downtimer.app`
/// owned by root. `/Applications` is `root:admin rwxrwxr-x`, so an administrator can stage beside
/// it, but the swap renames the bundle directory to another parent, which needs write permission
/// on the bundle itself, and deleting a root-owned previous copy needs it on every folder inside.
/// One `chown -R` to the user fixes both for good, at the price of one administrator password.
///
/// The privilege is the smallest available without a helper: `do shell script … with
/// administrator privileges` runs exactly one command as root, with every value quoted, and the
/// app itself never holds root. Decision *A root-owned copy is handed to its user once, with one
/// administrator password, and only on a Mac nobody manages* records the alternatives.
enum UpdateHandover {
    /// The app's own record, which nobody sets: once answered, the offer is never made again.
    static let preferenceKey = "UpdateHandover"

    enum Answer: String, Equatable {
        /// The copy is the user's now.
        case done
        /// The password prompt was canceled.
        case declined
        /// The command ran and failed, or the copy is still root's afterwards.
        case failed
    }

    struct Record: Equatable {
        let answer: Answer
        let path: String
        let utc: String
        let detail: String?
    }

    enum Elevation: Equatable {
        case done
        case declined
        case failed(String)
    }

    static func read(_ defaults: PreferenceStore) -> Record? {
        guard let stored = defaults.object(forKey: preferenceKey) as? [String: Any],
            let answer = (stored["Answer"] as? String).flatMap(Answer.init(rawValue:))
        else { return nil }
        return Record(
            answer: answer, path: stored["Path"] as? String ?? "", utc: stored["UTC"] as? String ?? "",
            detail: stored["Detail"] as? String
        )
    }

    static func write(_ record: Record, to defaults: PreferenceStore) {
        var stored: [String: Any] = [
            "Answer": record.answer.rawValue, "Path": record.path, "UTC": record.utc,
        ]
        if let detail = record.detail { stored["Detail"] = detail }
        defaults.set(stored, forKey: preferenceKey)
    }

    /// `chown -R <user>:staff <bundle>`, each word quoted for the shell that `do shell script`
    /// hands it to: the path is off the disk and can hold a space, a quote or `$(…)`.
    static func command(user: String, bundle: URL) -> String {
        ["/usr/sbin/chown", "-R", "\(user):staff", bundle.path]
            .map(Walkthrough.shellQuoted).joined(separator: " ")
    }

    static func prompt(user: String) -> String {
        "Downtimer wants to give its own copy to \(user), once, so it can install its updates "
            + "without asking again."
    }

    /// The AppleScript that runs `command` as root after one password prompt.
    static func appleScript(command: String, prompt: String) -> String {
        "do shell script \(literal(command)) with prompt \(literal(prompt)) "
            + "with administrator privileges"
    }

    /// An AppleScript string literal: backslash and double quote are the only characters it
    /// treats specially, so a quote in a path cannot end the string and start a statement.
    static func literal(_ text: String) -> String {
        "\"" + text.replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"") + "\""
    }

    /// Runs the script in this process. -128 is AppleScript's *User canceled*.
    @MainActor
    static func elevate(_ source: String) -> Elevation {
        guard let script = NSAppleScript(source: source) else { return .failed("the script did not compile") }
        var error: NSDictionary?
        script.executeAndReturnError(&error)
        guard let error else { return .done }
        if (error[NSAppleScript.errorNumber] as? Int) == -128 { return .declined }
        let message = error[NSAppleScript.errorMessage] as? String ?? "\(error)"
        return .failed(message)
    }

    /// The owner of the bundle's own directory, which is what the swap's rename needs to write.
    static func owner(of url: URL) -> UInt32? {
        let attributes = try? FileManager.default.attributesOfItem(atPath: url.path)
        return (attributes?[.ownerAccountID] as? NSNumber)?.uint32Value
    }
}
