"""Exercise one pinned triangular STEP through the assembly writer, optionally with a separate PR server."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from verify_base_points import saved_points
from verify_milling_files import verify_inventory
from verify_milling_worker import check_image, split_pose
from verify_reference_points import ZERO, add, sub, translation
from verify_step_facet_layout_mcp import IDENTITY, TREE, equal, requests, verify_files
from verify_step_facet_package_mcp import CREATE, MANIFEST, call, check_package, digest, occurrence_ids
from verify_step_facets_mcp import synthetic_distinct
from verify_step_geometry_mcp import inventory, unchanged
from verify_step_import_mcp import stdio_session


WRITE = "create_milling_draft_from_assembly"
SOURCE = "006edad1a086443c8f3d8beaaafaa94179ff38bb3ccbf4635ecda5735ff142b5"
PIN = "1daf384eaff8f59d50c911321c071ebcc410c8ac11bd1f9636f8665e00edb4aa"
REF = dict(frame="assembly-zero", units="mm", spindleFace=[10, 20, 30], tableCenter=[-12, 8, 41])


def inspect_draft(report, temp, routes, parts, images, pairs):
    path = Path(report["xml"]).resolve(strict=True)
    if (path.parent.parent.parent != temp or not report["temporary"] or
            any(report[k] for k in ("editorVerified", "camVerified", "motionChecked", "chChecked"))):
        raise ValueError("Unexpected draft location or verification claim")
    verify_inventory(report, [r["image"] for r in routes], False)
    machine, = ET.parse(path).getroot().findall("SCType[@Type='AbstractMachine']")
    equal(machine.get("ID"), report["id"], "draft ID")
    schema = machine.find("Schema")
    z, = schema.findall("SCType[@ID='AxisZ']")
    y, = schema.findall("SCType[@ID='AxisY']")
    x, = y.findall("SCType[@ID='AxisX']")
    child, = z.findall(f"SCType[@ID='{routes[2]['fixedId']}']")
    face, table = REF["spindleFace"], REF["tableCenter"]
    equal(list(map(translation, (schema, z, y, x, child))), [ZERO, ZERO, sub(table, face), ZERO, ZERO], "frames")
    count = 0
    for node, row, part in zip((z, x, child), routes, parts, strict=True):
        equal(node.find("ImageFile").get("DefaultValue").replace("\\", "/"), row["image"], "image link")
        saved = (path.parent / row["image"]).read_bytes()
        local = list(IDENTITY)
        local[3:12:4] = sub(ZERO, table if node is x else face)
        if not check_image(saved, split_pose(images[row["model"]])[0], local):
            raise ValueError("Unexpected OSD body or matrix")
        offset = translation(y) if node is x else ZERO
        actual = [add(offset, p) for p in saved_points(saved, [])]
        expected = [sub(p, face) for t in part["triangles"] for p in t["points"]]
        equal(actual, expected, "saved coordinates in Base")
        count += len(actual) * 3
    equal(count, 108, "coordinate count")
    rows = machine.findall("Simulation/CDIgnoreList/SCArray/CollisionPair")
    equal(len(rows), len(pairs), "explicit pair count")
    for row, pair in zip(rows, pairs, strict=True):
        for side in ("Node1", "Node2"):
            equal(row.findtext(side + "/NodeID"), pair[side.lower()], "pair endpoint")
            equal(row.findtext(side + "/WithChildren"), "False", "child flag")


def check_pair_errors(send, args, temp):
    # json.dumps in stdio_session emits ASCII escapes even for isolated UTF-16 surrogates.
    before = inventory(temp)
    for pair, error in (
        ({"node1": "AxisZ", "node2": "\ud800"}, "COLLISION_NODE_UNKNOWN"),
        ({"node1": "\udc00", "node2": "AxisX"}, "COLLISION_NODE_UNKNOWN"),
        ({"node1": "AxisZ", "\ud800": "AxisX"}, "COLLISION_PAIRS_FORMAT"),
        ({"node1": "\U00010000", "node2": "\U00010000"}, "COLLISION_PAIR_SAME_NODE"),
        ({"node1": "AxisZ", "node2": "UnknownAxis"}, "COLLISION_NODE_UNKNOWN"),
    ):
        call(send, WRITE, dict(args, collisionPairs=[pair]), error)
        unchanged(temp, before)


def verify(server, installation, cam, root, pair_server, pair_errors=False):
    os.environ["MM_CAM_EXE"] = str(cam)
    work, temp = root / "input", root / "temp"
    work.mkdir()
    temp.mkdir()
    raw, parts = synthetic_distinct(1, "mm")
    equal(digest(raw), SOURCE, "source pin")
    source = work / "synthetic.step"
    source.write_bytes(raw)
    with ExitStack() as stack:
        send = stack.enter_context(stdio_session(server, installation, work, temp))
        package = call(send, CREATE, dict(path=str(source), sourceSha256=SOURCE))
        folder, images = check_package(package, temp, SOURCE, 1, 12, occurrence_ids(parts), parts)
        manifest = folder / MANIFEST
        data = images.pop(MANIFEST)
        doc = json.loads(data)
        verify_files(manifest, data, doc, images, PIN)
        _, _, routes, bindings, fixed = requests(doc, [("Z", False), ("X", False), ("Z", True)])
        layout = dict(nodes=TREE, bindings=bindings[::-1])
        poses = dict(units="mm", frame="assembly-zero",
                     placements=[dict(nodeId=r["nodeId"], matrixRowMajor=list(IDENTITY)) for r in bindings])
        args = dict(path=str(manifest), layout=layout, assemblyPoses=poses, referencePoints=REF, fixedNodeIds=fixed)
        call(send, WRITE, args, "LAYOUT_PIN_REQUIRED")
        call(send, WRITE, dict(args, layout=dict(layout, manifestSha256=SOURCE)), "LAYOUT_MANIFEST_MISMATCH")
        layout["manifestSha256"] = PIN
        inspect_draft(call(send, WRITE, args), temp, routes, parts, images, [])
        verify_files(manifest, data, doc, images, PIN)
        if pair_server:
            # Distinct process, no merged sources. Only this synthetic request opts into an exception.
            other = stack.enter_context(stdio_session(pair_server, installation, work, temp))
            if pair_errors:
                check_pair_errors(other, args, temp)
                inspect_draft(call(other, WRITE, args), temp, routes, parts, images, [])
                verify_files(manifest, data, doc, images, PIN)
                print("Five pair errors left the temporary folder unchanged, default draft verified")
            pairs = [dict(node1="AxisZ", node2="AxisX")]
            inspect_draft(call(other, WRITE, dict(args, collisionPairs=pairs)), temp, routes, parts, images, pairs)
            verify_files(manifest, data, doc, images, PIN)
    if folder.exists() or source.read_bytes() != raw:
        raise ValueError("Package cleanup or STEP input mismatch")
    print("Pinned STEP through assembly writer, 108 Base coordinates per draft, separate pair test", bool(pair_server))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("machine_maker", type=Path)
    parser.add_argument("cam", type=Path)
    parser.add_argument("--pair-server", type=Path)
    parser.add_argument("--pair-errors", action="store_true", help="Check UTF-16 diagnostics and session recovery")
    args = parser.parse_args()
    if args.pair_errors and not args.pair_server:
        parser.error("--pair-errors requires --pair-server")
    with TemporaryDirectory(prefix="mm09-package-write-") as directory:
        verify(args.server.resolve(strict=True), args.machine_maker.resolve(strict=True),
               args.cam.resolve(strict=True), Path(directory).resolve(),
               args.pair_server.resolve(strict=True) if args.pair_server else None, args.pair_errors)
