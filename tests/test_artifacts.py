"""Writing and reading the daemon's own JSON, which three writers used to do unsafely.

The app watches the support directory and re-reads on every change, so a reader can arrive
between `open` and the last byte. It decodes with `try?`, so a torn read looks exactly like
"the daemon found nothing" — the worst way for this to fail, because it is silent and it is
indistinguishable from good news.
"""

import json
import os
import tempfile
import unittest
import unittest.mock

import artifacts


class WritingIsAtomic(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-artifacts-")
        self.target = os.path.join(self.directory, "thing.json")

    def test_a_reader_never_sees_a_partial_file(self):
        # The proof is indirect but exact: the target only ever appears via `os.replace`, so a
        # reader either finds the old bytes or all of the new ones.
        with unittest.mock.patch.object(artifacts.os, "replace") as replace:
            artifacts.publish(self.target, 1, {"rows": [1, 2, 3]})
        self.assertFalse(os.path.exists(self.target), "nothing lands without the rename")
        self.assertEqual(replace.call_args.args[1], self.target)

    def test_the_temp_file_sits_beside_the_target(self):
        # `os.replace` is only atomic within one filesystem, and /tmp is not guaranteed to be
        # the same one as the support directory.
        with unittest.mock.patch.object(artifacts.os, "replace") as replace:
            artifacts.publish(self.target, 1, {})
        self.assertEqual(os.path.dirname(replace.call_args.args[0]), os.path.dirname(self.target))

    def test_schema_and_timestamp_are_stamped_for_the_caller(self):
        artifacts.publish(self.target, 3, {"rows": []})
        with open(self.target) as handle:
            written = json.load(handle)
        self.assertEqual(written["schema"], 3)
        self.assertTrue(written["generated_utc"].endswith("Z"))

    def test_a_caller_with_its_own_timestamp_keeps_it(self):
        artifacts.publish(self.target, 1, {"generated_utc": "2020-01-01T00:00:00Z"})
        with open(self.target) as handle:
            self.assertEqual(json.load(handle)["generated_utc"], "2020-01-01T00:00:00Z")

    def test_a_missing_directory_is_reported_rather_than_raised(self):
        error = artifacts.publish("/nonexistent/place/thing.json", 1, {})
        self.assertIn("no directory", error)


class ReadingChecksTheShape(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-artifacts-")
        self.target = os.path.join(self.directory, "thing.json")

    def write(self, document: dict) -> str:
        with open(self.target, "w") as handle:
            json.dump(document, handle)
        return self.target

    def test_the_expected_schema_loads(self):
        document, error = artifacts.load(self.write({"schema": 2, "rows": [1]}), 2)
        self.assertEqual((document["rows"], error), ([1], ""))

    def test_an_unexpected_schema_is_refused_rather_than_read(self):
        # A version nobody verifies is decoration. The recipe map moved to schema 2 while every
        # consumer would have accepted a v1 file without comment.
        document, error = artifacts.load(self.write({"schema": 1, "rows": [1]}), 2)
        self.assertEqual(document, {})
        self.assertIn("schema 1, expected 2", error)

    def test_a_missing_schema_is_refused_too(self):
        _, error = artifacts.load(self.write({"rows": []}), 1)
        self.assertIn("expected 1", error)

    def test_a_document_nested_past_the_decoders_depth_is_an_error(self):
        # json raises RecursionError, which is no ValueError: a status.json read before the
        # first status write raised it, and the pass wrote no status at all.
        with open(self.target, "w") as handle:
            handle.write("[" * 200000 + "]" * 200000)
        document, error = artifacts.load(self.target, 1)
        self.assertEqual(document, {})
        self.assertIn("could not read", error)

    def test_a_missing_file_says_so_rather_than_reading_as_empty(self):
        _, error = artifacts.load(os.path.join(self.directory, "absent.json"), 1)
        self.assertIn("no artifact", error)

    def test_rows_swallows_every_failure_and_logs_the_interesting_ones(self):
        with unittest.mock.patch.object(artifacts.dtcommon, "log") as log:
            self.assertEqual(artifacts.rows(self.write({"schema": 9}), 1, "rows"), [])
        self.assertTrue(log.called, "a wrong schema is worth a line")

    def test_rows_stays_quiet_about_a_file_that_was_never_written(self):
        with unittest.mock.patch.object(artifacts.dtcommon, "log") as log:
            artifacts.rows(os.path.join(self.directory, "absent.json"), 1, "rows")
        log.assert_not_called()


class AccountingForEveryValue(unittest.TestCase):
    """The gap that made a blocking light with an empty window."""

    def test_a_value_nothing_handles_is_named(self):
        with unittest.mock.patch.object(artifacts.dtcommon, "log") as log:
            strays = artifacts.unhandled("verdicts", ["current", "quarantined"], ("current",))
        self.assertEqual(strays, ["quarantined"])
        self.assertIn("quarantined", log.call_args.args[0])

    def test_handled_values_are_silent(self):
        with unittest.mock.patch.object(artifacts.dtcommon, "log") as log:
            self.assertEqual(artifacts.unhandled("verdicts", ["current"], ("current",)), [])
        log.assert_not_called()

    def test_the_empty_string_is_not_a_stray(self):
        # "never compared" is a real state for a currency and reporting it would be noise.
        self.assertEqual(artifacts.unhandled("currency", ["", ""], ("behind",)), [])

    def test_each_stray_is_reported_once(self):
        strays = artifacts.unhandled("verdicts", ["x", "x", "y"], ())
        self.assertEqual(strays, ["x", "y"])
