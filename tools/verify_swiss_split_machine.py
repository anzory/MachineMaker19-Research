"""Assemble and audit only the built-in split Swiss Type A example in a fresh directory."""
import argparse
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
from unittest.mock import patch
import xml.etree.ElementTree as ET

from swiss_holder_reference import expected_xml, holder_frames, translation, xml_points
from swiss_joint_reference import AXES, check_joint_result
from verify_exchange import stdio_session
from verify_layout import compare
from verify_swiss_draft_mcp import HOLDER_READBACK, check_xml
from verify_swiss_manual_b_mcp import FIXTURES, check_matrix, check_number, multiply, rotate_about_center
from verify_swiss_osd_assembly import (
    ASSEMBLE, ASSEMBLY_FLAGS, CONTROL_MANIFEST, IMAGES, NODE_IMAGE_POSES, TEMPLATE,
    artifact_directory, check_comparison, check_fields, check_local_images, digest,
    expected_handoff, read_artifact,
)
from verify_swiss_osd_draft import check_kinematic_chains
from verify_swiss_osd_package import call, require
from verify_swiss_split_clearance import CENTER, PINS

ANGLES = [0, 45.25, 90]
LOCAL = (("spindleImages", "axis", "axis-local"), ("nodeImages", "role", "node-local"))


def split_head_request(directory):
    request = json.loads((FIXTURES / "type-a-split-head.json").read_bytes())
    request["path"] = str(directory / "assembly.mm.json")
    return request


def split_assembly_request(directory, head):
    """Build the independent control request from the public fixtures."""
    extras = json.loads((FIXTURES / "type-a-control/assemble.json").read_bytes())
    request = dict(head, expectedAxes=extras["expectedAxes"])
    for key, field, _ in LOCAL:
        request[key] = extras[key]
        for row in request[key]:
            row["path"] = str(directory / (row[field] + ".osd"))
    return request


def check_inputs(example, tmp):
    directory = artifact_directory(example, tmp)
    request = split_head_request(directory)
    raw = read_artifact(directory / "assembly.mm.json")
    compare(request["manifestSha256"], digest(raw), "split manifest")
    check_fields(dict(manifestSha256=digest(raw), **ASSEMBLY_FLAGS), example, "example")
    for number, row in zip((1, 2), json.loads(raw)["models"], strict=True):
        name = f"part-{number:04}.osd"
        check_fields(dict(path=name, sha256=digest(read_artifact(directory / name))), row, name)
    compare(dict(request, swissHeadAnglesDeg=ANGLES), example["headImageArguments"], "head images")
    request = split_assembly_request(directory, request)
    sources = {}
    for key, _, _ in LOCAL:
        sources[key] = {}
        for row in request[key]:
            path = Path(row["path"])
            sources[key][path] = read_artifact(path)
            compare(row["sourceSha256"], digest(sources[key][path]), path.name)
    compare(request, example["assemblyArguments"], "assembly arguments")
    return sources


def with_linear_limits(args):
    """Keep the original split-head request and its nine-axis specification intact."""
    request = deepcopy(args)
    limits = json.loads((FIXTURES / "type-a-split-travel.json").read_bytes())["linearLimitsMm"]
    expected = {row["role"]: row for row in request["expectedAxes"]}
    compare(sorted(AXES), sorted(row["role"] for row in request["expectedAxes"]), "expected roles")
    compare(sorted(role for role, row in expected.items() if row["connection"] == "Linear"),
            sorted(row["role"] for row in limits), "travel roles")
    for row in limits:
        role = row["role"]
        check_fields(dict(axis=role, units="mm", home=0, design=0), expected[role], role)
        expected[role].update(min=row["min"], max=row["max"])
    request["linearLimitsMm"] = limits
    return request


def check_linear_xml(data, axes):
    """Verify the saved coordinates against the independent expectedAxes input."""
    def direct(parent, name, optional=False):
        hits = [n for n in parent if n.tag == name or n.get("ID") == name]
        if optional and not hits:
            return None
        require(len(hits) == 1 and hits[0].tag == name and hits[0].get("ID", name) == name,
                f"Missing or ambiguous {parent.tag}/{name}")
        return hits[0]

    def number(parent, name, expected, optional=False):
        field = direct(parent, name, optional)
        if field is None:
            return
        try:
            actual = Decimal(field.get("DefaultValue", ""))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid {parent.tag}/{name}") from exc
        require(actual.is_finite() and actual == expected, f"Unexpected {parent.tag}/{name}")
        return float(actual)

    machine, = ET.fromstring(data).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    state = direct(machine, "MachineStateParameters")
    dimensions = direct(machine, "MachineDimensions")
    compare(sorted(AXES), sorted(row["axis"] for row in axes), "expected addresses")
    for row in axes:
        block = direct(state, f"Axis{row['axis']}Pos")
        for field, key in (("Min", "min"), ("Max", "max"), ("InitialValue", "home")):
            number(block, field, row[key])
        number(block, "DesignTimeValue", row["design"], optional=row["design"] == 0)
    z2, = (row for row in axes if row["axis"] == "Z2")
    return number(dimensions, "MaxZ", z2["max"], optional=True)


def check_relative_travel(chains):
    """Bound changes from Home with rotation held fixed on this split Type A fixture."""
    def translation_bounds(name, *roles):
        path = chains[name][:len(roles)]
        compare(list(roles), [node["role"] for node in path], name)
        bounds = [[0, 0] for _ in range(3)]
        for node in path[1:-1]:
            role, joint = node["role"], node["joint"]
            compare("Linear", node["connection"], role)
            check_fields(dict(units="mm", limitsEnabled=True, inverted=False), joint, role)
            require(joint["home"] == joint["design"] == 0 and joint["scale"] == 1,
                    f"Unexpected zero or scale for {role}")
            low, high = joint["min"], joint["max"]
            require(low <= 0 <= high, f"Home outside limits for {role}")
            for interval, component in zip(bounds, joint["directionInBaseAtHome"], strict=True):
                a, b = component * low, component * high
                interval[0] += min(a, b)
                interval[1] += max(a, b)
        return bounds

    head = translation_bounds("axial11", "Base", "Y1", "X1", "B")
    spindles = {
        "C1": translation_bounds("mainSpindle", "Base", "Z1", "C1"),
        "C2": translation_bounds("subSpindle", "Base", "X2", "Z2", "C2"),
    }
    # The paths have no shared linear joints. Y2 is on a separate branch.
    expected = {"C1": [(-42.5, 75), (-64, 32.5), (-160, 5)],
                "C2": [(-42.5, 75), (-114.125, 57.5), (-120.5, 20)]}
    result = {}
    for role, spindle in spindles.items():
        relative = [[h[0] - s[1], h[1] - s[0]] for h, s in zip(head, spindle, strict=True)]
        for axis, pair, ref in zip("XYZ", relative, expected[role], strict=True):
            for value, target in zip(pair, ref, strict=True):
                check_number(value, target, f"B relative to {role} along {axis}")
        result[role] = relative
    return result


def head_files(result, directory, prefix=""):
    files = {}
    for row, name, branch in zip(result["images"], PINS, ("fixed", "rotating"), strict=True):
        relative = prefix + name
        check_fields(dict(parentId=Path(name).stem, branch=branch, model=relative,
                          status="ok", sha256=PINS[name], snapCount=0), row, name)
        files[name] = read_artifact(directory / relative)
        compare(PINS[name], digest(files[name]), relative)
    return files


def check_preview(poses, setup):
    p = setup["holderPositionsMm"]
    for angle, ref in zip(ANGLES, poses, strict=True):
        check_fields(dict(frame="X1", units="mm", angleDeg=angle, effectiveDeg=angle,
                          surfaceSeparation=dict(status="separated", gapMm=0.5, normalInX1=[1, 0, 0])),
                     ref, "split preview")
        # Use the measured Type A holder bases, independently of the MCP implementation.
        frames = holder_frames("19", angle, setup["designDeg"], setup["centerInX1Mm"],
                               setup["thicknessMm"], p["lathe7"], p["axial11"])
        for key in ("lathe7", "axial11"):
            check_matrix(ref["holders"][key], frames[key], f"{key} preview at {angle}")


def check_poses(reference, heads):
    for angle, ref, head in zip(ANGLES, reference, heads, strict=True):
        for key in ("frame", "units", "angleDeg", "effectiveDeg", "surfaceSeparation",
                    "fixedBoundsMm", "rotatingBoundsMm"):
            compare(ref[key], head[key], key)
        for key in ("lathe7", "axial11"):
            check_matrix(head["holders"][key], ref["holders"][key], f"{key} at {angle}")


def checked_xml(result, directory):
    require(re.fullmatch(r"MM_[a-f0-9]{32}", result["id"]), "Unexpected machine ID")
    xml = directory / (result["id"] + ".xml")
    compare(str(xml), result["xmlPath"], "fresh XML path")
    data = read_artifact(xml)
    require(b"CHFileName" not in data, "Unexpected hull reference")
    return xml, data


def check_assembly(result, args, tmp, sources, reference):
    check_fields(dict(schema="mm.swiss-osd-assembly/1", template=TEMPLATE, units="mm",
                      manifestSha256=args["manifestSha256"], diagnostics=[], **ASSEMBLY_FLAGS),
                 result, "assembly")
    directory = artifact_directory(result, tmp)
    xml, data = checked_xml(result, directory)
    skeleton = result["skeleton"]
    check_fields(dict(machineCoreVerified=True, manifestSha256=CONTROL_MANIFEST,
                      xmlSha256=digest(data), holderReadback=HOLDER_READBACK), skeleton, "skeleton")
    setup = args["setup"]
    check_xml(xml, setup, result["editorVersion"], result["guid"], set(),
              spindles=True, node_roles=list(NODE_IMAGE_POSES))
    positions = setup["holderPositionsMm"]
    compare(expected_xml(positions["lathe7"], positions["axial11"]), xml_points(xml), "holder offsets")
    check_kinematic_chains(data, skeleton["kinematicChains"], include_y2=True)
    check_joint_result(result, setup["initialDeg"], setup["designDeg"])
    saved = head_files(result, directory, "Images/")
    require(saved == reference, "Head OSD bytes changed")
    files = {xml.name: data, **{"Images/" + name: raw for name, raw in saved.items()}}
    for key, field, frame in LOCAL:
        check_local_images(result, key, directory, files, sources[key], field, frame)
    compare(11, len(files))
    compare("mm.swiss-files/1", result["inventory"]["schema"], "inventory schema")
    compare([dict(path=p, size=len(files[p]), sha256=digest(files[p])) for p in sorted(files)],
            result["inventory"]["files"], "inventory")
    return directory, files


def check_audit_axes(audit, axes, *, angles=ANGLES):
    check_fields(dict(matches=True, expectedCount=9, comparedCount=9, comparedFields=27,
                      kinematicsChecked=False, unitsChecked=False, differences=[], unresolved=[]),
                 audit["xmlAxisComparison"], "XML axes")
    expected = {row["axis"]: row for row in axes}
    compare(sorted(AXES), sorted(row["axis"] for row in axes), "control axes")
    b = expected["B"]
    # xmlAxisComparison covers limits and Home, but not the design angle of B.
    for angle, head in zip(angles, audit["swissHeads"], strict=True):
        check_fields(dict(initialDeg=b["home"], designDeg=b["design"], angleDeg=angle,
                          effectiveDeg=angle - b["design"]), head, f"audited B at {angle}")
        compare(sorted(AXES), sorted(row["axis"] for row in head["xmlAxisParameters"]), "saved axes")
        for row in head["xmlAxisParameters"]:
            require(not row.get("explicitlyDisabled"), f"Disabled control axis {row['axis']}")
            spec = expected[row["axis"]]
            check_fields(dict(status="ok", min=spec["min"], max=spec["max"], initialValue=spec["home"]),
                         row, f"saved {row['axis']} at {angle}")


def audit_head(send, result, axes, poses):
    expected = expected_handoff(result)
    compare(10, len(expected["requiredBodies"]))
    args = result["headAuditArguments"]
    compare(dict(expected, swissHeadAnglesDeg=ANGLES, expectedAxes=axes), args, "head audit arguments")
    audit = call(send, "audit_machine_files", **args)
    check_comparison(audit, [], "image pins", count=10)
    osd_bytes = sum(f["size"] for f in result["inventory"]["files"] if f["path"].endswith(".osd"))
    check_fields(dict(schema="mm.machine-files/1", sourceSha256=expected["sourceSha256"], uniqueBytes=osd_bytes,
                      linkCount=10, complete=False, shapeMatchChecked=False, collisionsChecked=False,
                      motionChecked=False, branchActivityChecked=False), audit, "audit")
    compare([dict(id=p, status="ch_required", linkCount=1) for p in expected["requiredBodies"]],
            audit["requiredBodies"], "OSD without CH")
    for link in audit["links"]:
        parent = link["parentId"]
        require(link["referencesValid"] and link["ch"]["status"] == "unassigned", parent)
        check_fields(dict(status="ok", surfaceTriangles=384 if parent + ".osd" in PINS else 4),
                     link["osd"], parent)
    check_audit_axes(audit, axes)
    check_poses(poses, audit["swissHeads"])
    # Both pinned meshes use the same local origin at the centre of B when B = 0.
    fixed = translation(*CENTER)
    for angle, head in zip(ANGLES, audit["swissHeads"], strict=True):
        check_matrix(head["fixedToX1"], fixed, "fixed mesh")
        check_matrix(head["rotatingToX1"], multiply(rotate_about_center(angle, CENTER), fixed), "moving mesh")
    return audit


def verify(server, installation, root, *, linear_limits=False):
    root.mkdir()
    tmp, temp = root / "tmp", root / "temp"
    tmp.mkdir()
    temp.mkdir()
    with patch.dict(os.environ, TMP=str(tmp), TEMP=str(temp), TMPDIR=str(tmp)):
        with stdio_session(server, installation) as send:
            example = call(send, "prepare_swiss_control_example", splitHead=True)
            sources = check_inputs(example, tmp)
            preview = call(send, IMAGES, **example["headImageArguments"])
            reference = head_files(preview, artifact_directory(preview, tmp))
            args = example["assemblyArguments"]
            if linear_limits:
                args = with_linear_limits(args)
            check_preview(preview["swissHeads"], args["setup"])
            result = call(send, ASSEMBLE, **args)
        directory, files = check_assembly(result, args, tmp, sources, reference)
        travel = {}
        if linear_limits:
            max_z = check_linear_xml(files[result["id"] + ".xml"], args["expectedAxes"])
            relative = check_relative_travel(result["skeleton"]["kinematicChains"])
            travel = dict(checkedLinearLimitsMm=args["linearLimitsMm"], maxZMm=max_z,
                          relativeBDisplacementInBaseMm=relative)
        with stdio_session(server, root / "absent") as send:
            audit = audit_head(send, result, args["expectedAxes"], preview["swissHeads"])
        for name, content in files.items():
            require(read_artifact(directory / name) == content, f"Changed file {name}")
        if linear_limits:
            with (root / "swiss-osd-assembly.json").open("x", encoding="utf-8") as file:
                json.dump(result, file, indent=2)
    return dict(xmlPath=result["xmlPath"], axes=audit["xmlAxisComparison"]["comparedCount"],
                images=audit["imageComparison"]["matchedCount"], angles=ANGLES,
                complete=audit["complete"], **ASSEMBLY_FLAGS, **travel)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serverDll", type=Path)
    parser.add_argument("installation", type=Path, help="MachineMaker directory matching MM_CAM_EXE")
    parser.add_argument("newScratch", type=Path)
    parser.add_argument("--linear-limits", action="store_true",
                        help="Set six asymmetric travel ranges and check all nine saved axes")
    args = parser.parse_args()
    print(json.dumps(verify(args.serverDll.resolve(strict=True), args.installation.resolve(strict=True),
                            args.newScratch.resolve(), linear_limits=args.linear_limits)))
