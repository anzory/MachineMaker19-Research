"""Replay SINO preview replies without opening XML or starting an MCP server."""

from copy import deepcopy
import json
import unittest
from pathlib import Path

import verify_equipment_mcp as v


FIXTURE = Path("fixture.xml")
SOURCE_SHA256 = "ac60782147f4b4b27e1be7a6bc6e314e48aa7eae9cc99cdc0375f04d0a5dfd71"
MODULE = "BaseMachineEquipment2"
TABLE = "Schema/AxisY/AxisX/SimpleWorkpieceWrapper0/Workpiece0"
ROTARY = (
    "Schema/AxisY/AxisX/ConnectorBlock1/CNC320R_2_SelectorBlock/"
    "BaseMachineEquipment2/AxisA1/SimpleWorkpieceWrapper/Workpiece"
)

TABLE_MATRIX = [
    1, 0, 0, -80,
    0, 1, 0, -110,
    0, 0, 1, -777,
    0, 0, 0, 1,
]
ROTARY_MATRIX = [
    1, 0, 0, 360,
    0, 0.7986355100472928, -0.6018150231520483, -110,
    0, 0.6018150231520483, 0.7986355100472928, -567,
    0, 0, 0, 1,
]
TABLE_POINT = [-70, -80, -737]
ROTARY_POINT = [370, -110.11353562466314, -517.0001289035469]
FIXED_EMPTY = (TABLE, "Base0", None)
FIXED_ATTACHED = (TABLE, MODULE, 37)
ROTARY_DEFAULT = (ROTARY, None, 37)
ROTARY_INACTIVE = (ROTARY, "Base0", None)
AXIS_INACTIVE = (TABLE, "Base0", 37)
POSES = {
    FIXED_EMPTY: (TABLE_MATRIX, TABLE_POINT),
    FIXED_ATTACHED: (TABLE_MATRIX, TABLE_POINT),
    ROTARY_DEFAULT: (ROTARY_MATRIX, ROTARY_POINT),
}
ERRORS = {
    ROTARY_INACTIVE: "EQUIPMENT_OUTPUT_INACTIVE",
    AXIS_INACTIVE: "EQUIPMENT_AXIS_INACTIVE",
}


class EquipmentPreviewTests(unittest.TestCase):
    def replay(self, changed_case=None, change=None):
        requests = []

        def send(method, params):
            self.assertEqual(method, "tools/call")
            self.assertEqual(params["name"], "preview_milling_equipment")
            args = params["arguments"]
            output, branch, angle = (
                args["outputPath"], args.get("activeNode"), args["axes"].get("aDeg")
            )
            case = (output, branch, angle)
            self.assertIn(case, POSES.keys() | ERRORS.keys())
            expected_axes = {"xMm": -500, "yMm": -200}
            if angle is not None:
                expected_axes["aDeg"] = angle
            expected_args = dict(
                path=str(FIXTURE), sourceSha256=SOURCE_SHA256, outputPath=output,
                pointMm=[10, 30, 40], axes=expected_axes,
            )
            if branch is not None:
                expected_args["activeNode"] = branch
            self.assertEqual(args, expected_args)
            requests.append(case)

            if case in ERRORS:
                payload = ERRORS[case] if case != changed_case else change(ERRORS[case])
                is_error = True
            else:
                matrix, point = POSES[case]
                result = dict(
                    schema="mm.milling-equipment-preview/1", sourceSha256=SOURCE_SHA256,
                    frame="Base", units="mm", activeNode=branch or MODULE, outputPath=output,
                    axes=dict(xMm=-500, yMm=-200, aDeg=angle), matrix=list(matrix),
                    pointMm=[10, 30, 40], pointInBaseMm=list(point),
                    machineCoreRun=False, camVerified=False, motionChecked=False, chChecked=False,
                )
                if case == changed_case:
                    change(result)
                payload = json.dumps(result)
                is_error = False
            return {"content": [{"type": "text", "text": payload}], "isError": is_error}

        v.check_sino_preview(send, FIXTURE)
        self.assertCountEqual(requests, POSES.keys() | ERRORS.keys())

    def test_accepts_expected_preview_replies(self):
        self.replay()

    def test_detached_branch_excludes_rotary_output(self):
        for expected, empty in ((v.EXPECTED, "Base0"), (v.BENCH_EXPECTED, "Empty")):
            with self.subTest(empty=empty):
                snapshot = deepcopy(expected)
                detached, module = snapshot["branches"]
                self.assertEqual(detached["id"], empty)
                self.assertEqual(detached["outputPaths"], [snapshot["outputs"][0]["path"]])
                self.assertEqual(module["outputPaths"], [item["path"] for item in snapshot["outputs"]])
                detached["outputPaths"].append(module["outputPaths"][1])
                with self.assertRaises(ValueError):
                    v.check_value(snapshot, expected, empty)

    def test_rejects_altered_preview_replies(self):
        def flip_rotation(result):
            result["matrix"][6] = 0.6018150231520483
            result["matrix"][9] = -0.6018150231520483

        def double_transform_data(result):
            matrix = result["matrix"]
            matrix[3] -= 40
            matrix[7] -= 410
            matrix[11] -= 567

        for label, case, change in (
            ("rotation sign", ROTARY_DEFAULT, flip_rotation),
            ("local point", ROTARY_DEFAULT, lambda result: result.update(pointInBaseMm=[10, 30, 40])),
            ("CAM verification", FIXED_ATTACHED, lambda result: result.update(camVerified=True)),
            ("duplicate offset", ROTARY_DEFAULT, double_transform_data),
            ("wrong code", ROTARY_INACTIVE, lambda _: ERRORS[AXIS_INACTIVE]),
            ("inactive angle", FIXED_EMPTY, lambda result: result["axes"].update(aDeg=0)),
        ):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.replay(case, change)


if __name__ == "__main__":
    unittest.main()
