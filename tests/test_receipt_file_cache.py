"""Per-file receipt answers are cached until a package is installed or the file changes.

`pkgutil --file-info` was asked 86 times a run. The cache must still re-ask exactly when the answer
could have changed, so each test here counts the calls a stub stands in for.
"""

import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import List, Optional, Tuple

import cli_tools


class ReceiptFileCache(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-receipt-cache-")
        self.addCleanup(shutil.rmtree, self.root)
        self.tool = os.path.join(self.root, "tool")
        with open(self.tool, "w") as handle:
            handle.write("binary")
        self.asked: List[str] = []
        self.token = "token-1"
        for target, value in (("receipts_token", lambda: self.token),):
            patcher = unittest.mock.patch.object(cli_tools, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        receipt_patcher = unittest.mock.patch.object(
            cli_tools.binary_version, "receipt_for", self.answer
        )
        receipt_patcher.start()
        self.addCleanup(receipt_patcher.stop)

    def answer(self, path: str, runner=None) -> Tuple[str, str]:
        self.asked.append(path)
        return "1.2.3", "com.example.tool"

    def run_once(self) -> str:
        reader, save, _ = cli_tools.cached_receipt_reader(self.root)
        version = reader(self.tool)
        save()
        return version

    def test_a_second_run_answers_from_the_cache(self) -> None:
        self.assertEqual(self.run_once(), "1.2.3")
        self.assertEqual(self.run_once(), "1.2.3")
        self.assertEqual(len(self.asked), 1)

    def test_a_package_installed_since_asks_again(self) -> None:
        self.run_once()
        self.token = "token-2"
        self.run_once()
        self.assertEqual(len(self.asked), 2)

    def test_a_rewritten_file_asks_again(self) -> None:
        self.run_once()
        stamp = os.stat(self.tool).st_mtime + 10
        os.utime(self.tool, (stamp, stamp))
        self.run_once()
        self.assertEqual(len(self.asked), 2)

    def test_an_empty_answer_is_cached_too(self) -> None:
        def empty_answer(
            path: str, runner: Optional[cli_tools.binary_version.Runner] = None
        ) -> Tuple[str, str]:
            self.asked.append(path)
            return "", ""

        patcher = unittest.mock.patch.object(cli_tools.binary_version, "receipt_for", empty_answer)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(self.run_once(), "")
        self.assertEqual(self.run_once(), "")
        self.assertEqual(len(self.asked), 1)

    def test_no_support_dir_writes_nothing_and_the_next_run_asks_again(self) -> None:
        for _ in range(2):
            reader, save, _ = cli_tools.cached_receipt_reader("")
            reader(self.tool)
            save()
        self.assertEqual(len(self.asked), 2)
        self.assertNotIn(cli_tools.RECEIPT_FILE_CACHE_FILENAME, os.listdir(self.root))

    def test_the_cache_records_the_file_it_answered_for(self) -> None:
        self.run_once()
        with open(os.path.join(self.root, cli_tools.RECEIPT_FILE_CACHE_FILENAME)) as handle:
            stored = json.load(handle)
        entry = stored["files"][self.tool]
        self.assertEqual(entry["version"], "1.2.3")
        self.assertEqual(entry["real"], os.path.realpath(self.tool))


if __name__ == "__main__":
    unittest.main()
