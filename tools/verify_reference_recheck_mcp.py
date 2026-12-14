"""Verify read-only check_milling_reference against synthetic and SHA-pinned controls over stdio."""
import argparse
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load, stdio_session
from verify_reference_recheck import (TEMPLATE, UNSUPPORTED, XML, axis_y, compare_axis_y,
                                      operation, pinned_axis_y, synthetic, verify as controls)

TOOL = "check_milling_reference"
UNCHECKED = ("geometryChecked", "integrityChecked", "editorVerified", "camVerified", "motionChecked", "chChecked")


def check_report(report, expected, digest):
    if (report["schema"] != "mm.milling-reference/1" or report["template"] != TEMPLATE
            or report["xmlSha256"] != digest or any(report[k] is not False for k in UNCHECKED)
            or report["units"] != expected["units"] or report["toleranceMm"] != expected["toleranceMm"]
            or report["matches"] is not expected["matches"]
            or not isinstance(report["componentMatches"], list)
            or any(a is not b for a, b in zip(report["componentMatches"], expected["componentMatches"], strict=True))):
        raise ValueError("Unexpected static reference result")
    for key in ("expected", "actual", "delta"):
        values = report[key]
        if (not isinstance(values, list) or not all(type(v) in (float, int) and isfinite(v) for v in values)
                or values != expected[key]):
            raise ValueError(f"Different AxisY vector: {key}")


def check_draft(call, xml, sample):
    """Run only on a fresh output already verified by verify_reference_draft.verify_output."""
    before = snapshot(xml.parent)
    raw = xml.read_bytes()
    if len(before) != 10 or before[xml.name] != sha256(raw).hexdigest():
        raise ValueError("Unexpected reference draft files")
    actual = axis_y(ET.fromstring(raw))
    if actual != tuple(sample["workpieceBase"]):
        raise ValueError("Draft differs from original points")
    original = sample["referencePoints"]
    table = original["tableCenter"].copy()
    table[1] += 1
    for ref, flags in ((original, [True, True, True]), (dict(original, tableCenter=table), [True, False, True])):
        expected = compare_axis_y(ref, actual)
        if expected["componentMatches"] != flags or expected["matches"] is not all(flags):
            raise ValueError("Unexpected fixture")
        report = call(TOOL, dict(path=str(xml), referencePoints=ref))
        check_report(report, expected, before[xml.name])
        if snapshot(xml.parent) != before:
            raise ValueError("Read-only call changed draft files")
    print(sample["comment"], "AxisY exact, matches=false for changed Y, 10 files unchanged")


def synthetic_bytes(values, invalid=None):
    tree, (_, y, _, z, _, _, tool) = synthetic()
    if any(values):
        matrix = ET.SubElement(y, "Matrix")
        for i, value in enumerate(values):
            operation(matrix, f"T{i+1}", "TTranslate" + "XYZ"[i], str(value))
        if invalid == "duplicate":
            operation(matrix, "T4")
    if invalid == "rotation":
        operation(ET.SubElement(tool, "Matrix"), kind="TRotateZ")
    if invalid == "ambiguous":
        ET.SubElement(z, "SCType", ID="AxisY", Type="TMachineAxis")
    if invalid == "shadow":
        ET.SubElement(z, "SCType", ID="GenericMachine_Template", Type="String", DefaultValue=TEMPLATE)
    if invalid:
        try:
            axis_y(tree)
        except ValueError as exc:
            if str(exc) != UNSUPPORTED:
                raise
        else:
            raise ValueError("Incorrect negative control")
    elif axis_y(tree) != tuple(values):
        raise ValueError("Synthetic matrix differs from the numeric control")
    return ET.tostring(tree, encoding="utf-8")


def verify(server, installation):
    reports = controls()
    cases = load(EXAMPLE / "reference-recheck.json")["cases"]
    pinned = XML.read_bytes()
    pinned_axis_y(pinned)
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=60) as send:
        root = Path(temp).resolve()
        spec, = [tool for tool in send("tools/list", {})["tools"] if tool["name"] == TOOL]
        schema = spec["inputSchema"]
        if (spec["annotations"]["readOnlyHint"] is not True or set(schema["required"]) != {"path", "referencePoints"}
                or set(schema["properties"]) != {"path", "referencePoints"}):
            raise ValueError("Unexpected MCP tool declaration")

        def run(path, case, error=None):
            before = snapshot(root)
            args = dict(path=str(path), referencePoints=case["referencePoints"])
            result = send("tools/call", dict(name=TOOL, arguments=args))
            if snapshot(root) != before:
                raise ValueError("Changed inputs or unexpected output")
            text = result["content"][0]["text"]
            if error and result.get("isError") and text.rsplit(": ", 1)[-1] == error:
                return
            if error or result.get("isError"):
                raise ValueError(f"Expected {error}, got {text[:160]}")
            check_report(json.loads(text), reports[case["id"]], before[path.name])

        first = cases[0]
        for case in cases:
            path = root / (case["id"] + ".xml")
            path.write_bytes(pinned if case is first else synthetic_bytes(case["actual"]))
            run(path, case)
        for failure in ("duplicate", "rotation", "ambiguous", "shadow"):
            path = root / (failure + ".xml")
            path.write_bytes(synthetic_bytes(first["actual"], failure))
            run(path, first, UNSUPPORTED)
        bad = root / "bad.xml"
        bad.write_bytes(b"<!DOCTYPE x><x/>")
        run(bad, first, "REFERENCE_XML_FORMAT")
        run(bad, dict(referencePoints=dict(first["referencePoints"], units="inch")), "REFERENCE_FORMAT")
        run(root / "missing.xml", first, "REFERENCE_XML_NOT_FOUND")
        os.link(bad, root / "alias.xml")
        run(bad, first, "REFERENCE_XML_PATH")
        run(root / (first["id"] + ".xml"), first)
        print(f"{len(cases)} reference cases, 8 failures and recovery, no file changes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path, nargs="?")
    args = parser.parse_args()
    verify(args.server.resolve(strict=True), args.installation.resolve(strict=True) if args.installation else None)
