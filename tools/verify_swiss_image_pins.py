"""Verify image hashes and schema paths over MCP stdio for saved Type A assemblies."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from verify_layout import compare
from verify_step_import_mcp import stdio_session
from verify_swiss_final_load import image_path, snapshot
from verify_swiss_manual_b_mcp import FIXTURES
from verify_swiss_osd_assembly import (check_axis_comparison, check_comparison, check_handoff,
                                       check_kinematic_chains, image_schema_paths, read_artifact)
from verify_swiss_osd_package import call, require


def verify(server, receipt):
    receipt_bytes = read_artifact(receipt)
    assembly = json.loads(receipt_bytes)
    reference = json.loads((FIXTURES / "type-a-final-home.json").read_text(encoding="utf-8"))
    pins = {role: row["sha256"] for role, row in reference["images"].items()}
    parent_pins = {"Schema" if role == "Base" else "Axis" + role: pin for role, pin in pins.items()}
    original = snapshot(assembly, receipt.parent, pins)
    check_axis_comparison(assembly, True, "assembly", 9)

    xml = read_artifact(Path(assembly["xmlPath"]))
    require(len(xml) == 10732 and b"<!" not in xml and b"CHFileName" not in xml, "Unexpected XML profile")
    links = list(ET.fromstring(xml).iter("ImageFile"))
    compare(sorted(image_path(role) for role in pins),
            sorted(link.attrib["DefaultValue"].replace("\\", "/") for link in links), "XML images")
    chains = assembly["skeleton"]["kinematicChains"]
    check_kinematic_chains(xml, chains, include_y2=True)
    schema_paths = image_schema_paths(chains)
    compare(set(parent_pins), set(schema_paths), "Image parents derived from kinematic chains")

    rows = assembly["images"] + assembly["spindleImages"] + assembly["nodeImages"]
    expected_images = [dict(parentId=row["parentId"], sha256=row["sha256"]) for row in rows]
    compare(10, len(expected_images), "Receipt image count")
    compare(parent_pins, {row["parentId"]: row["sha256"] for row in expected_images}, "Receipt image pins")
    required_bodies = [row["parentId"] for row in expected_images]
    scoped_images = [dict(row, schemaPath=schema_paths[row["parentId"]], schemaIndex=0) for row in expected_images]
    wrong_path = ["AxisY2" if component == "AxisY1" else component for component in schema_paths["AxisB"]]
    wrong_path_images = [dict(row, schemaPath=wrong_path) if row["parentId"] == "AxisB" else row
                         for row in scoped_images]
    inputs = dict(path=assembly["xmlPath"], sourceSha256=original["xmlSha256"], requiredBodies=required_bodies)
    changed_pins = {"AxisX1": parent_pins["AxisB"], "AxisB": parent_pins["AxisX1"]}
    wrong_images = [dict(parentId=parent, sha256=changed_pins.get(parent, parent_pins[parent]))
                    for parent in required_bodies]
    differences = [
        dict(parentId=parent, status="sha256_mismatch", expectedSha256=changed_pins[parent],
             actualSha256=parent_pins[parent])
        for parent in required_bodies if parent in changed_pins
    ]

    with TemporaryDirectory(prefix="swiss-image-pins-") as temp, stdio_session(server, temp, temp, temp) as send:
        positive = call(send, "audit_machine_files", **inputs, expectedImages=expected_images)
        negative = call(send, "audit_machine_files", **inputs, expectedImages=wrong_images)
        scoped = check_handoff(send, assembly, legacy=True)
        path_negative = call(send, "audit_machine_files", **inputs, expectedImages=wrong_path_images)

    check_comparison(positive, [], "Matching image pins")
    check_comparison(negative, differences, "Mismatched image pins")
    check_comparison(scoped, [], "Matching schema paths")
    check_comparison(path_negative, [
        dict(parentId="AxisB", status="schema_path_mismatch", expectedSha256=parent_pins["AxisB"],
             actualSha256=parent_pins["AxisB"])
    ], "Mismatched schema path")
    expected_links = {parent: (0, path) for parent, path in schema_paths.items()}
    for label, audit in (("matching", positive), ("mismatched hashes", negative),
                         ("scoped", scoped), ("mismatched path", path_negative)):
        compare("mm.machine-files/1", audit["schema"], label)
        compare(original["xmlSha256"], audit["sourceSha256"], label)
        compare(10, audit["linkCount"], label)
        compare(10, len(audit["links"]), label)
        compare(expected_links, {link["parentId"]: (link["schemaIndex"], link["schemaPath"])
                                 for link in audit["links"]}, f"{label} link schema paths")
        compare(6832, audit["uniqueBytes"], label)
        compare(False, audit["complete"], label)
        compare([dict(id=parent, status="ch_required", linkCount=1) for parent in required_bodies],
                audit["requiredBodies"], label)
        require("swissHead" not in audit, f"{label}: unexpected Swiss head analysis")

    require(read_artifact(receipt) == receipt_bytes, "Changed receipt")
    require(snapshot(assembly, receipt.parent, pins) == original, "Changed package")
    return dict(editorVersion=assembly["editorVersion"], positive=positive["imageComparison"],
                negative=negative["imageComparison"], scoped=scoped["imageComparison"],
                pathNegative=path_negative["imageComparison"], schemaPaths=schema_paths,
                schemaIndex=0, wrongAxisBPath=wrong_path, complete=positive["complete"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("receipts", type=Path, nargs="+", metavar="receipt",
                        help="swiss-osd-assembly.json from a saved y2-release")
    args = parser.parse_args()
    server = args.server.resolve(strict=True)
    results = [verify(server, receipt.resolve(strict=True)) for receipt in args.receipts]
    print(json.dumps(results[0] if len(results) == 1 else results, separators=(",", ":")))
