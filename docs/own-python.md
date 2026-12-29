# A Python of our own, built in CI: what was measured

What it takes to build, sign and include a Python made only for downtimer, and what it adds to each download. The to-do is [T66](design-blockage-and-todos.md#t66--bundle-a-slimmed-down-python-so-the-first-check-needs-nothing-installed).

Measured 2026-12-29 in clean-Mac VMs. Builds, sizes and suites ran on macOS 27.3.1, arm64, 6 cores, 8 GB, with osquery 5.24.1, macadmins extension 1.5.6 and AutoPkg 3.0.0. The winning copies also ran on macOS 26.6.2. Python is 3.15.3 except where a line says MacAdmins, which is 3.15.1. MB is 1,000,000 bytes.

## Answers

- **It works.** CPython built from python.org's source, with only what the daemon uses, is one 8.7 MB program and a folder of `.py` files. It passes all 3,569 Python tests, runs all three lights with the same results as MacAdmins Python, and needs no entitlement.
- **It adds 8.2 MB to the update zip, 7.6 MB to the pkg and 5.9 MB to the smallest dmg.** Without the vendored osquery packages (T68) it is 6.3, 6.1 and 4.6 MB over today's, the dmg made in two steps both times.
- **pyobjc adds 0.8 MB to the zip and 0.6 MB to the dmg**, and six more files to sign.
- **CI can build it, and the signing key does not have to be on GitHub.** The release Mac already signs every nested program with the same identity, so it can sign this one file too.
- **The dmg is made in two steps, which takes 1.7 MB off today's.** `tools/release.sh` makes an uncompressed image and then runs `hdiutil convert -format ULMO`. That gave 9.10 MB for the published app, where `create -format ULMO` in one step gave 10.85. The image verified, mounted, and its app was identical and accepted by Gatekeeper on macOS 26.6.2.

## Downloads

The published app `0.1.1 (20261229.0800)` with a Python added in `Contents/Resources/python`, its bytecode compiled the way `build.sh` compiles the daemon's. The first row rebuilds today's downloads to check the method: published sizes are zip 12.08, pkg 11.59, dmg 10.86.

| App | zip (updater) | pkg | dmg, ULMO in one step | dmg, ULMO in two steps | On disk |
| --- | --- | --- | --- | --- | --- |
| today | 12.08 | 11.58 | 10.85 | 9.13 | 28.1 |
| today, no vendored osquery packages | 10.17 | 10.01 | 9.84 | 8.00 | 23.2 |
| **with source-built Python** | **20.28** | **19.21** | 23.73 | **15.06** | 50.5 |
| with source-built Python and pyobjc | 21.11 | 20.00 | 21.12 | 15.66 | 53.7 |
| with source-built Python, no vendored packages | 18.38 | 17.66 | 18.36 | 13.74 | 45.6 |
| with source-built Python and pyobjc, no vendored packages | 19.22 | 18.45 | 19.70 | 14.51 | 48.8 |
| with python-build-standalone cut down | 24.05 | 23.01 | 25.82 | 18.03 | 60.1 |
| the same with pyobjc | 24.89 | 23.81 | 29.28 | 18.42 | 63.4 |
| with python.org's framework cut down | 21.16 | 20.06 | 23.75 | 15.48 | 54.4 |
| the same with pyobjc | 22.01 | 20.86 | 24.52 | 16.20 | 57.6 |

- **All three are published today:** zip, pkg and dmg, on the update host and on the GitHub release. The dmg is the smallest.
- **The one-step ULMO image packs Python's many small files badly**, and its size varies from one run to the next. The two-step sizes are steady.
- **Other dmg formats:** ULFO and UDZO are larger. Today's app is 12.96 and 14.34, and with the source-built Python 27.21 and 29.34.
- **tar with LZMA** is smaller than any of them: 5.90 today, 11.03 with Python, 10.05 with no vendored packages. The updater unpacks with `ditto -x -k`, which reads zip, so this needs an updater change.
- **Signatures are ad hoc here.** A Developer ID signature with a timestamp is a few KB larger per file.

### Smaller still, by how the standard library is stored

Source-built, no pyobjc, no vendored packages. Each one imported all 73 daemon modules and ran `dependencies.py --json`. The full suite ran only on the first.

| Standard library as | Python on disk | zip | dmg, two steps | Files |
| --- | --- | --- | --- | --- |
| `.py` and `.pyc` | 22.2 | 18.38 | 13.74 | 744 |
| `.pyc` only | 15.4 | 16.53 | 12.61 | 376 |
| one `python315.zip` of `.pyc` | 11.5 | 16.38 | 13.32 | 2 |

Without `.py` files, a traceback names lines in the standard library and does not show them.

## The smallest Python that runs the daemon

| Copy | On disk, no bytecode | Mach-O files | Suite under it |
| --- | --- | --- | --- |
| **CPython source, static, its own expat (recommended)** | 15.5 | 1 | 3,569 pass, 7 skipped |
| the same with pyobjc | 17.7 | 7 | 3,569 pass, 4 skipped |
| CPython source, static, macOS's expat | 15.6 | 1 | 3,569 pass, 7 skipped |
| the same with pyobjc | 18.0 | 7 | 3,569 pass, 4 skipped |
| python-build-standalone 20261215, cut down | 25.3 | 43 | 3,569 pass, 7 skipped |
| python.org's framework, cut down | 20.1 | 45 | imports and `dependencies.py` only |
| the same with pyobjc | 22.2 | 51 | 3,568 pass, 1 fail, explained below |
| MacAdmins 3.15.1, whole | 245 | not counted | 3,569 pass, 4 skipped |

- **The skips** are tests that need pyobjc. The three more on a copy without it are the CFPreferences ones by count, not checked one by one.
- **How the suite ran:** the shipped copies have no `unittest`, so each was tested as a copy with the missing standard library files put back, and a hook that logged any daemon module or shipped file importing one of those. None of the daemon's modules did. `shutil`, `zipfile`, `urllib.request`, `http.client` and `hashlib` try `zstd`, `ssl` or `_hashlib` and carry on without them.
- **The real runs:** each light ran once under the source-built copy and once under MacAdmins Python, with osquery, the extension and AutoPkg installed. The two `status.json` files differ only in times and folder names.
- **The one failure** is `test_a_stop_ends_the_ssh_master_and_deletes_its_folder`. It fails the same way under MacAdmins Python's own `bin/python3.15`, and passes under `Python.app/Contents/MacOS/Python`, which is what `managed_python3` links to. A framework copy has to be started through that program.
- **The MacAdmins build script works with our list.** `build_python_framework_pkgs.zsh` with `requirements_recommended.txt` cut to `pyobjc-core` and `pyobjc-framework-Cocoa` built 3.15.3 in 51 seconds, as a 49.9 MB universal zip with python.org's tests still in it. Three edits were needed: that list, `verify_framework.py`, which imports certifi, cffi, requests, xattr and yaml, and the build number, which counts git commits. It is python.org's framework moved by relocatable-python, so it and "python.org cut down" are the same files here.

### What each cut saves

| Cut | python-build-standalone | python.org framework |
| --- | --- | --- |
| before | 78.6 | 154.4 |
| Intel half of every program | none | 34.3 |
| tests | 0.1 | 38.3 |
| IDLE, tkinter, Tcl and Tk | 9.7 | 11.7 |
| ensurepip | 2.0 | 1.8 |
| pip and packages that are not ours | 10.5 | 18.4 |
| headers, config, docs, static library | 3.6 | 7.7 |
| second copy of Python (`libpython.dylib`) | 13.4 | none |
| bytecode that came with it | 4.8 | 5.1 |
| OpenSSL, `ssl` and `_hashlib` | 0.1 | 6.3 |
| curses, readline, dbm, zstd | 2.3 with the codecs | 3.1 |
| Chinese, Japanese and Korean codecs | | 1.1 |
| unittest, asyncio, profiling, REPL, venv and others | 5.2 | 4.6 |
| multiprocessing | 0.3 | 0.3 |
| symbols (`strip -x`) | 1.4 | 1.6 |
| after | 25.3 | 20.1 |
| pyobjc core, CoreFoundation, Foundation, added back | 2.4 | 2.4 |

python-build-standalone has OpenSSL inside its main program, so cutting `ssl` there saves nothing. A source build leaves it out.

### What the daemon needs

- **From the standard library:** 48 modules by name, 154 files loaded with everything they import. No daemon module uses `ssl`, `http`, `asyncio` or `urllib.request`: downloads go through `/usr/bin/curl`, and `hashlib` has its own SHA-256 without OpenSSL.
- **Compiled modules loaded:** `_bisect`, `_blake2`, `_bz2`, `_csv`, `_ctypes`, `_elementtree`, `_heapq`, `_hmac`, `_interpreters`, `_json`, `_lzma`, `_math_integer`, `_posixsubprocess`, `_queue`, `_random`, `_socket`, `_sqlite3`, `_struct`, `_uuid`, `binascii`, `fcntl`, `grp`, `math`, `pyexpat`, `resource`, `select`, `termios`, `unicodedata`, `zlib`. `_lzma` is optional and the source build has none.
- **pyobjc is optional.** `dtcommon.py` falls back to reading the preference files itself. A third way gave the same values as pyobjc for text, true and false, numbers, lists, dictionaries and dates: CFPreferences called through `ctypes`, about 25 lines, so macOS still decides the answer and nothing is added to the download. Its answer for a value a profile forces was not tested.

### Start-up

Medians of 12. *Daemon* imports `downtimer.py` from source with no bytecode of its own, so only the differences mean anything.

| Python | Bare | Daemon |
| --- | --- | --- |
| MacAdmins 3.15.1 | 29 ms | 264 ms |
| source-built, `.py` and `.pyc` | 10 ms | 220 ms |
| source-built with pyobjc | 10 ms | 238 ms |
| source-built, `.pyc` only | 10 ms | 214 ms |
| source-built, one zip | 11 ms | 227 ms |
| source-built, `.py` only | 12 ms | 357 ms |
| python-build-standalone cut down | 10 ms | 231 ms |
| python.org framework cut down | 13 ms | 236 ms |

### How the recommended one is built

`./configure --enable-optimizations --with-lto=thin --without-ensurepip --disable-test-modules --without-readline --without-doc-strings`, with `MACOSX_DEPLOYMENT_TARGET=13.0 MODULE_BUILDTYPE=static` and unused modules listed under `*disabled*` in `Modules/Setup.local`. It took 2 minutes 45 seconds.

- Every C module is inside one program. It loads only macOS's own libraries: SQLite, zlib, bzip2, libffi, CoreFoundation and SystemConfiguration.
- The Chinese, Japanese and Korean codecs stay in, because CPython's own tests for the optimized build read XML in those encodings and stop the build without them.
- **expat is CPython's copy, on purpose.** macOS 27.3.1's says 2.7.4, where CPython 3.15.3 has 2.11.0. Whether Apple adds fixes to its own without changing that number is not known.

## Signing

- **Files to sign:** 1 for the source build, 7 with pyobjc, 43 to 51 for the others. They go in `NESTED_CODE` in `build.sh`, before the app itself. Order: libraries, then the program, then the app.
- **Where it goes:** `Contents/Resources/python`, as the vendored packages do today. `codesign --verify --deep --strict` passes. `.py` files cannot go in `Contents/Frameworks` or `Contents/Helpers`, where codesign treats each one as code to be signed. This last point is from codesign's rules, not run.
- **Entitlements: none** for the source build. With the hardened runtime and no entitlement it ran every import, the lights' checks, and `ctypes` calls with callbacks.
- **Library validation:** macOS refused pyobjc, and the vendored `fastbinary` module, in an ad hoc signed Python without `com.apple.security.cs.disable-library-validation`. Ad hoc signatures have no team, so that is expected, and thrift then used its Python code. Signed with one Developer ID, everything has the same team and should need no exception. That is Apple's rule and is not shown here.
- **MacAdmins Python and python.org's have seven entitlements:** Apple events, dyld variables, JIT, debugger, no page protection, no library validation, and `get-task-allow`. A Python of ours would have none, so another program cannot load code into it or attach a debugger to it.
- **Bytecode and the seal:** with only `.py` files, one run wrote `__pycache__` into the app and `codesign` then said *a sealed resource is missing or invalid*. With bytecode compiled at build time as `unchecked-hash`, which `build.sh` already does for the daemon, a run that allowed writing wrote nothing and the seal stayed valid.
- **Universal or arm64:** arm64 only, as the app is. Intel would add 34 MB to python.org's framework before cutting.
- **Notarization was not run.** Apple's checks are a Developer ID signature on every program, a secure timestamp, the hardened runtime, no `get-task-allow`, the 10.9 SDK or later, and well-formed entitlements.

## CI

The repository has no workflow of its own today. `.github/` has only `dependabot.yml`, and [the roadmap](roadmap.md) has an open question about running the tests on pull requests. That workflow could use this Python instead of installing MacAdmins'.

**The workflow:**

1. **Find a release.** A daily job reads python.org's release list and opens a pull request that changes one pin file: version, source archive URL, SHA-256. The source has a Sigstore bundle beside it (`Python-3.15.3.tar.xz.sigstore`) to check as well.
2. **Build**, when the pin file changes on `main` or in a pull request: `macos-26`, `permissions: contents: read`, no secrets. It checks the hash, builds, cuts down, runs the whole Python suite under the result, and uploads the archive.
3. **Attest**, on `main` only: `actions/attest-build-provenance` records which commit and workflow made the archive, with `id-token: write` and `attestations: write`.
4. **Publish** it as a GitHub release asset under its own tag, such as `python-3.15.3-1`.
5. **`build.sh` fetches it by URL and SHA-256**, as `vendor-requirements.txt` pins the osquery packages, and keeps it in `build-cache/`.

**Who signs it:**

| Way | Secrets on GitHub | What it takes |
| --- | --- | --- |
| The release Mac signs (nothing new to protect) | none | `build.sh` checks the attestation with `gh attestation verify`, then signs the file with the app's identity. It is notarized inside the app |
| CI signs | Developer ID Application certificate and password, App Store Connect API key (`.p8`, key ID, issuer ID) | an environment with you as required reviewer and `main` as its only branch, and a temporary keychain deleted with the runner. The Python can then be used by itself, outside Downtimer |
| CI signs with a key in a cloud vault | short-lived cloud login, no key file | a vault, its cost, and a signing tool that can use it |

- **A certificate cannot be limited to Python.** Whoever has it can sign anything as you. Apple allows five Developer ID Application certificates, so CI can have its own, which can be revoked without the one your releases use.
- **Pull requests from forks get no secrets**, and a job that names the environment waits for your approval. `pull_request_target` must not be used, since it does get secrets. Required reviewers are free on a public repository.
- **Cost:** none. Standard runners are free for public repositories. `macos-26` is an M1 with 3 cores and 7 GB, so the build takes longer there than here. Not run.
- **Both certificates expire on February 2, 2027.** A CI certificate made after that date starts a new five years. What is already signed with a timestamp stays valid.

**How others do it:**

| Project | Build | Signing |
| --- | --- | --- |
| macadmins/python | python.org's framework through relocatable-python, `macos-26`, started by hand, one workflow per Python version | `.p12` files in repository secrets, `apple-actions/import-codesign-certs`, an app-specific password for `notarytool` |
| relocatable-python | a script, no workflow or release | none, each file is left ad hoc signed |
| python-build-standalone | builds CPython and every library from source, macOS on GitHub runners | releases are ad hoc signed and attested. It has a rehearsal that signs and notarizes from Linux with a key in Azure's vault, and publishes nothing yet |

python-build-standalone's archive can also be used as it is, checked with `gh attestation verify`. That needs no build, and is 3.8 MB larger in the zip with 43 files to sign.

## Keeping it current

CPython releases in the year to 2026-12-29:

| Version | Dates |
| --- | --- |
| 3.14 | 3.14.3 February 3, .4 April 7, .5 May 10, .6 June 10, .7 August 5, .8 September 30, .9 October 21, .10 October 25, .11 December 8 |
| 3.15 | 3.15.0 October 9, .1 October 21, .2 October 25, .3 December 8 |

- **About one every five weeks:** following the newest version is ten release days in the year.
- **Security entries in the changelog:** 3 in 3.15.1, 3 in 3.15.2 and 14 in 3.15.3. Of those 20, the ones in code this Python contains and the daemon uses are the three expat updates (2.9.0, 2.10.0, 2.11.0) and a buffer overflow in `bytearray`. The rest are in `ssl`, `http`, `asyncio`, network host names, `tarfile` extraction, `imaplib`, Windows and zstd.
- **expat matters most here**, because the daemon reads XML it did not write: update feeds and other apps' property lists.
- **OpenSSL:** python.org moved from 3.5.9 to 3.5.10 between 3.15.1 and 3.15.3. A build without it has nothing to update.
- **SQLite, zlib, bzip2 and libffi** come from macOS and are updated with it. SQLite is 3.54.0 on 27.3.1 and 3.51.0 on 26.6.2.
- **Today's wait is similar.** MacAdmins Python's newest release is 3.15.1 from October 23, so it has expat 2.9.0 and neither later fix. It had no release between May 19 and October 23.
- **A fix reaches people as a Downtimer nightly:** the app looks once a day, and installs on *Restart to Update* or by itself with `UpdateAutoRestart`. Every update is the whole zip, so each nightly is 20.3 MB in place of 12.1.

## What changes in the code

| Where | Change |
| --- | --- |
| `daemon/dependencies.py` | `managed_python3`'s default path becomes the one in the app, and its pin Downtimer's own team in place of MacAdmins'. As it is, a run under any other Python is allowed only while an approved `managed_python3` exists, else exit 2. `SETUP_TOOLS` and `setup_missing` drop it. |
| `app/Sources/Downtimer/AppConfig.swift` | `DaemonLocator.defaultPythonPath` becomes the bundled program, found from `AppIdentity.appResources`. `PythonPath` still overrides it. |
| `app/Sources/Downtimer/ToolProbe.swift` | `managed_python3` leaves `tools` and `minimumTools`, or stays as an optional override. `interpreterMissing` can no longer happen without a damaged app. |
| `app/Sources/Downtimer/SetupProgress.swift`, `SetupSteps.swift`, `SetupRecheck.swift` | Setup has four steps. `checksRun`, `pythonCommand`, `pythonReleasesURL` and the smithjw-recipes repo go. |
| `app/Sources/Downtimer/UpdateHealth.swift` | the health probes always have an interpreter, so *not probed: no interpreter* goes, and every update is tested. |
| `daemon/batch_handover.py`, and commands handed to a person | they name `managed_python3`, which a new Mac would not have. |
| `build.sh` | fetch by hash, copy, compile bytecode, one more line in `NESTED_CODE`. Its own `PYTHON` stays a full Python, since the cut-down one has no pip. |
| `tests/test_classification.py`, `tests/test_git_light_opt_in.py` | they compare the Python and Swift lists. |

**One thing to test first:** the updater replaces the app while a check may be asleep. The daemon already ends with exit 75 when its script was replaced, and its interpreter's files would now be replaced with it.

## Not tested

- A Developer ID signature, notarization, and library validation with one team.
- The app itself using the bundled Python. The daemon ran from inside a sealed copy of the app, started by hand.
- Any workflow. No GitHub runner was used.
- macOS 13 to 15. The build asks for 13.0 and ran on 26.6.2 and 27.3.1.
- An update or a rollback with a Python inside the app.
- The full suite on the `.pyc`-only and zipped layouts, and on macOS 26.
- CFPreferences through `ctypes` with a value a profile forces.
