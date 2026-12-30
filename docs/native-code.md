# Native code in place of Python: what was measured

What Rust, Go and Swift can do of the daemon's work, with the measurements and the libraries behind them. The to-dos that use it are [T66](design-blockage-and-todos.md#t66--bundle-a-slimmed-down-python-so-the-first-check-needs-nothing-installed), [T67](design-blockage-and-todos.md#t67--check-the-dependencies-in-native-code-with-no-python) and [T68](design-blockage-and-todos.md#t68--query-osquery-from-native-code).

Measured 2026-12-29 in clean-Mac VMs, on macOS 27.3.1 unless a line says 26.6.2: 6 cores, 8 GB, osquery 5.24.1, macadmins extension 1.5.6, MacAdmins Python 3.15.1, AutoPkg 3.0.0, Rust 1.101.0, Go 1.27.5. A VM's times compare with each other, not with a real Mac's.

## Answers

- **Rust can query osquery over Thrift, and so can Go.** Both returned the same rows as the vendored Python client, from core tables and from the macadmins extension's.
- **Swift can too, with no current library for it.** Apache's last release with a Swift one is 0.23.0, which still works, and a pull request to bring it back is open. A hand-written library covers osquery's whole interface in 613 lines ([*Swift library*](#swift-library)).
- **Go can use the macadmins extension's own code.** Its SOFA tables, called as a library, answered in 57 ms with no osquery running, where osquery takes 3.3 seconds to give the same rows ([*Go library*](#go-library)).
- **Rust, Go and Swift can all serve osquery tables**, so an osquery extension does not have to be Python.
- **russet ran the daemon's AutoPkg check unchanged**, with the same answers, for recipes that need no custom Python ([*AutoPkg without Python*](#autopkg-without-python)).
- **The dependency checks run without Python.** Rust, Go and Swift versions gave the same five verdicts as `daemon/dependencies.py`. Rust and Go took 43% of its time, Swift 62%.
- **macOS asks about *Downtimer*, whatever program runs under it.** One click is left to test ([*Folder access*](#folder-access)).

## The dependency checks

Each version does what `measure_all` in `daemon/dependencies.py` does for all five tools: find the file, check its signature against the pinned signer, run it for its version, and compare that with the minimum. Medians of 9 runs. CPU includes the programs each one starts.

| Version | Time | CPU |
| --- | --- | --- |
| Python today, nothing kept from an earlier run | 365 ms | 335 ms |
| Rust, all five at once | 156 ms | 209 ms |
| Go, all five at once | 158 ms | 219 ms |
| Swift, all five at once | 227 ms | 213 ms |
| Rust, one at a time | 227 ms | 204 ms |
| Go, one at a time | 232 ms | 215 ms |
| Swift, one at a time | 550 ms | 227 ms |
| Rust, one at a time, running `codesign` as Python does | 279 ms | 248 ms |
| Go, one at a time, running `codesign` | 286 ms | 257 ms |
| Swift, one at a time, running `codesign` | 917 ms | 289 ms |
| Python starting and importing `dependencies.py`, checking nothing | 77 ms | 74 ms |
| Python `--publish` with all its verdicts kept from the last run (3 runs) | about 70 ms | not measured |

- **On a Mac with none of the tools** (macOS 26.6.2, no Python, no developer tools), all three print the five *missing* verdicts in under 10 ms. The first run after copying took 0.13 to 0.27 seconds. No developer tools dialog opened. Python's version cannot run there at all.
- **AutoPkg's version is most of the native time.** `autopkg version` took 155 ms, because it starts AutoPkg's own Python. `osqueryi` took 39 ms, `managed_python3` 15, git 14 and the extension 14. AutoPkg's version is also in `autopkglib/version.plist`, which can be read without running anything.
- **Swift's extra time** is in its versions that start programs one at a time, through Foundation's `Process`. `posix_spawn` was not tried.
- **Sizes:** Rust 0.37 MB, Go 3.0 MB, Swift 0.08 MB, arm64 only.

What each version accepted and refused, all four alike. An accepted tool's text is the same word for word, and a refusal's reason is worded by whichever API gave it.

| File | Verdict |
| --- | --- |
| `/bin/zsh` given as git, an Apple binary that is not git | refused |
| a shell script that runs git | refused |
| the `/usr/bin/git` shim | accepted |
| `osqueryi` given as `managed_python3`, signed by another team | refused |
| a copy of the extension | accepted |
| that copy with one byte changed | refused |
| a path with no file | missing |

Two things a native version has to do that `codesign` does by itself or Python avoids:

- **Resolve links first.** `/usr/local/bin/osqueryi` and `/usr/local/bin/managed_python3` are links into bundles. `SecStaticCodeCreateWithPath` given the link refused both real tools with *invalid Info.plist*. Given the resolved path, it accepts them.
- **Never run the git shim without the developer tools.** `/usr/bin/git` exists on every Mac, passes the signature check, and opens the install dialog when it runs. The prototypes call git missing when neither `/var/db/xcode_select_link` nor `/Library/Developer/CommandLineTools` exists.

The flags that matched `codesign --verify --strict` here are `kSecCSCheckAllArchitectures` and `kSecCSStrictValidate`.

## Querying osquery

Each client connected to one running `osqueryi`, as `daemon/osquery_client.py` starts it. *Small* is the whole program from start to exit, answering three small queries, median of 25 runs. *Large* is one 50,000-row answer, median of 5.

| Client | Small | CPU | Peak memory | Large | Program size |
| --- | --- | --- | --- | --- | --- |
| Python, vendored Thrift (today) | 86 ms | 82 ms | 42 MB | 314 ms | 5.8 MB of packages, plus Python |
| Rust, Apache `thrift` 0.25.0 and generated code | 3 ms | 2 ms | 1.5 MB | 76 ms | 0.37 MB |
| Rust, the same reading text that is not UTF-8 | 5 ms | 3 ms | 1.5 MB | 75 ms | 0.37 MB |
| Rust, osquery-rs-sdk 0.2.0 | 3 ms | 2 ms | 1.6 MB | 78 ms | 0.40 MB |
| Rust, osquery-rust-ng, main branch | 3 ms | 2 ms | 1.5 MB | 270 ms | 0.37 MB |
| Go, osquery-go | 212 ms | 5 ms | 9.6 MB | 679 ms | 5.1 MB |
| Go, osquery-go's generated code on a buffered socket | 7 ms | 6 ms | 7.7 MB | 78 ms | 4.8 MB |
| Swift, by hand | 9 ms | 5 ms | 5.0 MB | 133 ms | 0.09 MB |

- **From starting `osqueryi` to an answer from the extension** every client takes 3.3 to 3.4 seconds, three runs each. The extension sleeps 3 seconds as it starts, so no client changes that.
- **osquery-go's 212 ms** is a wait: it looks for the socket every 200 ms and [never before the first 200](https://github.com/osquery/osquery-go/blob/eb39ad3443df2d428c21e61a992cab97fe044edb/transport/transport.go#L50).
- **Rust links into Swift.** The Rust client built as a static library and called from a Swift program answered both queries, in one 0.44 MB program that loads nothing but system libraries.

How each one behaves when something is wrong:

| Client | osquery accepts and never answers, limit 2 s | A value that is not UTF-8 | The query after it |
| --- | --- | --- | --- |
| Python, vendored Thrift, on 2026-12-29 | stops at 2.3 s | error | the session has ended |
| Rust, `thrift` and generated code | stops at 2.2 s | error | error, needs a new connection |
| Rust, the same with a 25-line text reader | not run, same socket code | reads it with `U+FFFD` | answers |
| Rust, osquery-rs-sdk 0.2.0 | never stops | never stops | not reached |
| Rust, osquery-rust-ng, main branch | never stops | error | error, needs a new connection |
| Go, osquery-go | stops at 2.5 s | reads it with `U+FFFD` | answers |
| Go, generated code on a buffered socket | not run | reads it with `U+FFFD` | answers |
| Swift, by hand | stops at 2.2 s | reads it with `U+FFFD` | answers |

An emoji, a null, a text with a NUL in it and an SQL error read the same in all of them.

**The Python client reads such a value too, since 2026-12-30.** `osquery_client.read_text_tolerantly` puts `U+FFFD` in place of each bad byte. The table's first row is from the day before, when the value raised `UnicodeDecodeError` and `timed_query` ended the whole shared session. How often a real table returns such a value is not known.

**A wrong extension file ends `osqueryi`.** Given the extension's Linux build, `osqueryi` logged `Could not start extension process … error: 8` and crashed a few seconds later. The signature check refuses such a file before downtimer uses it.

### The interface

`osquery.thrift` is the same, apart from comments and namespaces, in osquery 4.0.0, 5.0.1, 5.24.1, its main branch, osquery-go and osquery-python. It is Thrift's binary protocol over a Unix socket, so generated code does not have to follow osquery's versions. downtimer calls one function, `ExtensionManager.query`, with limits of 30 seconds to connect, 60 for tables to register and 120 for a query.

`osqueryi --json` with the query on its input needs no Thrift at all, and took the same time as the client for an extension table (3.25 seconds) and less for a core one (0.02 against 0.05). It needs `--extensions_require macadmins_extension --extensions_timeout 20`, or it answers *no such table* before the extension registers. It starts a new `osqueryi` for every use, where a client shares one.

### Rust libraries

| Library | License, last release | Role | Timeouts | Notes |
| --- | --- | --- | --- | --- |
| [Apache `thrift`](https://crates.io/crates/thrift) 0.25.0 | Apache-2.0, 2026-09-30 | client and server, with code generated from `osquery.thrift` | the socket's own, and they work | 113.6 million downloads. Its generator built from the 0.25.0 source with the Command Line Tools alone and wrote 2,383 lines. 17 packages in all |
| [osquery-rs-sdk](https://github.com/onixhdz/osquery-rs-sdk) 0.2.0 | MIT, 2026-06-12 | client and server | [none set, and no way to set one](https://github.com/onixhdz/osquery-rs-sdk/blob/c98a37ddf1006baa21859b3d8b310d66e42c4797/src/client/manager.rs#L239) | 265 downloads. The client alone needs no async runtime. 26 packages |
| [osquery-rust-ng](https://github.com/withzombies/osquery-rust) 2.0.0 | MIT or Apache-2.0, 2025-12-07 | server. The client is public only on the main branch, not in the release | [the timeout is ignored](https://github.com/withzombies/osquery-rust/blob/315f7f990106391ee0240a9a4f0548fb0b549a6a/osquery-rust/src/client.rs#L46) | 521 downloads. Uses `thrift` 0.17, which CVE-2026-43868 affects. 48 packages |
| polarlabs/osquery-rust 0.1.4 | MIT or Apache-2.0, 2024-05 | server, `query` is unwritten | ignored | not run |
| AbdulRhmanAlfaifi/osquery-rs 0.1.3 | MIT or Apache-2.0, 2022-12 | client | the read timeout works | not run. Uses `thrift` 0.15, same CVE. Fennec and klaayguard use it |
| Volo and pilota 0.12.7 | MIT or Apache-2.0, 2026-10 | generator | not checked | needs the tokio runtime, not run |
| fbthrift's Rust | Apache-2.0 | generator | not checked | not published, and the copy on crates.io is from 2022 |
| BeryJu/osquery-rs 0.3.0 | Apache-2.0, 2026-12 | contains osquery itself, with no socket | not checked | 91 MB compressed for arm64 |

No user of osquery-rs-sdk or osquery-rust-ng was found, and neither runs its tests on macOS.

### Go library

[osquery-go](https://github.com/osquery/osquery-go) is the osquery project's own, MIT, client and server. Fleet, Kolide's launcher and the macadmins extension are built on it. One timeout covers the connect and every read.

**The [macadmins extension](https://github.com/macadmins/osquery-extension/tree/e3df91e9fbc8b3f3edf6169e7c12e8eab5bfa152/tables) is Apache-2.0, and each of its tables is a Go package** with public functions: `sofa`, `munki`, `mdm`, `macos_profiles`, `macosrsr`, `pendingappleupdates`, `terraform_providers`, `go_modules` and 17 more. Only the two SOFA tables were run as a library:

| Called from a Go program, no `osqueryi` running | Rows | Time |
| --- | --- | --- |
| `SofaUnpatchedCVEsGenerate` for 27.3.0, feed downloaded | 2, as osquery gave | 57 ms, then 39 and 34 in later runs |
| `SofaSecurityReleaseInfoGenerate`, same process | 2 | 1 to 2 ms |

The caller passes the macOS version and a user agent. Without a version, the table asks osquery for it. The program was 7.4 MB. Rust and Swift cannot import a Go package directly.

### Swift library

Built and run on macOS 27.3.1 with Swift 6.4.4.

| Route | What it gives | What it costs | Run here |
| --- | --- | --- | --- |
| osquery only, by hand | the whole interface, client and server, in Swift 6 mode, with timeouts and text that is not UTF-8, 0.30 MB programs and no dependency | about 600 lines to own | client and server |
| Apache's library restored, [#4409](https://github.com/apache/thrift/pull/4409), and a small osquery package | timeouts, limits, and Linux and cross-language tests in its CI | waits for Apache to merge and release it. Generated code needs Swift 5 mode, and text that is not UTF-8 is still an error | type-checked, never run |
| Apache's 0.23.0 as it is | works today | 35 lines for a socket with a timeout, 2 for Swift 6 mode, 2,092 generated lines, 1.16 MB programs, and no more fixes | client and server |
| a new generator | any Thrift interface | Apache's is 3,220 lines of C++. fbthrift's Swift one has no services and no sockets | no |
| Swift over the Rust static library | Apache's maintained Rust library underneath | a Rust compiler, and a C layer for each call | client only |

- **The hand-written library** passed 26 checks against a real osquery, and 31,309 randomly damaged replies without a crash. Three small queries took 5.0 ms from start to exit, against 5.6 for Apache 0.23.0 and 2.9 for Rust in the same run.
- **Its table server** joined with a macadmins table, held up no fast row behind a slow one, and gave the thread sanitizer nothing over 80 connections. It ends on osquery's `shutdown`, on SIGTERM, and within 4.5 seconds of `osqueryi` being killed. It used 4.8 MB of memory.
- **Apache's 0.23.0 never returns** when osquery stops answering or goes away, or on the read after a value that is not UTF-8.
- **Why Apache removed it** ([THRIFT-5864](https://issues.apache.org/jira/browse/THRIFT-5864)): no maintainer, CI that no longer ran since Linux moved to Swift 6, and open issues. The pull request was opened on 2026-12-27 by someone who wants to maintain it, says it fixes four of the five issues closed with the removal, and has no review yet.
- **No Swift osquery binding was found.** Swift projects that use osquery run `osqueryi`.
- **A published one still needs** tables that accept writes, typed config and logger plugins, an `async` client, tests against several osquery versions, and documentation. Its Linux branches were never compiled.

## An osquery extension of our own

Counted and built on 2026-12-29 from the public branches at [arubdesu/osquery-extension](https://github.com/arubdesu/osquery-extension/branches) and the macadmins main branch. Lines include comments and blank lines, and leave out tests unless a column says so.

| Go code | Lines | Test lines |
| --- | --- | --- |
| the 13 tables not yet released | 78,424 | 84,303 |
| the 25 released tables | 14,574 | 22,633 |
| the packages they share | 12,007 | 12,057 |
| all of it, which is what a Swift version replaces | 105,005 | 118,993 |

For scale, the daemon is 60,168 lines of Python and the app 27,121 of Swift. The largest unreleased tables are `js_packages` (20,714), `python_project_packages` (11,690), `rust_packages` (7,013) and `conda_packages` (6,207).

**The Go tables already build as one extension of our own.** One program with the 13 unreleased tables, `go_modules`, `mcp_servers`, `terraform_providers` and the two SOFA ones compiled and passed `go vet`, offline, with the Go 1.27.5 on the operator's Mac. No unreleased branch adds an outside package. One function in the shared `pkg/fsscan` had been changed by two branches and was joined by hand. Every table's and shared package's tests passed after the join, in a VM on macOS 27.3.1.

**It ran in osquery there too.** A copy of `osqueryd` outside any install, arm64 only, loaded it and answered from all 18 tables in 8 seconds, `osqueryi`'s start included. It found the npm, Cargo and Bundler projects made for the test. Most other rows were the tables' own notes that an account could not be looked at, since the VM has little to find.

| Added to the app | On disk | In the zip | In a package, about |
| --- | --- | --- | --- |
| that extension, arm64 | 16.5 MB | 6.4 MB | 4.4 MB |
| osquery 5.24.1's `osqueryd`, universal | 44.6 MB | 16.5 MB | 12.1 MB |
| only the arm64 half of it | 21.3 MB | 7.8 MB | 5.5 MB |

The package column is the file compressed with LZMA, not a built package. `osqueryi` is the same program as `osqueryd` under another name.

**Everything in one app, measured on the published 20261229.0800 build**, arm64 only, signed ad hoc, with the vendored osquery packages removed from every row but the first:

| App | pkg | dmg | zip (updates) | On disk |
| --- | --- | --- | --- | --- |
| today | 11.6 MB | 9.1 MB | 12.1 MB | 28.1 MB |
| with our Python | 17.7 MB | 13.7 MB | 18.4 MB | 45.6 MB |
| with osquery and the Go program, no Python | 24.1 MB | 18.4 MB | 24.3 MB | 60.7 MB |
| **with our Python, osquery and the Go program** | **31.8 MB** | **24.2 MB** | **32.5 MB** | **83.1 MB** |
| the same, Python's library as bytecode only | 30.2 MB | 23.0 MB | 30.7 MB | 76.3 MB |

What Setup installs for the same jobs today is 106 MB of downloads, mostly for both kinds of Mac: MacAdmins Python 69.4, the macadmins extension 20.1 and osquery 16.9. On disk they are about 310 MB.

- **One Go program does three jobs** in 16.3 MB: the dependency checks, the osquery client and the extension's 18 tables. It opened the socket to the `osqueryd` in the app and read its own tables, SOFA and core ones back 0.8 seconds after `osqueryd` started, where a light waits 3.3 today. The macadmins extension sleeps 3 seconds as it starts and this one does not.
- **Endpoint Security is not in the way.** osquery's signature has Apple's `com.apple.developer.endpoint-security.client` entitlement, which only the `es_` event tables need. It is [off unless a flag turns it on](https://github.com/osquery/osquery/blob/5.24.1/docs/wiki/deployment/process-auditing.md?plain=1#L279), and [osquery built without it runs with those features off](https://github.com/osquery/osquery/blob/5.24.1/docs/wiki/development/building.md?plain=1#L96). The copy here was signed again with no entitlement at all: every table asked answered, and `es_process_events` was empty with a warning. No daemon module reads an `es_` table.
- **What a Swift version needs that Go has:** parsers for TOML, YAML and HCL, and Go's own module file and version rules. Foundation has none of them. Reading code signatures is the part Apple's frameworks already do, in place of the 1,361-line `machosig`.
- **What the tables ask of osquery:** the list of users, and for some the macOS version. Called as a library with no osquery, they need a stand-in for that.
- **Including osquery:** its license allows it, as Apache-2.0. A submodule means building it from its C++ source, which was not tried. Its release archive, pinned by hash, gives the program without that. macOS kills the arm64 half once it is taken out of its app bundle, because its signature no longer matches. Signed again, it runs. osquery's security fixes would then reach people through a Downtimer update.

## A git of our own

Measured 2026-12-29 with git 2.56.1, built from its release source with the Command Line Tools in 11 seconds, for macOS 13 and later, arm64. It loads only macOS's own libraries, curl's included.

- **Size:** 7.0 MB on disk and 3.6 MB in the zip, for `git`, the https program, the keychain helper and two scripts. The Command Line Tools are 1,360 MB on disk.
- **Inside the app** it adds 3.6 MB to the pkg, 3.0 to the dmg, 3.6 to the zip and 7.0 on disk, measured on the published 20261229.0800 build. Added to the bundle with osquery, the Go program and our Python, that is a 35.4 MB pkg, a 27.2 MB dmg, a 36.1 MB zip and 90.1 MB on disk.
- **It finds its own programs wherever the app is** (`RUNTIME_PREFIX`). From `Contents/Resources/git`, signed again with the hardened runtime, it read and cloned from GitHub over https, and the app's signature stayed valid.
- **Its own settings file is `etc/gitconfig` beside it,** which turns the keychain helper on and includes `/etc/gitconfig`. Git reads it only when built with a prefix other than `/usr`. With that and its templates folder, 2.98.0 cloned with no warning from a folder it was not built for, on 2026-12-30: 7.1 MB on disk, and 19.7 MB with manual pages, `git send-email`, completion and the other programs, in an 8.8 MB package.
- **The daemon's tests give the same results** under it and under Apple's git 2.54.0: 248 pass in the six modules that run git.
- **AutoPkg works with it, with no Command Line Tools installed.** On macOS 26.6.2 with none, `autopkg repo-add` and `repo-update` ran with it, and no install dialog opened. AutoPkg takes git from its `GIT_PATH` preference, then from `PATH`, then `/usr/bin/git`, so Setup's command can put ours in `PATH` and change no AutoPkg setting. Recipes whose own processors run other developer tools were not looked for.
- **Passwords saved by Apple's git are not readable by ours without a prompt.** macOS lets the program that saved a keychain item read it. Our keychain helper reading an item from Apple's got `-25308` (a prompt is needed and cannot be shown) over SSH, and Apple's reading ours got the same. Our git using Apple's helper read it with no prompt.
- **So ours is for a Mac without the Command Line Tools,** where Apple's git has saved nothing: the preferred path stays the Command Line Tools' git, and ours takes the place of the `/usr/bin/git` shim, which only offers to install them.
- **Who else ships one,** looked at on 2026-12-29:

  | Build | Keychain helper | Signature | After an update |
  | --- | --- | --- | --- |
  | Apple's, in the Command Line Tools | yes, on by default | Apple | the same program to the keychain |
  | Homebrew 2.98.0, 24.7 MB, needs `pcre2` and `gettext` | yes, on by default | ad hoc, named by its own hash | a new program, so saved passwords ask again |
  | [microsoft/git](https://github.com/microsoft/git/releases) 2.56.1.vfs.0.1, a 31.3 MB package | yes | Developer ID, notarized | the same program |

  Two ad hoc builds of the helper, 2.56.1 and 2.98.0, showed the Homebrew case: the second could not read what the first saved. The Developer ID case is read from the signature's own rule, which names the helper and the team and no hash.

  microsoft/git cannot go inside the app: it looks for its helpers in `/usr/local/git` wherever it is run from. It is git with changes for very large repositories, is 83 MB installed with 174 manual pages, and was at 2.56.1 when git's own newest was 2.98.0, eight days old. GitHub Desktop's git is Developer ID signed too, and is 652 MB, nearly all of it Git Credential Manager and the .NET files it runs on.
- **Built in a repository of its own,** signed with one Developer ID and one identifier that never changes, it can be used by Downtimer, by an AutoPkg recipe and alone. It is released when git is, and git's license and source stay with it.
- **The name:** git's [trademark policy](https://git-scm.com/about/trademark) lets anyone call a build Git without asking when it is made from the project's source, with features turned on or off, changes for a system, or bug fixes. It must not look official or more connected to the project than it is. git-scm.com's Mac page links no installer now: the last one it had stopped at 2.33.0 in 2021.
- **Where people get it:** GitHub releases have [no bandwidth limit](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases), though its terms allow slowing an account that uses far more than others. Cloudflare R2 [charges nothing for downloads' size](https://developers.cloudflare.com/r2/pricing/): the free tier is 10 GB stored and 10 million reads a month, so a copy of the newest package costs one read each time.
- **License:** git is GPL version 2. The app runs it as a separate program, so Downtimer's own MIT license is unaffected. Each release has to include git's license and offer the exact source it was built from.
- **Keeping it current:** git's security fixes would reach people through a Downtimer update. 2.98.0 (2026-12-21) also built this way. [Git 3.0 will need a Rust compiler](https://github.com/git/git/blob/v2.98.0/Documentation/BreakingChanges.adoc) to build.
- **Not tested:** a Developer ID signature, notarization, a private https repository from the app, and ssh remotes.

## Folder access

macOS records a folder permission for the app it holds responsible, not for the program that opened the file ([*TCC and the responsible process*](app.md#tcc-and-the-responsible-process)). A LaunchAgent made for the test ran the published build 20261229.0800's *Downtimer Checks*, with `PythonPath` naming a Rust program with an ad hoc signature that lists `~/Documents`. macOS's own log names who it asks about:

| Program that opened the folder | Started by | Responsible | macOS asks about | 27.3.1 | 26.6.2 |
| --- | --- | --- | --- | --- | --- |
| the Rust program | Downtimer Checks | Downtimer Checks | Downtimer | seen | seen, and the Documents prompt opened |
| MacAdmins Python, the daemon | Downtimer Checks | Downtimer Checks | Downtimer | seen | not run: the Git light had no git |
| the Rust program | launchd, outside the app | itself | the Rust program | seen | seen |

Before a folder prompt, macOS looks for Full Disk Access, and the log names who it asks about there too. The Documents prompt itself was seen only in the first row on 26.6.2, and the other rows are from the Full Disk Access look.

The permission is Downtimer's in each of the first two, so an Allow given while Python runs should cover a native program too. **Not shown yet:** that Allow itself, which needs a click in the VM's window. The test is to allow it once with MacAdmins Python, set `PythonPath` to the Rust program, and see that no prompt opens and the folder is read. Then the same after an update that adds a native helper to the signed app.

## AutoPkg without Python

[russet](https://github.com/weswhet/russet) is an AutoPkg engine in Rust, Apache-2.0, with one maintainer. Its one release is the prerelease rust-v0.0.2 (2026-10-08), and 0.1.0 is pending. It was built from [commit 16e36dd](https://github.com/weswhet/russet/tree/16e36dd1c922fe5868108c33d7937b0889ca66d6), which took 63 seconds, and run with the daemon's own command: `run -q --check <recipe> --report-plist=… -k CACHE_DIR=…`.

| Recipe | AutoPkg 3.0.0 | russet |
| --- | --- | --- |
| Itsycal, AppCleaner, AutoPkgr, AltServer, AirBattery, Antinote | a new download, then nothing new | the same |
| An override of Itsycal, with `--override-dir` as the daemon passes it | the same | the same |
| That override after its parent recipe changed | trust fails | trust fails |
| Anytype and FeishuLark, which have their own Python processors | a new download, then nothing new | refused in 0.01 seconds: *Custom or unknown processor … is not supported* |

| A check that finds nothing new, median of the six | Time | CPU | Peak memory |
| --- | --- | --- | --- |
| AutoPkg | 0.54 s | 0.32 s | 67 MB |
| russet | 0.24 s | 0.06 s | 16 MB |

- **What it would replace:** AutoPkg's own install and its Python, for recipes with the stock processors. It is one 18 MB program.
- **What it would not simplify:** the daemon's code. The command and the report are the same, so the parsing stays. The GitHub budget, the version memory and the choice of recipe are downtimer's own work, whichever engine runs.
- **How the two could share the work:** russet refuses an unsupported recipe at once with a reason, so AutoPkg could run only those.
- Its settings are in its own domain, `com.github.russet`. `russet migrate` copies AutoPkg's, and `--jobs` runs several recipes at once, neither of which AutoPkg has.
- **By names alone, from the public index,** it has every processor a check needs for 89.9% of 5,151 `.download` recipes and 97.1% of 1,819 `.install` recipes, and for 23 of the operator's 26 overrides that have a check phase. Four processors cover 84.9% of the `.download` recipes: URLDownloader, URLTextSearcher, GitHubReleasesInfoProvider and SparkleUpdateInfoProvider.
- Its published run finished 121 of the 228 recipes in autopkg/recipes, and 65 of the first 94 it had refused once their processors were ported.

### pyobjc, and moof

**The daemon uses pyobjc for one thing: reading preferences,** through three CoreFoundation calls in `dtcommon.py`, which has a fallback. Neither project replaces that. moof has no preferences, and russet reads only its own domain. Swift, Go and Rust can each call the same CoreFoundation functions, which was not run.

[moof](https://github.com/keeleysam/moof) 0.1.0 (MIT, 2026-12-28) gives Apple's answers for predicates, regular expressions and version comparison in Rust, Python, Go and other languages. The daemon evaluates no predicates: `munki_managed.py` reads what Munki already resolved. moof would let it read Munki's `conditional_items` itself, which Swift's own `NSPredicate` does on a Mac too. Its Go package needs no C compiler, and agreed with Apple's on the five Munki-style conditions tried, in a 9.2 MB program.

### Other projects

Read from each project's source on 2026-12-29, not run.

| Project | What it is |
| --- | --- |
| AutoPkg 3.0.0 | contains its own Python 3.11.9 with an ad hoc signature, in a 57.8 MB package |
| cloud-autopkg-runner 0.28.0, MIT | runs AutoPkg, in Python |
| CARL | last pushed 2023-09 |
| Homebrew's cask index, BSD-2 | 20 MB of JSON, 3,677 enabled app casks. 1,909 say the app updates itself, and 5 give the bundle version separately |
| Installomator 10.10 | 1,348 labels, shell that has to run to give a version |
| Latest, GPL-3.0 | a Swift app that checks Sparkle and the Mac App Store |
| Fleet-maintained apps | need a subscription |

## A Python inside the app

One was built from CPython's source and passes all 3,569 of the daemon's Python tests. It is 22.2 MB on disk and adds 8.2 MB to the update zip. [own-python.md](own-python.md) has the sizes, how it is built and signed, and what keeping it current takes.

Outside the standard library the daemon imports pyobjc's `CoreFoundation` in `dtcommon.py`, which has a fallback, and the osquery bindings in `osquery_client.py`.

## Shipping a native helper

- It is one more signed program in `Contents/Helpers`, added to `NESTED_CODE` in `build.sh`. The Swift helpers there are 126 KB and 172 KB.
- `build.sh` has no Rust or Go step, so the Mac that builds a release needs that compiler installed.
- A Rust or Go library can be linked into the Swift app instead. Rust was built and run that way here, Go was not.

## Not tested

- A native client against osquery older than 5.24.1, on macOS 26, or with the automatic table for app usage.
- The macadmins extension's other tables as a Go library.
- russet with more than nine recipes, on the operator's own overrides, or its 0.0.2 release.
- The dependency checks' kept verdicts, state lock and `dependencies.json` in native code. The prototypes only measure and print.
- Intel. Everything here is arm64.
