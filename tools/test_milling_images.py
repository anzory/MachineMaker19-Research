"""Exercise the independent MM-09 binary comparison without a local installation."""
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_milling_worker import EXAMPLE, IDENTITY, check_image, keep_checked_pair, load, sparse_cases, split_pose


HEADER = b"OpenGL stream file (version 2.00)".ljust(105, b"\x00")
MATRIX = struct.pack("<B16d", 7, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 17, -23, 12, 1)
POSE = [0, -1, 0, 17, 1, 0, 0, -23, 0, 0, 1, 12, 0, 0, 0, 1]
VERTEX = struct.pack("<B3f", 3, 1, 2, 3)
SNAP = struct.pack("<B6d", 8, 1, 2, 3, 0, 1, 0)
BODY = HEADER + VERTEX + SNAP


class MillingImages(unittest.TestCase):
    def test_keep_pair_in_unicode_folder_and_refuse_overwrite(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            outputs = [root / "3", root / "4"]
            for output in outputs:
                (output / "Images").mkdir(parents=True)
                for axis in ("X", "Y", "Z", "Base")[:int(output.name)]:
                    (output / f"Images/{axis}.osd").write_bytes(BODY)
                (output / "case.xml").write_bytes(output.name.encode())
            dest = root / "Копии № 1 東 🔧"
            paths = keep_checked_pair(outputs, dest)
            for count, xml in enumerate(paths, 3):
                self.assertEqual(xml, dest / f"images-{count}/case.xml")
                self.assertEqual(xml.read_bytes(), str(count).encode())
                self.assertEqual((xml.parent / "Images/X.osd").read_bytes(), BODY)
            with self.assertRaises(ValueError):
                keep_checked_pair(outputs[::-1], dest)
            self.assertEqual(paths[0].read_bytes(), b"3")

    def test_keep_pair_counts_empty_axes_as_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            mixed, single = root / "mixed", root / "single"
            for output in (mixed, single):
                (output / "Images").mkdir(parents=True)
                (output / "case.xml").write_bytes(b"sample")
                (output / "Images/Y.osd").write_bytes(HEADER + MATRIX)
            (mixed / "Images/X.osd").write_bytes(HEADER + MATRIX)
            (mixed / "Images/Z.osd").write_bytes(BODY)
            dest = root / "copies"
            paths = keep_checked_pair([mixed, single], dest)
            self.assertEqual(paths, [dest / "images-3/case.xml", dest / "images-1/case.xml"])
            self.assertEqual((dest / "images-1/Images/Y.osd").read_bytes(), HEADER + MATRIX)

    def test_missing_second_copy_leaves_no_partial_pair(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "first"
            first.mkdir()
            (first / "sample.xml").write_bytes(b"sample")
            with self.assertRaises(FileNotFoundError):
                keep_checked_pair([first, root / "missing"], root / "result")
            self.assertEqual(list(root.iterdir()), [first])

    def test_explicit_and_implicit_identity(self):
        self.assertFalse(check_image(BODY, BODY, IDENTITY))
        self.assertTrue(check_image(BODY + struct.pack("<B16d", 7, *IDENTITY), BODY, IDENTITY))
        with self.assertRaisesRegex(ValueError, "pose"):
            check_image(BODY + MATRIX, BODY, IDENTITY)

    def test_sparse_cases_cover_each_target_subset_once(self):
        doc = load(EXAMPLE / "example.mm.json")
        request = dict(layout=load(EXAMPLE / "layout.json"), poses=load(EXAMPLE / "poses.json"))
        seen = set()
        for case, job in sparse_cases(doc, request):
            bindings = job["layout"]["bindings"]
            targets = frozenset(b["target"] for b in bindings)
            self.assertTrue(targets <= {"Base", "X", "Y", "Z"})
            self.assertLessEqual(len(targets), 2)
            self.assertEqual(len(targets), len(bindings))
            self.assertNotIn(targets, seen)
            seen.add(targets)
            assigned = {n["id"]: n["model"] for n in case["nodes"] if n["model"]}
            self.assertEqual(set(assigned), {b["nodeId"] for b in bindings})
            self.assertEqual(set(assigned.values()), {m["path"] for m in case["models"]})
            self.assertEqual(job["poses"]["placements"], [
                dict(nodeId=b["nodeId"], matrixRowMajor=IDENTITY) for b in reversed(bindings)])
        self.assertEqual(len(seen), 11)
        self.assertEqual(doc, load(EXAMPLE / "example.mm.json"))
        self.assertEqual(request["layout"], load(EXAMPLE / "layout.json"))
        self.assertEqual(request["poses"], load(EXAMPLE / "poses.json"))

    def test_only_the_pose_record_may_change(self):
        self.assertEqual(split_pose(BODY), (BODY, None, None))
        data = HEADER + VERTEX + MATRIX + SNAP
        check_image(data, BODY, POSE)
        self.assertEqual(split_pose(data)[2], len(HEADER + VERTEX) + 1)
        for changed in (HEADER + MATRIX + SNAP, HEADER + MATRIX + VERTEX,
                        HEADER + MATRIX + SNAP + VERTEX, data[:-1] + b"\x01"):
            with self.subTest(length=len(changed)), self.assertRaisesRegex(ValueError, "content"):
                check_image(changed, BODY, POSE)

    def test_missing_duplicate_wrong_and_truncated_poses(self):
        for bad in (BODY, BODY + MATRIX * 2, BODY + MATRIX[:-1], BODY + b"\xff",
                    BODY + MATRIX[:-8] + struct.pack("<d", float("nan"))):
            with self.subTest(length=len(bad)), self.assertRaises(ValueError):
                check_image(bad, BODY, POSE)
        with self.assertRaisesRegex(ValueError, "pose"):
            check_image(BODY + MATRIX, BODY, [1, *POSE[1:]])
