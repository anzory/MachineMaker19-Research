"""Offline checks for the split-head scenario. No server, machine XML or native code."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

from verify_swiss_manual_b_mcp import FIXTURES
from verify_swiss_osd_assembly import check_handoff, expected_handoff
from verify_swiss_split_machine import (
    ANGLES, check_audit_axes, check_linear_xml, checked_xml, check_poses, check_relative_travel,
    with_linear_limits,
)


def control_assembly():
    return json.loads((FIXTURES / "type-a-control/assemble.json").read_bytes())


def relative_travel_chains():
    nodes = {"Base": dict(role="Base", connection="Unset", joint=None)}
    for axis in with_linear_limits(control_assembly())["expectedAxes"]:
        role = axis["role"]
        joint = {key: value for key, value in axis.items()
                 if key not in ("role", "parentRole", "axis", "connection")}
        nodes[role] = dict(role=role, connection=axis["connection"], joint=joint)
    paths = dict(axial11=("Base", "Y1", "X1", "B"), mainSpindle=("Base", "Z1", "C1"),
                 subSpindle=("Base", "X2", "Z2", "C2"), y2=("Base", "Y2"))
    return {name: [deepcopy(nodes[role]) for role in path] for name, path in paths.items()}


class SplitScenarioTests(unittest.TestCase):
    def test_relative_travel_from_axial_tool_to_each_spindle(self):
        expected = {
            "C1": [[-42.5, 75], [-64, 32.5], [-160, 5]],
            "C2": [[-42.5, 75], [-114.125, 57.5], [-120.5, 20]],
        }
        self.assertEqual(expected, check_relative_travel(relative_travel_chains()))

    def test_relative_travel_excludes_y2_limits(self):
        chains = relative_travel_chains()
        expected = check_relative_travel(chains)
        chains["y2"][1]["joint"].update(min=-600, max=900)
        self.assertEqual(expected, check_relative_travel(chains))

    def test_relative_travel_rejects_unexpected_linear_joint_values(self):
        changes = (
            ("X2", "directionInBaseAtHome", [0, -1, 0]),
            ("Z1", "directionInBaseAtHome", [0, 0, 1]),
            ("X1", "max", 76),
            ("X1", "home", 1),
            ("X1", "design", -1),
            ("X1", "scale", 2),
        )
        for role, field, value in changes:
            with self.subTest(role=role, field=field), self.assertRaises(ValueError):
                chains = relative_travel_chains()
                node = next(node for chain in chains.values() for node in chain if node["role"] == role)
                node["joint"][field] = value
                check_relative_travel(chains)

    def test_linear_limits_only_update_linear_min_and_max(self):
        args = control_assembly()
        original = deepcopy(args)
        updated = with_linear_limits(args)
        limits = {"X1": (-42.5, 75), "Y1": (-64, 32.5), "Z1": (-160, 5),
                  "X2": (-25, 50.125), "Y2": (-15, 30.25), "Z2": (-120.5, 20)}
        self.assertCountEqual([dict(role=role, min=low, max=high) for role, (low, high) in limits.items()],
                              updated["linearLimitsMm"])
        expected = deepcopy(original)
        for axis in expected["expectedAxes"]:
            if axis["role"] in limits:
                axis["min"], axis["max"] = limits[axis["role"]]
        self.assertEqual(expected, {key: value for key, value in updated.items() if key != "linearLimitsMm"})
        for axis in updated["expectedAxes"]:
            if axis["role"] in limits:
                self.assertEqual((0, 0), (axis["home"], axis["design"]))
            axis["directionInBaseAtHome"][0] = 100
        updated["setup"]["centerInX1Mm"][0] = 100
        updated["nodeImages"].clear()
        self.assertEqual(original, args)

    def test_linear_xml_values(self):
        axes = with_linear_limits(control_assembly())["expectedAxes"]
        root = ET.Element("SCCollection")
        machine = ET.SubElement(root, "SCType", Type="SwissLathe2ChannelTemplate")
        dimensions = ET.SubElement(machine, "MachineDimensions")
        states = ET.SubElement(machine, "MachineStateParameters")
        for axis in axes:
            state = ET.SubElement(states, f"Axis{axis['axis']}Pos")
            for tag, field in (("Min", "min"), ("Max", "max"), ("InitialValue", "home"),
                               ("DesignTimeValue", "design")):
                ET.SubElement(state, tag, DefaultValue=str(axis[field]))
        self.assertIsNone(check_linear_xml(ET.tostring(root), axes))

        for state in states:
            for element in state:
                with self.subTest(axis=state.tag, field=element.tag):
                    value = element.attrib["DefaultValue"]
                    element.set("DefaultValue", str(float(value) + 1))
                    with self.assertRaises(ValueError):
                        check_linear_xml(ET.tostring(root), axes)
                    element.set("DefaultValue", value)

        for state in states:
            state.remove(state.find("DesignTimeValue"))
        max_z = ET.SubElement(dimensions, "MaxZ", DefaultValue="20")
        self.assertEqual(20, check_linear_xml(ET.tostring(root), axes))
        for value in ("-120.5", "140.5"):
            with self.subTest(max_z=value), self.assertRaises(ValueError):
                max_z.set("DefaultValue", value)
                check_linear_xml(ET.tostring(root), axes)
        max_z.set("DefaultValue", "20")
        for conflict in (ET.Element("MaxZ", DefaultValue="20"), ET.Element("SCType", ID="MaxZ")):
            dimensions.append(conflict)
            with self.assertRaisesRegex(ValueError, "MaxZ"):
                check_linear_xml(ET.tostring(root), axes)
            dimensions.remove(conflict)

    def test_refuse_external_xml_before_read(self):
        machine = "MM_" + "1" * 32
        with self.assertRaisesRegex(ValueError, "fresh XML path"):
            checked_xml(dict(id=machine, xmlPath=str(Path("other") / (machine + ".xml"))), Path("run"))
        with self.assertRaisesRegex(ValueError, "machine ID"):
            checked_xml(dict(id="../machine"), Path("run"))

    def test_empty_axis_is_pinned_but_not_required(self):
        chain = [dict(role="Base"), dict(role="X1", axis="X1"), dict(role="B", axis="B")]
        rows = [dict(parentId="AxisX1", status="EMPTY_AXIS", model="x"),
                dict(parentId="AxisB", status="ok", model="b")]
        files = [dict(path=p, sha256=v * 64) for p, v in (("x", "1"), ("b", "2"), ("id.xml", "3"))]
        case = dict(id="id", xmlPath="id.xml", images=rows, inventory=dict(files=files),
                    skeleton=dict(kinematicChains=dict(axial11=chain)))
        args = expected_handoff(case)
        self.assertEqual(["AxisB"], args["requiredBodies"])
        self.assertEqual([["Schema", "AxisX1"], ["Schema", "AxisX1", "AxisB"]],
                         [p["schemaPath"] for p in args["expectedImages"]])
        self.assertEqual("3" * 64, args["sourceSha256"])
        case["auditArguments"] = dict(args, path="foreign.xml")
        with self.assertRaisesRegex(ValueError, "Assembly audit arguments.path"):
            check_handoff(self.fail, case)
        rows[1]["status"] = "EMPTY_AXIS"
        case["auditArguments"] = None
        self.assertIsNone(check_handoff(self.fail, case))

    def control_audit(self):
        axes = control_assembly()["expectedAxes"]
        audit = dict(xmlAxisComparison=dict(matches=True, expectedCount=9, comparedCount=9,
                     comparedFields=27, kinematicsChecked=False, unitsChecked=False, differences=[], unresolved=[]),
                     swissHeads=[dict(angleDeg=a, effectiveDeg=a, initialDeg=45.25, designDeg=0,
                                      xmlAxisParameters=[dict(axis=row["axis"], status="ok", min=row["min"],
                                                              max=row["max"], initialValue=row["home"])
                                                         for row in axes]) for a in ANGLES])
        return axes, audit

    def test_design_angle_comes_from_requested_axis(self):
        axes, audit = self.control_audit()
        next(row for row in axes if row["axis"] == "B")["design"] = 12.5
        with self.assertRaisesRegex(ValueError, "designDeg"):
            check_audit_axes(audit, axes)
        for head in audit["swissHeads"]:
            head.update(designDeg=12.5, effectiveDeg=head["angleDeg"] - 12.5)
        check_audit_axes(audit, axes)
        audit["swissHeads"][0]["effectiveDeg"] = 12.5
        with self.assertRaisesRegex(ValueError, "effectiveDeg"):
            check_audit_axes(audit, axes)

    def test_numeric_match_cannot_override_disabled_control_axis(self):
        axes, audit = self.control_audit()
        check_audit_axes(audit, axes)
        for axis in ("X1", "Y2"):
            changed = deepcopy(audit)
            rows = changed["swissHeads"][-1]["xmlAxisParameters"]
            next(r for r in rows if r["axis"] == axis)["explicitlyDisabled"] = True
            with self.assertRaisesRegex(ValueError, "Disabled control axis " + axis):
                check_audit_axes(changed, axes)

    def test_pose_correspondence(self):
        ref = [dict(angleDeg=a, effectiveDeg=a, frame="X1", units="mm",
                    fixedBoundsMm=[[0, 0, 0], [1, 1, 1]], rotatingBoundsMm=[[2, 0, 0], [3, 1, 1]],
                    surfaceSeparation=dict(gapMm=1), holders=dict(lathe7=[1]*16, axial11=[2]*16))
               for a in ANGLES]
        check_poses(ref, deepcopy(ref))
        for changed in (ref[:-1], ref[::-1]):
            with self.assertRaises(ValueError):
                check_poses(ref, changed)
        for key in ("lathe7", "axial11"):
            changed = deepcopy(ref)
            changed[1]["holders"][key][7] += 0.01
            with self.assertRaisesRegex(ValueError, key):
                check_poses(ref, changed)
        changed = deepcopy(ref)
        changed[2]["surfaceSeparation"]["gapMm"] = 0
        with self.assertRaisesRegex(ValueError, "gapMm"):
            check_poses(ref, changed)


if __name__ == "__main__":
    unittest.main()
