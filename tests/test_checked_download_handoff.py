"""An app behind its recipe is installed from the download the check already made.

The check downloads the release into downtimer's private cache; a plain `autopkg run` would
download it again. While that file is still the one the check identified - its size and the ETag
autopkg wrote beside it - the row hands it to the run with `--pkg`. Every file is a fixture.
"""

import json
import os
import shutil
import tempfile
import unittest
from typing import Any, Dict, List

import resolutions

TARGET = "local.install.ChatGPT"
ETAG = '"0x8DF5736068A6D0D"'


class CheckedDownload(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-handoff-")
        self.addCleanup(shutil.rmtree, self.root)
        # A space in the path, as in ~/Library/Application Support, so quoting is exercised.
        downloads = os.path.join(self.root, "Application Support", TARGET, "downloads")
        os.makedirs(downloads)
        self.dmg = os.path.join(downloads, "OpenAI-ChatGPT.dmg")
        with open(self.dmg, "wb") as handle:
            handle.write(b"x" * 64)
        self.write_info(ETAG)
        self.status_path = os.path.join(self.root, "status.json")
        self.empty_cache = os.path.join(self.root, "operator-cache")

    def write_info(self, etag: str) -> None:
        with open(self.dmg + ".info.json", "w") as handle:
            json.dump({"http_headers": {"ETag": etag, "Content-Length": 64}}, handle)

    def check(self, **overrides: Any) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "app": "ChatGPT",
            "target": TARGET,
            "path": "/Applications/ChatGPT.app",
            "verdict": "update-available",
            "note": "installed 26.1209.21055; the recipe offers 26.1209.21633 (mounted-dmg)",
            "installed_version": "26.1209.21055",
            "offered_version": "26.1209.21633",
            "offered_source": "mounted-dmg",
            "offered_path": self.dmg,
            "offered_etag": ETAG,
            "offered_size": "64",
            "carried_from_utc": "",
        }
        entry.update(overrides)
        return entry

    def commands(self, check: Dict[str, Any]) -> List[str]:
        rows = resolutions.resolve_autopkg_updates(
            self.status_path, checks=[check], operator_cache=self.empty_cache
        )
        return [entry["command"] for row in rows for entry in row["items"] if entry["command"]]

    def test_the_checked_download_is_handed_to_the_run(self) -> None:
        self.assertEqual(
            self.commands(self.check()),
            ["autopkg run --pkg {} {}".format(resolutions.shell_argument(self.dmg), TARGET)],
        )

    def test_a_replaced_download_falls_back_to_a_plain_run(self) -> None:
        self.write_info('"0xNEWER"')
        self.assertEqual(self.commands(self.check()), ["autopkg run " + TARGET])

    def test_a_download_of_another_size_falls_back(self) -> None:
        self.assertEqual(self.commands(self.check(offered_size="65")), ["autopkg run " + TARGET])

    def test_a_purged_download_falls_back(self) -> None:
        os.unlink(self.dmg)
        self.assertEqual(self.commands(self.check()), ["autopkg run " + TARGET])

    def test_a_stand_in_the_prune_left_falls_back(self) -> None:
        # The prune's stand-in: the same size, no data, the sidecar untouched. Handed over,
        # autopkg copied the zeros into its own cache and failed to mount them.
        stand_in = self.dmg + ".tmp"
        with open(stand_in, "wb") as handle:
            handle.truncate(64)
        os.replace(stand_in, self.dmg)
        self.assertEqual(self.commands(self.check()), ["autopkg run " + TARGET])

    def test_a_check_with_no_recorded_identity_falls_back(self) -> None:
        self.assertEqual(self.commands(self.check(offered_etag="")), ["autopkg run " + TARGET])
