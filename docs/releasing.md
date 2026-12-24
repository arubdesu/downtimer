# Releasing and the splash page

The steps the operator follows by hand to publish a nightly build and to change the splash page at `https://downtimer.jp.net`. Nothing in this repository runs them. The control flow and exit codes of each script are in the README, under [Publishing an update (experimental)](../README.md#publishing-an-update-experimental), and [auto-update.md](auto-update.md) draws every part as a chart.

Run every command from the root of the downtimer checkout. That folder has no wrangler config in it or above it, so wrangler cannot edit another project's config. The wrangler used is 7bridge's copy, by its full path, so nothing is installed for downtimer:

```
WRANGLER=~/Documents/GitHub/7bridge/web/node_modules/.bin/wrangler
```

## Publish a nightly build

1. Merge everything that goes into the build, and make sure `main` has no uncommitted changes. `tools/release.sh` refuses a dirty tree, because `build.sh` marks such a build `-mod`. Release from one checkout on one Mac at a time: the run's lock is per checkout, and two runs at once each upload a feed written from the live one they read, so the later upload drops the earlier build's item.
2. Confirm that the notary profile and the Cloudflare login still work:

```
xcrun notarytool history --keychain-profile downtimer | head -5
```

```
$WRANGLER whoami
```

3. Run the release. It builds, notarizes and staples the app, makes the zip and the disk image, notarizes the disk image, writes `index.xml` and the pointer `latest.json`. Then it prints each upload and waits for Return before it runs it: the zip and the disk image under `releases/<version>/<build>/`, the same disk image as `Downtimer.dmg`, `releases/latest.json`, then `index.xml`.

```
SIGNING_IDENTITY="Developer ID Application: Allister Banks (4H5SXJ6NRT)" NOTARY_PROFILE=downtimer UPDATE_KEY_FILE=~/Documents/downtimer-release/ed25519-seed tools/release.sh 2>&1 | tee /tmp/downtimer-release.log
```

Add `--no-dmg` to skip the disk image and its second notarization round. The splash page then keeps the previous `Downtimer.dmg`, and the pointer names no disk image.

4. Check what was published. The feed names the new build first, at its `releases/` URL, the pointer names the same build, and Gatekeeper accepts the disk image:

```
curl -s https://upd8s.downtimer.jp.net/index.xml | head -20
```

```
curl -s https://upd8s.downtimer.jp.net/releases/latest.json
```

```
spctl --assess --type open --context context:primary-signature -vv build/release/Downtimer-*.dmg
```

The files stay in `build/release/`, named by version and build. A copy of the app that is running finds the new build within 24 hours and offers *Restart to Update*.

## Change the splash page

The page is `site/index.html` and `site/style.css`. `site/getting-started.html` is made from `docs/getting-started.md`, so never edit it by hand. A release never changes the page, so deploy only when `site/` changes.

1. Edit `site/index.html` or `site/style.css`. If you changed `docs/getting-started.md`, render it again:

```
tools/site_pages.py
```

2. Run the page's tests. They fail on a `<script>`, an inline style, a request to another site, a download link that is not `Downtimer.dmg`, a missing file or low contrast:

```
/usr/local/bin/managed_python3 -m unittest discover -s tests -t tests -p 'test_site.py'
```

3. Deploy:

```
$WRANGLER pages deploy site --project-name downtimer --branch main
```

4. Open the URL that wrangler prints, which looks like `https://<id>.downtimer.pages.dev`, and look at the page. `https://downtimer.pages.dev` always shows the newest deploy of `main`.
5. Commit the change to `site/`.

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
$WRANGLER pages deployment list --project-name downtimer
```

```
$WRANGLER pages deployment delete <deployment ID> --project-name downtimer
```

Never delete the newest production deploy, because `downtimer.jp.net` serves it.

## Deploy the latest redirect

`workers/latest-redirect` answers `/releases/latest/Downtimer.dmg` and `/releases/latest/Downtimer.zip` with a 302 to the newest release, read from `releases/latest.json`. Its `wrangler.jsonc` has no route and no custom domain yet, because how it is served is your choice between two ways, and nothing links a latest URL until one is checked. The README's [*The latest redirect*](../README.md#publishing-an-update-experimental) has what it answers.

Cloudflare's documentation does not say whether a Worker route on a hostname runs in front of an R2 custom domain on that same hostname. It does say that a Worker's own Custom Domain makes the Worker the origin. So:

- **Option 1, `get.downtimer.jp.net`.** Documented to work. The latest URLs become `https://get.downtimer.jp.net/releases/latest/Downtimer.dmg` and `…/Downtimer.zip`, redirecting to the archives on `upd8s.downtimer.jp.net`.
- **Option 2, a route on `upd8s.downtimer.jp.net`.** The URLs are `https://upd8s.downtimer.jp.net/releases/latest/Downtimer.dmg` and `…/Downtimer.zip`, if the route takes precedence over the bucket. Step 4 checks that.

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
"routes": [{ "pattern": "upd8s.downtimer.jp.net/releases/latest/*", "zone_name": "downtimer.jp.net" }],
```

3. Deploy from the Worker's folder, so wrangler reads its config and no other. The parentheses keep your shell at the checkout's root:

```
(cd workers/latest-redirect && $WRANGLER deploy)
```

4. Check that the Worker answers, not R2. Before the first release under `releases/`, there is no pointer, and the Worker says so in its 404's body:

```
curl -si https://upd8s.downtimer.jp.net/releases/latest/Downtimer.dmg
```

Use `get.downtimer.jp.net` in that URL for option 1. The answer must carry `cache-control: no-store` and the body `no release has been published`. After a release it must be `HTTP/2 302` with `location:` the versioned disk image. Any other 404, without that header, is R2 answering, so the route does not take precedence: remove the route from `wrangler.jsonc`, deploy again, and use option 1.

5. Check that every other path still reaches the bucket:

```
curl -sI https://upd8s.downtimer.jp.net/index.xml | head -1
```

6. Commit `wrangler.jsonc`. Only then link a latest URL from a page or a document.

## Remove an old build from R2

A build is the folder `releases/<version>/<build>/`, which holds its zip and, unless `--no-dmg`, its disk image. R2 has no folders, so you remove each object.

Never remove:

- a build `index.xml` names. A copy of the app downloads the zip of the item it chose, so removing a named zip breaks that update for every copy that reads the feed.
- the build `releases/latest.json` names. The latest redirect checks that the archive is there, and answers 404 when it is not.
- `Downtimer.dmg`, `releases/latest.json` or `index.xml`.
- the flat 0.1.0 objects at the root, `Downtimer-0.1.0-20261224.0757.zip` and `.dmg`, which the feed names.
- a stable release.

`release_feed.py` keeps every earlier item, so today the feed names every build ever published, and none of them can be removed. Removing one first needs its item taken out of `index.xml`, which no tool does yet (T12).

1. List the builds the feed names, and the one the pointer names:

```
curl -s https://upd8s.downtimer.jp.net/index.xml | rg -o 'https://[^"]+\.zip'
```

```
curl -s https://upd8s.downtimer.jp.net/releases/latest.json
```

2. See how much the bucket holds. wrangler has no command to list objects, so the full list is in the dashboard, under R2, the bucket, then Objects, in the `releases/` folder:

```
$WRANGLER r2 bucket info downtimer-uwotm8s
```

3. Check that both objects of the build you are removing exist, and that neither list above names it:

```
curl -sI https://upd8s.downtimer.jp.net/releases/<version>/<build>/Downtimer-<version>-<build>.zip | head -1
```

4. Remove the zip, then the disk image if the build has one:

```
$WRANGLER r2 object delete downtimer-uwotm8s/releases/<version>/<build>/Downtimer-<version>-<build>.zip --remote
```

```
$WRANGLER r2 object delete downtimer-uwotm8s/releases/<version>/<build>/Downtimer-<version>-<build>.dmg --remote
```

A removed object can still be served from Cloudflare's cache for up to its year of `max-age`. Purge it in the dashboard, under Caching, then Configuration, then Purge Cache, if it must stop at once.

### How much keeping everything costs

| | Size |
| --- | --- |
| a release with a disk image (11.4 MB zip and about 12.3 MB disk image) | about 24 MB |
| a release with `--no-dmg` | 11.4 MB |
| R2's free storage | 10 GB-month |
| releases that fit in it, with a disk image | about 400 |
| releases that fit in it, without | about 870 |
| a year of nightly releases with a disk image | about 8.8 GB |

Past the free tier, R2 Standard storage is $0.015 per GB-month for a subscription started before 1 January 2027, until 15 March 2027, and $0.0185 per GB-month after that. Each GB-month over is billed as a whole one, and downloads cost nothing, because R2 has no egress charge ([R2 pricing](https://developers.cloudflare.com/r2/pricing/), read 2026-12-25). 1,000 releases with disk images are about 24 GB, which is 14 GB over the free tier, about $0.21 a month at $0.015 or $0.26 at $0.0185. The copy `Downtimer.dmg` is one more disk image, about 12 MB, whatever the number of releases.
