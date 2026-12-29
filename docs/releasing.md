# Releasing and the splash page

The steps the operator follows by hand to publish a nightly build and to change the splash page at `https://downtimer.jp.net`. Nothing in this repository runs them. The control flow and exit codes of each script are in [build-and-delivery.md](build-and-delivery.md), under [Publishing an update (experimental)](build-and-delivery.md#publishing-an-update-experimental), and [auto-update.md](auto-update.md) draws every part as a chart.

Run every command from the root of the downtimer checkout. That folder has no wrangler config in it or above it, so wrangler cannot edit another project's config. Wrangler is a development dependency of the Worker, pinned to one version in [workers/latest-redirect/package.json](../workers/latest-redirect/package.json) and to its checksums in `package-lock.json`. Run `npm ci` in `workers/latest-redirect` in the checkout you release from, and again after a change to the lockfile. No other checkout or worktree needs its own copy: the tests never run wrangler, and `WRANGLER` set to this copy's full path lets any of them use it. It installs that version into `workers/latest-redirect/node_modules`, which git ignores. The Worker's `.npmrc` sets `omit-lockfile-registry-resolved=true`, so the lockfile records each package's checksum but not the registry it came from, and `npm ci` downloads through whatever registry your own npm config names:

```sh
(cd workers/latest-redirect && npm ci)
```

`npm ci` installs exactly what the lockfile names and fails when `package.json` and the lockfile disagree. `tools/release.sh` uses `workers/latest-redirect/node_modules/.bin/wrangler` when `WRANGLER` is unset, and a release stops with exit 5 when that file is missing. `WRANGLER` is an override: set to the full path of another wrangler executable, the script uses that one. The commands in this document run wrangler as `"$WRANGLER"`, so export it as the pinned copy, which is the one the script uses:

```sh
export WRANGLER="$PWD/workers/latest-redirect/node_modules/.bin/wrangler"
```

Every dry run and release prints whether the pin is npm's latest wrangler. When it is not, the line names the command that raises it. Dependabot also opens a pull request for a newer wrangler, at most one a week and only for a version at least 7 days on npm. To raise the pin, by hand or to test Dependabot's pull request:

```sh
(cd workers/latest-redirect && npm install --save-dev --save-exact wrangler@<version>)
```

```sh
./run-tests.sh
```

Then commit `package.json` and `package-lock.json` together. The tests fail when the lockfile names a registry URL or a version other than the pin.

## Cloudflare settings that must stay as they are

Bot Fight Mode stays off for the zone. It can answer the updater or `curl` with a challenge page, and the Free plan cannot exempt a path. The bucket's Public Development URL stays disabled, because it bypasses the domain's cache and rules. The domain sends no mail, and its SPF, DKIM and DMARC records tell receivers to reject any that claims to come from it.

After a site deploy, `downtimer.jp.net` can keep serving an old `style.css` or image, because Cloudflare's edge caches them and a deploy does not clear that. Compare with `downtimer.pages.dev`, or add a query such as `style.css?v=2`, before deploying again. Give a changed image a new file name.

## Publish a nightly build

1. Merge everything that goes into the build. Pick the build number once, in the shell you will release from, so the changelog and the build agree. Keep it in a shell variable and do not export it: an exported `BUILD_VERSION` stays set for every later run in that shell, and `build.sh` would give the next release the same number. Step 3 passes it to this one run:

```
STAMP="$(date -u +%Y%m%d.%H%M)"
```

The version comes from `APP_VERSION` in [build.sh](../build.sh) (`CFBundleShortVersionString`), not from the changelog. For a new version, change it and `version` in [packaging/build-info.plist](../packaging/build-info.plist) to the same value, because `tools/docs_audit.py` fails the tests when they differ. A nightly that keeps the version changes neither.

Move the entries under *Unreleased* in [CHANGELOG.md](../CHANGELOG.md) to a new section in the form 0.1.0's has: a heading `## [<version>] - <today's date>`, where `<version>` is `APP_VERSION`, a first bullet naming the build, such as `0.1.1 (20270102.0900)`, and a link definition for `[<version>]` at the end of the file. A nightly that keeps a version an earlier section already has uses `<version>+<build>` as its label instead, such as `## [0.1.0+20270102.0900] - 2027-01-02` and `[0.1.0+20270102.0900]: <its disk image URL>`, because a Markdown file has one link definition for each label and a second `[0.1.0]` would point at the first build. The link names the build's disk image. A build released with `--no-dmg` has none, so its link names its zip, which the feed names. The section's text, as the commit has it, becomes the notes of the build's GitHub release, and `tools/release.sh` refuses, before it builds anything, a build that no section headed for its version or build names in a bullet `- … <version> (<build>) …`; a mention outside a bullet does not count, and a `[<version>+<build>]` section that names no build in a bullet is refused rather than replaced by an older `[<version>]` section. Commit it, so every release has its changes listed, and push it to `main` on GitHub: the script tags the commit you release and asks GitHub, through `gh`, whether `main` contains it, refusing it otherwise. It never runs `git fetch`, which can prompt for credentials, and never `git push`: the tag is made on GitHub through `gh api`. Make sure `main` has no uncommitted or untracked changes, no path marked assume-unchanged or skip-worktree, and no ignored file where the build copies from, such as an ignored `daemon/*.py`. `tools/release.sh` refuses a dirty tree, either mark, any file the build reads that the commit lacks, and `ALLOW_DIRTY=1` outside `--dry-run`, because `build.sh` marks such a build `-mod`, and the tag would name a commit that does not contain it. Release from one checkout on one Mac at a time: the run's lock is per checkout, and two runs at once each upload a feed written from the live one they read, so the later upload drops the earlier build's item.
2. Confirm that the notary profile, the Cloudflare login and the GitHub login still work. The *Developer ID Application* and *Developer ID Installer* certificates both expire on February 2, 2027: a release after that needs new ones from the same team, because the updater accepts only that team's signature. `tools/release.sh` checks the last one itself before it builds, and stops when `gh` is missing, its token has expired or expires within two hours (checked again after the tag's and the release's Return, where under five minutes stops that step), a classic token has neither the `repo` nor the `public_repo` scope, or its account cannot push to `arubdesu/downtimer`. A fine-grained token needs the repository's *Contents: write* permission, which the script cannot read before it makes the tag. It never refreshes the token, because a refresh rotates it; if this check says the token expired, run `gh auth login`:

```
xcrun notarytool history --keychain-profile downtimer | head -5
```

```
"$WRANGLER" whoami
```

```
gh auth status --active --no-refresh --hostname github.com
```

3. Run the release. Before it builds anything, it stops if `STAMP` is not `YYYYMMDD.HHMM`, if `gh` is missing, logged out or without push access, if GitHub's `main` does not contain the commit, if the tag `v<version>-<build>` exists on GitHub, if `upd8s.downtimer.jp.net` answers anything but 404 for this build's zip, or its live feed has an item of this build number already, or the feed cannot be checked, or if no bullet in the commit's `CHANGELOG.md` names the build. Every `gh` call goes to github.com, whatever `GH_HOST` your shell has. A dry run, with `--dry-run` added, prints each of these that would stop a release and continues. Then it builds, notarizes and staples the app, makes the zip, the disk image and the installer package, notarizes the disk image and the package, writes `index.xml` and the pointer `latest.json`. The package is signed with the Developer ID Installer identity `packaging/build-info.plist` names, so that identity must be in your keychain: Keychain Access, the *login* keychain, *My Certificates*, `Developer ID Installer: Allister Banks (4H5SXJ6NRT)` with its private key under it. Then it prints each upload and waits for Return before it runs it: the zip, the disk image and the package under `releases/<version>/<build>/`. After them it waits at two more prompts. The first, *Return to make the tag*, asks GitHub again whether `main` contains the commit and no tag has the name, then makes the annotated tag `v<version>-<build>`, such as `v0.1.0-20270102.0900`, on the commit it built, through `gh api` (a tag object, then its ref), names the recovery file, reads the tag back and judges it, and only then prints the `gh release create` command. The second, *Return to create the GitHub release*, reads the tag again and runs `gh release create v<version>-<build>` for `arubdesu/downtimer` with the package, the disk image and the zip attached, the changelog section as its notes, and `--prerelease` while the version is below 1.0 or has a SemVer prerelease suffix, such as `1.0.0-rc.1`. Once the release is published, it prints and waits for Return before each of the rest: the same disk image as `Downtimer.dmg`, the same package as `Downtimer.pkg`, `releases/latest.json`, then `index.xml`, which makes the build live. So the pointer and the feed never name a build whose GitHub release is missing. After the first upload's Return it asks GitHub again about `main` and the tag; after the first it writes `build/release/recovery.txt`, the commands that finish the release from there, and every later stop names that file and the built commit. A stop at any prompt from the first upload's on, or after it, is recovered as [If the run stops after its first upload](#if-the-run-stops-after-its-first-upload) says, and until that file is removed, every run of the script, a dry run and `--local` included, refuses to start, since each would empty `build/release`.

   At every prompt, only Return on an empty line goes ahead. Anything typed first, such as `no`, end of input (Ctrl-D) or Ctrl-C stops the run with that step's own exit code and does nothing for that step. Every stop prints `FATAL (exit <code>): …`, with the code in the text, because through `| tee` the shell's `$?` is `tee`'s; `setopt pipefail` in zsh, or `set -o pipefail` in bash, before the command makes `$?` the script's too, and zsh's `$pipestatus[1]` contains it either way. `tee -i` keeps the log going through a Ctrl-C, so its last lines, the `FATAL` line and the commands the recovery needs, are in the log:

```
setopt pipefail
```

```
BUILD_VERSION="$STAMP" SIGNING_IDENTITY="Developer ID Application: Allister Banks (4H5SXJ6NRT)" NOTARY_PROFILE=downtimer UPDATE_KEY_FILE=~/Documents/downtimer-release/ed25519-seed tools/release.sh 2>&1 | tee -i /tmp/downtimer-release.log
```

Add `--no-dmg` to skip the disk image and its notarization round. The splash page's line for automated clients then keeps the previous `Downtimer.dmg`, the pointer names no disk image, and the GitHub release has the package and the zip.

4. Check what was published. The feed names the new build first, at its `releases/` URL, the pointer names the same build, the GitHub release exists with its archives attached, and Gatekeeper accepts the package and the disk image:

```
curl -s https://upd8s.downtimer.jp.net/index.xml | head -20
```

```
curl -s https://upd8s.downtimer.jp.net/releases/latest.json
```

```
gh release view "v0.1.0-$STAMP" --repo github.com/arubdesu/downtimer
```

Use the version the release names in place of `0.1.0`. 0.1.0, build `20261224.0757`, was published to R2 before the repository's history was squashed, so no commit on `main` is the one it was built from, and it has no tag or GitHub release.

```
spctl --assess --type install -vv build/release/Downtimer-*.pkg
```

```
spctl --assess --type open --context context:primary-signature -vv build/release/Downtimer-*.dmg
```

A build released with `--no-dmg` has no disk image, so skip the second `spctl` check and check the zip's app instead. Unpack it into a new folder, then assess the app:

```
UNPACKED="$(mktemp -d)"
```

```
ditto -x -k build/release/Downtimer-*.zip "$UNPACKED"
```

```
spctl --assess --type execute -vv "$UNPACKED/Downtimer.app"
```

It must print `accepted` and `source=Notarized Developer ID`. The files stay in `build/release/`, named by version and build. A copy of the app that is running finds the new build within 24 hours and offers *Restart to Update*.

### If the run stops after its first upload

Once the first upload's Return is pressed, `build/release/recovery.txt` contains every command that finishes this release, for the commit that was built, whatever `HEAD` is by now, one command per line:

1. an `echo` that prints the version, the build, the built commit and the tag;
2. the archives' three uploads (two under `--no-dmg`), the zip, the disk image and the package, each in a `( cd build/release && … )` of its own, every one but the last ending with `&&`, so a failed upload stops the ones after it. The last ends with `&& UPLOAD_FAILED= || UPLOAD_FAILED=1`: in a shell where any of them failed, every line below that starts with `[ -z "${UPLOAD_FAILED-}" ] &&` does nothing, so no tag, release, pointer or feed is made for archives that are not all there. Pasting the uploads again clears it once they all succeed, and a new shell has none;
3. the tag's read, which prints `tag <sha>`, `commit <sha>` for a lightweight tag, or `Not Found (HTTP 404)`;
4. the two lines that make the tag, the first ending with `&&`, so no ref is made when the tag object is not;
5. `gh release view … --json isDraft,assets`, which prints `release not found`, or the release's `isDraft` and the archives attached so far;
6. the tag check, ending with `&&`, and `gh release create`. The check reads the tag and requires an annotated tag object naming the built commit; otherwise it prints `STOP: the tag … is not an annotated tag naming …` and `gh release create` does not run. `--verify-tag` alone asks only that a tag of that name exists;
7. the draft line: the tag check again, then, only when `gh release view` says `isDraft` is `true`, `gh release upload … --clobber` with the archives, replacing any half-uploaded, and `gh release edit … --draft=false`. `gh release create` makes a draft, uploads the archives, then publishes it, so a stop in between leaves a draft. On a published release, or none, the line does nothing;
8. the published check, `[ "$(gh release view … --json isDraft --jq .isDraft)" = false ] &&`, so the lines after it run only once the release is published;
9. the last four uploads (three under `--no-dmg`), `Downtimer.dmg`, `Downtimer.pkg`, `releases/latest.json` and `index.xml`, joined by `&&`, so a failed one stops the ones after it.

Each names `--hostname github.com` or `--repo github.com/arubdesu/downtimer`, because `GH_HOST` set by the script does not reach your shell. The file has no `#` comment lines and no unpaired quotes, so it pastes into zsh as it is, where `interactivecomments` is off and a `#` line is run as a command. The `FATAL` line names the exit, the built commit and the file:

```
cat build/release/recovery.txt
```

Finish the release from the files in `build/release`, the ones the feed was signed for, by pasting the lines this table names from that file, in the file's order. *The rest* is the published check and the last four uploads. Paste a line that ends with `&&` together with the line after it; alone, it leaves zsh waiting at `cmdand>`.

| Exit | What is published | Lines to run |
| --- | --- | --- |
| 43, with no recovery file (a declined first upload, or `nothing uploaded, since GitHub's main no longer shows …` or `… has a tag … now`) | nothing; the file is written only after these | none: fix what the `FATAL` line names and run step 3 again, as for any exit below 43 |
| 43, with the recovery file: the `FATAL` line says the zip's upload failed or was interrupted (a declined zip upload writes no file, and is the row above) | the zip may be on R2 | all of them |
| 44 or 45, declined (`no confirmation for …`) | the archives the `FATAL` line lists as on R2 already; nothing names them | all of them from the upload that stopped |
| 44 or 45, failed or interrupted (`the upload of … failed`, `interrupted while …`) | the archives listed before it, and the one it names may be written or not | all of them from the upload that stopped: each upload replaces what is there |
| 46 | the archives; the tag, when its ref's call failed after GitHub made it, or Ctrl-C stopped it | the tag's read; when it answers `Not Found (HTTP 404)`, the two lines that make it; then the release's three and the rest |
| 47 | the archives and the tag | never a bare `gh release create`, since `--verify-tag` asks only that a tag of the name exists; the tag's read; when the tag is not `tag <sha>` naming the built commit, remove it as below and run the two lines that make it; then the release's three and the rest |
| 48, before the release | the archives and the tag; the release, or a draft of it, when Ctrl-C stopped `gh release create` | `gh release view`; when it answers `release not found`, the tag check and `gh release create`; when it shows `"isDraft": true`, the draft line, or delete the draft with `gh release delete <tag> --repo github.com/arubdesu/downtimer --yes` (the tag stays) and run the tag check and `gh release create`; then the rest |
| 48, `no release made, since the tag … is gone from GitHub` | the archives | the two lines that make the tag, then the tag check and `gh release create`, then the rest |
| 48, `no release made, since the tag … is a … naming …, not an annotated tag naming …` | the archives, and a tag that is not this release's | the ref's `DELETE` the `FATAL` line names, then the two lines that make the tag, then the tag check and `gh release create`, then the rest |
| 48, `no release made, since the tag … could not be read` | the archives, and the tag or not | the tag's read first, once GitHub answers, then the row above that fits what it prints, or the tag check and `gh release create` when it prints `tag <sha>` naming the built commit; then the rest |
| 48, `the release … is a draft` | the archives, the tag, and a draft release | the draft line, then the rest |
| 48, `the release … is published without …` | the archives, the tag, and a published release missing the archives it names | the `(cd build/release && gh release upload … --clobber)` command the `FATAL` line names, then the rest |
| 48, `… GitHub could not be asked whether it is published and its tag unchanged` | the archives, the tag and the release | `gh release view` and the tag's read, once GitHub answers; then the row above or below that fits what they print, or the rest when the release is published and the tag is `tag <sha>` naming the built commit |
| 48, `the release … was made, and the tag on GitHub is no longer …` | the archives, the release, and a tag that is not the one made | the two deletions the `FATAL` line names, then the two lines that make the tag, then the tag check and `gh release create`, then the rest |
| 49 to 52, declined (`no confirmation for …`) | the archives, the tag, the release, and the uploads the `FATAL` line lists as on R2 already; the object it names was not written, so the one before stays live: 49 leaves the previous `Downtimer.dmg`, 50 the previous `Downtimer.pkg`, 51 the previous `releases/latest.json`, 52 the previous `index.xml` | the published check and the uploads from the one that stopped to `index.xml` |
| 49 to 52, failed or interrupted (`the upload of … failed`, `interrupted while …`) | as above, and the object it names may be written or not | first look at that object with `curl -q -sI https://upd8s.downtimer.jp.net/<object>` (add `?check=<anything>` to skip a cached copy); either way, the published check and the uploads from the one that stopped to `index.xml`: each upload replaces what is there |
| 52, `the release … is finished, and … could not be removed`, or `interrupted while the recovery file was removed` | everything | none: remove the file as below |

The tag's read prints `tag <sha>`; the commit that tag object names must be the one in the file's first line. The tag check runs the same comparison:

```
gh api --hostname github.com repos/arubdesu/downtimer/git/tags/<sha> --jq .object.sha
```

Remove a tag that names another commit, or a lightweight tag (`commit <sha>`), before making it again:

```
gh api --hostname github.com -X DELETE repos/arubdesu/downtimer/git/refs/tags/<tag>
```

Then remove the file, so the script runs again:

```
rm build/release/recovery.txt
```

Running the release again instead, rather than finishing this one, needs a new `STAMP`: this build's zip may be on R2, and step 3's archive check stops a run with the same one with exit 10. A new `STAMP` also needs its own bullet in `CHANGELOG.md`, committed and pushed to `main`, as step 1 says. After a stop at 50 to 52, `Downtimer.dmg`, from 51 on `Downtimer.pkg`, and after 52 `releases/latest.json` may already name the stopped build, so the splash page's downloads and the latest redirect point at it until the new run's uploads replace them; the feed never named it. A stop before 49 leaves nothing naming it, only its archives, tag and release. Remove `build/release/recovery.txt` before that run.

A stop before the first upload's Return, any exit below 43, a declined first upload, or a 43 from the checks right after its Return, publishes nothing and writes no recovery file: fix what the `FATAL` line names and run step 3 again. Exit 9 on that run, `the tag … is on GitHub already and names this commit`, means an earlier run made the tag, which says nothing about its uploads, and `build/release` may contain another run's files since. When its message names `build/release/recovery.txt`, finish from that file as above. Otherwise its message lists a `curl -q -sI` line for each object that run would have published: run them, check that the feed lists the build, upload what is missing with the commands in [*Publish a nightly build*](#publish-a-nightly-build)'s steps from a build of that commit, and only then make the release by hand with `gh release create` from `build/release`.

## Change the splash page

The page's copy is `docs/landing.md`, and its look is `site/style.css`. `site/index.html` is made from `docs/landing.md`, and `site/getting-started.html` from `docs/getting-started.md`, so never edit either by hand. *The splash page* in [build-and-delivery.md](build-and-delivery.md#publishing-an-update-experimental) lists the marks `docs/landing.md` uses for the disclosure, the sections' ids, the download button, the facts list and the footer. A release never changes the page, so deploy only when `site/` changes.

1. Edit `docs/landing.md`, `docs/getting-started.md` or `site/style.css`. If you changed either document, render the pages again:

```
tools/site_pages.py
```

2. Run the page's tests. They fail on a `<script>`, an inline style, a request to another site, a download button that is not `Downtimer.pkg`, a line for AI agents that does not link `Downtimer.dmg`, a missing file or low contrast:

```
PYTHONPATH=daemon:tests /usr/local/bin/managed_python3 -m unittest discover -s tests -t tests -p 'test_site.py'
```

3. Before deploying, check that `SECURITY.md` is merged to `main` and public, because the page's footer and `security.txt` link it there:

```
curl -sfS -o /dev/null https://github.com/arubdesu/downtimer/blob/main/SECURITY.md && echo 'SECURITY.md is public' || echo 'SECURITY.md is NOT public'
```

It must print `SECURITY.md is public`. `SECURITY.md is NOT public` means the links would lead to a missing page: merge and push it first.

Then check that private vulnerability reporting is on, because `SECURITY.md` and the deployed `security.txt` send reports there:

```
gh api repos/arubdesu/downtimer/private-vulnerability-reporting --jq .enabled
```

It must print `true`. `false` means a report would have nowhere to go: turn it on under *Settings > Code security > Private vulnerability reporting*, and run the check again, before you deploy.

4. Deploy:

```
"$WRANGLER" pages deploy site --project-name downtimer --branch main
```

5. Open the URL that wrangler prints, which looks like `https://<id>.downtimer.pages.dev`, and look at the page. `https://downtimer.pages.dev` always shows the newest deploy of `main`.
6. Check that the security contact is served as plain text and is not the home page, which Pages serves for a file it does not have:

```
SERVED="$(mktemp)"
```

```
curl -sfS -o "$SERVED" -w '%{content_type}\n' https://downtimer.jp.net/.well-known/security.txt | rg -qi '^text/plain; charset=utf-8$' && cmp -s "$SERVED" site/.well-known/security.txt && echo 'security.txt is served' || echo 'security.txt is NOT served'
```

It fetches the file once, checks its type, and compares it byte for byte with `site/.well-known/security.txt`, whose `Expires` the page's tests in step 2 checked. It must print `security.txt is served`. `security.txt is NOT served` means the deploy left out `.well-known`, served an older copy, or Pages ignored the `Content-Type` in `_headers`, which RFC 9116 requires to name `charset=utf-8`: fix that before announcing anything. `tests/test_site.py` fails once `Expires` has passed, so move it forward, a year at most, and deploy again before then.

7. Commit the change to `site/`.

## Put the page on downtimer.jp.net

Do this once. wrangler has no command for a custom domain on Pages, so it is done in the dashboard.

1. In the Cloudflare dashboard, open Workers & Pages, then the `downtimer` project, then Custom domains.
2. Select Set up a custom domain, and enter `downtimer.jp.net`. The zone is in the same account, so Cloudflare adds the DNS record itself.
3. Wait until the domain shows Active, then confirm that the page and its headers arrive:

```
curl -sI https://downtimer.jp.net/ | rg -i 'HTTP/|cache-control|content-security-policy'
```

`Cache-Control` must read `public, max-age=300, must-revalidate`. If it reads something else, Pages used its own default in place of `site/_headers`.

## Remove old preview deploys

Each deploy keeps its own `https://<id>.downtimer.pages.dev` URL. To list them, and to delete one you no longer want reachable:

```
"$WRANGLER" pages deployment list --project-name downtimer
```

```
"$WRANGLER" pages deployment delete <deployment ID> --project-name downtimer
```

Never delete the newest production deploy, because `downtimer.jp.net` serves it.

## Deploy the latest redirect

`workers/latest-redirect` answers `/releases/latest/Downtimer.pkg`, `/releases/latest/Downtimer.dmg` and `/releases/latest/Downtimer.zip`, and `/Downtimer.pkg` and `/Downtimer.dmg` at the root, with a 302 to the newest release, read from `releases/latest.json`. On 2026-12-28 nothing served it: `https://upd8s.downtimer.jp.net/releases/latest/Downtimer.dmg` answered R2's 404. Its `wrangler.jsonc` has no route and no custom domain yet, because how it is served is your choice between two ways, and nothing links a latest URL until one is checked. *The latest redirect* in [build-and-delivery.md](build-and-delivery.md#publishing-an-update-experimental) has what it answers.

Cloudflare's documentation does not say whether a Worker route on a hostname runs in front of an R2 custom domain on that same hostname. It does say that a Worker's own Custom Domain makes the Worker the origin. So:

- **Option 1, `get.downtimer.jp.net`.** Documented to work. The latest URLs become `https://get.downtimer.jp.net/releases/latest/Downtimer.pkg`, `…/Downtimer.dmg` and `…/Downtimer.zip`, redirecting to the archives on `upd8s.downtimer.jp.net`. The root copies `https://upd8s.downtimer.jp.net/Downtimer.dmg` and `…/Downtimer.pkg`, which posts link, then stay uploaded by every release, since nothing redirects them.
- **Option 2, routes on `upd8s.downtimer.jp.net`.** The URLs are `https://upd8s.downtimer.jp.net/releases/latest/Downtimer.pkg`, `…/Downtimer.dmg` and `…/Downtimer.zip`, if the route takes precedence over the bucket. Step 4 checks that. Two more routes put `/Downtimer.pkg` and `/Downtimer.dmg` behind the same redirect, so the root copies can stop.

1. Confirm the Worker's tests pass:

```
(cd workers/latest-redirect && node --test test/)
```

2. Add one route to `workers/latest-redirect/wrangler.jsonc`, beside `"workers_dev"`. For option 1:

```
"routes": [{ "pattern": "get.downtimer.jp.net", "custom_domain": true }],
```

For option 2:

```
"routes": [{ "pattern": "upd8s.downtimer.jp.net/releases/latest/*", "zone_name": "downtimer.jp.net" }, { "pattern": "upd8s.downtimer.jp.net/Downtimer.pkg", "zone_name": "downtimer.jp.net" }, { "pattern": "upd8s.downtimer.jp.net/Downtimer.dmg", "zone_name": "downtimer.jp.net" }],
```

3. Deploy from the Worker's folder, so wrangler reads its config and no other. The parentheses keep your shell at the checkout's root:

```
(cd workers/latest-redirect && "$WRANGLER" deploy)
```

4. Check that the Worker answers, not R2. Before the first release under `releases/`, there is no pointer, and the Worker says so in its 404's body:

```
curl -si https://upd8s.downtimer.jp.net/releases/latest/Downtimer.dmg
```

Use `get.downtimer.jp.net` in that URL for option 1. The answer must have `cache-control: no-store` and the body `no release has been published`. After a release it must be `HTTP/2 302` with `location:` the versioned disk image. `releases/latest.json` is there since 2026-12-25, so expect the 302 now. For option 2, check `https://upd8s.downtimer.jp.net/Downtimer.dmg` and `…/Downtimer.pkg` the same way: each must be `HTTP/2 302` with `cache-control: no-store`, and `Downtimer.pkg` answers 404 with that header until a release with a package is out. Any other 404, without that header, is R2 answering, so the route does not take precedence: remove the route from `wrangler.jsonc`, deploy again, and use option 1.

5. Check that every other path still reaches the bucket:

```
curl -sI https://upd8s.downtimer.jp.net/index.xml | head -1
```

6. Commit `wrangler.jsonc`. Only then link a latest URL from a page or a document. With option 2's root routes checked, `tools/release.sh` can stop uploading the root `Downtimer.pkg` and `Downtimer.dmg`, and you can delete those two objects, as decision *The root `Downtimer.dmg` stays, uploaded with every disk image*, amended 2026-12-28, says. Delete them only after the 302 is checked, since posts link `Downtimer.dmg`.

## Pull a build from the feed and R2

Roll forward first: a bad nightly is normally fixed by releasing the fix with a new `STAMP`, which every copy, every pointer and every Munki repo that imported the bad build moves to, and nothing ever points back at an older build. Pull a build only when it does harm while it stays downloadable, or to remove an old one. A build is the folder `releases/<version>/<build>/`, which contains its zip, unless `--no-dmg` its disk image, and from 2026-12-28 its installer package. Its item comes out of `index.xml` first, so no copy of the app downloads it, then its objects come off R2, then its GitHub release and tag. `release_feed.py --remove` writes the feed without the item and re-signs nothing: each item's `sparkle:edSignature` covers its own zip alone, so every other item is written back as it was and still verifies.

Never remove:

- a build `index.xml` names. A copy of the app downloads the zip of the item it chose, so removing a named zip breaks that update for every copy that reads the feed. Steps 1 to 5 take the item out first.
- the build `releases/latest.json` names. The latest redirect checks that the archive is there, and answers 404 when it is not. Step 6 points it at another build first.
- `Downtimer.dmg`, `Downtimer.pkg`, `releases/latest.json` or `index.xml` themselves. Each is replaced, never removed.
- the only item in the feed. `release_feed.py` refuses with exit 9, since a feed with no item would leave every copy with nothing to update to. Publish the build that replaces it first.
- a stable release.

1. Fetch the live feed into a new folder. The query skips a cached copy, which can be up to 300 seconds old and lack the newest item, and the upload in step 4 would drop it:

```
PULL="$(mktemp -d /tmp/downtimer-pull.XXXXXX)"
```

```
curl -q -sf "https://upd8s.downtimer.jp.net/index.xml?pull=$(date -u +%Y%m%dT%H%M%SZ)" -o "$PULL/index.xml"
```

2. List the builds the feed names, and the one the pointer names. When the pointer names the build you are pulling, it is the newest, and the newest build left after it needs step 6. See whether that build has a disk image and a package: `HTTP/2 200` means it has, and `HTTP/2 404` means it was a `--no-dmg` build, or, for the package, a build from before 2026-12-28:

```
rg -o 'https://[^"]+\.zip' "$PULL/index.xml"
```

```
curl -q -s "https://upd8s.downtimer.jp.net/releases/latest.json?pull=$(date -u +%s)"
```

```
curl -q -sI https://upd8s.downtimer.jp.net/releases/<version>/<newest build left>/Downtimer-<version>-<newest build left>.dmg | head -1
```

```
curl -q -sI https://upd8s.downtimer.jp.net/releases/<version>/<newest build left>/Downtimer-<version>-<newest build left>.pkg | head -1
```

To see how much the bucket stores, which matters when you pull old builds to save storage, run the command below. wrangler has no command to list objects, so the full list is in the dashboard, under R2, the bucket, then Objects, in the `releases/` folder:

```
"$WRANGLER" r2 bucket info downtimer-uwotm8s
```

3. Take the build's item out of the feed. `<build>` is its `CFBundleVersion`, such as `20261226.0149`. It needs no key. It prints the build it removed and the build that is now newest, and says when the build it removed was the newest. For an older build:

```
/usr/local/bin/managed_python3 tools/release_feed.py --remove <build> --feed "$PULL/index.xml"
```

When the build is the newest, add `--pointer`, which also writes `latest.json` for the newest build left, the same line `tools/release.sh` writes. Add `--pointer-dmg` only when step 2 found that build's disk image, since the tool cannot see R2 and names the disk image beside the zip when it is given. Without it the pointer's `dmg` is `null`, and the latest redirect answers 404 for the disk image, as after a `--no-dmg` release. Add `--pointer-pkg` the same way, only when step 2 found that build's package:

```
/usr/local/bin/managed_python3 tools/release_feed.py --remove <build> --feed "$PULL/index.xml" --pointer "$PULL/latest.json" --pointer-dmg --pointer-pkg
```

It writes nothing and stops with exit 8 when the feed has no item for the build, 9 when that item is the only one, and 10 when `--pointer` is given and the newest build left has no zip under `/releases/`, such as the flat 0.1.0 item. The exit-code map for `tools/release_feed.py` in [exit-codes.md](exit-codes.md) has every code.

4. Upload the feed, with the content type and cache that `tools/release.sh` gives it:

```
"$WRANGLER" r2 object put downtimer-uwotm8s/index.xml --file "$PULL/index.xml" --content-type application/xml --cache-control max-age=300 --remote
```

5. Check that the live feed no longer names the build. The query skips a cached copy. Without it, Cloudflare can serve the old feed for up to 300 seconds:

```
curl -q -s "https://upd8s.downtimer.jp.net/index.xml?check=$(date -u +%s)" | rg -o 'https://[^"]+\.zip'
```

6. Only when the build was the newest: upload the pointer, then point `Downtimer.pkg`, the splash page's button, and `Downtimer.dmg`, its line for automated clients, at the package and the disk image of the newest build left that has each. A `--no-dmg` release leaves `Downtimer.dmg` as it was, so take the newest build with a disk image, which can be older than the newest build left:

```
"$WRANGLER" r2 object put downtimer-uwotm8s/releases/latest.json --file "$PULL/latest.json" --content-type application/json --cache-control max-age=300 --remote
```

```
curl -q -sf https://upd8s.downtimer.jp.net/releases/<version>/<build with a disk image>/Downtimer-<version>-<build with a disk image>.dmg -o "$PULL/Downtimer.dmg"
```

```
"$WRANGLER" r2 object put downtimer-uwotm8s/Downtimer.dmg --file "$PULL/Downtimer.dmg" --content-type application/x-apple-diskimage --cache-control max-age=300 --remote
```

```
curl -q -sf https://upd8s.downtimer.jp.net/releases/<version>/<build with a package>/Downtimer-<version>-<build with a package>.pkg -o "$PULL/Downtimer.pkg"
```

```
"$WRANGLER" r2 object put downtimer-uwotm8s/Downtimer.pkg --file "$PULL/Downtimer.pkg" --content-type application/octet-stream --cache-control max-age=300 --remote
```

Then check them. The pointer must name the newest build left, and `Downtimer.dmg` and `Downtimer.pkg` must have the sizes of the files you downloaded, `stat -f %z "$PULL/Downtimer.dmg" "$PULL/Downtimer.pkg"`:

```
curl -q -s "https://upd8s.downtimer.jp.net/releases/latest.json?check=$(date -u +%s)"
```

```
curl -q -sI "https://upd8s.downtimer.jp.net/Downtimer.dmg?check=$(date -u +%s)" | rg -i 'HTTP/|content-length'
```

```
curl -q -sI "https://upd8s.downtimer.jp.net/Downtimer.pkg?check=$(date -u +%s)" | rg -i 'HTTP/|content-length'
```

7. Check that the build's objects exist, then remove the zip, then the disk image and the package if the build has them:

```
curl -q -sI https://upd8s.downtimer.jp.net/releases/<version>/<build>/Downtimer-<version>-<build>.zip | head -1
```

```
"$WRANGLER" r2 object delete downtimer-uwotm8s/releases/<version>/<build>/Downtimer-<version>-<build>.zip --remote
```

```
"$WRANGLER" r2 object delete downtimer-uwotm8s/releases/<version>/<build>/Downtimer-<version>-<build>.dmg --remote
```

```
"$WRANGLER" r2 object delete downtimer-uwotm8s/releases/<version>/<build>/Downtimer-<version>-<build>.pkg --remote
```

A removed object can still be served from Cloudflare's cache for up to its year of `max-age`. Purge it in the dashboard, under Caching, then Configuration, then Purge Cache, if it must stop at once. A bad build's zip is worth purging, since a copy that read the feed in the 300 seconds before step 4 can still ask for it.

8. Delete the build's GitHub release, then its tag. The 0.1.0 build `20261224.0757` has neither:

```
gh release delete v<version>-<build> --repo github.com/arubdesu/downtimer --yes
```

```
gh api --hostname github.com -X DELETE repos/arubdesu/downtimer/git/refs/tags/v<version>-<build>
```

```
rm -r "$PULL"
```

### What a pulled build leaves on a Mac

The updater reads the feed a minute after the app starts, then once a day, and when *Check for Updates* is clicked. On its next look after step 4:

- **A Mac that downloaded the pulled build and has not installed it** deletes it. A staged build the feed no longer lists has `staged/` and `staged.json` deleted, and is kept in `withdrawn.json`, neither offered nor installed, until the deletion works (`recordListingAndWithdraw` in `app/Sources/Downtimer/UpdateStaging.swift`).
- **A Mac that installed the pulled build** keeps running it. The updater never moves a Mac to an older build: `UpdateFeed.select` in `app/Sources/Downtimer/UpdateFeed.swift` takes only items whose build number is above the running build, and `UpdateOffer.newestBuild` in `app/Sources/Downtimer/UpdateOffer.swift` compares against the newer of the running build and the one installed on disk. Such a Mac moves off the pulled build only to a build with a higher number, or by hand, from an older disk image.
- **Any Mac whose updater verified the pulled build's zip**, staged or installed, refuses the whole feed while its newest build is older than the pulled one. That build is the Mac's floor for this feed in `feed-floor.json`, and `floorRefusal` in `app/Sources/Downtimer/UpdateStaging.swift` refuses a feed that went backwards, logging `refused: the feed's newest build is …, older than build …`. The deletion of a staged copy still happens, since it runs before that check. So after pulling the newest build, publish the fixed build with a new `STAMP`, which is later than the pulled build's, and these Macs update to it.
- **A Mac that is already past the pulled build**, or never saw it, notices nothing.
- **A Munki repo that imported the pulled build** keeps its pkginfo and disk image, and its build number is the highest version, so Macs that installed it keep it and Munki installs it on more. The repo's administrator removes that pkginfo and runs `makecatalogs`; nothing here can reach a Munki repo.

### How much keeping everything costs

| | Size |
| --- | --- |
| a release with a disk image and a package (11.4 MB zip, about 9.0 MB disk image and about 11.4 MB package) | about 32 MB |
| a release with `--no-dmg` (the zip and the package) | about 23 MB |
| R2's free storage | 10 GB-month |
| releases that fit in it, with a disk image | about 310 |
| releases that fit in it, without | about 440 |
| a year of nightly releases with a disk image | about 11.6 GB |

The package's size is that of an unsigned one built on 2026-12-28 from the app of 0.1.0 (20261227.1320), 11,425,465 bytes; the disk image's is that release's ULMO image. Past the free tier, R2 Standard storage is $0.015 per GB-month for a subscription started before 1 January 2027, until 15 March 2027, and $0.0185 per GB-month after that. Each GB-month over is billed as a whole one, and downloads cost nothing, because R2 has no egress charge ([R2 pricing](https://developers.cloudflare.com/r2/pricing/), read 2026-12-25). 1,000 releases with disk images are about 32 GB, which is 22 GB over the free tier, about $0.33 a month at $0.015 or $0.41 at $0.0185. The copies `Downtimer.dmg` and `Downtimer.pkg` are one more disk image and package, about 21 MB together, whatever the number of releases.
