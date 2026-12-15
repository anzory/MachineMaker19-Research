"""Read the saved synthetic Swiss cubes and verify first contact, without a native host."""
import argparse
import json
from math import atan, cos, degrees, radians, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from swiss_cube_sat import check_contact
from verify_layout import compare
from verify_step_import_mcp import stdio_session
from verify_swiss_final_load import image_path, snapshot
from verify_swiss_manual_b_mcp import CENTER, FIXTURES, check_number
from verify_swiss_osd_assembly import check_axis_comparison, check_fields, read_artifact
from verify_swiss_osd_package import PARENTS, call, check_vector, require


MANIFEST = "6aab326b9678d1b28e798e4aff6c4291ec291fd8377460e397ffa5df003074cd"
CUBES = {
    "X1": "e897bb7fc74e1a908b1201f27e7ab7bb4e398b0852040d711df64ce4e87fce94",
    "B": "343c66fcaceacd5659ea1a167335bcaff40ad1c5b27cfb89c51ee84240af91d6",
}


def verify(server, receipt):
    assembly = json.loads(read_artifact(receipt))
    reference = json.loads((FIXTURES / "type-a-final-home.json").read_text(encoding="utf-8"))
    pins = {role: row["sha256"] for role, row in reference["images"].items()} | CUBES
    original = snapshot(assembly, receipt.parent, pins, manifest=MANIFEST)
    check_axis_comparison(assembly, True, "assembly", 9)
    xml = read_artifact(Path(assembly["xmlPath"]))
    require(len(xml) == 10679 and b"<!" not in xml and b"CHFileName" not in xml, "Unexpected XML profile")
    compare(sorted(image_path(role) for role in pins),
            sorted(node.attrib["DefaultValue"].replace("\\", "/") for node in ET.fromstring(xml).iter("ImageFile")),
            "XML images")
    ids = {"Schema" if role == "Base" else "Axis" + role: role for role in pins}
    inputs = dict(path=assembly["xmlPath"], sourceSha256=original["xmlSha256"], requiredBodies=list(ids))
    poses = []
    touch = degrees(2 * atan(0.5))
    with TemporaryDirectory(prefix="cube-audit-") as temp, stdio_session(server, temp, temp, temp) as send:
        for angle, expected in ((52, "separated"), (53.130, "separated"), (touch, "touching"),
                                (53.131, "overlap"), (54, "overlap")):
            audit = call(send, "audit_machine_files", **inputs, swissHeadDeg=angle)
            check_fields(dict(sourceSha256=original["xmlSha256"], linkCount=10, uniqueBytes=7964, complete=False,
                              branchActivityChecked=False, shapeMatchChecked=False, motionChecked=False,
                              collisionsChecked=False), audit, "audit")
            compare([dict(id=key, status="ch_required", linkCount=1) for key in ids], audit["requiredBodies"])
            compare(sorted(ids), sorted(row["parentId"] for row in audit["links"]))
            for row in audit["links"]:
                key = row["parentId"]
                require(row["referencesValid"] and row["ch"]["status"] == "unassigned", key)
                check_fields(dict(status="ok", sha256=pins[ids[key]], surfaceTriangles=12 if key in PARENTS else 4),
                             row["osd"], key)
            head = audit["swissHead"]
            check_fields(dict(frame="X1", units="mm", angleDeg=angle, initialDeg=0, designDeg=0,
                              effectiveDeg=angle, centerInX1Mm=CENTER), head, "head")
            result = check_contact(head, angle)
            compare(expected, result["classification"], "cube contact")
            require(max(result["signedAxisGapsMm"]) < 0, "Expected overlapping axis-aligned bounds")
            theta = radians(angle)
            check_number(result["satGapMm"], 15 * cos(theta) - 5 * sin(theta) - 5, "rotating face gap")
            separation = head["surfaceSeparation"]
            if expected == "separated":
                compare("separated", separation["status"], "surface projection")
                check_number(separation["gapMm"], result["satGapMm"], "gap in mm")
                check_vector(separation["normalInX1"], [0, sin(theta), -cos(theta)], "fixed toward rotating")
            else:
                # Only the independent cube calculation can distinguish touching from overlap here.
                compare(dict(status="inconclusive", gapMm=None, normalInX1=None), separation, "surface projection")
            poses.append(dict(angleDeg=angle, surfaceSeparation=separation, **result))
    require(snapshot(assembly, receipt.parent, pins, manifest=MANIFEST) == original, "Changed package")
    return dict(editorVersion=assembly["editorVersion"], poses=poses, chChecked=False,
                motionChecked=False, camVerified=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("receipt", type=Path, help="swiss-osd-assembly.json from verify_swiss_cubes.py")
    args = parser.parse_args()
    print(json.dumps(verify(args.server.resolve(strict=True), args.receipt.resolve(strict=True)), indent=2))
