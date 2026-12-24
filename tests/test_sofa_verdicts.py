"""Light 1's SOFA verdicts: an unread CVE count is unknown, and a beta build is ordered.

Feeds are fixtures handed straight to the evaluators; nothing here reads this Mac or the network.
"""

import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple

import checks_apple

RELEASE = {"product_version": "26.6.2", "update_name": "macOS 26.6.2", "release_date": "x"}


class UnpatchedCount(unittest.TestCase):
    def evaluate(self, count_text: str) -> Tuple[List[str], List[Any]]:
        sections = {"releases": [dict(RELEASE)], "unpatched": [{"unpatched": count_text}]}
        details, failures, _ = checks_apple.evaluate_sofa("26.6.2", sections)
        return details, failures

    def test_an_unreadable_count_is_unknown_and_blocks_nothing(self) -> None:
        for count_text in ("", "n/a", "-3"):
            with self.subTest(count_text=count_text):
                details, failures = self.evaluate(count_text)
                self.assertEqual([entry["reason"] for entry in failures], [])
                self.assertFalse(any("-1" in line for line in details), details)
                self.assertTrue(any("unknown" in line for line in details), details)

    def test_a_read_count_still_blocks_and_zero_does_not(self) -> None:
        _, failures = self.evaluate("4")
        self.assertEqual(
            [(entry["reason"], entry["count"]) for entry in failures], [("unpatched_cves", 4)]
        )
        self.assertEqual(self.evaluate("0")[1], [])


class BetaBuildOrder(unittest.TestCase):
    def track(self, running: str, feed_builds: List[str]) -> List[str]:
        items = [
            {
                "platform": "macOS",
                "version": "27.0 beta",
                "build": build,
                "released": "2026-10-{:02d}".format(position + 1),
            }
            for position, build in enumerate(feed_builds)
        ]
        feed: Optional[Dict[str, Any]] = {"items": items}
        with unittest.mock.patch.object(
            checks_apple, "fetch_sofa_feed", return_value=(feed, None, "fixture")
        ):
            _, failures = checks_apple.evaluate_beta_track(
                "27.0", running, "https://example.com/beta.json", "/nonexistent", {}
            )
        return [entry["reason"] for entry in failures]

    def test_a_build_newer_than_the_feed_is_not_behind(self) -> None:
        self.assertEqual(self.track("26A999z", ["26A100a"]), [])
        self.assertEqual(self.track("27A5300a", ["27A5280b"]), [])

    def test_an_older_build_is_behind(self) -> None:
        self.assertEqual(self.track("27A5280b", ["27A5300a"]), ["beta_build_behind"])
        self.assertEqual(self.track("27A5300a", ["27A5300b"]), ["beta_build_behind"])
        self.assertEqual(self.track("27A5300", ["27B10"]), ["beta_build_behind"])

    def test_a_seed_orders_below_the_release_candidate_it_precedes(self) -> None:
        # macOS 26: beta 25A5346a and 25A5351b, then RC 25A353; 27.3 beta 2 is 26C5047e in SOFA's
        # beta feed (read 2026-11-24). A seed's leading 5 is not magnitude: 5351 is before 353.
        self.assertEqual(self.track("25A5346a", ["25A353"]), ["beta_build_behind"])
        self.assertEqual(self.track("25A353", ["25A5351b"]), [])
        self.assertEqual(self.track("26C5047e", ["26C5035i"]), [])
        self.assertEqual(self.track("26C5035i", ["26C5047e"]), ["beta_build_behind"])

    def test_a_pair_with_no_known_order_is_not_behind(self) -> None:
        # A four-digit build without the seed 5, as security trains number them (19H2026), has no
        # known order against a seed on the same train and letter: unknown, so nothing fails.
        for running, newest in (("25A5346a", "25A2026"), ("25A2026", "25A5346a")):
            with self.subTest(running=running, newest=newest):
                self.assertEqual(self.track(running, [newest]), [])
        self.assertIsNone(checks_apple.apple_build_order("25A5346a", "25A2026"))
        self.assertEqual(checks_apple.apple_build_order("25A5346a", "25B2026"), -1)

    def test_the_same_build_is_current(self) -> None:
        self.assertEqual(self.track("27A5300a", ["27A5300a"]), [])

    def test_a_build_that_will_not_parse_is_unknown_not_behind(self) -> None:
        self.assertEqual(self.track("garbage", ["27A5300a"]), ["beta_build_uncomparable"])

    def test_the_build_key_orders_apple_build_strings(self) -> None:
        def key(build: str) -> Tuple[int, str, int, str]:
            found = checks_apple.apple_build_key(build)
            assert found is not None, build
            return found

        self.assertLess(key("26A100a"), key("26A999z"))
        self.assertLess(key("26A5421a"), key("26B5"))
        self.assertLess(key("9A1"), key("10A1"))
        self.assertIsNone(checks_apple.apple_build_key("27.0"))
        self.assertIsNone(checks_apple.apple_build_key(""))


if __name__ == "__main__":
    unittest.main()
