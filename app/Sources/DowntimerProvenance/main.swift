import Foundation

/// Emits signing provenance for the bundle paths given on stdin, one per line, as a JSON array.
///
/// stdin rather than argv because the caller passes every app in /Applications and argv has a
/// length limit and a quoting problem; a newline-delimited list has neither.
///
/// Exit codes are deliberately narrow. Reading a *bundle* can fail per-bundle, and that is
/// reported in the row's `error` field rather than as process failure, because one unreadable app
/// must not cost the caller the other forty-six.
let input = String(data: FileHandle.standardInput.readDataToEndOfFile(), encoding: .utf8) ?? ""
let paths = input.split(separator: "\n").map(String.init).filter { !$0.isEmpty }

let rows = ProvenanceReader.read(paths: paths)
let encoder = JSONEncoder()
encoder.outputFormatting = [.sortedKeys]
do {
    let data = try encoder.encode(rows)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
} catch {
    FileHandle.standardError.write(Data("downtimer-provenance: \(error)\n".utf8))
    exit(74)  // EX_IOERR: we read the bundles but could not hand the answer back
}
