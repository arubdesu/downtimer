# Error handling and exit code map

What each non-zero exit of the daemon and its other entry points means. A fatal error, one meant to stop the run, has its own integer, and the integers ascend in the order the control flow can first reach each one. The exit codes of `build.sh`, `notarize.sh`, `tools/release.sh`, `tools/clean_mac_vm.sh`, `tools/build_is_current.py` and `tools/help_book.py` are beside their control flow in [build-and-delivery.md](build-and-delivery.md). The [README](../README.md) indexes every other document.

A failing *check* is not an error: it is a failing light, and the run still exits 0. Non-zero exits are reserved for being unable to do the job at all, numbered in the order they can first be encountered in `main()`:

| Code | Constant                        | Meaning                      |
| ---- | ------------------------------- | ---------------------------- |
| 1    | `EXIT_BAD_CONFIG`               | `config.json` exists but is  |
|      |                                 | unreadable, invalid JSON, or |
|      |                                 | not a JSON object            |
| 2    | `EXIT_UNSUPPORTED_INTERPRETER`  | the approved interpreter is  |
|      |                                 | missing or fails its pin     |
| 3    | `EXIT_STATUS_DIR_UNWRITABLE`    | status file's parent cannot  |
|      |                                 | be created or written        |
| 4    | `EXIT_STATUS_LOCK_FAILED`       | `status.json.lock` could not |
|      |                                 | be opened or locked          |
| 5    | `EXIT_STATUS_WRITE_FAILED`      | temp-write or rename of      |
|      |                                 | `status.json` failed         |

One more code sits outside that ladder because it is not a failure: **75, `EXIT_ALREADY_RUNNING`** (sysexits' `EX_TEMPFAIL`). Every light the run was asked for was already running in another process, which holds that light's `run-<light>.lock`, so this run logged `<light> is already running (pid N, since <stamp>); this run did nothing` for each and returned before publishing anything or recording churn. It is reached after code 3 and before any light runs; with `--interval` the loop sleeps and tries again instead of returning. Two readers treat it as normal:

| Reader | What it does with 75 |
| --- | --- |
| `Downtimer --run-checks`, the LaunchAgents' path | `DowntimerApp.launchdStatus(forDaemonStatus:)` turns it into 0, so launchd records a clean exit and `launchctl list` shows `0` beside the agent; every other status passes through unchanged |
| the menubar's re-scan | follows the run already going: `watchRun(of:)` reads the holder's pid from the lock file and shows that run's progress until it exits (see *Granular re-scan*) |

`daemon/coverage_report.py` is a second entry point with its own map, numbered the same way — ascending in the order `main()` can first reach them. It reads only what the daemon already wrote and prints markdown, so every failure is "an input is missing" rather than anything about the machine's software:

| Code | Meaning |
| --- | --- |
| 1 | `--section` names something that is not a known section |
| 2 | the support directory does not exist |
| 3 | `resolutions.json` missing or unreadable |
| 4 | `autopkg-recipe-map.json` missing or unreadable |
| 5 | `git-repos.json` missing or unreadable |
| 6 | `autopkg-search-index.json` missing or unreadable |

Every input is read before anything is printed, so a missing file cannot produce a half-generated block that pastes cleanly into the document. Progress and stage timings go to **stderr** rather than stdout — against the usual convention here, because stdout is the markdown payload.

`resolutions.py --recheck` answers rather than fails, so its codes are the window's three words rather than ascending fatals — 0 cleared, 1 still open, 2 could not tell — and everything that keeps a re-check from measuring is 2, in the order `main()` can first reach it:

| Code | Meaning |
| ---- | ------- |
| 2 | arguments argparse refuses; no `--outcome-json` object is printed |
| 2 | the config would not load |
| 2 | an unknown category, or one that needs its light |
| 2 | a category of a light switched off (the Git light while `GitLightEnabled` is not true) |
| 2 | the input it reads is missing, at a foreign schema or malformed; or pin rows are off |
| 2 | `autopkg-cache` with `AutopkgOperatorCacheThresholdGB` at 0, a cache root that does not list, or an unread folder under a total below the threshold |
| 2 | everything left rests on a remote nobody could ask; or an `autopkg-recipes` app is still installed |
| 2 | `status.json.lock` could not be taken |
| 2 | the documents or the input kept changing across both attempts |
| 2 | `resolutions.json` could not be read or written |
| 2 | any exception |

Without `--recheck`, an unreadable config exits 1.

`daemon/dependencies.py --publish`, the Settings window's re-run after it saves a tool path, exits in the order it can first fail. `--verify <name> <path>` exits 1 for a refused candidate, and `--verify-mirror` exits 1 for a refused mirror, each an answer rather than a failure; the bare preflight and `--json` always exit 0.

| Code | Constant | Meaning |
| --- | --- | --- |
| 1 | `EXIT_BAD_CONFIG` | `config.json` exists but would not load |
| 2 | `EXIT_LOCK_NOT_TAKEN` | `status.json.lock` could not be taken; nothing is written, because an unlocked write can be replaced by a light publishing at the same time with no trace |
| 3 | `EXIT_MANIFEST_NOT_WRITTEN` | `dependencies.json` could not be written |

`daemon/snoozes.py`, which the window's snooze control runs, exits in the order `main()` can first fail; the window shows the two an operator can act on in its outcome line:

| Code | Constant | Meaning |
| --- | --- | --- |
| 2 | `EXIT_BAD_ARGUMENTS` | argparse refused the arguments, or neither a finding nor `--cancel` was named |
| 3 | `EXIT_BAD_CONFIG` | `config.json` would not load and `--status` was not given |
| 4 | `EXIT_LOCK_NOT_TAKEN` | `status.json.lock` could not be taken; nothing is written |
| 5 | `EXIT_UNREADABLE` | `snoozes.json` is unreadable or of another schema; it is left as it is |
| 6 | `EXIT_NO_FINDING` | the finding, or the item, is not in `resolutions.json` |
| 7 | `EXIT_WRITE_FAILED` | `snoozes.json` could not be written |

`tools/footprint_run.py`, the operator's measuring run, exits in the order `main()` can first fail; a light that fails or exits non-zero is in the summary, not an exit:

| Code | Constant | Meaning |
| --- | --- | --- |
| 1 | `EXIT_LIVE_TARGET` | the copy or its logs would be the live support folder, inside it or containing it, or the logs would be in `~/Library/Logs/Downtimer`; nothing is copied |
| 2 | `EXIT_COPY_FAILED` | `cp` could not copy the support folder |
| 3 | `EXIT_SUMMARY_FAILED` | `summary.md` or `summary.json` could not be written |

`tools/memory_growth_check.py` exits in the order its run can first fail:

| Code | Meaning |
| --- | --- |
| 2 | a usage error (argparse) |
| 3 | no single menubar `Downtimer` process stayed up for 15s within 45s |
| 4 | the process exited during the run, confirmed by signal 0 finding no such process; the verdict on the samples taken is still printed |
| 5 | it grew: footprint by more than `--max-growth-mb` (50), or `ResolutionWindow.SpanningRowView`s by more than `--max-row-view-growth` (200), first sample to last |
| 6 | growth could not be judged: fewer than two samples, or `footprint` or `heap` did not measure the first or the last sample, and every measure taken stayed under its limit |

The experimental updater has two exit statuses of its own and no fatal path in the menubar: every refusal or failure is logged as `Downtimer: update: <what>` and leaves the installed app as it was.

| Process | Code | Meaning |
| --- | --- | --- |
| the menubar, when launchd started it | 75 | a restart into a swapped bundle: `KeepAlive` restarts a job only after an unsuccessful exit, so launchd logs this one as abnormal |
| `Downtimer --rollback <path>` | 64 | no installed path was given (`EX_USAGE`) |
| `Downtimer --rollback <path>` | 1 | no `health-pending.json`: nothing to watch |
| `Downtimer --rollback <path>` | 2 | the new build was unhealthy and the previous version is back |
| `Downtimer --rollback <path>` | 3 | a rollback was needed and did not happen: a light kept its lock for 15 minutes, or the swap failed |

`tools/release_feed.py` numbers its own, ascending in the order `main()` can first reach them:

| Code | Constant | Meaning |
| --- | --- | --- |
| 2 | (argparse) | a usage error: `--key` missing without `--remove`, `--archive` or `--url` missing without `--public-key` or `--remove`, `--remove` given with `--archive`, `--url`, `--public-key` or `--notes`, `--pointer` or `--pointer-dmg` without `--remove`, or `--pointer-dmg` without `--pointer`. `--feed` defaults to `build/index.xml` |
| 3 | `EXIT_KEY_UNREADABLE` | the key file is missing, or not a base64 32-byte seed or an unencrypted Ed25519 PKCS#8 PEM |
| 4 | `EXIT_ARCHIVE_UNREADABLE` | the archive is missing, not a zip, or has no `Downtimer.app/Contents/Info.plist` |
| 5 | `EXIT_ARCHIVE_INFO_INCOMPLETE` | that Info.plist lacks `CFBundleVersion`, `CFBundleShortVersionString` or `LSMinimumSystemVersion` |
| 6 | `EXIT_KEY_MISMATCH` | the key's public half is not the archive's `DowntimerUpdatePublicEDKey`, and nothing is written |
| 7 | `EXIT_FEED_UNREADABLE` | the existing feed file does not parse, or is not an appcast: an `<rss>` root with a `<channel>` |
| 8 | `EXIT_BUILD_NOT_IN_FEED` | `--remove`: the feed has no item whose `sparkle:version` is the build given, or no feed file is there. The message lists the builds it has, and nothing is written |
| 9 | `EXIT_FEED_WOULD_BE_EMPTY` | `--remove`: the build is the feed's only item, and a feed with no item is not written |
| 10 | `EXIT_POINTER_UNNAMEABLE` | `--remove --pointer`: the newest build left has no zip under `/releases/`, such as the flat 0.1.0 item, so no `latest.json` the latest redirect accepts can name it. Nothing is written |
| 11 | `EXIT_POINTER_WRITE_FAILED` | `--remove --pointer`: the pointer could not be written beside itself and renamed into place. The feed is not written yet, so a rerun works |
| 12 | `EXIT_NOTES_UNREADABLE` | `--notes`: the notes file is missing or not UTF-8, and nothing is written |
| 13 | `EXIT_FEED_WRITE_FAILED` | the feed could not be written beside itself and renamed into place |

`tools/release.sh` has its own map, under *Publishing an update* in *Build and delivery*.

`sidecar/batch_pull.py`, the batch tool, has its own map. Fatal errors that stop the run have distinct ascending codes, in the earliest order `main()` can reach them. 7 and 8 come after the run starts, so both still print the summary and write `batch-pull.json`:

| Code | Constant | Meaning |
| --- | --- | --- |
| 1 | `EXIT_UNEXPECTED` | Python's own exit for an uncaught exception, which includes the daemon's modules failing to import from `../daemon` |
| 2 | `EXIT_USAGE` (argparse) | no `--path`, an unknown argument, or a negative `--pause` |
| 3 | `EXIT_BAD_CONFIG` | `config.json` would not load |
| 4 | `EXIT_REPORT_UNREADABLE` | `resolutions.json` is missing, at a foreign schema or malformed |
| 5 | `EXIT_NO_GIT` | the configured git (`tool_paths.git`, else the dependency default) is not executable, or its signature pin or version floor refuses it |
| 6 | `EXIT_GIT_LIGHT_RUNNING` | another process holds `run-git.lock`: a Git light, or another batch. Not reached with `--dry-run`, which takes no lock |
| 7 | `EXIT_RATE_LIMITED` | a pull's output had a rate-limit answer; the run stopped there and the rest is listed as left |
| 8 | `EXIT_PULL_FAILED` | the run finished and at least one pull failed for another reason (not a fast-forward, a missing credential, a network error) |

An item that is not in the report, could not be re-checked, was filed elsewhere, is already cleared, or has a command other than a fast-forward pull is not an error. It is listed with its reason and changes no exit code.

The window's side of a re-check adds no exit codes and nothing fatal. Each diagnostic goes to the app's stderr, prefixed `Downtimer: recheck <category> [path]:` — one summary per click (`<verdict>; <the pane's line>`), and then whichever of these applies: no outcome report on stdout; the last line is not an outcome report; outcome report schema N is not 1; the report answers X but the question was Y; `report says <word> but the exit status <n> says <word>`, ending either `either side not knowing makes it unknown` or `the exit status wins`; stopped by signal N; stdout still open 5s after exit; and `no answer within 60s; stopped it`, with the signal or exit status it ended on.

A malformed *preference* layer is not fatal: unknown keys are ignored and an unreadable plist contributes nothing. Only `config.json` is strict, because it is hand-authored and version-controlled.

Everything else degrades to a failing light with the reason preserved:

- An exception inside any check is caught in `run_one_check()` and becomes that light's failure summary.
- A dependency that fails its path, signature or version check fails only the light that needs it, via `dependencies.verify_for_light()`.
- The disuse check can only ever *add* a failure, so every way it breaks adds none. An absent usage database, an `osqueryi` that is missing or fails its pin, rows that will not parse, or a database too young to support the threshold all turn it off: nothing is named for removal, light 3 reports everything else as it always did, and the reason is printed in the light's details rather than inferred.
- A usage row whose `last_time` will not convert to a positive integer is dropped rather than defaulted to zero, which would read as 1970 and recommend deleting a perfectly current app.
- A failed `processes` query turns the disuse check off outright rather than falling back to usage records alone, since correcting those records is the only thing liveness is there to do.
- A shared osquery session that cannot be opened — no vendored bindings, no loadable extension — costs speed and nothing else: every reader falls back to its own `osqueryi` spawn and returns the same rows.
- An absent or unreadable munki install report turns the exemption off, and an unreadable catalog degrades it to name matching. Neither fails the light: losing the exemption can only cause a managed app to be named for removal, which is noise rather than a wrong deletion.
- Retries that exhaust every set resign and report the last error.
- A recipe check GitHub's rate limit refused is not retried and is not an error: it keeps its last verdict for the installed version, dated, or is `unknown`, and fails nothing on its own. Its row in `autopkg-checks` blocks nothing. A CLI tool's refused `.download` ask keeps its last cached figure, dated, or is `unknown`.
- A GitHub-backed ask light 3 does not make — inside the six-hour interval, before a reset the fork check recorded, or after this run's first refusal — keeps its last answer, dated, with the reason, and is counted as that answer: a kept update or failure still fails the light, and a kept `current` is never confirmed. Nothing about holding back fails a light on its own.
- A recipe check that fails every retry fails light 3 under `check_errors`, naming `autopkg-checks`, whose blocking row lists each recipe with autopkg's error and the verbose `--check` that reproduces it.
- A light whose run lock cannot be opened runs unlocked and logs `<light>: run lock unavailable, running unlocked`.
- A subprocess timeout surfaces as return code 124 from `dtcommon.run()`. Every child starts in a session of its own (`run_grouped`, and `start_new_session` in `child_usage.run_measured`), and `child_usage.stop` sends SIGTERM to its process group, then SIGKILL to the group after `KILL_GRACE_SECONDS` (2), so what the child started stops with it, and waits at most `SIGKILL_WAIT_SECONDS` (5) more for the leader to exit, since one stuck in the kernel does not exit on SIGKILL. Every reap after a stop is bounded too (`child_usage.reap`, `REAP_WAIT_SECONDS` (1)): `stop_and_reap`, `wait_measured` and `run_grouped` after a timeout, and the footprint runner's `stop_light`. A leader still there is logged to stderr as `child <pid> did not exit after SIGKILL; left unreaped` and left, since a reap with no timeout waited for it for ever and held the light, and `wait_measured` then answers its exit code as `-SIGKILL`; output written before the stop is read for at most `READER_GRACE_SECONDS` (5), one grace shared by the stdout and stderr readers and the stdin writer (`wait_measured`; joined one after another, each took the whole grace on a pipe an escaped descendant holds). Every child is started by `child_usage.spawn` (Popen in a new session, then `track`). Once a stop signal reached the daemon's handler, which sets the stopping flag first, `spawn` refuses with `Stopping` (`dtcommon.run` answers exit 124 `not started, because this process is stopping: <program>`), `track` SIGKILLs a group recorded after the handler's list was taken, `in_parallel` starts no item a worker picks up (`Stopping`), and a KeyboardInterrupt or exit in `in_parallel` cancels the items not started (`shutdown(wait=False, cancel_futures=True)`; an item's own exception still drains the pool first). The main thread waits for the items in steps of `child_usage.STOP_POLL_SECONDS` (0.25) (`concurrent.futures.wait` with a timeout), so a stop signal the kernel delivered to a worker thread runs its handler within a step: blocked on a future with no timeout, it ran only once the running item finished. `on_complete` is called on the main thread as each item finishes. A stop signal landing while the main thread is inside `spawn` is held until the child is recorded, then raised again (`signal.raise_signal`). A launch on another thread is counted in flight (`_spawns_in_flight`) from before Popen to after `track`, and the handler, after `stop_live_groups`, waits up to `IN_FLIGHT_WAIT_SECONDS` (1) for the count to reach 0 (`wait_for_launches_in_flight`) before it ends the process, so with `stop_live_groups`' `SIGNAL_STOP_GRACE_SECONDS` (0.5) the handler ends inside the 2 seconds the app gives a daemon before its SIGKILL (`RecheckOutcome.terminationGrace`); with a 2-second wait it took 2.5, so a child forked as the signal landed is recorded and killed by `track`, not left running. The first stop signal's handler owns the cleanup (`_cleanup_running`): a second stop signal landing during `stop_live_groups` or the in-flight wait returns at once, since handled it found the record empty once a worker had reaped the leader and ended the process before the first one's SIGKILL; a signal held inside `spawn` starts the cleanup when it is raised again. `track` sends SIGKILL to a group recorded while stopping before it takes the record's lock (`kill_group`), and again after. `child_usage.stop_signals_held()` holds a stop signal on the main thread until its block ends, for a commit of more than one file; on another thread it counts the block with the launches in flight, so the handler's in-flight wait lets it finish. The OS copy of a CLI tool (`os_bundled_version`) is asked its version through `dtcommon.run`, not `binary_version`'s plain `subprocess.run`. `stop_children_on_signals` installs no handler for a signal the process inherited as ignored (`nohup`), which stays ignored, since the handler would set the stopping flag and every later run would answer 124. `stop_and_reap` stops a child's group, reaps it, closes its pipes and drops its record, for a child abandoned on a timeout or a broken pipe. The handler's SIGKILL can reach a group whose leader another thread reaped during the grace; pids were allocated one after another on this Mac (measured 2026-12-25), so the id is reused only after about 99,900 other starts. The record's lock is an `RLock`, since the handler runs on the main thread, which may hold it. `stop_live_groups` sends SIGKILL to the groups recorded by the end of its grace, not only those it sent SIGTERM to. Processes outside every recorded group are held for the handler by pid and name (`hold_process`, `release_process`): after `stop_live_groups` it sends each SIGTERM if the pid still has that name (`proc_name`; `stop_held_processes`), so a pid reused since is left alone. The one held today is the Git light's ssh master, which `daemon()`izes into a session of its own (see *One SSH login per host per run*). Files and folders made for a child and removed by its caller once done are held for the handler too (`hold_temporary`, `release_temporary`), which removes them after stopping the groups and held processes (`remove_temporaries`), since it ends the process without running a `finally`: an osquery session's `downtimer-osq-*` folder and `downtimer-extload-*` file stayed behind on every run stopped while it opened. Held the same way: app usage's ATC config (`downtimer-atc-*.conf`, `app_usage.write_atc_config`, removed by `remove_atc_config`), an autopkg check's report plist (`downtimer-report-*.plist`, `checks_autopkg.run_one_check`), a package's scratch folder (`downtimer-pkg-*`, `download_versions.version_in_flat_package`) and the App Store table's copy (`downtimer-appstore-*`, `checks_apple.read_store_offers`). A disk image attached for a version read (`mounted_dmg.attach_and_read`) is not: a run stopped while one is attached leaves it attached, with its `downtimer-dmg-*` mount point, until it is detached by hand or the Mac restarts, since a detach from the handler would start `hdiutil`, which `spawn` refuses while stopping, and wait on it inside the app's 2-second grace. `run_grouped` and `run_measured` stop and reap the child on any exception out of the wait, not only a timeout: an `OSError`, a `MemoryError` or a KeyboardInterrupt with no handler dropped its record and left it running. `run_grouped` uses `stop_and_reap`; `run_measured` uses `stop` and `reap` and leaves the pipes to its reader and writer threads, since closing stdout under a reader blocked in `read` waits for that read: on a pipe an escaped descendant held, Control-C waited for the descendant to exit (15 seconds in review round 14). `stop_and_reap` skips the stop and reap for a child already reaped (`returncode` set), whose pid, and so its group id, can be another process's. A descendant that starts its own session is out of reach. So is a child whose fork-to-exec gap outlasts the handler: `Popen` returns, and `track` records the child, only once it has exec'd, so a launch on a worker thread that stalls in that gap for longer than `IN_FLIGHT_WAIT_SECONDS` (1) is still in flight when the handler ends the process, and the child runs on as an orphan once it execs (a 2.8-second pause injected in review round 10 showed it). Closing it would take a startup handshake through a wrapper process between fork and exec, or a child that checks for its parent, for a gap that is microseconds outside a stalled kernel; it is documented, not built (decision *A child runs in its own session, and a timeout stops its whole process group*).
- osqueryi starts through `child_usage.spawn`, in a session of its own and recorded, so the extensions it forks are in its group; `open_session` answers a `Stopping` refusal as its error. Once osqueryi has started, any exception closes the session (`close_session`) before it leaves `open_session`: a client constructor that raises answers `could not create osquery client: <error>`, any other `Exception` from the connect or the registration wait (`connect_session`) answers `osquery session failed: <type>: <message>`, and anything else is raised again after the close, so osqueryi does not run on and the caller keeps its fallback to the stdin session. A registration reply that is not a count closes the session at once and answers `the registration probe answered <reply>, not a count` (`registered_count` returns None for it): `int()` of it raised, and read as 0 it waited out the whole registration window for a reply no wait changes. `close_session` stops the group with `child_usage.stop` (SIGTERM, SIGKILL after 2 seconds), reaps it with `child_usage.reap` (bounded at 1 second; its own `wait(timeout=10)` held the light 10 seconds more), closes its pipes and drops the record, and `spend_session` SIGKILLs the group, reaps osqueryi (`child_usage.reap`), drops its record and closes its pipes (`close_pipes`), and removes the socket folder and autoload file (`remove_session_files`), so no zombie or files wait for the light's end; `close_session` then skips the stop for a process already reaped, whose pid may be another process's. A spawn that is refused (`Stopping`) or fails (`OSError`) removes the `downtimer-osq-*` socket folder and the `downtimer-extload-*` autoload file made for it, through `close_session`; left, there was one of each per attempt. So does an autoload file that does not write: an `OSError` answers `could not write the extensions autoload file: <error>`, and anything else is raised again after the removal; raised before, the folder and the file stayed, held for a stop handler that may never come. `app_usage.write_atc_config` removes and releases its config the same way when the write raises, then raises again. `open_session` makes one connect per pass of its loop, bounded by what is left of the connect window (`open_within`: the transport's own `open`, once, with the Thrift socket's timeout set for the connect and taken off after; `TSocket._timeout` is None otherwise). A connection probe that fails closes the client, so the next pass connects afresh. Both waits, for the socket and for the tables, check `child_usage.stopping()` on each pass and, once a stop signal reached the handler, close the session (stopping osqueryi's group) and return `not opened, because this process is stopping` (`STOPPING_ERROR`), so a light on a pool worker does not hold the exit for the rest of a 30- or 60-second window. `ExtensionClient.open` is used only for a client without the vendored layout: it tries again until its `timeout` is spent, each try bounded by the socket's timeout, so a 0.31-second budget took 1.74 seconds. `query` and `query_or_spawn` pass the caller's `timeout` to `timed_query` (60 seconds from `munki_managed` and `app_usage`), which waits on the query's worker in steps of `child_usage.STOP_POLL_SECONDS` (0.25) and checks `child_usage.stopping()` after each, so a stop signal on a light running on a pool worker spends the session and returns `not answered, because this process is stopping` (`QUERY_STOPPING_ERROR`) within a step, not at the end of the query's budget. A timed-out query's worker is not waited for: `timed_query` sets the Thrift socket's own timeout to the budget plus `SOCKET_GRACE_SECONDS` (1) before the query (`socket_timeout_setter`, the TSocket `open_within` also uses) and takes it off after an answer, so the worker's read ends by itself; closing the socket does not end a `recv` blocked on it, and joining the worker for 5 seconds more held the light past the caller's timeout. The grace lets the budget's own check spend the session first, rather than a transport error leaving the session in use. A query whose worker raised spends the session too: Thrift raises only for the transport, and a client stopped mid-reply handed the rest of that reply to the next query on it. The connection probe opts out (`spend_on_error=False`): `open_session` closes that client and connects afresh within its window, so no query reads over the stream again, and spent, a manager not quite up yet ended the open. A client without the vendored layout has no socket timeout to set; `timed_query` then logs `osquery: the client has no socket timeout; a query past its budget is ended by stopping osqueryi` once per process, since only `spend_session`'s SIGKILL of osqueryi's group, which closes the other end of the socket, ends the worker's read (a blocked `recv` returned `b''` when its peer process was killed, measured 2026-12-25).
- A query over the shared osquery session that gets no answer within `QUERY_TIMEOUT_SECONDS` (120) answers as `no answer within 120s; osqueryi is stopped`, never as an empty result, and the session is spent (`spend_session`): the Thrift client is closed and osqueryi killed, which ends the worker thread's blocked read, and the session is marked `spent`. `query` on it then answers `session has no manager client`, and `query_or_spawn` falls through to a fresh `osqueryi --json`, as with no session. In `open_session`, the connection probe (`select 1 as probe`) is bounded by what is left of `CONNECT_TIMEOUT_SECONDS` (30) and the registration probe by what is left of `REGISTER_TIMEOUT_SECONDS` (60); either one timing out closes the session and returns `the connection probe got <error>` or `the registration probe got <error>` (decision *A query over the osquery session is bounded at 120 seconds*).
- A report build that raises, or a `resolutions.json` that will not write, leaves the previous report on disk and sets `report_not_refreshed` in `status.json`; the pass goes on (see *Daemon control flow*, step 9). A category whose artifact is on disk and does not read gets one `report.backing-unreadable` row in place of its rows, blocking while its light measured a failure for a reason that names that category, alone or comma-joined with others, snoozed or not (`resolutions.unreadable_backing_rows`, `snoozes.measured_failing`): read from `passed`, a snooze stopped the row blocking and left the snoozed reason with no blocking row to cover it. The categories are those of `RECHECK_BACKING`, the recipe map's, and, in `REPORT_ONLY_BACKING`, `autopkg-checks` for `recipe-checks.json` and each manager's category (`team_managed.CATEGORY_BY_MANAGER`: munki-managed, carafe, workbrew, brewfile) for `team-managed.json` and its `packages` list; each file is parsed once per report build however many categories it backs. `resolve_mac_app_store` reads `mac-app-store.json` through the same check first (`unreadable_document` with `STORE_RECORDS_SCHEMA` and `apps`, then `artifacts.load`), and a `grace_days` that is not a finite number (NaN, or the infinity JSON reads `1e999` as, raised in `int()`) reads as 0, so a root array or `"apps": null` is that row; read directly, it raised in `build_report` and the whole report kept its earlier copy. A row whose key is in `ROWS_NOT_FROM_THEIR_ARTIFACT` stays beside it: `autopkg-repos.search-path-gone` is read from autopkg's preferences, not the recipe map.
- One recipe erroring marks only that recipe; the fan-out completes.
- An unreadable recipe map is logged and ignored, not fatal, so it costs one refresh rather than the light. With no approvals file beside it, any answers it held cannot be read to move, and the map is rebuilt without them.
- An approvals file that will not parse approves no recipe, exact matches included, and is named with its reason in light 3's details, the log and the `autopkg-overrides` row; it fails no light. A one-time move that cannot create the file leaves the recipe map unwritten for that run, so the answers stay where they were.
- An `.install` whose install step cannot be read — a pkg, a variable no Input sets, a YAML recipe, a relative destination, a chain link not on disk — is `unverified` and stays an option, with every row offering it saying so. Only a step that was read and lands elsewhere drops the recipe.
- A receipts directory that cannot be read is recorded as `error` in `pkg-receipts.json`, takes `pkg-receipts` out of `checked`, and fails nothing. A munki catalog that cannot be read, or any one of them, leaves every package unexempted, none blocking and none with a command. A package whose files were rewritten after its receipt is `unknown`, never `behind`.
- A JetBrains Toolbox `state.json` that is missing means no app is Toolbox-managed. One that is unreadable or malformed is logged, keeps the previous recipe map's `toolbox_managed` paths as Toolbox's, and takes `jetbrains-toolbox` out of `checked`. Those entries name no recipe, so `load_recipe_map` keeps every entry with an app, keying a recipe-less one as `app|`, which no recipe lookup asks for. A release feed that will not answer, a toolId with no feed code, a channel quality with no feed type, or a version nothing could read leaves that tool `unknown`, on a row of its own, never current and never failing light 3.
- A pin report that is absent, old, partial, unparsable or of an unknown schema fails nothing: it is reported as not measured recently, with the audit command when its recipe resolves and otherwise the repo command that would make it runnable, and distinguished in the details from a report that ran and found stale pins.
- A configured git root that does not exist fails nothing: light 2's details name it and a passing summary ends with `N locations not found: <roots>`.
- A `softwareupdate` scan that times out or prints nothing parsable fails light 1 under `softwareupdate_unavailable`, which no row closes, and publishes `apple-updates.json` with `scanned` false, so no row is built from an earlier scan's list and `apple-updates` drops out of `checked`. An `apple-updates.json` that will not write is logged (`offered updates not published`) and costs the row its items, never the row: it is built from light 1's reason, and says the list could not be read.
- A `softwareupdate --list` with only `-` lines is a list, not unparsable output, and fails light 1 under `apple_updates_offered`. A `/Library/Preferences/com.apple.SoftwareUpdate.plist` that does not read, records no scan date, describes a scan older than this one, or has no `RecommendedUpdates` list fails nothing: `preferences_not_used` in `apple-updates.json` and a detail line say why, and each record keeps what the prose gave it. An attribute line in a shape the parser does not read is kept in the record's `unparsed` and leaves its title and version empty, never guessed.
- `pin_reports.py` run standalone exits 1 (`EXIT_NO_REPORTS`) when neither report could be read, which is the only fatal condition it has.
- On the app side, an unreadable or undecodable `status.json` renders three gray squares, as does a status older than six hours. So does one of a `schema` this build does not read (`StatusStore.supportedSchema`), with the tooltip naming the schema found. The app's other readers refuse an unknown schema into the state they show for an unreadable file: `resolutions.json` as unreadable in the window and as no work in the menu, `dependencies.json` as no manifest, and `seen-findings.json` as nothing seen yet.
- A registration refused or awaiting approval is not fatal: the icon runs, the launch log and the menu name the agent, and the build is not recorded, so the next launch tries again. The hand-off has no failure of its own: a menubar agent that is not enabled, launchd's copy not seen within ten seconds, or an environment that cannot be read all keep the copy opened by hand, and the reason is logged.

There are no Slack notifications; the menubar icon is the notification channel.
