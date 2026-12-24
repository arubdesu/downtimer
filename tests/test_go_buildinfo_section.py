"""Go build info is read from its Mach-O section, never by reading the whole binary.

Every binary here is synthesized: a 64-bit Mach-O header, one LC_SEGMENT_64 and its sections, and
a universal wrapper around that. Nothing on the host is read. Reading whole files cost 735 MB and a
336 MB peak per light 3 run, almost all of it binaries that are not Go.
"""

import os
import shutil
import struct
import tempfile
import unittest
import unittest.mock

import binary_version

MODINFO = b"path\texample.com/tool\nmod\texample.com/tool\tv1.4.2\th1:x=\n"
# A Go 1.18+ blob: 14-byte magic, pointer size, flags with the inline bit, padding to 32 bytes,
# then the version and module strings as varint-length-prefixed bytes.
INLINE_BLOB = (
    binary_version.GO_BUILDINFO_MAGIC
    + b"\x08\x02"
    + b"\x00" * 16
    + bytes([len(b"go1.27.0")])
    + b"go1.27.0"
    + bytes([len(MODINFO)])
    + MODINFO
)


def section_record(name: bytes, size: int, offset: int) -> bytes:
    return struct.pack("<16s16sQQIIIIIIII", name, b"__DATA", 0, size, offset, 0, 0, 0, 0, 0, 0, 0)


def thin_macho(sections: list, cputype: int = binary_version.CPU_TYPE_ARM64) -> bytes:
    """A 64-bit Mach-O with one segment containing `sections`, a list of (name, payload)."""
    header_size = 32
    command_size = 72 + 80 * len(sections)
    data_start = header_size + command_size
    records, payloads, offset = b"", b"", data_start
    for name, payload in sections:
        records += section_record(name, len(payload), offset)
        payloads += payload
        offset += len(payload)
    segment = struct.pack(
        "<II16sQQQQiiII",
        binary_version.LC_SEGMENT_64,
        command_size,
        b"__DATA",
        0,
        0,
        data_start,
        len(payloads),
        3,
        3,
        len(sections),
        0,
    )
    header = struct.pack(
        "<IiiIIIII", binary_version.MACHO_MAGIC_64, cputype, 0, 2, 1, command_size, 0, 0
    )
    return header + segment + records + payloads


def universal(slices: list) -> bytes:
    """A universal binary around thin Mach-Os, each slice 4096-aligned, as lipo lays them out."""
    table = struct.pack(">II", binary_version.FAT_MAGIC, len(slices))
    offset = 4096
    body = b""
    entries = b""
    for cputype, data in slices:
        entries += struct.pack(">iiIII", cputype, 0, offset, len(data), 12)
        padded = data + b"\x00" * (-len(data) % 4096)
        body += padded
        offset += len(padded)
    head = table + entries
    return head + b"\x00" * (4096 - len(head)) + body


class SectionRead(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-gobuildinfo-")
        self.addCleanup(shutil.rmtree, self.root)

    def write(self, name: str, data: bytes) -> str:
        path = os.path.join(self.root, name)
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def test_a_go_macho_answers_from_its_section(self) -> None:
        path = self.write("tool", thin_macho([(b"__go_buildinfo", INLINE_BLOB)]))
        self.assertEqual(binary_version.version_from_buildinfo(path), ("1.4.2", "example.com/tool"))

    def test_a_universal_binary_answers_from_its_arm64_slice(self) -> None:
        other = thin_macho(
            [(b"__go_buildinfo", INLINE_BLOB.replace(b"v1.4.2", b"v9.9.9"))], cputype=0x01000007
        )
        arm = thin_macho([(b"__go_buildinfo", INLINE_BLOB)])
        slices = [(0x01000007, other), (binary_version.CPU_TYPE_ARM64, arm)]
        path = self.write("tool", universal(slices))
        self.assertEqual(binary_version.version_from_buildinfo(path)[0], "1.4.2")

    def test_a_macho_without_the_section_is_not_go_and_is_not_read_whole(self) -> None:
        # The blob is present in the file, but outside any section: a whole-file scan would find
        # it, and the section reader must not, because only the headers are read.
        data = thin_macho([(b"__text", b"\x00" * 64)]) + INLINE_BLOB
        path = self.write("tool", data)
        self.assertEqual(binary_version.version_from_buildinfo(path), ("", ""))

    def test_an_old_go_section_falls_back_to_the_whole_file(self) -> None:
        # Before Go 1.18 the section contains pointers, so the module line is elsewhere in the file.
        pointer_blob = binary_version.GO_BUILDINFO_MAGIC + b"\x08\x00" + b"\x00" * 16
        data = thin_macho([(b"__go_buildinfo", pointer_blob)]) + b"\n" + MODINFO
        path = self.write("tool", data)
        self.assertEqual(binary_version.version_from_buildinfo(path)[0], "1.4.2")

    def test_a_large_non_macho_file_is_not_scanned(self) -> None:
        path = self.write("blob", INLINE_BLOB)
        with unittest.mock.patch.object(binary_version, "MAX_UNSTRUCTURED_SCAN_BYTES", 8):
            self.assertEqual(binary_version.version_from_buildinfo(path), ("", ""))

    def test_a_section_larger_than_the_cap_is_refused(self) -> None:
        path = self.write("tool", thin_macho([(b"__go_buildinfo", INLINE_BLOB)]))
        with unittest.mock.patch.object(binary_version, "MAX_SECTION_BYTES", 8):
            self.assertEqual(binary_version.version_from_buildinfo(path), ("", ""))

    def test_a_truncated_header_is_not_fatal(self) -> None:
        path = self.write("tool", struct.pack("<I", binary_version.MACHO_MAGIC_64) + b"\x00" * 6)
        self.assertEqual(binary_version.version_from_buildinfo(path), ("", ""))


if __name__ == "__main__":
    unittest.main()
