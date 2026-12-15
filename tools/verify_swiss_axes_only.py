"""Cross-check the optional swissAxesOnly audit on synthetic Type A XML via stdio."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from verify_exchange import stdio_session
from verify_layout import compare
from verify_swiss_osd_package import call, require
from verify_swiss_split_machine import FIXTURES, with_linear_limits


def document(axes, partial):
    root = ET.Element("SCCollection")
    machine = ET.SubElement(root, "SCType", Type="SwissLathe2ChannelTemplate", Enabled="True")
    dimensions = ET.SubElement(machine, "MachineDimensions")
    ET.SubElement(ET.SubElement(dimensions, "BAxis"), "Enabled", DefaultValue="False")
    ET.SubElement(dimensions, "Y2Axis", DefaultValue="False" if partial else "True")
    state = ET.SubElement(machine, "MachineStateParameters")
    for row in axes:
        axis = row["axis"]
        block = ET.SubElement(state, f"Axis{axis}Pos")
        if partial and axis == "Y2":
            continue
        low, high, home = row["min"], row["max"], row["home"]
        if partial and axis == "X2":
            low, high = high, low
        ET.SubElement(block, "Min", DefaultValue=str(low))
        ET.SubElement(block, "Max", DefaultValue=str(high))
        if not partial or axis not in ("X1", "Y1", "X2"):
            ET.SubElement(block, "InitialValue", DefaultValue=str(21 if partial and axis == "Z2" else home))
    # A missing X1 image must not prevent reading the axes or silently pass the file audit.
    schema = ET.SubElement(machine, "Schema")
    ET.SubElement(ET.SubElement(schema, "AxisX1"), "ImageFile", DefaultValue="missing.osd")
    return ET.tostring(root, encoding="utf-8")


def verify(send, folder):
    fixture = json.loads((FIXTURES / "type-a-control" / "assemble.json").read_bytes())
    axes = with_linear_limits(fixture)["expectedAxes"]

    def audit(name, data, expected):
        path = folder / name
        with path.open("xb") as stream:
            stream.write(data)
        reply = call(send, "audit_machine_files", path=str(path), sourceSha256=sha256(data).hexdigest(),
                     requiredBodies=["AxisX1"], swissAxesOnly=True, expectedAxes=expected)
        require(reply["complete"] is False and "swissHead" not in reply and "swissHeads" not in reply,
                "Unexpected file or head result")
        rows = {r["axis"]: r for r in reply["xmlAxisParameters"]}
        compare(9, len(reply["xmlAxisParameters"]), name)
        compare(sorted(row["axis"] for row in axes), sorted(rows), name)
        compare(True, rows["B"]["explicitlyDisabled"], name)
        return rows, reply["xmlAxisComparison"]

    rows, full = audit("explicit.xml", document(axes, False), axes)
    flags = dict(kinematicsChecked=False, unitsChecked=False)
    compare(dict(matches=True, expectedCount=9, comparedCount=9, comparedFields=27,
                 differences=[], unresolved=[], **flags), full, "explicit")
    for axis, row in rows.items():
        compare("ok", row["status"], axis)

    # Keep X1 limits only. Request Home for Y1 and a range check for X2.
    expected = {r["axis"]: r.copy() for r in axes if r["connection"] == "Linear"}
    del expected["X1"]["home"], expected["X2"]["home"]
    expected["X1"]["limitsEnabled"] = False
    expected["Y1"]["min"] = -63
    rows, mixed = audit("mixed.xml", document(axes, True), list(expected.values()))
    for axis in ("X1", "Y1", "X2"):
        compare(("limits_only", None), (rows[axis]["status"], rows[axis]["initialValue"]), axis)
    compare(True, rows["X2"]["reversedLimits"], "X2")
    compare(True, rows["Y2"]["explicitlyDisabled"], "Y2")
    differences = [
        dict(axis="Y1", field="min", expected=-63, actual=-64),
        dict(axis="X2", field="min", expected=-25, actual=50.125),
        dict(axis="X2", field="max", expected=50.125, actual=-25),
        dict(axis="Z2", field="home", expected=0, actual=21),
        dict(axis="Z2", field="initialAboveMax", expected=20, actual=21),
    ]
    unresolved = [dict(axis="Y1", status="limits_only"), dict(axis="X2", status="limits_only"),
                  dict(axis="Y2", status="incomplete")]
    compare(dict(matches=False, expectedCount=6, comparedCount=3, comparedFields=12,
                 differences=differences, unresolved=unresolved, **flags), mixed, "mixed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="MachineMakerMcp.dll with swissAxesOnly")
    options = parser.parse_args()
    with TemporaryDirectory(prefix="swiss-axes-") as tmp, stdio_session(options.server.resolve(strict=True)) as send:
        verify(send, Path(tmp).resolve())
    print("OK: 27 explicit fields and 12 mixed fields, 5 differences, 3 unresolved axes")
