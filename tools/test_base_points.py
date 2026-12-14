"""Independent fixed-template checks, without starting MCP or MachineCore."""
import unittest
import xml.etree.ElementTree as ET

from verify_base_points import BASE, HEAD, OLD, SLIDE, compare_points, saved_points, static_chains, tetrahedron
from verify_layout import EXAMPLE, load


def product(a, b):
    return [sum(a[4*r+k] * b[4*k+c] for k in range(4)) for r in range(4) for c in range(4)]


def fixture():
    return ET.fromstring("""
    <Machine><Schema>
      <SCType Type="TMachineAxis" ID="AxisY">
        <SCType Type="TMachineAxis" ID="AxisX"/>
      </SCType>
      <SCType Type="TMachineAxis" ID="AxisZ">
        <Matrix><SCType Type="TTranslateZ" DefaultValue="400"/></Matrix>
      </SCType>
    </Schema></Machine>""")


class BasePoints(unittest.TestCase):
    def setUp(self):
        bindings = load(EXAMPLE / "layout.json")["bindings"]
        targets = {b["nodeId"]: b["target"] for b in bindings}
        self.poses = {targets[p["nodeId"]]: p["matrixRowMajor"] for p in load(EXAMPLE / "poses.json")["placements"]}
        self.poses["Base"] = BASE
        self.chains = static_chains(fixture())

    def test_control_points(self):
        expected = {"Base": (-8, -1, 14), "X": (28.125, -11.25, 6.75),
                    "Y": (19.125, -6.25, -0.25), "Z": (17.125, -7.25, 406.75)}
        for target, pose in self.poses.items():
            points = SLIDE if target in ("X", "Y") else HEAD
            image = tetrahedron(points, pose)
            result = compare_points(image, self.chains[target], target, points, pose)
            self.assertEqual(result, (0, expected[target]))

    def test_old_transform_applied_again(self):
        pose = self.poses["X"]
        for wrong in (product(pose, OLD), product(OLD, pose)):
            with self.assertRaisesRegex(ValueError, "Static coordinates differ for X"):
                compare_points(tetrahedron(SLIDE, wrong), self.chains["X"], "X", SLIDE, pose)

    def test_independent_double_transform_examples(self):
        # Research #1, comment 7692933840. Apply the source Matrix before the occurrence.
        for target, points, expected in (("X", SLIDE, (52.125, 2.75, 18.75)),
                                         ("Z", HEAD, (29.125, 7.75, 375.75))):
            pose = self.poses[target]
            image = tetrahedron(points, product(pose, OLD))
            self.assertEqual(saved_points(image, self.chains[target])[0], expected)
            with self.assertRaisesRegex(ValueError, "Static coordinates differ"):
                compare_points(image, self.chains[target], target, points, pose)

    def test_translation_before_image_rotation(self):
        pose = self.poses["Z"]
        translate = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 400, 0, 0, 0, 1]
        wrong = tetrahedron(HEAD, product(pose, translate))
        self.assertEqual(saved_points(wrong, [])[0], (417.125, -7.25, 6.75))
        with self.assertRaisesRegex(ValueError, "Static coordinates differ for Z"):
            compare_points(wrong, [], "Z", HEAD, pose)

    def test_missing_xml_translation(self):
        machine = fixture()
        z = machine.find("Schema/SCType[@ID='AxisZ']")
        z.remove(z.find("Matrix"))
        pose = self.poses["Z"]
        with self.assertRaisesRegex(ValueError, "Static coordinates differ for Z"):
            compare_points(tetrahedron(HEAD, pose), static_chains(machine)["Z"], "Z", HEAD, pose)

    def test_parent_chain_uses_node_transform_only(self):
        machine = fixture()
        y = machine.find("Schema/SCType[@ID='AxisY']")
        ET.SubElement(ET.SubElement(y, "Matrix"), "SCType", Type="TTranslateZ", DefaultValue="3")
        chains = static_chains(machine)
        self.assertEqual(chains, {"Base": [], "X": [3], "Y": [3], "Z": [400]})
        pose = self.poses["X"]
        with self.assertRaisesRegex(ValueError, "Static coordinates differ for X"):
            compare_points(tetrahedron(SLIDE, pose), chains["X"], "X", SLIDE, pose)

    def test_fourth_point_changed(self):
        pose = self.poses["Z"]
        image = tetrahedron((*HEAD[:3], (-3, 5, 12)), pose)
        with self.assertRaisesRegex(ValueError, "Static coordinates differ for Z"):
            compare_points(image, self.chains["Z"], "Z", HEAD, pose)

    def test_unsupported_matrix_rejected(self):
        machine = fixture()
        machine.find(".//Matrix/SCType").set("Type", "TRotateZ")
        with self.assertRaisesRegex(ValueError, "Unsupported static matrix"):
            static_chains(machine)
