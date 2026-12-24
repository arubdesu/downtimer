"""A dmg recipe's failure keeps hdiutil's reason, not hdiutil's deprecation warning.

The message is AutoPkg 3.0.0's own shape: `AutoPackager` prefixes the processor, `DmgMounter`
appends hdiutil's whole stderr, and the stderr is what hdiutil 27.3 (26C60) printed for
`hdiutil attach -plist -mountrandom /tmp -nobrowse` on a file that is not a disk image, exit 1.
"""

import unittest

import checks_autopkg

MEASURED_ATTACH_STDERR = (
    "hdiutil: WARNING: 'hdiutil attach -nobrowse ...' is deprecated. Please use "
    "'diskutil image attach --mountOptions nobrowse ...' instead.\n"
    "hdiutil: attach failed - image not recognized"
)
MOUNT_ERROR = (
    "Error in com.github.smithjw.download.Zed: Processor: CodeSignatureVerifier: Error: mounting "
    "/Users/operator/Library/AutoPkg/Cache/com.github.smithjw.download.Zed/downloads/"
    "Zed-aarch64.dmg failed: " + MEASURED_ATTACH_STDERR
)


class ADmgFailureKeepsItsReason(unittest.TestCase):
    def test_the_reason_survives_the_clip(self) -> None:
        self.assertGreater(
            MOUNT_ERROR.index("attach failed"), checks_autopkg.FAILURE_CLIP, "the trap"
        )
        self.assertEqual(
            checks_autopkg.clip_failure(MOUNT_ERROR),
            "hdiutil: attach failed - image not recognized",
        )

    def test_the_warning_alone_is_not_a_reason(self) -> None:
        # dmg_has_sla's `if stderr:` logs the warning on success; if it ever reaches a failure
        # note with no hdiutil failure beside it, the note keeps the processor's own error.
        message = (
            "Error in local.download.Example: Processor: URLTextSearcher: Error: No match "
            "hdiutil: WARNING: 'hdiutil imageinfo ...' is deprecated. Please use "
            "'diskutil image info ...' instead."
        )
        self.assertEqual(
            checks_autopkg.clip_failure(message),
            "Error in local.download.Example: Processor: URLTextSearcher: Error: No match ",
        )

    def test_an_ordinary_failure_is_clipped_as_before(self) -> None:
        message = "Error in local.install.Example: Processor: URLTextSearcher: " + "x" * 200
        self.assertEqual(
            checks_autopkg.clip_failure(message), message[: checks_autopkg.FAILURE_CLIP]
        )


if __name__ == "__main__":
    unittest.main()
