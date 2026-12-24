# Auto-update, drawn from the code

Every part of Downtimer's experimental updater and of the release that feeds it, one chart per part, each followed by a short walk-through. The names in the charts are the names in the code: functions and types in `app/Sources/Downtimer/Update*.swift`, steps in [`tools/release.sh`](../tools/release.sh), [`tools/release_feed.py`](../tools/release_feed.py) and [`build.sh`](../build.sh). The README's [*The experimental self-updater*](../README.md#the-experimental-self-updater) and [*Publishing an update (experimental)*](../README.md#publishing-an-update-experimental) have the full control flow in prose, and [T12](design-blockage-and-todos.md#t12--ship-updates-through-sparkle) has what is left.

## Components and hosts

```mermaid
flowchart LR
    subgraph operator["The operator's Mac"]
        build["build.sh<br/>seals DowntimerUpdatePublicEDKey<br/>and DowntimerUpdateFeedURL"]
        release["tools/release.sh"]
        feedtool["tools/release_feed.py"]
        notary_tools["xcrun notarytool<br/>xcrun stapler"]
        wrangler["7bridge's wrangler<br/>r2 object put --remote"]
        private_key[("Ed25519 private key file<br/>UPDATE_KEY_FILE")]
    end
    apple["Apple's notary service"]
    subgraph cloudflare["Cloudflare R2"]
        nightly[("bucket downtimer-uwotm8s<br/>https://upd8s.downtimer.jp.net<br/>index.xml, Downtimer.dmg,<br/>releases/latest.json,<br/>releases/version/build/.zip and .dmg")]
        stable[("planned stable bucket<br/>https://updates.downtimer.jp.net")]
    end
    subgraph workers["Cloudflare Workers"]
        redirect["workers/latest-redirect<br/>not deployed: no route or custom domain yet"]
    end
    subgraph mac["A Mac running Downtimer"]
        subgraph bundle["Downtimer.app"]
            public_key[("DowntimerUpdatePublicEDKey<br/>in Info.plist")]
            offer["UpdateOffer"]
            stager["UpdateStager"]
            verification["UpdateVerification<br/>ArchiveSignature"]
            installer["UpdateInstaller"]
            health["UpdateHealth"]
        end
        folder[(".Downtimer-update.noindex<br/>beside the app")]
        watcher["rollback watcher agent<br/>previous/Downtimer.app --rollback"]
    end
    release --> build
    release --> notary_tools --> apple
    release --> feedtool
    private_key --> feedtool
    feedtool -. "public half" .-> build
    release --> wrangler --> nightly
    wrangler -. "not created yet" .-> stable
    redirect -. "R2 binding: get releases/latest.json, head the archive" .-> nightly
    offer --> stager
    stager -- "fetch index.xml, download .zip" --> nightly
    stager --> verification
    public_key --> verification
    stager --> folder
    offer --> installer --> folder
    offer --> health --> folder
    health -- "launchctl bootstrap" --> watcher
    watcher --> installer
```

The operator's Mac builds, notarizes, signs the feed and uploads. `tools/release.sh` runs `build.sh` with the public half of the key that `release_feed.py --public-key` derives from the private key file, so the private key never leaves the operator's Mac and the public key is sealed into every build as `DowntimerUpdatePublicEDKey`. The same build seals the feed URL as `DowntimerUpdateFeedURL`. Apple's notary service sees the zipped app and the disk image. The nightly bucket `downtimer-uwotm8s`, behind `https://upd8s.downtimer.jp.net`, holds `index.xml`, `Downtimer.dmg`, the pointer `releases/latest.json`, and each release's zip and disk image under `releases/<version>/<build>/` (0.1.0, published before that, stays at the root). The latest redirect in `workers/latest-redirect` reads the pointer through a bucket binding; it has no route or custom domain until the operator chooses how it is served (*The latest redirect*, below). The stable bucket on `https://updates.downtimer.jp.net` is planned and not created. On a Mac running Downtimer, `UpdateOffer` drives `UpdateStager` (fetch, download, verify with `ArchiveSignature` and `UpdateVerification`, stage), `UpdateInstaller` (swap) and `UpdateHealth` (arm, report, judge). Their files live in `.Downtimer-update.noindex` beside the app, and the rollback watcher is the previous version's own executable, started by a one-shot launchd agent.

## The release pipeline

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant R as tools/release.sh
    participant B as build.sh
    participant N as notarytool and stapler
    participant H as hdiutil and codesign
    participant F as tools/release_feed.py
    participant W as wrangler
    participant R2 as R2 downtimer-uwotm8s
    Op->>R: tools/release.sh [--dry-run] [--no-dmg]
    Note over R: refusals before anything is built:<br/>outside the checkout 1, wrangler config 2,<br/>dirty tree 3, setting missing 4, no wrangler 5, key 6
    R->>B: SIGNING_IDENTITY, UPDATE_PUBLIC_KEY,<br/>UPDATE_FEED_URL, INSTALL_DIR=""
    B-->>R: build/Downtimer.app (build.sh failed 7)
    Note over R: read back version, build, feed URL, key (8)
    R->>R: ditto -c -k --keepParent (9)
    alt not --dry-run
        R->>N: notarytool submit --wait (10), status Accepted (11)
        R->>N: stapler staple (12), stapler validate (13)
        R->>R: spctl --assess --type execute (14)
    end
    R->>R: ditto -c -k --keepParent, Downtimer-version-build.zip (15)
    opt unless --no-dmg
        R->>H: hdiutil create -fs APFS -format ULFO (16)
        R->>H: hdiutil verify (17)
        alt --dry-run
            R->>H: codesign --sign - (18)
        else signed
            R->>H: codesign --sign identity --timestamp (18)
            R->>N: notarytool submit --wait (19), status Accepted (20)
            R->>N: stapler staple (21), stapler validate (22)
            R->>R: spctl --assess --type open (23)
        end
    end
    R->>R2: curl https://upd8s.downtimer.jp.net/index.xml?release=stamp
    R2-->>R: 200 kept, 403 or 404 empty, else stop (24)
    R->>F: --key --archive zip --url https://domain/releases/version/build/zip --feed index.xml (25)
    R->>R: printf build/release/latest.json, dmg null under --no-dmg (26)
    loop releases/version/build/ zip and dmg, the dmg again as Downtimer.dmg, releases/latest.json, then index.xml
        R->>Op: print the wrangler command in full
        Op->>R: Return
        R->>W: r2 object put bucket/key --remote
        W->>R2: upload (27, 28, 29, 30, 31 on failure)
    end
```

The numbers in parentheses are the script's exit codes, each stopping the run at that step. Nothing is built until the script knows it runs inside the checkout, with no wrangler config in or above the working directory, from a clean tree (or `ALLOW_DIRTY=1`), with its settings and wrangler present and the key readable. The build is never installed. The app is zipped for submission, notarized, stapled and assessed, then zipped again so the stapled ticket is inside the archive the updater downloads. Unless `--no-dmg`, the stapled app and a link to `/Applications` become a compressed APFS disk image, which is verified, signed, notarized, stapled and assessed on its own. A dry run signs the image ad hoc and skips every notarization step. The live feed is fetched with a cache-busting query so earlier entries are kept, and `release_feed.py` signs the zip into it with the zip's versioned URL, leaving every earlier item's URL as it was. The pointer `latest.json` names this release's zip and disk image, or `null` for the disk image under `--no-dmg`. Each upload is printed and waits for Return. Archives go up first, under `releases/<version>/<build>/`, so nothing names an archive that is not there; the pointer goes before the feed. With a disk image, the same file is uploaded a second time as `Downtimer.dmg` with `max-age=300`, the stable name the splash page at `https://downtimer.jp.net` links, so a release never redeploys the page. A dry run prints the five commands, or three with `--no-dmg`, and runs none.

## The latest redirect

```mermaid
flowchart TD
    request["a request reaches the Worker"] --> prefix{"path starts<br/>/releases/latest/?"}
    prefix -- no --> pass["fetch(request), unchanged"]
    prefix -- yes --> method{"GET or HEAD?"}
    method -- no --> m405["405, Allow: GET, HEAD"]
    method -- yes --> name{"Downtimer.dmg<br/>or Downtimer.zip?"}
    name -- no --> n404["404"]
    name -- yes --> pointer{"bucket.get<br/>releases/latest.json"}
    pointer -- "null" --> p404["404: no release has been published"]
    pointer -- "not a JSON object" --> j404["404"]
    pointer -- read --> path{"dmg or zip field is a string<br/>starting /releases/, no '..'?"}
    path -- "no, or null under --no-dmg" --> f404["404"]
    path -- yes --> head{"bucket.head(path)"}
    head -- "null" --> h404["404: not in the bucket"]
    head -- found --> redirect["302, Location: OBJECT_ORIGIN + path"]
```

`latestRedirect` in `workers/latest-redirect/src/latest-redirect.js` is the chart, and `node --test` runs it against a fake bucket in the `run-tests.sh` gate *worker (node --test)*. Every answer under the prefix carries `Cache-Control: no-store`, so neither a redirect nor a 404 outlives the next release, and the redirect is a 302 because browsers cache a 301 with no expiry. `OBJECT_ORIGIN` is `https://upd8s.downtimer.jp.net` in `wrangler.jsonc`, so the `Location` points at the bucket whichever hostname serves the Worker. That hostname is the operator's choice, open in T12: `get.downtimer.jp.net` as the Worker's Custom Domain, or a route `upd8s.downtimer.jp.net/releases/latest/*` checked with `curl -si` before anything links it, because Cloudflare's documentation does not say a route takes precedence over an R2 custom domain on the same hostname. [releasing.md](releasing.md)'s *Deploy the latest redirect* has the steps.

## One update check in the app

```mermaid
flowchart TD
    start(["UpdateOffer.check(), a minute after launch, then every 24 hours"]) --> disabled{"UpdatesDisabled true<br/>in any layer?"}
    disabled -- yes --> discard["discardStagedBuildIfDisabled()<br/>updater idle: turned off"]
    disabled -- no --> feed_pref{"UpdateFeedURL from the<br/>preference domain?"}
    feed_pref -- "profile's forced value,<br/>else the user's" --> have_feed["feedURL"]
    feed_pref -- "absent or blank" --> sealed{"DowntimerUpdateFeedURL<br/>sealed in Info.plist?"}
    sealed -- yes --> have_feed
    sealed -- "empty" --> unconfigured["updater idle: no UpdateFeedURL is set"]
    have_feed --> owner{"ownershipRefusal()<br/>owned by this user?"}
    owner -- "no" --> idle_owner["updater idle: why<br/>(root-owned: hand-over chart)"]
    owner -- yes --> key{"UpdateStager.stage()<br/>publicKey sealed?"}
    key -- no --> refused_key["refused: no DowntimerUpdatePublicEDKey"]
    key -- yes --> https{"UpdateURLPolicy.allows(feedURL)<br/>https, or http to loopback"}
    https -- no --> refused_https["refused: the feed URL is not https"]
    https -- yes --> writable{"the app's folder<br/>writable?"}
    writable -- no --> refused_folder["refused: not writable by this user"]
    writable -- yes --> fetch["transport.fetch(feedURL)<br/>UpdateFeed.parse"]
    fetch --> select{"UpdateFeed.select<br/>newer, macOS allows,<br/>not in refused.json"}
    select -- none --> current["current: why"]
    select -- newer item --> already{"already in staged/?"}
    already -- yes --> staged
    already -- no --> size{"length within 512 MB,<br/>download size equals length?"}
    size -- no --> refused_size["refused: size"]
    size -- yes --> ed{"ArchiveSignature.verify<br/>Ed25519 against the sealed key"}
    ed -- no --> refused_sig["refused: signature does not verify"]
    ed -- yes --> unpack["UpdateStager.dittoUnpack<br/>ditto -x -k into incoming/"]
    unpack --> one{"exactly one Downtimer.app?"}
    one -- no --> refused_contents["refused: archive contents"]
    one -- yes --> bundle{"UpdateVerification.verifyBundle<br/>identifier, build, checks app,<br/>running copy's team, notarized"}
    bundle -- no --> refused_bundle["refused: why"]
    bundle -- yes --> staged(["staged/Downtimer.app and staged.json<br/>UpdateOffer.isStaged"])
```

`UpdatesDisabled` is asked first and wins from any layer, and with it a build already staged is deleted. The feed URL comes from `UpdatePreferences.read(_:sealedFeedURL:)`: a profile's forced `UpdateFeedURL`, else the user's, else the `DowntimerUpdateFeedURL` the build sealed. With none, the updater is idle and makes no request. Before anything is fetched, `ownershipRefusal` requires a copy this user owns, because a copy that cannot be swapped must have nothing staged beside it. `UpdateStager.stage` then requires a sealed public key, an `https` feed and a writable app folder, fetches and parses the feed, and selects the newest build newer than the running one that this macOS can run and that has not failed its health check here. The download must match the feed's length, verify against the sealed Ed25519 key, unpack to exactly one `Downtimer.app`, and pass `UpdateVerification.verifyBundle`: the bundle identifier, the build the feed named, the nested checks app, and a signature from the running copy's team that meets a notarized Developer ID requirement. `incoming/` is removed whatever happened.

## The restart, the swap and the rollback

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Old as running copy (UpdateOffer)
    participant I as UpdateInstaller
    participant L as UpdateRunLocks
    participant H as UpdateHealth
    participant LD as launchd
    participant New as new copy
    participant W as rollback watcher
    alt Restart to Update
        User->>Old: restart()
    else UpdateAutoRestart, nothing busy
        Old->>Old: attemptAutoRestart()
    end
    Old->>I: install(signing:), verifyBundle again
    I->>L: takeAll: apple, git, thirdparty (flock, no wait)
    alt a light is running
        L-->>Old: deferred, restart waits, offer stays up
    else all three taken
        I->>I: BundleSwap.exchange (RENAME_SWAP)
        I->>I: keepAsPrevious: old bundle to previous/
        I->>L: release
    end
    Old->>H: arm: health-pending.json, rollback-agent.plist
    H->>LD: bootstrapAgent: launchctl bootstrap gui/uid
    alt arming failed
        Old->>I: undoInstall: previous back, new restaged
    else armed
        LD->>W: previous/Downtimer.app --rollback installed path
        Old->>LD: exit 75 under launchd, or open -n and quit
        LD->>New: KeepAlive starts the swapped bundle
        New->>H: reportHealthIfPending: health.json menubarUTC
        New->>H: probe: daemon imports, Downtimer Checks --run-checks --help
        loop every second
            W->>H: judge(pending, report, now)
        end
        alt menubar within 30 s and both probes true
            W->>W: healthy: remove health-pending.json and the agent plist, exit 0
        else no menubar by 30 s, a probe false, or probes unfinished at 60 s
            W->>I: rollBack, retried every 5 s for up to 15 minutes
            I->>I: exchange previous/ back, build added to refused.json, previous/ removed
            W->>New: forceTerminate copies at the installed path
            W->>LD: wait 12 s for KeepAlive, else open the restored copy
        end
    end
```

A restart is chosen, by the *Restart to Update* button or by `UpdateAutoRestart` while no menu, window or check is busy. `UpdateInstaller.install` verifies the staged bundle again and takes all three run locks without waiting, so a running light defers the swap and the offer stays. With the locks, `BundleSwap.exchange` swaps the two bundles in one rename, and the old one becomes `previous/Downtimer.app`. `UpdateHealth.arm` writes `health-pending.json` and the rollback agent and bootstraps it. If arming fails, `undoInstall` puts everything back and nothing restarts. Otherwise the menubar copy exits 75 for `KeepAlive` (or a hand-opened copy opens the new bundle and quits). The new copy writes `health.json` when its menubar is up, then runs the two probes. The watcher judges every second: healthy is the menubar within 30 seconds and both probes true, and unhealthy is no menubar by 30 seconds, a failed probe, or probes unfinished at 60 seconds. Unhealthy rolls back under the same three locks, records the failed build in `refused.json` so it is never staged again, and restarts the restored copy.

## The one-time hand-over for a root-owned copy

```mermaid
flowchart TD
    owner{"UpdateHandover.owner(of:)<br/>the installed bundle's owner"} -- "this user" --> feed["read the feed"]
    owner -- unreadable --> idle1["idle: the owner could not be read"]
    owner -- "another user" --> idle2["idle: owned by another user"]
    owner -- root --> parent{"the folder above<br/>writable by this user?"}
    parent -- no --> idle3["idle: a standard user,<br/>nothing can be staged beside it"]
    parent -- yes --> answered{"UpdateHandover.read<br/>an answer recorded?"}
    answered -- "done, declined or failed" --> idle4["idle: the one-time offer was answered<br/>never offered again"]
    answered -- no --> assess{"UpdateManagement.assess"}
    assess -- "a profile forces UpdatesDisabled or UpdateFeedURL" --> managed["idle: this Mac is managed"]
    assess -- "munki: ManagedInstalls.plist or /Library/Managed Installs" --> managed
    assess -- "Jamf: /usr/local/jamf/bin/jamf or its plist" --> managed
    assess -- "profiles status: MDM enrollment Yes" --> managed
    assess -- "profiles did not answer, or no MDM enrollment line" --> unknown["idle: whether this Mac is managed is unknown"]
    assess -- "MDM enrollment: No" --> offered(["handoverOffered<br/>Allow Updates… in the title bar"])
    offered -- click --> handover["handOver(): do shell script chown -R user:staff<br/>with administrator privileges"]
    handover --> record["UpdateHandover.write: done, declined or failed"]
    record -- done --> feed
```

The hand-over exists for a copy that root owns, which a package, munki, Jamf or an AutoPkg `.install` leaves in `/Applications`. A copy dragged into `~/Applications` from the disk image is the user's and never reaches this chart. A root-owned copy is offered once, and only when the user can write the folder above it (an administrator), no earlier answer is recorded, and every management signal says the Mac is not managed. A forced profile key, munki, Jamf or MDM enrollment means managed, and an unanswered or unreadable `profiles` means unknown, and both leave the updater idle with no button. Accepted, one administrator password runs `chown -R <user>:staff` on the bundle, the answer is recorded, and the feed is read at once. A declined or failed offer is recorded and never made again.

## The files in `.Downtimer-update.noindex`

```mermaid
stateDiagram-v2
    [*] --> Empty
    Empty --> Incoming: download begins, incoming/ created
    Incoming --> Empty: any refusal or failure, incoming/ removed
    Incoming --> Staged: verifyBundle accepted, staged/Downtimer.app and staged.json
    Staged --> Empty: UpdatesDisabled true, staged/ and staged.json deleted
    Staged --> Staged: a newer build replaces the staged one
    Staged --> Swapped: install, staged.json removed, old bundle in previous/
    Swapped --> Armed: arm, health-pending.json and rollback-agent.plist
    Swapped --> Staged: arming failed, undoInstall restages
    Armed --> Reported: new copy writes health.json
    Reported --> Kept: healthy, health-pending.json and the agent plist removed
    Armed --> RolledBack: unhealthy
    Reported --> RolledBack: unhealthy
    RolledBack --> Empty: previous/ swapped back and removed, build in refused.json, records removed
    Kept --> Incoming: the next newer build
```

| State | Files present |
| --- | --- |
| Empty | nothing, or only `refused.json` |
| Incoming | `incoming/archive.zip`, `incoming/unpacked/` |
| Staged | `staged/Downtimer.app`, `staged.json`, and `previous/` from an earlier update |
| Swapped | `previous/Downtimer.app`, the version that was installed |
| Armed | `previous/`, `health-pending.json`, `rollback-agent.plist` |
| Reported | the same, and `health.json` |
| Kept | `previous/Downtimer.app` (exactly one previous version), and `health.json` from the last update |
| RolledBack | `refused.json` naming the failed build |

`incoming/` exists only during one download and unpack and is removed when the attempt ends. A verified bundle moves to `staged/` with `staged.json`. Turning updates off deletes a staged build, but never `previous/`. The swap leaves the old version in `previous/`, replacing any earlier one. Arming adds the pending record and the agent plist, and the new copy's report adds `health.json`. A healthy update removes the pending record and the plist and keeps `previous/` for the next rollback. An unhealthy one swaps `previous/` back, records the build in `refused.json`, and removes `previous/`, the pending record, the report and the plist.
