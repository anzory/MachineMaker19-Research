"""Verify the X1 holder matrices on full synthetic Swiss assembly receipts."""

import argparse
import json
import math
from pathlib import Path

from verify_layout import compare
from verify_step_import_mcp import stdio_session
from verify_swiss_manual_b_mcp import check_matrix, check_number
from verify_swiss_osd_assembly import check_comparison
from verify_swiss_osd_package import call, require


CENTER = (12.5, -25.25, 37.75)
DESIGN = 12.5
INITIAL = 45.25
ANGLES = (DESIGN, INITIAL, 90)
PARENTS = {"Schema", "AxisX1", "AxisX2", "AxisY1", "AxisY2", "AxisZ1", "AxisZ2",
           "AxisC1", "AxisC2", "AxisB"}
LATHE = [
    0, 0, 1, 3,
    -1, 0, 0, -1,
    0, -1, 0, -2,
    0, 0, 0, 1,
]


def expected_axial(angle, design=DESIGN):
    theta = math.radians(angle - design)
    c, s = math.cos(theta), math.sin(theta)
    x, y, z = CENTER
    # Rotate the neutral holder basis and the center-relative origin (-2, -1, -3).
    return [
        0, -1, 0, x - 2,
        -c, 0, s, y - c + 3 * s,
        -s, 0, -c, z - s - 3 * c,
        0, 0, 0, 1,
    ]


def read_receipt(receipt):
    require(receipt.name == "swiss-osd-assembly.json", f"{receipt}: expected an assembly receipt")
    raw = receipt.read_bytes()
    assembly = json.loads(raw)
    compare("mm.swiss-osd-assembly/1", assembly["schema"])
    compare(True, assembly["temporary"])
    compare(True, assembly["axisComparison"]["matches"])
    compare(9, assembly["axisComparison"]["actualCount"])
    inputs = assembly["auditArguments"]
    require(isinstance(inputs, dict) and "swissHeadDeg" not in inputs, f"{receipt}: invalid auditArguments")
    xml = Path(inputs["path"])
    require(xml.is_absolute() and xml.parent == Path(assembly["directory"])
            and xml.is_relative_to(receipt.parent) and xml.suffix == ".xml"
            and str(xml) == assembly["xmlPath"], f"{receipt}: unexpected XML path")
    pins = {row["parentId"]: row["sha256"] for row in inputs["expectedImages"]}
    compare(10, len(inputs["expectedImages"]), f"{receipt} OSD pin count")
    compare(PARENTS, set(pins), f"{receipt} image parents")
    compare(sorted(PARENTS), sorted(inputs["requiredBodies"]), f"{receipt} required bodies")
    return raw, inputs, pins


def verify(send, receipt, raw, inputs, pins):
    tool = "audit_machine_files"
    audit = call(send, tool, **inputs)
    require("swissHead" not in audit, f"{receipt}: unexpected Swiss head in baseline audit")
    compare("mm.machine-files/1", audit["schema"])
    compare(inputs["sourceSha256"], audit["sourceSha256"])
    compare(10, audit["linkCount"])
    check_comparison(audit, [], f"{receipt} image pins")
    compare([dict(id=parent, status="ch_required", linkCount=1) for parent in inputs["requiredBodies"]],
            audit["requiredBodies"], f"{receipt} required bodies")
    for flag in ("complete", "branchActivityChecked", "shapeMatchChecked", "motionChecked", "collisionsChecked"):
        compare(False, audit[flag], flag)
    compare(sorted(pins), sorted(row["parentId"] for row in audit["links"]))
    for row in audit["links"]:
        parent = row["parentId"]
        compare("ok", row["osd"]["status"], parent)
        compare(pins[parent], row["osd"]["sha256"], parent)
        compare("unassigned", row["ch"]["status"], parent)

    summaries = []
    for angle in ANGLES:
        label = f"{receipt} at {angle:g} degrees"
        result = call(send, tool, **inputs, swissHeadDeg=angle)
        head = result.pop("swissHead")
        compare(audit, result, label)
        compare("X1", head["frame"], label)
        compare("mm", head["units"], label)
        for field, value in (("initialDeg", INITIAL), ("designDeg", DESIGN),
                             ("angleDeg", angle), ("effectiveDeg", angle - DESIGN)):
            check_number(head[field], value, f"{label}.{field}")
        for value, expected in zip(head["centerInX1Mm"], CENTER, strict=True):
            check_number(value, expected, f"{label}.centerInX1Mm")
        holders = head["holders"]
        compare(["axial11", "lathe7"], sorted(holders), label)
        check_matrix(holders["lathe7"], LATHE, f"{label}.lathe7")
        check_matrix(holders["axial11"], expected_axial(angle), f"{label}.axial11")
        origins = ["(" + ", ".join(f"{value:.9g}" for value in matrix[3:12:4]) + ")"
                   for matrix in (holders["lathe7"], holders["axial11"])]
        summaries.append(f"{angle:g} deg lathe7={origins[0]} axial11={origins[1]}")
    require(receipt.read_bytes() == raw, f"{receipt}: receipt changed during the audit")
    print(f"{receipt}  |  " + "  |  ".join(summaries))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serverDll", type=Path, help="Path to MachineMakerMcp.dll")
    parser.add_argument("scratch", type=Path, help="New directory for the MCP session")
    parser.add_argument("receipt", type=Path, nargs="+", help="Paths to synthetic swiss-osd-assembly.json receipts")
    args = parser.parse_args()
    receipts = [path.resolve(strict=True) for path in args.receipt]
    if len(set(receipts)) != len(receipts):
        parser.error("provide distinct synthetic assembly receipts")
    inputs = [read_receipt(receipt) for receipt in receipts]
    scratch = args.scratch.resolve()
    scratch.mkdir()
    server = args.serverDll.resolve(strict=True)
    with stdio_session(server, scratch, scratch, scratch) as send:
        for receipt, data in zip(receipts, inputs, strict=True):
            verify(send, receipt, *data)


if __name__ == "__main__":
    main()
