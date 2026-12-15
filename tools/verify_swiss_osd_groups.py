"""Verify grouped Swiss OSD image bytes over stdio in a new scratch directory."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
from unittest.mock import patch

from test_osd_pose import DELTA
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_fixed_pin import call as expect_result
from verify_step_import_mcp import stdio_session
from verify_swiss_manual_b_mcp import check_matrix, setup
from verify_swiss_osd_assembly import (ASSEMBLE, ASSEMBLY_FLAGS, CONTROL_MANIFEST, artifact_directory,
                                       check_comparison, check_fields, read_artifact)
from verify_swiss_osd_images import CASES
from verify_swiss_osd_package import ASSEMBLY_TO_X1, call, fixture, posed_fixture, require


TOOL = "create_swiss_osd_images"
BRANCHES = ("rotating", "fixed", "rotating", "fixed")
HEADER_SIZE = 105
BOX_SIZE = struct.calcsize("<B6d16x")
MATRIX_SIZE = struct.calcsize("<B16d")
BODY_OFFSET = HEADER_SIZE + BOX_SIZE + MATRIX_SIZE


def digest(raw):
    return sha256(raw).hexdigest()


def box(bounds):
    return struct.pack("<B6d16x", 6, *bounds)


def make_source(index, branch):
    original = posed_fixture() if branch == "rotating" else fixture()
    x, y, z = 10 * index, -4 * index, 2 * index
    bounds = (x, y, z, x + 3, y + 5, z + 7)
    triangle = b"".join((
        struct.pack("<Bi", 0, 4),
        struct.pack("<B3f", 4, (index + 1) / 8, 0.75, 0.5),
        struct.pack("<B3f", 2, 0, 0, 1),
        struct.pack("<B3f", 3, x, y, z),
        struct.pack("<B3f", 3, x + 3, y, z),
        struct.pack("<B3f", 3, x, y + 5, z),
        b"\x01",
    ))
    line = b"".join((
        struct.pack("<Bi", 0, 1),
        struct.pack("<B3f", 3, x, y, z),
        struct.pack("<B3f", 3, x, y, z + 7),
        b"\x01",
    ))
    snaps = b"".join((
        struct.pack("<B6d", 8, x, y, z, 1, 0, 0),
        struct.pack("<B9d", 9, x, y, z, x, y, z + 7, 0, 1, 0),
        struct.pack("<B13d", 10, x, y, z, 0, 0, 1, 3, x + 3, y, z, x, y + 3, z),
    ))
    body = triangle + line + snaps
    matrix = original[HEADER_SIZE + BOX_SIZE:BODY_OFFSET]
    return original[:HEADER_SIZE] + box(bounds) + matrix + body, body, bounds, snaps


def create_package(send, scratch, items):
    receipt = call(send, "create_osd_package", units="mm", items=items)
    manifest = Path(receipt["manifestPath"])
    require(manifest.is_relative_to(scratch) and manifest.resolve(strict=True) == manifest,
            f"Unexpected manifest path {manifest}")
    raw = manifest.read_bytes()
    pin = digest(raw)
    compare(receipt["manifestSha256"], pin)
    document = json.loads(raw)
    nodes = [node for node in document["nodes"] if node["model"] is not None]
    compare([f"/Items/{index}" for index in range(len(BRANCHES))], [node["id"] for node in nodes])
    return manifest, pin, nodes, {model["path"]: model["sha256"] for model in document["models"]}


def inventory(root):
    return {path: digest(path.read_bytes()) if path.is_file() else None for path in root.rglob("*")}


def check_assembly(server, installation, root, scratch, request, reference):
    with stdio_session(server, installation, root, scratch) as send:
        result = call(send, ASSEMBLE, **request)
    check_fields(dict(schema="mm.swiss-osd-assembly/2", manifestSha256=request["manifestSha256"],
                      **ASSEMBLY_FLAGS), result, "grouped assembly")
    directory = artifact_directory(result, scratch)
    xml = Path(result["xmlPath"])
    require(xml.parent == directory and xml.stem == result["id"], "Unexpected assembly XML path")
    xml_hash = digest(read_artifact(xml))
    check_fields(dict(manifestSha256=CONTROL_MANIFEST, machineCoreVerified=True, xmlSha256=xml_hash),
                 result["skeleton"], "control skeleton")
    for row, expected in zip(result["images"], reference["images"], strict=True):
        relative = "Images/" + expected["model"]
        compare(dict(expected, model=relative), row, relative)
        compare(read_artifact(Path(reference["directory"]) / expected["model"]),
                read_artifact(directory / relative), relative)

    args = result["auditArguments"]
    compare(xml_hash, args["sourceSha256"])
    compare(str(xml), args["path"])
    compare(["AxisB", "AxisX1"], args["requiredBodies"])
    # The next session reads only the resulting XML and OSD, with no installation.
    with stdio_session(server, root / "absent", root, scratch) as send:
        audit = call(send, "audit_machine_files", **args, swissHeadDeg=request["setup"]["initialDeg"])
    check_comparison(audit, [], "grouped pins", count=2)
    compare(["ch_required"] * 2, [item["status"] for item in audit["requiredBodies"]])
    compare([2, 2], [link["osd"]["surfaceTriangles"] for link in audit["links"]])
    for key in ("fixedSnaps", "rotatingSnaps"):
        compare(6, audit["swissHead"][key]["snapCount"], key)
    (root / "swiss-osd-assembly.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result["editorVersion"]


def verify(server, root, installation=None):
    scratch = root / "temp"
    scratch.mkdir()
    absent = root / "absent"
    sources = [make_source(index, branch) for index, branch in enumerate(BRANCHES)]
    items = []
    for index, (raw, _, _, _) in enumerate(sources):
        source = root / f"source-{index}.osd"
        source.write_bytes(raw)
        items.append(dict(path=str(source), sourceSha256=digest(raw)))
    bad_items = items[:-1] + [dict(items[-1], deltaRowMajor=[value for row in DELTA for value in row])]

    with stdio_session(server, absent, root, scratch) as send:
        manifest, pin, nodes, models = create_package(send, scratch, items)
        bad_manifest, bad_pin, bad_nodes, _ = create_package(send, scratch, bad_items)
    compare(nodes, bad_nodes)

    bindings = [dict(nodeId=nodes[index]["id"], branch=BRANCHES[index]) for index in (3, 2, 1, 0)]
    request = dict(groupByBranch=True, bindings=bindings,
                   setup=setup(45.25, 12.5, center=[12.5, -25.25, 37.75]),
                   assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))
    for node, (raw, _, _, _) in zip(nodes, sources, strict=True):
        model = node["model"]
        compare(digest(raw), models[model])
        require((manifest.parent / model).read_bytes() == raw, f"{model}: changed source bytes in package")

    baseline = inventory(root)
    with stdio_session(server, absent, root, scratch) as send:
        expect_result(send, TOOL, dict(request, path=str(bad_manifest), manifestSha256=bad_pin),
                      "SWISS_OSD_GROUP_MATRIX")
        compare(baseline, inventory(root))
    compare(baseline, inventory(root))

    with stdio_session(server, absent, root, scratch) as send:
        result = call(send, TOOL, path=str(manifest), manifestSha256=pin, **request)
    compare("mm.swiss-osd-images/2", result["schema"])
    for flag in ("machineCoreVerified", "camVerified", "motionChecked", "chChecked"):
        require(result[flag] is False, f"{flag}: expected false")
    require(result["temporary"] is True, "Expected temporary output")
    compare(("Type A (X2 - Y)", "mm", pin, []),
            (result["template"], result["units"], result["manifestSha256"], result["diagnostics"]))
    directory = Path(result["directory"])
    require(directory.parent == scratch and directory.resolve(strict=True) == directory
            and directory.is_dir() and directory not in baseline, f"Unexpected image directory {directory}")
    rows = result["images"]
    compare(len(CASES), len(rows))
    by_branch = {row["branch"]: row for row in rows}
    compare(set(BRANCHES), set(by_branch))

    expected_inventory = dict(baseline)
    expected_inventory[directory] = None
    for branch, parent, matrix in CASES:
        selected = [(node, source) for node, source, source_branch in zip(nodes, sources, BRANCHES, strict=True)
                    if source_branch == branch]
        model = f"{parent}.osd"
        path = directory / model
        require(path.resolve(strict=True) == path and path.is_file(), f"Unexpected image path {path}")
        raw = path.read_bytes()
        actual, stored_matrix, _ = split_pose(raw)
        expected_bounds = tuple(
            (min if axis < 3 else max)(source[2][axis] for _, source in selected)
            for axis in range(6)
        )
        header = sources[0][0][:HEADER_SIZE]
        bodies = b"".join(source[1] for _, source in selected)
        require(actual == header + box(expected_bounds) + bodies,
                f"{model}: header, Box union or ordered drawing/Snap bytes differ")
        row = dict(by_branch[branch])
        check_matrix(stored_matrix, matrix, f"{model} stored matrix")
        check_matrix(row.pop("localMatrixRowMajor"), matrix, f"{model} receipt matrix")
        raw_snaps = b"".join(source[3] for _, source in selected)
        compare(dict(parentId=parent, branch=branch, model=model, sha256=digest(raw), status="ok", snapCount=6,
                     snaps=dict(points=2, lines=2, arcs=2, rawSha256=digest(raw_snaps)),
                     sources=[dict(nodeId=node["id"], sourceModel=node["model"], sourceOsdSha256=digest(source[0]),
                                   status="ok", snapCount=3) for node, source in selected]), row)
        expected_inventory[path] = digest(raw)
    compare(expected_inventory, inventory(root))
    summary = dict(manifestSha256=pin, images=len(rows))
    if installation:
        summary["editorVersion"] = check_assembly(server, installation, root, scratch,
                                                  dict(request, path=str(manifest), manifestSha256=pin), result)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serverDll", type=Path, help="Path to MachineMakerMcp.dll")
    parser.add_argument("newScratch", type=Path, help="New directory for all synthetic inputs and outputs")
    parser.add_argument("--installation", type=Path, help="Also generate a pinned MachineCore skeleton and audit the result")
    args = parser.parse_args()
    server = args.serverDll.resolve(strict=True)
    root = args.newScratch.resolve()
    root.mkdir()
    if args.installation:
        print(json.dumps(verify(server, root, args.installation.resolve(strict=True))))
    else:
        with patch.dict(os.environ, MM_CAM_EXE=str(root / "absent.exe")):
            print(json.dumps(verify(server, root)))
