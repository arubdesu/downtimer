"""Every curl the daemon starts passes `-q` first, so `~/.curlrc` cannot change the request.

A `.curlrc` can add a header, a proxy or `--netrc` to every curl a user runs; the request a light
makes is the one the code describes, as nvm's own `curl -q` is. curl reads `-q` only as the first
argument. Each fetch here is handed a runner that records its argv and answers nothing.
"""

import unittest
import unittest.mock
from typing import Any, List

import checks_apple
import jetbrains_toolbox
import nvm_mirror
import recipe_index


class EveryCurlSkipsTheUsersCurlrc(unittest.TestCase):
    def setUp(self) -> None:
        self.argvs: List[List[str]] = []

    def run_fake(self, argv: List[str], *arguments: Any, **keywords: Any) -> Any:
        self.argvs.append(list(argv))
        return 22, "", "fixture"

    def assert_quiet_first(self) -> None:
        self.assertTrue(self.argvs, "the fetch ran no curl")
        for argv in self.argvs:
            self.assertEqual(argv[:2], [checks_apple.CURL, "-q"], argv)

    def test_the_sofa_feed(self) -> None:
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", self.run_fake):
            checks_apple.conditional_fetch("https://example.com/feed.json", "")
        self.assert_quiet_first()

    def test_the_store_lookup(self) -> None:
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", self.run_fake):
            checks_apple.fetch_json("https://example.com/lookup")
        self.assert_quiet_first()

    def test_the_recipe_index(self) -> None:
        with unittest.mock.patch.object(recipe_index.dtcommon, "run", self.run_fake):
            recipe_index.fetch_index({"attempts": 1, "sets": 1})
        self.assert_quiet_first()

    def test_the_toolbox_feed(self) -> None:
        self.argvs.append(jetbrains_toolbox.release_feed_argv(["IIU"], "release"))
        self.assert_quiet_first()

    def test_the_nvm_mirror_with_its_url_on_standard_input(self) -> None:
        nvm_mirror.fetch_index("https://user:token@mirror.example.com/node", self.run_fake)
        self.assert_quiet_first()
        self.assertNotIn("token", " ".join(self.argvs[0]))
        self.assertEqual(self.argvs[0][-2:], ["-K", "-"])


if __name__ == "__main__":
    unittest.main()
