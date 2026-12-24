"""tools/release.sh, the operator's release, and what build.sh seals for it, run offline.

The script is copied into a fixture checkout with a fake build.sh, and every program it reaches
that could touch the network, a keychain or Apple's notary service (git, curl, hdiutil, codesign,
xcrun, spctl and wrangler) is a fake on PATH that records its arguments. ditto and plutil are the
real ones, since they only read and write the fixture. Each fake answers only the question it is
built for and fails on any other, so a changed invocation fails a test instead of passing it.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from typing import Dict, List, Optional, Set, Tuple

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
)
import release_feed  # noqa: E402  pylint: disable=wrong-import-position

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASH = "/bin/bash"
DOMAIN = "release.invalid"
BUCKET = "fixture-bucket"
BUILD = "20261224.0700"
RELEASE_NAME = "Downtimer-0.1.0-" + BUILD
# Where a release's archives go: one folder per version and build, never written twice.
RELEASE_FOLDER = "releases/0.1.0/" + BUILD
ZIP_OBJECT = RELEASE_FOLDER + "/" + RELEASE_NAME + ".zip"
DMG_OBJECT = RELEASE_FOLDER + "/" + RELEASE_NAME + ".dmg"
# The fake build.sh: records what it was given and lays down a bundle sealing it, as build.sh does.
FAKE_BUILD = """#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
printf 'SIGNING_IDENTITY=%s\\nINSTALL_DIR=%s\\nUPDATE_FEED_URL=%s\\n' \\
    "${SIGNING_IDENTITY}" "${INSTALL_DIR-unset}" "${UPDATE_FEED_URL}" >"${root}/build-env.txt"
[ -z "${FAKE_BUILD_EXIT:-}" ] || exit "${FAKE_BUILD_EXIT}"
mkdir -p "${root}/build/Downtimer.app/Contents"
cat >"${root}/build/Downtimer.app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleIdentifier</key><string>com.github.arubdesu.downtimer</string>
	<key>CFBundleShortVersionString</key><string>${FAKE_SHORT_VERSION-0.1.0 (fixture)}</string>
	<key>CFBundleVersion</key><string>@BUILD@</string>
	<key>LSMinimumSystemVersion</key><string>13.0</string>
	<key>DowntimerUpdatePublicEDKey</key><string>${UPDATE_PUBLIC_KEY}</string>
	<key>DowntimerUpdateFeedURL</key><string>${FAKE_SEALED_FEED-${UPDATE_FEED_URL}}</string>
</dict>
</plist>
PLIST
""".replace("@BUILD@", BUILD)
# Each fake appends one line, its name and arguments, to $FAKE_LOG.
FAKE_HEADER = '#!/bin/bash\nprintf "%s" "$(basename "$0")" >>"${FAKE_LOG}"\n'
FAKE_HEADER += 'printf " %s" "$@" >>"${FAKE_LOG}"\necho >>"${FAKE_LOG}"\n'
FAKES: Dict[str, str] = {
    # Answers only the tree-state question release.sh asks.
    "git": """if [ "$1" = -C ] && [ "$3 $4" = "status --porcelain" ]; then
    [ -z "${FAKE_GIT_FAIL:-}" ] || { echo "fatal: not a git repository" >&2; exit 128; }
    printf '%s' "${FAKE_GIT_STATUS:-}"; exit 0
fi
exit 97
""",
    # Writes $FAKE_FEED (when set) to --output and prints $FAKE_HTTP_STATUS as the status code.
    "curl": """output=""
while [ $# -gt 0 ]; do
    case "$1" in --output) output="$2"; shift ;; esac
    shift
done
[ -n "${output}" ] || exit 97
[ -z "${FAKE_FEED:-}" ] || cp "${FAKE_FEED}" "${output}"
[ -z "${FAKE_FEED_AS_FOLDER:-}" ] || mkdir -p "${output}/kept"
printf '%s' "${FAKE_HTTP_STATUS:-404}"
""",
    "hdiutil": """case "$1" in
    create) for last; do :; done; : >"${last}" ;;
    verify) exit "${FAKE_VERIFY_EXIT:-0}" ;;
    *) exit 97 ;;
esac
""",
    "codesign": 'case "$1" in --sign) exit 0 ;; *) exit 97 ;; esac\n',
    "xcrun": """case "$1 $2" in
    "notarytool submit")
        printf '{"id":"fixture-id","status":"%s"}' "${FAKE_NOTARY_STATUS:-Accepted}" ;;
    "notarytool log") echo "fixture log" ;;
    "stapler staple" | "stapler validate") exit 0 ;;
    *) exit 97 ;;
esac
""",
    "spctl": 'case "$1" in --assess) exit 0 ;; *) exit 97 ;; esac\n',
    "wrangler": 'printf "cwd %s\\n" "$(pwd -P)" >>"${FAKE_LOG}"\n',
}
SEED_KEY = "nWGxne/9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A=\n"


def write_executable(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


class ReleaseFixture(unittest.TestCase):
    """A checkout holding the real release.sh and release_feed.py, a fake build.sh and fakes."""

    def setUp(self) -> None:
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="release-script-test."))
        self.addCleanup(shutil.rmtree, self.directory)
        self.root = os.path.join(self.directory, "repo")
        for tool in ("release.sh", "release_feed.py"):
            target = os.path.join(self.root, "tools", tool)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(REPO_ROOT, "tools", tool), target)
        write_executable(os.path.join(self.root, "build.sh"), FAKE_BUILD)
        self.fakes = os.path.join(self.directory, "fakes")
        for name, body in FAKES.items():
            write_executable(os.path.join(self.fakes, name), FAKE_HEADER + body)
        self.log = os.path.join(self.directory, "calls.log")
        self.key = os.path.join(self.directory, "key")
        with open(self.key, "w") as handle:
            handle.write(SEED_KEY)

    def run_release(
        self,
        *arguments: str,
        cwd: Optional[str] = None,
        stdin: str = "",
        **settings: str,
    ) -> Tuple[int, str]:
        environment = {
            "PATH": self.fakes + ":/usr/bin:/bin",
            "HOME": self.directory,
            "FAKE_LOG": self.log,
            "PYTHON": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1",
            "RELEASE_DOMAIN": DOMAIN,
            "RELEASE_BUCKET": BUCKET,
            "WRANGLER": os.path.join(self.fakes, "wrangler"),
        }
        environment.update(settings)
        finished = subprocess.run(
            [BASH, os.path.join(self.root, "tools", "release.sh"), *arguments],
            cwd=cwd or self.root,
            env=environment,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        return finished.returncode, finished.stdout + finished.stderr

    def signed_settings(self) -> Dict[str, str]:
        return {
            "SIGNING_IDENTITY": "Developer ID Application: Fixture (TEAMFIXTURE)",
            "NOTARY_PROFILE": "fixture-profile",
            "UPDATE_KEY_FILE": self.key,
        }

    def calls(self, name: Optional[str] = None) -> List[str]:
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            lines = handle.read().splitlines()
        return [line for line in lines if name is None or line.split(" ", 1)[0] == name]

    def built_with(self) -> Dict[str, str]:
        with open(os.path.join(self.root, "build-env.txt")) as handle:
            # One NAME=value per line, split on the first "=".
            return dict(line.split("=", 1) for line in handle.read().splitlines())

    def release_path(self, name: str) -> str:
        return os.path.join(self.root, "build", "release", name)

    def pointer(self) -> Dict[str, object]:
        with open(self.release_path("latest.json")) as handle:
            loaded = json.load(handle)
        self.assertIsInstance(loaded, dict)
        return dict(loaded)


class Arguments(ReleaseFixture):
    def test_help_prints_the_usage_and_runs_nothing(self) -> None:
        status, output = self.run_release("--help")
        self.assertEqual(status, 0, output)
        self.assertIn("usage: tools/release.sh [--dry-run] [--no-dmg] [--help]", output)
        self.assertEqual(self.calls(), [])

    def test_an_unknown_argument_is_a_usage_error_and_runs_nothing(self) -> None:
        status, output = self.run_release("--dry-rnu")
        self.assertEqual(status, 64, output)
        self.assertIn("usage:", output)
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))


class Refusals(ReleaseFixture):
    def test_outside_the_checkout_it_refuses_before_anything_runs(self) -> None:
        status, output = self.run_release("--dry-run", cwd=self.directory)
        self.assertEqual(status, 1, output)
        self.assertEqual(self.calls(), [])

    def test_a_wrangler_config_in_or_above_the_working_directory_is_refused(self) -> None:
        for name, where in (
            ("wrangler.toml", self.root),
            ("wrangler.json", self.directory),
            ("wrangler.jsonc", os.path.join(self.root, "tools")),
        ):
            with self.subTest(name=name):
                config = os.path.join(where, name)
                with open(config, "w") as handle:
                    handle.write("{}\n")
                status, output = self.run_release("--dry-run", cwd=os.path.join(self.root, "tools"))
                os.remove(config)
                self.assertEqual(status, 2, output)
                self.assertIn(config, output)
                self.assertEqual(self.calls("git"), [])

    def test_a_dirty_tree_is_refused_unless_allowed(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_GIT_STATUS=" M build.sh\n")
        self.assertEqual(status, 3, output)
        self.assertIn("M build.sh", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        status, output = self.run_release(
            "--dry-run", FAKE_GIT_STATUS=" M build.sh\n", ALLOW_DIRTY="1"
        )
        self.assertEqual(status, 0, output)

    def test_a_tree_whose_state_cannot_be_read_is_refused(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_GIT_FAIL="1")
        self.assertEqual(status, 3, output)
        self.assertIn("could not read the tree's state", output)

    def test_a_signed_release_needs_every_setting_and_a_wrangler_before_it_builds(self) -> None:
        for missing in ("SIGNING_IDENTITY", "NOTARY_PROFILE", "UPDATE_KEY_FILE"):
            with self.subTest(missing=missing):
                settings = self.signed_settings()
                del settings[missing]
                status, output = self.run_release(**settings)
                self.assertEqual(status, 4, output)
                self.assertIn(missing, output)
        status, output = self.run_release(
            **self.signed_settings(), WRANGLER=os.path.join(self.directory, "no-wrangler")
        )
        self.assertEqual(status, 5, output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_a_public_key_that_is_not_the_key_files_is_refused(self) -> None:
        status, output = self.run_release(
            "--dry-run", UPDATE_KEY_FILE=self.key, UPDATE_PUBLIC_KEY="bm90IHRoaXMga2V5"
        )
        self.assertEqual(status, 7, output)

    def test_a_failed_build_stops_the_release(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_BUILD_EXIT="12")
        self.assertEqual(status, 8, output)
        self.assertIn("build.sh exited 12", output)

    def test_a_bundle_that_does_not_seal_the_feed_is_refused(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_SEALED_FEED="")
        self.assertEqual(status, 9, output)
        self.assertIn("DowntimerUpdateFeedURL", output)

    def test_a_version_that_would_nest_a_folder_or_break_the_pointer_is_refused(self) -> None:
        # The version is the first word, so a space never reaches the check.
        for version in ("0.1/0", '0.1"0', "0.1\\0"):
            with self.subTest(version=version):
                status, output = self.run_release("--dry-run", FAKE_SHORT_VERSION=version)
                self.assertEqual(status, 9, output)
                self.assertIn("is not letters, digits", output)
                self.assertFalse(os.path.exists(self.release_path("latest.json")))


class DryRun(ReleaseFixture):
    def test_the_dry_run_builds_ad_hoc_writes_the_feed_and_uploads_nothing(self) -> None:
        status, output = self.run_release(
            "--dry-run", SIGNING_IDENTITY="Developer ID Application: should not be used"
        )
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.built_with(),
            {
                "SIGNING_IDENTITY": "",
                "INSTALL_DIR": "",
                "UPDATE_FEED_URL": "https://{}/index.xml".format(DOMAIN),
            },
        )
        self.assertEqual(self.calls("xcrun"), [], "a dry run notarizes nothing")
        self.assertEqual(self.calls("spctl"), [])
        self.assertEqual(self.calls("wrangler"), [], "a dry run uploads nothing")
        self.assertTrue(os.path.isfile(self.release_path(RELEASE_NAME + ".zip")))
        items = release_feed.read_feed_items(self.release_path("index.xml"))
        self.assertEqual(
            [item["url"] for item in items], ["https://{}/{}".format(DOMAIN, ZIP_OBJECT)]
        )
        self.assertEqual(items[0]["version"], BUILD)
        self.assertIn("starting an empty feed", output)
        # The five upload commands, printed in order, each in full.
        printed = re.findall(r"^\S*wrangler r2 object put (\S+) .*$", output, re.M)
        self.assertEqual(
            printed,
            [
                BUCKET + "/" + ZIP_OBJECT,
                BUCKET + "/" + DMG_OBJECT,
                BUCKET + "/Downtimer.dmg",
                BUCKET + "/releases/latest.json",
                BUCKET + "/index.xml",
            ],
        )
        self.assertIn("newest   https://{}/Downtimer.dmg".format(DOMAIN), output)
        self.assertIn("download https://{}/{}".format(DOMAIN, DMG_OBJECT), output)
        for line in re.findall(r"^\S*wrangler r2 object put .*$", output, re.M):
            self.assertTrue(line.rstrip().endswith("--remote"), line)

    def test_the_dry_run_builds_the_dmg_ad_hoc_and_verifies_it(self) -> None:
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        dmg = self.release_path(RELEASE_NAME + ".dmg")
        hdiutil = self.calls("hdiutil")
        self.assertEqual(len(hdiutil), 2, hdiutil)
        self.assertEqual(
            hdiutil[0],
            "hdiutil create -fs APFS -format ULFO -volname Downtimer -srcfolder {} {}".format(
                self.release_path("dmg-root"), dmg
            ),
        )
        self.assertEqual(hdiutil[1], "hdiutil verify " + dmg)
        self.assertEqual(self.calls("codesign"), ["codesign --sign - --timestamp=none " + dmg])
        self.assertFalse(os.path.exists(self.release_path("dmg-root")), "staging is removed")

    def test_a_dmg_that_does_not_verify_stops_the_release(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_VERIFY_EXIT="1")
        self.assertEqual(status, 18, output)
        self.assertEqual(self.calls("codesign"), [])

    def test_no_dmg_skips_every_disk_image_step(self) -> None:
        status, output = self.run_release("--dry-run", "--no-dmg")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.calls("hdiutil"), [])
        self.assertEqual(self.calls("codesign"), [])
        self.assertNotIn(".dmg", output)

    def test_the_pointer_names_this_release_and_its_dmg(self) -> None:
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.pointer(),
            {"version": "0.1.0", "build": BUILD, "zip": "/" + ZIP_OBJECT, "dmg": "/" + DMG_OBJECT},
        )

    def test_no_dmg_writes_a_pointer_with_no_dmg(self) -> None:
        status, output = self.run_release("--dry-run", "--no-dmg")
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.pointer(),
            {"version": "0.1.0", "build": BUILD, "zip": "/" + ZIP_OBJECT, "dmg": None},
        )
        printed = re.findall(r"^\S*wrangler r2 object put (\S+) .*$", output, re.M)
        self.assertEqual(
            printed,
            [BUCKET + "/" + ZIP_OBJECT, BUCKET + "/releases/latest.json", BUCKET + "/index.xml"],
        )

    def test_the_live_feed_is_kept_and_a_failed_fetch_stops_the_release(self) -> None:
        live = os.path.join(self.directory, "live.xml")
        earlier = {
            "title": "Downtimer 0.0.9",
            "pubDate": "Sat, 12 Dec 2026 00:00:00 GMT",
            "version": "20261212.1200",
            "shortVersionString": "0.0.9",
            "minimumSystemVersion": "13.0",
            "url": "https://{}/Downtimer-0.0.9-20261212.1200.zip".format(DOMAIN),
            "length": "1",
            "edSignature": "c2ln",
        }
        with open(live, "w") as handle:
            handle.write(release_feed.render_feed([earlier]))
        status, output = self.run_release("--dry-run", FAKE_FEED=live, FAKE_HTTP_STATUS="200")
        self.assertEqual(status, 0, output)
        items = release_feed.read_feed_items(self.release_path("index.xml"))
        self.assertEqual([item["version"] for item in items], [BUILD, "20261212.1200"])
        # The new build's enclosure is its versioned path; the earlier one keeps its flat URL.
        self.assertEqual(
            [item["url"] for item in items],
            ["https://{}/{}".format(DOMAIN, ZIP_OBJECT), earlier["url"]],
        )
        self.assertEqual(items[1], earlier)
        fetched = self.calls("curl")[0]
        self.assertIn("--proto =https", fetched)
        self.assertIn("https://{}/index.xml?release=".format(DOMAIN), fetched)
        status, output = self.run_release("--dry-run", FAKE_HTTP_STATUS="500")
        self.assertEqual(status, 27, output)

    def test_a_200_that_is_not_an_appcast_stops_before_the_feed_is_written(self) -> None:
        live = os.path.join(self.directory, "live.html")
        with open(live, "w") as handle:
            handle.write("<html><body>Just a moment...</body></html>")
        status, output = self.run_release("--dry-run", FAKE_FEED=live, FAKE_HTTP_STATUS="200")
        self.assertEqual(status, 28, output)
        self.assertIn("not an appcast", output)

    def test_only_a_404_is_an_empty_feed(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_HTTP_STATUS="404")
        self.assertEqual(status, 0, output)
        self.assertEqual(len(release_feed.read_feed_items(self.release_path("index.xml"))), 1)
        # A 403 refuses the request; it does not say the feed is absent, and a feed written
        # from nothing would drop every earlier item.
        status, output = self.run_release("--dry-run", FAKE_HTTP_STATUS="403")
        self.assertEqual(status, 27, output)
        self.assertIn("answered 403; only 404 is an empty feed", output)
        self.assertFalse(os.path.exists(self.release_path("latest.json")))
        self.assertFalse(
            os.path.exists(os.path.join(self.root, "build", "release.lock")),
            "a run that stops removes its lock",
        )

    def test_a_404_body_that_cannot_be_removed_stops_with_its_own_code(self) -> None:
        # A 404's body is not a feed; when it cannot be removed, the run stops rather than
        # building the feed on top of it.
        status, output = self.run_release(
            "--dry-run", FAKE_HTTP_STATUS="404", FAKE_FEED_AS_FOLDER="1"
        )
        self.assertEqual(status, 26, output)
        self.assertIn("could not remove the 404 answer's body", output)
        self.assertFalse(os.path.exists(self.release_path("latest.json")))

    def test_a_second_release_while_one_holds_the_lock_changes_nothing(self) -> None:
        lock = os.path.join(self.root, "build", "release.lock")
        os.makedirs(lock)
        sentinel = self.release_path("index.xml")
        os.makedirs(os.path.dirname(sentinel))
        with open(sentinel, "w") as handle:
            handle.write("the first run's feed")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 6, output)
        self.assertIn("another release holds", output)
        with open(sentinel) as handle:
            self.assertEqual(handle.read(), "the first run's feed")
        self.assertTrue(os.path.isdir(lock), "the holder's lock is not removed by the refused run")
        os.rmdir(lock)
        shutil.rmtree(os.path.join(self.root, "build"))
        with open(os.path.join(self.root, "build"), "w") as handle:
            handle.write("a file where the folder goes")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 6, output)
        self.assertIn("could not create", output)
        self.assertNotIn("another release holds", output)
        os.remove(os.path.join(self.root, "build"))
        # A build/release that cannot be emptied: it holds a read-only folder with a file in it.
        stuck = self.release_path("stuck")
        os.makedirs(stuck)
        with open(os.path.join(stuck, "kept"), "w") as handle:
            handle.write("a file rm cannot remove")
        os.chmod(stuck, 0o555)
        try:
            status, output = self.run_release("--dry-run")
        finally:
            os.chmod(stuck, 0o755)
        self.assertEqual(status, 6, output)
        self.assertIn("could not empty and recreate", output)
        self.assertFalse(os.path.exists(lock), "a run refused at setup removes its lock")
        shutil.rmtree(self.release_path(""))
        os.makedirs(lock)
        os.rmdir(lock)
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertFalse(os.path.exists(lock), "a finished run removes its lock")


class SignedRelease(ReleaseFixture):
    """The signed path with every outward-facing program faked; nothing leaves the fixture."""

    def test_each_upload_waits_for_return_and_the_feed_goes_last(self) -> None:
        status, output = self.run_release(stdin="\n\n\n\n\n", **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.built_with()["SIGNING_IDENTITY"], self.signed_settings()["SIGNING_IDENTITY"]
        )
        uploads = [line for line in self.calls("wrangler")]
        archive = "--cache-control max-age=31536000, immutable --remote"
        self.assertEqual(
            uploads,
            [
                "wrangler r2 object put {}/{} --file {} --content-type application/zip {}".format(
                    BUCKET, ZIP_OBJECT, self.release_path(RELEASE_NAME + ".zip"), archive
                ),
                "wrangler r2 object put {}/{} --file {} --content-type "
                "application/x-apple-diskimage {}".format(
                    BUCKET, DMG_OBJECT, self.release_path(RELEASE_NAME + ".dmg"), archive
                ),
                # The same file again under the splash page's stable name, cached like the feed.
                "wrangler r2 object put {}/Downtimer.dmg --file {} --content-type "
                "application/x-apple-diskimage --cache-control max-age=300 --remote".format(
                    BUCKET, self.release_path(RELEASE_NAME + ".dmg")
                ),
                # The pointer after every archive it names, and before the feed.
                "wrangler r2 object put {}/releases/latest.json --file {} --content-type "
                "application/json --cache-control max-age=300 --remote".format(
                    BUCKET, self.release_path("latest.json")
                ),
                "wrangler r2 object put {}/index.xml --file {} --content-type application/xml "
                "--cache-control max-age=300 --remote".format(
                    BUCKET, self.release_path("index.xml")
                ),
            ],
        )
        with open(self.log) as handle:
            working = re.findall(r"^cwd (.*)$", handle.read(), re.M)
        self.assertEqual(set(working), {self.release_path("").rstrip("/")})

    def test_the_app_and_the_dmg_are_each_notarized_stapled_and_assessed(self) -> None:
        status, output = self.run_release(stdin="\n\n\n\n\n", **self.signed_settings())
        self.assertEqual(status, 0, output)
        app = os.path.join(self.root, "build", "Downtimer.app")
        dmg = self.release_path(RELEASE_NAME + ".dmg")
        xcrun = self.calls("xcrun")
        self.assertEqual(
            [line.split(" ")[1:4] for line in xcrun],
            [
                ["notarytool", "submit", self.release_path("notarize-" + RELEASE_NAME + ".zip")],
                ["stapler", "staple", app],
                ["stapler", "validate", app],
                ["notarytool", "submit", dmg],
                ["stapler", "staple", dmg],
                ["stapler", "validate", dmg],
            ],
        )
        for submit in (line for line in xcrun if " submit " in line):
            self.assertIn("--keychain-profile fixture-profile --wait --output-format json", submit)
        self.assertEqual(
            self.calls("spctl"),
            [
                "spctl --assess --type execute --verbose=2 " + app,
                "spctl --assess --type open --context context:primary-signature -vv " + dmg,
            ],
        )
        self.assertEqual(
            self.calls("codesign"),
            [
                "codesign --sign {} --timestamp {}".format(
                    self.signed_settings()["SIGNING_IDENTITY"], dmg
                )
            ],
        )

    def test_no_dmg_notarizes_once_and_uploads_three_files(self) -> None:
        status, output = self.run_release("--no-dmg", stdin="\n\n\n", **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(len([line for line in self.calls("xcrun") if " submit " in line]), 1)
        self.assertEqual(
            [line.split(" ")[4] for line in self.calls("wrangler")],
            [BUCKET + "/" + ZIP_OBJECT, BUCKET + "/releases/latest.json", BUCKET + "/index.xml"],
        )

    def test_a_rejected_submission_prints_its_log_and_uploads_nothing(self) -> None:
        status, output = self.run_release(
            stdin="\n\n\n\n\n", FAKE_NOTARY_STATUS="Invalid", **self.signed_settings()
        )
        self.assertEqual(status, 12, output)
        self.assertIn("fixture log", output)
        self.assertEqual(self.calls("wrangler"), [])

    def test_no_return_means_no_upload(self) -> None:
        status, output = self.run_release(stdin="", **self.signed_settings())
        self.assertEqual(status, 30, output)
        self.assertEqual(self.calls("wrangler"), [])

    def test_the_stable_dmg_waits_for_its_own_return_and_the_feed_waits_behind_it(self) -> None:
        status, output = self.run_release(stdin="\n\n", **self.signed_settings())
        self.assertEqual(status, 32, output)
        self.assertIn("no confirmation for Downtimer.dmg", output)
        uploaded = [line.split(" ")[4] for line in self.calls("wrangler")]
        self.assertEqual(uploaded, [BUCKET + "/" + ZIP_OBJECT, BUCKET + "/" + DMG_OBJECT])

    def test_the_feed_waits_behind_the_pointer(self) -> None:
        status, output = self.run_release(stdin="\n\n\n", **self.signed_settings())
        self.assertEqual(status, 33, output)
        self.assertIn("no confirmation for releases/latest.json", output)
        uploaded = [line.split(" ")[4] for line in self.calls("wrangler")]
        self.assertNotIn(BUCKET + "/index.xml", uploaded)


class TheExitCodesClimb(unittest.TestCase):
    def test_release_sh_exits_ascend_and_match_the_readme(self) -> None:
        with open(os.path.join(REPO_ROOT, "tools", "release.sh")) as handle:
            script = handle.read()
        ladder = [
            (name, int(code)) for name, code in re.findall(r"^(EXIT_[A-Z_]+)=(\d+)$", script, re.M)
        ]
        codes = [code for name, code in ladder if name != "EXIT_USAGE"]
        self.assertEqual(codes, list(range(1, len(codes) + 1)), "release.sh's ladder has a gap")
        # Every exit goes through a named code, so the ladder above is every exit there is.
        self.assertEqual(re.findall(r"^[^#\n]*\bexit [1-9]\d*\b", script, re.M), [])
        # Each code's first use, in file order, is the order the codes are declared in.
        references = re.findall(r'"\$\{(EXIT_[A-Z_]+)\}"', script)
        # The first appearance of each name, in file order.
        first_used = [
            name for index, name in enumerate(references) if name not in references[:index]
        ]
        declared = [name for name, code in ladder if name != "EXIT_USAGE"]
        self.assertEqual([name for name in first_used if name != "EXIT_USAGE"], declared)
        with open(os.path.join(REPO_ROOT, "README.md")) as handle:
            readme = handle.read()
        table = re.search(
            r"`tools/release\.sh` exits:\n\n\| Code \| Meaning \|\n\| --- \| --- \|\n((?:\|.*\n)+)",
            readme,
        )
        self.assertIsNotNone(table, "the README's release.sh exit table moved")
        assert table is not None
        documented = [int(row) for row in re.findall(r"^\| (\d+) \|", table.group(1), re.M)]
        self.assertEqual(documented, codes)
        # The release steps cite no code by number: the table above is the one place they are,
        # so a renumbering cannot leave a step naming the old code.
        steps = readme[readme.index("1. **Arguments.**") : table.start()]
        self.assertEqual(re.findall(r"stops? (?:the run|it) at \d+", steps), [])
        # The pipeline chart's numbers are the ladder: each code once, and every code there is.
        with open(os.path.join(REPO_ROOT, "docs", "auto-update.md")) as handle:
            guide = handle.read()
        chart = guide[guide.index("## The release pipeline") :]
        chart = chart[: chart.index("```", chart.index("```mermaid") + 3)]
        cited: Set[int] = set()
        for group in re.findall(r"\(([^()]*)\)", chart):
            cited.update(int(number) for number in re.findall(r"\b(\d+)\b", group))
        refusals = re.search(r"refusals before anything is built:(.*)", chart)
        assert refusals is not None
        cited.update(int(number) for number in re.findall(r"\b(\d+)\b", refusals.group(1)))
        self.assertEqual(sorted(cited), codes)


class TheThriftNoticesShip(unittest.TestCase):
    """Apache-2.0 asks for its license and NOTICE in any copy, and the wheel carries neither."""

    def test_the_license_and_notice_are_in_the_tree_and_copied_into_the_bundle(self) -> None:
        folder = os.path.join(REPO_ROOT, "third-party", "thrift")
        with open(os.path.join(folder, "LICENSE")) as handle:
            self.assertIn("Apache License\n                           Version 2.0", handle.read())
        with open(os.path.join(folder, "NOTICE")) as handle:
            self.assertTrue(handle.read().startswith("Apache Thrift\n"))
        with open(os.path.join(REPO_ROOT, "build.sh")) as handle:
            build = handle.read()
        self.assertIn(
            'THIRD_PARTY_THRIFT="${APP_BUNDLE}/Contents/Resources/third-party/thrift"', build
        )
        self.assertIn(
            'cp "${REPO_ROOT}/third-party/thrift/LICENSE" "${REPO_ROOT}/third-party/thrift/NOTICE" '
            '"${THIRD_PARTY_THRIFT}/"',
            build,
        )

    def test_the_pinned_thrift_is_the_version_the_notices_came_from(self) -> None:
        with open(os.path.join(REPO_ROOT, "vendor-requirements.txt")) as handle:
            self.assertRegex(handle.read(), r"(?m)^thrift==0\.24\.0\b")


class TheBuildSealsTheFeed(unittest.TestCase):
    """build.sh's UPDATE_FEED_URL: refused unless https, before anything is built."""

    def setUp(self) -> None:
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="build-feed-test."))
        self.addCleanup(shutil.rmtree, self.directory)
        # build.sh alone: past the feed check it finds no tools/source_fingerprint.py and stops at
        # the fingerprint's own exit, so a broken check cannot start a real build.
        shutil.copy2(os.path.join(REPO_ROOT, "build.sh"), self.directory)
        self.fakes = os.path.join(self.directory, "fakes")
        write_executable(os.path.join(self.fakes, "git"), "#!/bin/bash\nexit 97\n")

    def build(self, feed: str) -> Tuple[int, str]:
        finished = subprocess.run(
            [BASH, os.path.join(self.directory, "build.sh"), "--no-relaunch"],
            cwd=self.directory,
            env={
                "PATH": self.fakes + ":/usr/bin:/bin",
                "HOME": self.directory,
                "INSTALL_DIR": "",
                "UPDATE_FEED_URL": feed,
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return finished.returncode, finished.stdout + finished.stderr

    def test_anything_but_an_https_url_is_refused_before_the_build(self) -> None:
        for feed in (
            "http://upd8s.example.com/index.xml",
            "upd8s.example.com/index.xml",
            "https:///index.xml",
            "https://upd8s.example.com/a b.xml",
            "https://upd8s.example.com/index.xml?a=1&b=2",
            "https://upd8s.example.com/<index>.xml",
        ):
            with self.subTest(feed=feed):
                status, output = self.build(feed)
                self.assertEqual(status, 3, output)
                self.assertIn("UPDATE_FEED_URL must be an https URL", output)
                self.assertFalse(os.path.exists(os.path.join(self.directory, "build")))

    def test_an_https_url_or_none_passes_the_check(self) -> None:
        for feed in ("", "https://upd8s.example.com/index.xml", "https://example.com:8443/f/i.xml"):
            with self.subTest(feed=feed):
                status, output = self.build(feed)
                self.assertEqual(status, 4, output)
                self.assertIn("could not fingerprint the sources", output)

    def test_the_main_info_plist_seals_it_beside_the_public_key(self) -> None:
        with open(os.path.join(REPO_ROOT, "build.sh")) as handle:
            build = handle.read()
        main_plist = re.findall(r"<<PLIST\n(.*?)\nPLIST\n", build, re.S)[0]
        self.assertRegex(
            main_plist,
            r"<key>DowntimerUpdatePublicEDKey</key>\s*<string>\$\{UPDATE_PUBLIC_KEY\}</string>\s*"
            r"<key>DowntimerUpdateFeedURL</key>\s*<string>\$\{UPDATE_FEED_URL\}</string>",
        )
        self.assertIn('UPDATE_FEED_URL="${UPDATE_FEED_URL:-}"', build)


class TheFeedFile(unittest.TestCase):
    def test_the_feed_is_index_xml_and_written_under_build_by_default(self) -> None:
        self.assertEqual(release_feed.FEED_FILE_NAME, "index.xml")
        self.assertEqual(release_feed.DEFAULT_FEED, os.path.join(REPO_ROOT, "build", "index.xml"))


if __name__ == "__main__":
    unittest.main()
