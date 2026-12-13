"""Exercise the standalone comparison with synthetic files generated in memory."""
import json
from pathlib import Path
import struct
import tempfile
import unittest

try:
    import numpy
except ModuleNotFoundError:
    numpy = None

if numpy is not None:
    import compare_assembly_geometry as comparison
    from verify_surface_order import permute


A, B, C, D = (0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)
TETRA = (A, B, C, (0, 0, 1))
FACES = ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))


def osd_primitives(*primitives, snap=False, matrix=None):
    data = bytearray(105)
    marker = b"OpenGL stream file (version 2.00)"
    data[:len(marker)] = marker
    struct.pack_into("<i", data, 101, 2)
    if matrix is not None:
        data += struct.pack("<B16d", 7, *matrix)
    if snap:
        data += struct.pack("<B6d", 8, 0, 0, 0, 0, 0, 1)
    for mode, points in primitives:
        data += struct.pack("<Bi", 0, mode)
        for point in points:
            data += struct.pack("<B3f", 3, *point)
        data += b"\1"
    return bytes(data)


def ch_hulls(*hulls):
    data = bytearray(105)
    marker = b"CH stream file (version 1.00)"
    data[:len(marker) + 1] = bytes([len(marker)]) + marker
    struct.pack_into("<i", data, 101, 1)
    data += struct.pack("<Bi", 9, 1)
    for points, faces in hulls:
        data += b"\0"
        for point in points:
            data += struct.pack("<B3d", 3, *point)
        for face in faces:
            data += struct.pack("<B3i", 5, *face)
        data += b"\2"
    return bytes(data)


@unittest.skipIf(numpy is None, "NumPy is unavailable")
class ComparisonTests(unittest.TestCase):
    def test_only_complete_surface_blocks_are_permuted(self):
        first, second = (4, (A, B, C)), (5, (A, B, C, D))
        lines = (1, (A, D))
        original = osd_primitives(first, lines, second, snap=True)
        pattern = osd_primitives(second, first)
        self.assertEqual(permute(original, pattern), osd_primitives(second, lines, first, snap=True))
        self.assertIsNone(permute(original, original))
        with self.assertRaisesRegex(ValueError, "multiplicity"):
            permute(original, osd_primitives(second, first, first))

    def test_ch_preset_and_header(self):
        data = bytearray(ch_hulls((TETRA, FACES)))
        data[106] = 2
        with self.assertRaisesRegex(ValueError, "pmLow"):
            comparison.read_ch(data)
        data[101] = 2
        with self.assertRaisesRegex(ValueError, "CH 1.00"):
            comparison.read_ch(data)

    def test_exact_osd_multisets_and_raw_snap_counts(self):
        left = osd_primitives((5, (A, B, C, D)), (2, (A, B, C)), snap=True)
        right = osd_primitives((6, (B, D, C, A)), (1, (B, A, B, C, C, A)))
        result = comparison.compare_osd(left, right)
        self.assertTrue(result["triangles_equal"])
        self.assertTrue(result["lines_equal"])
        self.assertFalse(result["surface_sequence_equal"])
        self.assertEqual(result["triangle_counts"], [2, 2])
        self.assertEqual(result["line_segment_counts"], [3, 3])
        self.assertEqual([item["points"] for item in result["snap_counts"]], [1, 0])

        once = osd_primitives((4, (A, B, C)), (3, (A, B, C)))
        twice = osd_primitives((4, (A, B, C, A, B, C)), (1, (A, B, B, C, A, B, B, C)))
        result = comparison.compare_osd(once, twice)
        self.assertFalse(result["triangles_equal"])
        self.assertFalse(result["lines_equal"])

    def test_malformed_stream_and_nonidentity(self):
        data = osd_primitives((4, (A, B, C)))
        with self.assertRaisesRegex(ValueError, "Unfinished"):
            comparison.read_osd(data[:-1])
        with self.assertRaisesRegex(ValueError, "Truncated"):
            comparison.read_osd(data[:-2])
        moved = list(comparison.IDENTITY)
        moved[12] = 1.0
        with self.assertRaisesRegex(ValueError, "Non-identity"):
            comparison.read_osd(osd_primitives((4, (A, B, C)), matrix=moved))

    def test_ch_geometry_ignores_hull_and_face_order(self):
        shifted = tuple((x + 2, y, z) for x, y, z in TETRA)
        left = ch_hulls((TETRA, FACES), (shifted, FACES))
        reversed_faces = [tuple(reversed(face)) for face in reversed(FACES)]
        right = ch_hulls((shifted, reversed_faces), (TETRA, reversed_faces))
        result = comparison.compare_ch(left, right, 0.001)
        self.assertFalse(result["bytes_equal"])
        self.assertEqual(result["matched_hulls"], 2)
        self.assertEqual(result["max_mm"], 0.0)

    def test_ch_directed_solid_distance_and_vectors(self):
        inner_points = tuple((0.125 + x / 8, 0.125 + y / 8, 0.125 + z / 8) for x, y, z in TETRA)
        inner = ch_hulls((inner_points, FACES))
        outer = ch_hulls((TETRA, FACES))
        result = comparison.compare_ch(inner, outer, 0.001)
        self.assertEqual(result["left_to_right"]["max_mm"], 0.0)
        reverse = result["right_to_left"]
        self.assertGreater(reverse["max_mm"], 0.7)
        self.assertFalse(result["sampled_within_tolerance"])
        for point, vector, nearest in zip(reverse["point_mm"], reverse["vector_mm"], reverse["nearest_mm"]):
            self.assertAlmostEqual(point + vector, nearest)

    def test_ch_union_and_identical_degenerate_hull(self):
        shifted = tuple((x + 2, y, z) for x, y, z in TETRA)
        both = ch_hulls((TETRA, FACES), (shifted, FACES))
        one = ch_hulls((shifted, FACES))
        result = comparison.compare_ch(one, both, 0.001)
        self.assertEqual(result["left_to_right"]["max_mm"], 0.0)
        self.assertAlmostEqual(result["right_to_left"]["max_mm"], 2.0)
        self.assertEqual(result["matched_hulls"], 1)

        degenerate = ch_hulls((TETRA, FACES + ((0, 0, 0),)))
        self.assertTrue(comparison.compare_ch(degenerate, degenerate, 0.001)["sampled_within_tolerance"])
        with self.assertRaisesRegex(ValueError, "closed|degenerate"):
            comparison.compare_ch(degenerate, both, 0.001)

    def test_report_matches_instances_by_tree_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            left = self.make_report(Path(tmp), "left", "partA.OSD")
            right = self.make_report(Path(tmp), "right", "partB.OSD")
            a, b = comparison.matched_reports(left, right)
            self.assertEqual(list(a.files), ["/Items/1", "/Items/2"])
            self.assertNotEqual(a.files["/Items/1"][0].name, b.files["/Items/1"][0].name)
            report = comparison.compare(a, b, 0.001)
            self.assertEqual(report["summary"]["model_instances"], 2)
            self.assertEqual(report["summary"]["ch_bytes_identical"], 2)
            self.assertEqual(report["logstep_diagnostics"]["left"], [{"code": "converter_error", "line": 6}])
            self.assertNotIn("partA", json.dumps(report))

            other = self.make_report(Path(tmp), "other", "partC.OSD", name="Different")
            with self.assertRaisesRegex(ValueError, "names"):
                comparison.matched_reports(left, other)

    def test_tree_transform_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "node transforms"):
            comparison.tree_nodes(dict(Name="part", Transform=comparison.IDENTITY))

    @staticmethod
    def make_report(base, directory, model, name="Same"):
        folder = base / directory
        folder.mkdir()
        (folder / model).write_bytes(osd_primitives((4, (A, B, C))))
        (folder / "part.ch").write_bytes(ch_hulls((TETRA, FACES)))
        leaf = dict(Name=name, Model=model, Items="")
        tree = dict(Name="Assembly", Items=["", leaf, leaf])
        (folder / "tree.json").write_text(json.dumps(tree), encoding="utf-8")
        nodes = [dict(path="", parent=None, child_index=None, Name="Assembly", Model=None)]
        for i in (1, 2):
            nodes.append(dict(path=f"/Items/{i}", parent="", child_index=i, Name=name, Model=model,
                              model_status="present"))
        data = dict(tree_path="tree.json", nodes=nodes,
                    ch=[dict(Model=model, status="ok", path="part.ch")],
                    errors=[dict(code="converter_error", line=6, message="private")])
        report = folder / "audit.json"
        report.write_text(json.dumps(data), encoding="utf-8")
        return report


if __name__ == "__main__":
    unittest.main()
