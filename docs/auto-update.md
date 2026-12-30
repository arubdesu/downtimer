# Auto-update, drawn from the code

Every part of Downtimer's experimental updater and of the release that feeds it, one chart per part, each followed by a short walk-through. The names in the charts are the names in the code: functions and types in `app/Sources/Downtimer/Update*.swift`, steps in [`tools/release.sh`](../tools/release.sh), [`tools/release_feed.py`](../tools/release_feed.py) and [`build.sh`](../build.sh). *The experimental self-updater* in [app.md](app.md#the-experimental-self-updater) and [*Publishing an update (experimental)*](build-and-delivery.md#publishing-an-update-experimental) have the full control flow in prose, and [T12](design-blockage-and-todos.md#t12--ship-updates-through-sparkle) has what is left.

## Components and hosts

```mermaid
flowchart LR
    subgraph operator["The operator's Mac"]
        build["build.sh<br/>seals DowntimerUpdatePublicEDKey<br/>and DowntimerUpdateFeedURL"]
        release["tools/release.sh"]
        feedtool["tools/release_feed.py"]
        notary_tools["xcrun notarytool<br/>xcrun stapler"]
        wrangler["wrangler, pinned in workers/latest-redirect,<br/>or $WRANGLER<br/>r2 object put --remote"]
        private_key[("Ed25519 private key file<br/>UPDATE_KEY_FILE")]
    end
    apple["Apple's notary service"]
    subgraph cloudflare["Cloudflare R2"]
        nightly[("bucket downtimer-uwotm8s<br/>https://upd8s.downtimer.jp.net<br/>index.xml, Downtimer.pkg, Downtimer.dmg,<br/>releases/latest.json,<br/>releases/version/build/.zip, .dmg and .pkg")]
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
        folder[(".&lt;bundle name&gt;-update.noindex<br/>beside the app")]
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

The operator's Mac builds, notarizes, signs the feed and uploads. `tools/release.sh` runs `build.sh` with the public half of the key that `release_feed.py --public-key` derives from the private key file, so the private key never leaves the operator's Mac and the public key is sealed into every build as `DowntimerUpdatePublicEDKey`. The same build seals the feed URL as `DowntimerUpdateFeedURL`. Apple's notary service sees the zipped app, the disk image and the package. The nightly bucket `downtimer-uwotm8s`, behind `https://upd8s.downtimer.jp.net`, contains `index.xml`, `Downtimer.pkg`, `Downtimer.dmg`, the pointer `releases/latest.json`, and each release's zip, disk image and package under `releases/<version>/<build>/` (0.1.0, published before that, stays at the root). The latest redirect in `workers/latest-redirect` reads the pointer through a bucket binding; it has no route or custom domain until the operator chooses how it is served (*The latest redirect*, below). The stable bucket on `https://updates.downtimer.jp.net` is planned and not created. On a Mac running Downtimer, `UpdateOffer` drives `UpdateStager` (fetch, download, verify with `ArchiveSignature` and `UpdateVerification`, stage), `UpdateInstaller` (swap) and `UpdateHealth` (arm, report, judge). Their files live in `.Downtimer-update.noindex` beside the app, and the rollback watcher is the previous version's own executable, started by a one-shot launchd agent.

## The release pipeline

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant R as tools/release.sh
    participant B as build.sh
    participant N as notarytool and stapler
    participant H as hdiutil and codesign
    participant P as pkgbuild, productbuild and productsign
    participant F as tools/release_feed.py
    participant W as wrangler
    participant R2 as R2 downtimer-uwotm8s
    participant G as gh
    participant GH as GitHub arubdesu/downtimer
    Op->>R: tools/release.sh [--dry-run] [--no-dmg]
    Note over R: refusals before anything is built:<br/>outside the checkout 1, wrangler config 2,<br/>dirty tree, ALLOW_DIRTY, an assume-unchanged path<br/>or an ignored file the build reads, in a release 3,<br/>setting missing 4, no wrangler 5,<br/>version not a folder or tag name, or build not YYYYMMDD.HHMM 6,<br/>then for a release, through gh with GH_HOST=github.com, never git fetch:<br/>gh missing, logged out, a token expiring within two hours,<br/>no token without a refresh,<br/>a classic token without repo, no push access or failing 7,<br/>GitHub's main lacks HEAD 8, tag on GitHub 9,<br/>the build's zip, or an item of its build in the live feed, already on the update host 10,<br/>no bullet for the build in the commit's CHANGELOG.md 11<br/>(7 to 11 reported and passed in a dry run, skipped by --local),<br/>build/release.lock held or build/release/recovery.txt there 12, key 13
    R->>B: SIGNING_IDENTITY, UPDATE_PUBLIC_KEY, BUILD_VERSION,<br/>UPDATE_FEED_URL, INSTALL_DIR=""
    B-->>R: build/Downtimer.app (build.sh failed 14)
    R->>R: ditto build/Downtimer.app to build/release, the one copy shipped
    Note over R: read back version, build, exact commit id, feed URL, key,<br/>then HEAD and the tree unchanged, every file read in the commit (15)
    R->>R: ditto -c -k --keepParent (16)
    alt not --dry-run
        R->>N: notarytool submit --wait (17), status Accepted (18)
        R->>N: stapler staple (19), stapler validate (20)
        R->>R: spctl --assess --type execute (21)
    end
    R->>R: ditto -c -k --keepParent, Downtimer-version-build.zip (22)
    opt unless --no-dmg
        R->>H: hdiutil create -fs APFS -format UDRO, then hdiutil convert -format ULMO (23)
        R->>H: hdiutil verify (24)
        alt --dry-run
            R->>H: codesign --sign - (25)
        else signed
            R->>H: codesign --sign identity --timestamp (25)
            R->>N: notarytool submit --wait (26), status Accepted (27)
            R->>N: stapler staple (28), stapler validate (29)
            R->>R: spctl --assess --type open (30)
        end
    end
    R->>P: pkgbuild, productbuild --synthesize --product, the Distribution checked and given its title and two domains, productbuild (31)
    alt --dry-run
        R->>R: the pkg left unsigned
    else signed
        R->>P: productsign with the Installer identity (32)
        R->>N: notarytool submit --wait (33), status Accepted (34)
        R->>N: stapler staple (35), stapler validate (36)
        R->>R: spctl --assess --type install (37)
    end
    opt --local
        R->>Op: the zip, dmg and pkg paths, then exit 0: no feed, upload, tag or release
    end
    R->>R2: curl https://upd8s.downtimer.jp.net/index.xml?release=stamp (38 if curl fails)
    R2-->>R: 200 kept, 404 empty (39 if its body cannot be removed), anything else, 403 included, stop (40)
    R->>F: --key --archive zip --url https://domain/releases/version/build/zip --feed index.xml --notes release-notes.md (41, a live feed that is not an appcast included)
    R->>R: printf build/release/latest.json, dmg null under --no-dmg (42)
    loop releases/version/build/ zip, dmg and pkg
        R->>Op: print the wrangler command in full
        Op->>R: Return
        opt the first upload
            R->>GH: again: the token's expiry, compare main...commit, tag absent (43)
            R->>R: write build/release/recovery.txt, named by every later FATAL
        end
        R->>W: r2 object put bucket/key --remote
        W->>R2: upload, a failure stopping the run: zip 43, dmg 44, pkg 45
    end
    opt not --dry-run
        R->>Op: print both gh api tag commands in full
        Op->>R: Return alone
        R->>G: again: the token's expiry, compare main...commit, tag absent (46)
        G->>GH: POST git/tags, the annotated tag object on the built commit (46)
        G->>GH: POST git/refs, refs/tags/tag naming it (46)
        R->>Op: name build/release/recovery.txt for a stop from here
        R->>GH: gh api git/ref/tags/tag, then git/tags/sha, three tries: an annotated tag on the commit built (47)
        R->>Op: print gh release create, only now the tag is judged
        Op->>R: Return alone
        R->>GH: again: the token's expiry, an annotated tag naming the commit built, the archives are there (48)
        R->>G: gh release create tag pkg dmg zip --verify-tag --target commit --notes-file, --prerelease below 1.0 or with a -suffix such as -rc.1 (48)
        G->>GH: the release, its notes from CHANGELOG.md, the archives attached
        R->>GH: three tries: the release published, not a draft, every archive attached, and the tag once more (48)
    end
    loop the dmg again as Downtimer.dmg, the pkg again as Downtimer.pkg, releases/latest.json, then index.xml
        R->>Op: print the wrangler command in full
        Op->>R: Return
        R->>W: r2 object put bucket/key --remote
        W->>R2: upload, a failure stopping the run: Downtimer.dmg 49, Downtimer.pkg 50, latest.json 51, index.xml or the recovery file's removal after it 52
    end
```

The numbers in parentheses are the script's exit codes, each stopping the run at that step. Nothing is built until the script knows it runs inside the checkout, with no wrangler config in or above the working directory, from a clean tree (a dirty one only for a dry run with `ALLOW_DIRTY=1`, or `--local`), with its settings and wrangler present, no other release holding `build/release.lock`, and the key readable. The build is never installed. The app is zipped for submission, notarized, stapled and assessed, then zipped again so the stapled ticket is inside the archive the updater downloads. Unless `--no-dmg`, the stapled app alone becomes a compressed APFS disk image, the download for automated clients, which is verified, signed, notarized, stapled and assessed on its own. Then the stapled app becomes the installer package a person downloads: a distribution package for Apple silicon that offers the person's own `~/Applications` and every account's `/Applications`, signed with the Installer identity, notarized, stapled and assessed on its own. A dry run signs the image ad hoc, leaves the package unsigned, and skips every notarization step. The live feed is fetched with a cache-busting query so earlier entries are kept; only a 404 starts an empty feed, since a 403 is a refusal and a feed written from nothing would drop every earlier entry, and `release_feed.py` signs the zip into it with the zip's versioned URL and the build's `CHANGELOG.md` section as its notes, leaving every earlier item's URL and notes as they were. The pointer `latest.json` names this release's zip, disk image and package, or `null` for the disk image under `--no-dmg`. Each upload is printed and waits for Return. The archives go up first, under `releases/<version>/<build>/`, so nothing names an archive that is not there. Then, after its own Return each (only an empty line goes ahead, at every prompt), the annotated tag `v<version>-<build>` on the commit that was built is made on GitHub through its API with `gh api`, never `git push`, and `gh release create` makes its GitHub release from that tag, with the package, the disk image and the zip attached and the notes of the commit's `CHANGELOG.md` section that names the build, a prerelease below 1.0. Only once the release is published do the rest go up: with a disk image, the same file a second time as `Downtimer.dmg` with `max-age=300`, the package a second time as `Downtimer.pkg`, the stable names the splash page at `https://downtimer.jp.net` links, so a release never redeploys the page, then the pointer, then the feed. So whoever reads the pointer or the feed finds the build's archives and its GitHub release. A dry run prints the seven upload commands, or five with `--no-dmg`, and runs none. After each Return the checks are asked again, since a prompt can wait any length of time: before the tag, that `main` contains the commit and no tag has the name; before the release, that the tag still names the commit. Once the tag is made, the run names the recovery file, reads the tag back and judges it, and only then prints the `gh release create` command, since `--verify-tag` asks only that a tag of the name exists. After the first upload's Return, `main` and the tag are asked again, and `build/release/recovery.txt` is written with every command that finishes the release by hand for the commit that was built; every later stop names it, no run starts while it is there, and the feed's upload, which finishes the release, removes it. Before anything is built, a release refuses, through `gh` and never `git fetch`, a `gh` that is missing, logged out or without push access, a commit GitHub's `main` does not contain, a tag of the release's name on GitHub, a build whose zip the update host already has, and a build no bullet in the commit's `CHANGELOG.md` names; a dry run reports each and continues, and prints the tag and the release commands without running them. `--local` stops after the package, with a signed build and its archives and nothing published.

Pulling a build is not part of the script. The operator fetches the live feed, runs `release_feed.py --remove <build>`, which writes the feed without that item and, with `--pointer`, a `latest.json` for the newest build left, and uploads them with wrangler, as [docs/releasing.md](releasing.md#pull-a-build-from-the-feed-and-r2) says. Nothing is re-signed, since each item's signature covers its own zip alone. On a Mac, the next look withdraws a staged copy of the build ([One update check in the app](#one-update-check-in-the-app)), never downgrades an installed one, and refuses the feed while its newest build is below the floor the pulled build set.

## The latest redirect

```mermaid
flowchart TD
    request["a request reaches the Worker"] --> root{"path is /Downtimer.pkg<br/>or /Downtimer.dmg?"}
    root -- yes --> method
    root -- no --> prefix{"path starts<br/>/releases/latest/?"}
    prefix -- no --> pass["fetch(request), unchanged"]
    prefix -- yes --> method{"GET or HEAD?"}
    method -- no --> m405["405, Allow: GET, HEAD"]
    method -- yes --> name{"Downtimer.pkg, Downtimer.dmg<br/>or Downtimer.zip?"}
    name -- no --> n404["404"]
    name -- yes --> pointer{"bucket.get<br/>releases/latest.json"}
    pointer -- "null" --> p404["404: no release has been published"]
    pointer -- "not a JSON object" --> j404["404"]
    pointer -- read --> path{"pkg, dmg or zip field is a string<br/>starting /releases/, no '..'?"}
    path -- "no, null under --no-dmg,<br/>or no pkg before 2026-12-28" --> f404["404"]
    path -- yes --> head{"bucket.head(path)"}
    head -- "null" --> h404["404: not in the bucket"]
    head -- found --> redirect["302, Location: OBJECT_ORIGIN + path"]
```

`latestRedirect` in `workers/latest-redirect/src/latest-redirect.js` is the chart, and `node --test` runs it against a fake bucket in the `run-tests.sh` check *worker (node --test)*. Every answer under the prefix or at a root name has `Cache-Control: no-store`, so neither a redirect nor a 404 outlives the next release, and the redirect is a 302 because browsers cache a 301 with no expiry. `OBJECT_ORIGIN` is `https://upd8s.downtimer.jp.net` in `wrangler.jsonc`, so the `Location` points at the bucket whichever hostname serves the Worker. That hostname is the operator's choice, open in T12: `get.downtimer.jp.net` as the Worker's Custom Domain, or a route `upd8s.downtimer.jp.net/releases/latest/*`, with `upd8s.downtimer.jp.net/Downtimer.pkg` and `/Downtimer.dmg` for the root names, checked with `curl -si` before anything links it, because Cloudflare's documentation does not say a route takes precedence over an R2 custom domain on the same hostname. [releasing.md](releasing.md)'s *Deploy the latest redirect* has the steps.

## One update check in the app

```mermaid
flowchart TD
    start(["UpdateOffer.check(), a minute after launch, then every 24 hours"]) --> recover{"recoverInterruptedInstall()<br/>install.json finished or absent?"}
    recover -- "still there" --> stopped["stop: staged/ may hold the installed version"]
    recover -- yes --> disabled{"UpdatesDisabled true<br/>in any layer?"}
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
    writable -- yes --> inflight{"any build's health check<br/>in flight? (health-pending.json within<br/>watcherLifetime of awake time in its boot,<br/>or a verdict not yet written)"}
    inflight -- yes --> failed_inflight["failed: the health check is in flight;<br/>nothing is staged or installed"]
    inflight -- no --> sweep["sweepLeftovers, when update.lock is free<br/>incoming/ and previous-aside- older than 2 h"]
    sweep --> fetch["transport.fetch(feedURL)<br/>cancelled past 1 MiB<br/>UpdateFeed.parse"]
    fetch --> withdraw["recordListingAndWithdraw, under update.lock, waiting up to 2 s<br/>feed-listing.json: what this feed URL lists,<br/>unless a later fetch is recorded: then nothing changes<br/>staged build not listed: delete staged/ and staged.json,<br/>kept in withdrawn.json until that worked<br/>lock still busy: nothing written"]
    withdraw --> floor{"floorRefusal<br/>newest build number at least<br/>this feed URL's verified floor?"}
    floor -- "older" --> refused_floor["refused: the feed's newest build is older<br/>than one whose archive verified from it"]
    floor -- yes --> select{"UpdateFeed.select<br/>newer than running and installed,<br/>macOS allows, not in refused.json"}
    select -- none --> current["current: why"]
    select -- newer item --> below{"at least this feed URL's floor?"}
    below -- no --> current_floor["current: the newest build this Mac can take<br/>is below the floor; nothing is downloaded"]
    below -- yes --> already{"already in staged/?"}
    already -- yes --> staged
    already -- no --> size{"length within 512 MB,<br/>download cancelled past length,<br/>download size equals length?"}
    size -- no --> refused_size["refused: size"]
    size -- yes --> ed{"ArchiveSignature.verify<br/>Ed25519 against the sealed key"}
    ed -- no --> refused_sig["refused: signature does not verify"]
    ed -- yes --> unpack["UpdateStager.dittoUnpack<br/>ditto -x -k into incoming/uuid/"]
    unpack --> one{"exactly one Downtimer.app?"}
    one -- no --> refused_contents["refused: archive contents"]
    one -- yes --> bundle{"UpdateVerification.verifyBundle<br/>identifier, build, checks app,<br/>running copy's team, notarized"}
    bundle -- no --> refused_bundle["refused: why"]
    bundle -- yes --> relock{"update.lock taken,<br/>install.json still absent,<br/>no health check in flight,<br/>not refused, not older than<br/>the floor or the staged build,<br/>still in feed-listing.json?"}
    relock -- no --> failed_relock["failed, refused or current:<br/>nothing in staged/ is replaced"]
    relock -- yes --> raise["floor raised to the bundle's own CFBundleVersion,<br/>feed-floor.json read again before writing"]
    raise --> staged(["staged/Downtimer.app and staged.json<br/>UpdateOffer.isStaged"])
```

An install that `install.json` says was interrupted is finished first (*The restart, the swap and the rollback*, below), and while it is not, the look stops there. `UpdatesDisabled` is asked next and wins from any layer, and with it a build already staged is deleted. The feed URL comes from `UpdatePreferences.read(_:sealedFeedURL:)`: a profile's forced `UpdateFeedURL`, else the user's, else the `DowntimerUpdateFeedURL` the build sealed. With none, the updater is idle and makes no request. Before anything is fetched, `ownershipRefusal` requires a copy this user owns, because a copy that cannot be swapped must have nothing staged beside it. `UpdateStager.stage` then requires a sealed public key, an `https` feed and a writable app folder, fetches the feed, cancelling it past 1 MiB, and parses it. Nothing is fetched while any build's health check is in flight: `health-pending.json` was armed less than `UpdateHealth.watcherLifetime` ago, and not more than five minutes ahead of now, in this copy's update folder or, for a renamed copy's first update, in the shared one when its record names this copy's path. The install that staging leads to would empty `previous/`, which that check's watcher rolls back to. Whatever happens next, the look takes `update.lock`, waiting up to 2 seconds, and records what the feed lists in `feed-listing.json` (a response older than the recorded listing changes nothing, and a listing dated more than five minutes ahead is written over), and a staged build the feed no longer lists is deleted, kept in `withdrawn.json`, neither offered nor installed, until the deletion worked or the feed lists it again. Both files are written only under the lock; a lock still busy after the wait changes nothing until the next look. A feed whose newest build number is older than this feed URL's floor in `feed-floor.json`, the newest build from it whose archive verified, is refused, since the feed is unsigned and an older copy of it could offer an older signed build; the floor rises only under `update.lock`, after `verifyBundle` accepted a bundle, and only to the build that bundle states itself, so neither an item the feed merely lists nor a signed archive listed under a misstated number can raise it. After the download, staging takes `update.lock` and reads `install.json`, `health-pending.json`, `refused.json`, the floor and `staged.json` again before it replaces `staged/`, so a slower look never puts an older build over a newer one, and stages nothing the latest listing for its feed no longer names. Then it selects the newest build newer than the running one, and than the installed one when that is newer, that this macOS can run and that has not failed its health check here. The download is cancelled once it passes the feed's length, and must match it, verify against the sealed Ed25519 key, unpack to exactly one `Downtimer.app`, and pass `UpdateVerification.verifyBundle`: the bundle identifier, the build the feed named, the nested checks app, and a signature from the running copy's team that meets a notarized Developer ID requirement. Each attempt downloads into its own `incoming/<uuid>/`, which is removed whatever happened, and `incoming/` goes with `rmdir` once empty. Both transfers ask for `Accept-Encoding: identity`, refuse a response with any other `Content-Encoding` before its body, and give up after an hour. Each transfer has its own session, built by `CappedTransfer.configuration()`, with no cache and no cookie store: it accepts no cookie and sends none, a redirect's included. Cancelling the task that awaits a transfer cancels the transfer.

## *Check for Updates…*, asked for by a person

```mermaid
flowchart TD
    menu(["Check for Updates… in the application menu<br/>AppDelegate.checkForUpdates"]) --> open
    titlebar(["Check for Updates in the title bar, Option held<br/>StagedUpdate.checkNow"]) --> open
    open["AppDelegate.lookForUpdates<br/>MainMenu.beginWindowedSession, UpdateCheckWindow.show"] --> model["UpdateCheckModel.look()<br/>installing: nothing, else Checking for updates…"]
    model --> asked{"UpdateOffer.lookAskedFor()<br/>an asked look running?"}
    asked -- yes --> same["await that look's answer"]
    asked -- no --> wait["exclusiveLook(downloads: false)<br/>waits while any look runs"]
    wait --> look["the chart above, through UpdateFeed.select<br/>and the floor, with nothing downloaded"]
    look --> answer{"UpdateLookAnswer"}
    same --> answer
    answer -- "newer(item, staged: false)" --> offer_install["Downtimer version (build) is available<br/>Built date. You have version (build).<br/>the item's notes as plain text<br/>Install, Not Now"]
    answer -- "newer(item, staged: true)" --> offer_restart["the same, It is downloaded and checked.<br/>Restart to Update, Not Now"]
    answer -- "newest(why)" --> newest["Downtimer version (build) is the newest build<br/>OK"]
    answer -- "off(why)" --> off["Downtimer does not look for updates here<br/>the refusal: turned off, no UpdateFeedURL is set,<br/>or the root-owned copy's reason<br/>OK"]
    answer -- "failed(why)" --> failed["The update did not finish<br/>OK"]
    offer_install -- Install --> install["UpdateOffer.installAsked()<br/>exclusiveLook(downloads: true): the chart above in full"]
    install -- "staged(record)" --> ready["Downtimer version (build) is ready to install<br/>Restart to Update, Not Now"]
    install -- "anything else" --> failed
    ready -- "Restart to Update" --> restart["UpdateOffer.restart(), the next chart"]
    offer_restart -- "Restart to Update" --> restart
    restart -- "failed(why)" --> failed
    restart -- "waits" --> waiting["Waiting for a check to finish<br/>the lights running and how far they are<br/>a moving bar, Cancel"]
    waiting -- "every 2 s: no light running, or the tenth look" --> restart
```

The application menu's *Check for Updates…*, after *About Downtimer*, and the title bar's *Check for Updates* while Option is held, both call `AppDelegate.lookForUpdates`, which opens one window, `UpdateCheckWindow`, and runs `UpdateOffer.lookAskedFor`. A second ask while that look runs starts nothing and gets the same answer, and a scheduled look already running ends first. The asked look is the chart above with `UpdateStager.stage(feedURL:downloads: false)`: everything up to `UpdateFeed.select` and the floor runs as in a scheduled look, so a build the feed stopped listing is still withdrawn, and a newer build is answered as `.available(item)` without a download. The note it records is `available: build <build> (<version>), not downloaded`, which the About window's *Updates* row shows and the title bar's slot turns into *Update available*. The window names the build: its version and build, its build date read from the UTC build stamp in local time, the running build, and the item's notes, the `<description>` from the feed, shown with `Text(verbatim:)` so nothing in them is read as Markdown or HTML or opens a link. *Install* runs `installAsked`, a full look that downloads, verifies and stages the newest build, and the window then offers *Restart to Update*, which runs `restart()` as the title bar's button does. A restart that fails says why in the window. One that finds a check running shows *Waiting for a check to finish*, names the lights running and the count from `progress-<light>.json`, such as *15 of 16 upstream versions done*, and restarts by itself: `UpdateCheckModel.pollWait` looks every 2 seconds and asks again once no `run-<light>.lock` names a live process, or at every tenth look, since a finished light leaves its pid in the file. *Cancel*, or closing the window, ends the wait and keeps the build staged. The title bar's *Restart to Update* opens the same window when its restart waits or fails. The answers that do nothing name the updater's own reason: `UpdatePreferences.refusal` for `UpdatesDisabled` and a missing feed, and `ownershipRefusal`'s reason for a copy the updater cannot swap. The scheduled looks a minute after launch and every 24 hours are unchanged: they stage a newer build without asking.

`tools/release_feed.py --notes` writes the notes. `tools/release.sh` passes the same `release-notes.md` it gives the GitHub release, the CHANGELOG.md section that names the build, and the tool writes it into the item as `<description sparkle:format="plain-text"><![CDATA[…]]></description>`, after `sparkle:minimumSystemVersion` and before the enclosure, which is unchanged. Plain text and not HTML, because the app shows it as text and Sparkle 2.4 and later show a `plain-text` description as text too. A `]]>` in the notes is split across two CDATA sections, and characters XML 1.0 does not allow are dropped. Items already in the feed keep their description when a build is added or removed. Builds before notes ignore the element, and `UpdateFeed.parse` reads it from CDATA or escaped text, keeps the first 20,000 characters and reads an item without one as having no notes. AutoPkg's `SparkleUpdateInfoProvider` reads the enclosure and versions, and the description only for a recipe that asks to copy it into pkginfo.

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
    Old->>I: install(signing:arm:), verifyBundle again
    I->>L: update.lock, then checks.lock, then apple, git, thirdparty (flock, no wait)
    alt a check is running
        L-->>Old: deferred, restart waits, offer stays up; the update window shows it and asks again
    else all three taken, held to the end
        I->>I: read install.json and staged.json again; staged build newer than the installed one on disk?
        I->>I: clear an expired pending record; empty previous/, write install.json (from, to, installed path); F_FULLFSYNC it and the folder, stop if that fails
        I->>I: BundleSwap.exchange (RENAME_SWAP)
        I->>I: move the old bundle from staged/ to previous/
        alt the move failed
            I->>I: exchange back, commit, restart failed
        end
        I->>H: arm from the on-disk build: health-pending.json (uptime, boot session), rollback-agent.plist
        H->>LD: bootstrapAgent: bootout of this path's label only, launchctl bootstrap gui/uid
        alt arming failed
            I->>I: putBack: previous back, new restaged, commit
        else armed
            I->>I: staged.json removed; commit: F_FULLFSYNC the records and folders, then install.json removed, kept if a flush fails
        end
        I->>L: release
    end
    alt failed or put back
        I-->>Old: restart failed, offer stays up
    else armed
        LD->>W: previous/Downtimer.app --rollback installed path
        Old->>LD: exit 75 under launchd; by hand, kickstart -k the menubar job if its pid's executable, read with proc_pidpath before the swap, is inside the installed bundle, else or on failure open -n, 5 s each, one stopped at its limit counting as started; quit only once one exited 0, else undo the install with no verdict, journaled
        LD->>New: KeepAlive starts the swapped bundle
        New->>LD: ensureWatcherIfPending: no watcher running: arm again from now unless the report is final, then bootstrap
        New->>H: reportHealthIfPending: health.json menubarUTC, menubarUptime and bootSession; a menubar-only report resumes its probes; a final one is left
        New->>H: probe: daemon imports, Downtimer Checks --run-checks --help, the second even after the first was stopped
        loop every second
            W->>H: judge(pending, report, now)
        end
        alt menubar within 30 s and both probes true
            W->>W: healthy: under update.lock, remove health-pending.json and the agent plist, exit 0
        else the pending record is not this attempt any more
            W->>W: exit, nothing swapped
        else a probe false, even beside one that was stopped
            W->>I: rollBack(cause: .failed), retried every 5 s for up to 15 minutes
            I->>I: only for this attempt with previous/ at fromBuild: build added to refused.json, exchange previous/ back, previous/ removed
        else no menubar by 30 s, a probe stopped at 30 s, or probes unfinished 90 s after the menubar
            W->>I: rollBack(cause: .timedOut), retried the same way
            I->>I: the same checks: attempt added to timed-out.json, refused.json at the second attempt,<br/>exchange previous/ back, previous/ removed
        end
        opt rolled back
            W->>New: forceTerminate copies at the installed path
            W->>LD: wait 12 s for KeepAlive, else open the restored copy
        end
    end
```

A restart is chosen, by the *Restart to Update* button or by `UpdateAutoRestart` while no menu is open, no window is in use and no check this copy started runs. A window is in use while Downtimer is the front app and the Mac had a key press or pointer movement in the last hour, or for an hour after Downtimer was last the front app (`WindowUse`). `UpdateInstaller.install` verifies the staged bundle again and takes `checks.lock` and all three run locks without waiting, so a check that is running defers the swap and the offer stays. Every check process holds `checks.lock` shared from the end of its start delay until its pass ends, so one asleep in that delay defers nothing. The rollback, the undo and recovery take only the run locks, and a check that wakes in a replaced bundle stops before its light imports anything. It holds them until the install is armed or undone, so the swap and the arming are one transaction. It refuses a staged build that is not newer than the installed one read on disk, empties `previous/`, and writes `install.json` with the builds it moves from and to and the installed path before it swaps, so a crash between the steps leaves a record. `install.json` and the update folder are flushed with `fcntl(F_FULLFSYNC)` before the swap, and one commit step, shared with recovery and the undo, flushes the records and folders before the journal is removed, keeping it when a flush fails; a journal that cannot be flushed before the swap stops the install. `BundleSwap.exchange` swaps the two bundles in one rename, and the old one moves to `previous/Downtimer.app`; if that move fails, the swap is exchanged back and nothing restarts, so no build is ever installed with no previous version kept. `UpdateHealth.arm` writes `health-pending.json`, with the on-disk build as `fromBuild` and the uptime and boot session, and the rollback agent, labeled for this installed path, and bootstraps it. If arming fails, `putBack` swaps the old version back and restages the new one under the same locks, and nothing restarts. Otherwise `staged.json` and `install.json` are removed, and the menubar copy exits 75 for `KeepAlive` (or a hand-opened copy opens the new bundle and quits). The new copy writes `health.json` when its menubar is up, then runs the two probes, each stopped at 30 seconds. The watcher judges every second: healthy is the menubar within 30 seconds of arming and both probes true. A probe that answered false is a failure. No menubar by 30 seconds, a probe stopped at its limit, or probes unfinished 90 seconds after the menubar came up is a timeout. Either rolls back under the same three locks and restarts the restored copy; a failure records the build in `refused.json` so it is never staged again, and a timeout records the attempt in `timed-out.json`, so the build is offered once more, and refuses it at a second attempt. A watcher swaps nothing unless the pending record is still its attempt and `previous/` contains the attempt's old build.

At launch, before the health report is written, and at the start of every look, `recoverInterruptedInstall` finishes a leftover `install.json` under `update.lock` and the three run locks, and the look stops while it is not finished. The new build installed means the swap happened: the old one is moved to `previous/` if it is still in `staged/`, and a move that fails keeps `install.json` and `staged.json` for the next look. The health check is then armed, unless `health-pending.json` already names the new build, which means an attempt is in flight whose time and report are kept. A record is not proof of a watcher, so a watcher is started when `launchctl print` does not show one running, with the attempt armed again from now unless its report is final, and `install.json` stays until one runs. Either way the old build, if it is the running copy, relaunches into the new one unless that already reported in full. At launch the same watcher start is done for a record that names the running build. When the old build is installed and the new one is in `previous/`, the journal is finished only once the new one is back in `staged/`. A recovery that arms makes the build it armed for report: this copy reports at once if it is that build, and relaunches into it if not. The old build installed means it never swapped or was put back: the new one is moved back to `staged/` if it is in `previous/`, and stays offered. Neither means a build installed by hand: a pending check for the new build is disarmed, so no watcher swaps over it, and updates go on. The watcher, too, reads the installed build under the locks and swaps nothing over a build it was not judging. A copy opened by hand relaunches through launchd's menubar job, with `launchctl kickstart -k`, when the job's process, its pid from `launchctl print` and its executable from `proc_pidpath` read before the swap, runs the installed bundle, since a new copy beside it would hand the icon to the old code and quit before its probes finished. A kickstart that fails falls back to `open -n`, and the copy quits only once one of them exited 0; when neither did, the install is put back with no verdict, journaled like the install, and a recovery's relaunch is put back the same way. Each command has 5 seconds. Recovery finishes only a journal that names this copy's installed path, and each bundle name has its own update folder; a renamed copy's first update is judged in the shared `.Downtimer-update.noindex` by a watcher under the shared label, which is never booted out and counts as running. While this build's check is in flight, nothing is staged or installed, the offer is hidden, and the launch hand-off waits rather than quitting. With no interpreter, the probes do not run, and the report's `unprobed` is judged on the menubar alone when the watcher finds no interpreter either. The deadlines, the in-flight age and the watcher's wait for the locks count awake time, from the system uptime and boot session recorded at arming and at the menubar. A rollback writes its verdict before the swap, keeps the failed build and marks the pending record when the verdict could not be written, which stops updates until a look writes it, and removes the attempt's records under the locks, before it relaunches, only while the pending record is still its own.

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

The hand-over exists for a copy that root owns, which a package, munki, Jamf or an AutoPkg `.install` leaves in `/Applications`. A copy the package installs with *Install for me only*, in `~/Applications`, is the user's and never reaches this chart, and *Install for all users of this computer* leaves a root-owned copy in `/Applications` that does. A root-owned copy is offered once, and only when the user can write the folder above it (an administrator), no earlier answer is recorded, and every management signal says the Mac is not managed. A forced profile key, munki, Jamf or MDM enrollment means managed, and an unanswered or unreadable `profiles` means unknown, and both leave the updater idle with no button. Accepted, one administrator password runs `chown -R <user>:staff` on the bundle, the answer is recorded, and the feed is read at once. A declined or failed offer is recorded and never made again.

## The files in `.<bundle name>-update.noindex`

```mermaid
stateDiagram-v2
    [*] --> Empty
    Empty --> Incoming: download begins, incoming/uuid/ created
    Incoming --> Empty: any refusal or failure, incoming/uuid/ removed
    Incoming --> Staged: verifyBundle accepted, staged/Downtimer.app and staged.json
    Staged --> Empty: UpdatesDisabled true, staged/ and staged.json deleted
    Staged --> Staged: a newer build replaces the staged one
    Staged --> Empty: the feed no longer lists it, staged/ and staged.json deleted
    Staged --> Staged: the feed no longer lists it and its deletion failed, build kept in withdrawn.json
    Staged --> Installing: install, previous/ emptied, install.json written and flushed
    Installing --> Staged: the swap, the move to previous/ or the arming failed, all put back
    Installing --> Armed: swapped, old bundle in previous/, armed, staged.json and install.json removed
    Installing --> Installing: a crash; the next launch finishes from install.json
    Armed --> Reported: new copy writes health.json
    Reported --> Kept: healthy, health-pending.json and the agent plist removed
    Armed --> RolledBack: failed or timed out
    Reported --> RolledBack: failed or timed out
    RolledBack --> Empty: previous/ swapped back and removed, build in refused.json or its attempt in timed-out.json, records removed
    RolledBack --> Held: the verdict could not be written, failed build kept in previous/, record marked unrecordedVerdict
    Held --> Empty: a look writes the verdict, previous/ and the records removed
    Armed --> Staged: the relaunch started nothing, put back with no verdict
    Kept --> Incoming: the next newer build
```

| State | Files present |
| --- | --- |
| Empty | nothing, or only `refused.json`, `timed-out.json`, `feed-floor.json`, `feed-listing.json` and `update.lock` |
| Incoming | `incoming/<uuid>/archive.zip`, `incoming/<uuid>/unpacked/`, one folder per attempt |
| Staged | `staged/Downtimer.app`, `staged.json`, `previous/` from an earlier update, and `withdrawn.json` while a deletion has not worked |
| Installing | `install.json` (builds, time, installed path), and the two bundles at whichever step the transaction reached |
| Armed | `previous/Downtimer.app` (the version that was installed), `health-pending.json` (builds, armed time, uptime, boot session), `rollback-agent.plist` |
| Reported | the same, and `health.json` |
| Kept | `previous/Downtimer.app` (exactly one previous version), and `health.json` from the last update |
| RolledBack | `refused.json` naming a failed build, or `timed-out.json` naming a build with the attempt it timed out in |
| Held | `previous/Downtimer.app` (the failed build) and `health-pending.json` marked `unrecordedVerdict` |

Each `incoming/<uuid>/` exists only during one download and unpack and is removed when the attempt ends. A verified bundle moves to `staged/` with `staged.json`. Turning updates off deletes a staged build, and so does a look at a feed that no longer lists it, but neither touches `previous/`, nor anything while `install.json` exists. `feed-floor.json` keeps, per feed URL, the newest build whose archive verified. An install empties `previous/` and writes `install.json` before it swaps, and ends armed, with the old version in `previous/`, or put back, with the new one staged again; a crash in between is finished at the next launch. Arming adds the pending record and the agent plist, and the new copy's report adds `health.json`. A healthy update removes the pending record and the plist and keeps `previous/` for the next rollback. An unhealthy one swaps `previous/` back, records the build in `refused.json`, or in `timed-out.json` for a first timeout, and removes `previous/`, the pending record, the report and the plist.
