"""Independent file inventory and relocation controls for the synthetic milling draft."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from verify_milling_files import (FORMAT, LIST, MIB, SOURCE, UNSAFE, compare, materialize, parse,
                                  pinned, shifted, validate)
from verify_milling_worker import split_pose


class MillingFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "Черновик"
        self.saved = parse(LIST.read_bytes())
        self.original = deepcopy(self.saved)
        self.doc, self.raw = pinned()
        self.x = "Images/X.osd"

    def tearDown(self):
        self.assertEqual(self.saved, self.original)

    def test_inventory_against_original_files(self):
        rows = []
        for f in sorted(SOURCE.rglob("*"), key=lambda p: p.relative_to(SOURCE).as_posix()):
            if f.is_file():
                rows.append(dict(path=f.relative_to(SOURCE).as_posix(), size=f.stat().st_size,
                                 sha256=sha256(f.read_bytes()).hexdigest()))
        self.assertEqual(self.saved, dict(schema="mm.milling-files/1", files=rows))
        self.assertEqual([len(rows), sum(row["size"] for row in rows)], [10, 12046])
        self.assertEqual(self.doc, self.saved)
        self.assertEqual(len(self.raw[self.x]), 236)
        self.assertEqual(len(self.raw[self.x]), len(shifted(self.raw[self.x])))
        self.assertEqual(split_pose(self.raw[self.x])[0], split_pose(shifted(self.raw[self.x]))[0])
        self.assertEqual(compare(SOURCE, self.saved), dict(matches=True, missing=[], extra=[], changed=[]))

    def test_same_size_matrix_and_multifile_differences(self):
        payloads = self.raw.copy()
        del payloads["Preview.bmp"]
        payloads[self.x] = shifted(payloads[self.x])
        payloads["Images/Base.osd"] = self.raw["Images/Y.osd"]
        payloads["additional.txt"] = b"ignored"
        materialize(self.root, payloads)
        self.assertEqual(compare(self.root, self.saved),
                         dict(matches=False, missing=["Preview.bmp"], extra=["additional.txt"],
                              changed=["Images/Base.osd", self.x]))

    def test_missing_empty_and_absent_folder(self):
        self.root.mkdir()
        result = compare(self.root, self.saved)
        self.assertEqual(result["missing"], sorted(self.raw))
        self.assertFalse(result["matches"])
        (self.root / "Images").mkdir()
        (self.root / self.x).write_bytes(b"")
        result = compare(self.root, self.saved)
        self.assertEqual(result["changed"], [self.x])
        self.assertNotIn(self.x, result["missing"])

    def test_case_only_rename(self):
        payloads = self.raw.copy()
        payloads["Images/x.osd"] = payloads.pop(self.x)
        materialize(self.root, payloads)
        self.assertEqual(compare(self.root, self.saved),
                         dict(matches=False, missing=[self.x], extra=["Images/x.osd"], changed=[]))

    def test_no_card_and_no_fixed_parts(self):
        payloads = {k: v for k, v in self.raw.items() if k.endswith(".xml") or k == self.x}
        minimal = dict(self.saved, files=[r for r in self.saved["files"] if r["path"] in payloads])
        materialize(self.root, payloads)
        # Comparison is about file bytes only. No claim about XML references.
        self.assertTrue(compare(self.root, minimal)["matches"])
        self.assertFalse(compare(self.root, self.saved)["matches"])

    def test_links_and_nested_directories_refused_before_content(self):
        materialize(self.root, self.raw)
        extra = self.root / "unknown"
        extra.mkdir()
        with patch("verify_milling_files.read_exact", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, UNSAFE):
                compare(self.root, self.saved)
            extra.rmdir()
            os.link(self.root / self.x, self.root.parent / "another.osd")
            with self.assertRaisesRegex(ValueError, UNSAFE):
                compare(self.root, self.saved)

    def test_wrong_size_and_extra_files_are_not_opened(self):
        materialize(self.root, {self.x: b"", "extra.txt": b"not needed"})
        with patch("verify_milling_files.read_exact", side_effect=AssertionError):
            result = compare(self.root, self.saved)
        self.assertEqual(result["extra"], ["extra.txt"])
        self.assertEqual(result["changed"], [self.x])

    def test_reject_paths_before_enumeration(self):
        with patch("verify_milling_files.entries", side_effect=AssertionError):
            for key in ("../X.osd", "Images/../X.osd", "Images\\X.osd", "/X.osd", "C:/X.osd", "//host/X.osd",
                        "Images/X.osd:copy", "Images/X.osd ", "Images/X.osd\n", "Images/CON.osd",
                        "Images//X.osd", "images/X.osd", "Images/XPartC713CF9B4B00747g.osd"):
                doc = deepcopy(self.saved)
                doc["files"][0]["path"] = key
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, UNSAFE):
                    compare(self.root, doc)

    def test_reject_ambiguous_documents(self):
        rows = self.saved["files"]
        for invalid in (None, {}, dict(self.saved, extra=0), dict(self.saved, schema="another"),
                        dict(self.saved, files=rows[::-1]), dict(self.saved, files=[rows[0], *rows]),
                        dict(self.saved, files=rows[:-2]), dict(self.saved, files=rows[-2:])):
            with self.assertRaisesRegex(ValueError, FORMAT):
                validate(invalid)
        for override in (dict(size=True), dict(size=1.5), dict(size=-1), dict(size=0), dict(size=32*MIB+1),
                         dict(sha256=rows[0]["sha256"].upper()), dict(sha256="0"*63), dict(extra=0)):
            with self.assertRaisesRegex(ValueError, FORMAT):
                validate(dict(self.saved, files=[dict(rows[0], **override), *rows[1:]]))
        encoded = json.dumps(self.saved)
        for raw in (encoded.replace('"size":', '"size": 1, "size":', 1).encode(),
                    encoded.replace('"schema":', '"schema": "", "schema":').encode(), b"x"*65537):
            with self.assertRaisesRegex(ValueError, FORMAT):
                parse(raw)

    def test_limits(self):
        row = self.saved["files"][1]
        xml = self.saved["files"][-2]
        parts = [dict(row, path=f"Images/XPart{i:016X}.osd") for i in range(65)]
        doc = dict(self.saved, files=[*parts[:64], xml])
        validate(doc)
        with self.assertRaisesRegex(ValueError, FORMAT):
            validate(dict(self.saved, files=[*parts, xml]))
        for r in parts[:4]:
            r["size"] = 32 * MIB
        validate(dict(self.saved, files=[*parts[:4], xml]))
        with self.assertRaisesRegex(ValueError, FORMAT):
            validate(doc)
