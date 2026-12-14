"""Verify STEP nesting and occurrence detection without running a native importer."""
from hashlib import sha256
import struct
import unittest

from verify_base_points import tetrahedron
from verify_milling_worker import IDENTITY
from verify_step_nested import POINTS, check_tree, controls, identify, parent_point, step_assembly, transform
from verify_step_reorder import mismatch
from verify_step_fixed_pin import CORNERS, compare_orders


NESTED_CORNERS = {
    "CA": ((111, -28, 58), (116, -28, 58), (111, -21, 58), (111, -28, 69)),
    "CB": ((86, -41, 69), (86, -36, 69), (79, -41, 69), (86, -41, 80)),
    "DA": ((-69, 87, 37), (-64, 87, 37), (-69, 87, 44), (-69, 76, 37)),
    "DB": ((-94, 76, 24), (-94, 76, 29), (-101, 76, 24), (-94, 65, 24)),
}


def sample(points):
    data = tetrahedron(points, IDENTITY)
    return data[:105] + bytes([6]) + bytes(64) + data[105:]


class StepNestedTests(unittest.TestCase):
    def test_one_definition_and_four_occurrence_links(self):
        data = step_assembly(nested=True)
        self.assertEqual(sha256(data).hexdigest(), "8bae99c6ddae43a9904cf45b4a56e4a44ee44e2850f580bfe159c07ef1dff4fa")
        self.assertEqual(data.count(b"=FACETED_BREP("), 1)
        self.assertEqual(data.count(b"=PRODUCT("), 3)
        self.assertEqual(data.count(b"=NEXT_ASSEMBLY_USAGE_OCCURRENCE("), 4)

    def test_only_root_occurrence_links_reordered(self):
        before = step_assembly(nested=True)
        after = step_assembly(nested=True, reverse_root=True)
        self.assertEqual(sha256(after).hexdigest(), "4c2e763240e47b81ec93aa621cd5a10544b3a0da5eac1bced3114508ffd57a54")
        changes = [(a.split(b"=", 1)[1], b.split(b"=", 1)[1])
                   for a, b in zip(before.splitlines(), after.splitlines(), strict=True) if a != b]
        self.assertEqual(len(changes), 4)
        self.assertEqual(changes[0], changes[2][::-1])
        self.assertEqual(changes[1], changes[3][::-1])
        self.assertTrue(changes[0][0].startswith(b"NEXT_ASSEMBLY_USAGE_OCCURRENCE('C'"))
        self.assertTrue(changes[1][0].startswith(b"ITEM_DEFINED_TRANSFORMATION("))
        with self.assertRaises(ValueError):
            step_assembly(reverse_root=True)

    def test_valid_paths_can_refer_to_other_instances(self):
        rows = [dict(nodeId=i, target=t) for i, t in enumerate("XXZZ")]
        self.assertEqual(mismatch(dict(enumerate(("CA", "CB", "DA", "DB"))), rows), {})
        labels = dict(enumerate(("DA", "DB", "CA", "CB")))
        self.assertEqual(mismatch(labels, rows), {"CA": ("Z", "X"), "CB": ("Z", "X"),
                                                  "DA": ("X", "Z"), "DB": ("X", "Z")})
        with self.assertRaises(ValueError):
            mismatch(labels, rows[:-1])

    def test_composed_and_reversed(self):
        corners = {"DB": (-94, 76, 24), "CB": (86, -41, 69), "CA": (111, -28, 58), "DA": (-69, 87, 37)}
        for label, point in corners.items():
            self.assertEqual(controls(label)[0], point)
            self.assertEqual(identify(sample(controls(label))), (label, 12, 0))
        wrong = [transform(parent_point("D", p), 1) for p in POINTS]
        self.assertEqual(wrong[0], (-129, -71, 58))
        with self.assertRaises(ValueError):
            identify(sample(wrong))

    def test_scaled_corners_and_edge_midpoints(self):
        for label, corners in NESTED_CORNERS.items():
            for scale in (10, 1000):
                with self.subTest(label=label, scale=scale):
                    points = [tuple(coordinate * scale for coordinate in point) for point in corners]
                    start, end = points[:2]
                    midpoint = tuple((a + b) / 2 for a, b in zip(start, end))
                    line_prefix = sample(points) + struct.pack("<BiB3f", 0, 2, 3, *start)
                    data = line_prefix + struct.pack("<B3fB", 3, *midpoint, 1)
                    self.assertEqual(controls(label, scale), points)
                    self.assertEqual(identify(data, scale), (label, 12, 2))
                    x, y, z = midpoint
                    off_edge = line_prefix + struct.pack("<B3fB", 3, x + 1, y, z, 1)
                    with self.assertRaisesRegex(ValueError, "Unexpected additional vertex"):
                        identify(off_edge, scale)

    def test_rejects_mismatched_unit_scales(self):
        for label, corners in NESTED_CORNERS.items():
            for scale, wrong_scale in ((1, 10), (1, 1000), (10, 1), (10, 1000), (1000, 1), (1000, 10)):
                with self.subTest(label=label, scale=scale, wrong_scale=wrong_scale):
                    points = [tuple(coordinate * scale for coordinate in point) for point in corners]
                    with self.assertRaisesRegex(ValueError, "Expected one placement"):
                        identify(sample(points), wrong_scale)

    def test_base_points_survive_changed_fixed_ids(self):
        cd, dc = {}, {}
        for label, point in CORNERS.items():
            x, y, z = controls(label)[0]
            self.assertEqual((x-5, 6-z, y+9), point)
            axis = "X" if label[0] == "C" else "Z"
            cd[label] = axis + "PartOld" + label, [point]
            dc[label] = axis + "PartNew" + label, [point]
        self.assertEqual(compare_orders(cd, dict(reversed(dc.items()))), 0)
        for wrong in (cd["CA"], dc["DA"], (dc["CA"][0], [CORNERS["CB"]]), (dc["CA"][0], [])):
            with self.assertRaises(ValueError):
                compare_orders(cd, dict(dc, CA=wrong))

    def test_repeated_labels_and_changed_order(self):
        parent = {"": None, "t": "", "u": "t", "v": "t", "i": "u", "j": "v",
                  "1": "i", "2": "i", "3": "j", "4": "j"}
        labels = {"1": "DB", "2": "DA", "3": "CA", "4": "CB"}
        nodes = [dict(id=k, parent=p, name="same", model=k if k in labels else None)
                 for k, p in reversed(parent.items())]
        rows = check_tree(nodes, labels)
        self.assertEqual([(r["nodeId"], r["target"]) for r in rows], [("4", "X"), ("3", "X"), ("2", "Z"), ("1", "Z")])
        for changes in ({"1": "DA"}, {"1": "CB", "4": "DB"}):
            with self.assertRaises(ValueError):
                check_tree(nodes, labels | changes)
