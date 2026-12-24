"""tools/memory_growth_check.py: what it reads from footprint and heap, and when it calls growth."""

import contextlib
import io
import os
import subprocess
import sys
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import memory_growth_check  # noqa: E402  pylint: disable=wrong-import-position

# The header and rows `heap` printed for the 4 GB app on 2026-11-24, trimmed.
HEAP_OUTPUT = """\
   COUNT      BYTES       AVG   CLASS_NAME                                        TYPE    BINARY
   =====      =====       ===   ==========                                        ====    ======
  547155   17508960      32.0   __NSObserver                                      ObjC    Foundation
   88033   22536448     256.0   NSTextFieldCell                                   ObjC    AppKit
   88011   78857856     896.0   NSTextField                                       ObjC    AppKit
   85359   54629760     640.0   NSButton                                          ObjC    AppKit
   31084   23872512     768.0   ResolutionWindow.SpanningRowView                  Swift   Downtimer
"""
# Kept as its own line so the noqa does not land inside the fixture text.
HEAP_OUTPUT += "   31084     994688      32.0   ResolutionWindow.SpanningRowView._columnViews (id[])  C       Downtimer\n"  # noqa: E501
FOOTPRINT_LINE = "Downtimer [15224]: 64-bit    Footprint: {} (16384 bytes per page)"


class ParsesWhatTheToolsPrint(unittest.TestCase):
    def test_footprint_in_each_unit(self) -> None:
        line = FOOTPRINT_LINE
        self.assertEqual(memory_growth_check.parse_footprint_mb(line.format("4358 MB")), 4358.0)
        self.assertEqual(memory_growth_check.parse_footprint_mb(line.format("2 GB")), 2048.0)
        self.assertEqual(memory_growth_check.parse_footprint_mb(line.format("512 KB")), 0.5)
        self.assertIsNone(memory_growth_check.parse_footprint_mb("no such process"))

    def test_counts_exact_class_names_only(self) -> None:
        counts = memory_growth_check.parse_class_counts(
            HEAP_OUTPUT, memory_growth_check.WATCHED_CLASSES
        )
        self.assertEqual(
            counts,
            {
                "__NSObserver": 547155,
                "NSTextField": 88011,
                "NSButton": 85359,
                "ResolutionWindow.SpanningRowView": 31084,
            },
        )


class JudgesGrowth(unittest.TestCase):
    def judge(self, first: Any, last: Any) -> str:
        with contextlib.redirect_stdout(io.StringIO()):
            return memory_growth_check.judge([first, last], 50.0, 200)

    def test_steady(self) -> None:
        rows = {"ResolutionWindow.SpanningRowView": 40}
        self.assertEqual(self.judge((0.0, 60.0, rows), (3600.0, 70.0, rows)), "steady")

    def test_footprint_past_the_limit(self) -> None:
        self.assertEqual(self.judge((0.0, 60.0, {}), (3600.0, 111.0, {})), "grew")

    def test_an_unmeasured_footprint_is_incomplete_and_row_views_still_count(self) -> None:
        rows = {"ResolutionWindow.SpanningRowView": 40}
        self.assertEqual(self.judge((0.0, None, rows), (3600.0, 70.0, rows)), "incomplete")
        grown = {"ResolutionWindow.SpanningRowView": 241}
        self.assertEqual(self.judge((0.0, 60.0, rows), (3600.0, None, grown)), "grew")

    def test_row_views_past_the_limit(self) -> None:
        self.assertEqual(
            self.judge(
                (0.0, 60.0, {"ResolutionWindow.SpanningRowView": 40}),
                (3600.0, 61.0, {"ResolutionWindow.SpanningRowView": 241}),
            ),
            "grew",
        )

    def test_unmeasured_counts_are_incomplete_not_zero_and_not_steady(self) -> None:
        # A first sample heap could not measure must not make 241 row views look like growth, and
        # a footprint under its limit says nothing about the row views.
        rows = {"ResolutionWindow.SpanningRowView": 241}
        self.assertEqual(self.judge((0.0, 60.0, None), (3600.0, 61.0, rows)), "incomplete")
        self.assertEqual(self.judge((0.0, 60.0, rows), (3600.0, 61.0, None)), "incomplete")
        self.assertEqual(
            self.judge((0.0, 60.0, None), (3600.0, 200.0, rows)), "grew", "footprint still counts"
        )

    def test_one_sample_is_incomplete(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                memory_growth_check.judge([(0.0, 9999.0, {})], 50.0, 200), "incomplete"
            )
            self.assertEqual(memory_growth_check.judge([], 50.0, 200), "incomplete")


class ExitsByVerdict(unittest.TestCase):
    def run_main(
        self,
        footprint_answers: Sequence[Optional[str]],
        heap_answers: Sequence[Optional[str]],
        alive: bool = True,
    ) -> int:
        """main() over two samples, with footprint and heap answered per call in order.

        A None footprint is a non-zero exit; `alive` is what signal 0 to the pid finds.
        """
        footprints, heaps = list(footprint_answers), list(heap_answers)

        def runner(argv: List[str], **_: Any) -> "subprocess.CompletedProcess[str]":
            if argv[0] == "/usr/bin/footprint":
                answer = footprints.pop(0)
                if answer is None:
                    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="denied")
                return subprocess.CompletedProcess(argv, 0, stdout=answer, stderr="")
            if argv[0] == "/usr/bin/heap":
                answer = heaps.pop(0)
                if answer is None:
                    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="denied")
                return subprocess.CompletedProcess(argv, 0, stdout=answer, stderr="")
            raise AssertionError("unexpected command {}".format(argv))

        def killer(pid: int, signal_number: int) -> None:
            # Signal 0 only: anything else would be the tool acting on the app.
            self.assertEqual((pid, signal_number), (15224, 0))
            if not alive:
                raise ProcessLookupError(pid)

        argv = ["memory_growth_check", "--pid", "15224", "--interval", "0", "--samples", "2"]
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                unittest.mock.patch.object(memory_growth_check.subprocess, "run", runner)
            )
            stack.enter_context(unittest.mock.patch.object(sys, "argv", argv))
            stack.enter_context(unittest.mock.patch.object(memory_growth_check.os, "kill", killer))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            return memory_growth_check.main()

    def test_complete_and_under_both_limits_exits_zero(self) -> None:
        line = FOOTPRINT_LINE
        footprints = [line.format("60 MB"), line.format("61 MB")]
        self.assertEqual(self.run_main(footprints, [HEAP_OUTPUT, HEAP_OUTPUT]), 0)

    def test_unmeasured_row_views_exit_incomplete(self) -> None:
        line = FOOTPRINT_LINE
        footprints = [line.format("60 MB"), line.format("61 MB")]
        self.assertEqual(
            self.run_main(footprints, [HEAP_OUTPUT, None]), memory_growth_check.EXIT_INCOMPLETE
        )

    def test_a_measured_footprint_past_its_limit_still_exits_grew(self) -> None:
        line = FOOTPRINT_LINE
        footprints = [line.format("60 MB"), line.format("200 MB")]
        self.assertEqual(self.run_main(footprints, [None, None]), memory_growth_check.EXIT_GREW)

    def test_an_unreadable_footprint_while_alive_is_unmeasured_not_exited(self) -> None:
        line = FOOTPRINT_LINE
        footprints = [None, line.format("61 MB")]
        self.assertEqual(
            self.run_main(footprints, [HEAP_OUTPUT, HEAP_OUTPUT]),
            memory_growth_check.EXIT_INCOMPLETE,
        )
        unparsable = ["footprint: something new", line.format("61 MB")]
        self.assertEqual(
            self.run_main(unparsable, [HEAP_OUTPUT, HEAP_OUTPUT]),
            memory_growth_check.EXIT_INCOMPLETE,
        )

    def test_a_confirmed_exit_still_exits_app_exited(self) -> None:
        line = FOOTPRINT_LINE
        footprints = [line.format("60 MB"), None]
        self.assertEqual(
            self.run_main(footprints, [HEAP_OUTPUT], alive=False),
            memory_growth_check.EXIT_APP_EXITED,
        )


class FindsTheMenubarCopy(unittest.TestCase):
    def test_a_check_run_of_the_same_name_is_skipped(self) -> None:
        answers: Dict[str, str] = {
            "/usr/bin/pgrep -x Downtimer": "45062\n15224\n",
            "/bin/ps -o args= -p 45062": "Downtimer --run-checks --only apple --splay 600\n",
            "/bin/ps -o args= -p 15224": (
                "/Users/me/Applications/Downtimer.app/Contents/MacOS/Downtimer\n"
            ),
        }
        asked: List[str] = []

        def runner(argv: List[str], **_: Any) -> "subprocess.CompletedProcess[str]":
            key = " ".join(argv)
            asked.append(key)
            # A question this fake was not given fails the test rather than answering blank.
            return subprocess.CompletedProcess(argv, 0, stdout=answers[key], stderr="")

        with unittest.mock.patch.object(memory_growth_check.subprocess, "run", runner):
            self.assertEqual(memory_growth_check.wait_for_menubar_pid(0, settle_seconds=0), 15224)
        self.assertEqual(asked, list(answers))

    def test_the_copy_that_hands_off_and_quits_is_not_the_one_sampled(self) -> None:
        menubar_args = "/Users/me/Applications/Downtimer.app/Contents/MacOS/Downtimer\n"
        # The hand-opened copy 95611 and launchd's 95621 overlap, then 95611 quits.
        listings = ["95611\n", "95611\n95621\n", "95621\n"]
        clock = [0.0]

        def runner(argv: List[str], **_: Any) -> "subprocess.CompletedProcess[str]":
            if argv[0] == "/usr/bin/pgrep":
                stdout = listings.pop(0)
            elif argv[:3] == ["/bin/ps", "-o", "args="]:
                stdout = menubar_args
            else:
                raise AssertionError("unexpected command: {}".format(argv))
            return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

        def advance(seconds: float) -> None:
            clock[0] += seconds

        with (
            unittest.mock.patch.object(memory_growth_check.subprocess, "run", runner),
            unittest.mock.patch.object(memory_growth_check.time, "monotonic", lambda: clock[0]),
            unittest.mock.patch.object(memory_growth_check.time, "sleep", advance),
        ):
            self.assertEqual(memory_growth_check.wait_for_menubar_pid(60, settle_seconds=1), 95621)
        self.assertEqual(listings, [])


if __name__ == "__main__":
    unittest.main()
