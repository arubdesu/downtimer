# Releasing and the splash page

The steps the operator follows by hand to publish a nightly build and to change the splash page at `https://downtimer.jp.net`. Nothing in this repository runs them. The control flow and exit codes of each script are in the README, under [Publishing an update (experimental)](../README.md#publishing-an-update-experimental), and [auto-update.md](auto-update.md) draws every part as a chart.

Run every command from the root of the downtimer checkout. That folder has no wrangler config in it or above it, so wrangler cannot edit another project's config. The wrangler used is 7bridge's copy, by its full path, so nothing is installed for downtimer:

```
WRANGLER=~/Documents/GitHub/7bridge/web/node_modules/.bin/wrangler
```

## Publish a nightly build

1. Merge everything that goes into the build, and make sure `main` has no uncommitted changes. `tools/release.sh` refuses a dirty tree, because `build.sh` marks such a build `-mod`.
2. Confirm that the notary profile and the Cloudflare login still work:

```
xcrun notarytool history --keychain-profile downtimer | head -5
```

```
$WRANGLER whoami
```

3. Run the release. It builds, notarizes and staples the app, makes the zip and the disk image, notarizes the disk image, and writes `index.xml`. Then it prints each upload and waits for Return before it runs it: the zip, the disk image, the same disk image as `Downtimer.dmg`, then `index.xml`.

```
SIGNING_IDENTITY="Developer ID Application: Allister Banks (4H5SXJ6NRT)" NOTARY_PROFILE=downtimer UPDATE_KEY_FILE=~/Documents/downtimer-release/ed25519-seed tools/release.sh 2>&1 | tee /tmp/downtimer-release.log
```

Add `--no-dmg` to skip the disk image and its second notarization round. The splash page then keeps the previous `Downtimer.dmg`.

4. Check what was published. The feed names the new build first, and Gatekeeper accepts the disk image:

```
curl -s https://upd8s.downtimer.jp.net/index.xml | head -20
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

## Remove an old build from R2

Only remove a zip that `index.xml` no longer names. A copy of the app that reads the feed downloads the zip the feed names, so removing a zip the feed still names breaks that update. Never remove `Downtimer.dmg` or `index.xml`.

```
curl -s https://upd8s.downtimer.jp.net/index.xml | rg -o 'Downtimer-[0-9.]+-[0-9.]+\.zip'
```

```
$WRANGLER r2 object delete downtimer-uwotm8s/Downtimer-<version>-<build>.zip --remote
```

The disk images with a version in their names are for people you sent a link to. Remove one when nobody needs that link.
