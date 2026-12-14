"""Independent checks for the proposed fixedNodeIds option, without MachineCore."""
import unittest
from unittest.mock import patch

from verify_fixed_plan import EXAMPLE, load, plan_images


class FixedPlanTests(unittest.TestCase):
    def setUp(self):
        fixture = load(EXAMPLE / "fixed-example.json")
        self.preview = load(EXAMPLE / "placed.json")
        self.preview["assignments"][1]["target"] = "X"
        self.ids = fixture["fixedNodeIds"]
        self.expected = fixture["expected"]

    def test_explicit_ids_and_manifest_order(self):
        for ids in (self.ids, self.ids[::-1]):
            self.assertEqual(plan_images(self.preview, ids), self.expected)
        self.preview["assignments"].reverse()
        self.assertEqual(plan_images(self.preview, self.ids), self.expected[::-1])

    def test_one_direct_one_fixed(self):
        result = plan_images(self.preview, self.ids[:1])
        self.assertIsNone(result[0]["fixedId"])
        self.assertEqual(result[0]["image"], "Images/X.osd")
        self.assertEqual(result[1:], self.expected[1:])

    def test_reject_ambiguous_routes(self):
        for ids, error in (([], "TARGET_REUSED"), (None, "FIXED_NODE"), ("X", "FIXED_NODE"),
                           ([None], "FIXED_NODE"), (["/Items/9"], "FIXED_NODE"),
                           (self.ids * 2, "FIXED_NODE"), (["/Items/2"], "FIXED_TARGET")):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, error):
                plan_images(self.preview, ids)
        for row in self.preview["assignments"]:
            row["target"] = "Base"
        with self.assertRaisesRegex(ValueError, "FIXED_TARGET"):
            plan_images(self.preview, self.ids)

    def test_tree_and_collision(self):
        with patch("verify_fixed_plan.fixed_id", return_value="XPart0000000000000000"):
            with self.assertRaisesRegex(ValueError, "FIXED_ID_COLLISION"):
                plan_images(self.preview, self.ids)
        self.preview["nodes"][1]["parent"] = "Base"
        with self.assertRaisesRegex(ValueError, "TEMPLATE_TREE"):
            plan_images(self.preview, self.ids)

    def test_empty_permission_is_only_for_direct_image(self):
        # Distinct sources let the direct image be empty while the fixed one has a surface.
        self.preview["assignments"][0]["model"] = "images/empty.osd"
        direct, child = self.ids[1], self.ids[0]
        rows = plan_images(self.preview, [child], ["X"], [direct])
        self.assertIsNone(rows[0]["fixedId"])
        for allowed, empty in (([], [direct]), (["X"], [child]), (["X"], [direct, child])):
            with self.assertRaisesRegex(ValueError, "EMPTY_MESH"):
                plan_images(self.preview, [child], allowed, empty)
        with self.assertRaisesRegex(ValueError, "EMPTY_AXIS_TARGET"):
            plan_images(self.preview, self.ids, ["X"])
        with self.assertRaisesRegex(ValueError, "EMPTY_AXIS_TARGET"):
            plan_images(self.preview, [child], ["X", "X"])

    def test_root_occurrence_has_a_stable_id(self):
        self.preview["assignments"][1]["nodeId"] = ""
        row = plan_images(self.preview, [""])[1]
        self.assertEqual(row["fixedId"], "XPartE3B0C44298FC1C14")
