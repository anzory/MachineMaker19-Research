"""Check the MM-05 synthetic XML/pose pairs without loading MachineCore."""
import json
from math import cos, sin, radians
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

from verify_swiss_sockets import verify


FIXTURES = Path(__file__).resolve().parents[1] / "contracts" / "swiss"


def xyz(node, prefix=""):
    return [float(node.find(prefix + letter).attrib["DefaultValue"]) for letter in "XYZ"]


class SwissPoseTests(unittest.TestCase):
    def check_matrix(self, observed, expected):
        self.assertEqual(len(observed), 16)
        for index, (value, wanted) in enumerate(zip(observed, expected)):
            self.assertAlmostEqual(value, wanted, delta=1e-8, msg=f"matrix entry {index}")

    def check_pair(self, folder, pose):
        initial, design = pose["Initial"], pose["Design"]
        self.assertEqual(pose["Template"], "Type A (X2 - Y)")
        self.assertEqual(pose["Parent"], "X1")
        self.assertEqual(pose["File"], f"Swiss_I{initial:g}_D{design:g}.xml")
        machine = ET.parse(folder / pose["File"]).find("./SCType[@Type='SwissLathe2ChannelTemplate']")
        self.assertIsNotNone(machine.find("Schema/AxisY1/AxisX1/AxisB/AxialBlock/AxialBlockNode/MainAxialTools"))
        axis = machine.find("MachineStateParameters/AxisBPos")
        self.assertEqual(axis.find("AxisControl").get("DefaultValue"), "Manual")
        for field, value in [("Min", 0), ("Max", 90), ("InitialValue", initial)]:
            self.assertEqual(float(axis.find(field).attrib["DefaultValue"]), value)
        if design == 0:
            self.assertIsNone(axis.find("DesignTimeValue"))
        else:
            self.assertEqual(float(axis.find("DesignTimeValue").attrib["DefaultValue"]), design)
        dims = machine.find("MachineDimensions")
        centre = xyz(dims.find("BAxis"), "Center")
        self.assertEqual(centre, [12.5, -25.25, 37.75])
        for group, number, point in [("LatheTools", 7, [3, -1, -2]), ("AxialTools", 11, [-2, -1, -3])]:
            holders = dims.findall(group + "/*[N]")
            self.assertEqual(len(holders), 1)
            holder = holders[0]
            self.assertEqual(holder.tag, "Tool1")
            self.assertEqual(holder.find("N").attrib["DefaultValue"], str(number))
            self.assertEqual(holder.find("Enabled").attrib["DefaultValue"], "True")
            self.assertEqual(xyz(holder), point)

        angle = radians(initial - design)
        s, c = sin(angle), cos(angle)
        x, y, z = centre
        self.check_matrix(pose["AxisB"], [0,0,1,x, s,c,0,y, -c,s,0,z, 0,0,0,1])
        self.check_matrix(pose["Lathe7"], [0,0,1,3, -1,0,0,-1, 0,-1,0,-2, 0,0,0,1])
        self.check_matrix(pose["Axial11"], [
            0,-1,0,x-2, -c,0,s,y-c+3*s, -s,0,-c,z-s-3*c, 0,0,0,1])

    def test_counter_socket_prediction(self):
        for version in (19, 20):
            reference = json.loads((FIXTURES / f"v{version}" / "poses.json").read_text(encoding="utf-8-sig"))
            rows = [dict(p, Thickness=10, X1TurnNumbers=[7], BTools1Numbers=[11], BTools2Numbers=[])
                    for p in reference if p["Initial"] in (0, 45)]
            rows.append(dict(next(p for p in rows if p["Initial"] == 0), Thickness=23.75))
            for prediction in verify(rows, reference):
                angle = radians(prediction["initial"] - prediction["design"])
                s, c = sin(angle), cos(angle)
                h = prediction["thickness"] + 3
                self.check_matrix(prediction["predictedCounterInX1"], [
                    -1, 0, 0, 10.5, 0, -c, -s, -25.25 - c + h*s,
                    0, -s, c, 37.75 - s - h*c, 0, 0, 0, 1])
            with self.assertRaises(ValueError):
                list(verify(rows[:-1], reference))
            rows[-1]["BTools2Numbers"] = [22]
            with self.assertRaises(ValueError):
                list(verify(rows, reference))

    def test_reloaded_holders_relative_to_x1(self):
        for version in (19, 20):
            folder = FIXTURES / f"v{version}"
            poses = json.loads((folder / "poses.json").read_text(encoding="utf-8-sig"))
            self.assertCountEqual([(p["Initial"], p["Design"]) for p in poses],
                                  [(0, 0), (45, 0), (90, 0), (45, 45), (90, 90)])
            for pose in poses:
                with self.subTest(version=version, file=pose["File"]):
                    self.check_pair(folder, pose)


if __name__ == "__main__":
    unittest.main()
