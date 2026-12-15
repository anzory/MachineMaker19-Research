"""Verify XML axis parameters in a saved synthetic Swiss Type A control audit."""

import argparse
import json
from pathlib import Path

from verify_layout import compare
from verify_step_import_mcp import stdio_session
from verify_swiss_control_machine import HOME, axes
from verify_swiss_manual_b_mcp import FIXTURES
from verify_swiss_osd_assembly import artifact_directory, digest, read_artifact
from verify_swiss_osd_package import call, require


AXIS_ORDER = ("X1", "Y1", "Z1", "C1", "X2", "Y2", "Z2", "C2", "B")
ANGLE = 90
PARAMETER_FIELDS = {"axis", "status", "min", "max", "initialValue"}


def check_pins(pins):
    for path, pin in pins.items():
        compare(pin, digest(read_artifact(path)), path.name)


def check_parameters(head, chains):
    angle = head["angleDeg"]
    require(type(angle) in (int, float) and angle == ANGLE, "Unexpected head angle")
    rows = head["xmlAxisParameters"]
    require(isinstance(rows, list) and len(rows) == len(AXIS_ORDER), "Expected nine axis parameters")
    for axis, row in zip(AXIS_ORDER, rows, strict=True):
        require(isinstance(row, dict), f"{axis}: expected an axis parameter record")
        compare(PARAMETER_FIELDS, set(row), f"{axis} fields")
        compare(axis, row["axis"], "XML parameter axis order")
        compare("ok", row["status"], f"{axis} status")
    parameters = {row["axis"]: row for row in rows}
    expected_axes = {row["axis"]: row for row in axes()}
    compare(set(AXIS_ORDER), set(expected_axes), "Synthetic reference axes")

    def check_values(axis, expected, label):
        for field, key in (("min", "min"), ("max", "max"), ("initialValue", "home")):
            value = parameters[axis][field]
            require(type(value) in (int, float) and value == expected[key],
                    f"{label} {axis} {field}: expected {expected[key]}, got {value!r}")

    for axis, expected in expected_axes.items():
        check_values(axis, expected, "Synthetic reference")
    chain_axes = set()
    for name, chain in chains.items():
        for node in chain:
            axis = node["axis"]
            if axis is not None:
                require(axis in parameters, f"{name}: unexpected axis {axis!r}")
                check_values(axis, node["joint"], name)
                chain_axes.add(axis)
    compare(set(AXIS_ORDER), chain_axes, "Kinematic chain axes")
    compare(HOME, parameters["B"]["initialValue"], "B initial value")
    return rows


def check_comparisons(send, arguments, audit):
    comparison_key = "xmlAxisComparison"
    require(comparison_key not in audit, "Unexpected XML axis comparison without expectedAxes")
    expected_axes = axes()
    without_home = [{key: value for key, value in row.items() if key != "home"} for row in expected_axes]
    changes = {"X2": {"max": 999}, "C2": {"min": -170}, "B": {"home": 90}}
    mismatched_axes = [row | changes.get(row["axis"], {}) for row in expected_axes]
    differences = [dict(axis=row["axis"], field=field, expected=changed[field], actual=row[field])
                   for row, changed in zip(expected_axes, mismatched_axes, strict=True)
                   for field in ("min", "max", "home") if row[field] != changed[field]]

    comparisons = {}
    for label, request_axes, field_count, expected_differences in (
        ("matching", expected_axes, 27, []),
        ("withoutHome", without_home, 18, []),
        ("mismatched", mismatched_axes, 27, differences),
    ):
        result = call(send, "audit_machine_files", **arguments, swissHeadDeg=ANGLE, expectedAxes=request_axes)
        comparison = result[comparison_key]
        compare(audit, {key: value for key, value in result.items() if key != comparison_key},
                f"{label} audit fields")
        compare(dict(matches=not expected_differences, expectedCount=len(AXIS_ORDER),
                     comparedCount=len(AXIS_ORDER), comparedFields=field_count,
                     kinematicsChecked=False, unitsChecked=False, differences=expected_differences,
                     unresolved=[]), comparison, label)
        comparisons[label] = comparison
    return comparisons


def verify(server, root, scratch):
    reference = json.loads((FIXTURES / "type-a-control.json").read_text(encoding="utf-8"))
    assembly = json.loads(read_artifact(root / "swiss-osd-assembly.json"))
    compare(reference["manifestSha256"], assembly["manifestSha256"], "Synthetic manifest")
    directory = artifact_directory(assembly, root / "temp")
    arguments = assembly["auditArguments"]
    xml = Path(arguments["path"])
    require(xml.parent == directory and xml.name == assembly["id"] + ".xml", "Unexpected control XML")
    compare(str(xml), assembly["xmlPath"], "Saved XML path")
    compare(assembly["skeleton"]["xmlSha256"], arguments["sourceSha256"], "Saved XML pin")
    pins = {directory / item["path"]: item["sha256"] for item in reference["images"]}
    compare(sorted(pins.values()), sorted(row["sha256"] for row in arguments["expectedImages"]),
            "Audit image pins")
    pins[xml] = arguments["sourceSha256"]
    check_pins(pins)
    scratch.mkdir()
    try:
        with stdio_session(server, scratch / "absent", scratch, scratch) as send:
            audit = call(send, "audit_machine_files", **arguments, swissHeadDeg=ANGLE)
            comparisons = check_comparisons(send, arguments, audit)
        compare(reference["imageComparison"], audit["imageComparison"], "Audited images")
        rows = check_parameters(audit["swissHead"], assembly["skeleton"]["kinematicChains"])
    finally:
        check_pins(pins)

    report = dict(manifestSha256=reference["manifestSha256"], angleDeg=ANGLE, xmlAxisParameters=rows,
                  xmlAxisComparisons=comparisons)
    with (scratch / "parameter-checks.json").open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2)
        file.write("\n")
    return dict(angleDeg=ANGLE, axesChecked=len(rows), bInitialValue=HOME)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serverDll", type=Path)
    parser.add_argument("savedControl", type=Path, help="Existing verify_swiss_control_machine.py output")
    parser.add_argument("newScratch", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.serverDll.resolve(strict=True), args.savedControl.resolve(strict=True),
                            args.newScratch.resolve())))
