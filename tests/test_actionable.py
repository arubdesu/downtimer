"""A finding with nothing to do now is marked so, and a finding that fails a light never is."""

import unittest

import resolution_model


class Actionable(unittest.TestCase):
    def finding(self, **keywords):
        return resolution_model.make_resolution(
            category="mac-app-store", title="t", detail="d", **keywords
        )

    def test_a_finding_is_actionable_unless_its_resolver_says_otherwise(self) -> None:
        self.assertTrue(self.finding(blocks_light=False)["actionable"])
        self.assertFalse(self.finding(blocks_light=False, actionable=False)["actionable"])

    def test_a_finding_that_fails_a_light_is_always_actionable(self) -> None:
        # Rule 1: a light may only fail for something with a known resolution.
        self.assertTrue(self.finding(blocks_light=True, actionable=False)["actionable"])


if __name__ == "__main__":
    unittest.main()
