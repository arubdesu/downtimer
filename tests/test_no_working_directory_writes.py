"""A light given no support directory writes nothing, least of all into the working directory.

`run_checks` and `survey_cli_tools` once fell back to "." for a config without `status_path`, so
every test calling them left `progress-thirdparty.json` in whatever directory the suite ran from.
An empty support directory is how the writers already spell "no cache, no progress".
"""

import contextlib
import io
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Tuple

import checks_autopkg
import dependencies
import resolutions
import test_offered_version
import test_rate_limit


class NoSupportDirectory(unittest.TestCase):
    def test_the_recipe_stage_publishes_no_progress_into_the_working_directory(self) -> None:
        root = tempfile.mkdtemp(prefix="downtimer-no-cwd-")
        self.addCleanup(shutil.rmtree, root)
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(root)

        def one_recipe(*arguments: Any) -> Tuple[str, str, checks_autopkg.CheckFigures]:
            return "current", "fixture", checks_autopkg.no_figures("")

        entry = test_rate_limit.ready_entry("Apparency", "local.install.Apparency", "3.3")
        cache = tempfile.mkdtemp(prefix="downtimer-no-cwd-cache-")
        self.addCleanup(shutil.rmtree, cache)
        config = {"autopkg": {"cache_dir": cache}}
        with (
            unittest.mock.patch.object(checks_autopkg, "check_one_recipe", one_recipe),
            unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: ""),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/fixture"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            checks_autopkg.run_checks([entry], config, test_offered_version.SINGLE_ATTEMPT)
        self.assertEqual(os.listdir(root), [])
