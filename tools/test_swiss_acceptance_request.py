"""Synthetic acceptance requests only. No server, machine files or native generators."""
from copy import deepcopy
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import verify_swiss_split_ch as v


CONTRACTS = Path(__file__).resolve().parents[1] / "contracts" / "swiss"


def read_contract(name):
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def sample_arguments(directory):
    control = read_contract("type-a-control/assemble.json")
    arguments = read_contract("type-a-split-head.json")
    arguments.update(read_contract("type-a-split-travel.json"))
    arguments.update(
        path=str(directory / "assembly.mm.json"),
        expectedAxes=control["expectedAxes"],
        generateCh=True,
        toolChangeMm=dict(x1=0, z1=-100, z2=0),
    )
    for key, name_field in (("spindleImages", "axis"), ("nodeImages", "role")):
        arguments[key] = control[key]
        for image in arguments[key]:
            image["path"] = str(directory / (image[name_field] + ".osd"))
    limits_by_axis = {limits["role"]: limits for limits in arguments["linearLimitsMm"]}
    for axis in arguments["expectedAxes"]:
        if axis["role"] in limits_by_axis:
            limits = limits_by_axis[axis["role"]]
            axis.update(min=limits["min"], max=limits["max"])
    return arguments


def axis_row(arguments, role, key="expectedAxes"):
    return next(row for row in arguments[key] if row["role"] == role)


class AcceptanceRequestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path("swiss-acceptance-request-test")
        self.directory = self.tmp / "sample"
        self.arguments = sample_arguments(self.directory)

    def prepare(self, arguments):
        reply = dict(
            schema="mm.swiss-control-example/1",
            directory=str(self.directory),
            manifestSha256=self.arguments["manifestSha256"],
            assemblyArguments=arguments,
            **v.ASSEMBLY_FLAGS,
        )
        response = {"content": [{"type": "text", "text": json.dumps(reply)}]}
        send = Mock(side_effect=[response])
        with patch.object(v, "artifact_directory", return_value=self.directory):
            try:
                return v.prepare_acceptance(send, self.tmp)
            finally:
                send.assert_called_once_with(
                    "tools/call",
                    dict(name="prepare_swiss_control_example",
                         arguments=dict(splitHead=True, acceptanceSetup=True)),
                )

    def test_returns_assembly_arguments_unchanged(self):
        self.assertEqual(self.prepare(self.arguments), self.arguments)

    def test_rejects_modified_assembly_arguments(self):
        shifted_limits = deepcopy(self.arguments)
        for key in ("expectedAxes", "linearLimitsMm"):
            x1 = axis_row(shifted_limits, "X1", key)
            x1.update(min=x1["min"] + 1, max=x1["max"] + 1)

        changed_home = deepcopy(self.arguments)
        axis_row(changed_home, "B")["home"] += 1

        changed_setup = deepcopy(self.arguments)
        changed_setup["setup"]["holderPositionsMm"]["lathe7"][0] += 1

        changed_tool_change = deepcopy(self.arguments)
        changed_tool_change["toolChangeMm"]["z1"] += 1

        missing_y2 = deepcopy(self.arguments)
        missing_y2["expectedAxes"].remove(axis_row(missing_y2, "Y2"))

        changed_image = deepcopy(self.arguments)
        changed_image["spindleImages"][0]["path"] = str(self.tmp / "C1.osd")

        for case, arguments in (
            ("consistent shifted limits", shifted_limits),
            ("B home", changed_home),
            ("setup", changed_setup),
            ("CH disabled", dict(self.arguments, generateCh=False)),
            ("numeric CH switch", dict(self.arguments, generateCh=1)),
            ("missing request", None),
            ("tool change", changed_tool_change),
            ("missing Y2", missing_y2),
            ("spindle image outside the sample", changed_image),
        ):
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.prepare(arguments)


if __name__ == "__main__":
    unittest.main()
