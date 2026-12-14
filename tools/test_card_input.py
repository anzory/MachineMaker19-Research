"""Synthetic input cases for the research card prototype. No installed CAD needed."""
from hashlib import sha256
import json
from pathlib import Path
import stat
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from verify_card_input import FORMAT, INVALID, LARGE, LIMIT, PATH, dimensions, parse_card, read_card, verify, write_copy


def bitmap(w, h):
    # Build rows independently of the size calculation in dimensions().
    row = bytes([1, 2, 3]) * w
    pixels = (row + b"\0" * (-len(row) % 4)) * h
    return (struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54)
            + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(pixels), 0, 0, 0, 0) + pixels)


def plan(name, data=b""):
    return json.dumps(dict(image=name, sha256=sha256(data).hexdigest()))


class CardTests(unittest.TestCase):
    def test_examples(self):
        verify()

    def test_format(self):
        raw = plan("a.bmp")
        digest = sha256(b"").hexdigest()
        for bad in ("null", "[]", "{}", '{"image":"a.bmp"}', '{"sha256":"x",' + raw[1:],
                    '{"image":"a.bmp",' + raw[1:], plan(False), raw.replace(digest, digest.upper()),
                    raw.replace(digest, digest[:-1]), raw.replace(digest, digest + "a"),
                    raw.replace(digest, digest + "\\n")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, FORMAT):
                parse_card(bad)

    def test_names(self):
        for name in ("", ".bmp", " .bmp", "a.bmp ", "a.bmp.", "a.bmp\n", "a.jpg", "a\x00.bmp", "a?.bmp",
                     "a/b.bmp", "a\\b.bmp", "C:a.bmp", "\\\\host\\x.bmp", "x:alt.bmp", "CON.bmp",
                     "Lpt².tmp.bmp", "com1 .bmp", "nul.bmp", "conin$.bmp", "PRN.bmp", "a"*252 + ".bmp"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, PATH):
                parse_card(plan(name))
        for name in ("Фото станка.BMP", "v2.1.bmp", "com12.bmp"):
            self.assertEqual(parse_card(plan(name))[0], name)

    def test_padding_and_sides(self):
        for w, h in ((1, 1), (2, 7), (3, 5), (4, 4), (236, 180), (2048, 1), (1, 2048)):
            data = bitmap(w, h)
            self.assertEqual(dimensions(data), (w, h))
            for bad in (data[:-1], data + b"\0"):
                # Correct the declared file size, leaving the raster length wrong.
                with self.assertRaisesRegex(ValueError, INVALID):
                    dimensions(bad[:2] + struct.pack("<I", len(bad)) + bad[6:])
        for w, h in ((0, 1), (1, 0), (2049, 1), (1, 2049)):
            with self.assertRaisesRegex(ValueError, INVALID):
                dimensions(bitmap(w, h))

    def test_header(self):
        data = bitmap(1, 2)
        for size in range(54):
            with self.assertRaisesRegex(ValueError, INVALID):
                dimensions(data[:size])
        for offset in (0, 2, 6, 8, 10, 14, 18, 22, 26, 28, 30, 34, 46, 50):
            bad = bytearray(data)
            bad[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, INVALID):
                dimensions(bad)
        for value in (-(2**31), -2, 2**31-1):
            with self.assertRaisesRegex(ValueError, INVALID):
                dimensions(data[:22] + struct.pack("<i", value) + data[26:])

    def test_local_files(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            image = folder / "Фото станка.bmp"
            data = bitmap(3, 2)
            image.write_bytes(data)
            raw = plan(image.name, data)
            self.assertEqual(read_card(folder, raw), data)
            with patch.object(Path, "open", side_effect=PermissionError):
                with self.assertRaisesRegex(ValueError, "CARD_READ_FAILED"):
                    read_card(folder, raw)
            (folder / "dir.bmp").mkdir()
            with self.assertRaisesRegex(ValueError, PATH):
                read_card(folder, plan("dir.bmp"))
            (folder / "alias.bmp").hardlink_to(image)
            with self.assertRaisesRegex(ValueError, PATH):
                read_card(folder, plan("alias.bmp", data))

    def test_link_metadata_and_replacement_before_open(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "sample.bmp"
            data = bitmap(1, 2)
            path.write_bytes(data)
            raw = plan(path.name, data)
            for mode, flags in ((stat.S_IFLNK, 0), (stat.S_IFREG, stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                info = SimpleNamespace(st_mode=mode, st_file_attributes=flags, st_nlink=1)
                with patch.object(Path, "lstat", return_value=info), self.assertRaisesRegex(ValueError, PATH):
                    read_card(path.parent, raw)
            other = path.with_name("second.bmp")
            other.write_bytes(data)
            with other.open("rb") as stream, patch.object(Path, "open", return_value=stream):
                with self.assertRaisesRegex(ValueError, PATH):
                    read_card(path.parent, raw)
                self.assertTrue(stream.closed)

    def test_size_before_open(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "large.bmp"
            with path.open("wb") as stream:
                stream.truncate(LIMIT + 1)
            with patch.object(Path, "open", side_effect=AssertionError("Oversized input opened")):
                with self.assertRaisesRegex(ValueError, LARGE):
                    read_card(path.parent, plan(path.name))

    def test_no_overwrite(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            data = bitmap(4, 3)
            (folder / "a.bmp").write_bytes(data)
            target = folder / "Preview.bmp"
            target.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                write_copy(folder, plan("a.bmp", data), folder)
            self.assertEqual(target.read_bytes(), b"keep")
