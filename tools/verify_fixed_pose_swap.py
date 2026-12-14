"""Cross-check a pose swap between two Fixed X occurrences of a single synthetic OSD."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import BASE, FACES, OLD, SLIDE, saved_points, tetrahedron
from verify_fixed_groups import SOURCE, inputs
from verify_fixed_plan import plan_images
from verify_layout import EXAMPLE, load, stdio_session
from verify_milling_files import compare, verify_inventory
from verify_milling_files_mcp import check
from verify_milling_worker import check_image, split_pose
from verify_reference_layout import localize, transform
from verify_reference_points import ZERO, add, sub, translation
from verify_step_fixed_pin import call, snapshot


CHECK, WRITE = "check_milling_export", "create_milling_draft"


def verify_geometry(root, draft, rows, sample, assembly, body):
    xml = Path(draft["xml"]).resolve(strict=True)
    if (xml.parent.parent.parent != root or not draft["temporary"] or not draft["readBack"]
            or any(draft[k] for k in ("camVerified", "motionChecked", "chChecked"))):
        raise ValueError("Unexpected draft location or verification status")
    verify_inventory(draft, [row["image"] for row in rows], False)
    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    schema, = machine.findall("Schema")

    def child(parent, key):
        node, = parent.findall(f"SCType[@ID='{key}']")
        return node

    y = child(schema, "AxisY")
    axes = {"X": child(y, "AxisX"), "Z": child(schema, "AxisZ")}
    if (translation(y) != tuple(sample["workpieceBase"])
            or any(translation(node) != ZERO for node in (schema, *axes.values()))):
        raise ValueError("Unexpected static axis frames")
    if {n.get("ID") for n in schema.iter("SCType") if "Part" in n.get("ID", "")} != {
            r["fixedId"] for r in rows if r["fixedId"]}:
        raise ValueError("Fixed IDs differ from plan")
    face = sample["referencePoints"]["spindleFace"]
    matrices = {p["nodeId"]: p["matrixRowMajor"] for p in assembly["placements"]}
    images = []
    for row in rows:
        axis = axes[row["target"]]
        node = child(axis, row["fixedId"]) if row["fixedId"] else axis
        if (translation(node) != ZERO or (row["fixedId"] and node.find("ParameterName") is not None)
                or node.find("ImageFile").get("DefaultValue").replace(chr(92), "/") != row["image"]):
            raise ValueError("Unexpected parent, offset or image binding")
        data = (xml.parent / row["image"]).read_bytes()
        if not check_image(data, body, row["matrixRowMajor"]):
            raise ValueError("Missing Matrix")
        offset = translation(y) if row["target"] == "X" else ZERO
        actual = [add(offset, p) for p in saved_points(data, [])]
        expected = [sub(transform(matrices[row["nodeId"]], SLIDE[i]), face) for f in FACES for i in f]
        if actual != expected:
            raise ValueError("Vertex mismatch in Base")
        images.append(data)
    return xml, images


def verify_case(send, root, sample, count):
    folder = root / str(count)
    (folder / "images").mkdir(parents=True)
    raw = tetrahedron(SLIDE)
    (folder / SOURCE).write_bytes(raw)
    doc, layout, _ = inputs(count, raw)
    ids = [node["id"] for node in doc["nodes"] if node["model"]]
    routes = dict(zip(ids, "XXZZ"[:count], strict=True))
    for binding in layout["bindings"]:
        binding["target"] = routes[binding["nodeId"]]
    manifest = folder / "case.mm.json"
    manifest.write_bytes(json.dumps(doc).encode())
    layout["manifestSha256"] = sha256(manifest.read_bytes()).hexdigest()
    original = snapshot(folder)
    shared = dict(path=str(manifest), layout=layout)
    preview = call(send, "preview_machine_layout", shared)
    # A lone Z must be direct. The fourth occurrence allows a Fixed and a direct Z.
    fixed = ids[:count-1][::-1]
    plan = plan_images(preview, fixed)
    if [(r["nodeId"], r["target"]) for r in plan] != list(routes.items()):
        raise ValueError("Unexpected assignment order")
    ref = sample["referencePoints"]
    poses = [list(OLD), list(BASE),
             [0, 0, 1, 25, 0, 1, 0, -17, -1, 0, 0, 3, 0, 0, 0, 1],
             [1, 0, 0, -8, 0, 1, 0, 9, 0, 0, 1, 10, 0, 0, 0, 1]]
    drafts = []
    for swapped in (False, True):
        if swapped:
            poses[0], poses[1] = poses[1], poses[0]
        placements = [dict(nodeId=key, matrixRowMajor=poses[i]) for i, key in enumerate(ids)]
        assembly = dict(frame="assembly-zero", units="mm", placements=placements[1:] + placements[:1])
        args = dict(shared, referencePoints=ref, assemblyPoses=assembly, fixedNodeIds=fixed)
        if swapped:
            for tool in (CHECK, WRITE):
                before = snapshot(root)
                call(send, tool, dict(args, poses=previous), "REFERENCE_CONFLICT")
                if snapshot(root) != before:
                    raise ValueError("Stale poses changed the output")
        elif count == 3:
            call(send, "localize_assembly_poses", dict(args, fixedNodeIds=ids), "FIXED_TARGET")
        localized = call(send, "localize_assembly_poses", args)["poses"]
        if localized != localize(plan, ref, assembly):
            raise ValueError("Unexpected local poses")
        previous = dict(localized, placements=localized["placements"][::-1])
        request = dict(args, poses=previous)
        report = call(send, CHECK, request)
        if not report["inputsAccepted"] or report["blockers"]:
            raise ValueError("Valid placement rejected")
        rows = report["assignments"]
        for row, route, placement in zip(rows, plan, localized["placements"], strict=True):
            if (any(row[k] != v for k, v in route.items()) or row["model"] != SOURCE
                    or row["matrixRowMajor"] != placement["matrixRowMajor"] or row["status"] != "ok"):
                raise ValueError("Export changed assignment or pose")
        draft = call(send, WRITE, request)
        xml, images = verify_geometry(root, draft, rows, sample, assembly, split_pose(raw)[0])
        drafts.append((xml, images, draft["inventory"]))

    first, second = drafts
    if (first[0].name == second[0].name or len(set(first[1])) != count
            or second[1] != [first[1][1], first[1][0], *first[1][2:]]):
        raise ValueError("Expected exactly the X images to exchange bytes")
    for xml, _, inventory in drafts:
        for target, _, _ in drafts:
            same = target == xml
            expected = dict(matches=same, missing=[] if same else [xml.name],
                            changed=[] if same else sorted(r["image"] for r in plan[:2]),
                            extra=[] if same else [target.name])
            if compare(target.parent, inventory) != expected:
                raise ValueError("Independent file comparison differs")
            check(send, target.parent, inventory, expected)
    if snapshot(folder) != original:
        raise ValueError("Changed source")
    print(count, "occurrences, 2 drafts,", 36*count, "Base coordinates per draft, 2 conflicts, 4 inventories verified")


def verify(server, installation, cam):
    sample, = [s for s in load(EXAMPLE / "reference-points.json") if s["comment"] == "7696838427"]
    with TemporaryDirectory(prefix="mm-swap-") as temp:
        env = dict(MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=160) as send:
            for count in (3, 4):
                verify_case(send, Path(temp).resolve(), sample, count)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
